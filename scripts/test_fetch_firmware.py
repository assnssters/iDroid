# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for docker/fetch-firmware.py's retry handling."""

import importlib.util
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.error
import zipfile
import zlib

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("fetch_firmware", ROOT / "docker/fetch-firmware.py")
fetch_firmware = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(fetch_firmware)


class ShortBodyResponse:
    status = 206

    def __init__(self, request):
        self.headers = {"Content-Range": "bytes 0-15/16"}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size):
        return b""


class FetchFirmwareTest(unittest.TestCase):
    def test_only_apple_tv_uses_a_whole_ota(self):
        for device in ('iPhone14,7', 'iPad14,1', 'MacBookAir10,1', 'Watch7,1', 'HomeAccessory17,1'):
            dev = fetch_firmware.DEVICES[device]
            with self.subTest(device=device), patch.object(fetch_firmware, 'parse_zip_plan') as plan:
                self.assertTrue(dev['url'].endswith('.ipsw'))
                fetch_firmware.download_plan(dev)
                plan.assert_called_once_with(dev['url'], dev['members'], dev['ipsw_size'])
        tv = fetch_firmware.DEVICES['AppleTV14,1']
        ota, = fetch_firmware.download_plan(tv)
        self.assertEqual(ota, dict(basename=Path(tv['url']).name, data=0, method=0, crc=None,
                                   usize=4966055936, csize=4966055936))

    def test_ipsw_metadata_uses_explicit_bounded_ranges(self):
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as z:
            z.writestr('skip', bytes(70000))
            z.writestr('wanted', b'data')
        data = archive.getvalue()
        size = len(data)
        ranges = []

        def serve(request, timeout):
            header = request.get_header('Range')
            self.assertRegex(header, r'^bytes=\d+-\d+$')
            start, end = map(int, header[6:].split('-'))
            ranges.append((start, end))
            response = io.BytesIO(data[start:end+1])
            response.status = 206
            response.headers = {'Content-Range': f'bytes {start}-{end}/{size}'}
            return response

        with patch.object(fetch_firmware.urllib.request, 'urlopen', side_effect=serve):
            member, = fetch_firmware.parse_zip_plan('https://example.invalid/test.ipsw', {'wanted': 4}, size)
        self.assertEqual(ranges[0], (size - 65536, size - 1))
        self.assertEqual(data[member['data']:member['data'] + member['csize']], b'data')

    def test_ipsw_rejects_invalid_ranges_and_changed_archive_without_retry(self):
        url = 'https://example.invalid/test.ipsw'
        with patch.object(fetch_firmware.urllib.request, 'urlopen') as get:
            for start, end in [(-1, 5), (4, 3), (0, 16)]:
                with self.assertRaises(ValueError):
                    fetch_firmware.http_range(url, start, end, 16)
            get.assert_not_called()
            get.return_value = ShortBodyResponse(None)
            with self.assertRaisesRegex(RuntimeError, 'unexpected Content-Range'):
                fetch_firmware.http_range(url, 0, 15, 17)
            get.assert_called_once()
            get.side_effect = urllib.error.HTTPError(url, 416, 'Range Not Satisfiable', {}, None)
            with self.assertRaises(urllib.error.HTTPError):
                fetch_firmware.http_range(url, 0, 15, 16)
            self.assertEqual(get.call_count, 2)

    def test_ipsw_metadata_retries_transient_errors_and_short_reads(self):
        url = 'https://example.invalid/test.ipsw'
        response = io.BytesIO(b'a' * 16)
        response.status = 206
        response.headers = {'Content-Range': 'bytes 0-15/16'}
        replies = [urllib.error.HTTPError(url, 503, 'Unavailable', {}, None), ShortBodyResponse(None), response]
        with patch.object(fetch_firmware.urllib.request, 'urlopen', side_effect=replies), \
                patch.object(fetch_firmware.time, 'sleep') as sleep:
            self.assertEqual(fetch_firmware.http_range(url, 0, 15, 16), b'a' * 16)
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])

    def test_ota_resumes_at_its_file_offset_and_checks_the_header(self):
        url = 'https://example.invalid/tv.aea'
        member, = fetch_firmware.download_plan({'url': url, 'ota_size': 8})
        with tempfile.TemporaryDirectory() as out:
            part, whole = Path(out) / 'tv.aea.part', Path(out) / 'tv.aea'
            part.write_bytes(b'not AEA1')
            with self.assertRaisesRegex(RuntimeError, 'Apple Encrypted Archive'):
                fetch_firmware.fetch_member(url, out, member)
            self.assertFalse(part.exists() or whole.exists())
            part.write_bytes(b'AEA1')
            response = io.BytesIO(b'test')
            response.status = 206
            response.headers = {'Content-Range': 'bytes 4-7/8'}
            with patch.object(fetch_firmware.urllib.request, 'urlopen', return_value=response) as get:
                fetch_firmware.fetch_member(url, out, member)
            self.assertEqual(get.call_args.args[0].get_header('Range'), 'bytes=4-7')
            self.assertEqual(whole.read_bytes(), b'AEA1test')
            self.assertFalse(part.exists())

    @staticmethod
    def deflated_member():
        data = b"test member"
        compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        raw = compressor.compress(data) + compressor.flush()
        member = {"basename": "member.bin", "data": 10, "csize": len(raw), "usize": len(data),
                  "method": 8, "crc": zlib.crc32(data)}
        return member, raw, data

    def test_stored_member_is_published_directly(self):
        data = b"stored"
        member = {"basename": "member.bin", "data": 10, "csize": len(data), "usize": len(data),
                  "method": 0, "crc": zlib.crc32(data)}
        with tempfile.TemporaryDirectory() as out:
            part = Path(out) / "member.bin.part"
            part.write_bytes(data)
            fetch_firmware.fetch_member("https://example.invalid/archive.ipsw", out, member)
            self.assertEqual((Path(out) / "member.bin").read_bytes(), data)
            self.assertFalse(part.exists())

    def test_slow_response_resumes_twice_without_gaps_or_duplicates(self):
        data = b'abcdefghijklm'
        member = dict(basename='member.bin', data=20, csize=len(data), usize=len(data),
                      method=0, crc=zlib.crc32(data))
        ranges = []

        class Trickle(io.BytesIO):
            def read(self, size):
                return super().read(1)

        def serve(request, timeout):
            value = request.get_header('Range')
            ranges.append(value)
            start = int(value.split('=')[1].split('-')[0])
            response = Trickle(data[start - member['data']:])
            response.status = 206
            response.headers = {'Content-Range': f'bytes {start}-32/100'}
            return response

        for minimum, expected in [(1, ['bytes=20-32', 'bytes=23-32', 'bytes=26-32']), (11, ['bytes=20-32'])]:
            ranges.clear()
            with self.subTest(minimum=minimum), tempfile.TemporaryDirectory() as out, \
                    patch.object(fetch_firmware, 'SLOW_RESUME_MIN_BYTES', minimum), \
                    patch.object(fetch_firmware.time, 'monotonic', side_effect=range(0, 150, 5)), \
                    patch.object(fetch_firmware.time, 'sleep', side_effect=AssertionError('unexpected retry')), \
                    patch.object(fetch_firmware.urllib.request, 'urlopen', side_effect=serve):
                fetch_firmware.fetch_member('https://example.invalid/archive.ipsw', out, member)
                self.assertEqual(ranges, expected)
                self.assertEqual((Path(out) / member['basename']).read_bytes(), data)

    def test_failed_publish_preserves_compressed_part_for_restart(self):
        member, raw, data = self.deflated_member()
        url = "https://example.invalid/archive.ipsw"
        with tempfile.TemporaryDirectory() as out, patch.object(fetch_firmware.urllib.request, "urlopen") as get:
            part = Path(out) / "member.bin.part"
            whole = Path(out) / "member.bin"
            part.write_bytes(raw)
            with patch.object(fetch_firmware.os, "replace", side_effect=OSError("publish failed")):
                with self.assertRaisesRegex(OSError, "publish failed"):
                    fetch_firmware.fetch_member(url, out, member)
            self.assertEqual(list(Path(out).iterdir()), [part])
            self.assertEqual(part.read_bytes(), raw)

            with patch.object(fetch_firmware.time, "sleep", side_effect=AssertionError("unexpected retry")):
                fetch_firmware.fetch_member(url, out, member)
            get.assert_not_called()
            self.assertEqual(whole.read_bytes(), data)
            self.assertEqual(list(Path(out).iterdir()), [whole])

    def test_failed_inflate_allows_a_fresh_download_on_restart(self):
        member, raw, data = self.deflated_member()
        url = "https://example.invalid/archive.ipsw"
        with tempfile.TemporaryDirectory() as out:
            whole = Path(out) / member["basename"]
            part = Path(out) / "member.bin.part"
            # A full-length part skips the download. The first block has a reserved type.
            part.write_bytes(b"\x07" * len(raw))
            response = io.BytesIO(raw)
            response.status = 206
            response.headers = {"Content-Range": f"bytes 10-{9 + len(raw)}/100"}
            with patch.object(fetch_firmware.urllib.request, "urlopen", return_value=response) as get:
                with self.assertRaisesRegex(RuntimeError, "member.bin"):
                    fetch_firmware.fetch_member(url, out, member)
                get.assert_not_called()
                self.assertFalse(whole.exists())
                self.assertFalse(part.exists())

                fetch_firmware.fetch_member(url, out, member)
                get.assert_called_once()
                self.assertEqual(get.call_args.args[0].get_header("Range"), f"bytes=10-{9 + len(raw)}")
                self.assertEqual(whole.read_bytes(), data)
                self.assertFalse(part.exists())

    def test_short_body_is_retried_then_fails(self):
        calls = []
        sleeps = []
        original_open = fetch_firmware.urllib.request.urlopen
        original_sleep = fetch_firmware.time.sleep

        def urlopen(request, **kwargs):
            calls.append(request)
            if len(calls) > 30:
                raise KeyboardInterrupt("short body looped without backoff")
            return ShortBodyResponse(request)

        fetch_firmware.urllib.request.urlopen = urlopen
        fetch_firmware.time.sleep = lambda seconds: sleeps.append(seconds)
        try:
            with tempfile.TemporaryDirectory() as out:
                member = {"basename": "member.bin", "data": 0, "csize": 16, "usize": 16, "method": 0, "crc": 0}
                with self.assertRaises(RuntimeError):
                    fetch_firmware.fetch_member("https://example.invalid/archive.ipsw", out, member)
                if len(calls) != 11 or not sleeps:
                    self.fail(f"calls={len(calls)} sleeps={sleeps}")
        finally:
            fetch_firmware.urllib.request.urlopen = original_open
            fetch_firmware.time.sleep = original_sleep


if __name__ == "__main__":
    unittest.main()
