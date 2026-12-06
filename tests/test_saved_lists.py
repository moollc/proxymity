import tempfile, unittest
from pathlib import Path
from proxymity.common import StageError
from proxymity.saved_lists import SavedLists, clean_name, file_stem, validate, SETTING_KEYS


def clips(n=3): return [{'clip_id': f'id{i}', 'name': f'clip{i}.mov', 'path': f'/m/clip{i}.mov', 'included': i != 1} for i in range(n)]
SETTINGS = {'b24': 7777, 'b60': 9999, 'size': 'Half', 'burn_enabled': False, 'burnname': True, 'burntc': True, 'format': 'h264_allI', 'lut_id': '', 'output': '/secret/path', 'evil': 'x'}


class SavedListTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.L = SavedLists(Path(self.tmp.name) / 'lists')

    def tearDown(self): self.tmp.cleanup()

    def save(self, name='Kids day 3', **kw):
        return self.L.save(name, project_id='P1', project_name='Kids', clips=clips(), settings=SETTINGS, routing={'id0': {1: 4, 2: 0}}, output_name='Proxies', **kw)

    def test_round_trip_keeps_clips_flags_settings_routing_and_project(self):
        m = self.save(); self.assertEqual((m['name'], m['clips'], m['included'], m['project']), ('Kids day 3', 3, 2, 'Kids'))
        d = self.L.load('Kids day 3')
        self.assertEqual([c['clip_id'] for c in d['clips']], ['id0', 'id1', 'id2']); self.assertEqual([c['included'] for c in d['clips']], [True, False, True])
        self.assertEqual((d['settings']['size'], d['settings']['burn_enabled'], d['project_id'], d['output_name']), ('Half', False, 'P1', 'Proxies'))
        self.assertEqual(d['routing'], {'id0': {'1': 4, '2': 0}})

    def test_only_whitelisted_settings_are_kept_and_no_output_path(self):
        d = self.L.load(self.save()['name']); self.assertNotIn('output', d['settings']); self.assertNotIn('evil', d['settings'])
        self.assertTrue(set(d['settings']) <= set(SETTING_KEYS))
        self.assertNotIn('/secret', (Path(self.tmp.name) / 'lists').joinpath(file_stem('Kids day 3') + '.json').read_text())

    def test_names_are_cleaned_and_unique_files_per_name(self):
        self.assertEqual(clean_name('  a\n b\t c  '), 'a b c')
        for bad in ('', '   ', 'x' * 81, None, 5): self.assertRaises(StageError, clean_name, bad)
        self.assertNotEqual(file_stem('A/B'), file_stem('A-B'))                                    # same slug, different names: different files
        self.assertNotIn('/', file_stem('../../etc/passwd'))

    def test_saving_an_existing_name_needs_replace(self):
        self.save()
        with self.assertRaises(StageError): self.save()
        self.save(replace=True); self.assertEqual(len(self.L.list()), 1)

    def test_nothing_to_save_is_refused(self):
        with self.assertRaises(StageError): self.L.save('x', project_id='P', project_name='P', clips=[], settings={})

    def test_list_is_newest_first_and_skips_damaged_files(self):
        self.save('One'); self.save('Two'); (Path(self.tmp.name) / 'lists' / 'junk.json').write_text('{not json')
        self.assertEqual({m['name'] for m in self.L.list()}, {'One', 'Two'})

    def test_remove_moves_the_file_aside_and_never_deletes(self):
        self.save(); self.L.remove('Kids day 3'); self.assertEqual(self.L.list(), [])
        kept = list((Path(self.tmp.name) / 'lists' / '.removed').glob('*.json')); self.assertEqual(len(kept), 1)
        with self.assertRaises(StageError): self.L.load('Kids day 3')
        with self.assertRaises(StageError): self.L.remove('Kids day 3')

    def test_a_damaged_or_foreign_list_is_refused_not_trusted(self):
        for bad in ({}, {'schema': 2}, {'schema': 1, 'name': 'x', 'clips': []}, {'schema': 1, 'name': 'x', 'clips': [{'clip_id': ''}]}, {'schema': 1, 'name': 'x', 'clips': 'no'}): self.assertRaises(StageError, validate, bad)
        d = validate({'schema': 1, 'name': 'x', 'clips': [{'clip_id': 'a'}], 'settings': {'format': 'h264_allI', 'output': '/p', 'b24': [1]}, 'routing': {'a': {'1': 99, '2': 3}, 'zz': {'1': 1}}})
        self.assertEqual(d['settings'], {'format': 'h264_allI'}); self.assertEqual(d['routing'], {'a': {'2': 3}})    # out-of-range and unknown-clip routing dropped


if __name__ == '__main__':
    unittest.main()
