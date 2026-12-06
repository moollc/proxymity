import json
import time
import unittest
from pathlib import Path
from proxymity.ui_native import output_dimensions, recent_state, PreviewWorker, BUILTIN_BURN

from tests.repo_layout import checkout_root

ARTIFACT = checkout_root() / 'tests' / 'fixtures' / 'ui-native-evidence'

class NativeStateTests(unittest.TestCase):
    def test_dimensions_match_encoder_rounding_and_missing(self):
        self.assertEqual(output_dimensions('4096 x 2160', 0), '1024 × 540')
        self.assertEqual(output_dimensions('7 × 5', 1), '2 × 2')
        self.assertEqual(output_dimensions(None, 0), 'Dimensions unavailable')

    def test_recent_state_classifies_reports(self):
        for name, status, expected in [('a', 'PASS', 'complete'), ('b', 'FAIL', 'failed'), ('c', 'CANCELLED', 'interrupted')]:
            folder = ARTIFACT / name
            folder.mkdir(parents=True, exist_ok=True)
            (folder / 'report.json').write_text(json.dumps({'status': status}))
            self.assertEqual(recent_state(folder), expected)
        folder = ARTIFACT / 'interrupted'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'worker.json').write_text('{}')
        self.assertEqual(recent_state(folder), 'interrupted')

    def test_missing_source_and_latest_request(self):
        worker = PreviewWorker(ARTIFACT / 'cache')
        try:
            first = ('/not-present-1', 'first', None, None, False, False, False, BUILTIN_BURN)
            second = ('/not-present-2', 'second', None, None, False, False, False, BUILTIN_BURN)
            worker.result = (first, Path('/stale'), '')
            worker.request(first); worker.request(second)
            end = time.monotonic() + 3
            result = None
            while time.monotonic() < end and result is None:
                result = worker.poll()
                if result is None: time.sleep(.01)
            self.assertIsNotNone(result)
            self.assertEqual(result[0], second)
            self.assertIsNone(result[1])
            self.assertTrue(result[2])
        finally: worker.close()
