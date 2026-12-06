"""Burn-in actions on the Windows bridge: all ten routed, the file import host-only as winhost-cs Authority.BurninFile does it, and
a page-sent kind refused on every one of them (H1 finding A; BURNIN-CONTRACT.md "Host-mediated file import")."""
import base64
import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('w2bridge_burnin', ROOT / 'winhost' / 'bridge.py')
b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(b)

TEN = ('burnin_list', 'burnin_refresh', 'burnin_import_resolve', 'burnin_import_file', 'burnin_create', 'burnin_update',
       'burnin_remove', 'burnin_select', 'burnin_map', 'burnin_preview')


class BurninBridge(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='proxymity-burnin-bridge-'))
        self.run = self.root / 'runs'
        self.run.mkdir()
        self.sent, self.chosen = [], []
        self.file = None          # what the host's chooser returns (None = cancelled)
        self.data = b'<xml/>'     # what the host reads from that file
        self.host = b.Bridge(token='secret', backend=self.backend, choose=self.choose, opener=lambda p: None,
                             run_root=str(self.run), read_file=lambda p: self.data)

    def backend(self, envelope):
        self.sent.append(envelope)
        return {'ok': True, 'state': {'burnin': {'options': []}}}

    def choose(self, action):
        self.chosen.append(action)
        return self.file

    def request(self, action, payload=None, rid='request-123'):
        return self.host.dispatch({'token': 'secret', 'request': {'id': rid, 'action': action, 'payload': {} if payload is None else payload}},
                                  main_frame=True)

    def test_all_ten_burnin_actions_are_routed(self):
        for action in TEN:
            with self.subTest(action=action):
                self.assertIn(action, b.ACTIONS)

    def test_a_page_kind_is_refused_on_every_burnin_action(self):
        for action in TEN:
            with self.subTest(action=action):
                reply = self.request(action, {'kind': 'burnin_file', 'name': 'x.xml', 'xml_base64': 'PHhtbC8+'}, rid='forged-' + action)
                self.assertFalse(reply['ok'])
        self.assertEqual(self.sent, [])
        self.assertEqual(self.chosen, [])

    def test_the_file_import_takes_no_payload(self):
        reply = self.request('burnin_import_file', {'name': 'x.xml', 'xml_base64': 'PHhtbC8+'})
        self.assertFalse(reply['ok'])
        self.assertEqual((self.sent, self.chosen), ([], []))

    def test_the_import_sends_only_the_host_message_with_the_file_name(self):
        self.file = str(self.root / 'presets' / 'Burn In.xml')
        self.data = b'<preset>x</preset>'
        reply = self.request('burnin_import_file')
        self.assertTrue(reply['ok'], reply)
        self.assertEqual(self.chosen, ['burnin_import_file'])
        env = self.sent[-1]
        self.assertEqual(set(env), {'kind', 'payload'})
        self.assertEqual(env['kind'], 'burnin_file')
        self.assertEqual(env['payload']['name'], 'Burn In.xml')
        self.assertEqual(base64.b64decode(env['payload']['xml_base64']), b'<preset>x</preset>')

    def test_a_cancelled_chooser_changes_nothing_and_returns_the_state(self):
        self.file = None
        reply = self.request('burnin_import_file')
        self.assertTrue(reply['ok'])
        self.assertEqual(self.sent[-1], {'kind': 'renderer', 'request': {'action': 'state', 'payload': {}}})

    def test_windows_and_posix_paths_are_reduced_to_the_file_name(self):
        for path, name in (('C:\\private\\a.xml', 'a.xml'), ('/etc/passwd/b.xml', 'b.xml'), ('\\\\server\\share\\c.xml', 'c.xml')):
            with self.subTest(path=path):
                self.file = path
                self.assertTrue(self.request('burnin_import_file', rid='request-' + name.replace('.', '-'))['ok'])
                self.assertEqual(self.sent[-1]['payload']['name'], name)

    def test_the_size_limit_is_exact(self):
        self.file = str(self.root / 'big.xml')
        self.data = b'x' * (b.MAX_BURNIN_FILE + 1)
        reply = self.request('burnin_import_file', rid='request-bigfile')
        self.assertFalse(reply['ok'])
        self.assertIn('too large', reply['error'])
        self.assertEqual([e for e in self.sent if e.get('kind') == 'burnin_file'], [])
        self.data = b'x' * b.MAX_BURNIN_FILE
        self.assertTrue(self.request('burnin_import_file', rid='request-edgefile')['ok'])


if __name__ == '__main__':
    unittest.main()
