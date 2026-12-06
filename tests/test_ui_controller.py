"""Unit tests for UI Controller workflows (generation, resume, retry, progress, cancellation).

All tests use injected fixture paths for settings and recent_jobs so they never pollute
the production preferences at runs/production/settings.json or recent_jobs.json.
"""
import json
import shutil
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import MagicMock
from proxymity.common import StageError
from proxymity.ui_controller import (
    gate_passes,
    prepare_generation_request,
    prepare_resume_request,
    parse_progress,
    safe_cancel_worker,
    load_recent_jobs,
    add_recent_job,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(tempfile.mkdtemp(prefix='proxymity-tests-'))   # temporary: never the real project folders


def tearDownModule():
    shutil.rmtree(FIXTURES, ignore_errors=True)


class UIControllerTests(unittest.TestCase):
    def setUp(self):
        self.fixture = FIXTURES / uuid.uuid4().hex
        self.fixture.mkdir(parents=True)
        self.out_dir = self.fixture / 'output'
        self.out_dir.mkdir()
        # Isolated settings/recent_jobs paths — never touch production prefs
        self.settings_path = self.fixture / 'settings.json'
        self.recent_jobs_path = self.fixture / 'recent_jobs.json'

    def test_native_gate_always_hard_disabled(self):
        passed, reason = gate_passes(self.fixture / 'fake_pass_report.json')
        self.assertFalse(passed)
        # Accept either form of the notice string
        self.assertTrue(
            "automatic proxy linking" in reason.lower()
            or "disabled" in reason.lower()
        )

    def test_prepare_generation_rejects_empty_clips_or_missing_output(self):
        # Empty clips
        empty_snap = {'project_id': 'proj1', 'project_name': 'Test', 'clips': []}
        with self.assertRaises(StageError):
            prepare_generation_request(
                empty_snap, str(self.out_dir), 7777, 9999, 'Quarter', True, True,
                settings_path=self.settings_path,
                recent_jobs_path=self.recent_jobs_path,
                run_root=self.fixture / 'runs',
            )

        # Non-existent output dir
        valid_snap = {'project_id': 'proj1', 'project_name': 'Test', 'clips': [{'clip_id': 'c1', 'name': 'c1.mov'}]}
        with self.assertRaises(StageError):
            prepare_generation_request(
                valid_snap, str(self.fixture / 'nonexistent'), 7777, 9999, 'Quarter', True, True,
                settings_path=self.settings_path,
                recent_jobs_path=self.recent_jobs_path,
                run_root=self.fixture / 'runs',
            )

    def test_prepare_generation_creates_valid_request(self):
        snap = {
            'project_id': 'proj_123',
            'project_name': 'Unit Test Project',
            'clips': [{'clip_id': 'clip_01', 'name': 'A01.mov', 'path': '/media/A01.mov'}]
        }
        req = prepare_generation_request(
            snapshot=snap,
            output_dir_str=str(self.out_dir),
            b24_val='7777',
            b60_val='9999',
            size_val='Quarter',
            burnname=True,
            burntc=True,
            settings_path=self.settings_path,
            recent_jobs_path=self.recent_jobs_path,
            run_root=self.fixture / 'runs',
        )
        self.assertTrue(req['run_dir'].is_dir())
        self.assertTrue(req['request_path'].is_file())
        saved_req = json.loads(req['request_path'].read_text(encoding='utf-8'))
        self.assertEqual(saved_req['request']['bitrates']['24p'], 7777)
        self.assertEqual(saved_req['request']['bitrates']['60p'], 9999)
        self.assertEqual(saved_req['request']['scale_divisor'], 4)

    def test_prepare_generation_saves_to_isolated_settings_not_production(self):
        """Verify that settings are written to the injected path, not production."""
        snap = {
            'project_id': 'proj_iso',
            'project_name': 'Isolation Check',
            'clips': [{'clip_id': 'c1', 'name': 'clip.mov', 'path': '/media/clip.mov'}],
        }
        prepare_generation_request(
            snapshot=snap,
            output_dir_str=str(self.out_dir),
            b24_val='8888',
            b60_val='11111',
            size_val='Half',
            burnname=False,
            burntc=False,
            settings_path=self.settings_path,
            recent_jobs_path=self.recent_jobs_path,
            run_root=self.fixture / 'runs',
        )
        # Settings written to fixture path
        self.assertTrue(self.settings_path.is_file())
        saved = json.loads(self.settings_path.read_text(encoding='utf-8'))
        self.assertEqual(saved['b24'], 8888)
        self.assertEqual(saved['size'], 'Half')
        # Recent jobs written to fixture path, not production
        self.assertTrue(self.recent_jobs_path.is_file())
        recents = json.loads(self.recent_jobs_path.read_text(encoding='utf-8'))
        self.assertIsInstance(recents, list)
        self.assertEqual(recents[0]['project_name'], 'Isolation Check')

    def test_recent_jobs_isolation_via_injectable_path(self):
        """add_recent_job and load_recent_jobs respect injected path."""
        rj_path = self.fixture / 'isolated_recent.json'
        add_recent_job(self.out_dir, 'TestProj', 3, path=rj_path)
        loaded = load_recent_jobs(path=rj_path)
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]['project_name'], 'TestProj')
        self.assertEqual(loaded[0]['clip_count'], 3)

    def test_prepare_resume_validates_project_and_clip_identity(self):
        run_folder = self.fixture / 'saved_run'
        run_folder.mkdir()
        worker_spec = {
            'specs': [
                {
                    'native': {
                        'project_id': 'proj_ABC',
                        'clip_id': 'clip_01',
                        'source_path': '/media/clip_01.mov',
                    },
                    'qa': {
                        'source_media_pool_mapping': {'embedded_audio_channels': 2}
                    }
                }
            ]
        }
        (run_folder / 'worker.json').write_text(json.dumps(worker_spec), encoding='utf-8')

        # Snapshot with different project_id -> blocks resume
        mismatched_snap = {
            'project_id': 'proj_DIFFERENT',
            'clips': [{'clip_id': 'clip_01', 'path': '/media/clip_01.mov', 'audio_mapping': {'embedded_audio_channels': 2}}]
        }
        with self.assertRaises(StageError) as ctx:
            prepare_resume_request(run_folder, mismatched_snap)
        self.assertIn("Active Resolve project differs", str(ctx.exception))

        # Matching snapshot -> succeeds
        matching_snap = {
            'project_id': 'proj_ABC',
            'clips': [{'clip_id': 'clip_01', 'path': '/media/clip_01.mov', 'audio_mapping': {'embedded_audio_channels': 2}, 'existing_proxy': ''}]
        }
        resume_req = prepare_resume_request(run_folder, matching_snap)
        self.assertTrue(resume_req['control_path'].is_file())

    def test_parse_progress_calculations(self):
        prog_file = self.fixture / 'progress.json'
        # Encoding state with 50%
        prog_file.write_text(json.dumps({
            'state': 'encoding',
            'current': 1,
            'total': 2,
            'frame': 500,
            'frame_count': 1000,
            'clip': 'clip_01.mov'
        }), encoding='utf-8')

        res = parse_progress(prog_file, started_at=100.0)
        self.assertEqual(res['percent'], 25)  # 1/2 clip at 50% = 25% overall
        self.assertIn("ENCODING", res['status_line'])

        # Complete state
        prog_file.write_text(json.dumps({
            'state': 'complete',
            'current': 2,
            'total': 2,
            'clip': 'clip_02.mov'
        }), encoding='utf-8')
        res_done = parse_progress(prog_file)
        self.assertEqual(res_done['percent'], 100)

    def test_safe_cancel_worker(self):
        mock_proc = MagicMock()
        mock_proc.poll.side_effect = [None, 0]
        cancel_file = self.fixture / 'CANCEL'

        result = safe_cancel_worker(mock_proc, cancel_file, timeout=1.0)
        self.assertTrue(result)
        self.assertTrue(cancel_file.is_file())
        self.assertIn("cancel requested", cancel_file.read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
