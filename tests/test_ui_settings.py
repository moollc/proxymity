"""Unit tests for UI settings and named profiles."""
import unittest
import uuid
from proxymity.common import StageError
from proxymity.ui_settings import (
    DEFAULT_SETTINGS,
    migrate_burnin_keys,
    validate_bitrate,
    validate_burn_custom,
    validate_scale,
    load_settings,
    save_settings,
    load_profiles,
    save_profile,
    delete_profile,
    reset_settings,
)
from proxymity.saved_lists import SETTING_KEYS

from tests.repo_layout import checkout_root

FIXTURES = checkout_root() / 'tests' / 'fixtures' / '_scratch'

class UISettingsTests(unittest.TestCase):
    def setUp(self):
        self.fixture = FIXTURES / uuid.uuid4().hex
        self.fixture.mkdir(parents=True)
        self.settings_file = self.fixture / 'settings.json'
        self.profiles_file = self.fixture / 'profiles.json'

    def test_bitrate_validation_boundaries(self):
        self.assertEqual(validate_bitrate('7777', '24p'), 7777)
        self.assertEqual(validate_bitrate(9999, '60p'), 9999)
        self.assertEqual(validate_bitrate(100), 100)
        self.assertEqual(validate_bitrate(200000), 200000)

        with self.assertRaises(StageError):
            validate_bitrate(99)
        with self.assertRaises(StageError):
            validate_bitrate(200001)
        with self.assertRaises(StageError):
            validate_bitrate('not-a-number')

    def test_scale_validation(self):
        self.assertEqual(validate_scale('Quarter'), (4, 'Quarter'))
        self.assertEqual(validate_scale('quarter (1/4)'), (4, 'Quarter'))
        self.assertEqual(validate_scale('Half'), (2, 'Half'))
        self.assertEqual(validate_scale('Full'), (1, 'Full'))
        self.assertEqual(validate_scale(4), (4, 'Quarter'))
        self.assertEqual(validate_scale(2), (2, 'Half'))
        self.assertEqual(validate_scale(1), (1, 'Full'))

        with self.assertRaises(StageError):
            validate_scale('eighth')

    def test_settings_load_and_save(self):
        # Initial load with non-existent file returns defaults
        s = load_settings(self.settings_file)
        self.assertEqual(s['b24'], 7777)
        self.assertEqual(s['b60'], 9999)
        self.assertEqual(s['size'], 'Quarter')

        # Save new values
        save_settings({'b24': 8500, 'b60': 12000, 'size': 'Half', 'burnname': False}, self.settings_file)
        updated = load_settings(self.settings_file)
        self.assertEqual(updated['b24'], 8500)
        self.assertEqual(updated['b60'], 12000)
        self.assertEqual(updated['size'], 'Half')
        self.assertFalse(updated['burnname'])
        self.assertTrue(updated['burntc'])

    def test_malformed_settings_file_recovers_to_defaults(self):
        self.settings_file.write_text("CORRUPT_NOT_JSON!!!", encoding='utf-8')
        s = load_settings(self.settings_file)
        self.assertEqual(s['b24'], DEFAULT_SETTINGS['b24'])
        self.assertEqual(s['b60'], DEFAULT_SETTINGS['b60'])

    def test_profile_lifecycle(self):
        profs = load_profiles(self.profiles_file)
        self.assertIn('Default (Quarter 7777/9999)', profs)
        self.assertIn('Half-Res Dailies', profs)

        # Save custom profile
        save_profile('My Custom Dailies', {'b24': 6000, 'b60': 8000, 'size': 'Quarter', 'burnname': True, 'burntc': False}, self.profiles_file)
        reloaded = load_profiles(self.profiles_file)
        self.assertIn('My Custom Dailies', reloaded)
        self.assertEqual(reloaded['My Custom Dailies']['b24'], 6000)
        self.assertFalse(reloaded['My Custom Dailies']['burntc'])

        # Delete custom profile
        deleted = delete_profile('My Custom Dailies', self.profiles_file)
        self.assertTrue(deleted)
        self.assertNotIn('My Custom Dailies', load_profiles(self.profiles_file))

        # Attempting to delete built-in profile raises StageError
        with self.assertRaises(StageError):
            delete_profile('Default (Quarter 7777/9999)', self.profiles_file)

    def test_reset_settings(self):
        save_settings({'b24': 18000, 'size': 'Full'}, self.settings_file)
        reset = reset_settings(self.settings_file)
        self.assertEqual(reset['b24'], 7777)
        self.assertEqual(reset['size'], 'Quarter')
        on_disk = load_settings(self.settings_file)
        self.assertEqual(on_disk['b24'], 7777)

    def test_burnin_extra_fields_defaults_validation_and_roundtrip(self):
        s = load_settings(self.settings_file)
        self.assertTrue(s['burn_frame'])
        self.assertTrue(s['burn_rate'])
        self.assertFalse(s['burn_res'])
        self.assertEqual(s['burn_custom'], '')
        for k in ('burn_frame', 'burn_rate', 'burn_res', 'burn_custom'):
            self.assertIn(k, SETTING_KEYS)

        self.assertEqual(validate_burn_custom('  CAM A  '), 'CAM A')
        self.assertEqual(validate_burn_custom('x' * 60), 'x' * 60)
        for bad in ('x' * 61, 'line1\nline2', '\tCAM A', 'CAM A\n', 'bad\x00char', 'del\x7fchar', 'c1\x80char', 'c1\x9fchar', 123):
            with self.assertRaises(StageError):
                validate_burn_custom(bad)

        # Legacy migration: old settings without new keys derive burn_frame/burn_rate from burnname/burntc
        import json
        legacy_path = self.fixture / 'legacy_settings.json'
        legacy_path.write_text(json.dumps({'burnname': True, 'burntc': False}), encoding='utf-8')
        migrated = load_settings(legacy_path)
        self.assertFalse(migrated['burn_frame'])
        self.assertTrue(migrated['burn_rate'])
        self.assertFalse(migrated['burn_res'])
        self.assertEqual(migrated['burn_custom'], '')

        # Saved list without new keys derives defaults/migrated values via migrate_burnin_keys at load
        migrated_list = migrate_burnin_keys({'burnname': False, 'burntc': False})
        self.assertFalse(migrated_list['burn_frame'])
        self.assertFalse(migrated_list['burn_rate'])
        self.assertFalse(migrated_list['burn_res'])
        self.assertEqual(migrated_list['burn_custom'], '')
        fresh_list = migrate_burnin_keys({'format': 'h264_allI'})
        self.assertTrue(fresh_list['burn_frame'])
        self.assertTrue(fresh_list['burn_rate'])
        self.assertFalse(fresh_list['burn_res'])
        self.assertEqual(fresh_list['burn_custom'], '')

        save_settings(
            {'burn_frame': False, 'burn_rate': False, 'burn_res': True, 'burn_custom': '  REEL 01  '},
            self.settings_file,
        )
        updated = load_settings(self.settings_file)
        self.assertFalse(updated['burn_frame'])
        self.assertFalse(updated['burn_rate'])
        self.assertTrue(updated['burn_res'])
        self.assertEqual(updated['burn_custom'], 'REEL 01')

if __name__ == '__main__':
    unittest.main()
