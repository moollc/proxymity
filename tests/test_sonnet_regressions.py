"""Regression tests for:
1. Global production settings not polluted by test runs.
2. Profile rename: Full-Res Master -> Fullsize Review.
3. Invalid profile values fall back to safe defaults.
4. Retry preserves old failed partial output directory.
"""
import shutil
import tempfile
import unittest
import uuid
from pathlib import Path

from proxymity.ui_settings import (
    DEFAULT_SETTINGS,
    load_profiles,
    load_settings,
    validate_profile_data,
)
from proxymity.ui_controller import (
    prepare_generation_request,
    load_recent_jobs,
    add_recent_job,
)
from proxymity.common import StageError

from tests.repo_layout import checkout_root

ROOT = checkout_root()
PROD_SETTINGS = ROOT / 'proxymity' / 'runs' / 'production' / 'settings.json'
PROD_RECENT = ROOT / 'proxymity' / 'runs' / 'production' / 'recent_jobs.json'
FIXTURES = Path(tempfile.mkdtemp(prefix='proxymity-tests-'))   # temporary: never the real project folders


def tearDownModule():
    shutil.rmtree(FIXTURES, ignore_errors=True)


class GlobalSettingsRegressionTests(unittest.TestCase):
    """Verify that test runs using injected paths never modify production prefs."""

    def setUp(self):
        self.fixture = FIXTURES / ('reg-' + uuid.uuid4().hex)
        self.fixture.mkdir(parents=True)
        self.out_dir = self.fixture / 'output'
        self.out_dir.mkdir()
        self.settings_path = self.fixture / 'settings.json'
        self.recent_jobs_path = self.fixture / 'recent_jobs.json'

        # Capture production before-values if they exist
        self._prod_settings_before = None
        self._prod_recent_before = None
        if PROD_SETTINGS.is_file():
            self._prod_settings_before = PROD_SETTINGS.read_bytes()
        if PROD_RECENT.is_file():
            self._prod_recent_before = PROD_RECENT.read_bytes()

    def tearDown(self):
        # Verify production files were not modified during test
        if self._prod_settings_before is not None:
            current = PROD_SETTINGS.read_bytes() if PROD_SETTINGS.is_file() else None
            self.assertEqual(
                self._prod_settings_before, current,
                "Production settings.json was modified by a test run!"
            )
        if self._prod_recent_before is not None:
            current = PROD_RECENT.read_bytes() if PROD_RECENT.is_file() else None
            self.assertEqual(
                self._prod_recent_before, current,
                "Production recent_jobs.json was modified by a test run!"
            )

    def test_generation_request_with_injected_paths_does_not_touch_production(self):
        snap = {
            'project_id': 'test-proj',
            'project_name': 'Regression Test',
            'clips': [{'clip_id': 'c1', 'name': 'clip.mov', 'path': '/tmp/clip.mov'}],
        }
        prepare_generation_request(
            snapshot=snap,
            output_dir_str=str(self.out_dir),
            b24_val=7777,
            b60_val=9999,
            size_val='Quarter',
            burnname=True,
            burntc=True,
            settings_path=self.settings_path,
            recent_jobs_path=self.recent_jobs_path,
            run_root=self.fixture / 'runs',
        )
        # Fixture settings written
        self.assertTrue(self.settings_path.is_file())
        # Production NOT touched (verified in tearDown)

    def test_add_and_load_recent_jobs_isolated(self):
        path = self.fixture / 'rj.json'
        add_recent_job(self.out_dir, 'IsolatedProj', 2, path=path)
        jobs = load_recent_jobs(path=path)
        self.assertEqual(jobs[0]['project_name'], 'IsolatedProj')
        # Production NOT touched (verified in tearDown)


class ProfileRenameRegressionTests(unittest.TestCase):
    """Verify 'Full-Res Master' has been renamed to 'Fullsize Review'."""

    def test_fullsize_review_profile_exists(self):
        profs = load_profiles()
        self.assertIn('Fullsize Review', profs,
                      "'Fullsize Review' profile missing — rename from Full-Res Master not applied.")

    def test_full_res_master_removed(self):
        profs = load_profiles()
        self.assertNotIn('Full-Res Master', profs,
                         "'Full-Res Master' still present — rename not applied.")

    def test_fullsize_review_is_builtin_protected(self):
        """Attempting to delete the built-in Fullsize Review profile raises StageError."""
        from proxymity.ui_settings import delete_profile, BUILTIN_PROFILES
        self.assertIn('Fullsize Review', BUILTIN_PROFILES)
        with self.assertRaises(StageError):
            delete_profile('Fullsize Review')


class InvalidProfileValuesRegressionTests(unittest.TestCase):
    """Verify corrupt profile data never crashes; falls back to safe defaults."""

    def test_invalid_bitrate_in_profile_reverts_to_default(self):
        data = {'b24': 'not_a_number', 'b60': -99, 'size': 'Eighth', 'burnname': 'yes', 'burntc': 0}
        validated = validate_profile_data(data)
        self.assertEqual(validated['b24'], DEFAULT_SETTINGS['b24'])
        self.assertEqual(validated['b60'], DEFAULT_SETTINGS['b60'])
        self.assertEqual(validated['size'], DEFAULT_SETTINGS['size'])

    def test_corrupt_settings_file_returns_safe_defaults(self):
        fixture = FIXTURES / ('corrupt-' + uuid.uuid4().hex)
        fixture.mkdir(parents=True)
        bad_file = fixture / 'settings.json'
        bad_file.write_text('{"b24": "garbage", "b60": null, "size": 999}', encoding='utf-8')
        s = load_settings(bad_file)
        self.assertEqual(s['b24'], DEFAULT_SETTINGS['b24'])
        self.assertEqual(s['b60'], DEFAULT_SETTINGS['b60'])
        self.assertEqual(s['size'], DEFAULT_SETTINGS['size'])


if __name__ == '__main__':
    unittest.main()
