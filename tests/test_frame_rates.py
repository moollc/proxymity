"""Frame rates 23.976/24/25/29.97/30/50/59.94/60, clips without timecode, and the burn-in timecode maths at each rate."""
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

NATIVE = Path(__file__).resolve().parents[1] / 'native'
sys.path.insert(0, str(NATIVE))
sys.path.insert(0, str(NATIVE.parent))
from proxymity import burnin
from proxymity.common import GENERATED_TC, RATES_TEXT, SUPPORTED_RATES, rate_bucket
import clip_support


def reference_label(start, n, nominal, drop):
    """An independent, textbook SMPTE conversion (not the code under test): start label + n frames -> label."""
    sep = ';' if drop else ':'
    hh, mm, ss, ff = [int(x) for x in start.replace(';', ':').split(':')]
    if drop:
        dropped = 2 if nominal == 30 else 4
        tm = hh * 60 + mm
        frame = (hh * 3600 + mm * 60 + ss) * nominal + ff - dropped * (tm - tm // 10) + n
        per10 = nominal * 600 - dropped * 9
        per_min = nominal * 60 - dropped
        d, m = divmod(frame, per10)
        frame += dropped * 9 * d + (dropped * ((m - dropped) // per_min) if m > dropped else 0)
    else:
        frame = (hh * 3600 + mm * 60 + ss) * nominal + ff + n
    ff, ss, mm, hh = frame % nominal, (frame // nominal) % 60, (frame // (nominal * 60)) % 60, (frame // (nominal * 3600)) % 24
    return f'{hh:02d}:{mm:02d}:{ss:02d}{sep}{ff:02d}'


class RateRules(unittest.TestCase):
    def test_supported_list_and_text(self):
        self.assertEqual(sorted(float(r) for r in SUPPORTED_RATES), sorted([24, 23.976023976023978, 25, 30, 29.97002997002997, 50, 60, 59.94005994005994]))
        for word in ('25', '29.97', '30', '50'):
            self.assertIn(word, RATES_TEXT)

    def test_bitrate_bucket(self):
        for r in (Fraction(24), Fraction(24000, 1001), Fraction(25), Fraction(30), Fraction(30000, 1001)):
            self.assertEqual(rate_bucket(r), '24p', r)
        for r in (Fraction(50), Fraction(60), Fraction(60000, 1001)):
            self.assertEqual(rate_bucket(r), '60p', r)
        for r in (Fraction(48), Fraction(120), Fraction(15), 'junk', None):
            self.assertIsNone(rate_bucket(r), r)

    def test_non_drop_burnin_at_every_rate(self):
        for rate, nominal in ((Fraction(24), 24), (Fraction(24000, 1001), 24), (Fraction(25), 25), (Fraction(30), 30), (Fraction(50), 50), (Fraction(60), 60)):
            for start in ('00:00:00:00', '01:00:00:00', '23:59:59:%02d' % (nominal - 1)):
                for n in (0, 1, nominal - 1, nominal, nominal * 61, nominal * 3600 + 7):
                    self.assertEqual(burnin._frame_tc(start, rate, n, False), reference_label(start, n, nominal, False), (rate, start, n))

    def test_drop_frame_burnin_matches_an_independent_reference(self):
        for rate, nominal in ((Fraction(30000, 1001), 30), (Fraction(60000, 1001), 60)):
            for start in ('00:00:00;02' if nominal == 30 else '00:00:00;04', '01:00:59;%02d' % (nominal - 2), '01:09:59;%02d' % (nominal - 1), '10:59:59;00'):
                for n in range(0, nominal * 60 * 12, 7):
                    self.assertEqual(burnin._frame_tc(start, rate, n, True), reference_label(start, n, nominal, True), (rate, start, n))

    def test_drop_frame_skips_the_right_labels(self):
        # 29.97: after 01:00:59;29 comes 01:01:00;02 (labels ;00 and ;01 are skipped), but 01:09:59;29 -> 01:10:00;00
        self.assertEqual(burnin._frame_tc('01:00:59;29', Fraction(30000, 1001), 1, True), '01:01:00;02')
        self.assertEqual(burnin._frame_tc('01:09:59;29', Fraction(30000, 1001), 1, True), '01:10:00;00')

    def test_drop_frame_is_refused_for_rates_that_cannot_drop(self):
        with self.assertRaises(ValueError):
            burnin._frame_tc('01:00:59;24', Fraction(25), 1, True)


def make(path, rate, tc=None, seconds=1):
    cmd = ['ffmpeg', '-nostdin', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'testsrc2=size=320x180:rate={rate}:duration={seconds}',
           '-f', 'lavfi', '-i', f'sine=frequency=440:sample_rate=48000:duration={seconds}', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac']
    if tc:
        cmd += ['-timecode', tc]
    subprocess.run(cmd + [str(path)], check=True)


class ClipCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = Path(tempfile.mkdtemp(prefix='rates-'))

    def test_every_supported_rate_is_accepted_with_timecode(self):
        for name, rate in (('a', '24'), ('b', '24000/1001'), ('c', '25'), ('d', '30'), ('e', '30000/1001'), ('f', '50'), ('g', '60'), ('h', '60000/1001')):
            p = self.d / f'{name}.mov'
            make(p, rate, '01:00:00:00')
            r = clip_support.check(str(p))
            self.assertTrue(r['ok'], (rate, r))
            self.assertIsNone(r.get('note'), (rate, r))

    def test_no_timecode_is_accepted_and_says_where_it_counts_from(self):
        p = self.d / 'notc.mp4'
        make(p, '25')
        r = clip_support.check(str(p))
        self.assertTrue(r['ok'], r)
        self.assertIn(GENERATED_TC, r['note'])

    def test_unsupported_rates_are_still_skipped_with_the_list(self):
        for rate in ('48', '15'):
            p = self.d / f'u{rate}.mov'
            make(p, rate, '01:00:00:00')
            r = clip_support.check(str(p))
            self.assertFalse(r['ok'], rate)
            self.assertIn('supported:', r['reason'])
            self.assertIn('29.97', r['reason'])

    def test_unreadable_camera_raw_gets_an_honest_message(self):
        p = self.d / 'x.braw'
        p.write_bytes(b'\x00' * 2048)
        r = clip_support.check(str(p))
        self.assertFalse(r['ok'])
        self.assertIn('Blackmagic RAW', r['reason'])
        self.assertNotIn('R3D', r['reason'])


if __name__ == '__main__':
    unittest.main()
