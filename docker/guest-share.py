#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Handle files confirmed in the iOS iDroid app, using the existing IPA preflight."""

import os
from pathlib import Path
import re
import resource
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import zipfile


REQUEST = re.compile(r"install-[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")


def unpack(request, stage):
    # Run the archive reader in a separate process. Only request directories
    # renamed out of the guest root are inspected; never follow guest links.
    resource.setrlimit(resource.RLIMIT_AS, (512 << 20, 512 << 20))
    if not stat.S_ISDIR(request.lstat().st_mode):
        return 1
    package, = request.iterdir()
    if package.suffix.lower() not in ('.ipa', '.tipa') or not stat.S_ISREG(package.lstat().st_mode):
        return 1
    preflight = runpy.run_path(str(Path(__file__).with_name('ipa-preflight.py')))['preflight']
    with zipfile.ZipFile(package) as archive:
        size = sum(entry.file_size for entry in archive.infolist())
        if len(archive.infolist()) > 100000 or size > min(4 << 30, shutil.disk_usage(stage).free - (1 << 30)):
            return 5
        preflight(archive, str(stage))
    return 0


def wake(inbox):
    # If the daemon hasn't started yet it will scan the inbox at launch.
    try:
        fd = os.open('.wake', os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=inbox)
        try:
            if stat.S_ISFIFO(os.fstat(fd).st_mode):
                os.write(fd, b'1')
        finally:
            os.close(fd)
    except OSError:
        pass


def install(data, shares, jobs, inbox, key):
    # guest/share/main.m finds the job by UUID suffix, then follows the
    # receipt written by idroid-installd in iDroidInbox/.results.
    with tempfile.TemporaryDirectory(dir=data) as tmp:
        request = Path(tmp) / 'request'
        stage = Path(tmp) / 'stage'
        record = Path(tmp) / 'record'

        def save(state, message=''):
            record.write_text(f'IPA\n0\n{state}\n{message}', encoding='utf-8')
            os.replace(record, key, dst_dir_fd=jobs)

        os.rename(key, request, src_dir_fd=shares)
        save('unpacking')
        try:
            stage.mkdir()
            result = subprocess.run([sys.executable, '-I', __file__, '--unpack', request, stage],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
            if result.returncode:
                reasons = {2: 'Use an unencrypted build from the developer.', 4: 'An arm64 build is required.',
                           5: 'Package too large or insufficient disk space.'}
                save('unpack_failed', reasons.get(result.returncode, 'Could not unpack this IPA or TIPA.'))
                return
            save('waiting')
            os.rename(stage, key, dst_dir_fd=inbox)
        except (OSError, subprocess.TimeoutExpired):
            save('unpack_failed', 'Could not prepare the installation.')
            return
        wake(inbox)


def watch(data):
    var = data / 'root/private/var'
    media = var / 'mobile/Media'
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    shares = os.open(media / 'iDroidShare', flags)
    inbox = os.open(media / 'iDroidInbox', flags)
    jobs = os.open(var / 'idroid/install-jobs', flags)
    while True:
        for key in os.listdir(shares):
            # A preview is still cancellable until iOS renames it to install-UUID.
            if REQUEST.fullmatch(key):
                try:
                    install(data, shares, jobs, inbox, key)
                except OSError as error:
                    print(f'[idroid] Cannot process shared file: {error.strerror}', file=sys.stderr)
        time.sleep(1)


if __name__ == '__main__':
    if sys.argv[1] == '--unpack':
        sys.exit(unpack(Path(sys.argv[2]), Path(sys.argv[3])))
    watch(Path(sys.argv[1]))
