"""The "ProRes encoder" setting: default unchanged, Apple route arguments, availability probe, fallback. A fake ffmpeg stands in for the real one;
the real-encode check is tests/real_prores_encoders.py."""
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from proxymity import formats as F
from proxymity import ui_settings
from proxymity.common import StageError

# The exact lists the encoder produced before the setting existed (captured from the code at the time; a default run must never change).
BEFORE = {
    'h264_allI': ['-c:v', 'libx264', '-profile:v', 'high', '-pix_fmt', 'yuv420p', '-g', '1', '-bf', '0', '-b:v', '7777k'],
    'prores_422_proxy': ['-c:v', 'prores_ks', '-profile:v', '0', '-vendor', 'apl0', '-pix_fmt', 'yuv422p10le'],
    'prores_422_lt': ['-c:v', 'prores_ks', '-profile:v', '1', '-vendor', 'apl0', '-pix_fmt', 'yuv422p10le'],
    'dnxhr_lb': ['-c:v', 'dnxhd', '-profile:v', 'dnxhr_lb', '-pix_fmt', 'yuv422p'],
}


def fake_runner(encoders_text='V....D prores_videotoolbox VideoToolbox ProRes Encoder', encode_rc=0, log=None, raises=None):
    def run(argv):
        if log is not None:
            log.append(list(argv))
        if raises:
            raise raises
        if '-encoders' in argv:
            return 0, encoders_text
        return encode_rc, 'Error: could not open codec' if encode_rc else ''
    return run


class DefaultIsUnchanged(unittest.TestCase):
    def test_default_argument_lists_are_exactly_the_old_ones(self):
        for fmt, want in BEFORE.items():
            self.assertEqual(F.video_args(fmt, 7777), want, fmt)
            self.assertEqual(F.video_args(fmt, 7777, 'ffmpeg'), want, fmt)

    def test_default_setting_is_ffmpeg(self):
        self.assertEqual(F.DEFAULT_PRORES_ENCODER, 'ffmpeg')
        self.assertEqual(ui_settings.DEFAULT_SETTINGS['prores_encoder'], 'ffmpeg')

    def test_encoder_names_for_audit(self):
        self.assertEqual(F.encoder_name('prores_422_proxy'), 'prores_ks')
        self.assertEqual(F.encoder_name('prores_422_lt', 'apple'), 'prores_videotoolbox')
        self.assertEqual(F.encoder_name('h264_allI', 'apple'), 'libx264')
        self.assertEqual(F.encoder_name('dnxhr_lb', 'apple'), 'dnxhd')


class AppleArguments(unittest.TestCase):
    def test_apple_route_maps_profiles_and_takes_no_vendor(self):
        for fmt, profile in (('prores_422_proxy', '0'), ('prores_422_lt', '1')):
            args = F.video_args(fmt, None, 'apple')
            self.assertEqual(args[:4], ['-c:v', 'prores_videotoolbox', '-profile:v', profile])
            self.assertNotIn('-vendor', args)
            self.assertEqual(args[args.index('-pix_fmt') + 1], 'yuv422p10le')

    def test_other_formats_ignore_the_choice(self):
        for fmt in ('h264_allI', 'dnxhr_lb'):
            self.assertEqual(F.video_args(fmt, 7777, 'apple'), BEFORE[fmt])

    def test_bad_value_refused(self):
        for bad in ('Apple', '', None, 1, 'videotoolbox'):
            with self.assertRaises(StageError):
                F.validate_prores_encoder(bad)
        with self.assertRaises(StageError):
            F.video_args('prores_422_proxy', None, 'nope')


class Probe(unittest.TestCase):
    def setUp(self):
        F.reset_probe_cache()
        self.addCleanup(F.reset_probe_cache)

    def test_available_needs_listing_and_a_working_test_encode(self):
        log = []
        p = F.apple_prores_probe(fake_runner(log=log))
        self.assertTrue(p['available'])
        self.assertEqual(len(log), 2)
        test = log[1]
        self.assertIn('prores_videotoolbox', test)
        self.assertIn('-frames:v', test)
        self.assertEqual(test[test.index('-frames:v') + 1], '1')

    def test_not_listed_is_unavailable_and_skips_the_test_encode(self):
        log = []
        p = F.apple_prores_probe(fake_runner(encoders_text='V....D prores_ks ...', log=log))
        self.assertEqual((p['available'], p['reason']), (False, F.APPLE_UNAVAILABLE))
        self.assertEqual(len(log), 1)

    def test_listed_but_test_encode_fails_is_unavailable(self):
        p = F.apple_prores_probe(fake_runner(encode_rc=1))
        self.assertEqual((p['available'], p['reason']), (False, 'This ffmpeg or Mac has no Apple ProRes encoder'))
        self.assertIn('failed', p['detail'])

    def test_no_ffmpeg_at_all_is_unavailable_not_an_error(self):
        p = F.apple_prores_probe(fake_runner(raises=FileNotFoundError('ffmpeg')))
        self.assertFalse(p['available'])

    def test_environment_switch_forces_unavailable_without_running_anything(self):
        with patch.dict(os.environ, {'PROXYMITY_APPLE_PRORES': 'off'}), patch.object(F, '_run', side_effect=AssertionError('must not run')):
            self.assertFalse(F.apple_prores_probe()['available'])

    def test_result_is_cached_for_the_process(self):
        calls = []
        def run(argv):
            calls.append(argv)
            return (0, 'prores_videotoolbox') if '-encoders' in argv else (0, '')
        with patch.object(F, '_run', side_effect=run), patch.dict(os.environ, {'PROXYMITY_APPLE_PRORES': ''}):
            self.assertTrue(F.apple_prores_probe()['available'])
            self.assertTrue(F.apple_prores_probe()['available'])
        self.assertEqual(len(calls), 2)   # one listing + one test encode, once

    def test_real_subprocess_path_with_a_fake_ffmpeg_on_path(self):
        with tempfile.TemporaryDirectory() as d:
            for name, body in (('ok', '#!/bin/sh\ncase "$*" in *-encoders*) echo " V....D prores_videotoolbox VideoToolbox";; esac\nexit 0\n'),
                               ('bad', '#!/bin/sh\ncase "$*" in *-encoders*) echo " V....D prores_videotoolbox VideoToolbox"; exit 0;; esac\nexit 1\n')):
                bin_dir = Path(d) / name
                bin_dir.mkdir()
                exe = bin_dir / 'ffmpeg'
                exe.write_text(body)
                exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
                F.reset_probe_cache()
                with patch.dict(os.environ, {'PATH': f'{bin_dir}:/usr/bin:/bin', 'PROXYMITY_APPLE_PRORES': ''}):
                    self.assertEqual(F.apple_prores_probe()['available'], name == 'ok', name)


class Fallback(unittest.TestCase):
    OK = {'available': True, 'reason': ''}
    NO = {'available': False, 'reason': F.APPLE_UNAVAILABLE}

    def test_ffmpeg_is_chosen_without_probing(self):
        def boom():
            raise AssertionError('probed')
        with patch.object(F, 'apple_prores_probe', side_effect=boom):
            self.assertEqual(F.resolve_prores_encoder('ffmpeg', 'prores_422_proxy'), ('ffmpeg', ''))
            self.assertEqual(F.resolve_prores_encoder('apple', 'h264_allI'), ('ffmpeg', ''))      # not a ProRes format: not used, not probed
            self.assertEqual(F.resolve_prores_encoder('apple', 'dnxhr_lb'), ('ffmpeg', ''))

    def test_apple_when_available(self):
        self.assertEqual(F.resolve_prores_encoder('apple', 'prores_422_lt', self.OK), ('apple', ''))

    def test_saved_apple_without_the_encoder_runs_as_ffmpeg_and_says_so(self):
        enc, note = F.resolve_prores_encoder('apple', 'prores_422_proxy', self.NO)
        self.assertEqual(enc, 'ffmpeg')
        self.assertIn('Apple', note)
        self.assertIn('ffmpeg encoder was used instead', note)
        self.assertEqual(F.video_args('prores_422_proxy', None, enc), BEFORE['prores_422_proxy'])


class PageState(unittest.TestCase):
    def test_state_for_prores_h264_and_missing_apple(self):
        s = F.prores_state({'format': 'prores_422_lt', 'prores_encoder': 'apple'}, {'available': False, 'reason': F.APPLE_UNAVAILABLE})
        self.assertEqual((s['selected'], s['effective'], s['used'], s['apple_available'], s['reason']), ('apple', 'ffmpeg', True, False, F.APPLE_UNAVAILABLE))
        s = F.prores_state({'format': 'h264_allI'}, {'available': True, 'reason': ''})
        self.assertEqual((s['selected'], s['used']), ('ffmpeg', False))
        self.assertEqual([o['label'] for o in s['options']], ['ffmpeg', 'Apple'])

    def test_state_does_not_probe_for_h264_with_the_default(self):
        with patch.object(F, 'apple_prores_probe', side_effect=AssertionError('probed')):
            self.assertFalse(F.prores_state({'format': 'h264_allI', 'prores_encoder': 'ffmpeg'})['used'])


class SettingsFile(unittest.TestCase):
    def test_round_trip_default_invalid_and_apple(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'settings.json'
            self.assertEqual(ui_settings.load_settings(path)['prores_encoder'], 'ffmpeg')
            path.write_text(json.dumps({'prores_encoder': 'bogus'}))
            self.assertEqual(ui_settings.load_settings(path)['prores_encoder'], 'ffmpeg')
            saved = ui_settings.save_settings({'prores_encoder': 'apple'}, path)
            self.assertEqual(saved['prores_encoder'], 'apple')
            self.assertEqual(ui_settings.load_settings(path)['prores_encoder'], 'apple')
            with self.assertRaises(StageError):
                ui_settings.save_settings({'prores_encoder': 'bogus'}, path)

    def test_old_settings_file_without_the_key_gets_the_default(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'settings.json'
            path.write_text(json.dumps({'format': 'prores_422_proxy'}))
            self.assertEqual(ui_settings.load_settings(path)['prores_encoder'], 'ffmpeg')


class SpecAndJob(unittest.TestCase):
    def test_video_block_records_apple_only_when_chosen(self):
        from proxymity.production import video_block
        self.assertNotIn('prores_encoder', video_block('prores_422_proxy', 4, 0))
        self.assertNotIn('prores_encoder', video_block('prores_422_proxy', 4, 0, 'ffmpeg'))
        self.assertEqual(video_block('prores_422_lt', 4, 0, 'apple')['prores_encoder'], 'apple')
        self.assertNotIn('prores_encoder', video_block('dnxhr_lb', 4, 0, 'apple'))
        self.assertNotIn('prores_encoder', video_block('h264_allI', 4, 7777, 'apple'))


if __name__ == '__main__':
    unittest.main()
