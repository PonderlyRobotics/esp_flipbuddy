#!/usr/bin/env python3
"""Write a newer USB image and leave NVS in place. No erase."""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

NVS_OFFSET = 0x9000
NVS_SIZE = 0x4000
PART_TABLE_OFFSET = 0x8000
PART_ENTRY_SIZE = 32
PART_MAGIC = 0x50AA
APP_OFFSET = 0x10000
ESP_IMAGE_MAGIC = 0xE9
ESP32S3_CHIP_ID = 9
FILESYSTEM_OFFSET = 0x390000
MIN_APP_BYTES = 0x40000
# 460800 on the running USB device makes pySerial hit a write timeout.
BAUD = "115200"
APP_PID = "4001"
ROM_PID = "1001"
# Stay in the ROM while NVS is read back. no-reset is the spelling this esptool accepts.
STAY_RESET = "no-reset"
# Native USB has no reset wire to EN. The watchdog is what leaves the ROM.
BOOT_RESET = "watchdog-reset"

# Merged-image spans to write. NVS is the gap. Nothing at FILESYSTEM_OFFSET or later.
_WRITE_SPANS = (
    (0x0, NVS_OFFSET),
    (0xD000, APP_OFFSET),
    (APP_OFFSET, FILESYSTEM_OFFSET),
)


def plan_writes(image_bytes: bytes) -> list[tuple[int, int]]:
    """Return (flash address, length) slices. Skips NVS and the filesystem."""
    size = len(image_bytes)
    planned: list[tuple[int, int]] = []
    for start, end in _WRITE_SPANS:
        if size <= start:
            break
        stop = min(end, size)
        if stop > start:
            planned.append((start, stop - start))
    return planned


def image_name_error(name: str) -> str | None:
    base = Path(name).name
    if base.endswith("-ota-app.bin"):
        return "refusing image; name ends with -ota-app.bin"
    if not base.endswith("-ota.bin"):
        return "image name must end with -ota.bin"
    return None


def resolve_image(name: str) -> Path | None:
    direct = Path(name)
    if direct.is_file():
        return direct
    bundled = Path("build") / name
    if bundled.is_file():
        return bundled
    return None


def nvs_partition(image: bytes) -> tuple[int, int] | None:
    """Offset and size of the partition labeled nvs, if the table parses."""
    offset = PART_TABLE_OFFSET
    for _ in range(96):
        if offset + PART_ENTRY_SIZE > len(image):
            return None
        magic, _typ, _sub, part_off, part_size = struct.unpack_from(
            "<HBBII", image, offset
        )
        if magic != PART_MAGIC:
            return None
        label = image[offset + 12 : offset + 28].split(b"\x00", 1)[0]
        if label == b"nvs":
            return part_off, part_size
        offset += PART_ENTRY_SIZE
    return None


def app_is_esp32s3(image: bytes) -> bool:
    """True when ota_0 starts with an ESP32 image header for chip id 9."""
    header = APP_OFFSET
    if len(image) < header + 13:
        return False
    return image[header] == ESP_IMAGE_MAGIC and image[header + 12] == ESP32S3_CHIP_ID


def app_span_ok(image: bytes) -> bool:
    """True when the bytes from 0x10000 are at least 256 KiB."""
    return len(image) >= APP_OFFSET + MIN_APP_BYTES


def _esptool_argv() -> list[str]:
    venv_tool = Path(__file__).resolve().parent.parent / ".venv" / "bin" / "esptool"
    if venv_tool.is_file() and os.access(venv_tool, os.X_OK):
        return [str(venv_tool)]
    sibling = Path(sys.executable).resolve().parent / "esptool"
    if sibling.is_file() and os.access(sibling, os.X_OK):
        return [str(sibling)]
    found = shutil.which("esptool")
    if found:
        return [found]
    return [sys.executable, "-m", "esptool"]


def flasher_may_open(pid: str | None) -> bool:
    """True only for the ROM USB-JTAG port. The running app port is 4001."""
    return pid == ROM_PID


def _espressif_dir(port: str) -> Path | None:
    tty = Path(port).name
    device = Path(f"/sys/class/tty/{tty}/device")
    if not device.exists():
        return None
    node = device.resolve()
    for parent in [node, *node.parents]:
        vend = parent / "idVendor"
        prod = parent / "idProduct"
        if not vend.is_file() or not prod.is_file():
            continue
        if vend.read_text().strip() != "303a":
            continue
        return parent
    return None


def _usb_pid(port: str) -> str | None:
    found = _espressif_dir(port)
    if found is None:
        return None
    return (found / "idProduct").read_text().strip()


def _usb_serial(port: str) -> str | None:
    """USB serial of this Espressif device. Empty means we will not guess."""
    found = _espressif_dir(port)
    if found is None:
        return None
    serial = found / "serial"
    if not serial.is_file():
        return None
    text = serial.read_text().strip()
    return text or None


def _serial_key(text: str | None) -> str:
    """MAC with colons and a trailing zero pad compare as the same cube."""
    if not text:
        return ""
    hex_only = "".join(ch for ch in text.lower() if ch in "0123456789abcdef")
    if len(hex_only) >= 12 and set(hex_only[12:]) <= {"0"}:
        return hex_only[:12]
    return hex_only or text.strip().lower()


def _same_cube(left: str | None, right: str | None) -> bool:
    if not left or not right:
        return False
    return _serial_key(left) == _serial_key(right)


def _iter_acm_ports():
    for node in Path("/sys/class/tty").glob("ttyACM*"):
        yield f"/dev/{node.name}"


def _rom_port_for_serial(serial: str) -> str | None:
    for path in _iter_acm_ports():
        if _usb_pid(path) == ROM_PID and _same_cube(_usb_serial(path), serial):
            return path
    return None


def _abandon_serial(handle) -> None:
    """Drop the fd. close() waits forever after the cube leaves USB."""
    fd = getattr(handle, "fd", None)
    handle.fd = None
    handle.is_open = False
    if not isinstance(fd, int):
        return
    try:
        import fcntl

        flags = fcntl.fcntl(fd, fcntl.F_GETFL)
        fcntl.fcntl(fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)
    except OSError:
        pass
    try:
        os.close(fd)
    except OSError:
        pass


def _request_bootloader(port: str) -> bool:
    """Ask a running cube to enter the ROM. Do not pulse DTR or RTS."""
    try:
        import serial
    except ImportError:
        print("pyserial is not installed", file=sys.stderr)
        return False
    try:
        handle = serial.Serial(
            port,
            115200,
            timeout=0.4,
            write_timeout=1,
            dsrdtr=False,
            rtscts=False,
        )
    except Exception as exc:
        print(f"could not open {port}: {exc}", file=sys.stderr)
        return False

    def _send() -> None:
        try:
            # Do not assign dtr or rts. A modem-line change is what stalls this port.
            handle.write(b"\x03\x03")
            handle.write(b"import machine\r\nmachine.bootloader()\r\n")
        except Exception:
            return

    sender = threading.Thread(target=_send, daemon=True)
    sender.start()
    sender.join(1.5)
    # bootloader() drops USB. close() of that port does not return.
    _abandon_serial(handle)
    return True


def _wait_rom_serial(serial: str, seconds: float = 12.0) -> str | None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        found = _rom_port_for_serial(serial)
        if found is not None:
            # One sighting can be the port mid-reset. Require it still there.
            time.sleep(0.3)
            if _rom_port_for_serial(serial) == found:
                return found
        time.sleep(0.25)
    return None


def enter_rom(port: str) -> str | None:
    """Return this cube's ROM port. Never a different USB device."""
    serial = _usb_serial(port)
    if not serial:
        print(
            f"could not read the USB serial for {port}; not flashing",
            file=sys.stderr,
        )
        return None
    pid = _usb_pid(port)
    if flasher_may_open(pid):
        return port
    if pid != APP_PID:
        print(f"no cube bootloader on {port}", file=sys.stderr)
        return None
    print("asking the cube to enter the bootloader", file=sys.stderr)
    if not _request_bootloader(port):
        return None
    rom = _wait_rom_serial(serial)
    if rom is None:
        print(
            "The cube is not in the bootloader. Unplug it, plug it back in, "
            "and run just upgrade again while it is awake.",
            file=sys.stderr,
        )
        return None
    return rom


def _tool(chip: str, port: str, *args: str, after: str = STAY_RESET) -> list[str]:
    return [
        *_esptool_argv(),
        "--chip",
        chip,
        "--port",
        port,
        "--baud",
        BAUD,
        "--before",
        "no-reset",
        "--connect-attempts",
        "2",
        "--after",
        after,
        *args,
    ]


def _port_token(port: str) -> str:
    cleaned = "".join(ch if ch.isalnum() else "_" for ch in Path(port).name)
    return cleaned or "port"


def nvs_backup_path(run_dir: Path, port: str) -> Path:
    return run_dir / f"nvs-{_port_token(port)}.bin"


def _make_run_dir(port: str) -> Path:
    path = Path(tempfile.mkdtemp(prefix=f"flipbuddy-upgrade-{_port_token(port)}-"))
    os.chmod(path, 0o700)
    return path


def _chmod_private(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _sha256(path: Path) -> bytes:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.digest()


def _read_nvs(chip: str, port: str, run_dir: Path, run) -> Path | None:
    """Read NVS into a new file. Do not touch an existing backup."""
    fd, name = tempfile.mkstemp(prefix="nvs-read-", dir=run_dir)
    os.close(fd)
    dest = Path(name)
    _chmod_private(dest)
    rc = run(_tool(chip, port, "read-flash", hex(NVS_OFFSET), hex(NVS_SIZE), str(dest)))
    _chmod_private(dest)
    try:
        size = dest.stat().st_size
    except OSError:
        size = -1
    if rc != 0 or size != NVS_SIZE:
        _unlink(dest)
        return None
    return dest


def _keep_backup(read_path: Path, backup: Path) -> None:
    os.replace(read_path, backup)
    _chmod_private(backup)


def _write_image(image: bytes, chip: str, port: str, run_dir: Path, run) -> int:
    paths: list[Path] = []
    cmd = _tool(chip, port, "write-flash")
    try:
        for addr, length in plan_writes(image):
            fd, name = tempfile.mkstemp(prefix=f"slice-{addr:x}-", dir=run_dir)
            os.close(fd)
            slot = Path(name)
            slot.write_bytes(image[addr : addr + length])
            _chmod_private(slot)
            paths.append(slot)
            cmd.extend((hex(addr), str(slot)))
        return int(run(cmd))
    finally:
        for slot in paths:
            _unlink(slot)


def _boot_app(chip: str, port: str, run) -> int:
    """Leave the ROM. A hard reset does not reach EN on this USB device."""
    rc = int(run(_tool(chip, port, "chip-id", after=BOOT_RESET)))
    if rc != 0:
        print(
            "could not leave the bootloader; unplug the cube and plug it back in",
            file=sys.stderr,
        )
    return rc


def _restore(chip: str, port: str, backup: Path, run) -> int:
    rc = int(run(_tool(chip, port, "write-flash", hex(NVS_OFFSET), str(backup))))
    if rc != 0:
        print("NVS restore failed; backup kept", file=sys.stderr)
        return rc or 1
    print(
        "NVS changed during write; restored the saved copy and stopped",
        file=sys.stderr,
    )
    return 1


def upgrade_image(image: bytes, port: str, chip: str, run) -> int:
    run_dir = _make_run_dir(port)
    backup = nvs_backup_path(run_dir, port)
    outcome = 1
    # The first read puts the chip in the ROM. Boot it again on every exit.
    spoke = False
    read_path = _read_nvs(chip, port, run_dir, run)
    spoke = True
    if read_path is None:
        print("failed to read NVS; not writing", file=sys.stderr)
    else:
        _keep_backup(read_path, backup)
        write_rc = _write_image(image, chip, port, run_dir, run)
        reread_path = _read_nvs(chip, port, run_dir, run)
        if reread_path is None:
            print("failed to re-read NVS; backup kept", file=sys.stderr)
            outcome = 1 if write_rc == 0 else write_rc
        else:
            try:
                same = _sha256(backup) == _sha256(reread_path)
            finally:
                _unlink(reread_path)
            if not same:
                outcome = _restore(chip, port, backup, run)
            else:
                _unlink(backup)
                outcome = write_rc
    if spoke:
        boot_rc = _boot_app(chip, port, run)
        if outcome == 0 and boot_rc != 0:
            outcome = boot_rc
    return outcome


def _default_run(cmd: list[str]) -> int:
    completed = subprocess.run(cmd, check=False)
    return int(completed.returncode)


def main(argv: list[str] | None = None, run=None) -> int:
    parser = argparse.ArgumentParser(
        description="Write a newer USB image and leave NVS in place. No erase."
    )
    parser.add_argument("--port", required=True)
    parser.add_argument("--chip", required=True)
    parser.add_argument("--image", required=True)
    args = parser.parse_args(argv)
    if run is None:
        run = _default_run

    # Reject the name before opening the port. A bad file must not write.
    name_error = image_name_error(args.image)
    if name_error is not None:
        print(name_error, file=sys.stderr)
        return 1
    path = resolve_image(args.image)
    if path is None:
        print(
            f"Firmware file not found: {args.image} (also tried build/)",
            file=sys.stderr,
        )
        return 1

    image = path.read_bytes()
    found = nvs_partition(image)
    if found != (NVS_OFFSET, NVS_SIZE):
        print("this image cannot keep the saved pairing data", file=sys.stderr)
        return 1
    if not app_is_esp32s3(image):
        print(
            "image is not an ESP32-S3 application (magic 0xE9, chip id 9)",
            file=sys.stderr,
        )
        return 1
    if not app_span_ok(image):
        print("application image is shorter than 256 KiB; not writing", file=sys.stderr)
        return 1
    port = args.port
    # A stand-in runner must not open the real cube.
    if run is _default_run:
        rom = enter_rom(port)
        if rom is None:
            return 1
        port = rom
    return upgrade_image(image, port, args.chip, run)


if __name__ == "__main__":
    sys.exit(main())
