"""Completion messages: defaults, safe loading, strict editing, random/single choice, fixed failure and cancel text, no shell injection."""
import json
import os
import random
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from proxymity import voice


def cfg_with(*texts, mode='random', single=0, on=None):
    return {'on': True, 'mode': mode, 'single': single, 'messages': [{'text': t, 'on': (on[i] if on else True)} for i, t in enumerate(texts)], 'fail_message': 'Failed!'}


class VoiceMessageTests(unittest.TestCase):
    def test_defaults_are_a_usable_list(self):
        d = voice.defaults()
        self.assertTrue(d['on'])
        self.assertGreaterEqual(len(d['messages']), 5)
        self.assertTrue(all(m['on'] and m['text'] for m in d['messages']))

    def test_old_file_with_only_on_flag_still_works(self):
        d = Path(tempfile.mkdtemp()) / 'v.json'
        d.write_text(json.dumps({'on': False}))
        cfg = voice.load(d)
        self.assertFalse(cfg['on'])
        self.assertEqual(cfg['messages'], voice.defaults()['messages'])

    def test_missing_or_damaged_file_gives_defaults(self):
        self.assertEqual(voice.load('/nonexistent/v.json'), voice.defaults())
        d = Path(tempfile.mkdtemp()) / 'v.json'
        d.write_text('{broken')
        self.assertEqual(voice.load(d), voice.defaults())

    def test_normalise_drops_bad_entries_and_keeps_good(self):
        cfg = voice.normalise({'messages': [{'text': 'ok', 'on': True}, {'text': '   '}, 5, {'nope': 1}], 'mode': 'weird', 'single': 99})
        self.assertEqual([m['text'] for m in cfg['messages']], ['ok'])
        self.assertEqual((cfg['mode'], cfg['single']), ('random', 0))

    def test_random_uses_only_ticked_messages(self):
        cfg = cfg_with('a', 'b', 'c', on=[False, True, False])
        picks = {voice.pick(cfg, 'PASS', 3, random.Random(i)) for i in range(30)}
        self.assertEqual(picks, {'b'})

    def test_random_with_nothing_ticked_falls_back_to_all(self):
        cfg = cfg_with('a', 'b', on=[False, False])
        self.assertIn(voice.pick(cfg, 'PASS', 1), {'a', 'b'})

    def test_random_really_varies(self):
        cfg = cfg_with('a', 'b', 'c', 'd')
        self.assertGreater(len({voice.pick(cfg, 'PASS', 1, random.Random(i)) for i in range(40)}), 1)

    def test_single_mode_always_the_chosen_one(self):
        cfg = cfg_with('a', 'b', 'c', mode='single', single=2)
        self.assertEqual({voice.pick(cfg, 'PASS', 1, random.Random(i)) for i in range(10)}, {'c'})

    def test_count_placeholder(self):
        self.assertEqual(voice.pick(cfg_with('Made {count} proxies.'), 'PASS', 7), 'Made 7 proxies.')

    def test_proxies_placeholder_pluralises(self):
        self.assertEqual(voice.pick(cfg_with('Made {proxies}.'), 'PASS', 1), 'Made 1 proxy.')
        self.assertEqual(voice.pick(cfg_with('Made {proxies}.'), 'PASS', 3), 'Made 3 proxies.')

    def test_failure_and_cancel_are_never_random_or_cheerful(self):
        cfg = cfg_with('Hooray!', 'Party time!')
        self.assertEqual(voice.pick(cfg, 'FAIL', 3), 'Failed!')
        self.assertEqual(voice.pick(cfg, 'CANCELLED', 3), voice.CANCELLED)
        self.assertNotIn('Hooray', voice.pick(cfg, 'FAIL', 3))

    def test_validate_accepts_a_good_edit(self):
        cur = voice.defaults()
        new = voice.validate_config({'mode': 'single', 'single': 1, 'messages': [{'text': 'one', 'on': True}, {'text': 'two', 'on': True}], 'fail_message': 'Bad'}, cur)
        self.assertEqual((new['mode'], new['single'], len(new['messages'])), ('single', 1, 2))
        self.assertTrue(new['on'])

    def test_validate_refuses_bad_edits(self):
        cur = voice.defaults()
        good = {'mode': 'random', 'single': 0, 'messages': [{'text': 'one', 'on': True}], 'fail_message': 'Bad'}
        bads = [dict(good, mode='x'), dict(good, messages=[]), dict(good, messages=[{'text': '', 'on': True}]),
                dict(good, messages=[{'text': 'a', 'on': False}]), dict(good, single=5), dict(good, fail_message=' '),
                dict(good, messages=[{'text': 'x' * 200, 'on': True}]), dict(good, extra=1), dict(good, messages=[{'text': 'a', 'on': 'yes'}]),
                dict(good, messages=[{'text': 'a'}])]
        for bad in bads:
            with self.assertRaises(ValueError, msg=str(bad)[:60]):
                voice.validate_config(bad, cur)

    def test_control_characters_are_removed(self):
        self.assertEqual(voice.clean_text('a\nb\x00c\td'), 'a b c d')

    def test_text_is_an_argument_never_part_of_the_command(self):
        os.environ.pop('SPEAK', None)
        evil = '"; touch /tmp/should-not-exist; echo "'
        with mock.patch('proxymity.voice.subprocess.Popen') as pop:
            voice.speak(evil)
        argv = pop.call_args[0][0]
        self.assertEqual(argv[:2], ['/bin/sh', '-c'])
        self.assertNotIn('touch', argv[2])        # the command line itself is constant
        self.assertEqual(argv[-1], voice.clean_text(evil))

    def test_speak_zero_is_silent(self):
        with mock.patch.dict(os.environ, {'SPEAK': '0'}), mock.patch('proxymity.voice.subprocess.Popen') as pop:
            voice.speak('hello')
        pop.assert_not_called()


if __name__ == '__main__':
    unittest.main()
