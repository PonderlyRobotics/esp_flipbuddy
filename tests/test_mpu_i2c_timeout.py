"""The MPU bus keeps the old 50 ms stretch budget on the new I2C driver."""

from mpu6050 import sensor_init


def test_sensor_init_asks_for_50ms_timeout(monkeypatch):
    seen = {}

    def _bus(*_args, **kwargs):
        seen.update(kwargs)
        return object()

    monkeypatch.setattr("mpu6050.I2C", _bus)
    monkeypatch.setattr("mpu6050.Pin", lambda *_a, **_k: object())
    monkeypatch.setattr("mpu6050.MPU6050", lambda *_a, **_k: object())

    sensor_init(calibrate=False, enable_mpu=False)

    assert seen.get("freq") == 400000
    assert seen.get("timeout") == 50000
