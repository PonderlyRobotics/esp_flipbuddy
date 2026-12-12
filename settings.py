"""ESP32-S3 Super Mini overlay. Lives on LittleFS, not frozen."""

from micropython import const

# --- Identity ---  Super Mini overlay; do not copy another board's pin numbers.
HW_FAMILY = "supermini"
CHIP = "s3"
FIRMWARE_VERSION = "0.3.2"

# --- CPU / debug ---
CPU_FREQ_HZ = const(240000000)
DEBUG = False


def dprint(*args, **kwargs):
    if DEBUG:
        print(*args, **kwargs)


TIMER_NUM = const(1)

# --- Pins / I2C ---  GPIO map for this Super Mini PCB.
MPU_INT_PIN = const(10)
I2C_SDA = const(11)
I2C_SCL = const(12)
NP_DATA_PIN = const(8)
NUM_LEDS = const(6)
ONBOARD_LED = const(48)

# --- LED VCC / VIN ADC ---  NP_VCC must be high before pixels; VIN ADC is USB vs battery.
NP_VCC_PIN = const(7)
VIN_PIN = const(9)
USB_VOLTAGE_THRESHOLD = const(4.3)
BATTERY_FULL_V = const(4.2)
BATTERY_CUTOFF_V = const(2.8)
BATTERY_NOMINAL_V = const(3.7)
DEFAULT_BAT_CAPACITY = const(600)

# --- Product timings ---
DEFAULT_SLEEP_TIME = const(18)  # seconds
DEFAULT_UPLOAD_FRQ = const(300)  # seconds
DEFAULT_OTA = const(7)  # days
DEFAULT_INDICATOR_BLINK_DURATION = const(4000)  # ms
DEFAULT_INDICATOR_BLINK_CYCLE = const(1)
# Motion wake snaps on, holds, then falls. A timer wake keeps the 4 s fade.
PICKUP_SOLID_MS = const(1000)
PICKUP_FALL_MS = const(3000)
PICKUP_FALL_STEPS = const(128)
CONFIRM_HOLD_MS = const(5000)
CONFIRM_FADE_MS = const(2000)
CONFIRM_BLINK_MS = const(1548)
IDENTIFY_FLASHES = const(4)
IDENTIFY_ON_MS = const(350)
IDENTIFY_OFF_MS = const(200)
TRACKING_OFF_FLASHES = const(4)
MAX_SLEEP_TIME = const(900)  # seconds
FACES = const(("front", "back", "left", "right", "top", "bottom"))

# --- SoftAP / pairing ---
SOFTAP_CAPTIVE_PORTAL_ENABLED = True
AP_SSID = "FlipBuddy"
AP_IP = "10.20.30.40"
AP_SUBNET = "255.255.255.0"
AP_DURATION_S = 300
SLEEP_MS = 18000
MAX_PIN_ATTEMPTS = 8
UNLOCK_IDLE_MS = 5 * 60 * 1000
PAIR_DURATION_S = 600

# --- OTA ---  Radio firmware install is not in this image.
# The installed image still imports these names. An empty host list admits nothing.
ESP_IMAGE_MAGIC = 0xE9
OTA_MIN_APP_SEGMENTS = 5
OTA_ALLOWED_HOSTS = ()

# --- API / credentials ---  Cloud URL allowlist, NVS keys, and host SoftAP PSK alphabet.
PAIRING_ALPHABET = "23456789ABCDEFGHJKMNPQRSTVWXYZ"
DEFAULT_API_URL = "https://api.flipbuddy.app/v1/api/"
DEFAULT_API = DEFAULT_API_URL
NVS_NS = "cred"
KEY = "json"
LAST_AP_KEY = "lastap"
LIVE_OK_KEY = "liveok"
AP_PSK_KEY = "appsk"
AP_PSK_ALPHABET = PAIRING_ALPHABET
AP_PSK_MIN_LEN = 8
AP_PSK_LEN = 8
ALLOWED_API_HOSTS = ("api.flipbuddy.app", "localhost", "127.0.0.1")
AP_PSK_FILE = "ap_psk.json"
API_URL_FILE = "api_url.txt"

# --- LED / RGB ---  DIN 0..5: front, bottom, back, left, top, right.
CALIBRATION_RED = 1.0
CALIBRATION_GREEN = 1.0
CALIBRATION_BLUE = 1.0
MAX_INTENSITY = 50
DEFAULT_INTENSITY_LEVEL = 1
TX_DIM_FACTOR = 0.25
LED_PINOUT = {
    "front": {"led": 0, "type": "neopixel"},
    "bottom": {"led": 1, "type": "neopixel"},
    "back": {"led": 2, "type": "neopixel"},
    "left": {"led": 3, "type": "neopixel"},
    "top": {"led": 4, "type": "neopixel"},
    "right": {"led": 5, "type": "neopixel"},
}
# front_cutout: USB-C port + stop (top/front/right).
# back_cutout: SoftAP corner; yellow triad stays left/back/bottom.
TRIAD_FACES = {
    "front_cutout": ("top", "front", "right"),
    "back_cutout": ("left", "back", "bottom"),
}
USB_CUTOUT = "front_cutout"
SOFTAP_CUTOUT = "back_cutout"
ENABLE_SOFTAP_INDICATOR = True
SOFTAP_LED_COLOR = "#FFFF00"
IDENTIFY_GREEN = "#00FF00"

# --- Orientation / settle ---  SETTLE_MOVE_G is in g, not LSB.
SETTLE_STILL_MS = const(1500)  # wall-clock still-hold after landing on a face
SETTLE_HZ = 5
SETTLE_STABLE_SAMPLES = 50  # host settle_step sample count, not the live hold
SETTLE_MOVE_G = 0.16  # Euclidean delta in g; motion restarts the dwell counter
SETTLE_TIMEOUT_S = 40  # headroom for rotation before the 1.5 s hold

# --- STA timings ---
SCAN_SETTLE_MS = const(250)
FAIL_FAST_MS = const(250)
SYNC_POLL_MS = const(50)
ASYNC_POLL_MS = const(100)
FAST_TIMEOUT_S = const(2)
DEFAULT_TIMEOUT_S = const(5)
# Cold TLS + CF/Django 204 often exceeds 400ms on Super Mini; cancel-mid-write dropped POSTs.
PREVIEW_HTTP_MS = const(2000)
WARM_RADIO_LEFTOVER_MS = const(1000)
LIVE_EVENT_MAX_PER_WAKE = const(30)


# MPU6050 gravity on this board: +Z left, +X bottom, +Y front.
# Cutouts are the corners of the LED triads, not the other chip's mounting.
# 1/sqrt(3). A sample must lie within about 26 degrees of one of these.
_INV_SQRT3 = 0.57735026919
_FACE_DOT_MIN_SQ = 0.81
_FACE_AXES = (
    ("left", 0.0, 0.0, 1.0),
    ("right", 0.0, 0.0, -1.0),
    ("bottom", 1.0, 0.0, 0.0),
    ("top", -1.0, 0.0, 0.0),
    ("front", 0.0, 1.0, 0.0),
    ("back", 0.0, -1.0, 0.0),
    (USB_CUTOUT, -_INV_SQRT3, _INV_SQRT3, -_INV_SQRT3),
    (SOFTAP_CUTOUT, _INV_SQRT3, -_INV_SQRT3, _INV_SQRT3),
)


def overlay_face_from_tilt(
    tilt_x,
    tilt_y,
    tilt_z,
    x,
    y,
    z,
    roll,
    pitch,
    margin=0.2,
    angle_margin=10,
):
    """Name the face from MPU6050 gravity. A held cube is not perfectly flat.

    The old gate wanted two axes inside 0.2 g and roll/pitch inside 10 degrees,
    so a normal hold was out_margin. The cone matches a best-axis check.
    tilt, roll, pitch, margin, and angle_margin stay in the signature.
    """
    _ = (tilt_x, tilt_y, tilt_z, roll, pitch, margin, angle_margin)
    mag2 = x * x + y * y + z * z
    if mag2 == 0:
        return "out_margin"
    best_name = None
    best_score = 0.0
    for name, vx, vy, vz in _FACE_AXES:
        dot = x * vx + y * vy + z * vz
        if dot <= 0:
            continue
        score = dot * dot
        if score > best_score:
            best_score = score
            best_name = name
    if best_name is None or best_score < _FACE_DOT_MIN_SQ * mag2:
        return "out_margin"
    return best_name


def apply_orientation_overlay():
    """Patch frozen rgb.pinout / mpu6050.face_from_tilt from this LittleFS file."""
    try:
        import rgb

        pinout = getattr(rgb, "pinout", None)
        if pinout is not None and pinout is not LED_PINOUT:
            pinout.clear()
            pinout.update(LED_PINOUT)
    except Exception:
        pass
    try:
        import mpu6050

        mpu6050.face_from_tilt = overlay_face_from_tilt
    except Exception:
        pass


def configure_board_hw():
    """LED VCC rail + VIN ADC. Also apply Super Mini face names onto frozen helpers."""
    from machine import ADC, Pin

    apply_orientation_overlay()
    np_vcc = Pin(NP_VCC_PIN, Pin.OUT, Pin.PULL_DOWN, drive=Pin.DRIVE_2)
    np_vcc.off()
    try:
        Pin(NP_DATA_PIN, Pin.OUT).value(0)
    except Exception:
        pass
    adc_vin = ADC(Pin(VIN_PIN), atten=ADC.ATTN_11DB)
    try:
        adc_vin.width(ADC.WIDTH_12BIT)
    except Exception:
        pass
    return np_vcc, adc_vin


# Stop-face check cap. A missing or illegal key is not a longer sleep.
# The caller keeps the 900 s ladder. This file is the LittleFS copy, so a
# frozen util without these names still picks them up from here.
_STOP_FACE_CAPS = (3600, 10800, 21600, 43200)
_STOP_FACE_KEY = "stop_face_cap_s"


def accept_stop_face_cap(raw):
    """Legal cap, or None. No int() of strings and no clamp."""
    if type(raw) is int and raw in _STOP_FACE_CAPS:
        return raw
    return None


def stop_face_sleep_s(step, cap_s, base_s=18):
    """Same rungs as the 900 s backoff. The cap only replaces that ceiling."""
    cap = cap_s if type(cap_s) is int else 0
    base = base_s if type(base_s) is int and base_s > 0 else 18
    n = step if type(step) is int and step > 0 else 1
    a, b = base, base
    for _ in range(n):
        a, b = b, a + b
        if b >= cap:
            return cap
    return b


def stop_face_ceiling(cap_raw, tracking_on, usb):
    """Higher ceiling only while unplugged and tracking. Otherwise None (keep 900)."""
    cap = accept_stop_face_cap(cap_raw)
    if cap is None or not tracking_on or usb:
        return None
    return cap


def should_reset_backoff(is_stop):
    """Stop-face upload keeps the step. Leave-stop uses reset_backoff."""
    return not is_stop


def apply_stored_cap(settings, remote):
    """Successful settings dict. An omitted or illegal key clears a stored cap.

    None and a non-dict do not pop. Clearing the key returns the cube to 900 s.
    """
    if not isinstance(settings, dict) or not isinstance(remote, dict):
        return settings
    legal = accept_stop_face_cap(remote.get(_STOP_FACE_KEY))
    if legal is None:
        settings.pop(_STOP_FACE_KEY, None)
    else:
        settings[_STOP_FACE_KEY] = legal
    return settings
