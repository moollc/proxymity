import tempfile
import unittest
from pathlib import Path

from proxymity.common import StageError
from proxymity.production import make_production_specs, replicated_folders
from proxymity.ui_settings import DEFAULT_SETTINGS, load_settings, save_settings, validate_levels


class ReplicatedFolders(unittest.TestCase):
    def test_zero_levels_is_flat(self):
        self.assertEqual(replicated_folders('/Volumes/SSD/Day1/A001/x.mov', 0), ())

    def test_nearest_folders_outermost_first(self):
        self.assertEqual(replicated_folders('/Volumes/SSD/Day1/A001/x.mov', 1), ('A001',))
        self.assertEqual(replicated_folders('/Volumes/SSD/Day1/A001/x.mov', 2), ('Day1', 'A001'))

    def test_more_levels_than_folders_takes_what_exists_and_drops_volumes(self):
        self.assertEqual(replicated_folders('/Volumes/SSD/Day1/A001/x.mov', 8), ('SSD', 'Day1', 'A001'))
        self.assertEqual(replicated_folders('/Users/me/Movies/shoot/x.mov', 8), ('Users', 'me', 'Movies', 'shoot'))

    def test_clip_at_top_level_has_no_folders(self):
        self.assertEqual(replicated_folders('/x.mov', 3), ())

    def test_validate_levels(self):
        self.assertEqual(validate_levels(0), 0)
        self.assertEqual(validate_levels('8'), 8)
        for bad in (-1, 9, 'x', True, 1.5, None):
            with self.assertRaises(StageError):
                validate_levels(bad)


class Preflight(unittest.TestCase):
    def rows(self, *paths):
        return {'project_id': 'p', 'clips': [{'clip_id': f'c{i}', 'name': Path(p).name, 'path': p} for i, p in enumerate(paths)]}

    def run_specs(self, snapshot, root, levels):
        return make_production_specs(snapshot, str(root), str(root / 'runs'), {'24p': 1, '60p': 1}, replicate_levels=levels)

    def test_same_name_in_different_folders_is_refused_flat_and_allowed_when_replicated(self):
        with tempfile.TemporaryDirectory() as d:
            snap = self.rows('/nowhere/A001/clip.mov', '/nowhere/B002/clip.mov')
            with self.assertRaises(StageError) as cm:
                self.run_specs(snap, Path(d), 0)
            self.assertIn('Replicate source folders', str(cm.exception))
            # with replication the pre-check passes; the run then fails later on the missing file, not on the names
            with self.assertRaises(Exception) as cm2:
                self.run_specs(snap, Path(d), 1)
            self.assertNotIn('would both be saved', str(cm2.exception))

    def test_existing_proxy_in_the_target_folder_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'A001').mkdir()
            (root / 'A001' / 'clip.mov').write_bytes(b'x')
            with self.assertRaises(StageError) as cm:
                self.run_specs(self.rows('/nowhere/A001/clip.mov'), root, 1)
            self.assertIn('already exists', str(cm.exception))
            self.assertNotIn(d, str(cm.exception))   # no absolute path in the message


class SettingsRoundTrip(unittest.TestCase):
    def test_defaults_and_save(self):
        self.assertFalse(DEFAULT_SETTINGS['replicate'])
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 's.json'
            self.assertFalse(load_settings(path)['replicate'])
            save_settings({'replicate': True, 'replicate_levels': 3}, path)
            got = load_settings(path)
            self.assertTrue(got['replicate'])
            self.assertEqual(got['replicate_levels'], 3)


if __name__ == '__main__':
    unittest.main()
