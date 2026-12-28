#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Native Linux build of the headless GPU service used by the Docker panel.
# Run scripts/gpu-sources.sh reims-vgpu metal2vulkan first. See docker/README.md.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
out="$repo/build/gpu/linux"
mkdir -p "$out"
cd "$repo/work/src/reims-vgpu"
export CARGO_PROFILE_RELEASE_LTO=off CARGO_PROFILE_RELEASE_DEBUG=0 CARGO_PROFILE_RELEASE_OPT_LEVEL=2
export CARGO_NET_GIT_FETCH_WITH_CLI=true
cargo rustc --release -p reims-vgpu-c --lib --crate-type cdylib --no-default-features -- \
  -C link-arg=-Wl,-soname,libreims_vgpu.so
cargo build --release -p reims-vgpu-c -p reims-vgpu-vulkan --no-default-features --bin reims-vgpu-compile
cp target/release/libreims_vgpu_c.so "$out/libreims_vgpu.so"
cp target/release/reims-vgpu-compile "$out/"
clang++ -std=c++17 -O2 -I crates/reims-vgpu-graphics/include -I crates/reims-vgpu-c/include \
  -I guest/kext/src -I "$repo/kernel" "$repo/gpu/host/gpu-host.cpp" -L "$out" -lreims_vgpu \
  -Wl,-rpath,\$ORIGIN -pthread -ldl -o "$out/gpu-host"
strip "$out"/{gpu-host,libreims_vgpu.so,reims-vgpu-compile}
echo "Linux host and helpers: $out"
