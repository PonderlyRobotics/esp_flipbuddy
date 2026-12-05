"""Host tests for the stop-face check cap. No sensor hardware. Do not import main."""

import util as stop_face_cap


_EARLY = [36, 54, 90, 144, 234, 378, 612]


def _steps(cap, count, base=18):
    return [
        stop_face_cap.stop_face_sleep_s(step, cap, base)
        for step in range(1, count + 1)
    ]


def test_early_rungs_stay_when_the_ceiling_rises():
    for cap in (900, 3600, 10800, 21600, 43200):
        assert _steps(cap, 7) == _EARLY


def test_step_8_stays_15_min_until_the_cap_is_higher():
    assert stop_face_cap.stop_face_sleep_s(8, 900) == 900
    assert stop_face_cap.stop_face_sleep_s(8, 10800) == 990


def test_three_hour_cap_sticks_after_the_old_rungs():
    got = _steps(10800, 14)
    assert got[:7] == _EARLY
    assert got[7:] == [990, 1602, 2592, 4194, 6786, 10800, 10800]


def test_one_hour_cap_sticks_after_the_old_rungs():
    assert _steps(3600, 12) == _EARLY + [990, 1602, 2592, 3600, 3600]


def test_accept_rejects_anything_but_the_four_caps():
    assert stop_face_cap.accept_stop_face_cap(3600) == 3600
    assert stop_face_cap.accept_stop_face_cap(10800) == 10800
    assert stop_face_cap.accept_stop_face_cap(21600) == 21600
    assert stop_face_cap.accept_stop_face_cap(43200) == 43200
    rejected = (
        None,
        True,
        False,
        3600.0,
        "10800",
        "3600",
        0,
        900,
        999,
        1,
        -3600,
        7200,
        1800,
        300,
        10799,
        43201,
    )
    for raw in rejected:
        assert stop_face_cap.accept_stop_face_cap(raw) is None


def test_upload_does_not_reset_the_step():
    assert stop_face_cap.should_reset_backoff(True) is False


def test_leave_stop_resets_the_step():
    assert stop_face_cap.should_reset_backoff(False) is True


def test_usb_and_tracking_off_keep_the_15_min_ceiling():
    assert stop_face_cap.stop_face_ceiling(10800, True, True) is None
    assert stop_face_cap.stop_face_ceiling(10800, False, False) is None
    assert stop_face_cap.stop_face_ceiling(None, True, False) is None
    assert stop_face_cap.stop_face_ceiling(10800, True, False) == 10800


def test_legal_cap_is_stored():
    settings = {}
    stop_face_cap.apply_stored_cap(settings, {"stop_face_cap_s": 21600})
    assert settings["stop_face_cap_s"] == 21600
    stop_face_cap.apply_stored_cap(settings, {"stop_face_cap_s": 43200})
    assert settings["stop_face_cap_s"] == 43200


def test_illegal_cap_is_popped():
    settings = {"stop_face_cap_s": 10800}
    stop_face_cap.apply_stored_cap(settings, {"stop_face_cap_s": 999})
    assert "stop_face_cap_s" not in settings
    stop_face_cap.apply_stored_cap(settings, {"stop_face_cap_s": "10800"})
    assert "stop_face_cap_s" not in settings


def test_omitted_key_pops_a_stored_cap():
    kept = {"stop_face_cap_s": 10800, "active": True}
    stop_face_cap.apply_stored_cap(kept, {"active": False})
    assert "stop_face_cap_s" not in kept
    assert kept["active"] is True
    empty = {}
    stop_face_cap.apply_stored_cap(empty, {"orientation_check_frequency": 18})
    assert empty == {}
    stop_face_cap.apply_stored_cap(empty, {"stop_face_cap_s": 900})
    assert empty == {}


def test_failed_get_does_not_pop():
    settings = {"stop_face_cap_s": 3600}
    assert stop_face_cap.apply_stored_cap(settings, None)["stop_face_cap_s"] == 3600
