# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the Docker iOS assistant's handoff to the guest installer."""

from contextlib import ExitStack
import os
from pathlib import Path
import plistlib
import runpy
import shutil
import struct
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parent.parent
KEY = 'install-12345678-1234-5678-1234-567812345678'


@unittest.skipUnless(os.name == 'posix', 'uses the Linux container filesystem interface')
class Assistant(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        for script in ['docker/guest-share.py', 'scripts/ipa-preflight.py']:
            shutil.copy(ROOT / script, self.root)
        self.worker = runpy.run_path(str(self.root / 'guest-share.py'))
        dirs = [self.root / part for part in ['share', 'jobs', 'inbox']]
        self.fds = []
        for path in dirs:
            path.mkdir()
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
            stack.callback(os.close, fd)
            self.fds.append(fd)
        self.request, self.job, self.inbox = [path / KEY for path in dirs]
        self.request.mkdir()

    def install(self):
        self.worker['install'](self.root, *self.fds, KEY)
        self.assertFalse(self.request.exists())
        return self.job.read_text().split('\n')[2]

    def test_accepts_confirmed_request_only(self):
        match = self.worker['REQUEST'].fullmatch
        self.assertTrue(match(KEY))
        for name in (KEY + '.part', KEY[8:] + '.part', 'install-', 'install-example', KEY + '/x'):
            self.assertIsNone(match(name))

    def test_publishes_valid_payload_and_signals_daemon(self):
        fifo = self.inbox.parent / '.wake'
        os.mkfifo(fifo)
        reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
        self.addCleanup(os.close, reader)
        executable = struct.pack('<8I', 0xFEEDFACF, 0x0100000C, 0, 2, 0, 0, 0, 0)
        info = plistlib.dumps({'CFBundleExecutable': 'Example', 'CFBundleIdentifier': 'dev.idroid.example'})
        with zipfile.ZipFile(self.request / 'Example.TIPA', 'w') as ipa:
            ipa.writestr('Payload/Example.app/Info.plist', info)
            ipa.writestr('Payload/Example.app/Example', executable)
        self.assertEqual(self.install(), 'waiting')
        self.assertEqual((self.inbox / 'Payload/Example.app/Example').read_bytes(), executable)
        self.assertEqual(os.read(reader, 1), b'1')

    def test_invalid_archive_reports_error_without_publishing(self):
        (self.request / 'bad.ipa').write_bytes(b'incomplete')
        self.assertEqual(self.install(), 'unpack_failed')
        self.assertFalse(self.inbox.exists())
        self.assertTrue(self.job.read_text().split('\n')[3])

    def test_does_not_follow_a_link_in_place_of_a_package(self):
        original = self.root / 'original.ipa'
        original.write_bytes(b'unchanged')
        (self.request / 'Example.ipa').symlink_to(original)
        self.assertEqual(self.install(), 'unpack_failed')
        self.assertFalse(self.inbox.exists())
        self.assertEqual(original.read_bytes(), b'unchanged')
