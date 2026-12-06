"""Resolve-style .cube files (input-range lines, 1D tables, 1D + 3D) must come out as an ffmpeg chain that applies them correctly."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from proxymity import luts

FFMPEG = shutil.which('ffmpeg') or '/opt/homebrew/bin/ffmpeg'


def _apply(chain: str, pixels: bytes, w: int) -> bytes:
    out = subprocess.run([FFMPEG, '-nostdin', '-v', 'error', '-f', 'rawvideo', '-pixel_format', 'rgb24', '-video_size', f'{w}x1',
                          '-i', 'pipe:0', '-vf', chain, '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1'],
                         input=pixels, capture_output=True, check=True)
    return out.stdout


@unittest.skipUnless(Path(FFMPEG).exists(), 'ffmpeg not installed')
class PrepareTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='lutprep-test-'))

    def _cube(self, name: str, text: str) -> Path:
        p = self.dir / name
        p.write_text(text)
        return p

    def test_3d_with_input_range_line_is_readable_and_inverts(self):
        rows = '\n'.join(f'{1 - r / 1:.1f} {1 - g / 1:.1f} {1 - b / 1:.1f}' for b in (0, 1) for g in (0, 1) for r in (0, 1))
        p = self._cube('invert.cube', f'# test\nLUT_3D_SIZE 2\nLUT_3D_INPUT_RANGE 0.0 1.0\n{rows}\n')
        out = _apply(luts.ffmpeg_filter(p), bytes([0, 0, 0, 255, 255, 255, 255, 0, 0]), 3)
        self.assertEqual(list(out), [255, 255, 255, 0, 0, 0, 0, 255, 255])

    def test_1d_table_uses_lut1d(self):
        p = self._cube('oneD.cube', 'LUT_1D_SIZE 2\nLUT_1D_INPUT_RANGE 0.0 1.0\n1 1 1\n0 0 0\n')
        chain = luts.ffmpeg_filter(p)
        self.assertTrue(chain.startswith('lut1d='))
        out = _apply(chain, bytes([0, 0, 0, 255, 255, 255]), 2)
        self.assertEqual(list(out), [255, 255, 255, 0, 0, 0])

    def test_1d_with_negative_domain_min_starts_at_zero(self):
        # table spans -1..1 and is the identity over that span, so input 0 must give 0.5 (ffmpeg alone would give 0)
        p = self._cube('range.cube', 'LUT_1D_SIZE 3\nLUT_1D_INPUT_RANGE -1.0 1.0\n0 0 0\n0.5 0.5 0.5\n1 1 1\n')
        out = _apply(luts.ffmpeg_filter(p), bytes([0, 0, 0, 255, 255, 255]), 2)
        self.assertAlmostEqual(out[0], 128, delta=2)
        self.assertEqual(out[3], 255)

    def test_plain_3d_cube_is_used_in_place(self):
        rows = '\n'.join(f'{r} {g} {b}' for b in (0, 1) for g in (0, 1) for r in (0, 1))
        p = self._cube('plain.cube', f'LUT_3D_SIZE 2\n{rows}\n')
        self.assertIn(str(p).replace(':', '\\:'), luts.ffmpeg_filter(p))

    def test_malformed_table_is_refused(self):
        p = self._cube('bad.cube', 'LUT_3D_SIZE 2\n0 0 0\n')
        with self.assertRaises(luts.StageError):
            luts.ffmpeg_filter(p)


if __name__ == '__main__':
    unittest.main()
