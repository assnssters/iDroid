<!-- SPDX-License-Identifier: GPL-3.0-or-later -->
# Docker guests on ARM64 Linux

Use the [Docker instructions](../README.md#running-in-docker) to build the image in this checkout.
Set `IDROID_DEVICE` to choose the firmware. Give **each device its own `/data` volume**:
on the next boot the entrypoint reuses the installed system and data on that volume.
With Compose, use a separate project name, e.g.:

```sh
IDROID_DEVICE=iPad14,1 IDROID_ARGS='--system-env CA_DISABLE_ASYNCHRONOUS=1' \
  docker compose -p idroid-pad up --build
```

| `IDROID_DEVICE` | Guest | Display and input |
| --- | --- | --- |
| `iPhone14,7` (default) | iOS | Touch, Home, Power, volume and Control Center |
| `iPad14,1` | iPadOS | Same controls, tablet screen |
| `MacBookAir10,1` | macOS | Linux GPU service, absolute mouse, scrolling and US keyboard |
| `Watch7,1` | watchOS | Linux GPU service, touch, Crown, scroll and side button |
| `AppleTV14,1` | tvOS | Linux GPU service, touchpad, arrows, Select, Back and Home |
| `HomeAccessory17,1` | HomeView | Linux GPU service and square touch display |

The downloader uses the full Apple TV OTA and selected IPSW members for the other devices.
Optional guest files go under `/opt/idroid/guest` as read-only mounts. For DNS, mount
the output of `scripts/build-dns.sh` as `idroid-dns`: use `idroid-dns-mac` on macOS,
omit it on watchOS and use the iOS binary elsewhere. `fwprep` prepares the variants for
tvOS and HomeView before launchd starts.

## iDroid assistant on iOS

Build the guest installer with `scripts/build-installer.sh` on a Mac with Xcode. Enable both
`idroid-installd` and `Install.app` mounts in [docker-compose.yml](../docker-compose.yml).
The first boot with these mounts queues the signed assistant in `iDroidInbox`.
The Docker worker processes `.ipa` and `.tipa` files confirmed in the iDroid app, using
the [same preflight](../scripts/ipa-preflight.py) as `scripts/install-ipa.sh`. It accepts one
unencrypted arm64 application per archive, up to 4 GiB unpacked, subject to free disk space.
The installer returns progress and the result to the app. Android shared folders and
clipboard integration require the Android host. The viewer has no file upload endpoint.

## Experimental headless graphics

The four guests that require Metal use `gpu-host` on the Linux host. It sends the
display through the existing panel link. A Vulkan implementation is required;
the Actions setup uses Mesa Lavapipe, so graphics use CPU time on that runner.

To build the host on Ubuntu 24.04 ARM64, install Rust via rustup (the source pins the
toolchain), then run from the repository root:

```sh
sudo apt-get install build-essential git clang cmake pkg-config libx11-dev libxext-dev \
  libxrandr-dev libxcursor-dev libxfixes-dev libxi-dev libxss-dev libxtst-dev \
  libxkbcommon-dev libwayland-dev libegl-dev libgl-dev libdrm-dev libgbm-dev \
  libva-dev libdecor-0-dev libwayland-bin libdbus-1-dev libudev-dev libvulkan1 mesa-vulkan-drivers
scripts/gpu-sources.sh reims-vgpu metal2vulkan
scripts/build-gpu-linux.sh
install -d -m 700 "$PWD/build/gpu/socket"
XDG_RUNTIME_DIR="$PWD/build/gpu/socket" LP_NUM_THREADS=3 \
  build/gpu/linux/gpu-host --no-pool --no-frame-hint "$PWD/build/gpu/socket/device"
```

Keep the service running. Mount `build/gpu/socket` as `/run/idroid:ro` and a matching
`reims-graphics.bundle` as `/opt/idroid/guest/reims-graphics.bundle:ro`. Use the Mac
bundle for macOS and the Watch bundle for the other three guests. Pass
`--gpu /run/idroid/device` in `IDROID_ARGS`. The [Actions workflow](https://github.com/assnssters/iDroid-On-Action/blob/main/.github/workflows/idroid.yml)
has the complete per-device arguments, driver setup and macOS display override.
