"""Host tests for authoritative SoftAP and Stop roles."""

import inspect
from pathlib import Path
from types import SimpleNamespace

import pytest

import pairing
from models import (
    EIGHT,
    Face,
    Tracker,
    face_is_softap,
    face_is_stop,
    indicator_orientations,
    map_is_authoritative,
    softap_paint_orientation,
)
from rgb import TRIAD_FACES, show_softap_indicator
from settings import SOFTAP_CUTOUT, USB_CUTOUT

ROOT = Path(__file__).resolve().parents[1]


class _Led:
    def __init__(self, *args, **kwargs):
        pass


def _face(orientation, **kwargs):
    face = SimpleNamespace(
        orientation=orientation,
        activity_id=kwargs.get("activity_id", ""),
        activity_name=kwargs.get("activity_name", ""),
        stop_face=kwargs.get("stop_face", False),
        softap_face=kwargs.get("softap_face", None),
        led_color=kwargs.get("led_color", "#112233"),
    )
    return face


def _tracker(authoritative=False, **flags):
    tracker = SimpleNamespace(
        running={"face_roles": {"softap_authoritative": authoritative}}
    )
    for name in EIGHT:
        setattr(tracker, name, _face(name, **flags.get(name, {})))
    return tracker


def _cloud_face(orientation, stop=False, softap=False, activity_id="", color=""):
    return {
        "orientation": orientation,
        "stop_face": stop,
        "softap_face": softap,
        "id": activity_id,
        "activity": "Work" if activity_id else "",
        "color": color,
    }


def _eight(**overrides):
    faces = []
    for name in EIGHT:
        spec = overrides.get(name, {})
        faces.append(
            _cloud_face(
                name,
                stop=spec.get("stop", name == "front_cutout"),
                softap=spec.get("softap", name == "back_cutout"),
                activity_id=spec.get("id", ""),
                color=spec.get("color", ""),
            )
        )
    return faces


def test_map_rejects_short_duplicate_and_out_margin():
    assert map_is_authoritative(_eight()) is True
    short = _eight()[:-1]
    assert map_is_authoritative(short) is False
    dup = _eight()
    dup[0] = dict(dup[1])
    assert map_is_authoritative(dup) is False
    extra = _eight()
    extra[0] = _cloud_face("out_margin")
    assert map_is_authoritative(extra) is False
    missing = _eight()
    missing[0] = {k: v for k, v in missing[0].items() if k != "softap_face"}
    assert map_is_authoritative(missing) is False
    falses = _eight()
    assert falses[0]["softap_face"] is False or falses[0]["softap_face"] is True
    present_false = _eight(top={"softap": False, "stop": False})
    assert map_is_authoritative(present_false) is True


def test_pre_g1_nvs_loads_unset_softap_not_false():
    blob = {
        "orientation": "front_cutout",
        "activity_name": "",
        "activity_id": "",
        "led_pin": "top",
        "led_color": "#11D6EC",
        "stop_face": False,
        "tracking": False,
        "started": "",
        "finished": "",
        "last_checked": "",
    }
    face = Face.from_dict(blob, _Led, None)
    assert face.softap_face is None
    assert "softap_face" not in face.to_dict()
    running = {"faces": [], "active_face": ""}
    from models import normalize_face_roles

    normalize_face_roles(running)
    assert running["face_roles"]["softap_authoritative"] is False


def test_non_authoritative_keeps_usb_stop_and_back_portal():
    tracker = _tracker(False)
    tracker.front_cutout.stop_face = False
    tracker.front_cutout.activity_id = "usb-act"
    body = {"settings": {"face_roles": False}, "faces": _eight(front_cutout={"stop": False, "id": "usb-act", "softap": False})}
    Tracker.apply_remote_config(tracker, body)
    assert tracker.running["face_roles"]["softap_authoritative"] is False
    assert face_is_stop(tracker.front_cutout, tracker) is True
    assert face_is_softap(tracker.back_cutout, tracker) is True
    assert tracker.back_cutout.softap_face is None


def test_explicit_none_does_not_infer_back_cutout_and_usb_tracks():
    tracker = _tracker(True)
    overrides = {name: {"stop": False, "softap": False, "id": f"a-{name}"} for name in EIGHT}
    body = {"settings": {"face_roles": True}, "faces": _eight(**overrides)}
    Tracker.apply_remote_config(tracker, body)
    assert face_is_softap(tracker.back_cutout, tracker) is False
    assert face_is_softap(tracker.front_cutout, tracker) is False
    assert face_is_stop(tracker.front_cutout, tracker) is False
    assert tracker.front_cutout.activity_id
    assert face_is_softap(tracker.front_cutout, tracker) is False
    assert "front_cutout" in indicator_orientations(tracker)
    assert "back_cutout" in indicator_orientations(tracker)


def test_softap_moved_to_front_cutout_and_flat_true_is_not_a_portal():
    tracker = _tracker(True)
    overrides = {name: {"stop": False, "softap": False} for name in EIGHT}
    overrides["front_cutout"] = {"stop": False, "softap": True}
    overrides["top"] = {"stop": False, "softap": True}
    body = {"settings": {"face_roles": True}, "faces": _eight(**overrides)}
    assert map_is_authoritative(body["faces"]) is True
    Tracker.apply_remote_config(tracker, body)
    assert face_is_softap(tracker.front_cutout, tracker) is True
    assert face_is_softap(tracker.back_cutout, tracker) is False
    assert face_is_softap(tracker.top, tracker) is False
    assert softap_paint_orientation(tracker) == "front_cutout"


def test_both_cutouts_true_does_not_pick_a_winner():
    tracker = _tracker(True)
    overrides = {name: {"stop": False, "softap": False} for name in EIGHT}
    overrides["front_cutout"]["softap"] = True
    overrides["back_cutout"]["softap"] = True
    Tracker.apply_remote_config(tracker, {"settings": {"face_roles": True}, "faces": _eight(**overrides)})
    assert face_is_softap(tracker.front_cutout, tracker) is False
    assert face_is_softap(tracker.back_cutout, tracker) is False
    assert softap_paint_orientation(tracker) is None
    assert face_is_stop(tracker.back_cutout, tracker) is False
    assert not tracker.back_cutout.activity_id


def test_authoritative_empty_clears_activity_and_stop():
    tracker = _tracker(False)
    tracker.top.activity_id = "old"
    tracker.top.stop_face = True
    overrides = {name: {"stop": False, "softap": False, "id": ""} for name in EIGHT}
    overrides["back_cutout"]["softap"] = True
    overrides["front_cutout"]["stop"] = True
    Tracker.apply_remote_config(tracker, {"settings": {"face_roles": True}, "faces": _eight(**overrides)})
    assert tracker.top.activity_id == ""
    assert tracker.top.stop_face is False


def _boot_main():
    import sys
    import types
    from unittest.mock import MagicMock

    machine = sys.modules["machine"]

    class Pin:
        IN = 1
        OUT = 2

        def __init__(self, *args, **kwargs):
            pass

    machine.Pin = Pin
    machine.I2C = MagicMock(return_value=MagicMock())

    class Auto(types.ModuleType):
        def __getattr__(self, name):
            value = MagicMock()
            setattr(self, name, value)
            return value

    for name in ("ntptime", "neopixel"):
        sys.modules.setdefault(name, Auto(name))
    esp32 = sys.modules.get("esp32")
    if esp32 is None:
        esp32 = Auto("esp32")
        sys.modules["esp32"] = esp32
    if not hasattr(esp32, "wake_on_gpio"):
        esp32.wake_on_gpio = MagicMock()
    if not hasattr(esp32, "WAKEUP_ANY_HIGH"):
        esp32.WAKEUP_ANY_HIGH = 1
    for mod_name, cls in (("bma400", "BMA400"), ("bq21061", "BQ21061"), ("bq27427", "BQ27427")):
        try:
            mod = __import__(mod_name)
        except Exception:
            continue
        if hasattr(mod, cls):
            setattr(mod, cls, MagicMock(return_value=MagicMock()))
    import main

    return main


def _active_fsm(tracker, settings):
    import inspect

    main = _boot_main()

    config = type("C", (), {})()
    config.running = {"settings": settings}
    params = [name for name in inspect.signature(main.ActiveFSM.__init__).parameters if name != "self"]
    kwargs = {"config": config, "tracker": tracker}
    for name in params:
        kwargs.setdefault(name, None)
    return main.ActiveFSM(**kwargs)


def _checked_step(tracker, face, settings):
    import asyncio

    main = _boot_main()

    class Rtc:
        def __init__(self):
            self.buf = bytearray(b"APDON" + b"\x00" * 8)

        def memory(self, value=None):
            if value is None:
                return bytes(self.buf)
            if isinstance(value, str):
                value = value.encode()
            self.buf = bytearray(value)

    rtc = Rtc()
    main.rtc_mem = rtc
    fsm = _active_fsm(tracker, settings)
    fsm.face_obj = face
    for transition in fsm.rules[fsm.S_FACE_CHECKED]:
        if not transition.condition():
            continue
        action = transition.action()
        if asyncio.iscoroutine(action):
            if transition.next_state == fsm.S_AP_MODE:
                action.close()
            else:
                asyncio.run(action)
        return transition.next_state, rtc
    raise AssertionError("FACE_CHECKED had no transition")


def test_hold_keeps_apdon_and_activity_face_may_clear_it():
    tracker = _tracker(True)
    tracker.back_cutout.softap_face = True
    tracker.back_cutout.activity_id = "leftover"
    tracker.back_cutout.stop_face = True
    settings = {"ap_mode_enabled": False, "pairing_identify": False, "active": True, "orientation_check_frequency": 30}
    state, rtc = _checked_step(tracker, tracker.back_cutout, settings)
    import main

    assert state == main.ActiveFSM.S_SOFTAP_HOLD
    assert rtc.buf.startswith(b"APDON")
    tracker.front_cutout.softap_face = False
    tracker.front_cutout.stop_face = False
    tracker.front_cutout.activity_id = "work"
    state, rtc = _checked_step(tracker, tracker.front_cutout, settings)
    assert state == main.ActiveFSM.S_STOP_FACE_CHECK
    assert not rtc.buf.startswith(b"APDON")


def test_stop_face_is_not_the_softap_role_so_cooldown_may_clear():
    tracker = _tracker(True)
    tracker.back_cutout.softap_face = True
    tracker.top.stop_face = True
    assert face_is_softap(tracker.top, tracker) is False
    assert face_is_stop(tracker.top, tracker) is True


def test_pairing_identify_is_a_hold_not_a_track():
    tracker = _tracker(True)
    tracker.back_cutout.softap_face = True
    tracker.back_cutout.activity_id = "x"
    settings = {"ap_mode_enabled": True, "pairing_identify": True, "active": True, "orientation_check_frequency": 30}
    state, rtc = _checked_step(tracker, tracker.back_cutout, settings)
    import main

    assert state == main.ActiveFSM.S_SOFTAP_HOLD
    assert rtc.buf.startswith(b"APDON")


def test_show_softap_indicator_uses_this_trees_triads():
    class NP:
        def __init__(self):
            self.n = 6
            self._data = [(0, 0, 0)] * 6

        def __setitem__(self, i, v):
            self._data[i] = v

        def __getitem__(self, i):
            return self._data[i]

        def write(self):
            pass

    from rgb import pinout

    front = NP()
    show_softap_indicator(front, "front_cutout")
    front_pins = {pinout[name]["led"] for name in TRIAD_FACES["front_cutout"]}
    back_pins = {pinout[name]["led"] for name in TRIAD_FACES["back_cutout"]}
    lit = {i for i, color in enumerate(front._data) if color != (0, 0, 0)}
    assert lit == front_pins
    assert lit != back_pins
    flat = NP()
    show_softap_indicator(flat, "top")
    assert flat._data == [(0, 0, 0)] * 6


def test_portal_constructs_tracker_after_wlan_not_in_run():
    src = (ROOT / "ap_session.py").read_text(encoding="utf-8")
    portal = src.split("async def _portal", 1)[1].split("\ndef _stop_ap", 1)[0]
    run = src.split("\ndef run(", 1)[1]
    assert portal.index("tracker = Tracker(") < portal.index("show_softap_indicator(")
    assert "Tracker(" not in run
    assert "import models" not in run.split("async def", 1)[0]
    leds = (ROOT / "ap_mode.py").read_text(encoding="utf-8")
    show = leds.split("def show_softap_leds", 1)[1].split("\n    def ", 1)[0]
    assert '"back_cutout"' not in show
    assert "'back_cutout'" not in show


def test_ota_skips_superseded_version_when_applied_is_empty():
    tracker = SimpleNamespace(running={"ota_applied_version": ""})
    config = SimpleNamespace(
        running={
            "settings": {
                "ota_enabled": True,
                "ota_address": "https://api.flipbuddy.app/v1/api/sensor/ota/",
                "ota_version": pairing.OTA_SUPERSEDED_VERSIONS[0],
            }
        }
    )
    addr, skip = pairing.ota_should_install(tracker, config)
    assert addr is None
    assert skip == "superseded by this image"


def test_min_duration_floor_stays_60():
    default = inspect.signature(Tracker.stop_tracking).parameters["min_duration_s"].default
    assert default == 60


def test_one_missing_softap_key_is_non_authoritative_even_if_string_false():
    faces = _eight()
    faces[3]["softap_face"] = "false"
    assert map_is_authoritative(faces) is False
    assert SOFTAP_CUTOUT == "back_cutout"
    assert USB_CUTOUT == "front_cutout"
