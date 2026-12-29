# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the Docker IPA handoff without firmware or a running guest."""

import os
from pathlib import Path
import plistlib
import runpy
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile


ROOT = Path(__file__).resolve().parents[2]
KEY = 'install-12345678-1234-1234-1234-123456789abc'


class GuestShare(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name)
        service = self.data / 'service'
        service.mkdir()
        self.worker = service / 'guest-share.py'
        shutil.copyfile(ROOT / 'docker/guest-share.py', self.worker)
        shutil.copyfile(ROOT / 'scripts/ipa-preflight.py', service / 'ipa-preflight.py')
        self.module = runpy.run_path(str(self.worker))
        var = self.data / 'root/private/var'
        self.shares = var / 'mobile/Media/iDroidShare'
        self.inbox = var / 'mobile/Media/iDroidInbox'
        self.jobs = var / 'idroid/install-jobs'
        self.fds = []
        for directory in (self.shares, self.jobs, self.inbox):
            directory.mkdir(parents=True)
            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            self.fds.append(fd)
            self.addCleanup(os.close, fd)

    def package(self, directory, name='Example.ipa', *, cryptid=0, cpu=0x0100000C):
        directory.mkdir()
        # mach_header_64 / encryption_info_command_64 from mach-o/loader.h.
        header = struct.pack('<8I', 0xFEEDFACF, cpu, 0, 2, 1, 24, 0, 0)
        command = struct.pack('<6I', 0x2C, 24, 0, 0, cryptid, 0)
        with zipfile.ZipFile(directory / name, 'w') as archive:
            info = dict(CFBundleIdentifier='dev.idroid.example', CFBundleExecutable='Example')
            archive.writestr('Payload/Example.app/Info.plist', plistlib.dumps(info))
            archive.writestr('Payload/Example.app/Example', header + command)

    def install(self):
        shares, jobs, inbox = self.fds
        self.module['install'](self.data, shares, jobs, inbox, KEY)
        return (self.jobs / KEY).read_text().splitlines()

    def test_confirmed_ipa_and_tipa(self):
        for name in ('Example.ipa', 'Example.TIPA'):
            with self.subTest(name=name):
                self.package(self.shares / KEY, name)
                self.assertEqual(self.install(), ['IPA', '0', 'waiting'])
                staged = self.inbox / KEY
                self.assertTrue((staged / 'Payload/Example.app/Example').is_file())
                self.assertFalse((self.shares / KEY).exists())
                shutil.rmtree(staged)

    def test_rejects_encrypted_or_wrong_architecture(self):
        for options, message in [({'cryptid': 1}, 'Use an unencrypted build from the developer.'),
                                 ({'cpu': 12}, 'An arm64 build is required.')]:
            with self.subTest(options=options):
                self.package(self.shares / KEY, **options)
                self.assertEqual(self.install(), ['IPA', '0', 'unpack_failed', message])
                self.assertFalse((self.inbox / KEY).exists())

    def test_rejects_bad_zip_and_wrong_extension(self):
        for name in ('Broken.ipa', 'Example.zip'):
            with self.subTest(name=name):
                request = self.shares / KEY
                request.mkdir()
                (request / name).write_bytes(b'not an IPA')
                self.assertEqual(self.install()[2:], ['unpack_failed', 'Could not unpack this IPA or TIPA.'])
                self.assertFalse((self.inbox / KEY).exists())

    def test_never_follows_request_symlink(self):
        outside = self.data / 'outside'
        self.package(outside)
        (self.shares / KEY).symlink_to(outside, target_is_directory=True)
        self.assertEqual(self.install()[2], 'unpack_failed')
        self.assertTrue((outside / 'Example.ipa').is_file())
        self.assertFalse((self.inbox / KEY).exists())

    def test_never_follows_package_symlink(self):
        outside = self.data / 'outside'
        self.package(outside)
        request = self.shares / KEY
        request.mkdir()
        (request / 'Example.ipa').symlink_to(outside / 'Example.ipa')
        self.assertEqual(self.install()[2], 'unpack_failed')
        self.assertFalse((self.inbox / KEY).exists())

    def test_preview_requires_explicit_confirmation(self):
        self.package(self.shares / (KEY.removeprefix('install-') + '.part'))
        for name in ('install-not-a-uuid', KEY + '-extra', 'other-file'):
            (self.shares / name).mkdir()
        (self.shares / KEY).mkdir()
        with mock.patch('time.sleep', side_effect=InterruptedError), \
                mock.patch.dict(self.module['watch'].__globals__, install=mock.Mock()) as namespace:
            with self.assertRaises(InterruptedError):
                self.module['watch'](self.data)
            namespace['install'].assert_called_once()
            self.assertEqual(namespace['install'].call_args.args[-1], KEY)
            # watch opens its own three directory handles for its lifetime.
            for fd in namespace['install'].call_args.args[1:4]:
                os.close(fd)
        self.assertEqual(list(self.inbox.iterdir()), [])

    def test_worker_timeout_reports_failure(self):
        self.package(self.shares / KEY)
        with mock.patch('subprocess.run', side_effect=subprocess.TimeoutExpired('unpack', 120)):
            self.assertEqual(self.install()[2:], ['unpack_failed', 'Could not prepare the installation.'])
        self.assertFalse((self.inbox / KEY).exists())

    def test_wake_without_daemon_does_not_block(self):
        os.mkfifo(self.inbox / '.wake')
        self.package(self.shares / KEY)
        self.assertEqual(self.install()[2], 'waiting')

    def test_wake_only_writes_to_fifo(self):
        marker = self.inbox / '.wake'
        marker.write_bytes(b'keep')
        self.module['wake'](self.fds[2])
        self.assertEqual(marker.read_bytes(), b'keep')
        marker.unlink()
        marker.symlink_to(self.data / 'outside')
        self.module['wake'](self.fds[2])
        self.assertFalse((self.data / 'outside').exists())

    def test_unpack_failure_leaves_no_payload(self):
        request, stage = self.data / 'request', self.data / 'stage'
        self.package(request, cryptid=1)
        stage.mkdir()
        result = subprocess.run([sys.executable, '-I', str(self.worker), '--unpack', request, stage],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertFalse((stage / 'Payload').exists())


if __name__ == '__main__':
    unittest.main()
