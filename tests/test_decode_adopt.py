import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from proxymity import resolve_decode as rd


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'needs ffmpeg')
class AdoptEarlierDecode(unittest.TestCase):
    def make(self, path: Path, frames=5, size='320x180'):
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'testsrc2=size={size}:rate=24:duration={frames / 24}',
                        '-frames:v', str(frames), '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(path)], check=True)

    def layout(self, root: Path):
        old = root / 'runs' / 'production' / 'old-run' / 'resolve-decode' / 'clipid' / 'a2' / 'X_001.mov'
        new_clip = root / 'runs' / 'production' / 'new-run' / 'resolve-decode' / 'clipid'
        return old, new_clip, new_clip / 'a2' / 'X_001.mov'

    def test_matching_earlier_decode_is_linked_into_the_new_run(self):
        with tempfile.TemporaryDirectory() as d:
            old, new_clip, final = self.layout(Path(d))
            self.make(old)
            self.assertTrue(rd._adopt_earlier_decode(new_clip, 'X_001', final, 5, 320, 180))
            self.assertTrue(final.exists())
            self.assertEqual(final.stat().st_ino, old.stat().st_ino)   # linked, no copy, no extra disk

    def test_wrong_size_or_frame_count_is_never_adopted(self):
        with tempfile.TemporaryDirectory() as d:
            old, new_clip, final = self.layout(Path(d))
            self.make(old)
            self.assertFalse(rd._adopt_earlier_decode(new_clip, 'X_001', final, 5, 640, 360))   # other output size
            self.assertFalse(rd._adopt_earlier_decode(new_clip, 'X_001', final, 9, 320, 180))   # other length
            self.assertFalse(final.exists())

    def test_nothing_to_adopt_is_fine(self):
        with tempfile.TemporaryDirectory() as d:
            _old, new_clip, final = self.layout(Path(d))
            self.assertFalse(rd._adopt_earlier_decode(new_clip, 'X_001', final, 5, 320, 180))


if __name__ == '__main__':
    unittest.main()
