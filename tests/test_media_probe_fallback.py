import unittest
from unittest.mock import patch
import media_probe


class MP4FallbackTests(unittest.TestCase):
    def test_magic_and_extension_share_same_tail_fallback(self):
        tail = b'x' * 64
        for head, name in ((b'1234ftyp' + b'0' * 8, 'unknown'), (b'unknown header!!', 'clip.mp4')):
            with self.subTest(name=name), patch.object(media_probe, 'parse_mp4', return_value=(0, 0, None)) as parser, \
                 patch.object(media_probe, 'parse_mp4_tail', return_value=(1920, 1080, 120)) as fallback:
                self.assertEqual(media_probe.probe_bytes(head, tail, name), {'w': 1920, 'h': 1080, 'duration': 120})
                parser.assert_called_once_with(head)
                fallback.assert_called_once_with(tail)

    def test_head_success_skips_tail_and_existing_duration_is_preserved(self):
        head, tail = b'1234ftyp' + b'0' * 8, b'x' * 64
        with patch.object(media_probe, 'parse_mp4', return_value=(1280, 720, 80)), \
             patch.object(media_probe, 'parse_mp4_tail') as fallback:
            self.assertEqual(media_probe.probe_bytes(head, tail), {'w': 1280, 'h': 720, 'duration': 80})
            fallback.assert_not_called()
        with patch.object(media_probe, 'parse_mp4', return_value=(0, 0, 80)), \
             patch.object(media_probe, 'parse_mp4_tail', return_value=(1920, 1080, 120)):
            self.assertEqual(media_probe.probe_bytes(head, tail), {'w': 1920, 'h': 1080, 'duration': 80})

    def test_short_tail_is_not_parsed_and_errors_remain_fail_soft(self):
        head = b'1234ftyp' + b'0' * 8
        with patch.object(media_probe, 'parse_mp4', return_value=(0, 0, None)), \
             patch.object(media_probe, 'parse_mp4_tail') as fallback:
            self.assertEqual(media_probe.probe_bytes(head, b'x' * 63), {})
            fallback.assert_not_called()
        with patch.object(media_probe, 'parse_mp4', side_effect=ValueError('broken')):
            self.assertEqual(media_probe.probe_bytes(head, b'x' * 64), {})


class MP4TailRangeTests(unittest.IsolatedAsyncioTestCase):
    async def test_probe_reads_final_partial_megabyte_containing_moov(self):
        def box(kind, payload):
            return (len(payload) + 8).to_bytes(4, 'big') + kind + payload

        tkhd = bytearray(84)
        tkhd[76:80] = (1920 * 65536).to_bytes(4, 'big')
        tkhd[80:84] = (1080 * 65536).to_bytes(4, 'big')
        hdlr = bytearray(12)
        hdlr[8:12] = b'vide'
        moov = box(b'moov', box(b'trak', box(b'tkhd', tkhd) + box(b'mdia', box(b'hdlr', hdlr))))
        ftyp = box(b'ftyp', b'isom' + b'\0' * 4)
        total_size = 8 * 1024 * 1024 + 512
        mdat_size = total_size - len(ftyp) - len(moov)
        payload = ftyp + mdat_size.to_bytes(4, 'big') + b'mdat' + bytes(mdat_size - 8) + moov
        calls = []

        async def fetch(client, ref, file_size, offset_mb, chunks_mb):
            calls.append((offset_mb, chunks_mb))
            start = offset_mb * 1024 * 1024
            return payload[start:start + chunks_mb * 1024 * 1024]

        with patch.object(media_probe, 'fetch_file_range', side_effect=fetch), \
             patch.object(media_probe, 'ffprobe_head', return_value={}):
            result = await media_probe.probe_telegram_file(object(), 'file', len(payload), 'movie mp4')
        self.assertEqual(result, {'w': 1920, 'h': 1080})
        self.assertEqual(calls, [(0, 2), (5, 4)])

    async def test_probe_retries_tail_when_file_is_only_slightly_larger_than_head(self):
        size = 2 * 1024 * 1024 + 100
        head = b'1234ftyp' + b'0' * 8
        async def fetch(client, ref, file_size, offset_mb, chunks_mb):
            return head if chunks_mb == 2 else b'tail'
        with patch.object(media_probe, 'fetch_file_range', side_effect=fetch) as fetcher, \
             patch.object(media_probe, 'probe_bytes', side_effect=[{}, {'w': 1280, 'h': 720}]):
            result = await media_probe.probe_telegram_file(object(), 'file', size, 'movie.mp4')
        self.assertEqual(result, {'w': 1280, 'h': 720})
        self.assertEqual(fetcher.await_args_list[1].args[3:], (0, 4))
