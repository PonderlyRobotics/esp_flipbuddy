# FlipBuddy open-source firmware, next image (draft)

This note is a draft. It is not a GitHub Release, not a tag, and not a Declaration of Conformity.

## What changes

This open-source image does not download firmware.

`ota_weekly_check` returns immediately. It does not open a connection, and it does not write a boot slot.

Updates for this image are a USB flash of the file you check with `sha256sum`.

## Why

Radio equipment that can reach the internet has had to meet the cybersecurity rules in Article 3(3) of the Radio Equipment Directive since **1 August 2025** (Delegated Regulation (EU) 2022/30).

Ponderly flashes the assembled cubes (427, 504, and 602) and keeps signed updates for those boards.

This repository is the cube you build. An update path that can install an image without a signature check does not stay on that build. The server already refuses a package to a DIY or open-source device.

## If you are on 0.2.3 today

The **0.2.3** binary you already flashed still contains the old update function. This draft does not change that chip until you USB-flash the next image.

The server will not hand that cube a file. The next config fetch sets updates off.

## What this draft does not say

It does not say the open-source cube carries a CE mark.
It does not say this image was assessed under EN 18031.
It does not replace the USB flash steps in the README.
