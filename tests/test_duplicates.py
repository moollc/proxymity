import unittest
from proxymity.common import StageError
from proxymity.duplicates import analyze, dedupe_clips, is_standard


def std(n=4): return {'embedded_audio_channels': n, 'linked_audio': {}, 'track_mapping': {str(i): {'channel_idx': [i], 'mute': False, 'type': 'mono'} for i in range(1, n + 1)}}
def only4(): return {'embedded_audio_channels': 4, 'linked_audio': {}, 'track_mapping': {'1': {'channel_idx': [4], 'mute': False, 'type': 'mono'}}}      # the Kids item: track 1 <- channel 4
def muted(): return {'embedded_audio_channels': 4, 'linked_audio': {}, 'track_mapping': {'1': {'channel_idx': [1], 'mute': True, 'type': 'mono'}}}
def row(cid, name, path, mapping): return {'clip_id': cid, 'name': name, 'path': path, 'audio_mapping': mapping}


class DuplicateTests(unittest.TestCase):
    def test_standard_mapping(self):
        self.assertTrue(is_standard(row('1', 'a', '/p', std(4))))
        for bad in (only4(), muted(), {**std(4), 'linked_audio': {'1': {'path': '/x'}}}, {'embedded_audio_channels': 4, 'linked_audio': {}, 'track_mapping': {'1': {'channel_idx': [2]}, '2': {'channel_idx': [1]}, '3': {'channel_idx': [3]}, '4': {'channel_idx': [4]}}}, {}):
            self.assertFalse(is_standard(row('1', 'a', '/p', bad)), bad)

    def test_no_duplicates_changes_nothing(self):
        rows = [row('1', 'a', '/m/a', std()), row('2', 'b', '/m/b', only4())]
        self.assertEqual(dedupe_clips(rows), (rows, {}))

    def test_same_file_same_audio_first_listed_is_made(self):
        rows = [row('1', 'A', '/m/a', only4()), row('2', 'B', '/m/b', std()), row('3', 'A', '/m/a', only4()), row('4', 'A', '/m/a', only4())]
        keep, dups = dedupe_clips(rows)
        self.assertEqual([r['clip_id'] for r in keep], ['1', '2'])
        self.assertEqual(dups, {'1': [{'clip_id': '3', 'name': 'A', 'kind': 'same'}, {'clip_id': '4', 'name': 'A', 'kind': 'same'}]})

    def test_the_kids_case_standard_item_wins_over_the_channel_4_item(self):
        rows = [row('d5', 'A001_A021_10313Q_001.R3D', '/m/a', std()), row('b2', 'A001_A021_10313Q_001.R3D', '/m/a', only4())]
        keep, dups = dedupe_clips(rows)
        self.assertEqual([r['clip_id'] for r in keep], ['d5']); self.assertEqual(dups, {'d5': [{'clip_id': 'b2', 'name': 'A001_A021_10313Q_001.R3D', 'kind': 'standard'}]})

    def test_standard_item_wins_even_when_listed_after_the_custom_one(self):
        rows = [row('b2', 'A', '/m/a', only4()), row('x', 'other', '/m/o', std()), row('d5', 'A', '/m/a', std()), row('m', 'A', '/m/a', muted())]
        keep, dups = dedupe_clips(rows)
        self.assertEqual([r['clip_id'] for r in keep], ['x', 'd5'])                                   # order kept; the standard item stays where it is listed
        self.assertEqual(sorted(d['clip_id'] for d in dups['d5']), ['b2', 'm'])

    def test_several_custom_mappings_and_no_standard_is_refused_clearly(self):
        with self.assertRaises(StageError) as cm: dedupe_clips([row('1', 'A021', '/m/a', only4()), row('2', 'A021', '/m/a', muted())])
        self.assertIn('A021 is in the selection more than once', str(cm.exception)); self.assertIn('Untick all but one', str(cm.exception))

    def test_analyze_reports_conflicts_without_raising(self):
        keep, dups, conf = analyze([row('1', 'A021', '/m/a', only4()), row('2', 'A021', '/m/a', muted()), row('3', 'z', '/m/z', std())])
        self.assertEqual([r['clip_id'] for r in keep], ['1', '2', '3']); self.assertEqual(dups, {}); self.assertEqual(conf, {'2': {'with': 'A021'}})

    def test_rows_without_a_path_are_never_merged(self):
        rows = [row('1', 'x', '', std()), row('2', 'y', '', std())]
        self.assertEqual(dedupe_clips(rows)[0], rows)


if __name__ == '__main__':
    unittest.main()
