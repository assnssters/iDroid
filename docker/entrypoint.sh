#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

DATA="${IDROID_DATA:-/data}"
DEVICE="${IDROID_DEVICE:-iPhone14,7}"
FW_DIR="$DATA/firmware"
ROOT_DIR="$DATA/root"
PANEL_PORT="${IDROID_PANEL_PORT:-27042}"
WEB_PORT="${IDROID_WEB_PORT:-8080}"
REFRESH="${IDROID_REFRESH:-60}"

# The v0.14.1 image's fwprep removes static package jobs for its unified daemon.
# A standalone Sileo tree must have its own helper before we touch the volume.
if [[ -n ${IDROID_PACKAGE_ROOT:-} && ! -x $IDROID_PACKAGE_ROOT/fwprep-sileo ]]; then
  echo '[idroid] Missing fwprep-sileo in IDROID_PACKAGE_ROOT; rebuild the Sileo preparation files.' >&2
  exit 1
fi

mkdir -p "$FW_DIR"

if [ ! -f "$ROOT_DIR/.system-volume" ] || [ ! -f "$ROOT_DIR/private/var/.data-volume" ]; then
  echo "[idroid] rootfs not initialized in $ROOT_DIR (device=$DEVICE)"
  watch_sync="$ROOT_DIR/private/var/mobile/Library/Preferences/com.apple.pairedsync.plist"
  standalone_watch=0
  if [[ "$DEVICE" == Watch7,1 && ! -e "$ROOT_DIR/private/var/.data-volume" && ! -e "$watch_sync" && ! -L "$watch_sync" ]]; then
    standalone_watch=1
  fi
  LOCAL_IPSW="$(find "$FW_DIR" -maxdepth 1 -name '*.ipsw' | head -n 1 || true)"
  KEEP_FLAG=()
  if [ "${IDROID_KEEP_FIRMWARE:-0}" = "1" ]; then
    KEEP_FLAG=(-keep)
  fi
  if [ -n "$LOCAL_IPSW" ]; then
    echo "[idroid] installing from local IPSW: $LOCAL_IPSW"
    fwprep install -local-ipsw -firmware "$FW_DIR" -root "$ROOT_DIR" -ikernel /usr/local/bin/ikernel -device "$DEVICE" "${KEEP_FLAG[@]}" < "$LOCAL_IPSW"
  else
    python3 /opt/idroid/docker/fetch-firmware.py --device "$DEVICE" --out "$FW_DIR"
    echo "[idroid] preparing $DEVICE rootfs with fwprep install..."
    fwprep install -firmware "$FW_DIR" -root "$ROOT_DIR" -ikernel /usr/local/bin/ikernel -device "$DEVICE" "${KEEP_FLAG[@]}"
  fi
  # fwprep seeds a completed phone restore for Timers. On 24S118 that starts a
  # navigation tutorial whose side-button step never completes on this host.
  # A fresh standalone watch goes straight to the face without the seed.
  if [[ "$standalone_watch" == 1 && -f "$watch_sync" ]]; then
    mv -n "$watch_sync" "$DATA/watch-restore.plist"
  fi
fi

# Install optional guest components if mounted under /opt/idroid/guest
REFRESH_JOBS=0
case "$DEVICE" in
  AppleTV14,1|HomeAccessory17,1) TVOS=1 ;;
  *) TVOS=0 ;;
esac
if [ -d /opt/idroid/guest/reims-graphics.bundle ]; then
  # fwprep replaces the system volume on first install. Stage the matching
  # guest driver here, before launchd connects to the host via --gpu.
  extensions="$ROOT_DIR/System/Library/Extensions"
  mkdir -p "$extensions"
  if [ "$TVOS" = 1 ]; then
    fwprep tv-graphics /opt/idroid/guest/reims-graphics.bundle "$extensions/reims-graphics.bundle"
  else
    cp -a /opt/idroid/guest/reims-graphics.bundle "$extensions/"
  fi
fi
if [ -f /opt/idroid/guest/idroid-dns ]; then
  mkdir -p "$ROOT_DIR/usr/libexec"
  if [ "$TVOS" = 1 ]; then
    fwprep tv-binary /opt/idroid/guest/idroid-dns "$ROOT_DIR/usr/libexec/idroid-dns"
  else
    cp -f /opt/idroid/guest/idroid-dns "$ROOT_DIR/usr/libexec/idroid-dns"
  fi
  chmod 755 "$ROOT_DIR/usr/libexec/idroid-dns"
  REFRESH_JOBS=1
fi

if [ -f /opt/idroid/guest/idroid-installd ]; then
  mkdir -p "$ROOT_DIR/usr/libexec"
  cp -f /opt/idroid/guest/idroid-installd "$ROOT_DIR/usr/libexec/idroid-installd"
  chmod 755 "$ROOT_DIR/usr/libexec/idroid-installd"
  REFRESH_JOBS=1
fi

# Match Installer.installHelper: idroid-installd scans the inbox on its first
# start and registers the signed iDroid assistant as an ordinary user app.
# Publish only a complete payload, and respect removal on subsequent boots.
assistant=/opt/idroid/guest/Install.app
if [[ "$DEVICE" == iPhone14,7 && -d "$assistant" ]]; then
  var="$ROOT_DIR/private/var"
  inbox="$var/mobile/Media/iDroidInbox"
  if [[ ! -x "$ROOT_DIR/usr/libexec/idroid-installd" && -z ${IDROID_PACKAGE_ROOT:-} ]]; then
    echo '[idroid] Install.app requires idroid-installd' >&2
    exit 1
  fi
  mkdir -p "$inbox" "$var/mobile/Media/iDroidShare" "$var/idroid/install-jobs"
  if [[ ! -e "$var/idroid/assistant-queued" && ! -e "$inbox/iDroid" ]]; then
    test -x "$assistant/Install"
    test -s "$assistant/Info.plist"
    stage=$(mktemp -d "$inbox/.assistant.XXXXXXXX")
    mkdir "$stage/Payload"
    cp -a "$assistant" "$stage/Payload/Install.app"
    mv -T "$stage" "$inbox/iDroid"
    touch "$var/idroid/assistant-queued"
    echo '[idroid] queued the iDroid assistant for installation'
  fi
  python3 -I /opt/idroid/docker/guest-share.py "$DATA" &
fi

if [ -f /opt/idroid/guest/iDroidAudio.driver/iDroidAudio ] && [ -f /opt/idroid/guest/iDroidAudio.driver/Info.plist ]; then
  HAL_DIR="$ROOT_DIR/Library/Audio/Plug-Ins/HAL/iDroidAudio.driver"
  mkdir -p "$HAL_DIR"
  cp -f /opt/idroid/guest/iDroidAudio.driver/iDroidAudio "$HAL_DIR/iDroidAudio"
  cp -f /opt/idroid/guest/iDroidAudio.driver/Info.plist "$HAL_DIR/Info.plist"
  chmod 755 "$HAL_DIR/iDroidAudio"
  chmod 644 "$HAL_DIR/Info.plist"
fi

# An opt-in rootless package tree prepared by the host. fwprep install replaces
# the whole root, so stage these files after installation and before launchd.
# Keep any packages the user has installed or removed on subsequent boots.
if [[ -n ${IDROID_PACKAGE_ROOT:-} ]]; then
  jb="$ROOT_DIR/private/var/jb"
  install -Dm755 "$IDROID_PACKAGE_ROOT/usr/libexec/idroid-installd" "$ROOT_DIR/usr/libexec/idroid-installd"
  install -Dm755 "$IDROID_PACKAGE_ROOT/usr/libexec/idroid-pkgclient" "$ROOT_DIR/usr/libexec/idroid-pkgclient"
  if [[ ! -e $jb && ! -L $jb ]]; then
    stage=$(mktemp -d "$ROOT_DIR/private/var/.jb.XXXXXXXX")
    cp -a "$IDROID_PACKAGE_ROOT/private/var/jb" "$stage/jb"
    test -s "$stage/jb/Library/dpkg/status"
    mv -T "$stage/jb" "$jb"
    rmdir "$stage"
  fi
  "$IDROID_PACKAGE_ROOT/fwprep-sileo" job -root "$ROOT_DIR" -packages
elif [ "$REFRESH_JOBS" = "1" ]; then
  fwprep job -root "$ROOT_DIR" >/dev/null
fi

if [ "$WEB_PORT" != "0" ]; then
  python3 /opt/idroid/docker/web-panel.py \
    --panel-host 127.0.0.1 \
    --panel-port "$PANEL_PORT" \
    --listen-host 0.0.0.0 \
    --listen-port "$WEB_PORT" &
fi

if [ "$#" -gt 0 ]; then
  exec ikernel --root "$ROOT_DIR" --panel-port "$PANEL_PORT" --refresh "$REFRESH" "$@"
fi

# shellcheck disable=SC2086
exec ikernel --root "$ROOT_DIR" --panel-port "$PANEL_PORT" --refresh "$REFRESH" ${IDROID_ARGS:-} /sbin/launchd
