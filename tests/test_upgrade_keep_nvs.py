"""USB image upgrade that leaves the 16 KB NVS partition in place."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import stat
import struct
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "upgrade_keep_nvs.py"
NVS_SIZE = 0x4000
MIN_APP_BYTES = 0x40000


def _load():
    spec = importlib.util.spec_from_file_location("upgrade_keep_nvs", SCRIPT)
    if spec is None or spec.loader is None:
        raise AssertionError(f"missing {SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _part_entry(offset: int, size: int, label: bytes = b"nvs") -> bytes:
    raw = struct.pack("<HBBII", 0x50AA, 0x01, 0x02, offset, size)
    raw += label + b"\x00" * (16 - len(label))
    raw += struct.pack("<I", 0)
    return raw


def _image(
    *,
    nvs_offset: int = 0x9000,
    nvs_size: int = NVS_SIZE,
    chip: int = 9,
    app_bytes: int = MIN_APP_BYTES,
) -> bytes:
    buf = bytearray(0x10000 + app_bytes)
    buf[0x8000 : 0x8000 + 32] = _part_entry(nvs_offset, nvs_size)
    buf[0x10000] = 0xE9
    buf[0x10000 + 12] = chip
    return bytes(buf)


def _nvs_bytes() -> bytes:
    return bytes((index * 17 + 3) & 0xFF for index in range(NVS_SIZE))


def _same(left: bytes, right: bytes) -> bool:
    return (
        len(left) == len(right) == NVS_SIZE
        and hashlib.sha256(left).digest() == hashlib.sha256(right).digest()
    )


class FakeRunner:
    def __init__(self, nvs: bytes, *, fail_read: bool = False, reread: bytes | None = None):
        self.nvs = nvs
        self.reread = nvs if reread is None else reread
        self.fail_read = fail_read
        self.cmds: list[list[str]] = []
        self.writes: list[tuple[int, bytes]] = []
        self._reads = 0

    def __call__(self, cmd: list[str]) -> int:
        self.cmds.append(list(cmd))
        if "read-flash" in cmd:
            self._reads += 1
            if self.fail_read and self._reads == 1:
                return 1
            data = self.nvs if self._reads == 1 else self.reread
            Path(cmd[-1]).write_bytes(data)
            return 0
        if "write-flash" in cmd:
            index = cmd.index("write-flash") + 1
            while index < len(cmd):
                addr = int(cmd[index], 0)
                blob = Path(cmd[index + 1]).read_bytes()
                self.writes.append((addr, blob))
                index += 2
            return 0
        return 0


def _invoke(module, image_path: Path, runner: FakeRunner, port: str = "/dev/ttyACM0") -> int:
    return module.main(
        ["--port", port, "--chip", "esp32s3", "--image", str(image_path)],
        run=runner,
    )


def _write_groups(cmds: list[list[str]]) -> list[list[int]]:
    groups: list[list[int]] = []
    for cmd in cmds:
        if "write-flash" not in cmd:
            continue
        index = cmd.index("write-flash") + 1
        addrs: list[int] = []
        while index < len(cmd):
            addrs.append(int(cmd[index], 0))
            index += 2
        groups.append(addrs)
    return groups


def _assert_no_erase(cmds: list[list[str]]) -> None:
    for cmd in cmds:
        for arg in cmd:
            assert "erase-flash" not in arg
            assert arg != "--erase-all"


def _after(cmd: list[str]) -> str:
    return cmd[cmd.index("--after") + 1]


def _assert_boots_last(cmds: list[list[str]]) -> None:
    """Flash commands stay in the ROM. The last command must start the app."""
    assert cmds
    for cmd in cmds[:-1]:
        assert _after(cmd) == "no-reset"
    boot = cmds[-1]
    assert _after(boot) == "watchdog-reset"
    assert "chip-id" in boot
    assert "write-flash" not in boot
    assert "read-flash" not in boot


def _use_run_temp(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))


def test_refuses_app_slot_and_other_names(tmp_path: Path, capsys) -> None:
    module = _load()
    runner = FakeRunner(_nvs_bytes())
    good = _image()
    app_slot = tmp_path / "esp32_s3_flipbuddy_0.2.3-ota-app.bin"
    plain = tmp_path / "esp32_s3_flipbuddy_0.2.3.bin"
    app_slot.write_bytes(good)
    plain.write_bytes(good)
    assert _invoke(module, app_slot, runner) != 0
    assert "name ends with -ota-app.bin" in capsys.readouterr().err
    assert _invoke(module, plain, runner) != 0
    assert "image name must end with -ota.bin" in capsys.readouterr().err
    assert _write_groups(runner.cmds) == []
    _assert_no_erase(runner.cmds)


def test_nvs_read_failure_does_not_write(tmp_path: Path, monkeypatch) -> None:
    module = _load()
    _use_run_temp(monkeypatch, tmp_path)
    image_path = tmp_path / "esp32_s3_flipbuddy_0.2.3-ota.bin"
    image_path.write_bytes(_image())
    runner = FakeRunner(_nvs_bytes(), fail_read=True)
    assert _invoke(module, image_path, runner) == 1
    assert any("read-flash" in cmd for cmd in runner.cmds)
    assert _write_groups(runner.cmds) == []
    _assert_no_erase(runner.cmds)
    _assert_boots_last(runner.cmds)


def test_partition_nvs_must_match_layout(tmp_path: Path, capsys) -> None:
    module = _load()
    image_path = tmp_path / "moved-nvs-ota.bin"
    image_path.write_bytes(_image(nvs_offset=0x5000))
    runner = FakeRunner(_nvs_bytes())
    assert _invoke(module, image_path, runner) == 1
    assert _write_groups(runner.cmds) == []
    _assert_no_erase(runner.cmds)
    captured = capsys.readouterr()
    assert "this image cannot keep the saved pairing data" in captured.err


def test_app_header_chip_must_be_esp32s3(tmp_path: Path) -> None:
    module = _load()
    image_path = tmp_path / "wrong-chip-ota.bin"
    image_path.write_bytes(_image(chip=0))
    runner = FakeRunner(_nvs_bytes())
    assert _invoke(module, image_path, runner) == 1
    assert _write_groups(runner.cmds) == []
    _assert_no_erase(runner.cmds)


def test_short_app_does_not_write(tmp_path: Path) -> None:
    module = _load()
    image_path = tmp_path / "short-header-ota.bin"
    image_path.write_bytes(_image(app_bytes=13))
    runner = FakeRunner(_nvs_bytes())
    assert _invoke(module, image_path, runner) != 0
    assert _write_groups(runner.cmds) == []
    _assert_no_erase(runner.cmds)


def test_failed_read_keeps_existing_backup(tmp_path: Path, monkeypatch) -> None:
    module = _load()
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    run_dir.chmod(0o700)
    port = "/dev/ttyACM0"
    backup = module.nvs_backup_path(run_dir, port)
    good = _nvs_bytes()
    backup.write_bytes(good)
    backup.chmod(0o600)
    before = hashlib.sha256(good).digest()
    monkeypatch.setattr(tempfile, "mkdtemp", lambda *args, **kwargs: str(run_dir))
    image_path = tmp_path / "esp32_s3_flipbuddy_0.2.3-ota.bin"
    image_path.write_bytes(_image())
    runner = FakeRunner(good, fail_read=True)
    assert _invoke(module, image_path, runner, port) != 0
    assert backup.stat().st_size == NVS_SIZE
    assert hashlib.sha256(backup.read_bytes()).digest() == before
    assert _write_groups(runner.cmds) == []


def test_running_app_port_is_not_opened_by_the_flasher() -> None:
    module = _load()
    assert module.flasher_may_open("4001") is False


def test_abandon_serial_does_not_call_close() -> None:
    """close() hangs after bootloader() drops USB. Drop the fd instead."""
    module = _load()
    read_fd, write_fd = os.pipe()

    def explode() -> None:
        raise AssertionError("serial close")

    handle = type("H", (), {"fd": write_fd, "is_open": True, "close": staticmethod(explode)})()
    module._abandon_serial(handle)
    assert handle.is_open is False
    assert handle.fd is None
    with pytest.raises(OSError):
        os.close(write_fd)
    os.close(read_fd)


def _patch_usb(monkeypatch, module, devices: dict[str, tuple[str, str]]):
    monkeypatch.setattr(module, "_iter_acm_ports", lambda: list(devices))
    monkeypatch.setattr(module, "_usb_pid", lambda port: devices[port][0])
    monkeypatch.setattr(module, "_usb_serial", lambda port: devices[port][1])
    monkeypatch.setattr(module.time, "sleep", lambda _seconds: None)


def test_enter_rom_does_not_take_another_cubes_rom(monkeypatch) -> None:
    """A second cube already in the ROM must not be read or flashed."""
    module = _load()
    devices = {
        "/dev/ttyACM0": ("4001", "cube-a"),
        "/dev/ttyACM1": ("1001", "cube-b"),
    }
    _patch_usb(monkeypatch, module, devices)
    monkeypatch.setattr(module, "_request_bootloader", lambda port: True)
    calls = {"n": 0}

    def clock() -> float:
        calls["n"] += 1
        return 0.0 if calls["n"] < 4 else 100.0

    monkeypatch.setattr(module.time, "time", clock)
    assert module.enter_rom("/dev/ttyACM0") is None


def test_enter_rom_matches_app_serial_to_rom_mac(monkeypatch) -> None:
    """The app serial is the MAC plus zeros. The ROM prints the MAC with colons."""
    module = _load()
    devices = {
        "/dev/ttyACM0": ("4001", "24587cdb323c0000"),
    }

    def request(port: str) -> bool:
        devices["/dev/ttyACM0"] = ("1001", "24:58:7C:DB:32:3C")
        return True

    _patch_usb(monkeypatch, module, devices)
    monkeypatch.setattr(module, "_request_bootloader", request)
    assert module.enter_rom("/dev/ttyACM0") == "/dev/ttyACM0"


def test_enter_rom_follows_the_same_serial_to_a_new_tty(monkeypatch) -> None:
    module = _load()
    devices = {
        "/dev/ttyACM0": ("4001", "cube-a"),
        "/dev/ttyACM1": ("1001", "cube-b"),
    }

    def request(port: str) -> bool:
        assert port == "/dev/ttyACM0"
        devices["/dev/ttyACM2"] = ("1001", "cube-a")
        del devices["/dev/ttyACM0"]
        return True

    _patch_usb(monkeypatch, module, devices)
    monkeypatch.setattr(module, "_request_bootloader", request)
    assert module.enter_rom("/dev/ttyACM0") == "/dev/ttyACM2"


def test_enter_rom_stops_when_the_usb_serial_is_missing(monkeypatch) -> None:
    module = _load()
    monkeypatch.setattr(module, "_usb_pid", lambda port: "4001")
    monkeypatch.setattr(module, "_usb_serial", lambda port: None)

    def forbid(port: str) -> bool:
        raise AssertionError(port)

    monkeypatch.setattr(module, "_request_bootloader", forbid)
    assert module.enter_rom("/dev/ttyACM0") is None
    assert module.flasher_may_open(None) is False
    assert module.flasher_may_open("1001") is True


def test_plan_writes_stops_before_filesystem() -> None:
    module = _load()
    image = bytes(0x390000 + 16)
    assert module.plan_writes(image) == [
        (0x0, 0x9000),
        (0xD000, 0x3000),
        (0x10000, 0x380000),
    ]


def test_happy_path_writes_three_ranges_and_compares_nvs(
    tmp_path: Path, monkeypatch
) -> None:
    module = _load()
    _use_run_temp(monkeypatch, tmp_path)
    image = _image()
    image_path = tmp_path / "esp32_s3_flipbuddy_0.2.3-ota.bin"
    image_path.write_bytes(image)
    nvs = _nvs_bytes()
    runner = FakeRunner(nvs)
    port = "/dev/ttyACM0"
    assert _invoke(module, image_path, runner, port) == 0
    assert _write_groups(runner.cmds) == [[0x0, 0xD000, 0x10000]]
    assert runner.writes[0][1] == image[0x0:0x9000]
    assert runner.writes[1][1] == image[0xD000:0x10000]
    assert runner.writes[2][1] == image[0x10000:]
    _assert_no_erase(runner.cmds)
    _assert_boots_last(runner.cmds)
    reads = [cmd for cmd in runner.cmds if "read-flash" in cmd]
    assert len(reads) == 2
    for cmd in reads:
        index = cmd.index("read-flash")
        assert int(cmd[index + 1], 0) == 0x9000
        assert int(cmd[index + 2], 0) == NVS_SIZE
        assert cmd[cmd.index("--chip") + 1] == "esp32s3"
        assert cmd[cmd.index("--baud") + 1] == "115200"
        assert cmd[cmd.index("--before") + 1] == "no-reset"
        assert cmd[cmd.index("--port") + 1] == port
    read_path = Path(reads[0][-1])
    reread_path = Path(reads[1][-1])
    assert read_path != reread_path
    assert read_path.is_relative_to(tmp_path)
    run_dir = read_path.parent
    backup = module.nvs_backup_path(run_dir, port)
    assert "ttyACM0" in backup.name
    assert stat.S_IMODE(run_dir.stat().st_mode) == 0o700
    assert not backup.exists()
    assert not read_path.exists()
    assert not reread_path.exists()


def test_hash_mismatch_restores_backup_and_fails(tmp_path: Path, monkeypatch) -> None:
    module = _load()
    _use_run_temp(monkeypatch, tmp_path)
    image_path = tmp_path / "esp32_s3_flipbuddy_0.2.3-ota.bin"
    image_path.write_bytes(_image())
    nvs = _nvs_bytes()
    changed = bytes([nvs[0] ^ 0xFF]) + nvs[1:]
    runner = FakeRunner(nvs, reread=changed)
    port = "/dev/ttyUSB1"
    assert _invoke(module, image_path, runner, port) == 1
    assert _write_groups(runner.cmds) == [[0x0, 0xD000, 0x10000], [0x9000]]
    _assert_no_erase(runner.cmds)
    _assert_boots_last(runner.cmds)
    restored = runner.writes[-1]
    assert restored[0] == 0x9000
    assert _same(restored[1], nvs)
    reads = [cmd for cmd in runner.cmds if "read-flash" in cmd]
    read_path = Path(reads[0][-1])
    backup = module.nvs_backup_path(read_path.parent, port)
    assert "ttyUSB1" in backup.name
    assert backup.is_relative_to(tmp_path)
    assert stat.S_IMODE(backup.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert backup.is_file()
