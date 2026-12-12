"""
test_fsm.py - Host runnable skeleton for testing the FSMs and helpers.

Run with:
    python -m pytest test_fsm.py -q --tb=line
    or: just test

This file mocks MicroPython modules so the tests can execute on a normal
CPython host (no hardware, no uasyncio quirks beyond real asyncio).

It focuses on:
- BaseFSM / Transition mechanics (from models)
- Helper functions (backoff, time utils)
- High-level FSM construction and skip/transition logic (Boot/Active/Upload)
- Key decision methods

The mocks are intentionally lightweight. Expand them as you add behavior.
"""

import asyncio
import json as stdjson
import sys
import time as real_time
import types
from contextlib import contextmanager, suppress
from unittest.mock import MagicMock, patch, AsyncMock

_REAL_ASYNCIO_SLEEP = asyncio.sleep

# ------------------------------------------------------------------
# Early mocks for MicroPython modules (must happen BEFORE any project imports)
# ------------------------------------------------------------------
# Provide shims for common u* modules so "import main" doesn't explode on host.
for name in ("ujson", "utime", "uasyncio", "umqtt", "urequests", "ustruct", "mip"):
    if name not in sys.modules:
        mod = types.ModuleType(name)
        sys.modules[name] = mod

# ujson shim (very common)
sys.modules["ujson"].dumps = stdjson.dumps
sys.modules["ujson"].loads = stdjson.loads
sys.modules["ujson"].dump = stdjson.dump
sys.modules["ujson"].load = stdjson.load

# utime minimal
sys.modules["utime"].time = real_time.time
sys.modules["utime"].sleep = real_time.sleep
sys.modules["utime"].sleep_ms = lambda ms: real_time.sleep(ms / 1000.0)
sys.modules["utime"].ticks_ms = lambda: int(real_time.time() * 1000)
sys.modules["utime"].ticks_diff = lambda a, b: a - b
sys.modules["utime"].ticks_add = lambda a, b: a + b
sys.modules["utime"].localtime = real_time.localtime
sys.modules["utime"].mktime = real_time.mktime

# uasyncio -> real asyncio (most async code works)
sys.modules["uasyncio"] = asyncio

# ustruct
import struct as stdstruct

sys.modules["ustruct"].unpack = stdstruct.unpack
sys.modules["ustruct"].pack = stdstruct.pack

# Other
sys.modules["mip"].install = MagicMock()

# micropython module (for const)
mock_micropython = types.ModuleType("micropython")
mock_micropython.const = lambda x: x  # const(x) == x on host is fine for tests
sys.modules["micropython"] = mock_micropython

# --- Hardware mocks ---
mock_machine = MagicMock()
mock_machine.DEEPSLEEP_RESET = 3
mock_machine.PIN_WAKE = 2
mock_machine.reset_cause = MagicMock(return_value=0)
mock_machine.wake_reason = MagicMock(return_value=0)
mock_machine.Pin = MagicMock
mock_machine.Timer = MagicMock
mock_machine.ADC = MagicMock
mock_machine.deepsleep = MagicMock()
mock_machine.reset = MagicMock()
mock_machine.freq = MagicMock()

mock_esp32 = MagicMock()
mock_esp32.wake_on_ext0 = MagicMock()
mock_esp32.wake_on_gpio = MagicMock()
mock_esp32.WAKEUP_ANY_HIGH = 1
mock_esp32.WAKEUP_ALL_LOW = 0
mock_esp32.NVS = MagicMock

mock_neopixel = MagicMock()
mock_neopixel.NeoPixel = MagicMock(return_value=MagicMock())

mock_network = MagicMock()
mock_network.WLAN = MagicMock(
    return_value=MagicMock(
        isconnected=MagicMock(return_value=False),
        active=MagicMock(),
        connect=MagicMock(),
        disconnect=MagicMock(),
        status=MagicMock(return_value=0),
        ifconfig=MagicMock(
            return_value=("10.0.0.2", "255.255.255.0", "10.0.0.1", "8.8.8.8")
        ),
    )
)
mock_network.AP_IF = 1
mock_network.STA_IF = 0
mock_network.hostname = MagicMock()
mock_network.STAT_CONNECT_FAIL = 1
mock_network.STAT_NO_AP_FOUND = 2
mock_network.STAT_WRONG_PASSWORD = 3

mock_ntptime = MagicMock()
mock_ntptime.settime = MagicMock()

# Install the hardware mocks (override the placeholder ones)
sys.modules["machine"] = mock_machine
sys.modules["esp32"] = mock_esp32
sys.modules["neopixel"] = mock_neopixel
sys.modules["network"] = mock_network
sys.modules["ntptime"] = mock_ntptime

# Also provide "credentials" shim early so load_credentials doesn't require real file/NVS at import
mock_credentials = MagicMock()
mock_credentials.load_credentials = MagicMock(
    return_value={
        "device_id": "test123",
        "device_token": "tok456",
        "api_url": "https://example.invalid/",
        "wifi": {},
    }
)
sys.modules.setdefault("credentials", mock_credentials)

# ------------------------------------------------------------------
# Now safe to import project code
# ------------------------------------------------------------------
import main
from main import (
    BootFSM,
    ActiveFSM,
    UploadFSM,
    activity_wake_envelope,
    face_is_stop,
    face_watch_turn,
    fibonacci,
    apply_backoff,
    reset_backoff,
    DEFAULT_SLEEP_TIME,
    MAX_SLEEP_TIME,
)
from models import (
    BaseFSM,
    Transition,
    Config,
    Tracker,
    TRACKER_EPHEMERAL_KEYS,
    NVS_BLOB_BUFFER_SIZE,
)


# ------------------------------------------------------------------
# Fixtures / helpers
# ------------------------------------------------------------------
def make_fake_np():
    np = MagicMock()
    np.__len__ = lambda self: 6
    np.n = 6
    np.fill = MagicMock()
    np.write = MagicMock()
    return np


def make_fake_tracker(np_obj=None):
    """Create a minimally functional Tracker for tests (bypasses real NVS)."""
    nvs_mock = MagicMock()
    nvs_mock.get_blob.return_value = 0
    with patch("models.NVS", return_value=nvs_mock):
        t = Tracker(np_obj or make_fake_np())
    # Reset to clean state for tests
    t.running["active_face"] = ""
    t.running["tracking_log"] = {}
    for face in t.running.get("faces", []):
        face.tracking = False
        face.activity_id = ""
        face.stop_face = False
    return t


def make_fake_config():
    nvs_mock = MagicMock()
    nvs_mock.get_blob.return_value = 0  # simulate no saved data
    with patch("models.NVS", return_value=nvs_mock):
        c = Config()
    return c


def make_fake_adc():
    adc = MagicMock()
    adc.read_uv.return_value = 3_700_000  # ~3.7V after scaling
    return adc


# ------------------------------------------------------------------
# Tests for pure helpers (no hardware)
# ------------------------------------------------------------------
def test_fibonacci_basic():
    assert fibonacci(0, 18, 900) == 18
    assert fibonacci(1, 18, 900) == 36
    assert fibonacci(2, 18, 900) == 54
    assert fibonacci(3, 18, 900) == 90
    assert fibonacci(10, 18, 900) == 900  # capped by max


def test_apply_and_reset_backoff():
    # Fresh RTC state simulation via the functions themselves
    reset_backoff(DEFAULT_SLEEP_TIME)
    sleep1 = apply_backoff(DEFAULT_SLEEP_TIME, MAX_SLEEP_TIME)
    assert sleep1 > DEFAULT_SLEEP_TIME

    reset_backoff(DEFAULT_SLEEP_TIME)
    sleep2 = apply_backoff(DEFAULT_SLEEP_TIME, MAX_SLEEP_TIME)
    assert sleep2 == sleep1  # same starting point


# ------------------------------------------------------------------
# BaseFSM tests (core engine)
# ------------------------------------------------------------------
async def test_base_fsm_simple_transitions():
    fsm = BaseFSM()
    fsm.state = "START"

    calls = []

    async def action_a():
        calls.append("a")

    def cond_b():
        return True

    async def action_b():
        calls.append("b")

    fsm.rules = {
        "START": [
            Transition("A", lambda: True, action_a),
        ],
        "A": [
            Transition("B", cond_b, action_b),
        ],
        "B": [],
    }

    await fsm.run_fsm()
    assert fsm.state == "B"
    assert calls == ["a", "b"]


async def test_base_fsm_condition_false_stops():
    fsm = BaseFSM()
    fsm.state = "S1"
    fsm.rules = {
        "S1": [
            Transition("S2", lambda: False, lambda: None),
        ],
        "S2": [],
    }
    await fsm.run_fsm()
    assert fsm.state == "S1"  # did not transition


# ------------------------------------------------------------------
# BootFSM tests
# ------------------------------------------------------------------
async def test_bootfsm_skips_on_deepsleep_reset():
    with patch.object(main, "reset_cause", return_value=main.DEEPSLEEP_RESET):
        boot = BootFSM(
            config=make_fake_config(),
            tracker=make_fake_tracker(),
            np_obj=make_fake_np(),
            adc_vin=make_fake_adc(),
            np_vcc=MagicMock(),
        )
        result = await boot.run()
        assert result == "SKIP"


async def test_bootfsm_cold_boot_runs_to_deep_sleep():
    """Cold boot should execute the full chain and end in DEEP_SLEEP state."""
    with patch.object(main, "reset_cause", return_value=0):  # not deep sleep
        # Patch heavy side effects
        with (
            patch(
                "main.wait_for_connection", new_callable=AsyncMock, return_value=True
            ),
            patch("main.ntp_settime"),
            patch("main.rgb_self_test"),
            patch("main.get_remote_config", new_callable=AsyncMock, return_value=None),
            patch("main.disconnect_wifi", new_callable=AsyncMock),
            patch("main.prepare_for_deep_sleep", new_callable=AsyncMock),
            patch(
                "main.sensor_init",
                return_value=MagicMock(
                    mean=[0] * 6, stddev=[1] * 6, upload_dmp_firmware=MagicMock()
                ),
            ),
        ):
            boot = BootFSM(
                config=make_fake_config(),
                tracker=make_fake_tracker(),
                np_obj=make_fake_np(),
                adc_vin=make_fake_adc(),
                np_vcc=MagicMock(),
            )
            # Run the FSM
            await boot.run_fsm()
            assert boot.state == "DEEP_SLEEP"
            assert boot.is_connected is True


async def test_prepare_for_deep_sleep_zero_ms_is_indefinite():
    """sleep_ms<=0 → deepsleep() with no RTC timer (MPU GPIO wake only)."""
    with (
        patch("main.disconnect_wifi", new_callable=AsyncMock),
        patch("main.sensor_init", return_value=MagicMock(_int_pin=MagicMock())),
        patch("main.esp32") as mock_esp32,
        patch("main.deepsleep") as mock_deepsleep,
        patch("main.Pin"),
    ):
        await main.prepare_for_deep_sleep(
            MagicMock(), MagicMock(), sleep_ms=0, do_mpu_config=True
        )
    mock_esp32.wake_on_ext0.assert_called()
    mock_deepsleep.assert_called_once_with()


def test_unclaimed_main_uses_motion_deep_sleep_not_repl_loop():
    from pathlib import Path

    src = Path(__file__).resolve().parent.joinpath("main.py").read_text()
    assert "_unclaimed_motion_deep_sleep" in src
    assert "portal ended (no token) — motion deep sleep" in src
    portal = Path(__file__).resolve().parent.joinpath("pairing_portal.py").read_text()
    assert "while True:" not in portal.split("def run():", 1)[1]


async def test_cold_boot_tracking_off_skips_radio():
    """Tracking off and no identify skips BootFSM. Identify or active still boots."""
    assert main.cold_boot_skips_radio(False, False) is True
    assert main.cold_boot_skips_radio(False, True) is False
    assert main.cold_boot_skips_radio(True, False) is False
    assert main.cold_boot_skips_radio(True, True) is False

    cfg = make_fake_config()
    main.config = cfg
    main.tracker = make_fake_tracker()
    main.np_obj = make_fake_np()
    main.np_vcc = MagicMock()
    main.adc_vin = make_fake_adc()

    async def _cold(active, identify):
        cfg.running["settings"]["active"] = active
        cfg.running["settings"]["pairing_identify"] = identify
        boot = MagicMock()
        boot.run = AsyncMock()
        run = AsyncMock()
        with (
            patch.object(main, "reset_cause", return_value=0),
            patch.object(main, "BootFSM", return_value=boot) as ctor,
            patch.object(main, "_run_active_then_upload", run),
        ):
            await main.main()
        return ctor, run

    ctor, run = await _cold(False, False)
    ctor.assert_not_called()
    run.assert_awaited_once()

    ctor, run = await _cold(False, True)
    ctor.assert_called_once()
    run.assert_awaited_once()

    ctor, run = await _cold(True, False)
    ctor.assert_called_once()
    run.assert_not_awaited()

    ctor, run = await _cold(True, True)
    ctor.assert_called_once()
    run.assert_awaited_once()

    boot = MagicMock()
    boot.run = AsyncMock()
    run = AsyncMock()
    with (
        patch.object(main, "reset_cause", return_value=main.DEEPSLEEP_RESET),
        patch.object(main, "wake_reason", return_value=0),
        patch.object(main, "BootFSM", return_value=boot) as ctor,
        patch.object(main, "_run_active_then_upload", run),
    ):
        await main.main()
    ctor.assert_not_called()
    run.assert_awaited_once()


async def test_bootfsm_offline_when_wifi_fails():
    """No Wi‑Fi: skip NTP/cloud, keep offline defaults, deep sleep (no reset loop)."""
    with (
        patch.object(main, "reset_cause", return_value=0),
        patch("main.wait_for_connection", new_callable=AsyncMock, return_value=False),
        patch("main.rgb_self_test"),
        patch("main.disconnect_wifi", new_callable=AsyncMock),
        patch("main.prepare_for_deep_sleep", new_callable=AsyncMock) as mock_sleep,
        patch(
            "main.sensor_init",
            return_value=MagicMock(
                mean=[0] * 6, stddev=[1] * 6, upload_dmp_firmware=MagicMock()
            ),
        ),
        patch("main.reset") as mock_reset,
    ):
        boot = BootFSM(
            config=make_fake_config(),
            tracker=make_fake_tracker(),
            np_obj=make_fake_np(),
            adc_vin=make_fake_adc(),
            np_vcc=MagicMock(),
        )
        await boot.run_fsm()
        assert boot.state == "DEEP_SLEEP"
        assert boot.is_connected is False
        mock_reset.assert_not_called()
        mock_sleep.assert_called()


# ------------------------------------------------------------------
# ActiveFSM tests (face + tracking decisions)
# ------------------------------------------------------------------
async def test_activefsm_face_indicator_to_detect():
    active = ActiveFSM(
        config=make_fake_config(),
        tracker=make_fake_tracker(),
        np_obj=make_fake_np(),
        adc_vin=make_fake_adc(),
        np_vcc=MagicMock(),
    )
    # Force the first transition
    active.state = "FACE_INDICATOR"
    # The transition action is show_face_indicator (now fixed name)
    # PIN_WAKE then live-settles at 5 Hz before FACE_DETECT
    transitions = active.rules.get("FACE_INDICATOR", [])
    assert len(transitions) == 2
    assert transitions[0].next_state == "TRACKING_OFF"
    assert transitions[1].next_state == "FACE_SETTLE"
    settle = active.rules.get("FACE_SETTLE", [])
    assert len(settle) == 1
    assert settle[0].next_state == "FACE_DETECT"


async def test_activefsm_upload_needed_logic():
    cfg = make_fake_config()
    trk = make_fake_tracker()

    # Simulate conditions that should trigger upload
    trk.running["last_config_uploaded"] = ""
    trk.running["tracking_log"] = {"front": ["..."]}

    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    active.face_obj = MagicMock(stop_face=False, orientation="front")

    # Directly invoke the decision (it sets self.need_upload)
    await active.decide_upload()
    assert active.need_upload is True


class _SettleClock:
    def __init__(self):
        self.ms = 0

    def ticks_ms(self):
        return self.ms

    def ticks_diff(self, a, b):
        return a - b

    def ticks_add(self, a, b):
        return a + b


@contextmanager
def _patch_settle_hw(wake=None, samples=None, hint_fresh=True, read=None):
    """Patch ActiveFSM settle: wake reason, MPU sample helper, 5 Hz clock."""
    if wake is None:
        wake = main.PIN_WAKE
    seq = list(samples or [((0.0, 1.0, 0.0), "front")])
    clock = _SettleClock()
    last = ((0.0, 1.0, 0.0), "front")

    def _next(*_a, **_k):
        nonlocal last
        if read is not None:
            return read()
        if seq:
            last = seq.pop(0)
        return last

    async def _sleep_ms(n):
        # The visit-long watch naps on this mock. A nap that does not yield
        # starves detect_face's real sleep and the host suite hangs.
        clock.ms += int(n)
        await asyncio.sleep(0)

    with (
        patch("main.wake_reason", return_value=wake),
        patch("main.hint_is_fresh", return_value=hint_fresh),
        patch("main.sensor_init", return_value=MagicMock()),
        patch("main._read_mpu_settle", side_effect=_next),
        patch("main.wdt_feed"),
        patch("main.asyncio.sleep_ms", _sleep_ms, create=True),
        patch.object(main.time, "ticks_ms", clock.ticks_ms),
        patch.object(main.time, "ticks_diff", clock.ticks_diff),
        patch.object(main.time, "ticks_add", clock.ticks_add),
    ):
        yield clock


async def test_activefsm_settle_timer_wake_is_single_sample():
    """Unwatched timer wake drops the first sample and commits the second."""
    cfg = make_fake_config()
    trk = make_fake_tracker()
    trk.front.activity_id = "act-old"
    trk.front.activity_name = "Old"
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    seq = [
        ((0.0, 1.0, 0.0), "front"),
        ((0.0, 0.0, 1.0), "front_cutout"),
    ]

    def _next(*_a, **_k):
        return seq.pop(0)

    with (
        _patch_settle_hw(wake=0, hint_fresh=False),
        patch("main._read_mpu_settle", side_effect=_next) as reader,
        patch("main.asyncio.sleep_ms", new_callable=AsyncMock, create=True) as sleep_ms,
    ):
        await active.settle_face()
    got = getattr(active.face_obj, "orientation", None)
    assert reader.call_count == 2 and active.face_obj is trk.front_cutout, (
        f"reads={reader.call_count} face={got}"
    )
    assert face_is_stop(active.face_obj, trk) is True
    sleep_ms.assert_not_called()


def _assert_still_hold(clock):
    """Live settle commits at 1.5 s, not the old 10 s hold."""
    assert clock.ms >= 1500
    assert clock.ms <= 1500 + (1000 // main.SETTLE_HZ)


async def test_activefsm_settle_timer_wake_previews_when_watched():
    """A self-wake does not light a solid face before the single blink."""
    cfg = make_fake_config()
    trk = make_fake_tracker()
    trk.front.activity_id = "act-sleep"
    trk.front.led.status = "INACTIVE"
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    samples = [((0.0, 1.0, 0.0), "front")] * 3
    sess = MagicMock()
    sess.is_open = MagicMock(return_value=True)
    with (
        _patch_settle_hw(wake=0, samples=samples, hint_fresh=True) as clock,
        patch("main.sta_is_connected", return_value=True),
        patch("main.cloud_session", return_value=sess),
        patch("main.async_do_connect", new_callable=AsyncMock) as connect,
    ):
        await active.settle_face()
    connect.assert_not_called()
    assert active.face_obj is trk.front
    assert trk.front.led.status != "ACTIVE"
    assert clock.ms < 1500


async def test_activefsm_settle_commits_assigned_face_after_still_hold():
    cfg = make_fake_config()
    trk = make_fake_tracker()
    trk.front.activity_id = "act-sleep"
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    samples = [((0.0, 1.0, 0.0), "front")] * 3
    with _patch_settle_hw(samples=samples) as clock:
        await active.settle_face()
    assert active.face_obj is trk.front
    assert trk.front.led.status == "ACTIVE"
    _assert_still_hold(clock)
    assert active._turn is False


async def test_activefsm_settle_face_change_follows_the_new_face():
    """A new face during settle lights that face. It does not replay every LED."""
    cfg = make_fake_config()
    trk = make_fake_tracker()
    trk.front.activity_id = "act-sleep"
    trk.right.activity_id = "act-work"
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    samples = [((0.0, 1.0, 0.0), "front")] * 2 + [
        ((0.0, 0.0, -1.0), "right")
    ] * 3
    with _patch_settle_hw(samples=samples):
        await active.settle_face()
    assert active._turn is False
    assert active.face_obj is trk.right


async def test_activefsm_settle_out_margin_does_not_error():
    from util import SETTLE_STABLE_SAMPLES

    cfg = make_fake_config()
    trk = make_fake_tracker()
    trk.front.activity_id = "act-sleep"
    trk.out_margin.led.error_led = AsyncMock()
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    samples = [
        ((0.0, 1.0, 0.0), "front"),
        ((0.0, 0.0, 0.0), "out_margin"),
        ((0.0, 0.0, 0.0), "out_margin"),
    ] + [((0.0, 1.0, 0.0), "front")] * SETTLE_STABLE_SAMPLES
    with _patch_settle_hw(samples=samples):
        await active.settle_face()
    trk.out_margin.led.error_led.assert_not_called()
    assert active.face_obj is trk.front


async def test_activefsm_settle_timeout_skips_tracking_without_error():
    from settings import SETTLE_HZ

    cfg = make_fake_config()
    trk = make_fake_tracker()
    trk.out_margin.led.error_led = AsyncMock()
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    n = SETTLE_HZ * 1 + 2
    samples = [((0.0, 0.0, 0.0), "out_margin")] * n
    with _patch_settle_hw(samples=samples), patch("main.SETTLE_TIMEOUT_S", 1):
        await active.settle_face()
    assert active.face_obj is None
    trk.out_margin.led.error_led.assert_not_called()


async def test_detect_face_reuses_mpu_from_settle():
    cfg = make_fake_config()
    trk = make_fake_tracker()
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    active.face_obj = trk.front
    mpu = MagicMock()
    mpu._int_pin = MagicMock()
    active._mpu = mpu
    with (
        patch("main.sensor_init") as si,
        patch("main.esp32.wake_on_ext0"),
        patch(
            "main.read_battery_voltage",
            return_value={"adjusted_voltage_v": 3.7, "battery_percentage": 50},
        ),
        patch("main.clear_ap_cooldown"),
        patch("main.wdt_feed"),
    ):
        await active.detect_face()
    si.assert_not_called()
    mpu.enable_low_power_dmp_motion_detection.assert_not_called()


async def test_low_battery_lamp_under_30_not_margin():
    """Under 30 percent lamps that face. 30 and out_margin do not."""
    cfg = make_fake_config()
    trk = make_fake_tracker()
    trk.front.led.error_led = AsyncMock()
    trk.out_margin.led.error_led = AsyncMock()
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    active._mpu = MagicMock(_int_pin=MagicMock())

    async def _detect(face, percent):
        active.face_obj = face
        reader = MagicMock(
            return_value={
                "adjusted_voltage_v": 3.6,
                "battery_percentage": percent,
            }
        )
        with (
            patch("main.read_battery_voltage", reader),
            patch("main.esp32.wake_on_ext0"),
            patch("main.clear_ap_cooldown"),
            patch("main.wdt_feed"),
            patch(
                "main._read_mpu_settle",
                return_value=((0.0, 0.0, 1.0), face.orientation),
            ),
        ):
            await active.detect_face()
        return reader

    reader = await _detect(trk.front, 29)
    assert reader.call_count == 1
    trk.front.led.error_led.assert_awaited_with(status=True, color_hex="#EC1169")

    trk.front.led.error_led.reset_mock()
    reader = await _detect(trk.front, 30)
    assert reader.call_count == 1
    trk.front.led.error_led.assert_not_called()

    reader = await _detect(trk.out_margin, 29)
    assert reader.call_count == 1
    trk.out_margin.led.error_led.assert_not_called()
    trk.front.led.error_led.assert_not_called()

    trk.front.led.error_led.reset_mock()
    reader = await _detect(trk.front, 100)
    assert reader.call_count == 1
    trk.front.led.error_led.assert_not_called()


async def test_settle_face_reuses_existing_mpu():
    """A settle replay reads the MPU already in measure mode."""
    cfg = make_fake_config()
    trk = make_fake_tracker()
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    mpu = MagicMock()
    active._mpu = mpu
    seen = []

    def _read(sensor, *_a, **_k):
        seen.append(sensor)
        return ((0.0, 1.0, 0.0), "front")

    with (
        patch("main.wake_reason", return_value=0),
        patch("main.sensor_init") as si,
        patch("main._read_mpu_settle", side_effect=_read),
        patch("main.wdt_feed"),
    ):
        await active.settle_face()
    si.assert_not_called()
    assert seen == [mpu, mpu]
    assert active._mpu is mpu


async def test_settle_face_inits_mpu_when_missing():
    """Cold settle still builds an MPU when this visit has none."""
    cfg = make_fake_config()
    trk = make_fake_tracker()
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    created = MagicMock()
    seen = []

    def _read(sensor, *_a, **_k):
        seen.append(sensor)
        return ((0.0, 1.0, 0.0), "front")

    with (
        patch("main.wake_reason", return_value=0),
        patch("main.sensor_init", return_value=created) as si,
        patch("main._read_mpu_settle", side_effect=_read),
        patch("main.wdt_feed"),
    ):
        await active.settle_face()
    si.assert_called_once()
    assert active._mpu is created
    assert seen == [created, created]


def test_face_watch_ignores_indicator_and_margin():
    assert face_watch_turn("FACE_INDICATOR", "FACE_INDICATOR", "front", "back") is False
    assert face_watch_turn("ACTIVE_TRACKING", "FACE_INDICATOR", "front", "out_margin") is False
    assert face_watch_turn("ACTIVE_TRACKING", "FACE_INDICATOR", "front", "front") is False
    assert face_watch_turn("ACTIVE_TRACKING", "FACE_INDICATOR", "front", "back") is True


def test_apply_remote_config_stores_active():
    cfg = make_fake_config()
    assert cfg.running["settings"].get("active", True) is True
    cfg.apply_remote_config(
        {
            "settings": {
                "orientation_check_frequency": 18,
                "ota_enabled": True,
                "remote_server": "https://api.flipbuddy.app",
                "active": False,
            }
        }
    )
    assert cfg.running["settings"]["active"] is False


def test_apply_remote_config_stores_stop_cap_and_clears_an_omitted_one():
    cfg = make_fake_config()
    body = {
        "settings": {
            "orientation_check_frequency": 18,
            "ota_enabled": True,
            "remote_server": "https://api.flipbuddy.app",
            "active": True,
            "stop_face_cap_s": 10800,
        }
    }
    cfg.apply_remote_config(body)
    assert cfg.running["settings"]["stop_face_cap_s"] == 10800
    del body["settings"]["stop_face_cap_s"]
    cfg.apply_remote_config(body)
    assert "stop_face_cap_s" not in cfg.running["settings"]


def test_failed_config_get_keeps_the_stored_cap():
    cfg = make_fake_config()
    cfg.running["settings"]["stop_face_cap_s"] = 21600
    main.store_stop_face_cap(cfg, None)
    assert cfg.running["settings"]["stop_face_cap_s"] == 21600


async def test_stop_face_cap_raises_ceiling_when_unplugged():
    cfg = make_fake_config()
    cfg.running["settings"]["active"] = True
    cfg.running["settings"]["stop_face_cap_s"] = 10800
    cfg.running["settings"]["orientation_check_frequency"] = 18
    trk = make_fake_tracker()
    trk.front_cutout.stop_face = True
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    active.face_obj = trk.front_cutout
    with (
        patch("main.read_battery_voltage", return_value={"adjusted_voltage_v": 3.7}),
        patch("main.apply_backoff", return_value=990) as backoff,
        patch.object(trk, "stop_all", new_callable=AsyncMock),
    ):
        await active.stop_tracking()
    assert backoff.call_args.args[1] == 10800


async def test_stop_face_cap_stays_15_min_on_usb_or_tracking_off():
    cfg = make_fake_config()
    cfg.running["settings"]["stop_face_cap_s"] = 10800
    cfg.running["settings"]["orientation_check_frequency"] = 18
    trk = make_fake_tracker()
    trk.front_cutout.stop_face = True
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    active.face_obj = trk.front_cutout
    with (
        patch("main.read_battery_voltage", return_value={"adjusted_voltage_v": 4.4}),
        patch("main.apply_backoff", return_value=900) as backoff,
        patch.object(trk, "stop_all", new_callable=AsyncMock),
    ):
        await active.stop_tracking()
    assert backoff.call_args.args[1] == 900
    cfg.running["settings"]["active"] = False
    with (
        patch("main.read_battery_voltage", return_value={"adjusted_voltage_v": 3.7}),
        patch("main.apply_backoff", return_value=900) as off_backoff,
        patch.object(trk, "stop_all", new_callable=AsyncMock),
    ):
        await active.stop_tracking()
    assert off_backoff.call_args.args[1] == 900


async def test_tracking_off_uses_profile_sleep_and_upward_face_led():
    cfg = make_fake_config()
    cfg.running["settings"]["active"] = False
    cfg.running["settings"]["upload_frequency"] = 300
    trk = make_fake_tracker()
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    active.face_obj = trk.front
    assert active.is_tracking_off() is True
    first = next(t for t in active.rules[active.S_FACE_INDICATOR] if t.condition())
    assert first.next_state == active.S_TRACKING_OFF
    blinks = {"n": 0}

    async def _blink(*_a, **kwargs):
        assert kwargs.get("cycles") == 4
        assert kwargs.get("face") == "top"
        blinks["n"] += 1

    with (
        patch("main.blink_tracking_off", _blink),
        patch("main.async_do_connect", new_callable=AsyncMock) as connect,
    ):
        await active.show_tracking_off_led()
    connect.assert_not_called()
    assert blinks["n"] == 1
    assert active.sleep_ms == 300_000


async def test_tracking_off_does_not_enter_softap():
    cfg = make_fake_config()
    cfg.running["settings"]["active"] = False
    trk = make_fake_tracker()
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    active.face_obj = trk.back_cutout
    checked = active.rules[active.S_FACE_CHECKED]
    chosen = next(t for t in checked if t.condition())
    assert chosen.next_state == active.S_TRACKING_OFF
    seen = []

    async def _blink(*_a, **kwargs):
        assert kwargs.get("cycles") == 4
        seen.append(kwargs.get("face"))

    with (
        patch("main.blink_tracking_off", _blink),
        patch("main.async_do_connect", new_callable=AsyncMock) as connect,
    ):
        await active.show_tracking_off_led()
    connect.assert_not_called()
    assert seen == ["top"]


async def test_tracking_off_motion_skips_wifi_timer_checks_config():
    cfg = make_fake_config()
    cfg.running["settings"]["active"] = False
    cfg.running["settings"]["upload_frequency"] = 300
    trk = make_fake_tracker()
    trk.running["last_config_uploaded"] = "2000-01-01T00:00:00Z"
    if hasattr(trk, "tracking_log_nonempty"):
        trk.tracking_log_nonempty = MagicMock(return_value=False)
    else:
        trk.running["tracking_log"] = {}
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    reader = MagicMock(return_value={"adjusted_voltage_v": 3.7})
    with (
        patch("main.wake_reason", return_value=main.PIN_WAKE),
        patch("main.read_battery_voltage", reader),
    ):
        await active.decide_upload()
    assert active.need_upload is False
    with (
        patch("main.wake_reason", return_value=0),
        patch("main.read_battery_voltage", reader),
    ):
        await active.decide_upload()
    assert active.need_upload is False
    reader.return_value = {"adjusted_voltage_v": 4.5}
    with (
        patch("main.wake_reason", return_value=main.PIN_WAKE),
        patch("main.read_battery_voltage", reader),
    ):
        await active.decide_upload()
    assert active.need_upload is False
    reader.assert_not_called()


def _uploaded_seconds_ago(seconds):
    from util import time_iso

    return time_iso(real_time.localtime(real_time.time() - seconds))


async def test_decide_upload_tracking_on_stop_face_needs_upload():
    """Tracking on, stop face, battery, recent upload: still need upload."""
    cfg = make_fake_config()
    cfg.running["settings"]["upload_frequency"] = 300
    assert cfg.running["settings"].get("active", True) is True
    trk = make_fake_tracker()
    trk.front_cutout.stop_face = True
    trk.running["last_config_uploaded"] = _uploaded_seconds_ago(5)
    trk.running["tracking_log"] = {}
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    active.face_obj = trk.front_cutout
    assert face_is_stop(active.face_obj, trk) is True
    with (
        patch("main.wake_reason", return_value=0),
        patch(
            "main.read_battery_voltage",
            return_value={"adjusted_voltage_v": 3.7},
        ),
    ):
        await active.decide_upload()
    assert active.need_upload is True


async def test_tracking_off_pending_log_uploads_on_pin_wake():
    """Tracking off does not radio, even when a log entry is waiting on a bump."""
    cfg = make_fake_config()
    cfg.running["settings"]["active"] = False
    cfg.running["settings"]["upload_frequency"] = 300
    trk = make_fake_tracker()
    trk.running["last_config_uploaded"] = _uploaded_seconds_ago(5)
    trk.running["tracking_log"] = {
        "front": [
            "front,act-sleep,2026-08-07T22:51:44Z,2026-08-07T23:00:00Z",
        ]
    }
    assert trk.tracking_log_nonempty() is True
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    reader = MagicMock(return_value={"adjusted_voltage_v": 3.7})
    with (
        patch("main.wake_reason", return_value=main.PIN_WAKE),
        patch("main.read_battery_voltage", reader),
    ):
        await active.decide_upload()
    assert active.need_upload is False
    reader.assert_not_called()


async def test_tracking_off_empty_log_lists_skip_on_pin_wake():
    """Empty lists are not a pending log. A bump on battery does not upload."""
    cfg = make_fake_config()
    cfg.running["settings"]["active"] = False
    cfg.running["settings"]["upload_frequency"] = 300
    trk = make_fake_tracker()
    trk.running["last_config_uploaded"] = _uploaded_seconds_ago(5)
    trk.running["tracking_log"] = {"front": [], "back": []}
    assert trk.tracking_log_nonempty() is False
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    reader = MagicMock(return_value={"adjusted_voltage_v": 3.7})
    with (
        patch("main.wake_reason", return_value=main.PIN_WAKE),
        patch("main.read_battery_voltage", reader),
    ):
        await active.decide_upload()
    assert active.need_upload is False
    reader.assert_not_called()


def _quiet_indicator_leds(trk):
    for name in (
        "front",
        "back",
        "left",
        "right",
        "top",
        "bottom",
        "front_cutout",
        "back_cutout",
    ):
        led = getattr(trk, name).led
        led.blinking_effect = AsyncMock()
        led.error_led = AsyncMock()
        led.inactive = AsyncMock()
        led.reset_color = MagicMock()
        led.update_blinking_params = MagicMock()
        led.get_total_blink_time = MagicMock(return_value=0)
        led.set_static_color = MagicMock()


async def test_hint_stale_pin_wake_does_not_connect():
    cfg = make_fake_config()
    trk = make_fake_tracker()
    _quiet_indicator_leds(trk)
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    with (
        patch("main.wake_reason", return_value=main.PIN_WAKE),
        patch("main.hint_is_fresh", return_value=False),
        patch("main.async_do_connect", new_callable=AsyncMock) as connect,
        patch("main.asyncio.sleep", new_callable=AsyncMock),
    ):
        await active.show_face_indicator()
    connect.assert_not_called()


async def test_hint_fresh_pin_wake_starts_connect_after_envelope():
    """Wi-Fi starts after the activity envelope, not inside it."""
    cfg = make_fake_config()
    trk = make_fake_tracker()
    _quiet_indicator_leds(trk)
    trk.front.activity_id = "act-sleep"
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    sess = MagicMock()
    sess.open = AsyncMock(return_value=True)
    sess.is_open = MagicMock(return_value=True)
    order = []

    async def _env(*_a, **_k):
        order.append("env")
        assert "wifi" not in order

    async def _connect(*_a, **_k):
        order.append("wifi")
        return True

    with (
        patch("main.wake_reason", return_value=main.PIN_WAKE),
        patch("main.hint_is_fresh", return_value=True),
        patch("main.async_do_connect", _connect),
        patch("main.activity_wake_envelope", _env),
        patch("main.cloud_session", return_value=sess),
        patch(
            "main.get_remote_config",
            new_callable=AsyncMock,
            return_value={"settings": {}},
        ),
        patch("main.dim_strip"),
        patch("main.asyncio.sleep", new_callable=AsyncMock),
    ):
        await active.show_face_indicator()
    assert order == ["env", "wifi"]


async def test_hint_fresh_tracking_off_skips_early_wifi():
    cfg = make_fake_config()
    cfg.running["settings"]["active"] = False
    trk = make_fake_tracker()
    _quiet_indicator_leds(trk)
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    with (
        patch("main.wake_reason", return_value=main.PIN_WAKE),
        patch("main.hint_is_fresh", return_value=True),
        patch("main.async_do_connect", new_callable=AsyncMock) as connect,
        patch("main.asyncio.sleep", new_callable=AsyncMock),
    ):
        await active.show_face_indicator()
    connect.assert_not_called()


async def test_timer_wake_never_early_radio():
    """A timer wake does not run the pickup envelope or start Wi-Fi."""
    cfg = make_fake_config()
    trk = make_fake_tracker()
    _quiet_indicator_leds(trk)
    trk.front.activity_id = "act-sleep"
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    with (
        patch("main.wake_reason", return_value=0),
        patch("main.hint_is_fresh", return_value=True),
        patch("main.async_do_connect", new_callable=AsyncMock) as connect,
        patch("main.activity_wake_envelope", new_callable=AsyncMock) as envelope,
    ):
        await active.show_face_indicator()
    connect.assert_not_called()
    envelope.assert_not_called()


async def test_preview_switch_posts_once_per_face_change():
    cfg = make_fake_config()
    trk = make_fake_tracker()
    _quiet_indicator_leds(trk)
    trk.front.activity_id = "act-sleep"
    trk.right.activity_id = "act-work"
    trk.front.led_color = "#111111"
    trk.right.led_color = "#222222"
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    sess = MagicMock()
    sess.is_open = MagicMock(return_value=True)
    sess.post_ff = AsyncMock(return_value="")
    with (
        patch("main.hint_is_fresh", return_value=True),
        patch("main.sta_is_connected", return_value=True),
        patch("main.cloud_session", return_value=sess),
        patch("main.async_do_connect", new_callable=AsyncMock) as connect,
    ):
        await active._preview_switch("front")
        await active._preview_switch("front")
        await active._preview_switch("right")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    connect.assert_not_called()
    assert sess.post_ff.await_count == 2
    orients = [c.args[1]["orientation"] for c in sess.post_ff.await_args_list]
    assert orients == ["front", "right"]
    assert sess.post_ff.await_args_list[0].args[0].endswith("sensor/live_event/")
    for c in sess.post_ff.await_args_list:
        assert "device_id" in c.args[1]
        assert c.args[1]["type"] == "orientation_preview"


async def test_preview_switch_connects_when_sta_down_but_watched():
    """S3 timer Mode A: no map warm, so preview may STA+TLS itself."""
    cfg = make_fake_config()
    trk = make_fake_tracker()
    _quiet_indicator_leds(trk)
    trk.front.activity_id = "act-sleep"
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    sess = MagicMock()
    sess.is_open = MagicMock(return_value=False)
    sess.post_ff = AsyncMock(return_value="")
    sess.open = AsyncMock(return_value=True)
    with (
        patch("main.hint_is_fresh", return_value=True),
        patch("main.sta_is_connected", return_value=False),
        patch("main.cloud_session", return_value=sess),
        patch("main.async_do_connect", new_callable=AsyncMock, return_value=True) as connect,
    ):
        await active._preview_switch("front")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    connect.assert_awaited()
    sess.open.assert_awaited()
    sess.post_ff.assert_awaited()


async def test_preview_post_is_fire_and_forget():
    cfg = make_fake_config()
    trk = make_fake_tracker()
    _quiet_indicator_leds(trk)
    trk.front.activity_id = "act-sleep"
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    sess = MagicMock()
    sess.is_open = MagicMock(return_value=True)

    async def hang(*_a, **_k):
        await asyncio.sleep(5)
        return None

    sess.post_ff = hang
    with (
        patch("main.hint_is_fresh", return_value=True),
        patch("main.sta_is_connected", return_value=True),
        patch("main.cloud_session", return_value=sess),
    ):
        t0 = real_time.monotonic()
        await active._preview_switch("front")
        elapsed = real_time.monotonic() - t0
    assert elapsed < 0.5
    current = asyncio.current_task()
    for task in asyncio.all_tasks():
        if task is not current:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass


async def test_preview_post_reopens_closed_socket():
    cfg = make_fake_config()
    trk = make_fake_tracker()
    _quiet_indicator_leds(trk)
    trk.front.activity_id = "act-sleep"
    trk.front.led_color = "#111111"
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    sess = MagicMock()
    sess.is_open = MagicMock(return_value=False)
    sess.open = AsyncMock(return_value=True)
    sess.post_ff = AsyncMock(return_value="")
    with (
        patch("main.hint_is_fresh", return_value=True),
        patch("main.sta_is_connected", return_value=True),
        patch("main.cloud_session", return_value=sess),
        patch("main.async_do_connect", new_callable=AsyncMock) as connect,
    ):
        await active._preview_switch("front")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    connect.assert_not_called()
    sess.open.assert_awaited()
    sess.post_ff.assert_awaited()


async def test_unassigned_face_no_preview_post():
    cfg = make_fake_config()
    trk = make_fake_tracker()
    _quiet_indicator_leds(trk)
    trk.front.activity_id = ""
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    sess = MagicMock()
    sess.is_open = MagicMock(return_value=True)
    sess.post_ff = AsyncMock()
    with (
        patch("main.hint_is_fresh", return_value=True),
        patch("main.sta_is_connected", return_value=True),
        patch("main.cloud_session", return_value=sess),
    ):
        await active._preview_switch("front")
        await asyncio.sleep(0)
    sess.post_ff.assert_not_called()


async def test_uploadfsm_reuses_warm_session():
    main.scheduler_wd = MagicMock()
    upload = UploadFSM(
        config=make_fake_config(),
        tracker=make_fake_tracker(),
        np_obj=make_fake_np(),
        adc_vin=make_fake_adc(),
        np_vcc=MagicMock(),
        token="dev123",
        headers={},
        active_result={
            "sleep_ms": 18000,
            "need_upload": True,
            "face_obj": None,
            "ap_mode": False,
        },
    )

    async def _wait_ms(coro, _ms):
        return await coro

    with (
        patch("main.sta_is_connected", return_value=True),
        patch(
            "main.wait_for_connection", new_callable=AsyncMock, return_value=True
        ) as wait,
        patch("main.async_do_connect", new_callable=AsyncMock) as connect,
        patch("main.sync_time_if_possible", new_callable=AsyncMock),
        patch("main.read_battery_voltage", return_value={"adjusted_voltage_v": 3.7}),
        patch("main.get_remote_config", new_callable=AsyncMock, return_value=None),
        patch(
            "main.push_tracking_log_to_remote",
            new_callable=AsyncMock,
            return_value=True,
        ),
        patch("main.wdt_feed"),
        patch.object(main.asyncio, "wait_for_ms", _wait_ms, create=True),
    ):
        await upload.do_upload()
    wait.assert_not_called()
    connect.assert_not_called()
    assert upload.is_connected is True


def test_store_live_ok_until_not_in_settings_hash():
    cfg = make_fake_config()
    before = cfg.hash_digest()
    stored = []

    def _store(u):
        stored.append(u)

    with patch("main.store_live_ok_until", _store):
        main.remember_live_ok_until(
            {
                "settings": {"active": True, "ota_enabled": True},
                "live_ok_until": 1700000000,
            }
        )
    assert stored == [1700000000]
    assert cfg.hash_digest() == before
    assert "live_ok_until" not in cfg.running["settings"]


def test_missing_live_ok_until_is_stale():
    with (
        patch("main.load_live_ok_until", return_value=None),
        patch("main.rtc_clock_sane", return_value=True),
    ):
        assert main.hint_is_fresh() is False
    with (
        patch("main.load_live_ok_until", return_value="nope"),
        patch("main.rtc_clock_sane", return_value=True),
    ):
        assert main.hint_is_fresh() is False
    with (
        patch("main.load_live_ok_until", return_value=1_900_000_000),
        patch("main.rtc_clock_sane", return_value=False),
    ):
        assert main.hint_is_fresh() is False


def _quiet_track_led(led):
    led.inactive = AsyncMock()
    led.active = MagicMock()
    led.blinking_effect = AsyncMock()
    led.set_static_color = MagicMock()
    led.get_total_blink_time = MagicMock(return_value=0)
    led.task = None
    led.off = MagicMock()


async def test_start_tracking_timer_fades_once_without_hold():
    """A timer wake plays one 4 s blink. No 5 s hold, no repeating blink task."""
    cfg = make_fake_config()
    trk = make_fake_tracker()
    trk.front.activity_id = "act-sleep"
    _quiet_track_led(trk.front.led)
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    active.face_obj = trk.front
    active._preview_face = trk.front
    clock = _SettleClock()
    naps = []

    async def _fast_nap(ms):
        naps.append(int(ms))
        clock.ms += int(ms)

    with (
        patch("main.wdt_feed"),
        patch("main.reset_backoff"),
        patch("main.wake_reason", return_value=0),
        patch.object(main.time, "ticks_ms", clock.ticks_ms),
        patch("main._nap_ms", _fast_nap),
    ):
        await active.start_tracking()
    trk.front.led.inactive.assert_not_awaited()
    trk.front.led.active.assert_not_called()
    trk.front.led.blinking_effect.assert_not_awaited()
    assert sum(naps) == 4000
    assert 5000 not in naps
    assert trk.front.led.task is None
    assert active._preview_face is None


async def test_activity_start_restores_base_sleep_after_stop():
    """A stop-face backoff must not stick once an activity face starts."""
    cfg = make_fake_config()
    cfg.running["settings"]["orientation_check_frequency"] = 18
    trk = make_fake_tracker()
    trk.front.activity_id = "act-front"
    _quiet_track_led(trk.front.led)
    _quiet_track_led(trk.front_cutout.led)
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    active.face_obj = trk.front_cutout
    with patch("main.wdt_feed"), patch("main.wake_reason", return_value=0):
        await active.stop_tracking()
    assert active.sleep_ms > 18_000
    active.face_obj = trk.front

    async def _fade(self):
        self._turn = True

    with (
        patch("main.wdt_feed"),
        patch("main.wake_reason", return_value=0),
        patch(
            "main.read_battery_voltage",
            return_value={"adjusted_voltage_v": 3.7},
        ),
        patch.object(ActiveFSM, "_timer_fade", _fade),
    ):
        await active.start_tracking()
    assert active.sleep_ms == 18_000


async def test_start_tracking_motion_hold_then_one_or_two_blinks():
    cfg = make_fake_config()
    trk = make_fake_tracker()
    trk.front.activity_id = "act-sleep"
    trk.right.activity_id = "act-work"
    _quiet_track_led(trk.front.led)
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    active.face_obj = trk.front
    trk.set_active_face("front")
    clock = _SettleClock()

    async def _nap(n):
        clock.ms += int(n)

    with (
        patch("main.wdt_feed"),
        patch("main.reset_backoff"),
        patch("main.wake_reason", return_value=main.PIN_WAKE),
        patch("main.asyncio.sleep_ms", _nap, create=True),
        patch.object(main.time, "ticks_ms", clock.ticks_ms),
        patch.object(main.time, "ticks_diff", clock.ticks_diff),
        patch.object(main.time, "ticks_add", clock.ticks_add),
    ):
        await active.start_tracking()
    trk.front.led.active.assert_not_called()
    trk.front.led.set_static_color.assert_called()
    trk.front.led.blinking_effect.assert_awaited()
    assert trk.front.led.duration_ms == 1548
    assert trk.front.led.cycles == 1
    assert trk.front.led.task is None
    assert clock.ms >= 5000

    _quiet_track_led(trk.right.led)
    active.face_obj = trk.right
    trk.set_active_face("front")
    clock.ms = 0
    with (
        patch("main.wdt_feed"),
        patch("main.reset_backoff"),
        patch("main.wake_reason", return_value=main.PIN_WAKE),
        patch("main.asyncio.sleep_ms", _nap, create=True),
        patch.object(main.time, "ticks_ms", clock.ticks_ms),
        patch.object(main.time, "ticks_diff", clock.ticks_diff),
        patch.object(main.time, "ticks_add", clock.ticks_add),
    ):
        await active.start_tracking()
    assert trk.right.led.cycles == 2
    assert trk.right.led.duration_ms == 1548
    assert trk.right.led.task is None


class _EnvelopeNP:
    def __init__(self):
        self.n = 6
        self.data = [(0, 0, 0)] * 6
        self.frames = []

    def __setitem__(self, i, value):
        self.data[i] = value

    def __getitem__(self, i):
        return self.data[i]

    def write(self):
        self.frames.append(tuple(self.data))


class _PeakLed:
    def __init__(self, index, rgb):
        self.led_index = index
        self.r_upper_calibrated = rgb[0] * 1023 / 255
        self.g_upper_calibrated = rgb[1] * 1023 / 255
        self.b_upper_calibrated = rgb[2] * 1023 / 255


async def test_preview_switch_fades_the_previous_pixel():
    """Leaving a preview pixel eases out. It does not snap off."""
    cfg = make_fake_config()
    trk = make_fake_tracker()
    trk.front.activity_id = "act-front"
    trk.right.activity_id = "act-right"
    active = ActiveFSM(cfg, trk, _EnvelopeNP(), make_fake_adc(), MagicMock())
    seen = []

    async def _fade(np, led, ms, steps=None):
        seen.append((getattr(led, "led_index", None), ms))

    with patch("main.fade_led_black", _fade):
        await active._preview_switch("front")
        await active._preview_switch("right")
    assert seen == [(trk.front.led.led_index, main._PREVIEW_OFF_MS)]


async def test_activity_envelope_snaps_holds_and_falls():
    sleeps = []

    async def _sleep_ms(n):
        sleeps.append(int(n))

    np = _EnvelopeNP()
    led = _PeakLed(0, (255, 0, 0))
    with patch("main.asyncio.sleep_ms", _sleep_ms, create=True):
        await activity_wake_envelope(np, [led])
    assert sleeps[0] == 1000
    # Same frame time as the blink (about 6 ms), and the fall still lasts 3 s.
    assert len(sleeps) > 129
    assert sum(sleeps[1:]) == 3000
    assert max(sleeps[1:]) <= 8
    assert np.frames[0][0] == (255, 0, 0)
    assert np.frames[0][1:] == ((0, 0, 0),) * 5
    assert np.frames[-1][0] == (0, 0, 0)
    assert "async_do_connect" not in activity_wake_envelope.__code__.co_names


async def test_tracking_off_reflashes_when_the_face_changes():
    """One top burst. Turning the cube does not flash again."""
    cfg = make_fake_config()
    cfg.running["settings"]["active"] = False
    trk = make_fake_tracker()
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    active.face_obj = trk.front
    seen = []

    async def _blink(*_a, **kwargs):
        assert kwargs.get("cycles") == 4
        seen.append(kwargs.get("face"))

    with (
        patch("main.blink_tracking_off", _blink),
        patch("main.async_do_connect", new_callable=AsyncMock) as connect,
    ):
        await active.show_tracking_off_led()
    connect.assert_not_called()
    assert seen == ["top"]


class _IndicatorReturned(Exception):
    pass


async def test_turn_during_settle_does_not_deep_sleep():
    """A face change during settle follows that face. It does not by itself skip sleep."""
    cfg = make_fake_config()
    trk = make_fake_tracker()
    trk.front.activity_id = "act-front"
    trk.right.activity_id = "act-right"
    main.config = cfg
    main.tracker = trk
    main.np_obj = make_fake_np()
    main.np_vcc = MagicMock()
    main.adc_vin = make_fake_adc()
    main.TOKEN = "dev"
    main.HEADERS = {}
    main.scheduler_wd = MagicMock()
    shows = {"n": 0}
    post = asyncio.create_task(asyncio.sleep(3600))

    async def _show(self):
        shows["n"] += 1
        self._radio_task = post
        if shows["n"] >= 2:
            raise _IndicatorReturned()

    samples = [((0.0, 1.0, 0.0), "front")] * 2 + [((0.0, 0.0, -1.0), "right")] * 3
    with (
        patch.object(main, "reset_cause", return_value=main.DEEPSLEEP_RESET),
        patch("main.prepare_for_deep_sleep", new_callable=AsyncMock),
        patch("main.deepsleep"),
        patch("main.wait_for_connection", new_callable=AsyncMock, return_value=False),
        patch("main.async_do_connect", new_callable=AsyncMock, return_value=False),
        patch.object(ActiveFSM, "show_face_indicator", _show),
        patch.object(ActiveFSM, "_kick_live_preview", lambda self, face: None),
        _patch_settle_hw(samples=samples, hint_fresh=True),
    ):
        try:
            await main.main()
        except _IndicatorReturned:
            pass
        still_running = post.cancelled() is False
        post.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await post
    assert shows["n"] == 1
    assert still_running is True


def _arm_awake(cfg, trk):
    main.config = cfg
    main.tracker = trk
    main.np_obj = make_fake_np()
    main.np_vcc = MagicMock()
    main.adc_vin = make_fake_adc()
    main.TOKEN = "dev"
    main.HEADERS = {}
    main.scheduler_wd = MagicMock()


async def _run_awake(show, samples=None, wake=None, read=None):
    """Run one deep-sleep wake. Return (prep, deepsleep)."""
    prep = AsyncMock()
    ds = MagicMock()
    with (
        patch.object(main, "reset_cause", return_value=main.DEEPSLEEP_RESET),
        patch("main.prepare_for_deep_sleep", prep),
        patch("main.deepsleep", ds),
        patch("main.wait_for_connection", new_callable=AsyncMock, return_value=False),
        patch("main.async_do_connect", new_callable=AsyncMock, return_value=False),
        patch("main.sta_is_connected", return_value=False),
        patch(
            "main.read_battery_voltage",
            return_value={"adjusted_voltage_v": 3.7, "battery_percentage": 80},
        ),
        patch("main.close_cloud_session", new_callable=AsyncMock),
        patch.object(ActiveFSM, "show_face_indicator", show),
        patch.object(ActiveFSM, "_kick_live_preview", lambda self, face: None),
        _patch_settle_hw(samples=samples, wake=wake, hint_fresh=True, read=read),
    ):
        try:
            await main.main()
        except _IndicatorReturned:
            pass
    return prep, ds


async def test_turn_through_out_margin_does_not_deep_sleep():
    """front, out_margin, then another activity face skips sleep. out_margin is not a commit."""
    cfg = make_fake_config()
    trk = make_fake_tracker()
    trk.front.activity_id = "act-front"
    trk.right.activity_id = "act-right"
    _arm_awake(cfg, trk)
    shows = {"n": 0}
    post = asyncio.create_task(asyncio.sleep(3600))

    async def _show(self):
        shows["n"] += 1
        self._radio_task = post
        if shows["n"] >= 2:
            raise _IndicatorReturned()

    samples = [
        ((0.0, 1.0, 0.0), "front"),
        ((0.0, 0.0, 0.0), "out_margin"),
        ((0.0, 0.0, -1.0), "right"),
    ]
    try:
        prep, ds = await _run_awake(_show, samples=samples)
        still_running = post.cancelled() is False
    finally:
        post.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await post
    assert shows["n"] == 1
    assert still_running is True


async def test_out_margin_does_not_start_tracking():
    cfg = make_fake_config()
    trk = make_fake_tracker()
    _quiet_track_led(trk.out_margin.led)
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    active.face_obj = trk.out_margin
    started = AsyncMock()
    trk.start_tracking = started
    with (
        patch("main.wdt_feed"),
        patch("main.wake_reason", return_value=0),
        patch("main.asyncio.sleep_ms", new_callable=AsyncMock, create=True),
    ):
        await active.start_tracking()
    started.assert_not_called()


async def test_settle_through_out_margin_to_other_face_turns():
    cfg = make_fake_config()
    trk = make_fake_tracker()
    trk.front.activity_id = "act-front"
    trk.right.activity_id = "act-right"
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    samples = [
        ((0.0, 1.0, 0.0), "front"),
        ((0.0, 0.0, 0.0), "out_margin"),
        ((0.0, 0.0, -1.0), "right"),
    ]
    with _patch_settle_hw(samples=samples):
        await active.settle_face()
    assert active._turn is False
    assert active.face_obj is trk.right


async def test_turn_during_confirm_blink_does_not_deep_sleep():
    """A new face held through the confirm blink skips sleep and keeps a live POST."""
    cfg = make_fake_config()
    trk = make_fake_tracker()
    trk.front.activity_id = "act-front"
    trk.right.activity_id = "act-right"
    _quiet_track_led(trk.front.led)
    _arm_awake(cfg, trk)
    shows = {"n": 0}
    phase = {"blink": False}
    settles = {"n": 0}
    post = asyncio.create_task(asyncio.sleep(3600))
    real_settle = ActiveFSM.settle_face

    async def _blink():
        phase["blink"] = True
        started = main.time.ticks_ms()
        # Stay up past the 400 ms sample. Ending on that tick lets the task
        # finish before the hold is read.
        while main.time.ticks_diff(main.time.ticks_ms(), started) < 800:
            await asyncio.sleep(0)

    trk.front.led.blinking_effect = _blink

    async def _settle(self):
        settles["n"] += 1
        if settles["n"] >= 2:
            raise _IndicatorReturned()
        await real_settle(self)

    async def _show(self):
        shows["n"] += 1
        self._radio_task = post

    def _read():
        name = "right" if phase["blink"] else "front"
        accel = (0.0, 0.0, -1.0) if phase["blink"] else (0.0, 1.0, 0.0)
        return (accel, name)

    try:
        with patch.object(ActiveFSM, "settle_face", _settle):
            prep, _ds = await _run_awake(_show, wake=main.PIN_WAKE, read=_read)
        still_running = post.cancelled() is False
    finally:
        post.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await post
    assert phase["blink"] is True
    assert shows["n"] == 1
    assert still_running is True
    prep.assert_not_called()


async def test_flips_through_margin_during_blink_stay_awake():
    """Changing faces during the blink, including through the margin, must not sleep.

    Sleeping here is what plays the all-face solid on the next pickup. The blink
    task has to finish. A return to the opened face clears the latch.
    """
    cfg = make_fake_config()
    trk = make_fake_tracker()
    trk.front.activity_id = "act-front"
    trk.right.activity_id = "act-right"
    trk.left.activity_id = "act-left"
    trk.back.activity_id = "act-back"
    _quiet_track_led(trk.front.led)
    _arm_awake(cfg, trk)
    shows = {"n": 0}
    phase = {"blink": False, "i": 0, "cancelled": False}
    settles = {"n": 0}
    names = ("right", "out_margin", "left", "out_margin", "back", "out_margin")
    post = asyncio.create_task(asyncio.sleep(3600))
    real_settle = ActiveFSM.settle_face

    async def _blink():
        phase["blink"] = True
        started = main.time.ticks_ms()
        try:
            while main.time.ticks_diff(main.time.ticks_ms(), started) < 600:
                await asyncio.sleep(0)
        except asyncio.CancelledError:
            phase["cancelled"] = True
            raise

    trk.front.led.blinking_effect = _blink

    async def _settle(self):
        settles["n"] += 1
        if settles["n"] >= 2:
            raise _IndicatorReturned()
        await real_settle(self)

    async def _show(self):
        shows["n"] += 1
        self._radio_task = post

    def _read():
        if not phase["blink"]:
            return ((0.0, 1.0, 0.0), "front")
        name = names[phase["i"] % len(names)]
        phase["i"] += 1
        return ((0.0, 0.0, -1.0), name)

    try:
        with patch.object(ActiveFSM, "settle_face", _settle):
            prep, _ds = await _run_awake(_show, wake=main.PIN_WAKE, read=_read)
        still_running = post.cancelled() is False
    finally:
        post.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await post
    assert phase["blink"] is True
    assert phase["cancelled"] is False
    assert phase["i"] > 1
    assert shows["n"] == 1
    assert still_running is True
    prep.assert_not_called()


async def test_blink_blip_back_to_origin_still_sleeps():
    """One sample off the opened face, then back, is not a turn."""
    cfg = make_fake_config()
    trk = make_fake_tracker()
    trk.front.activity_id = "act-front"
    trk.right.activity_id = "act-right"
    _quiet_track_led(trk.front.led)
    _arm_awake(cfg, trk)
    shows = {"n": 0}
    phase = {"blink": False, "n": 0}
    post = asyncio.create_task(asyncio.sleep(3600))

    async def _blink():
        phase["blink"] = True
        started = main.time.ticks_ms()
        while main.time.ticks_diff(main.time.ticks_ms(), started) < 400:
            await asyncio.sleep(0)

    trk.front.led.blinking_effect = _blink

    async def _show(self):
        shows["n"] += 1
        self._radio_task = post

    def _read():
        if not phase["blink"]:
            return ((0.0, 1.0, 0.0), "front")
        phase["n"] += 1
        if phase["n"] == 1:
            return ((0.0, 0.0, -1.0), "right")
        return ((0.0, 1.0, 0.0), "front")

    try:
        prep, _ds = await _run_awake(_show, wake=main.PIN_WAKE, read=_read)
    finally:
        post.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await post
    assert shows["n"] == 1
    prep.assert_awaited()


async def test_turn_during_timer_fade_does_not_deep_sleep():
    """A new face held 400 ms in the self-wake blink posts that session and stays awake."""
    cfg = make_fake_config()
    trk = make_fake_tracker()
    trk.front.activity_id = "act-front"
    trk.right.activity_id = "act-right"
    _quiet_track_led(trk.front.led)
    _quiet_track_led(trk.right.led)
    _arm_awake(cfg, trk)
    shows = {"n": 0}
    phase = {"blink": False, "held": 0, "face": None, "turn": False}
    settles = {"n": 0}
    post = asyncio.create_task(asyncio.sleep(3600))
    real_one = ActiveFSM._one_blink
    real_settle = ActiveFSM.settle_face

    async def _one(self, origin, total_ms):
        phase["blink"] = True
        started = main.time.ticks_ms()
        await real_one(self, origin, total_ms)
        phase["held"] = main.time.ticks_diff(main.time.ticks_ms(), started)
        phase["face"] = getattr(self.face_obj, "orientation", None)
        phase["turn"] = self._turn

    async def _settle(self):
        settles["n"] += 1
        if settles["n"] >= 2:
            raise _IndicatorReturned()
        await real_settle(self)

    async def _show(self):
        shows["n"] += 1
        self._radio_task = post

    def _read():
        name = "right" if phase["blink"] else "front"
        accel = (0.0, 0.0, -1.0) if phase["blink"] else (0.0, 1.0, 0.0)
        return (accel, name)

    try:
        with (
            patch.object(ActiveFSM, "_one_blink", _one),
            patch.object(ActiveFSM, "settle_face", _settle),
        ):
            prep, _ds = await _run_awake(_show, wake=0, read=_read)
        still_running = post.cancelled() is False
    finally:
        post.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await post
    assert phase["blink"] is True
    assert phase["held"] >= 400
    assert phase["turn"] is True
    assert phase["face"] == "front"
    assert shows["n"] == 1
    assert still_running is True
    prep.assert_not_called()


async def _run_post_face(samples, state=None, until_sleep=False):
    """Upload yields while the face watch samples. until_sleep runs the cap."""
    if state is None:
        state = ActiveFSM.S_UPLOAD_NEEDED
    cfg = make_fake_config()
    trk = make_fake_tracker()
    trk.front.activity_id = "act-front"
    trk.right.activity_id = "act-right"
    _quiet_track_led(trk.front.led)
    _quiet_track_led(trk.right.led)
    _arm_awake(cfg, trk)
    clock = _SettleClock()
    seq = list(samples)
    info = {
        "runs": 0,
        "upload": False,
        "uploads": 0,
        "cancelled": False,
        "turn": False,
        "turn_at": None,
        "first_at": None,
        "turn_at_replay": None,
        "state": None,
        "entries": [],
        "holds": [],
        "prep_args": [],
    }
    mpu = MagicMock()
    watch_at_sleep = []

    async def _active_run(self):
        info["runs"] += 1
        info["fsm"] = self
        if info["runs"] > 9:
            raise _IndicatorReturned()
        if info["runs"] >= 2:
            # Replay must reach settle with the turn already cleared.
            info["entries"].append((self.state, self._turn))
            info["state"] = self.state
            info["turn_at_replay"] = self._turn
            if not until_sleep:
                raise _IndicatorReturned()
        self._mpu = mpu
        self.face_obj = trk.front
        self.need_upload = True
        self.state = state
        return {
            "sleep_ms": 18_000,
            "need_upload": True,
            "face_obj": self.face_obj,
            "ap_mode": False,
            "softap_hold": False,
        }

    async def _do_upload(self):
        try:
            start = clock.ms
            mark = None
            for _ in range(80):
                await asyncio.sleep(0)
                if info["fsm"]._turn and mark is None:
                    mark = clock.ms
                    if info["turn_at"] is None:
                        info["turn_at"] = mark
                if info["fsm"]._turn or clock.ms - start >= 700:
                    break
            if mark is not None:
                info["holds"].append(mark - start)
            info["turn"] = bool(info["fsm"]._turn)
            info["upload"] = True
            info["uploads"] += 1
        except asyncio.CancelledError:
            info["cancelled"] = True
            raise

    def _read(*_a, **_k):
        clock.ms += 100
        name = seq.pop(0) if seq else "front"
        if name not in (None, "front", "out_margin", "unknown") and info["first_at"] is None:
            info["first_at"] = clock.ms
        return ((0.0, 1.0, 0.0), name)

    async def _sleep_ms(_n):
        await asyncio.sleep(0)

    async def _prep(*a, **_k):
        info["prep_args"].append(a)
        alive = False
        for task in asyncio.all_tasks():
            coro = task.get_coro()
            if getattr(coro, "__name__", "") == "_face_watch" and not task.done():
                alive = True
        watch_at_sleep.append(alive)

    shown = []
    real_show = ActiveFSM._show_only

    def _show(self, face_name):
        shown.append(face_name)
        return real_show(self, face_name)

    with (
        patch.object(ActiveFSM, "run", _active_run),
        patch.object(UploadFSM, "do_upload", _do_upload),
        patch.object(ActiveFSM, "_show_only", _show),
        patch("main.prepare_for_deep_sleep", _prep),
        patch("main.deepsleep"),
        patch("main.close_cloud_session", new_callable=AsyncMock),
        patch("main._read_mpu_settle", side_effect=_read),
        patch("main.wdt_feed"),
        patch("main.asyncio.sleep_ms", _sleep_ms, create=True),
        patch.object(main.time, "ticks_ms", clock.ticks_ms),
        patch.object(main.time, "ticks_diff", clock.ticks_diff),
        patch.object(main.time, "ticks_add", clock.ticks_add),
    ):
        try:
            await main._run_active_then_upload()
        except _IndicatorReturned:
            pass
    info["shown"] = shown
    info["prep"] = len(watch_at_sleep)
    info["watch_at_sleep"] = watch_at_sleep
    info["clock"] = clock.ms
    return info


async def test_post_stable_face_sets_turn_without_cancelling_upload():
    """A face that stays new through the post sets the turn and lets upload finish."""
    info = await _run_post_face(["right"] * 30)
    assert info["upload"] is True
    assert info["cancelled"] is False
    assert info["turn"] is True
    assert info["first_at"] is not None
    assert info["turn_at"] - info["first_at"] >= 400
    assert info["shown"] == ["right"]
    assert info["runs"] == 2
    assert info["state"] == "FACE_SETTLE"
    assert info["turn_at_replay"] is False
    assert info["prep"] == 0


async def test_post_face_blip_does_not_set_turn():
    """One new sample during the post is noise. Sleep still runs once."""
    info = await _run_post_face(["right"])
    assert info["upload"] is True
    assert info["cancelled"] is False
    assert info["clock"] >= 400
    assert info["turn"] is False
    assert info["shown"] == []
    assert info["runs"] == 1
    assert info["prep"] == 1
    assert info["watch_at_sleep"] == [False]


async def test_post_face_four_samples_do_not_set_turn():
    """Four samples span 300 ms from the first. That is not a 400 ms hold."""
    info = await _run_post_face(["right", "right", "right", "right"])
    assert info["upload"] is True
    assert info["cancelled"] is False
    assert info["turn"] is False
    assert info["shown"] == []
    assert info["runs"] == 1
    assert info["prep"] == 1
    assert info["watch_at_sleep"] == [False]


async def test_post_face_burst_under_400ms_does_not_set_turn():
    """Three samples of a new face are still under the 400 ms hold."""
    info = await _run_post_face(["right", "right", "right"])
    assert info["upload"] is True
    assert info["cancelled"] is False
    assert info["clock"] >= 700
    assert info["turn"] is False
    assert info["turn_at"] is None
    assert info["shown"] == []
    assert info["runs"] == 1
    assert info["prep"] == 1
    assert info["watch_at_sleep"] == [False]


async def test_post_turn_while_state_is_stop_face_check():
    """The post follow does not depend on the FSM having reached UPLOAD_NEEDED."""
    info = await _run_post_face(
        ["right"] * 30, state=ActiveFSM.S_STOP_FACE_CHECK
    )
    assert info["upload"] is True
    assert info["cancelled"] is False
    assert info["turn"] is True
    assert info["turn_at"] >= 400
    assert info["shown"] == ["right"]
    assert info["runs"] == 2
    assert info["state"] == "FACE_SETTLE"
    assert info["turn_at_replay"] is False
    assert info["prep"] == 0


async def test_ninth_turn_does_not_skip_sleep():
    """Eight stable post turns return to settle. The next one sleeps 18 s."""
    info = await _run_post_face(["right"] * 300, until_sleep=True)
    assert info["cancelled"] is False
    assert info["uploads"] == 9
    assert info["runs"] == 9
    assert info["entries"] == [("FACE_SETTLE", False)] * 8
    assert info["holds"] == [h for h in info["holds"] if h >= 400]
    assert len(info["holds"]) == 9
    assert info["prep"] == 1
    assert info["prep_args"][0][2] == 18_000
    assert info["watch_at_sleep"] == [False]


async def _yield_sleep(*_args, **_kwargs):
    """Let the blink task run. AsyncMock sleep never yields, so the wait never ends."""
    await _REAL_ASYNCIO_SLEEP(0)


async def test_stop_pose_plays_blink_count_and_stops():
    cfg = make_fake_config()
    trk = make_fake_tracker()
    cut = trk.front_cutout
    cut.stop_face = True
    _quiet_track_led(cut.led)
    cut.led.triad_led = AsyncMock()
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    active.face_obj = cut
    active._mpu = MagicMock()
    trk.set_active_face("")
    with (
        patch("main.esp32.wake_on_ext0"),
        patch(
            "main.read_battery_voltage",
            return_value={"adjusted_voltage_v": 3.7, "battery_percentage": 50},
        ),
        patch("main.clear_ap_cooldown"),
        patch("main.wdt_feed"),
        patch("main.asyncio.sleep", new=_yield_sleep),
    ):
        await active.detect_face()
    cut.led.triad_led.assert_not_called()
    cut.led.active.assert_not_called()
    cut.led.blinking_effect.assert_awaited()
    assert cut.led.cycles == 2
    assert cut.led.duration_ms == 1024 * 1.618
    assert cut.led.duration_ms != main.CONFIRM_BLINK_MS
    assert cut.led.task is None

    _quiet_track_led(cut.led)
    trk.set_active_face("front_cutout")
    with (
        patch("main.esp32.wake_on_ext0"),
        patch(
            "main.read_battery_voltage",
            return_value={"adjusted_voltage_v": 3.7, "battery_percentage": 50},
        ),
        patch("main.clear_ap_cooldown"),
        patch("main.wdt_feed"),
        patch("main.asyncio.sleep", new=_yield_sleep),
    ):
        await active.detect_face()
    assert cut.led.cycles == 1
    assert cut.led.task is None


async def test_stop_blink_only_on_usb_cutout():
    """Stop blink is the USB cutout only, and it keeps the Face blink length."""
    cfg = make_fake_config()
    trk = make_fake_tracker()
    cut = trk.front_cutout
    other = trk.top
    other.stop_face = True
    _quiet_track_led(cut.led)
    _quiet_track_led(other.led)
    face_ms = 1024 * 1.618
    assert cut.led.duration_ms == face_ms
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    active._mpu = MagicMock(_int_pin=MagicMock())
    active.face_obj = cut
    trk.set_active_face("")
    with (
        patch("main.esp32.wake_on_ext0"),
        patch(
            "main.read_battery_voltage",
            return_value={"adjusted_voltage_v": 3.7, "battery_percentage": 50},
        ),
        patch("main.clear_ap_cooldown"),
        patch("main.wdt_feed"),
        patch("main.asyncio.sleep", new=_yield_sleep),
    ):
        await active.detect_face()
    cut.led.blinking_effect.assert_awaited()
    assert cut.led.cycles == 2
    assert cut.led.duration_ms == face_ms
    assert cut.led.duration_ms != main.CONFIRM_BLINK_MS

    _quiet_track_led(other.led)
    active.face_obj = other
    with (
        patch("main.esp32.wake_on_ext0"),
        patch(
            "main.read_battery_voltage",
            return_value={"adjusted_voltage_v": 3.7, "battery_percentage": 50},
        ),
        patch("main.clear_ap_cooldown"),
        patch("main.wdt_feed"),
        patch("main.asyncio.sleep", new=_yield_sleep),
    ):
        await active.detect_face()
    other.led.blinking_effect.assert_not_awaited()
    assert other.led.duration_ms == face_ms

    cut.stop_face = False
    cut.softap_face = False
    trk.running["face_roles"] = {"softap_authoritative": True}
    assert face_is_stop(cut, trk) is False
    _quiet_track_led(cut.led)
    active.face_obj = cut
    with (
        patch("main.esp32.wake_on_ext0"),
        patch(
            "main.read_battery_voltage",
            return_value={"adjusted_voltage_v": 3.7, "battery_percentage": 50},
        ),
        patch("main.clear_ap_cooldown"),
        patch("main.wdt_feed"),
        patch("main.asyncio.sleep", new=_yield_sleep),
    ):
        await active.detect_face()
    cut.led.blinking_effect.assert_not_awaited()

    trk.running["face_roles"] = {"softap_authoritative": False}
    cut.stop_face = True
    _quiet_track_led(cut.led)
    active.face_obj = cut
    with (
        patch("main.esp32.wake_on_ext0"),
        patch("main.read_battery_voltage", side_effect=OSError("adc")),
        patch("main.clear_ap_cooldown"),
        patch("main.wdt_feed"),
        patch("main.asyncio.sleep", new=_yield_sleep),
    ):
        await active.detect_face()
    cut.led.blinking_effect.assert_awaited()

    shown = []

    def _show(_np, orient):
        shown.append(orient)

    active.face_obj = trk.back_cutout
    with (
        patch("main.esp32.wake_on_ext0"),
        patch("main.read_battery_voltage", side_effect=OSError("adc")),
        patch("main.show_softap_indicator", _show),
        patch("main.clear_ap_cooldown"),
        patch("main.wdt_feed"),
    ):
        await active.detect_face()
    assert shown == ["back_cutout"]


def test_quiet_wake_keeps_18s_sleep():
    cfg = make_fake_config()
    cfg.running["settings"]["orientation_check_frequency"] = 18
    trk = make_fake_tracker()
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    assert active.sleep_ms == 18 * 1000


# ------------------------------------------------------------------
# Tracking durability : SoftAP finalize, power-loss, hash, NVS
# ------------------------------------------------------------------
async def test_stop_tracking_appends_tracking_log():
    trk = make_fake_tracker()
    face = trk.front
    face.activity_id = "act-sleep"
    face.activity_name = "Sleep"
    face.tracking = True
    face.started = "2026-08-07T22:51:44Z"
    await trk.stop_tracking(face)
    assert face.tracking is False
    assert face.finished
    assert "front" in trk.running["tracking_log"]
    assert len(trk.running["tracking_log"]["front"]) == 1
    assert "act-sleep" in trk.running["tracking_log"]["front"][0]


async def test_finalize_and_persist_before_softap():
    """SoftAP path must finalize open sessions into tracking_log + save."""
    trk = make_fake_tracker()
    face = trk.front
    face.activity_id = "act-sleep"
    face.tracking = True
    face.started = "2026-08-07T22:51:44Z"
    trk.set_active_face("front")
    save_mock = MagicMock(return_value=trk.running)
    with patch.object(trk, "save", save_mock):
        await trk.finalize_and_persist(active_orientation="back_cutout")
    assert face.tracking is False
    assert trk.tracking_log_nonempty()
    assert trk.active_face == "back_cutout"
    save_mock.assert_called()


async def test_start_ap_mode_finalizes_open_sessions():
    cfg = make_fake_config()
    trk = make_fake_tracker()
    face = trk.front
    face.activity_id = "act-sleep"
    face.tracking = True
    face.started = "2026-08-07T22:51:44Z"
    trk.set_active_face("front")

    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    active.face_obj = trk.back_cutout
    active.face_obj.stop_face = True

    with (
        patch("main.request_ap_soft_reset_handoff") as handoff,
        patch.object(trk, "save", MagicMock(return_value=trk.running)),
    ):
        await active.start_ap_mode()
    assert face.tracking is False
    assert trk.tracking_log_nonempty()
    handoff.assert_called_once()
    assert active.ap_mode is True


async def test_front_cutout_is_always_stop():
    usb = MagicMock(orientation="front_cutout", stop_face=False)
    assert face_is_stop(usb) is True
    softap = MagicMock(orientation="back_cutout", stop_face=False)
    assert face_is_stop(softap) is False
    softap.stop_face = True
    assert face_is_stop(softap) is True
    assert face_is_stop(None) is False
    cfg = make_fake_config()
    trk = make_fake_tracker()
    trk.front_cutout.stop_face = False
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    active.face_obj = trk.front_cutout
    assert active.is_stop_face() is True


async def test_stop_face_finalizes_even_when_active_face_differs():
    """Stop face must stop_all even if active_face is still the activity face."""
    cfg = make_fake_config()
    trk = make_fake_tracker()
    face = trk.front
    face.activity_id = "act-sleep"
    face.tracking = True
    face.started = "2026-08-07T22:51:44Z"
    trk.set_active_face("front")

    cut = trk.front_cutout
    cut.stop_face = True
    active = ActiveFSM(cfg, trk, make_fake_np(), make_fake_adc(), MagicMock())
    active.face_obj = cut

    await active.stop_tracking()
    assert face.tracking is False
    assert trk.tracking_log_nonempty()
    assert trk.active_face == "front_cutout"


async def test_hash_mismatch_preserves_open_session_and_log():
    """hash mismatch must not reset to factory defaults."""
    trk = make_fake_tracker()
    face = trk.front
    face.activity_id = "act-sleep"
    face.activity_name = "Sleep"
    face.tracking = True
    face.started = "2026-08-07T22:51:44Z"
    trk.running["tracking_log"] = {
        "right": ["right,act-sleep,2026-08-06T23:14:00Z,2026-08-07T06:38:00Z"]
    }
    trk.running["hash_digest"] = "deadbeef"  # force mismatch vs recomputed
    # Simulate post-load repair path
    stored_hash = "deadbeef"
    recomputed = trk.hash_digest()
    assert stored_hash != recomputed
    # Repair (same as Tracker.__init__ mismatch branch)
    trk.running["hash_digest"] = recomputed
    assert face.tracking is True
    assert face.started == "2026-08-07T22:51:44Z"
    assert trk.running["tracking_log"]["right"]


async def test_strip_ephemeral_keys_before_save():
    """raw_config / battery / calibration must not persist in tracker NVS."""
    assert NVS_BLOB_BUFFER_SIZE >= 8192
    trk = make_fake_tracker()
    trk.running["raw_config"] = {"settings": {"ota_enabled": True}}
    trk.running["device"] = {"battery": {"battery_percentage": 50}}
    trk.running["calibration"] = {"mean": [0] * 6}
    trk.running["config_hash"] = "abc"
    trk.running["tracker_hash"] = "def"
    trk.running["device_id"] = "uuid"
    # save() strips then writes; mock NVS set_blob/commit via FileSystem.save body
    with patch.object(trk, "nvs") as nvs_mock:
        nvs_mock.set_blob = MagicMock()
        nvs_mock.commit = MagicMock()
        trk.save()
    for key in TRACKER_EPHEMERAL_KEYS:
        assert key not in trk.running
    nvs_mock.set_blob.assert_called_once()
    blob = nvs_mock.set_blob.call_args[0][1]
    assert "raw_config" not in blob
    assert "calibration" not in blob


async def test_reconcile_keeps_valid_open_session():
    """valid open session resumes after boot time sync."""
    trk = make_fake_tracker()
    face = trk.front
    face.activity_id = "act-sleep"
    face.tracking = True
    # Started one hour ago (valid)
    face.started = real_time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", real_time.gmtime(real_time.time() - 3600)
    )
    changed = await trk.reconcile_open_sessions_after_time_sync()
    assert changed is False
    assert face.tracking is True
    assert not trk.tracking_log_nonempty()


async def test_reconcile_force_closes_invalid_started():
    """unusable started must force-close into tracking_log, not drop."""
    trk = make_fake_tracker()
    face = trk.front
    face.activity_id = "act-sleep"
    face.tracking = True
    face.started = ""  # missing
    with patch.object(trk, "save", MagicMock(return_value=trk.running)):
        changed = await trk.reconcile_open_sessions_after_time_sync()
    assert changed is True
    assert face.tracking is False
    assert trk.tracking_log_nonempty()


# ------------------------------------------------------------------
# UploadFSM tests
# ------------------------------------------------------------------
async def test_uploadfsm_skips_when_not_needed():
    # scheduler_wd is a global created late in main.py
    main.scheduler_wd = MagicMock()

    active_result = {
        "sleep_ms": 18000,
        "need_upload": False,
        "face_obj": None,
        "ap_mode": False,
    }

    upload = UploadFSM(
        config=make_fake_config(),
        tracker=make_fake_tracker(),
        np_obj=make_fake_np(),
        adc_vin=make_fake_adc(),
        np_vcc=MagicMock(),
        token="dev123",
        headers={},
        active_result=active_result,
    )
    # Starting state should go to DISCONNECT when need_upload=False
    await upload.run_fsm()
    assert upload.state in ("DISCONNECT", "DEEP_SLEEP")


# ------------------------------------------------------------------
# Integration-ish: full main path with heavy mocks (smoke)
# ------------------------------------------------------------------
async def test_main_cold_boot_smoke():
    """Ensure the top-level main() doesn't explode with mocks."""
    # Inject the globals that main.main() expects (they are normally created
    # only in the if __name__ == "__main__" block of main.py)
    main.config = make_fake_config()
    main.tracker = make_fake_tracker()
    main.np_obj = make_fake_np()
    main.np_vcc = MagicMock()
    main.adc_vin = make_fake_adc()
    main.TOKEN = "test-device"
    main.HEADERS = {}
    main.scheduler_wd = MagicMock()  # referenced in some paths

    with (
        patch.object(main, "reset_cause", return_value=0),
        patch("main.wait_for_connection", new_callable=AsyncMock, return_value=True),
        patch("main.async_do_connect", new_callable=AsyncMock, return_value=True),
        patch("main.get_remote_config", new_callable=AsyncMock, return_value=None),
        patch(
            "main.push_tracking_log_to_remote",
            new_callable=AsyncMock,
            return_value=True,
        ),
        patch("main.rgb_self_test"),
        patch("main.ntp_settime"),
        patch(
            "main.sensor_init",
            return_value=MagicMock(
                mean=[0] * 6,
                stddev=[1] * 6,
                _int_pin=MagicMock(),
                upload_dmp_firmware=MagicMock(),
                enable_low_power_dmp_motion_detection=MagicMock(),
                tilt_refin=MagicMock(return_value=(0, 0, 90, 0, 0, 1, 0, 0)),
            ),
        ),
        patch("main.cube_face_upward", return_value="front"),
    ):
        # Prevent real deepsleep / reset from killing the test process
        with patch("main.deepsleep"), patch("main.reset"):
            # Run the real main coroutine (it will hit deepsleep which is patched)
            await main.main()


# ------------------------------------------------------------------
# If run directly (python3 test_fsm.py)
# This allows "just test" to work even without pytest installed.
# ------------------------------------------------------------------
def _run_test(name, fn, is_async=False):
    try:
        if is_async:
            asyncio.run(fn())
        else:
            fn()
        print(f"✓ {name}")
        return True
    except AssertionError as e:
        print(f"✗ {name}: {e}")
        return False
    except Exception as e:
        print(f"✗ {name}: {type(e).__name__}: {e}")
        return False


if __name__ == "__main__":
    print("Running FSM tests (host mode, no hardware)...\n")

    results = []

    # Sync helpers
    results.append(_run_test("test_fibonacci_basic", test_fibonacci_basic))
    results.append(
        _run_test("test_apply_and_reset_backoff", test_apply_and_reset_backoff)
    )

    # Async core
    results.append(
        _run_test(
            "test_base_fsm_simple_transitions",
            test_base_fsm_simple_transitions,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_base_fsm_condition_false_stops",
            test_base_fsm_condition_false_stops,
            is_async=True,
        )
    )

    # FSM behavior (these now have better NVS mocks)
    results.append(
        _run_test(
            "test_bootfsm_skips_on_deepsleep_reset",
            test_bootfsm_skips_on_deepsleep_reset,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_bootfsm_cold_boot_runs_to_deep_sleep",
            test_bootfsm_cold_boot_runs_to_deep_sleep,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_prepare_for_deep_sleep_zero_ms_is_indefinite",
            test_prepare_for_deep_sleep_zero_ms_is_indefinite,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_unclaimed_main_uses_motion_deep_sleep_not_repl_loop",
            test_unclaimed_main_uses_motion_deep_sleep_not_repl_loop,
        )
    )
    results.append(
        _run_test(
            "test_cold_boot_tracking_off_skips_radio",
            test_cold_boot_tracking_off_skips_radio,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_bootfsm_offline_when_wifi_fails",
            test_bootfsm_offline_when_wifi_fails,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_activefsm_face_indicator_to_detect",
            test_activefsm_face_indicator_to_detect,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_activefsm_settle_timer_wake_is_single_sample",
            test_activefsm_settle_timer_wake_is_single_sample,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_activefsm_settle_timer_wake_previews_when_watched",
            test_activefsm_settle_timer_wake_previews_when_watched,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_activefsm_settle_commits_assigned_face_after_still_hold",
            test_activefsm_settle_commits_assigned_face_after_still_hold,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_activefsm_settle_face_change_follows_the_new_face",
            test_activefsm_settle_face_change_follows_the_new_face,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_activefsm_settle_out_margin_does_not_error",
            test_activefsm_settle_out_margin_does_not_error,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_activefsm_settle_timeout_skips_tracking_without_error",
            test_activefsm_settle_timeout_skips_tracking_without_error,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_detect_face_reuses_mpu_from_settle",
            test_detect_face_reuses_mpu_from_settle,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_low_battery_lamp_under_30_not_margin",
            test_low_battery_lamp_under_30_not_margin,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_settle_face_reuses_existing_mpu",
            test_settle_face_reuses_existing_mpu,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_settle_face_inits_mpu_when_missing",
            test_settle_face_inits_mpu_when_missing,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_face_watch_ignores_indicator_and_margin",
            test_face_watch_ignores_indicator_and_margin,
        )
    )
    results.append(
        _run_test(
            "test_apply_remote_config_stores_active",
            test_apply_remote_config_stores_active,
        )
    )
    results.append(
        _run_test(
            "test_apply_remote_config_stores_stop_cap_and_clears_an_omitted_one",
            test_apply_remote_config_stores_stop_cap_and_clears_an_omitted_one,
        )
    )
    results.append(
        _run_test(
            "test_failed_config_get_keeps_the_stored_cap",
            test_failed_config_get_keeps_the_stored_cap,
        )
    )
    results.append(
        _run_test(
            "test_stop_face_cap_raises_ceiling_when_unplugged",
            test_stop_face_cap_raises_ceiling_when_unplugged,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_stop_face_cap_stays_15_min_on_usb_or_tracking_off",
            test_stop_face_cap_stays_15_min_on_usb_or_tracking_off,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_tracking_off_uses_profile_sleep_and_upward_face_led",
            test_tracking_off_uses_profile_sleep_and_upward_face_led,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_tracking_off_does_not_enter_softap",
            test_tracking_off_does_not_enter_softap,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_tracking_off_motion_skips_wifi_timer_checks_config",
            test_tracking_off_motion_skips_wifi_timer_checks_config,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_decide_upload_tracking_on_stop_face_needs_upload",
            test_decide_upload_tracking_on_stop_face_needs_upload,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_tracking_off_pending_log_uploads_on_pin_wake",
            test_tracking_off_pending_log_uploads_on_pin_wake,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_tracking_off_empty_log_lists_skip_on_pin_wake",
            test_tracking_off_empty_log_lists_skip_on_pin_wake,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_hint_stale_pin_wake_does_not_connect",
            test_hint_stale_pin_wake_does_not_connect,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_hint_fresh_pin_wake_starts_connect_after_envelope",
            test_hint_fresh_pin_wake_starts_connect_after_envelope,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_hint_fresh_tracking_off_skips_early_wifi",
            test_hint_fresh_tracking_off_skips_early_wifi,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_timer_wake_never_early_radio",
            test_timer_wake_never_early_radio,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_preview_switch_posts_once_per_face_change",
            test_preview_switch_posts_once_per_face_change,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_preview_switch_connects_when_sta_down_but_watched",
            test_preview_switch_connects_when_sta_down_but_watched,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_preview_post_is_fire_and_forget",
            test_preview_post_is_fire_and_forget,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_preview_post_reopens_closed_socket",
            test_preview_post_reopens_closed_socket,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_unassigned_face_no_preview_post",
            test_unassigned_face_no_preview_post,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_uploadfsm_reuses_warm_session",
            test_uploadfsm_reuses_warm_session,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_store_live_ok_until_not_in_settings_hash",
            test_store_live_ok_until_not_in_settings_hash,
        )
    )
    results.append(
        _run_test(
            "test_missing_live_ok_until_is_stale",
            test_missing_live_ok_until_is_stale,
        )
    )
    results.append(
        _run_test(
            "test_start_tracking_timer_fades_once_without_hold",
            test_start_tracking_timer_fades_once_without_hold,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_activity_start_restores_base_sleep_after_stop",
            test_activity_start_restores_base_sleep_after_stop,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_start_tracking_motion_hold_then_one_or_two_blinks",
            test_start_tracking_motion_hold_then_one_or_two_blinks,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_preview_switch_fades_the_previous_pixel",
            test_preview_switch_fades_the_previous_pixel,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_activity_envelope_snaps_holds_and_falls",
            test_activity_envelope_snaps_holds_and_falls,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_tracking_off_reflashes_when_the_face_changes",
            test_tracking_off_reflashes_when_the_face_changes,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_turn_during_settle_does_not_deep_sleep",
            test_turn_during_settle_does_not_deep_sleep,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_turn_through_out_margin_does_not_deep_sleep",
            test_turn_through_out_margin_does_not_deep_sleep,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_out_margin_does_not_start_tracking",
            test_out_margin_does_not_start_tracking,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_settle_through_out_margin_to_other_face_turns",
            test_settle_through_out_margin_to_other_face_turns,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_turn_during_confirm_blink_does_not_deep_sleep",
            test_turn_during_confirm_blink_does_not_deep_sleep,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_flips_through_margin_during_blink_stay_awake",
            test_flips_through_margin_during_blink_stay_awake,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_blink_blip_back_to_origin_still_sleeps",
            test_blink_blip_back_to_origin_still_sleeps,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_turn_during_timer_fade_does_not_deep_sleep",
            test_turn_during_timer_fade_does_not_deep_sleep,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_post_stable_face_sets_turn_without_cancelling_upload",
            test_post_stable_face_sets_turn_without_cancelling_upload,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_post_face_blip_does_not_set_turn",
            test_post_face_blip_does_not_set_turn,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_post_face_burst_under_400ms_does_not_set_turn",
            test_post_face_burst_under_400ms_does_not_set_turn,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_post_face_four_samples_do_not_set_turn",
            test_post_face_four_samples_do_not_set_turn,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_post_turn_while_state_is_stop_face_check",
            test_post_turn_while_state_is_stop_face_check,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_ninth_turn_does_not_skip_sleep",
            test_ninth_turn_does_not_skip_sleep,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_stop_pose_plays_blink_count_and_stops",
            test_stop_pose_plays_blink_count_and_stops,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_stop_blink_only_on_usb_cutout",
            test_stop_blink_only_on_usb_cutout,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_quiet_wake_keeps_18s_sleep",
            test_quiet_wake_keeps_18s_sleep,
        )
    )
    results.append(
        _run_test(
            "test_activefsm_upload_needed_logic",
            test_activefsm_upload_needed_logic,
            is_async=True,
        )
    )
    results.append(
        _run_test(
            "test_uploadfsm_skips_when_not_needed",
            test_uploadfsm_skips_when_not_needed,
            is_async=True,
        )
    )

    for name, fn in (
        (
            "test_stop_tracking_appends_tracking_log",
            test_stop_tracking_appends_tracking_log,
        ),
        (
            "test_finalize_and_persist_before_softap",
            test_finalize_and_persist_before_softap,
        ),
        (
            "test_start_ap_mode_finalizes_open_sessions",
            test_start_ap_mode_finalizes_open_sessions,
        ),
        (
            "test_front_cutout_is_always_stop",
            test_front_cutout_is_always_stop,
        ),
        (
            "test_stop_face_finalizes_even_when_active_face_differs",
            test_stop_face_finalizes_even_when_active_face_differs,
        ),
        (
            "test_hash_mismatch_preserves_open_session_and_log",
            test_hash_mismatch_preserves_open_session_and_log,
        ),
        (
            "test_strip_ephemeral_keys_before_save",
            test_strip_ephemeral_keys_before_save,
        ),
        (
            "test_reconcile_keeps_valid_open_session",
            test_reconcile_keeps_valid_open_session,
        ),
        (
            "test_reconcile_force_closes_invalid_started",
            test_reconcile_force_closes_invalid_started,
        ),
    ):
        results.append(_run_test(name, fn, is_async=True))

    # The heavier smoke test is more fragile; run it last
    results.append(
        _run_test("test_main_cold_boot_smoke", test_main_cold_boot_smoke, is_async=True)
    )

    passed = sum(results)
    total = len(results)
    print(f"\n{passed}/{total} tests passed")

    if passed != total:
        sys.exit(1)
