import struct
import tempfile
import unittest
from pathlib import Path

from proxymity import r3d_audio
from proxymity.common import StageError
from proxymity.production import make_production_specs


def fake_r3d(path: Path, channels: int, rate: int = 48000):
    """Smallest R3D the audio reader accepts: RED2 header, one half-second audio block."""
    words = channels * (rate // 2)
    size = 128 + words * 4
    block = bytearray(size)
    block[0:4] = struct.pack('>I', size)
    block[4:8] = b'RDA\x01'
    block[88:92] = struct.pack('>I', rate)
    block[92] = 0x18
    block[96:100] = struct.pack('>I', words)
    head = bytearray(4096)
    head[4:8] = b'RED2'
    path.write_bytes(bytes(head) + bytes(block) + bytes((-size) % 4096))


class ChannelCountFromFile(unittest.TestCase):
    def test_channel_count_is_exact_for_1_4_and_8(self):
        with tempfile.TemporaryDirectory() as d:
            for n in (1, 2, 4, 8):
                p = Path(d) / f'c{n}_001.R3D'
                fake_r3d(p, n)
                pr = r3d_audio.probe(str(p))
                self.assertTrue(pr['ok'])
                self.assertEqual(pr['channels'], n)


class OneBadClipDoesNotSinkTheBatch(unittest.TestCase):
    def snap(self):
        return {'project_id': 'p', 'clips': [{'clip_id': f'c{i}', 'name': f'n{i}.mov', 'path': f'/nowhere/n{i}.mov'} for i in range(3)]}

    def test_without_a_skip_list_the_first_problem_still_raises(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(Exception):  # noqa: B017 (the run must stop on the first bad clip; which exception type is not the point)
                make_production_specs(self.snap(), d, str(Path(d) / 'runs'), {'24p': 1, '60p': 1})

    def test_with_a_skip_list_every_problem_clip_is_listed_and_a_run_with_no_clips_says_so(self):
        from unittest import mock
        import proxymity.production as prod
        def bad(item, **kw):
            raise StageError(f"{item['display_name']}: audio count unreadable")
        with tempfile.TemporaryDirectory() as d, mock.patch.object(prod, 'inventory_one', bad):
            skipped = []
            with self.assertRaises(StageError) as cm:
                make_production_specs(self.snap(), d, str(Path(d) / 'runs'), {'24p': 1, '60p': 1}, skipped=skipped)
            self.assertIn('No clip could be made', str(cm.exception))
            self.assertEqual([s['name'] for s in skipped], ['n0.mov', 'n1.mov', 'n2.mov'])   # all three tried, none aborted the loop
            with self.assertRaises(StageError) as cm2:   # without a list the first problem raises at once, as before
                make_production_specs(self.snap(), d, str(Path(d) / 'runs'), {'24p': 1, '60p': 1})
            self.assertIn('n0.mov', str(cm2.exception))


if __name__ == '__main__':
    unittest.main()
