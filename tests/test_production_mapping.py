from unittest import TestCase
from unittest.mock import patch
from proxymity.production import audio_inputs

class ProductionMappingTests(TestCase):
    def setUp(self):
        identity_patch = patch('proxymity.production.identity', return_value={'fixture': True})
        evidence_patch = patch('proxymity.production.evidence', side_effect=lambda path, field, acquire: acquire())
        identity_patch.start(); evidence_patch.start()
        self.addCleanup(identity_patch.stop); self.addCleanup(evidence_patch.stop)
    def clip(self):
        return {'path':'/camera.mov','original_embedded_audio_channel_count':4,
                'video':{'duration_seconds':4.0},'embedded_audio_streams':[{'stream_index':1,'channels':4,'sample_rate':48000}]}
    def probe(self,path):
        return {'streams':[{'index':0,'codec_type':'audio','channels':2,'sample_rate':'48000'}], 'format':{'duration':'4.0'}}
    @patch('proxymity.production.Path.is_file',return_value=True)
    @patch('proxymity.production.ffprobe')
    def test_stereo_track_flattens_into_physical_slots_and_preserves_remaining_identity(self,probe,is_file):
        probe.side_effect=self.probe
        mapping={'linked_audio':{'1':{'channels':'2','offset':-4800,'path':'/external.wav'}},
                 'track_mapping':{'1':{'channel_idx':[5,6],'mute':False,'type':'stereo'},'2':{'channel_idx':[3],'mute':False,'type':'mono'},'3':{'channel_idx':[4],'mute':False,'type':'mono'}}}
        inputs,slots,blockers=audio_inputs(self.clip(),mapping)
        self.assertEqual(blockers,[])
        self.assertEqual([(x['output_slot'],x['input_id'],x['channel']) for x in slots],[(1,'linked_1',1),(2,'linked_1',2),(3,'original',3),(4,'original',4)])
        self.assertEqual(inputs[1]['offset'],{'unit':'samples','numerator':-4800,'denominator':1,'sample_rate':48000})
    @patch('proxymity.production.Path.is_file',return_value=True)
    @patch('proxymity.production.ffprobe')
    def test_missing_mismatch_does_not_shift_later_global_indices(self,probe,is_file):
        probe.side_effect=self.probe
        mapping={'linked_audio':{'1':{'channels':'3','offset':0,'path':'/bad.wav'},'2':{'channels':'2','offset':0,'path':'/good.wav'}},
                 'track_mapping':{'1':{'channel_idx':[8],'mute':False,'type':'mono'}}}
        inputs,slots,blockers=audio_inputs(self.clip(),mapping)
        self.assertTrue(any('declares 3 channel(s), ffprobe found 2' in x for x in blockers))
        self.assertEqual(slots[0]['input_id'],'linked_2')
        self.assertEqual(slots[0]['channel'],1)
    @patch('proxymity.production.Path.is_file',return_value=True)
    @patch('proxymity.production.ffprobe')
    def test_expanded_mapping_and_unconnected_slot_are_handled(self,probe,is_file):
        probe.side_effect=self.probe
        mapping={'linked_audio':{},'track_mapping':{'1':{'channel_idx':[0,1],'mute':False,'type':'stereo'},'2':{'channel_idx':[2,3],'mute':False,'type':'stereo'},'3':{'channel_idx':[4],'mute':False,'type':'mono'}}}
        _,slots,blockers=audio_inputs(self.clip(),mapping)
        self.assertEqual(blockers,[])                      # surplus Resolve tracks are no longer a blocker
        self.assertEqual(len(slots),4)                     # the proxy keeps the source's own track count
        self.assertEqual(slots[0]['input_id'],'silence')
