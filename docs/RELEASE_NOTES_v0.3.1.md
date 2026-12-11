# FlipBuddy v0.3.1

> This note is the text for this version. Current update steps are in [docs/USE.md](./USE.md). `just upgrade` keeps pairing. `just flash-firmware` erases.

Firmware **0.3.1** is the Super Mini image on the same claim pairing and partition table as **v0.2.3**. It does not download firmware. You update it over USB.

This is not a GitHub Release yet. The files below are the USB images for this version. The copy on GitHub Releases is still **v0.2.3**.

If your cube is already on 0.2.x, `just upgrade` writes the new image and leaves the SoftAP password, house Wi-Fi, and pairing claim on the cube. `just flash-firmware` erases the chip. Pair again after that.

If your cube is on 0.1.x, copying files will not move it onto this image. Flash the USB image, then Add Device.

## Highlights vs v0.2.3

- **No radio update.** This image does not fetch firmware. A cube already on **0.2.3** keeps doing what it does until you run `just upgrade` or `just flash-firmware`.
- **`just upgrade` keeps pairing.** It writes `esp32_s3_flipbuddy_0.3.1-ota.bin`, does not erase flash, then copies `main.py`, `settings.py`, and `off_check.py` and resets.
- **You can choose which flat faces are activities.** The USB face still stops.
- **A wake that is not a pickup uses the second motion sample.** The first sample is dropped.
- **With tracking off,** a saved log still goes out on a pickup. An empty log on a pickup does not. A timer wake joins Wi-Fi when the check-back time is due.
- **On the pairing page,** the network you pick from the scan is the one that is saved when the typed name is also filled.
- **Diagnostic serial lines are off** unless you set `DEBUG = True` in `settings.py`. The unclaimed-cube lines and the missing-password lines still print.

## Breaking (read this if you have v0.1.x)

Same as v0.2.0 through v0.2.3. You cannot move a 0.1.5 cube onto this image by copying files. USB only. After `just flash-firmware`, skip **Forget FlipBuddy account**. **Add Device**.

## Upgrade

1. Use the two USB `.bin` files named below. Check them once the checksum files are next to them:

    ```bash
    sha256sum -c esp32_s3_flipbuddy_0.3.1-ota.bin.sha256
    ```

2. Cube already on 0.2.x. This keeps pairing.

    ```bash
    just upgrade esp32_s3_flipbuddy_0.3.1-ota.bin
    ```

3. First flash, a 0.1.x cube, or you mean to wipe the chip. This clears pairing.

    ```bash
    just flash-firmware esp32_s3_flipbuddy_0.3.1-ota.bin
    just fast-track
    ```

4. [flipbuddy.app](https://flipbuddy.app) → **Add Device** → physical cube → 8-character code. Skip this when `just upgrade` kept the claim.

5. Keep USB plugged in. Join **`FlipBuddy-XXXX`**, open http://10.20.30.40/, house Wi-Fi and the code. The cube blinks green. Confirm in the app.

Factory USB image: `esp32_s3_flipbuddy_0.3.1.bin`. Prefer `*-ota.bin` on a Super Mini.

Do not USB-flash a file named `*-ota-app.bin`. It is not a bootable USB image.

## Files

| File | Purpose |
|------|---------|
| `esp32_s3_flipbuddy_0.3.1-ota.bin` | **Use this.** USB image. `just upgrade` keeps pairing. `just flash-firmware` erases. |
| `esp32_s3_flipbuddy_0.3.1.bin` | Factory USB image. |
| `*.bin.sha256` / `SHA256SUMS` | Checksums, written when the images are built. |

Expected SHA-256:

The sums are not in this note yet. They are filled when those two USB images are built. Do not flash a file you have not checked.

```bash
sha256sum -c SHA256SUMS
```

## Partition table (4 MB Super Mini)

`nvs` 16 KB at `0x9000` (config, credentials, tracker; about 45-70 closed sessions offline). `ota_0` / `ota_1` 1.75 MB. LittleFS `0x70000` (448 KB) for `main.py` + `settings.py` + `off_check.py` + `ap_psk`. CSV: [partitions/partitions-4MiB-ota-flipbuddy.csv](../partitions/partitions-4MiB-ota-flipbuddy.csv).

## Links

- App: https://flipbuddy.app
- Changelog: [CHANGELOG.md](./CHANGELOG.md)
- README (why, and the short flash path): [../README.md](../README.md)
- Build (ports, DIY, parts): [../docs/BUILD.md](../docs/BUILD.md)
- Day to day: [../docs/USE.md](../docs/USE.md)
- Prior notes: [v0.2.3](./RELEASE_NOTES_v0.2.3.md)
