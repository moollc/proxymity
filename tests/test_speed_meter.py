import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'native'))
from speed_meter import SpeedMeter


class SpeedMeterTests(unittest.TestCase):
    def feed(self, m, key, phase, fps, seconds, start_frame=1, n=1000, t0=0.0, step=0.5):
        out, t = '', t0
        while t <= t0 + seconds:
            out = m.update(key, phase, start_frame + int((t - t0) * fps), n, t)
            t += step
        return out

    def test_steady_speed_is_reported_after_two_seconds_not_before(self):
        m = SpeedMeter()
        self.assertEqual(m.update('r', 'encoding', 10, 1000, 0.0), '')
        self.assertEqual(m.update('r', 'encoding', 25, 1000, 0.5), '')              # under 2 s of data: say nothing
        self.assertEqual(self.feed(SpeedMeter(), 'r', 'encoding', 30, 6), '30 fps')

    def test_decoding_also_says_how_long_the_clip_has_left(self):
        t = self.feed(SpeedMeter(), 'r', 'decoding', 36, 5, n=6564)
        self.assertTrue(t.startswith('36 fps · ') and t.endswith('s left'), t)
        mins = int(t.split('·')[1].split('m')[0]); self.assertIn(mins, (2, 3))   # (6564-181)/36 = 177 s

    def test_encoding_shows_speed_only_the_batch_eta_stays_with_the_app(self):
        self.assertNotIn('left', self.feed(SpeedMeter(), 'r', 'encoding', 30, 6))

    def test_slow_speed_has_one_decimal(self):
        self.assertEqual(self.feed(SpeedMeter(), 'r', 'encoding', 4, 6), '4.0 fps')

    def test_a_new_clip_or_phase_starts_over(self):
        m = SpeedMeter(); self.feed(m, ('r', 1), 'encoding', 30, 6)
        self.assertEqual(m.update(('r', 2), 'encoding', 5, 1000, 7.0), '')          # no stale speed for the next clip
        self.assertEqual(m.update(('r', 2), 'decoding', 5, 1000, 7.5), '')

    def test_nothing_when_not_running_paused_or_stuck(self):
        m = SpeedMeter(); self.feed(m, 'r', 'encoding', 30, 6)
        self.assertEqual(m.update('r', 'encoding', 200, 1000, 9.0, active=False), '')   # paused / not busy
        self.assertEqual(m.update('r', 'hashing_sources', 1, 1, 9.5), '')
        m2 = SpeedMeter(); self.assertEqual(self.feed(m2, 'r', 'encoding', 0, 6), '')   # frame not moving
        self.assertEqual(m2.update('r', 'encoding', 0, 0, 20.0), '')


if __name__ == '__main__':
    unittest.main()
