"""Clock must be able to check a certificate date before HTTPS opens."""

import asyncio
import sys
import time
import types

import network

import http


class _Clock:
    def __init__(self, now):
        self.now = now

    def time(self):
        return self.now


class _NVS:
    """In-memory stand-in for esp32.NVS. No radio, no flash."""

    store = {}

    def __init__(self, ns):
        self.ns = ns
        _NVS.store.setdefault(ns, {})

    def set_i32(self, key, value):
        _NVS.store[self.ns][key] = value

    def get_i32(self, key):
        ns = _NVS.store.get(self.ns, {})
        if key not in ns:
            raise OSError
        return ns[key]

    def commit(self):
        _NVS.store[self.ns]["committed"] = True


class _RTC:
    sets = []

    def datetime(self, parts=None):
        if parts is None:
            return None
        _RTC.sets.append(tuple(parts))


def _install(monkeypatch, now):
    _NVS.store = {}
    _RTC.sets = []
    clock = _Clock(now)
    monkeypatch.setattr(time, "time", clock.time)
    import esp32

    monkeypatch.setattr(esp32, "NVS", _NVS)
    import machine

    monkeypatch.setattr(machine, "RTC", _RTC)
    return clock


def test_remember_stores_the_int(monkeypatch):
    _install(monkeypatch, 0)
    http._remember_clock(http.CLOCK_OK + 3.9)
    assert _NVS.store["clock"]["utc"] == http.CLOCK_OK + 3
    assert type(_NVS.store["clock"]["utc"]) is int
    assert _NVS.store["clock"]["committed"] is True


def test_recall_below_clock_ok_does_not_set_rtc(monkeypatch):
    _install(monkeypatch, 0)
    _NVS.store["clock"] = {"utc": http.CLOCK_OK - 1}
    assert http._recall_clock() is False
    assert _RTC.sets == []


def test_recall_good_value_is_true_when_time_is_then_ok(monkeypatch):
    stored = http.CLOCK_OK
    clock = _install(monkeypatch, 0)
    _NVS.store["clock"] = {"utc": stored}

    def localtime(secs):
        assert secs == stored
        return (2024, 1, 2, 3, 4, 5, 6, 7)

    monkeypatch.setattr(time, "localtime", localtime)

    def datetime(self, parts=None):
        if parts is None:
            return None
        got = tuple(parts)
        _RTC.sets.append(got)
        if got == (2024, 1, 2, 6, 3, 4, 5, 0):
            clock.now = stored

    monkeypatch.setattr(_RTC, "datetime", datetime)
    assert http._recall_clock() is True
    assert clock.time() >= http.CLOCK_OK
    assert _RTC.sets == [(2024, 1, 2, 6, 3, 4, 5, 0)]


def test_sync_returns_true_without_ntp_when_clock_is_ok(monkeypatch):
    _install(monkeypatch, http.CLOCK_OK)
    calls = []
    ntp = types.ModuleType("ntptime")

    def settime():
        calls.append("settime")

    ntp.settime = settime
    ntp.timeout = 0
    monkeypatch.setitem(sys.modules, "ntptime", ntp)
    assert http.sync_clock_for_tls() is True
    assert calls == []


def test_sync_does_not_open_tls_when_ntp_and_recall_fail(monkeypatch):
    _install(monkeypatch, http.CLOCK_OK - 1)
    calls = []
    ntp = types.ModuleType("ntptime")

    def settime():
        calls.append(ntp.timeout)
        raise OSError("ntp closed")

    ntp.settime = settime
    ntp.timeout = 0
    monkeypatch.setitem(sys.modules, "ntptime", ntp)
    monkeypatch.setattr(network.WLAN, "isconnected", lambda self: True)
    opens = []

    async def fake_open(*args, **kwargs):
        opens.append((args, kwargs))
        raise OSError("tls")

    monkeypatch.setattr(http.asyncio, "open_connection", fake_open)
    url = "https://api.flipbuddy.app/v1/api/sensor/data/"

    async def run():
        session = http.HttpSession()
        opened = await session.open(url)
        posted = await http.async_http_post(url, {"a": 1})
        got = await http.async_http_get(url)
        return opened, posted, got

    opened, posted, got = asyncio.run(run())
    assert calls == [5, 5, 5]
    assert opens == []
    assert opened is False
    assert posted is None
    assert got is None
