import json, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'native'))
import console_text as ct


class ConsoleTextTests(unittest.TestCase):
    def test_scrub_shortens_paths_and_home(self):
        t = ct.scrub('wrote /Volumes/Media/Proxies/show/clip.mov and /Users/me/x/y/z.log ok; plain words /not', home='/Users/me')
        self.assertIn('…/show/clip.mov', t); self.assertIn('~/x/y/z.log', t); self.assertNotIn('/Volumes', t); self.assertIn('/not', t)

    def test_scrub_leaves_ordinary_text(self):
        self.assertEqual(ct.scrub('frame 10/760 (65% this clip) a/b', home='/Users/me'), 'frame 10/760 (65% this clip) a/b')

    def test_tail_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'w.log'; p.write_text('\n'.join(f'line {i}' for i in range(1000)))
            t = ct.tail_file(p, max_bytes=2000, lines=5).splitlines()
            self.assertEqual(t[-1], 'line 999'); self.assertEqual(len(t), 5)
            self.assertEqual(ct.tail_file(Path(d) / 'missing'), ''); self.assertEqual(ct.tail_file(None), '')
            b = Path(d) / 'b.log'; b.write_bytes(b'ok\n\xff\xfe bad\n'); self.assertIn('ok', ct.tail_file(b))

    def test_report_view(self):
        rep = {'status': 'FAIL', 'error': '1 of 3 clips were not made', 'jobs': [{'final_path': '/o/A.mov'}, {'final_path': '/o/B.mov'}], 'skipped': [{'name': 'C.mxf', 'reason': 'frame rate'}],
               'reels': {'reels': [{'file': '/o/Day.mov', 'clips': ['A', 'B'], 'seconds': 125, 'verified': {'ok': True}}], 'refused': []}, 'audio_notes': [{'clip': 'A', 'audio_notes': 'x'}], 'decode_modes': {'software': 2}}
        v = ct.report_view(rep)
        for want in ('Status: FAIL', 'Made: 2 proxy files', '  A.mov', 'Skipped: 1', 'C.mxf: frame rate', 'Reel: Day.mov (2 clips, 2:05, verified)', 'Audio note, A: x', 'Decode: software x2', '--- raw report ---'):
            self.assertIn(want, v)
        self.assertEqual(json.loads(v.split('--- raw report ---\n', 1)[1])['status'], 'FAIL')

    def test_format_event_line(self):
        line = ct.format_event_line({'ts': '2026-11-15T12:00:00', 'level': 'warn', 'category': 'page', 'where': 'x.js', 'message': 'oops'})
        self.assertIn('page', line)
        self.assertIn('oops', line)

    def test_interface_log_view(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'i.log'; p.write_text(json.dumps({'ts': '2026-11-07 09:00:00', 'source': 'page', 'where': 'a.js:3', 'message': 'boom'}) + '\nnot json\n')
            v = ct.interface_log_view(p); self.assertIn('2026-11-07 09:00:00  page  a.js:3: boom', v); self.assertIn('not json', v)


if __name__ == '__main__':
    unittest.main()
