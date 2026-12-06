import unittest
from proxymity.common import StageError
from proxymity.ui_native import filter_snapshot, preset_names, validate_burn_choice

class NativeContracts(unittest.TestCase):
    def test_selection_separates_inspection_and_batch_and_uses_live_rows(self):
        old = {'project_id': 'p', 'clips': [{'clip_id': 'a', 'path': '/a'}, {'clip_id': 'b', 'path': '/b'}]}
        live = {'project_id': 'p', 'clips': [{'clip_id': 'a', 'path': '/a', 'audio_mapping': 'fresh'}, {'clip_id': 'b', 'path': '/b'}]}
        self.assertEqual(filter_snapshot(old, live, {'a'})['clips'], [live['clips'][0]])
        for bad in ({'project_id': 'other', 'clips': live['clips']}, {'project_id': 'p', 'clips': [live['clips'][1]]}, {'project_id': 'p', 'clips': [{'clip_id': 'a', 'path': '/changed'}]}):
            with self.assertRaises(StageError): filter_snapshot(old, bad, {'a'})
        with self.assertRaises(StageError): filter_snapshot(old, live, set())

    def test_native_presets_are_never_silently_rendered(self):
        self.assertEqual(preset_names(['Editorial', '', None]), ['Editorial'])
        validate_burn_choice('Built-in filename / timecode')
        for choice in ('Resolve: Editorial', 'Same as project (unsupported)', 'Resolve: Editorial (unavailable)'):
            with self.assertRaises(StageError): validate_burn_choice(choice)
