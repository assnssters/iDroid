# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the Docker first-install path without firmware or a container."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ENTRYPOINT = Path(__file__).resolve().parents[1] / 'docker/entrypoint.sh'


@unittest.skipUnless(shutil.which('bash'), 'entrypoint requires bash')
class FirstBoot(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.sync = self.data / 'root/private/var/mobile/Library/Preferences/com.apple.pairedsync.plist'
        self.backup = self.data / 'watch-restore.plist'
        (self.data / 'firmware').mkdir()
        (self.data / 'firmware/example.ipsw').touch()
        for name, body in [('fwprep', '''
            test "$1" = install
            mkdir -p "$(dirname "$SYNC")"
            if [[ ! -e "$SYNC" ]]; then echo seed > "$SYNC"; fi
            touch "$IDROID_DATA/root/.system-volume" "$IDROID_DATA/root/private/var/.data-volume"
        '''), ('ikernel', 'echo boot')]:
            path = self.data / name
            path.write_text('#!/bin/bash -e\n' + body)
            path.chmod(0o755)

    def boot(self, model='Watch7,1'):
        env = dict(PATH=str(self.data) + os.pathsep + os.environ['PATH'], SYNC=str(self.sync),
                   IDROID_WEB_PORT='0', IDROID_DATA=str(self.data), IDROID_DEVICE=model)
        script = ENTRYPOINT.read_text().replace('/opt/idroid/guest', '"$IDROID_DATA/guest"')
        result = subprocess.run(['bash', '-c', script], env=env, stdout=subprocess.PIPE,
                                check=True, text=True, timeout=10)
        self.assertEqual(result.stdout.splitlines().count('boot'), 1)

    def test_standalone_watch_sets_aside_only_the_first_seed(self):
        self.boot()
        self.assertFalse(self.sync.exists())
        self.assertEqual(self.backup.read_text(), 'seed\n')
        self.sync.write_text('existing')
        self.boot()
        self.assertEqual(self.sync.read_text(), 'existing')

    def test_existing_preferences_survive_incomplete_install(self):
        self.sync.parent.mkdir(parents=True)
        self.sync.write_text('existing')
        self.boot()
        self.assertEqual(self.sync.read_text(), 'existing')
        self.assertFalse(self.backup.exists())

    def test_phone_keeps_all_preferences(self):
        self.boot('iPhone14,7')
        self.assertTrue(self.sync.exists())
        self.assertFalse(self.backup.exists())
