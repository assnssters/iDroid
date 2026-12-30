#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Build a separate Linux helper for the Docker Sileo tree. Leave the normal
# fwprep (including Android's unified daemon and Irisin support) untouched.
set -euo pipefail
cd "$(dirname "$0")/.."
legacy=df9f5722b460d08635acc0d4458911d15738fd2f
out="$PWD/build/fwprep-sileo"
mkdir -p "$out"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
# Only tracked files belong in the corresponding source archive.
git -C tools/fwprep ls-files -z | tar -C tools/fwprep --null -T - -cf - | tar -C "$work" -xf -
# The standalone installer needs Sileo's verified inputs, the package jobs in
# launchd's cache and the daemon list consumed by ikernel without SystemHook.
for name in sileo pkgjobs; do
  git show "$legacy:tools/fwprep/$name.go" > "$work/$name.go"
  git show "$legacy:tools/fwprep/${name}_test.go" > "$work/${name}_test.go"
done
rm "$work/bootstrap.go" "$work/bootstrap_test.go"
sed -i -e 's/"bootstrap"/"sileo"/' -e 's/bootstrapCmd(/sileoCmd(/' \
       -e 's/fwprep bootstrap /fwprep sileo /g' "$work/main.go"
cd "$work"
CGO_ENABLED=1 GOOS=linux GOARCH=arm64 ./with-apfs.sh build -buildvcs=false -trimpath -ldflags='-s -w' -o "$out/fwprep-sileo" .
tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -czf "$out/source.tar.gz" .
echo "ARM64 package helper and source: $out"
