# SoftAP early gate — MUST stay before heavy imports.
# After machine.soft_reset() the heap is clean; we bring SoftAP up here (no boot.py).
# RTC marks: FBAP1 = run SoftAP on this boot; APDON = already tried this SoftAP cutout.
_AP_BOOT_MARK = b"FBAP1"
_AP_DONE_MARK = b"APDON"


def _early_softap_gate():
    """If ActiveFSM requested SoftAP via soft_reset, run portal before loading main stack."""
    try:
        from machine import RTC, reset_cause
    except Exception:
        return
    try:
        from machine import SOFT_RESET
    except ImportError:
        SOFT_RESET = 5  # MicroPython ESP32
    try:
        rtc = RTC()
        mem = rtc.memory()
    except Exception:
        return
    if not mem or len(mem) < 5 or mem[:5] != _AP_BOOT_MARK:
        return
    # Stale FBAP1 after power-on/hard reset must not steal BootFSM (WiFi/NTP/config).
    try:
        cause = reset_cause()
    except Exception:
        cause = -1
    if cause != SOFT_RESET:
        try:
            rtc.memory(b"")
        except Exception:
            pass
        return
    try:
        rtc.memory(_AP_DONE_MARK)
    except Exception:
        pass
    try:
        gc.collect()
        import ap_session

        # Success: portal then deepsleep (does not return).
        # Failure: returns so heavy imports + BootFSM/ActiveFSM still run.
        ap_session.run()
        gc.collect()
    except Exception as e:
        try:
            from settings import dprint

            dprint("early SoftAP gate:", e)
        except Exception:
            pass


_early_softap_gate()

# --- normal firmware (heavy imports only after SoftAP gate) ---
# E402 ignored for this file in pyproject.toml (gate before models/MPU/http).
import gc
from http import (
    async_post_request,
    async_rotate_device_token,
    close_cloud_session,
    cloud_session,
    is_http_auth_error,
)

import esp32
import neopixel
import uasyncio as asyncio
import utime as time
from credentials import (
    load_ap_psk,
    load_credentials,
    load_live_ok_until,
    print_missing_ap_psk_repl,
    store_live_ok_until,
)
from machine import (
    DEEPSLEEP_RESET,
    PIN_WAKE,
    RTC,
    Pin,
    Timer,
    deepsleep,
    freq,
    reset,
    reset_cause,
    wake_reason,
)
from off_check import coerce_check_s, mpu_motion, sleep_seconds
from models import (
    BaseFSM,
    Config,
    Tracker,
    Transition,
    to_serializable,
)

try:
    from models import (
        face_is_softap,
        face_is_stop,
        indicator_orientations,
        softap_authoritative,
    )
except ImportError:
    # The installed image freezes an older models module. These names live here.
    _SOFTAP_ORIENTATIONS = ("front_cutout", "back_cutout")

    def softap_authoritative(tracker):
        try:
            roles = tracker.running.get("face_roles") or {}
        except Exception:
            return False
        return isinstance(roles, dict) and roles.get("softap_authoritative") is True

    def face_is_stop(face, tracker=None):
        if face is None:
            return False
        if softap_authoritative(tracker):
            return getattr(face, "stop_face", None) is True
        if getattr(face, "orientation", None) == USB_CUTOUT:
            return True
        return bool(getattr(face, "stop_face", False))

    def face_is_softap(face, tracker=None):
        if face is None:
            return False
        orientation = getattr(face, "orientation", None)
        if softap_authoritative(tracker):
            if orientation not in _SOFTAP_ORIENTATIONS:
                return False
            if getattr(face, "softap_face", None) is not True:
                return False
            other = "front_cutout" if orientation == "back_cutout" else "back_cutout"
            other_face = getattr(tracker, other, None)
            if other_face is not None and getattr(other_face, "softap_face", None) is True:
                return False
            return True
        return orientation == SOFTAP_CUTOUT

    def indicator_orientations(tracker):
        names = list(FACES) + [USB_CUTOUT, SOFTAP_CUTOUT]
        chosen = []
        for name in names:
            face = getattr(tracker, name, None)
            if face is None or not getattr(face, "activity_id", ""):
                continue
            if face_is_softap(face, tracker):
                continue
            chosen.append(name)
        return chosen
from mpu6050 import cube_face_upward, sample_face_accel, sensor_init
from network_helper import (
    async_do_connect,
    release_sta,
    release_wifi_radios,
    stop_softap,
)
import network_helper
from ntptime import settime as ntp_settime
from rgb import (
    blink_tracking_off,
    ease_in_out_quad,
    _pixel_count,
    pinout,
    set_all_pixels,
)

try:
    from rgb import show_softap_indicator
except ImportError:
    from rgb import SOFTAP_LED_COLOR, set_cutout_triad_static

    def show_softap_indicator(np_obj, orientation):
        if orientation not in ("front_cutout", "back_cutout"):
            return
        set_cutout_triad_static(np_obj, orientation, SOFTAP_LED_COLOR)
from settings import (
    CONFIRM_BLINK_MS,
    CONFIRM_FADE_MS,
    CONFIRM_HOLD_MS,
    CPU_FREQ_HZ,
    DEFAULT_BAT_CAPACITY,
    dprint,
    DEFAULT_INDICATOR_BLINK_DURATION,
    DEFAULT_SLEEP_TIME,
    DEFAULT_UPLOAD_FRQ,
    FACES,
    I2C_SCL,
    I2C_SDA,
    IDENTIFY_FLASHES,
    IDENTIFY_GREEN,
    IDENTIFY_OFF_MS,
    IDENTIFY_ON_MS,
    MAX_INTENSITY,
    MAX_SLEEP_TIME,
    MPU_INT_PIN,
    NP_DATA_PIN,
    NUM_LEDS,
    PICKUP_FALL_MS,
    PICKUP_FALL_STEPS,
    PICKUP_SOLID_MS,
    SETTLE_HZ,
    SETTLE_MOVE_G,
    SETTLE_STILL_MS,
    SETTLE_TIMEOUT_S,
    TRACKING_OFF_FLASHES,
    TRIAD_FACES,
    SOFTAP_CAPTIVE_PORTAL_ENABLED,
    LIVE_EVENT_MAX_PER_WAKE,
    PREVIEW_HTTP_MS,
    SOFTAP_CUTOUT,
    TIMER_NUM,
    USB_CUTOUT,
    USB_VOLTAGE_THRESHOLD,
    configure_board_hw,
)
from util import (
    accel_delta,
    read_battery_voltage,
    rgb_self_test,
    settle_step,
    str_to_epoch,
    suppress,
    time_iso,
)

try:
    from util import apply_stored_cap, should_reset_backoff, stop_face_ceiling
except ImportError:
    apply_stored_cap = None
    should_reset_backoff = None
    stop_face_ceiling = None
if apply_stored_cap is None or should_reset_backoff is None or stop_face_ceiling is None:
    from settings import apply_stored_cap, should_reset_backoff, stop_face_ceiling


def cutout_indices(orientation):
    """LED indices for a cutout triad. None when the name is not a cutout."""
    faces = TRIAD_FACES.get(orientation)
    if not faces:
        return None
    return [pinout[name]["led"] for name in faces if name in pinout]


def _led_peak(led):
    """Same 0-255 peak the fade uses from the calibrated upper band."""
    return (
        int(getattr(led, "r_upper_calibrated", 0) / 1023 * 255),
        int(getattr(led, "g_upper_calibrated", 0) / 1023 * 255),
        int(getattr(led, "b_upper_calibrated", 0) / 1023 * 255),
    )


async def _envelope_sleep_ms(ms):
    fn = getattr(asyncio, "sleep_ms", None)
    if fn is not None:
        await fn(int(ms))
        return
    await asyncio.sleep(int(ms) / 1000.0)


def _paint_scaled(np, peaks, scale):
    lit = {index for index, _rgb in peaks}
    for i in range(_pixel_count(np)):
        if i not in lit:
            np[i] = (0, 0, 0)
    for index, (red, green, blue) in peaks:
        np[index] = (int(red * scale), int(green * scale), int(blue * scale))
    write = getattr(np, "write", None)
    if write is not None:
        write()


def _peaks_for(leds):
    peaks = []
    for led in leds or ():
        index = getattr(led, "led_index", None)
        if index is None:
            continue
        peaks.append((index, _led_peak(led)))
    return peaks


# Blink half is 128 steps. That frame time is what looks smooth.
_BLINK_STEP_MS = max(1, (CONFIRM_BLINK_MS // 2) // 128)
# Preview handoff. 4 ms frames, 400 ms, then the old LED is off.
_FADE_FRAME_MS = 4
_PREVIEW_OFF_MS = 400
_DITHER_PHASE = (0, 2, 1, 3)


async def _quad_fall(np, peaks, total_ms, steps, stop=None):
    """Ease to black at the blink's frame time. A 15 ms step looks stepped."""
    fine = max(1, int(total_ms) // _BLINK_STEP_MS)
    steps = max(int(steps) or 1, fine)
    base = int(total_ms) // steps
    if base < 1:
        base = 1
    extra = int(total_ms) - base * steps
    for step in range(steps + 1):
        if stop is not None and stop():
            _paint_scaled(np, peaks, 0.0)
            return
        scale = 1.0 - ease_in_out_quad(step / steps)
        _paint_scaled(np, peaks, scale)
        if step >= steps:
            break
        delay = base + (1 if step < extra else 0)
        await _envelope_sleep_ms(delay)


async def activity_wake_envelope(np, leds, stop=None):
    """Snap assigned pixels on, hold, then ease them to black.

    Lives in main.py so a filesystem copy runs on an older frozen image.
    Other pixels stay off. The caller starts Wi-Fi at the solid, so this
    hold overlaps the handshake. stop() means the cube is snoozed: go dark
    and skip the rest of the hold and the fall.
    """
    if np is None:
        return
    if stop is not None and stop():
        return
    peaks = _peaks_for(leds)
    _paint_scaled(np, peaks, 1.0)
    left = PICKUP_SOLID_MS
    while left > 0:
        if stop is not None and stop():
            _paint_scaled(np, peaks, 0.0)
            return
        slice_ms = 100 if left > 100 else left
        await _envelope_sleep_ms(slice_ms)
        left -= slice_ms
    if stop is not None and stop():
        _paint_scaled(np, peaks, 0.0)
        return
    await _quad_fall(np, peaks, PICKUP_FALL_MS, PICKUP_FALL_STEPS, stop=stop)


async def fade_led_black(np, led, ms, steps=None):
    """Quad-ease one face pixel to black. Other pixels stay off."""
    if np is None or led is None:
        return
    if steps is None:
        steps = PICKUP_FALL_STEPS
    await _quad_fall(np, _peaks_for((led,)), ms, steps)


def _fade_channel(peak, elapsed_ms, duration_ms, frame_index, gap_ms, previous):
    """One wire code on the way to black. A frame moves at most one code."""
    if peak <= 0 or duration_ms <= 0 or elapsed_ms >= duration_ms:
        level = 0
    elif elapsed_ms <= 0:
        level = peak
    else:
        target = peak * (1.0 - ease_in_out_quad(elapsed_ms / duration_ms))
        if target <= 0:
            level = 0
        else:
            base = int(target)
            if base >= peak:
                level = peak
            elif gap_ms > _FADE_FRAME_MS * 2:
                level = base
            else:
                bucket = int((target - base) * 4)
                if bucket < 0:
                    bucket = 0
                elif bucket > 4:
                    bucket = 4
                level = base + (1 if _DITHER_PHASE[frame_index & 3] < bucket else 0)
                if level > peak:
                    level = peak
    if previous is None:
        return level
    if gap_ms > _FADE_FRAME_MS * 2:
        return previous if level > previous else level
    if level > previous + 1:
        return previous + 1
    if level + 1 < previous:
        return previous - 1
    return level


def _mono_ms():
    fn = getattr(time, "ticks_ms", None)
    if fn is not None:
        return fn()
    return int(time.monotonic() * 1000)


def _mono_diff(later, earlier):
    fn = getattr(time, "ticks_diff", None)
    if fn is not None:
        return fn(later, earlier)
    return later - earlier


async def _fade_one_pixel(np, led, total_ms):
    """Step one index toward black every 4 ms. Leave every other pixel as it is."""
    index = getattr(led, "led_index", None)
    if np is None or index is None:
        return
    red, green, blue = _led_peak(led)
    duration = total_ms if total_ms > 0 else 1
    origin = _mono_ms()
    cursor = 0
    last_elapsed = None
    frame_index = 0
    prev = [None, None, None]
    write = getattr(np, "write", None)
    while True:
        wall = _mono_diff(_mono_ms(), origin)
        if wall < 0:
            wall = 0
        elapsed = wall if wall > cursor else cursor
        if elapsed > duration:
            elapsed = duration
        gap = _FADE_FRAME_MS if last_elapsed is None else elapsed - last_elapsed
        if gap < 1:
            gap = 1
        red_now = _fade_channel(red, elapsed, duration, frame_index, gap, prev[0])
        green_now = _fade_channel(green, elapsed, duration, frame_index, gap, prev[1])
        blue_now = _fade_channel(blue, elapsed, duration, frame_index, gap, prev[2])
        prev[0] = red_now
        prev[1] = green_now
        prev[2] = blue_now
        if elapsed >= duration:
            red_now = green_now = blue_now = 0
        np[index] = (red_now, green_now, blue_now)
        if write is not None:
            write()
        last_elapsed = elapsed
        if elapsed >= duration:
            return
        cursor = elapsed + _FADE_FRAME_MS
        if cursor > duration:
            cursor = duration
        wall = _mono_diff(_mono_ms(), origin)
        if wall < 0:
            wall = 0
        delay = cursor - wall
        if delay < 1:
            delay = 1
        await _envelope_sleep_ms(delay)
        frame_index += 1

# 240Mhz Note: Going lower cause led flicker due to software based async execution
freq(CPU_FREQ_HZ)


def _read_mpu_settle(sensor, where="imu"):
    """One MPU sample for live settle: ((x, y, z) in g, face name)."""
    try:
        accel, face = sample_face_accel(sensor)
    except Exception as exc:
        dbg_face(where + "-fail", type(exc).__name__)
        raise
    dbg_face(where, face, accel)
    return accel, face


def _g2(value):
    try:
        return str(round(float(value), 2))
    except Exception:
        return "-"


_dbg_state = {"ms": 0, "face": None}


def dbg_face(where, face, accel=None, force=False):
    """Short face line. A change always prints. A steady face prints about 4 Hz."""
    now = time.ticks_ms()
    changed = face != _dbg_state["face"]
    if not force and not changed and time.ticks_diff(now, _dbg_state["ms"]) < 250:
        return
    _dbg_state["ms"] = now
    _dbg_state["face"] = face
    ax = ay = az = "-"
    if accel and len(accel) >= 3:
        ax, ay, az = _g2(accel[0]), _g2(accel[1]), _g2(accel[2])
    dprint("DBG", now, where, face, ax, ay, az)


def face_watch_turn(state, indicator, previous, name):
    """A real face change outside the indicator. The motion pin cannot name a face."""
    if state == indicator:
        return False
    if not name or name in ("out_margin", "unknown") or not previous:
        return False
    return name != previous


# ----------------------------------
# -- Global objects & credentials --
# ----------------------------------
# Strip is built after configure_board_hw() (GPIO 7 rail before GPIO 8 data).
np_obj = None
np_vcc = None
adc_vin = None

device_cred = load_credentials()
# Do NOT raise SystemExit here — on MicroPython that soft-reboots and loops.
# Fall through to a clean end of main.py so the friendly REPL stays up for upload.
CREDENTIALS_OK = bool(
    device_cred and device_cred.get("device_id") and device_cred.get("device_token")
)
if not CREDENTIALS_OK:
    print("=" * 48)
    print("Unclaimed cube.")
    print("  Pair from the cube Wi-Fi. Keep USB plugged in.")
    print("=" * 48)
    TOKEN = ""
    HEADERS = {}
    API_BASE = "https://api.flipbuddy.app/v1/api/"
else:
    TOKEN = device_cred["device_id"]
    HEADERS = {
        "Device-ID": device_cred["device_id"],
        "Device-Token": device_cred["device_token"],
        "User-Agent": "Mozilla/5.0 (compatible; FlipBuddy/ESP32; +https://flipbuddy.app)",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.5",
        "Connection": "keep-alive",
    }
    API_BASE = device_cred.get("api_url", "https://api.flipbuddy.app/v1/api/")
    if not API_BASE.endswith("/"):
        API_BASE += "/"

rtc_mem = RTC()

_UNIX_2000 = 946684800
_RTC_SANE_YEAR = 2024
_wake_remote_config = None


def sta_is_connected():
    try:
        import network

        return bool(network.WLAN(network.STA_IF).isconnected())
    except Exception:
        return False


def rtc_clock_sane():
    try:
        return time.localtime()[0] >= _RTC_SANE_YEAR
    except Exception:
        return False


def now_unix():
    try:
        now = int(time.time())
    except Exception:
        return 0
    if now < 1_000_000_000:
        now += _UNIX_2000
    return now


def hint_is_fresh():
    """True when RTC is sane and NVS live_ok_until is a future unix epoch."""
    if not rtc_clock_sane():
        return False
    until = None
    try:
        until = load_live_ok_until()
    except Exception:
        until = None
    if until is None:
        return False
    try:
        u = int(until)
    except (TypeError, ValueError):
        return False
    if u <= 0:
        return False
    return now_unix() < u


def remember_live_ok_until(remote):
    """Persist GET live_ok_until outside Config.settings (hash stays clean)."""
    if not isinstance(remote, dict):
        return
    if "live_ok_until" not in remote:
        with suppress(Exception):
            store_live_ok_until(0)
        return
    try:
        u = int(remote.get("live_ok_until"))
    except (TypeError, ValueError):
        return
    with suppress(Exception):
        store_live_ok_until(u)


def _recover_http_auth(config):
    from pairing import recover_after_auth_reject

    recover_after_auth_reject(config)


async def get_remote_config(config=None):
    """Fetch remote configuration on the wake HttpSession (full Content-Length body)."""
    global _wake_remote_config
    if isinstance(_wake_remote_config, dict):
        return _wake_remote_config
    try:
        sess = cloud_session()
        if not sess.is_open():
            if not await sess.open(API_BASE):
                return False
        raw = await sess.request(
            "GET",
            API_BASE + "sensor/data/%s/" % TOKEN,
            headers=HEADERS,
            timeout=30,
        )
        if is_http_auth_error(raw):
            _recover_http_auth(config)
            return False
        if not raw:
            return False
        import ujson as json

        obj = json.loads(raw)
        if not isinstance(obj, dict) or "settings" not in obj:
            dprint("remote config JSON incomplete", len(raw or b""))
            return False
        remember_live_ok_until(obj)
        _wake_remote_config = obj
        return obj
    except Exception as e:
        dprint("get_remote_config:", e)
        return False


async def push_tracking_log_to_remote(data, timeout=5, config=None):
    """Push tracking log data to the remote server asynchronously and return success status."""
    dprint("API_BASE:", API_BASE)
    try:
        # Rotate may issue a new token (saved to NVS). Also refresh in-memory
        # HEADERS so this same wake's POST does not still send the old token.
        sess = cloud_session()
        if not sess.is_open():
            await sess.open(API_BASE)
        new_token = await async_rotate_device_token(
            API_BASE + "sensor/token/rotate/", session=sess
        )
        if is_http_auth_error(new_token):
            _recover_http_auth(config)
            return False
        if new_token:
            HEADERS["Device-Token"] = new_token
        posted = await async_post_request(
            API_BASE + "sensor/data/",
            data,
            extra_header=HEADERS,
            timeout=timeout,
            session=sess,
        )
        if is_http_auth_error(posted):
            _recover_http_auth(config)
            return False
        return posted is not None
    except Exception:
        return False


def retrieve_last_backoff(default_sleep_time):
    """Retrieve the last backoff state from RTC memory."""
    backoff_state = rtc_mem.memory()
    if backoff_state:
        # Ignore AP markers and other non-backoff payloads
        prefix = backoff_state[:5]
        if prefix in (_AP_BOOT_MARK, _AP_DONE_MARK):
            return 0, default_sleep_time
        try:
            backoff_counter, prev_sleep_time = map(
                int, backoff_state.decode().split(",")
            )
        except ValueError:
            backoff_counter, prev_sleep_time = 0, default_sleep_time
    else:
        backoff_counter, prev_sleep_time = 0, default_sleep_time
    return backoff_counter, prev_sleep_time


def is_ap_cooldown():
    """True if we already attempted AP for this SoftAP-cutout placement."""
    try:
        mem = rtc_mem.memory()
        return bool(mem and mem[:5] == _AP_DONE_MARK)
    except Exception:
        return False


def set_ap_cooldown():
    """Block another AP clean-reboot until the SoftAP cutout is left."""
    try:
        rtc_mem.memory(_AP_DONE_MARK)
    except Exception:
        pass


def clear_ap_cooldown():
    """Allow AP again after leaving the SoftAP cutout."""
    try:
        mem = rtc_mem.memory()
        if mem and mem[:5] in (_AP_DONE_MARK, _AP_BOOT_MARK):
            reset_backoff(DEFAULT_SLEEP_TIME)
    except Exception:
        pass


def request_ap_soft_reset_handoff():
    """Soft-reset into early SoftAP gate (clean heap). Does not return on success."""
    rtc_mem.memory(_AP_BOOT_MARK)
    dprint("AP mode: soft_reset -> early SoftAP gate...")

    global scheduler_wd
    try:
        if "scheduler_wd" in globals() and scheduler_wd is not None:
            scheduler_wd.deinit()
            scheduler_wd = None
    except Exception:
        pass

    release_sta()
    stop_softap()
    time.sleep_ms(100)

    try:
        from machine import soft_reset

        soft_reset()
    except (ImportError, AttributeError):
        dprint("AP mode: soft_reset unavailable, machine.reset() fallback")
        time.sleep_ms(50)
        reset()


def fibonacci(n, default_sleep_time, max_sleep_time):
    """Calculate the nth Fibonacci number, capped at max_sleep_time."""
    a, b = default_sleep_time, default_sleep_time
    for _ in range(n):
        a, b = b, a + b
        if b >= max_sleep_time:
            return max_sleep_time
    return b


def apply_backoff(default_sleep_time, max_sleep_time):
    """Apply Fibonacci backoff and store state in RTC memory."""
    backoff_counter, _ = retrieve_last_backoff(default_sleep_time)
    backoff_counter += 1
    sleep_time = fibonacci(backoff_counter, default_sleep_time, max_sleep_time)
    rtc_mem.memory(f"{backoff_counter},{sleep_time}".encode())
    return sleep_time


def reset_backoff(default_sleep_time):
    """Reset backoff counter and sleep time."""
    rtc_mem.memory(f"0,{default_sleep_time}".encode())


def store_stop_face_cap(config, remote):
    """A successful config body. A failed GET (not a dict) leaves the stored cap."""
    if not isinstance(remote, dict):
        return
    running = getattr(config, "running", None)
    if not isinstance(running, dict):
        return
    inner = remote.get("settings")
    if not isinstance(inner, dict):
        inner = {}
    apply_stored_cap(running.get("settings"), inner)


async def wait_for_connection(retry_interval=0.3, max_attempts=2):
    """Asynchronously wait for WiFi connection with retries.

    If credentials are missing, do not retry. Empty scan still attempts connect
    (radio may not be ready yet); only explicit no_creds aborts early.
    First attempt uses last-AP fast reconnect; the second is scan fallback.
    """
    attempts = 0
    try:
        while attempts < max_attempts:
            wdt_feed()
            if await async_do_connect(timeout=5):
                return True
            # no_creds: nothing to try. no_ssid after empty scan is no longer terminal
            # (network_helper falls back to trying configured SSIDs).
            if network_helper.last_connect_status == "no_creds":
                dprint(f"WiFi give up early ({network_helper.last_connect_status})")
                return False
            attempts += 1
            dprint(f"Connection retry {attempts}/{max_attempts}")
            wdt_feed()
            await asyncio.sleep(retry_interval)
        return False
    except Exception:
        dprint("wait_for_connection exception")
        return False


async def disconnect_wifi():
    """Disconnect station Wi-Fi without constructing interfaces unnecessarily."""
    try:
        release_sta()
        stop_softap()
    except OSError as e:
        dprint("disconnect_wifi:", e)
    await asyncio.sleep(0.1)


async def sync_time_if_possible():
    """NTP when online. Boot does this once; upload path re-syncs so RTC does not drift."""
    try:
        ntp_settime()
        dprint("NTP synced", time_iso(time.localtime()))
        return True
    except Exception as e:
        dprint("NTP failed:", e)
        return False


async def prepare_for_deep_sleep(
    np_vcc=None,
    np_obj=None,
    sleep_ms=None,
    face_obj=None,
    tracker=None,
    do_mpu_config=True,
):
    """Centralized preparation for deep sleep.

    - All LED tasks cancelled + inactive (so no background work keeps things alive)
    - LED strip fully blacked out via np_obj
    - DATA pin forced low (prevents back-powering the strip through the data line when VCC gated)
    - np_vcc gate turned off (no current to RGB LEDs)
    - MPU put into known low-power DMP motion detection state (for PIN_WAKE on motion)
    - WiFi fully disconnected
    - Watchdog timer deinitialized

    This is the single place that should perform the power-down sequence so that
    deep sleep current is minimized (target << 1mA when LEDs and MPU are correctly gated).
    """
    dprint("prepare_for_deep_sleep: powering down peripherals for minimal current draw")
    gc.collect()
    with suppress(Exception):
        await close_cloud_session()

    # Safe fallbacks to module-level objects
    if np_vcc is None:
        np_vcc = globals().get("np_vcc")
    if np_obj is None:
        np_obj = globals().get("np_obj")
    if sleep_ms is None:
        sleep_ms = DEFAULT_SLEEP_TIME * 1000

    if np_obj:
        try:
            np_obj.fill((0, 0, 0))
            np_obj.write()
        except Exception as e:
            dprint("np_obj blackout warning:", e)
    try:
        Pin(NP_DATA_PIN, Pin.OUT).value(0)
    except Exception as e:
        dprint("DATA pin force-low warning:", e)

    if np_vcc:
        try:
            np_vcc.off()
        except Exception as e:
            dprint("np_vcc.off() warning:", e)

    if do_mpu_config:
        try:
            s = sensor_init(
                enable_mpu=True,
                calibrate=False,
                mean=[0, 0, 0, 0, 0, 0],
                stddev=[1, 1, 1, 1, 1, 1],
                sda_pin=I2C_SDA,
                scl_pin=I2C_SCL,
                intruppt_pin=MPU_INT_PIN,
            )
            # S3: wake_on_gpio deep sleep raises. Prefer EXT0 when the port
            # supports it; timer wake still runs Mode A while hint is fresh.
            with suppress(Exception):
                esp32.wake_on_ext0(pin=s._int_pin, level=esp32.WAKEUP_ANY_HIGH)
            thr, div = mpu_motion(None)
            if hasattr(s, "configure_for_deep_sleep"):
                s.configure_for_deep_sleep(threshold=thr, sample_rate_div=div)
            else:
                s.enable_low_power_dmp_motion_detection(threshold=thr, sample_rate_div=div)
            dprint("MPU configured for low-power DMP motion detection (deep sleep)")
        except Exception as e:
            dprint("MPU deep-sleep config warning (non-fatal):", e)

    try:
        await disconnect_wifi()
    except Exception as e:
        dprint("disconnect_wifi warning:", e)

    global scheduler_wd
    try:
        if "scheduler_wd" in globals() and scheduler_wd is not None:
            scheduler_wd.deinit()
    except Exception as e:
        dprint("scheduler_wd.deinit() warning:", e)

    orient = getattr(face_obj, "orientation", None)
    dprint(
        "DBG sleep",
        int(sleep_ms),
        "face",
        orient,
        "cause",
        reset_cause(),
        "wake",
        wake_reason(),
    )
    if sleep_ms <= 0:
        dprint("Deep sleep until PIN_WAKE (no timer)")
        deepsleep()
    else:
        dprint("Deep sleep", sleep_ms // 1000, "s")
        deepsleep(sleep_ms)


async def _nap_ms(ms):
    fn = getattr(asyncio, "sleep_ms", None)
    if fn is not None:
        await fn(int(ms))
        return
    await asyncio.sleep(int(ms) / 1000.0)


def blink_cycles(previous, current):
    """One blink when this face matches the previous one. Otherwise two."""
    if not current or current == "out_margin":
        return 1
    if previous == current:
        return 1
    return 2


async def pairing_identify_blink_once(np_obj, np_vcc=None):
    """Four green flashes after config fetch. Off afterward."""
    if np_vcc:
        np_vcc.on()
        time.sleep_ms(50)
    for _ in range(IDENTIFY_FLASHES):
        set_all_pixels(np_obj, IDENTIFY_GREEN, intensity_level=MAX_INTENSITY)
        await _nap_ms(IDENTIFY_ON_MS)
        set_all_pixels(np_obj, "#000000")
        await _nap_ms(IDENTIFY_OFF_MS)


# ------------------------------------------
# -- BootFSM - first boot / cold start -------
# ------------------------------------------
class BootFSM(BaseFSM):
    S_FIRST_BOOT = "FIRST_BOOT"
    S_DEEP_SLEEP_WAKE = "DEEP_SLEEP_WAKE"
    S_SENSOR_INIT = "SENSOR_INIT"
    S_WIFI_CONNECT = "WIFI_CONNECT"
    S_SYNC_NTP = "SYNC_NTP"
    S_FETCH_CONFIG = "FETCH_CONFIG"
    S_CALIBRATE = "CALIBRATE"
    S_PARSE_FACES = "PARSE_FACES"
    S_APPLY_REMOTE = "APPLY_REMOTE"
    S_DISCONNECT = "DISCONNECT"
    S_DEEP_SLEEP = "DEEP_SLEEP"

    def __init__(self, config, tracker, np_obj=None, adc_vin=None, np_vcc=None):
        self.config = config
        self.tracker = tracker
        self.np_obj = np_obj
        self.adc_vin = adc_vin
        self.np_vcc = np_vcc
        self.state = self.S_FIRST_BOOT
        self.is_connected = False
        self.rules = {
            self.S_FIRST_BOOT: [
                Transition(
                    self.S_SENSOR_INIT, lambda: True, lambda: self.enter_sensor_init()
                ),
            ],
            self.S_DEEP_SLEEP_WAKE: [
                Transition(
                    "FACE_DETECT", lambda: True, lambda: self.wake_peripherals()
                ),
            ],
            self.S_SENSOR_INIT: [
                Transition(
                    self.S_WIFI_CONNECT, lambda: True, lambda: self.connect_wifi()
                ),
            ],
            # Online: NTP + remote face map. Offline: keep Tracker defaults and continue.
            self.S_WIFI_CONNECT: [
                Transition(
                    self.S_SYNC_NTP, lambda: self.is_connected, lambda: self.sync_ntp()
                ),
                Transition(
                    self.S_CALIBRATE,
                    lambda: not self.is_connected,
                    lambda: self.boot_offline(),
                ),
            ],
            self.S_SYNC_NTP: [
                Transition(
                    self.S_FETCH_CONFIG,
                    lambda: True,
                    lambda: self.fetch_config(),
                ),
            ],
            self.S_FETCH_CONFIG: [
                Transition(self.S_CALIBRATE, lambda: True, lambda: self.calibrate()),
            ],
            self.S_CALIBRATE: [
                Transition(
                    self.S_PARSE_FACES, lambda: True, lambda: self.parse_faces()
                ),
            ],
            self.S_PARSE_FACES: [
                Transition(
                    self.S_APPLY_REMOTE, lambda: True, lambda: self.apply_remote()
                ),
            ],
            self.S_APPLY_REMOTE: [
                Transition(self.S_DISCONNECT, lambda: True, lambda: self.disconnect()),
            ],
            self.S_DISCONNECT: [
                Transition(
                    self.S_DEEP_SLEEP, lambda: True, lambda: self.enter_deep_sleep()
                ),
            ],
        }
        self.remote_config = None

    def enter_sensor_init(self):
        dprint("Initializing sensor and uploading DMP firmware...")
        wdt_feed()

        # Check if we already have calibration data
        cal_data = self.config.running.get("calibration", {})
        mean = cal_data.get("mean")
        stddev = cal_data.get("stddev")

        # Only skip calibration if waking from deep sleep AND we have valid data.
        # Hard resets, power cycles, etc., should always re-calibrate.
        should_calibrate = True
        if reset_cause() == DEEPSLEEP_RESET and (mean and stddev):
            should_calibrate = False

        s = sensor_init(
            enable_mpu=True,
            sda_pin=I2C_SDA,
            scl_pin=I2C_SCL,
            intruppt_pin=MPU_INT_PIN,
            calibrate=should_calibrate,
            mean=mean,  # Pass existing data regardless
            stddev=stddev,
        )

        if should_calibrate:
            dprint("INFO: Performing full sensor calibration...")
            s.upload_dmp_firmware()
            self.config.running["calibration"]["mean"] = s.mean
            self.config.running["calibration"]["stddev"] = s.stddev
            self.config.apply(self.config.running)
            self.config.save()
            dprint("INFO: Calibration data saved to NVS.")
        else:
            dprint("INFO: Deep sleep wake. Using existing calibration data from NVS.")

        wdt_feed()

    async def connect_wifi(self):
        dprint("Connecting to WiFi...")
        wdt_feed()
        if await wait_for_connection():
            self.is_connected = True
        else:
            # Offline-first: no reboot loop — continue with default faces / NVS state.
            dprint("WiFi unavailable - continuing offline (default faces)")
            self.is_connected = False

    async def boot_offline(self):
        """First boot without network: keep calibrated sensor + NVS face state."""
        dprint("BootFSM offline: using NVS / default faces (no dashboard)")
        wdt_feed()
        # Light self-test so the user sees the cube is alive without cloud
        if self.np_vcc:
            self.np_vcc.on()
            time.sleep_ms(50)
        try:
            rgb_self_test(np_obj)
        except Exception as e:
            dprint("offline rgb_self_test:", e)
        # Item 2: after power-loss, resume or force-close open sessions (no silent drop).
        try:
            await self.tracker.reconcile_open_sessions_after_time_sync()
        except Exception as e:
            dprint("offline session reconcile:", e)
        self.tracker.apply(self.tracker.running)
        self.tracker.save()

    async def sync_ntp(self):
        dprint("Syncing NTP...")
        await sync_time_if_possible()
        wdt_feed()
        # Item 2: clock is trustworthy after NTP; resume or force-close open sessions.
        try:
            await self.tracker.reconcile_open_sessions_after_time_sync()
        except Exception as e:
            dprint("post-NTP session reconcile:", e)
        if self.np_vcc:
            self.np_vcc.on()
            time.sleep_ms(50)  # or 30-100ms for rail stabilization
        rgb_self_test(np_obj)

    async def fetch_config(self):
        dprint("Fetching remote config...")
        wdt_feed()
        self.remote_config = await get_remote_config(self.config)
        if not isinstance(self.remote_config, dict):
            self.remote_config = None
            return
        if self.remote_config:
            # Only apply + save if the meaningful settings actually changed.
            # This avoids unnecessary NVS commits (and was the original purpose of hash_digest).
            old_hash = self.config.running.get("hash_digest", "")
            self.config.apply_remote_config(self.remote_config)
            store_stop_face_cap(self.config, self.remote_config)
            new_hash = self.config.hash_digest()
            if new_hash != old_hash:
                self.config.apply(self.config.running)
                self.config.save()
            from pairing import pairing_identify_on

            if pairing_identify_on(self.config):
                await pairing_identify_blink_once(self.np_obj, self.np_vcc)

    async def calibrate(self):
        dprint("Applying calibration...")

    async def parse_faces(self):
        dprint("Parsing faces...")
        self.tracker.parse_faces()

    async def apply_remote(self):
        dprint("Applying remote face config...")
        if self.remote_config:
            # Guard using the (now cleaned) assignment hash so flips don't trigger saves.
            old_hash = self.tracker.running.get("hash_digest", "")
            self.tracker.apply_remote_config(self.remote_config)
            new_hash = self.tracker.hash_digest()
            if new_hash != old_hash:
                self.tracker.apply(self.tracker.running)
                self.tracker.save()
        else:
            dprint("No remote config - keeping local/default face map")

    async def disconnect(self):
        dprint("Disconnecting WiFi...")
        await disconnect_wifi()

    async def enter_deep_sleep(self):
        from pairing import pairing_identify_on

        if pairing_identify_on(self.config):
            dprint("BootFSM skip deep sleep (pairing identify)")
            return
        # Short sleep then DEEPSLEEP_RESET → ActiveFSM (online or offline tracking)
        dprint("BootFSM → deep sleep 100ms (hand off to ActiveFSM)")
        await prepare_for_deep_sleep(self.np_vcc, self.np_obj, 100, do_mpu_config=False)

    async def run(self):
        if reset_cause() == DEEPSLEEP_RESET:
            return "SKIP"
        await self.run_fsm()
        return "OK"


# -------------------------------------------
# -- ActiveFSM - face detection & tracking --
# -------------------------------------------
class ActiveFSM(BaseFSM):
    S_FACE_INDICATOR = "FACE_INDICATOR"
    S_FACE_SETTLE = "FACE_SETTLE"
    S_FACE_DETECT = "FACE_DETECT"
    S_FACE_CHECKED = "FACE_CHECKED"
    S_AP_MODE = "AP_MODE"
    S_DEEP_SLEEP = "DEEP_SLEEP"
    S_STOP_FACE_CHECK = "STOP_FACE_CHECK"
    S_ACTIVE_TRACKING = "ACTIVE_TRACKING"
    S_STOP_TRACKING = "STOP_TRACKING"
    S_TRACKING_OFF = "TRACKING_OFF"
    S_UPLOAD_NEEDED = "UPLOAD_NEEDED"
    S_SOFTAP_HOLD = "SOFTAP_HOLD"

    def __init__(self, config, tracker, np_obj, adc_vin, np_vcc):
        self.config = config
        self.tracker = tracker
        self.np_obj = np_obj
        self.adc_vin = adc_vin
        self.np_vcc = np_vcc
        self.state = self.S_FACE_INDICATOR
        self.face_obj = None
        self._preview_face = None
        self._radio_task = None
        self._turn = False
        # True only while upload.run is in progress. Not the FSM state:
        # a blink return leaves state at STOP_FACE_CHECK for the post.
        self._posting = False
        self._preview_lock = asyncio.Lock()
        self._preview_post_count = 0
        self._preview_latest = None
        self._preview_queue = []
        self._preview_task = None
        self._mpu = None
        self.sleep_ms = (
            self.config.running["settings"].get(
                "orientation_check_frequency", DEFAULT_SLEEP_TIME
            )
            * 1000
        )
        self.need_upload = False
        self.ap_mode = False
        self.softap_hold = False

        self.rules = {
            self.S_FACE_INDICATOR: [
                Transition(
                    self.S_TRACKING_OFF,
                    lambda: self.is_tracking_off(),
                    lambda: self.show_tracking_off_led(),
                ),
                Transition(
                    self.S_FACE_SETTLE, lambda: True, lambda: self.show_face_indicator()
                ),
            ],
            self.S_FACE_SETTLE: [
                Transition(
                    self.S_FACE_DETECT, lambda: True, lambda: self.settle_face()
                ),
            ],
            self.S_FACE_DETECT: [
                Transition(
                    self.S_FACE_CHECKED, lambda: True, lambda: self.detect_face()
                ),
            ],
            self.S_FACE_CHECKED: [
                Transition(
                    self.S_TRACKING_OFF,
                    lambda: self.is_tracking_off(),
                    lambda: self.show_tracking_off_led(),
                ),
                Transition(
                    self.S_AP_MODE,
                    lambda: self._portal_wanted(),
                    lambda: self.start_ap_mode(),
                ),
                Transition(
                    self.S_SOFTAP_HOLD,
                    lambda: self._softap_hold(),
                    lambda: self.mark_softap_hold(),
                ),
                Transition(
                    self.S_STOP_FACE_CHECK,
                    lambda: True,
                    lambda: self.release_softap_cooldown(),
                ),
            ],
            self.S_SOFTAP_HOLD: [
                Transition(
                    self.S_UPLOAD_NEEDED, lambda: True, lambda: self.decide_upload()
                ),
            ],
            # soft_reset does not return; if it fails, still evaluate upload (USB often present).
            self.S_AP_MODE: [
                Transition(
                    self.S_UPLOAD_NEEDED,
                    lambda: True,
                    lambda: self.handle_ap_mode(),
                ),
            ],
            self.S_DEEP_SLEEP: [],
            self.S_STOP_FACE_CHECK: [
                Transition(
                    self.S_TRACKING_OFF,
                    lambda: self.is_tracking_off(),
                    lambda: self.show_tracking_off_led(),
                ),
                Transition(
                    self.S_ACTIVE_TRACKING,
                    lambda: not self.is_stop_face(),
                    lambda: self.start_tracking(),
                ),
                Transition(
                    self.S_STOP_TRACKING,
                    lambda: self.is_stop_face(),
                    lambda: self.stop_tracking(),
                ),
            ],
            self.S_ACTIVE_TRACKING: [
                Transition(
                    self.S_UPLOAD_NEEDED, lambda: True, lambda: self.decide_upload()
                ),
            ],
            self.S_STOP_TRACKING: [
                Transition(
                    self.S_UPLOAD_NEEDED, lambda: True, lambda: self.decide_upload()
                ),
            ],
            self.S_TRACKING_OFF: [
                Transition(
                    self.S_UPLOAD_NEEDED, lambda: True, lambda: self.decide_upload()
                ),
            ],
            self.S_UPLOAD_NEEDED: [],
        }

    async def run_fsm(self):
        """Walk one pass. A turn during settle or tracking stops before sleep."""
        while True:
            if self._turn and self.state != self.S_FACE_INDICATOR:
                return
            transitions = self.rules.get(self.state, [])
            if not transitions:
                break
            dprint(f"[FSM:{self.__class__.__name__}] State: {self.state}")
            advanced = False
            for transition in transitions:
                if not await self._evaluate(transition.condition):
                    continue
                result = self._execute(transition.action)
                with suppress(TypeError):
                    await result
                if self._turn and self.state != self.S_FACE_INDICATOR:
                    return
                old_state = self.state
                self.state = transition.next_state
                dprint(f"   → {self.state}  (from {old_state})")
                advanced = True
                break
            if not advanced:
                break

    def _portal_wanted(self):
        settings = self.config.running["settings"]
        return bool(
            SOFTAP_CAPTIVE_PORTAL_ENABLED
            and settings.get("ap_mode_enabled", False)
            and not settings.get("pairing_identify", False)
            and self.face_obj
            and face_is_softap(self.face_obj, self.tracker)
            and not is_ap_cooldown()
        )

    def _softap_hold(self):
        return bool(
            self.face_obj
            and face_is_softap(self.face_obj, self.tracker)
            and not self._portal_wanted()
        )

    def mark_softap_hold(self):
        """SoftAP role owns this boot. Do not start, stop, or write RTC."""
        self.softap_hold = True

    async def release_softap_cooldown(self):
        if not face_is_softap(self.face_obj, self.tracker):
            clear_ap_cooldown()

    def is_stop_face(self):
        wdt_feed()
        dprint(self.face_obj)
        return face_is_stop(self.face_obj, self.tracker)

    def is_tracking_off(self):
        return self.config.running["settings"].get("active", True) is False

    def _tracking_off_interval(self):
        settings = self.config.running["settings"]
        return coerce_check_s(
            settings.get("tracking_off_check_s"),
            settings.get("upload_frequency", DEFAULT_UPLOAD_FRQ),
            DEFAULT_UPLOAD_FRQ,
        )

    def _set_tracking_off_sleep(self, motion):
        last = self.tracker.running.get("last_config_uploaded", "")
        elapsed = time.time() - str_to_epoch(last) if last else None
        seconds = sleep_seconds(self._tracking_off_interval(), elapsed, motion)
        self.sleep_ms = int(seconds) * 1000

    def _tracking_off_sensor(self):
        sensor = self._mpu
        if sensor is None:
            sensor = sensor_init(
                enable_mpu=True,
                calibrate=False,
                mean=self.config.running["calibration"]["mean"],
                stddev=self.config.running["calibration"]["stddev"],
                sda_pin=I2C_SDA,
                scl_pin=I2C_SCL,
                intruppt_pin=MPU_INT_PIN,
            )
            self._mpu = sensor
        with suppress(Exception):
            sensor.irq_stop()
        return sensor

    @staticmethod
    def _tracking_off_named(face):
        if face == "out_margin":
            return None
        if face == "unknown":
            return None
        return face

    @staticmethod
    def _tracking_off_retrigger(named, shown, moved):
        if named:
            return named != shown
        return bool(moved)

    async def _blink_tracking_off_follow(self, named, shown):
        await blink_tracking_off(
            self.np_obj,
            self.np_vcc,
            face=named or shown or "top",
            cycles=TRACKING_OFF_FLASHES,
        )
        if named:
            return named
        return shown

    async def _follow_tracking_off_face(self):
        """Red on the upward face while tracking is off. Return after one face is still."""
        sensor = self._tracking_off_sensor()
        shown = "top"
        prev = None
        still = 0
        while True:
            wdt_feed()
            try:
                accel, face = _read_mpu_settle(sensor, "snooze")
            except Exception:
                await _nap_ms(100)
                continue
            moved = accel_delta(prev, accel) > SETTLE_MOVE_G
            prev = accel
            named = self._tracking_off_named(face)
            if self._tracking_off_retrigger(named, shown, moved):
                shown = await self._blink_tracking_off_follow(named, shown)
                still = 0
            elif named:
                still += 100
                if still >= SETTLE_STILL_MS:
                    return
            await _nap_ms(100)

    async def show_tracking_off_led(self):
        """Disabled cue: four red flashes on top, then follow turns. Finalize an open session."""
        wdt_feed()
        has_open = False
        for face in self.tracker.running.get("faces", []):
            if getattr(face, "tracking", False):
                has_open = True
                break
        if has_open:
            orient = self.face_obj.orientation if self.face_obj else None
            with suppress(Exception):
                await self.tracker.finalize_and_persist(active_orientation=orient)
        # Check-back uses tracking_off_check_s when set, else upload_frequency.
        # A bump does not restart that deadline.
        self._set_tracking_off_sleep(wake_reason() == PIN_WAKE)
        await blink_tracking_off(
            self.np_obj,
            self.np_vcc,
            face="top",
            cycles=TRACKING_OFF_FLASHES,
        )
        await self._follow_tracking_off_face()

    def _should_live_preview(self):
        """Dashboard watching + tracking on. S3 often only TIMER-wakes (no GPIO DS)."""
        if self.is_tracking_off():
            return False
        return hint_is_fresh()

    def _should_warm_radio(self):
        """Pin wake reads config even when the dashboard hint is stale.

        Live notices still require a fresh hint. The config read is how a
        dashboard snooze reaches the cube before a new activity is committed.
        """
        if wake_reason() != PIN_WAKE:
            return False
        return not self.is_tracking_off()

    async def _warm_radio(self):
        """STA + TLS and GET config during the solid hold. The socket stays open."""
        try:
            if not await async_do_connect(timeout=5):
                return
            sess = cloud_session()
            await sess.open(API_BASE)
            remote = await get_remote_config(self.config)
            self._learn_snooze(remote)
        except Exception as e:
            dprint("warm radio:", e)

    def _learn_snooze(self, remote):
        """Store settings.active false from this wake's GET."""
        if not isinstance(remote, dict):
            return
        if (remote.get("settings") or {}).get("active", True) is not False:
            return
        if self.is_tracking_off():
            return
        try:
            self.config.apply_remote_config(remote)
        except Exception as exc:
            dprint("snooze settings", exc)
            self.config.running.setdefault("settings", {})["active"] = False
        if not self.is_tracking_off():
            self.config.running["settings"]["active"] = False
        try:
            self.config.apply(self.config.running)
            self.config.save()
        except Exception as exc:
            dprint("snooze save", exc)
        dprint("snooze from get")

    async def show_face_indicator(self):
        if wake_reason() != PIN_WAKE or self.is_tracking_off():
            return
        self.np_vcc.on()
        assigned_face = [
            getattr(self.tracker, name)
            for name in indicator_orientations(self.tracker)
        ]
        ref_face = self.tracker.back_cutout
        # Know snooze before any pixel. A dashboard snooze must not flash the solid.
        if self._should_warm_radio():
            self._radio_task = asyncio.create_task(self._warm_radio())
            await self._finish_warm_radio()
        if self.is_tracking_off():
            return
        if assigned_face:
            dprint(
                "FACE envelope",
                [getattr(face, "orientation", None) for face in assigned_face],
            )
            await activity_wake_envelope(
                self.np_obj,
                [face.led for face in assigned_face],
                stop=self.is_tracking_off,
            )
            if self.is_tracking_off():
                dprint("FACE envelope stopped: snooze")
                return
            dprint("FACE envelope done")
            for face in assigned_face:
                face.led.reset_color()
                with suppress(asyncio.CancelledError):
                    await face.led.inactive()
        else:
            await ref_face.led.error_led(status=True, color_hex="#11D6EC")
            t = ref_face.led.get_total_blink_time()
            await asyncio.sleep(t)
            await ref_face.led.error_led(status=False)
            ref_face.led.reset_color()
        with suppress(asyncio.CancelledError):
            await ref_face.led.inactive()

    def _face_from_name(self, face_name):
        if not face_name or face_name in ("out_margin", "unknown"):
            return None
        return getattr(self.tracker, face_name, None)

    def _kick_live_preview(self, face):
        if self.is_tracking_off():
            return
        if not hint_is_fresh():
            return
        if self._preview_post_count >= LIVE_EVENT_MAX_PER_WAKE:
            return
        self._preview_latest = face
        self._preview_queue.append(face)
        task = self._preview_task
        if task is not None and not task.done():
            return
        try:
            self._preview_task = asyncio.create_task(self._drain_live_preview())
        except Exception:
            pass

    async def _finish_warm_radio(self):
        """Wait until the solid-hold GET has left the keep-alive socket."""
        task = self._radio_task
        if task is None or task.done():
            return
        with suppress(Exception):
            await task

    async def _ensure_preview_socket(self):
        """Use the warm socket only after its config GET has finished."""
        await self._finish_warm_radio()
        sess = cloud_session()
        if sess.is_open():
            return True
        if not sta_is_connected():
            if not await async_do_connect(timeout=10):
                dprint("live_event: sta fail")
                return False
        ok = bool(await sess.open(API_BASE))
        if not ok:
            dprint("live_event: tls fail")
        return ok

    def _preview_payload(self, face):
        color = getattr(face, "led_color", None)
        if not color:
            led = getattr(face, "led", None)
            color = getattr(led, "hex_code", "") if led is not None else ""
        payload = {
            "device_id": TOKEN,
            "type": "orientation_preview",
            "orientation": getattr(face, "orientation", ""),
        }
        if color and len(str(color)) == 7 and str(color)[0] == "#":
            payload["color"] = color
        aid = getattr(face, "activity_id", "") or ""
        if aid:
            payload["activity_id"] = aid
        an = getattr(face, "activity_name", "") or ""
        if an:
            payload["activity_name"] = an
        return payload

    async def _drain_live_preview(self):
        """One poster. Each lit face goes out in the order it lit."""
        while self._preview_post_count < LIVE_EVENT_MAX_PER_WAKE:
            if not self._preview_queue:
                return
            face = self._preview_queue.pop(0)
            try:
                async with self._preview_lock:
                    if not await self._ensure_preview_socket():
                        dprint(
                            "live_event: no socket",
                            getattr(face, "orientation", None),
                        )
                        return
                    self._preview_post_count += 1
                    payload = self._preview_payload(face)
                    result = await cloud_session().post_ff(
                        API_BASE + "sensor/live_event/",
                        payload,
                        headers=HEADERS,
                        timeout_ms=PREVIEW_HTTP_MS,
                    )
                if result is None:
                    dprint("live_event fail:", payload.get("orientation"))
                else:
                    dprint("live_event ok:", payload.get("orientation"))
            except Exception as e:
                dprint("live_event err:", e)
                return
            await asyncio.sleep(0)

    async def _preview_switch(self, face_name):
        """Light one assigned activity RGB; previous off. No errors, no tracking."""
        allowed = set(FACES) | {USB_CUTOUT, SOFTAP_CUTOUT}
        if face_name not in allowed:
            return
        face = getattr(self.tracker, face_name, None)
        if face is None or not face.activity_id:
            return
        if face_is_softap(face, self.tracker):
            return
        if self._preview_face is face:
            return
        old_face = self._preview_face
        self._preview_face = face
        led = face.led
        led.status = "ACTIVE"
        if old_face is None:
            self._blank_other_pixels(led)
        led.set_static_color()
        self._kick_live_preview(face)
        if old_face is not None:
            with suppress(asyncio.CancelledError):
                await _fade_one_pixel(self.np_obj, old_face.led, _PREVIEW_OFF_MS)
            old_face.led.status = "INACTIVE"

    async def _clear_preview(self):
        face = self._preview_face
        if face is None:
            return
        self._preview_face = None
        # The stable hold paints this same pixel next. A fade here would dip it.
        if self.face_obj is face:
            return
        with suppress(asyncio.CancelledError):
            await _fade_one_pixel(self.np_obj, face.led, _PREVIEW_OFF_MS)
        face.led.status = "INACTIVE"

    async def settle_face(self):
        """5 Hz MPU preview while watched. Commit after SETTLE_STILL_MS (1500) still.

        Unwatched wakes drop the first sample and commit the second.
        Watched wakes run the preview loop. A change from one activity face
        to another commits that face after the still hold.
        out_margin itself does not commit.
        Tracking / SoftAP / error LEDs wait until FACE_DETECT.
        A config GET may learn snooze in the background. It must not delay
        the still hold or the live notices.
        """
        if self.is_tracking_off():
            dprint("snooze from get: skip settle")
            return
        self.np_vcc.on()
        # Replay keeps the MPU in measure mode. sensor_init resets it.
        s = self._mpu
        if s is None:
            s = sensor_init(
                enable_mpu=True,
                calibrate=False,
                mean=self.config.running["calibration"]["mean"],
                stddev=self.config.running["calibration"]["stddev"],
                sda_pin=I2C_SDA,
                scl_pin=I2C_SCL,
                intruppt_pin=MPU_INT_PIN,
            )
            self._mpu = s
        # Gyro IRQ also reads I2C; stop it so settle samples are not delayed.
        with suppress(Exception):
            s.irq_stop()
        # A self-wake only blinks later. The solid preview is a hand pickup.
        if wake_reason() != PIN_WAKE or not self._should_live_preview():
            if self.is_tracking_off():
                dprint("snooze from get: skip settle")
                return
            _read_mpu_settle(s, "settle-drop")
            _accel, face = _read_mpu_settle(s, "settle-fast")
            dprint(
                "DBG settle fast",
                "wake",
                wake_reason(),
                "face",
                face,
                "kept",
                getattr(self._face_from_name(face), "orientation", None),
            )
            await self._commit_settled_face(face)
            return

        # Timer wake while watched: no 4s map. Kick starts STA+TLS if needed.
        dprint(
            "settle preview on",
            "wake",
            wake_reason(),
            "hint",
            hint_is_fresh(),
        )

        prev_accel = None
        prev_face = None
        stable_count = 0
        still_start = None
        deadline = time.ticks_add(time.ticks_ms(), SETTLE_TIMEOUT_S * 1000)
        period_ms = 1000 // SETTLE_HZ
        while time.ticks_diff(deadline, time.ticks_ms()) > 0:
            wdt_feed()
            if self.is_tracking_off():
                dprint("snooze from get: stop settle")
                await self._clear_preview()
                self.face_obj = None
                return
            if self._turn:
                return
            accel, face = _read_mpu_settle(s, "settle")
            if face != prev_face:
                dprint("FACE settle", face, accel)
            step = settle_step(prev_accel, accel, face, prev_face, stable_count)
            prev_accel = accel
            prev_face = step["face"]
            stable_count = step["stable_count"]
            now = time.ticks_ms()
            if step["face"] == "out_margin":
                still_start = None
            else:
                await self._preview_switch(step["face"])
                if step["moved"]:
                    still_start = now
                elif still_start is None:
                    still_start = now
                elif time.ticks_diff(now, still_start) >= SETTLE_STILL_MS:
                    dprint("ActiveFSM settle →", step["face"])
                    await self._commit_settled_face(step["face"])
                    return
            await asyncio.sleep_ms(period_ms)

        dprint("ActiveFSM settle timeout — skip tracking")
        await self._clear_preview()
        self.face_obj = None

    async def _commit_settled_face(self, face_name):
        """The still hold is over. Learn snooze before this face becomes an activity."""
        await self._finish_warm_radio()
        if self.is_tracking_off():
            dprint("snooze from get: no activity")
            await self._clear_preview()
            self.face_obj = None
            return
        self.face_obj = self._face_from_name(face_name)

    def _remember_detect_sample(self, sample, sensor):
        accel = None if not sample else sample[0]
        if self.face_obj is not None:
            dprint("FACE detect settled", self.face_obj.orientation, accel)
            return
        face_name = sample[1] if sample else cube_face_upward(sensor)
        dprint("FACE detect read", face_name, accel)
        self.face_obj = getattr(self.tracker, face_name, None)

    async def _cue_detected_face(self):
        """Low-battery lamp, then SoftAP or the USB-cutout stop blink."""
        orient = self.face_obj.orientation
        batt = None
        try:
            batt = read_battery_voltage(
                self.adc_vin, capacity_mah=DEFAULT_BAT_CAPACITY
            )
        except Exception as exc:
            dprint("FACE detect battery", exc)
        percent = 100
        if batt is not None:
            dprint("FACE detect", orient, "V", batt["adjusted_voltage_v"])
            percent = batt["battery_percentage"]
        if orient == "out_margin":
            # error_led() paints every other pixel. A missed face was turning the
            # whole cube on after the activity-face solid.
            dprint("FACE out_margin, leaving pixels off")
        elif percent < 30:
            dprint("FACE low battery", percent)
            await self.face_obj.led.error_led(status=True, color_hex="#EC1169")

        if face_is_softap(self.face_obj, self.tracker):
            show_softap_indicator(self.np_obj, self.face_obj.orientation)
        elif face_is_stop(self.face_obj, self.tracker) and orient == "front_cutout":
            previous = self.tracker.active_face or ""
            await self._play_stop_blink(previous)

    async def detect_face(self):
        if self.is_tracking_off():
            dprint("snooze from get: skip detect")
            return
        dprint("Detecting upward face...")
        self.np_vcc.on()
        s = self._mpu
        if s is None:
            s = sensor_init(
                enable_mpu=True,
                calibrate=False,
                mean=self.config.running["calibration"]["mean"],
                stddev=self.config.running["calibration"]["stddev"],
                sda_pin=I2C_SDA,
                scl_pin=I2C_SCL,
                intruppt_pin=MPU_INT_PIN,
            )
            self._mpu = s
        with suppress(Exception):
            esp32.wake_on_ext0(pin=s._int_pin, level=esp32.WAKEUP_ANY_HIGH)
        await asyncio.sleep(0.1)
        sample = None
        try:
            sample = _read_mpu_settle(s, "detect")
        except Exception as exc:
            dprint("FACE detect read fail", exc)
        self._remember_detect_sample(sample, s)
        # Leaving the SoftAP cutout clears AP one-shot cooldown.
        if not face_is_softap(self.face_obj, self.tracker):
            clear_ap_cooldown()
        if self.face_obj is None:
            dprint("FACE detect no face object")
            return
        await self._cue_detected_face()
        # Stay in normal measure mode. Low-power DMP waits for deep sleep.
        # A read after that switch does not follow the face during this cycle.

    async def start_ap_mode(self):
        """SoftAP cutout: finalize open sessions, save, then soft_reset into SoftAP."""
        orient = self.face_obj.orientation if self.face_obj else None
        dprint(
            "AP mode:",
            orient,
            "authoritative",
            softap_authoritative(self.tracker),
        )
        try:
            # Item 1: never soft_reset while activity faces are still tracking.
            await self.tracker.finalize_and_persist(active_orientation=orient)
        except Exception as e:
            dprint("AP mode: finalize failed:", e)
        with suppress(Exception):
            if (
                self.face_obj
                and hasattr(self.face_obj, "led")
                and not face_is_softap(self.face_obj, self.tracker)
            ):
                await self.face_obj.led.inactive()
        with suppress(Exception):
            self.np_vcc.off()
        self.ap_mode = True
        request_ap_soft_reset_handoff()

    async def handle_ap_mode(self):
        # Reached only if soft_reset failed; still try upload (USB power likely).
        dprint("AP handoff did not restart; evaluate upload then sleep")
        self.sleep_ms = DEFAULT_SLEEP_TIME * 1000
        await self.decide_upload()

    def _sample_face(self):
        if self._mpu is None:
            return None
        try:
            _accel, name = _read_mpu_settle(self._mpu, "sample")
        except Exception as exc:
            dbg_face("sample-fail", type(exc).__name__)
            return None
        return name

    def _face_changed(self, origin):
        name = self._sample_face()
        if not name or name in ("out_margin", "unknown") or not origin:
            return False
        return name != origin

    async def _stop_repeating(self, led):
        """Drop a repeating blink so it cannot cover the finite one."""
        if led is None:
            return
        led._stop = True
        task = getattr(led, "task", None)
        led.task = None
        if task is None:
            return
        cancel = getattr(task, "cancel", None)
        if cancel is not None:
            cancel()
        with suppress(asyncio.CancelledError, Exception):
            await task

    def _show_only(self, face_name):
        """One activity pixel. A turn must not replay the all-face solid."""
        face = self._face_from_name(face_name)
        if face is None or not getattr(face, "activity_id", ""):
            return
        if face_is_softap(face, self.tracker):
            return
        led = face.led
        led.status = "ACTIVE"
        self._blank_other_pixels(led)
        led.set_static_color()
        self.face_obj = face

    def _blank_other_pixels(self, led):
        np = self.np_obj
        if np is None or led is None:
            return
        keep = getattr(led, "led_index", None)
        for index in range(_pixel_count(np)):
            if index == keep:
                continue
            np[index] = (0, 0, 0)
        write = getattr(np, "write", None)
        if write is not None:
            write()

    async def _wait_ms(self, total, origin):
        start = time.ticks_ms()
        while time.ticks_diff(time.ticks_ms(), start) < total:
            wdt_feed()
            name = self._sample_face()
            if name and name not in ("out_margin", "unknown") and name != origin:
                dprint("FACE cycle", origin, "->", name)
                self._show_only(name)
                origin = name
            await _nap_ms(100)
        return False

    async def _blink_follow(self, origin, cycles, duration_ms):
        """Rise and fall on the face that is up. The opened face is only the latch."""
        latched = False
        lit = origin
        pulses = int(cycles) if cycles else 1
        if pulses < 1:
            pulses = 1
        duration = max(int(duration_ms), 2)
        half = duration // 2
        for _pulse in range(pulses):
            start = time.ticks_ms()
            while time.ticks_diff(time.ticks_ms(), start) < duration:
                wdt_feed()
                name = self._sample_face()
                if name == origin:
                    latched = False
                    lit = origin
                elif name and name not in ("out_margin", "unknown"):
                    latched = True
                    lit = name
                elapsed = time.ticks_diff(time.ticks_ms(), start)
                if elapsed < half:
                    scale = ease_in_out_quad(elapsed / half)
                else:
                    gone = min(elapsed - half, half)
                    scale = 1.0 - ease_in_out_quad(gone / half)
                if lit:
                    self._paint_one(lit, scale)
                await _nap_ms(50)
        if latched:
            dprint("FACE blink turn", origin)
            self._turn = True

    async def _blink_unless_turned(self, led, origin, total_ms=None):
        """Play the blink through. Leaving the face, even across the margin, stays awake.

        The light follows the face that is up. A sample back on the opened face
        clears the latch. A cutout keeps its three-pixel blink.
        """
        if getattr(led, "error_combo", None):
            _ = total_ms
            led._stop = False
            task = asyncio.create_task(led.blinking_effect())
            latched = False
            try:
                while not task.done():
                    wdt_feed()
                    name = self._sample_face()
                    if name == origin:
                        latched = False
                    elif name and name not in ("out_margin", "unknown"):
                        latched = True
                    await asyncio.sleep(0)
                    if task.done():
                        break
                    await _nap_ms(50)
            finally:
                if not task.done():
                    task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await task
                await self._stop_repeating(led)
            if latched:
                dprint("FACE blink turn", origin)
                self._turn = True
            return
        cycles = getattr(led, "cycles", 1)
        duration = total_ms or getattr(led, "duration_ms", None) or CONFIRM_BLINK_MS
        await self._blink_follow(origin, cycles, duration)

    async def _confirm_hold(self, previous):
        """Solid 5 s, fade over 2 s, then one or two blinks. No repeating task."""
        led = getattr(self.face_obj, "led", None)
        if led is None:
            return
        await self._stop_repeating(led)
        origin = getattr(self.face_obj, "orientation", "") or ""
        led.status = "ACTIVE"
        self._blank_other_pixels(led)
        led.set_static_color()
        if await self._wait_ms(CONFIRM_HOLD_MS, origin):
            return
        # The hold may have moved the light. Fade and blink the face that is up.
        current = getattr(self.face_obj, "orientation", "") or origin
        led_now = getattr(self.face_obj, "led", None) or led
        if led_now is not led:
            self._blank_other_pixels(led_now)
        await fade_led_black(self.np_obj, led_now, CONFIRM_FADE_MS)
        led_now.cycles = blink_cycles(previous, current)
        led_now.duration_ms = CONFIRM_BLINK_MS
        await self._blink_unless_turned(led_now, origin)

    def _paint_one(self, face_name, scale):
        """One face at this brightness. Does not replace the opened session."""
        face = self._face_from_name(face_name)
        if face is None or self.np_obj is None:
            return
        _paint_scaled(self.np_obj, _peaks_for((face.led,)), scale)

    async def _one_blink(self, origin, total_ms):
        """One rise and one fall. Leaving the face stays awake. Coming back does not."""
        half = max(int(total_ms) // 2, 1)
        start = time.ticks_ms()
        latched = False
        lit = origin
        while time.ticks_diff(time.ticks_ms(), start) < total_ms:
            wdt_feed()
            name = self._sample_face()
            if name == origin:
                latched = False
                lit = origin
            elif name and name not in ("out_margin", "unknown"):
                latched = True
                lit = name
            elapsed = time.ticks_diff(time.ticks_ms(), start)
            if elapsed < half:
                scale = ease_in_out_quad(elapsed / half)
            else:
                scale = 1.0 - ease_in_out_quad(min(elapsed - half, half) / half)
            if lit:
                self._paint_one(lit, scale)
            await _nap_ms(50)
        if latched:
            dprint("FACE blink turn", origin)
            self._turn = True

    async def _timer_fade(self):
        """One blink on a self-wake. No solid hold."""
        led = getattr(self.face_obj, "led", None)
        if led is None:
            return
        await self._stop_repeating(led)
        origin = getattr(self.face_obj, "orientation", "") or ""
        dprint("FACE timer blink", origin)
        await self._one_blink(origin, DEFAULT_INDICATOR_BLINK_DURATION)

    async def _play_stop_blink(self, previous):
        """Finite one-or-two blink. A cutout lights its three pixels. Task ends."""
        led = getattr(self.face_obj, "led", None)
        if led is None:
            return
        await self._stop_repeating(led)
        current = getattr(self.face_obj, "orientation", "") or ""
        led.cycles = blink_cycles(previous, current)
        led._stop = False
        triad = cutout_indices(current)
        if triad:
            led.error_combo = list(triad)
            try:
                led.get_rgb_calibrated(led.lower_band_hex, "err_lower")
                led.get_rgb_calibrated(led.hex_code, "err_upper")
            except Exception:
                pass
        await self._blink_unless_turned(led, current)
        led.error_combo = []
        await self._stop_repeating(led)

    async def start_tracking(self):
        wdt_feed()
        dprint("Starting active tracking...")

        dprint(self.face_obj)
        if self.face_obj:
            name = getattr(self.face_obj, "orientation", None)
            if name in ("out_margin", "unknown"):
                return
            previous = self.tracker.active_face or ""
            dprint("DBG track", name, "prev", previous, "turn", self._turn)
            await self.tracker.start_tracking(self.face_obj)
            await self._clear_preview()
            if wake_reason() == PIN_WAKE:
                await self._confirm_hold(previous)
            else:
                await self._timer_fade()
            # A reused FSM still carries the stop-face backoff until this runs.
            base = self.config.running["settings"].get(
                "orientation_check_frequency", DEFAULT_SLEEP_TIME
            )
            self.sleep_ms = base * 1000
            reset_backoff(base)
            if self._turn:
                # The blink saw a new face. Still tell the backend about this one.
                await self.decide_upload()
                return

    async def stop_tracking(self):
        dprint("Stopping tracking...")
        if self.face_obj and getattr(self.face_obj, "led", None) is not None:
            await self._stop_repeating(self.face_obj.led)
        if self.is_stop_face():
            # Always finalize every open activity face on stop face, even when
            # active_face still names the previous activity orientation.
            base = self.config.running["settings"].get(
                "orientation_check_frequency", DEFAULT_SLEEP_TIME
            )
            ceiling = MAX_SLEEP_TIME
            usb = False
            try:
                volts = read_battery_voltage(
                    self.adc_vin, capacity_mah=DEFAULT_BAT_CAPACITY
                )["adjusted_voltage_v"]
                usb = volts > USB_VOLTAGE_THRESHOLD
            except Exception:
                usb = False
            raised = stop_face_ceiling(
                self.config.running["settings"].get("stop_face_cap_s"),
                not self.is_tracking_off(),
                usb,
            )
            if raised is not None:
                ceiling = raised
            backoff_s = apply_backoff(base, ceiling)
            self.sleep_ms = backoff_s * 1000
            dprint(f"Stop face → accumulating backoff: {backoff_s}s")
            await self.tracker.stop_all()
            if self.face_obj:
                self.tracker.set_active_face(self.face_obj.orientation)
        elif self.face_obj and self.tracker.active_face == self.face_obj.orientation:
            await self.tracker.stop_all()
        else:
            await self.start_tracking()

    async def decide_upload(self):
        dprint("Deciding if upload is needed...")

        wdt_feed()
        has_log = self.tracker.tracking_log_nonempty()
        last_upload = self.tracker.running.get("last_config_uploaded", "")
        usb_connected = False
        volts = None
        if self.is_tracking_off():
            # No radio while tracking is off. A log, USB, or a due timer stays local.
            need_upload = False
            self._set_tracking_off_sleep(wake_reason() == PIN_WAKE)
        else:
            try:
                volts = read_battery_voltage(
                    self.adc_vin, capacity_mah=DEFAULT_BAT_CAPACITY
                )["adjusted_voltage_v"]
                usb_connected = volts > USB_VOLTAGE_THRESHOLD
            except Exception:
                usb_connected = False
            upload_freq = self.config.running["settings"].get(
                "upload_frequency", DEFAULT_UPLOAD_FRQ
            )
            time_since_upload = (
                time.time() - str_to_epoch(last_upload) if last_upload else float("inf")
            )
            upload_due = last_upload == "" or time_since_upload >= upload_freq
            need_upload = (
                upload_due
                or face_is_stop(self.face_obj, self.tracker)
                or has_log
                or usb_connected
                or wake_reason() == PIN_WAKE
            )
        self.need_upload = need_upload
        dprint(
            "need_upload=",
            need_upload,
            "usb=",
            usb_connected,
            "has_log=",
            has_log,
            "v=",
            volts,
            "face=",
            getattr(self.face_obj, "orientation", None),
            "active=",
            self.tracker.active_face,
            "wake=",
            wake_reason(),
        )

    def _hold_post_turn(self, name, seen, seen_since):
        """A new face must stay about 400 ms. One sample is not a turn."""
        origin = ""
        face = self.face_obj
        if face is not None:
            origin = getattr(face, "orientation", "") or ""
        if not face_watch_turn(self.state, self.S_FACE_INDICATOR, origin, name):
            return None, None
        now = time.ticks_ms()
        if name != seen:
            return name, now
        if seen_since is None or time.ticks_diff(now, seen_since) < 400:
            return seen, seen_since
        dprint("FACE post turn", origin, "->", name)
        self._turn = True
        self._show_only(name)
        return None, None

    async def _face_watch(self):
        """About 10 Hz for this awake pass. The IRQ line only wakes from sleep."""
        last = None
        seen = None
        seen_since = None
        while True:
            wdt_feed()
            name = None
            sensor = self._mpu
            if sensor is not None:
                try:
                    _accel, name = _read_mpu_settle(sensor, "watch")
                except Exception as exc:
                    dbg_face("watch-fail", type(exc).__name__)
                    name = None
            if self._posting:
                # The post keeps running. This only records a stable change.
                seen, seen_since = self._hold_post_turn(name, seen, seen_since)
            else:
                seen = None
                seen_since = None
                if (
                    face_watch_turn(self.state, self.S_FACE_INDICATOR, last, name)
                    and wake_reason() == PIN_WAKE
                    and self.state == self.S_FACE_SETTLE
                ):
                    dprint("FACE cycle", last, "->", name, "state", self.state)
            if name and name not in ("out_margin", "unknown"):
                last = name
            await _nap_ms(100)

    async def run(self):
        await self.run_fsm()
        # The upload reuses this socket. Finish the warm GET and the last
        # live post before anyone else writes it.
        await self._finish_warm_radio()
        preview = self._preview_task
        if preview is not None and not preview.done():
            with suppress(Exception):
                await preview
        if self.state == self.S_DEEP_SLEEP and not self._turn:
            await prepare_for_deep_sleep(
                self.np_vcc,
                self.np_obj,
                self.sleep_ms,
                face_obj=self.face_obj,
                tracker=self.tracker,
                do_mpu_config=True,
            )
        return {
            "sleep_ms": self.sleep_ms,
            "need_upload": self.need_upload,
            "face_obj": self.face_obj,
            "ap_mode": self.ap_mode,
            "softap_hold": self.softap_hold,
        }


# --------------------------------------------------
# -- UploadFSM - upload + LED breathe + deepsleep --
# --------------------------------------------------
class UploadFSM(BaseFSM):
    S_UPLOAD_NEEDED = "UPLOAD_NEEDED"
    S_UPLOAD_DATA = "UPLOAD_DATA"
    S_DISCONNECT = "DISCONNECT"
    S_DEEP_SLEEP = "DEEP_SLEEP"

    def __init__(
        self, config, tracker, np_obj, adc_vin, np_vcc, token, headers, active_result
    ):
        self.config = config
        self.tracker = tracker
        self.np_obj = np_obj
        self.adc_vin = adc_vin
        self.np_vcc = np_vcc
        self.token = token
        self.headers = headers
        self.active_result = active_result
        self.is_connected = False
        self.sleep_ms = (
            active_result["sleep_ms"]
            if active_result["sleep_ms"]
            else DEFAULT_SLEEP_TIME
        )
        self.state = self.S_UPLOAD_NEEDED

        self.rules = {
            self.S_UPLOAD_NEEDED: [
                Transition(
                    self.S_UPLOAD_DATA,
                    lambda: self.active_result["need_upload"],
                    lambda: self.do_upload(),
                ),
                Transition(self.S_DISCONNECT, lambda: True, lambda: self.skip_upload()),
            ],
            self.S_UPLOAD_DATA: [
                Transition(
                    self.S_DISCONNECT,
                    lambda: self.is_connected,
                    lambda: self.post_upload(),
                ),
                # Offline / WiFi failed: still deep-sleep, keep local tracking_log
                Transition(self.S_DISCONNECT, lambda: True, lambda: self.skip_upload()),
            ],
            self.S_DISCONNECT: [
                Transition(
                    self.S_DEEP_SLEEP, lambda: True, lambda: self.cleanup_and_sleep()
                ),
            ],
            self.S_DEEP_SLEEP: [],
        }

    async def do_upload(self):
        dprint("Uploading tracking log...")
        wdt_feed()
        # SoftAP must be off before STA; wait_for_connection -> _prepare_sta does that
        already = sta_is_connected()
        if already or await wait_for_connection():
            self.is_connected = True
            # Deep-sleep wakes skip BootFSM NTP; refresh clock before upload
            await sync_time_if_possible()
            batt_reading = read_battery_voltage(
                self.adc_vin, capacity_mah=DEFAULT_BAT_CAPACITY
            )
            batt_reading.update(self.config.running["device"])
            wdt_feed()
            remote_config = await get_remote_config(self.config)
            if remote_config:
                # Guard: only persist if settings hash actually changed (saves NVS writes).
                old_hash = self.config.running.get("hash_digest", "")
                self.config.apply_remote_config(remote_config)
                store_stop_face_cap(self.config, remote_config)
                new_hash = self.config.hash_digest()
                if new_hash != old_hash:
                    self.config.apply(self.config.running)
                    self.config.save()
            self.tracker.running.update({"device_id": self.token})
            self.tracker.running.update(
                {
                    "calibration": {
                        "mean": self.config.running["calibration"]["mean"],
                        "stddev": self.config.running["calibration"]["stddev"],
                    }
                }
            )
            self.tracker.running.update(
                {
                    "device": {"battery": batt_reading},
                    "raw_config": self.config.running,
                }
            )
            # Advertise current hashes to the server so it can avoid sending
            # unchanged config/face assignments in future responses.
            self.tracker.running["config_hash"] = self.config.hash_digest()
            self.tracker.running["tracker_hash"] = self.tracker.hash_digest()

            dprint("Uploading to the cloud....")
            data_to_remote = to_serializable(self.tracker.running)
            # Remove ad-hoc / ephemeral keys so they don't pollute NVS (item 4).
            self.tracker.strip_ephemeral_keys()
            # Only apply when the server actually returned a face map (not local faces).
            if remote_config and remote_config.get("faces"):
                self.tracker.apply_remote_config(remote_config)

            # The calibration is stored in config,
            # here we aim to send all data in one api call
            posted_face = self.tracker.running.get("active_face")
            posted_log = self.tracker.running.get("tracking_log") or {}
            posted_rows = 0
            if isinstance(posted_log, dict):
                for rows in posted_log.values():
                    try:
                        posted_rows += len(rows)
                    except Exception:
                        posted_rows += 1
            dprint("DBG post", posted_face, "rows", posted_rows)
            try:
                success = await asyncio.wait_for_ms(
                    push_tracking_log_to_remote(
                        data_to_remote, timeout=4, config=self.config
                    ),
                    5000,
                )
                dprint("DBG post done", posted_face, bool(success))
                if success:
                    dprint("-------------cleaning....")
                    self.tracker.strip_ephemeral_keys()
                    self.tracker.upload_config(data_to_remote)
            except asyncio.TimeoutError:
                dprint("DBG post timeout", posted_face)
                dprint("Upload timed out")
                # Still drop ephemeral keys so a failed upload cannot bloat NVS.
                self.tracker.strip_ephemeral_keys()

    async def skip_upload(self):
        dprint("Skipping upload...")

    async def post_upload(self):
        dprint("Post-upload actions...")
        # Hold keeps APDON. reset_backoff overwrites that RTC mark.
        if self.active_result.get("softap_hold"):
            return
        face = self.active_result.get("face_obj")
        if face_is_softap(face, self.tracker):
            return
        # Stop face keeps the step so the ladder can keep climbing.
        is_stop = face_is_stop(face, self.tracker)
        if should_reset_backoff(is_stop):
            base = self.config.running["settings"].get(
                "orientation_check_frequency", DEFAULT_SLEEP_TIME
            )
            reset_backoff(base)

    async def cleanup_and_sleep(self):
        dprint("Cleaning up and preparing for deep sleep...")
        with suppress(Exception):
            await close_cloud_session()

        face = self.active_result.get("face_obj")
        if face:
            led = face.led
            if hasattr(led, "task") and led.task:
                led.task.cancel()
                with suppress(asyncio.CancelledError):
                    await led.task
                led.task = None
            with suppress(asyncio.CancelledError):
                await led.inactive()

        # Persist state before power down (strip ephemeral keys via Tracker.save).
        self.tracker.strip_ephemeral_keys()
        self.tracker.apply(self.tracker.running)
        self.tracker.save()

        if getattr(self, "stay_awake", False):
            return
        await prepare_for_deep_sleep(
            self.np_vcc,
            self.np_obj,
            self.sleep_ms,
            face_obj=face,
            tracker=self.tracker,
            do_mpu_config=True,
        )

    async def run(self):
        await self.run_fsm()


_wdt_counter = 0


def wdt_feed():
    global _wdt_counter
    _wdt_counter -= 1


def wdt_chk(t):
    """Using Timer since builtin MicroPython WDT hard reset, we need deepsleep"""
    global _wdt_counter
    _wdt_counter += 1
    if _wdt_counter >= 4:
        t.deinit()
        deepsleep(DEFAULT_SLEEP_TIME * 1000)


# Eight face changes return to settle. The next one sleeps this wake.
_TURN_REPLAY_CAP = 8


async def _cancel_task(task):
    if task is None:
        return
    task.cancel()
    with suppress(asyncio.CancelledError, Exception):
        await task


async def _run_active_then_upload():
    """One awake pass. A stable face change skips sleep and returns to settle."""
    active = ActiveFSM(config, tracker, np_obj, adc_vin, np_vcc)
    replays = 0
    # One watch for the visit, including the tracking post. Not used when tracking is off.
    watch = None
    if not active.is_tracking_off():
        watch = asyncio.create_task(active._face_watch())
    try:
        while True:
            wdt_feed()
            active_result = await active.run()
            upload = UploadFSM(
                config,
                tracker,
                np_obj,
                adc_vin,
                np_vcc,
                TOKEN,
                HEADERS,
                active_result,
            )
            # Cleanup must not sleep. A turn during the post is only known after upload returns.
            upload.stay_awake = True
            # Follow faces for this post even if the FSM stopped before UPLOAD_NEEDED.
            active._posting = True
            try:
                await upload.run()
            finally:
                active._posting = False
            turned = bool(active._turn) and replays < _TURN_REPLAY_CAP
            dprint(
                "DBG pass",
                "turn",
                bool(active._turn),
                "replay",
                replays,
                "face",
                getattr(active.face_obj, "orientation", None),
                "need",
                active_result.get("need_upload"),
            )
            if not turned:
                # The watch reads the MPU. Stop it before sleep reconfigures that chip.
                task = watch
                watch = None
                await _cancel_task(task)
                await prepare_for_deep_sleep(
                    np_vcc,
                    np_obj,
                    upload.sleep_ms,
                    face_obj=active_result.get("face_obj"),
                    tracker=tracker,
                    do_mpu_config=True,
                )
                return active_result
            replays += 1
            active._turn = False
            active.face_obj = None
            # Next pass starts at settle. Do not run the all-face indicator again.
            active.state = active.S_FACE_SETTLE
    finally:
        await _cancel_task(watch)


def cold_boot_skips_radio(active, identify):
    """True when tracking is off and identify is off. That cold boot has no radio."""
    return active is False and not identify


async def main():
    if reset_cause() == DEEPSLEEP_RESET:
        if wake_reason() == PIN_WAKE:
            dprint("Woke from deep sleep via pin!")
        await _run_active_then_upload()
        return

    from pairing import pairing_identify_on

    identify = pairing_identify_on(config)
    active = config.running["settings"].get("active", True)
    if cold_boot_skips_radio(active, identify):
        dprint("snooze boot: no radio")
        await _run_active_then_upload()
        return
    # Cold boot / soft reset / hard reset: WiFi + NTP + remote config
    boot = BootFSM(config, tracker, np_obj, adc_vin, np_vcc)
    await boot.run()
    # USB often cannot DEEPSLEEP_RESET. Confirm green must still run.
    if identify:
        await _run_active_then_upload()


async def _unclaimed_motion_deep_sleep():
    """After pairing portal exits without a token: MPU6050 wake only, no RTC timer."""
    global np_vcc, np_obj
    dprint("pairing: portal ended (no token) — motion deep sleep")
    try:
        if np_vcc is None or np_obj is None:
            np_vcc, _adc = configure_board_hw()
            np_obj = neopixel.NeoPixel(Pin(NP_DATA_PIN), NUM_LEDS)
    except Exception as e:
        dprint("pairing: LED bring-up for sleep", e)
    try:
        stop_softap()
        release_wifi_radios()
    except Exception:
        pass
    # sleep_ms=0 → deepsleep() with no timeout; wake only on MPU INT (ext0).
    await prepare_for_deep_sleep(np_vcc, np_obj, sleep_ms=0, do_mpu_config=True)


if __name__ == "__main__":
    if not CREDENTIALS_OK:
        # Unclaimed: host must have provisioned ap_psk (just gen-ap-psk).
        # Missing PSK → friendly REPL with recipes. Present PSK → pairing SoftAP.
        if load_ap_psk() is None:
            print_missing_ap_psk_repl()
        else:
            import pairing_portal

            pairing_portal.run()
            # Timed out / SoftAP fail / no claim: stay asleep until the cube moves.
            asyncio.run(_unclaimed_motion_deep_sleep())
    else:
        scheduler_wd = Timer(TIMER_NUM)
        scheduler_wd.init(period=8000, mode=Timer.PERIODIC, callback=wdt_chk)

        dprint("DBG wake", reset_cause(), wake_reason())
        # Free SoftAP left over from maintenance soft_reset; STA stays lazy.
        release_wifi_radios()
        # Keep soft WDT happy during multi-second WiFi connect / NTP / upload.
        network_helper.wdt_tick = wdt_feed

        np_vcc, adc_vin = configure_board_hw()
        np_obj = neopixel.NeoPixel(Pin(NP_DATA_PIN), NUM_LEDS)
        if reset_cause() == DEEPSLEEP_RESET and wake_reason() == PIN_WAKE:
            np_vcc.on()
        config = Config()
        tracker = Tracker(np_obj)

        asyncio.run(main())
