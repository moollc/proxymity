"""A proxy keeps its source's own audio track count; surplus tracks in Resolve's mapping are reported, not carried and not an error."""
from unittest import TestCase
from unittest.mock import patch

from proxymity.audioplan import plan_audio
from proxymity.production import audio_inputs, extra_tracks, mapped_indices


def mono_tracks(n):
    return {str(i): {'channel_idx': [i], 'mute': False, 'type': 'mono'} for i in range(1, n + 1)}


class ExtraTrackTests(TestCase):
    def test_fifteen_mono_tracks_on_an_eight_channel_clip(self):
        m = {'track_mapping': mono_tracks(15)}
        self.assertEqual(mapped_indices(m), list(range(1, 16)))
        x = extra_tracks(m, 8)
        self.assertEqual((x['resolve_tracks'], x['source_tracks'], x['not_carried'], x['camera'], x['recorder'], x['silent']), (15, 8, 7, 0, 7, 0))

    def test_no_surplus_means_no_note(self):
        self.assertIsNone(extra_tracks({'track_mapping': mono_tracks(8)}, 8))
        self.assertIsNone(extra_tracks({'track_mapping': {'1': {'channel_idx': [9, 10], 'mute': False, 'type': 'stereo'}}}, 8))
        self.assertIsNone(extra_tracks({}, 8))
        self.assertIsNone(extra_tracks(None, 8))

    def test_muted_and_unconnected_surplus_is_counted_as_silent(self):
        m = {'track_mapping': {'1': {'channel_idx': list(range(1, 5)), 'mute': False}, '2': {'channel_idx': [5, 6], 'mute': True}, '3': {'channel_idx': [0], 'mute': False}}}
        x = extra_tracks(m, 4)
        self.assertEqual((x['not_carried'], x['silent'], x['camera'], x['recorder']), (3, 3, 0, 0))

    def test_tracks_are_counted_in_numeric_order(self):
        m = {'track_mapping': {'10': {'channel_idx': [10]}, '2': {'channel_idx': [2]}, '1': {'channel_idx': [1]}}}
        self.assertEqual(mapped_indices(m), [1, 2, 10])


class AudioInputsTruncation(TestCase):
    def setUp(self):
        for target, kwargs in (('proxymity.production.identity', dict(return_value={'fixture': True})),
                               ('proxymity.production.evidence', dict(side_effect=lambda path, field, acquire: acquire())),
                               ('proxymity.production.Path.is_file', dict(return_value=True)),
                               ('proxymity.production.ffprobe', dict(side_effect=lambda path: {'streams': [{'index': 0, 'codec_type': 'audio', 'channels': 1, 'sample_rate': '48000'}], 'format': {'duration': '4.0'}}))):
            p = patch(target, **kwargs)
            p.start()
            self.addCleanup(p.stop)

    def clip(self, n=8):
        return {'clip_id': 'c', 'path': '/camera.mxf', 'original_embedded_audio_channel_count': n, 'video': {'duration_seconds': 4.0},
                'embedded_audio_streams': [{'stream_index': i, 'channels': 1, 'sample_rate': 48000} for i in range(n)]}

    def linked(self, k):
        return {str(i): {'channels': '1', 'offset': 3649645, 'path': f'/rec{i}.wav'} for i in range(1, k + 1)}

    def test_the_fifteen_track_clip_that_failed_a_real_run_now_plans(self):
        clip = self.clip()
        mapping = {'embedded_audio_channels': 8, 'linked_audio': self.linked(7), 'track_mapping': mono_tracks(15)}
        inputs, slots, blockers = audio_inputs(clip, mapping)
        self.assertEqual(blockers, [])
        self.assertEqual(len(slots), 8)                                          # the source's own count
        self.assertEqual([(s['input_id'], s['channel']) for s in slots], [('original', i) for i in range(1, 9)])
        (note,) = clip['audio_notes']
        self.assertEqual((note['resolve_tracks'], note['not_carried'], note['recorder']), (15, 7, 7))
        clip['mapping_snapshots'] = {'source_media_pool': {'slots': slots}, 'selected_timeline_override': None}
        plan = plan_audio(clip, inputs)
        self.assertEqual(plan['status'], 'planned', plan['blockers'])
        self.assertEqual(len(plan['slots']), 8)
        self.assertEqual(plan['audio_notes'][0]['not_carried'], 7)

    def test_a_recorder_channel_inside_the_first_tracks_is_kept(self):
        clip = self.clip()
        tracks = mono_tracks(15)
        tracks['3'] = {'channel_idx': [9], 'mute': False, 'type': 'mono'}   # output 3 deliberately fed by recorder 1
        inputs, slots, blockers = audio_inputs(clip, {'embedded_audio_channels': 8, 'linked_audio': self.linked(7), 'track_mapping': tracks})
        self.assertEqual(blockers, [])
        self.assertEqual((slots[2]['input_id'], slots[2]['channel']), ('linked_1', 1))
        self.assertEqual(len(slots), 8)

    def test_every_clip_keeps_its_own_count(self):
        for n in (1, 2, 4, 8):
            clip = self.clip(n)
            _, slots, blockers = audio_inputs(clip, {'embedded_audio_channels': n, 'linked_audio': self.linked(7), 'track_mapping': mono_tracks(n + 7)})
            self.assertEqual(blockers, [], n)
            self.assertEqual(len(slots), n, n)
