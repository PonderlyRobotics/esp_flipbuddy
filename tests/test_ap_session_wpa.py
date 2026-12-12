"""SoftAP bring-up uses a stored WPA2-PSK, not an open network or a made-up password."""

import credentials
import network
from ap_session import _bringup_softap


def test_bringup_softap_without_stored_psk_does_not_start():
    credentials._write_to_nvs(
        {
            "device_id": "d591f665-45dc-469b-ac5b-ebf8178b5778",
            "device_token": "tok",
            "wifi": {},
        }
    )
    ap = _bringup_softap()
    assert ap is None
    assert network.WLAN.created == []


def test_bringup_softap_uses_stored_wpa_psk():
    psk = credentials.store_ap_psk("7k4m2q9h")
    ap = _bringup_softap()
    assert any(
        c.get("essid") == credentials.maintenance_ssid()
        and c.get("authmode") == network.AUTH_WPA_WPA2_PSK
        and c.get("password") == psk
        for c in ap.config_calls
    )
    assert all(c.get("authmode") != network.AUTH_OPEN for c in ap.config_calls)
