"""Sound monitor (native/audio_levels.py): linked-recording table, sync-offset alignment, chunk slicing."""
import sys
import unittest
from fractions import Fraction
from pathlib import Path

NATIVE = Path(__file__).resolve().parents[1] / 'native'
sys.path.insert(0, str(NATIVE))
sys.path.insert(0, str(NATIVE.parent))
try:
    import numpy as np
    import audio_levels as al
except Exception:   # numpy lives in the Resolve venv only
    np = None


@unittest.skipIf(np is None, 'numpy not available')
class MonitorTests(unittest.TestCase):
    def test_source_table_numbers_linked_channels_after_camera(self):
        t = al.source_table({'embedded_audio_channels': 4, 'linked_audio': {'2': {'path': '/b.wav', 'channels': 1, 'offset': 5}, '1': {'path': '/a.wav', 'channels': 2, 'offset': -48000}}})
        self.assertEqual([t[i]['kind'] for i in range(1, 8)], ['camera'] * 4 + ['linked'] * 3)
        self.assertEqual((t[5]['path'], t[5]['ch'], t[5]['offset']), ('/a.wav', 1, -48000))
        self.assertEqual((t[6]['path'], t[6]['ch']), ('/a.wav', 2))
        self.assertEqual((t[7]['path'], t[7]['ch'], t[7]['offset']), ('/b.wav', 1, 5))

    def test_shift_follows_encoder_direction(self):
        # Resolve's linked offset: the recording is read at clip time + offset (positive = recorder started before the clip).
        # 0.5 s at 48 kHz = 8000 samples at 16 kHz, so the recording is advanced: shift -8000.
        self.assertEqual(al.MonitorService.shift_samples(24000, 48000), -8000)
        self.assertEqual(al.MonitorService.shift_samples(-24000, 48000), 8000)
        data = np.arange(1, 33, dtype=np.int16).reshape(-1, 1)
        out = al.MonitorService.aligned(data, 1, 8, 40, 0, 40)
        self.assertEqual(list(out[:8]), [0] * 8)          # before the recording starts: silence
        self.assertEqual(list(out[8:12]), [1, 2, 3, 4])   # then its first samples, delayed by the shift
        self.assertEqual(len(out), 40)

    def test_negative_shift_starts_inside_the_recording(self):
        data = np.arange(1, 33, dtype=np.int16).reshape(-1, 1)
        out = al.MonitorService.aligned(data, 1, -4, 20, 0, 20)
        self.assertEqual(list(out[:3]), [5, 6, 7])

    def test_chunk_slice_and_end(self):
        data = np.ones((100, 2), dtype=np.int16)
        self.assertEqual(len(al.MonitorService.aligned(data, 2, 0, 100, 50, 200)), 50)   # clipped to the clip length
        self.assertEqual(len(al.MonitorService.aligned(data, 3, 0, 100, 0, 10)), 10)     # missing channel -> silence, same length
        self.assertEqual(int(al.MonitorService.aligned(data, 3, 0, 100, 0, 10).max()), 0)

    def test_out_samples_rounds_up_whole_frames(self):
        self.assertEqual(al.MonitorService.out_samples(144, Fraction(24)), 96000)
        self.assertEqual(al.MonitorService.out_samples(1, Fraction(24000, 1001)), 668)

    def test_decimation_keeps_level(self):
        t = np.arange(48000)
        x = (np.sin(2 * np.pi * 400 * t / 48000) * 8388607 * 0.5).astype(np.int32).reshape(-1, 1)
        y = al._to_mon_int16(x, 48000, float(1 << 23))
        self.assertEqual(y.shape, (16000, 1))
        self.assertGreater(int(np.abs(y).max()), 14000)    # about 0.5 of full scale, slightly reduced by the box filter


if __name__ == '__main__':
    unittest.main()
