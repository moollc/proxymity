"""Spoken result at the end of a run: SPEAK=0 wins, otherwise the voice-alerts file decides (default on)."""
import json, os, tempfile, unittest
from pathlib import Path
from unittest import mock
from proxymity.production_worker import _voice_wanted


class VoiceTests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(prefix='voice-'))
        self.f = self.d / 'voice-alerts.json'

    def test_default_on_without_file_or_key(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('SPEAK', None)
            self.assertTrue(_voice_wanted({}))
            self.assertTrue(_voice_wanted({'voice_pref': str(self.f)}))   # file missing

    def test_file_switches_it_off_and_on(self):
        os.environ.pop('SPEAK', None)
        self.f.write_text(json.dumps({'on': False}))
        self.assertFalse(_voice_wanted({'voice_pref': str(self.f)}))
        self.f.write_text(json.dumps({'on': True}))
        self.assertTrue(_voice_wanted({'voice_pref': str(self.f)}))

    def test_speak_zero_always_wins(self):
        self.f.write_text(json.dumps({'on': True}))
        with mock.patch.dict(os.environ, {'SPEAK': '0'}):
            self.assertFalse(_voice_wanted({'voice_pref': str(self.f)}))

    def test_damaged_file_means_on(self):
        os.environ.pop('SPEAK', None)
        self.f.write_text('not json')
        self.assertTrue(_voice_wanted({'voice_pref': str(self.f)}))


if __name__ == '__main__':
    unittest.main()
