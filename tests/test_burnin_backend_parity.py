import base64
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'native'))
import backend_prod as B
from proxymity.burnin_presets import PresetStore
from proxymity.common import StageError

from tests.repo_layout import burnin_sample_dir

SAMPLES = burnin_sample_dir()

class BurninBackendParity(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.backend = B.ProductionBackend(lambda: {'project_id': 'p', 'project_name': 'x', 'clips': []}, settings_path=str(root/'s.json'), profiles_path=str(root/'p.json'), recent_path=str(root/'r.json'), reader_kind='injected-test')
        self.backend.burnin_store = PresetStore(root/'presets')

    def tearDown(self):
        self.temp.cleanup()

    def test_host_only_import_map_and_name(self):
        encoded = base64.b64encode((SAMPLES/'4kProxy Burn In.xml').read_bytes()).decode()
        state = self.backend.handle_host({'kind': 'burnin_file', 'payload': {'name': r'C:\\private\\preset.xml', 'xml_base64': encoded}})
        ident = state['burnin']['last_action']['id']
        self.assertEqual(self.backend.burnin_store.get(ident)['source']['name'], 'preset.xml')
        self.assertEqual(state['burnin']['selected'], ident)
        self.assertEqual(len(state['burnin']['diagnostics']), 5)
        self.assertEqual(len(state['burnin']['layout']['items']), 5)
        self.assertEqual(len(self.backend._job_options(state['settings_state']['settings'])['burnin_layout']['items']), 5)
        state = self.backend.handle_renderer({'action': 'burnin_map', 'payload': {'id': ident, 'mappings': {str(i): 'omit' for i in range(5)}}})
        self.assertEqual(state['burnin']['last_action']['id'], ident)
        state = self.backend.handle_renderer({'action': 'burnin_select', 'payload': {'id': ident}})
        self.assertEqual(state['burnin']['selected'], ident)
        self.assertEqual(self.backend._job_options(state['settings_state']['settings'])['burnin_layout']['items'], [])

    def test_host_rejects_forgery_size_and_invalid_encoding(self):
        with self.assertRaises(StageError): self.backend.handle_renderer({'action': 'burnin_import_file', 'payload': {}})
        with self.assertRaises(StageError): self.backend.handle_renderer({'action': 'burnin_create', 'payload': {'kind': 'burnin_file'}})
        with self.assertRaises(StageError): self.backend.handle_host({'kind': 'burnin_file', 'payload': {'name': 'x', 'xml_base64': '!' }})
        with self.assertRaises(StageError): self.backend.handle_host({'kind': 'burnin_file', 'payload': {'name': 'x', 'xml_base64': base64.b64encode(b'x'*524289).decode()}})
        self.assertEqual(self.backend.burnin_store.list(), [])

    def test_editor_request_shapes_and_layout_readback(self):
        item = {'field':'custom', 'x':.2, 'y':.3, 'align':'center', 'size':.005, 'fg':[.1,.2,.3], 'bg':[.4,.5,.6], 'opacity':.7, 'prefix':'P ', 'text':'Hello', 'font':'Open Sans'}
        state = self.backend.handle_renderer({'action':'burnin_create', 'payload':{'name':'Editor', 'layout':{'items':[item]}}})
        ident = state['burnin']['selected']
        self.assertEqual(state['burnin']['layout']['items'], [item])
        item2 = {**item, 'x':.4}
        state = self.backend.handle_renderer({'action':'burnin_update', 'payload':{'id':ident, 'name':'Editor 2', 'layout':{'items':[item2]}}})
        self.assertEqual(state['burnin']['layout']['items'], [item2])
        self.assertEqual(self.backend._job_options(state['settings_state']['settings'])['burnin_layout']['items'], [item2])

    def test_host_full_size_through_bounded_reader(self):
        import io
        import json
        from unittest.mock import patch
        data = b'<FontRenderItemVec><InheritedCollection/></FontRenderItemVec>'
        data += b' ' * (524288 - len(data))
        envelope = {'kind': 'burnin_file', 'payload': {'name': '/folder/valid.xml', 'xml_base64': base64.b64encode(data).decode()}}
        inp = io.StringIO(json.dumps(envelope) + '\n')
        out = io.StringIO()
        with patch.object(B, '_watch_parent'), patch.object(self.backend, 'shutdown'):
            B.serve(self.backend, stdin=inp, stdout=out)
        reply = json.loads(out.getvalue())
        self.assertTrue(reply['ok'])
        record = self.backend.burnin_store.get(reply['state']['burnin']['last_action']['id'])
        self.assertEqual(record['source']['name'], 'valid.xml')

    def test_hardware_decode_capability(self):
        from unittest.mock import patch
        with patch('settings_service.hwdecode.support', return_value={'available': False, 'why': 'unavailable'}):
            self.assertEqual(self.backend.bridge.settings.state()['hw_decode'], {'available': False, 'why': 'unavailable'})

    def test_resolve_metadata_snapshot_is_captured_once(self):
        from proxymity.production import resolve_snapshot
        class Clip:
            def __init__(self): self.reads = 0
            def GetClipProperty(self): return {'File Path':'/tmp/example.mov'}
            def GetAudioMapping(self): return {'linked_audio': {'1': {'path':'/tmp/recorder.wav'}}}
            def GetMetadata(self):
                self.reads += 1
                return {'Scene':'SC1','Take':'T2','Shot':'S3','Angle':'A4','Camera #':'C5','Date Recorded':'2026-11-15'}
            def GetUniqueId(self): return 'clip1'
            def GetName(self): return 'example.mov'
        c = Clip()
        class Pool:
            def GetSelectedClips(self): return [c]
        class Project:
            def GetMediaPool(self): return Pool()
            def GetCurrentTimeline(self): return None
            def GetUniqueId(self): return 'project1'
            def GetName(self): return 'project'
        class Manager:
            def GetCurrentProject(self): return Project()
        class Resolve:
            def GetProjectManager(self): return Manager()
        row = resolve_snapshot(Resolve())['clips'][0]
        self.assertEqual(c.reads, 1)
        self.assertEqual(row['burnin_metadata']['take'], 'T2')
        self.assertEqual(row['burnin_metadata']['date_recorded'], '2026-11-15')
        self.assertEqual(row['burnin_metadata']['camera'], 'C5')
        self.assertEqual(row['burnin_metadata']['synced_audio_name'], 'recorder.wav')
        self.assertEqual(row['burnin_metadata']['file_path'], str(Path('/tmp/example.mov').resolve()))

    def test_windows_path_filter(self):
        for p in ('C:foo', r'C:\\x', r'\\server\\share', '../x', r'a\\..\\x', 'FILE:thing', 'a\x00b'):
            self.assertTrue(B._has_forbidden({'x': p}), p)
        self.assertFalse(B._has_forbidden({'x': 'A001.mov'}))
