# FlipBuddy v0.3.2

> This note is the text for this version. Current update steps are in [docs/USE.md](./USE.md). `just upgrade` keeps pairing. `just flash-firmware` erases.

Firmware **0.3.2** is the Super Mini image on MicroPython **1.29** and ESP-IDF **5.5.2**. It uses the same claim pairing and partition table as **0.3.1**. It does not download firmware. You update it over USB.

The files below are the USB images for this version.

If your cube is already on 0.3.1 or 0.2.x, `just upgrade` writes the new image and leaves the SoftAP password, house Wi-Fi, and pairing claim on the cube. `just flash-firmware` erases the chip. Pair again after that.

## Highlights vs v0.3.1

- **Smaller frozen image.** Bluetooth, ESP-NOW, btree, PPP, and unused frozen modules (MQTT, DHT, 1-Wire, webrepl, requests) are out. NTP, NeoPixels, Wi-Fi, and TLS stay.
- **App is 282,304 bytes smaller.** 1,477,648 bytes in the slot, with 357,360 bytes free. v0.3.1 used 1,759,952 bytes and left 75,056 free. HTTPS still has the small `ssl` wrapper, because that is what opens TLS. The first claim sets the clock before that handshake. The motion chip stays on the previous I2C driver.
- **I2C stretch budget is 50 ms.** The new IDF I2C driver otherwise stops the clock after about 2 ms.
- **A self-wake is one blink.** The face is not held solid before that blink. A hand pickup still shows the solid preview.
- **A snooze during that pickup goes dark.** The color map does not finish. With tracking off, the red flashes follow the face you turn to, then the cube waits until that face is still.
- **Pass the file name.** `just upgrade esp32_s3_flipbuddy_0.3.2-ota.bin`. A bare `just upgrade` still looks for the published 0.2.3 name.

## Upgrade

1. Check the USB image:

    ```bash
    sha256sum -c esp32_s3_flipbuddy_0.3.2-ota.bin.sha256
    ```

2. Cube already on 0.3.1 or 0.2.x. This keeps pairing.

    ```bash
    just upgrade esp32_s3_flipbuddy_0.3.2-ota.bin
    ```

3. First flash, a 0.1.x cube, or you mean to wipe the chip. This clears pairing.

    ```bash
    just flash-firmware esp32_s3_flipbuddy_0.3.2-ota.bin
    just fast-track
    ```

Factory USB image: `esp32_s3_flipbuddy_0.3.2.bin`. Prefer `*-ota.bin` on a Super Mini.

Do not USB-flash a file named `*-ota-app.bin`. It is not a bootable USB image.

## Files

| File | Purpose |
|------|---------|
| `esp32_s3_flipbuddy_0.3.2-ota.bin` | **Use this.** USB image. `just upgrade` keeps pairing. `just flash-firmware` erases. |
| `esp32_s3_flipbuddy_0.3.2.bin` | Factory USB image. Same bytes as the `*-ota.bin` file. |
| `*.bin.sha256` / `SHA256SUMS` | Checksums. |

SHA-256 for both USB images:

```text
edbe9e5bd8d4cea92f56b1f84f70217c1409762ed586be9ddfd75654a4ebb260
```

## Links

- Changelog: [CHANGELOG.md](./CHANGELOG.md)
- Previous note: [RELEASE_NOTES_v0.3.1.md](./RELEASE_NOTES_v0.3.1.md)
