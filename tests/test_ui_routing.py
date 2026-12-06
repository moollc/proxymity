"""Unit tests for audio routing preview formatting."""
import unittest
import uuid
from proxymity.ui_routing import (
    format_offset_samples,
    parse_slot_routing,
    format_routing_preview,
    format_clips_summary,
)

from tests.repo_layout import checkout_root

FIXTURES = checkout_root() / 'tests' / 'fixtures' / '_scratch'

class UIRoutingTests(unittest.TestCase):
    def setUp(self):
        self.fixture = FIXTURES / uuid.uuid4().hex
        self.fixture.mkdir(parents=True)

    def test_format_offset_samples(self):
        self.assertEqual(format_offset_samples(0), "0 smp")
        self.assertIn("+1200 smp", format_offset_samples(1200, 48000))
        self.assertIn("-2400 smp", format_offset_samples(-2400, 48000))
        self.assertIn("25.0ms", format_offset_samples(1200, 48000))

    def test_parse_slot_routing_pure_embedded_camera(self):
        clip = {
            'name': 'FX6_0161.MOV',
            'path': '/media/FX6_0161.MOV',
            'audio_mapping': {
                'embedded_audio_channels': 8,
                'linked_audio': {},
                'track_mapping': {}
            }
        }
        res = parse_slot_routing(clip)
        self.assertEqual(res['original_channels'], 8)
        self.assertEqual(len(res['slots']), 8)
        self.assertEqual(res['slots'][0]['desc'], 'Camera Ch 1')
        self.assertEqual(res['slots'][7]['desc'], 'Camera Ch 8')
        self.assertEqual(res['warnings'], [])

    def test_parse_slot_routing_linked_wav_with_mute_and_fallback(self):
        fake_wav = self.fixture / 'boom_take1.wav'
        fake_wav.write_bytes(b'RIFF....')

        clip = {
            'name': 'Interview_01.MOV',
            'path': '/media/Interview_01.MOV',
            'audio_mapping': {
                'embedded_audio_channels': 4,
                'linked_audio': {
                    '1': {
                        'path': str(fake_wav),
                        'channels': 2,
                        'offset': -1200,
                    }
                },
                'track_mapping': {
                    '1': {'channel_idx': [5], 'mute': False},  # Linked WAV Ch 1
                    '2': {'channel_idx': [6], 'mute': True},   # Linked WAV Ch 2 Muted
                    '3': {'channel_idx': [1], 'mute': False},  # Camera Ch 1
                }
            }
        }
        res = parse_slot_routing(clip)
        self.assertEqual(res['original_channels'], 4)
        self.assertEqual(len(res['slots']), 4)
        # Slot 1: Linked WAV
        self.assertIn("Linked WAV 'boom_take1.wav' Ch 1", res['slots'][0]['desc'])
        # Slot 2: Muted
        self.assertEqual(res['slots'][1]['desc'], "Muted (Silence)")
        # Slot 3: Camera Ch 1
        self.assertEqual(res['slots'][2]['desc'], "Camera Ch 1")
        # Slot 4: Trailing identity fallback to Camera Ch 4
        self.assertEqual(res['slots'][3]['desc'], "Identity Fallback (Camera Ch 4)")

    def test_parse_slot_routing_flags_missing_media(self):
        clip = {
            'name': 'Test_Missing.MOV',
            'path': '/media/Test_Missing.MOV',
            'audio_mapping': {
                'embedded_audio_channels': 2,
                'linked_audio': {
                    '1': {
                        'path': '/non/existent/missing_audio.wav',
                        'channels': 1,
                        'offset': 0,
                    }
                },
                'track_mapping': {
                    '1': {'channel_idx': [3], 'mute': False}
                }
            }
        }
        res = parse_slot_routing(clip)
        self.assertTrue(res['slots'][0].get('missing'))
        self.assertIn("[MISSING MEDIA: missing_audio.wav]", res['slots'][0]['desc'])

    def test_format_routing_preview_and_summary(self):
        clip = {
            'name': 'A01_Clip.MOV',
            'path': '/media/A01_Clip.MOV',
            'audio_mapping': {'embedded_audio_channels': 2}
        }
        preview = format_routing_preview([clip])
        self.assertIn("AUDIO OUTPUT ROUTING PREVIEW", preview)
        self.assertIn("Slot 01: Camera Ch 1", preview)
        self.assertIn("Slot 02: Camera Ch 2", preview)
        self.assertIn("Media Pool audio mapping (Default)", preview)

        summary = format_clips_summary([clip])
        self.assertIn("A01_Clip.MOV", summary)
        self.assertIn("2 chs embedded", summary)

if __name__ == '__main__':
    unittest.main()
