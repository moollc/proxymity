"""Console poll API without loading the full production backend (avoids Resolve/PIL bootstrap)."""
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / 'native'
sys.path.insert(0, str(NATIVE))

import console_events  # noqa: E402
import console_text  # noqa: E402


def load_console_slice():
    """Load only the console helpers from backend_prod via exec of extracted logic."""
    spec = importlib.util.spec_from_file_location('console_text', NATIVE / 'console_text.py')
    return spec


class ConsolePollLogic(unittest.TestCase):
    def test_since_seq_stream_shape(self):
        ring = console_events.ConsoleRing()
        ring.append('info', 'user', 'refresh')
        ring.append('info', 'job', 'tick')
        ev, latest, truncated = ring.since(1)
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]['message'], 'tick')
        self.assertEqual(latest, 2)
        self.assertFalse(truncated)

    def test_progress_diff_emits_job_line(self):
        ring = console_events.ConsoleRing()
        with tempfile.TemporaryDirectory() as d:
            prog = Path(d) / 'progress.json'
            prog.write_text(json.dumps({'status_line': 'Encoding A', 'state': 'encoding', 'clip': 'A.mov'}))
            data = json.loads(prog.read_text(encoding='utf-8'))
            line = (data.get('status_line') or '').strip()
            if line:
                ring.append('info', 'job', line, where='progress')
        rows, _, _ = ring.since(0, categories={'job'})
        self.assertTrue(any('Encoding A' in e['message'] for e in rows))

    def test_summarize_report_no_raw_json(self):
        rep = {'status': 'PASS', 'jobs': [{'final_path': '/tmp/x.mov'}]}
        s = console_text.summarize_report(rep)
        self.assertIn('Status: PASS', s)
        self.assertNotIn('raw report', s)

    def test_export_text_for_save(self):
        ring = console_events.ConsoleRing()
        ring.append('success', 'user', 'saved')
        self.assertIn('saved', ring.export_text(0))


if __name__ == '__main__':
    unittest.main()