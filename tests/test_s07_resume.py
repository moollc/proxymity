import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'native'))
from prod_driver import ProductionDriver, _resume_settings
from prod_selection import selection_fingerprint
from proxymity.common import StageError
from proxymity import encode


class ResumeSafety(unittest.TestCase):
    def test_settings_checked_before_resume_writes(self):
        settings = {'b24': 5000, 'b60': 8000, 'size': 'Half', 'burn_enabled': True,
                    'burnname': True, 'burntc': True, 'verify_full_hash': False, 'burnin_style': 'classic'}
        live = {'project_id': 'p', 'clips': []}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'request.json').write_text(json.dumps({'request': {**_resume_settings(settings), 'output_root': str(root)}}))
            (root / 'worker.json').write_text(json.dumps({'specs': []}))
            manifest = root / 'manifest.json'; manifest.write_text('{"existing":true}')
            digest = lambda: hashlib.sha256(manifest.read_bytes()).hexdigest()
            before = digest()
            entry = {'fingerprint': selection_fingerprint(live), 'sources': {}}
            driver = ProductionDriver(Mock(output=root), settings_path=root/'settings', recent_path=root/'recent')
            driver.registry = Mock(return_value=Mock(classify=Mock(return_value=(root, entry, 'interrupted'))))
            req = {'run_dir': root}
            with patch('prod_driver.ctl.prepare_resume_request', return_value=req) as prepare:
                self.assertEqual(driver.prepare_existing(root, live, 'resume', settings), req)
                for changes in ({'burn_enabled': False}, {'burnin_style': 'dailies'}):
                    with self.assertRaisesRegex(StageError, 'Settings changed since this run started'):
                        driver.prepare_existing(root, live, 'resume', {**settings, **changes})
                    self.assertEqual(digest(), before)
                self.assertEqual(prepare.call_count, 1)

    def test_interrupted_partial_preserved_without_probe(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); partial = root/'old.partial.mov'; partial.write_bytes(b'incomplete')
            job = {'clip_id': 'c', 'fingerprint': 'fp', 'partial_path': str(partial), 'final_path': str(root/'final.mov'),
                   'argv': ['ffmpeg', str(partial)], 'spec': {}}
            prior = {'state': 'encoding', 'fingerprint': 'fp', 'partial_path': str(partial), 'final_path': job['final_path']}
            (root/'manifest.json').write_text(json.dumps({'jobs': {'c': prior}}))
            with patch.object(encode, '_validate_job_fingerprint'), patch.object(encode, 'append_event'), \
                 patch.object(encode, 'tool_version', return_value='test'), \
                 patch.object(encode, 'atomic_state', side_effect=RuntimeError('stop before encoding')), \
                 patch('proxymity.qa.verify_production_job', side_effect=AssertionError('must not probe')):
                with self.assertRaisesRegex(RuntimeError, 'stop before encoding'):
                    encode._run_job_locked(job, root, resume=True)
            self.assertFalse(partial.exists())
            retained = list((root/'interrupted-partials').iterdir())
            self.assertEqual(len(retained), 1)
            self.assertEqual(retained[0].read_bytes(), b'incomplete')


if __name__ == '__main__':
    unittest.main()
