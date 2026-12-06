import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'native'))
from backend_prod import ProductionBackend


class JobSummaryTests(unittest.TestCase):
    def test_finished_summary_cached_bounded_and_selected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); report = root/'report.json'
            report.write_text(json.dumps({'status': 'PASS', 'jobs': [
                {'state': 'published', 'final_path': '/private/proxy.mov', 'qa': {'status': 'PASS'}}]}))
            backend = ProductionBackend.__new__(ProductionBackend)
            backend.controller = Mock(run=root)
            backend.driver = Mock(req={'run_dir': root, 'report_path': report})
            backend.driver.registry.return_value.classify.return_value = (root, {}, 'complete')
            backend._report_summary_cache = None
            backend._speed = Mock(); backend._speed.update.return_value = ''
            job = {'busy': False, 'cancel_requested': False, 'outcome': 'complete', 'progress': {},
                   'output_selected': True, 'run_selected': True}
            expected = {'status': 'PASS', 'qa_verdict': 'ok', 'made': 1, 'failed': 0}
            self.assertEqual(backend._job_summary(job)['summary'], expected)
            with patch.object(Path, 'open', side_effect=AssertionError('cache missed')):
                self.assertEqual(backend._job_summary(job)['summary'], expected)
            self.assertNotIn('summary', backend._job_summary({**job, 'busy': True}))
            report.write_text(json.dumps({'status': 'FAIL', 'skipped': [{'path': '/secret'}], 'jobs': []}))
            os.utime(report, None)
            self.assertEqual(backend._job_summary(job)['summary'],
                             {'status': 'FAIL', 'qa_verdict': 'unavailable', 'made': 0, 'failed': 1})
            report.write_text('broken')
            self.assertNotIn('summary', backend._job_summary(job))
            backend.controller.run = None
            self.assertNotIn('summary', backend._job_summary(job))

    def test_saved_run_uses_newest_report_and_missing_qa_is_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); old = root/'report.json'; new = root/'resume-report-1.json'
            old.write_text(json.dumps({'status': 'FAIL', 'jobs': []}))
            new.write_text(json.dumps({'status': 'PARTIAL', 'jobs': [{'state': 'published', 'final_path': '/secret'}]}))
            os.utime(old, ns=(1, 1)); os.utime(new, ns=(2, 2))
            backend = ProductionBackend.__new__(ProductionBackend)
            backend.controller = Mock(run=root)
            backend.driver = Mock(req=None)
            backend._report_summary_cache = None
            self.assertEqual(backend._saved_run_summary(),
                             {'status': 'PARTIAL', 'qa_verdict': 'unavailable', 'made': 1, 'failed': 0})


if __name__ == '__main__':
    unittest.main()
