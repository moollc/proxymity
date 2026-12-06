import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from proxymity import burnin_layout as layout, burnin_presets, burnin_resolve_parser as parser, osdeps
from proxymity.common import StageError

from tests.repo_layout import burnin_sample_dir

SAMPLES = burnin_sample_dir()

class PresetParityTests(unittest.TestCase):
    def test_real_exports_and_mapping(self):
        data = (SAMPLES / '4kProxy Burn In.xml').read_bytes()
        p = parser.parse_xml(data)
        self.assertEqual([d['type'] for d in p['diagnostics']], [4, 256, 4096, 65536, 524288])
        self.assertTrue(all(d['status'] == 'recognised' for d in p['diagnostics']))
        self.assertEqual([x['field'] for x in p['layout']['items']], ['source_tc', 'clip_name', 'take', 'date_recorded', 'camera'])
        self.assertTrue(all(d['status'] == 'unrecognised' for d in parser.parse_xml(data, auto_types=False)['diagnostics']))
        p = parser.parse_xml(data, {'0': 'source_tc', '1': 'omit'})
        self.assertEqual(p['layout']['items'][0]['field'], 'source_tc')
        self.assertEqual(p['diagnostics'][1]['status'], 'omitted')
        self.assertEqual(parser.parse_xml((SAMPLES / 'Proxy-h264-iFrame Render.xml').read_bytes())['layout']['items'], [])

    def test_evidence_table_and_resolve_metadata_boxes(self):
        evidence_root = SAMPLES.parent
        for _, _, path in parser.TYPE_TABLE.values():
            self.assertTrue((evidence_root / path).is_file(), path)
        data = (SAMPLES / '4kProxy Burn In.xml').read_bytes()
        parsed = parser.parse_xml(data)
        metadata = {'take':'PXMTAKE03', 'camera':'PXMCAM06', 'date_recorded':'2026-11-15'}
        overlay = layout.build_overlay(parsed['layout'], width=1920, height=1080, filename='synthetic-full-4ch.mov', tc='01:00:00:00', fps='24', metadata=metadata)
        boxes = {b['field']: (overlay.x+b['x'], overlay.y+b['y'], b['w'], b['h']) for b in overlay.boxes}
        self.assertEqual(set(boxes), {'source_tc','clip_name','take','date_recorded','camera'})
        self.assertLessEqual(abs(boxes['source_tc'][0]-40), 2)
        self.assertLessEqual(abs(boxes['source_tc'][1]-960), 2)
        self.assertLessEqual(abs(boxes['take'][0]-40), 2)
        self.assertLessEqual(abs(boxes['take'][1]-855), 2)
        self.assertLessEqual(abs(boxes['date_recorded'][0]-365), 3)
        self.assertLessEqual(abs((boxes['clip_name'][0]+boxes['clip_name'][2])-1875), 3)
        for b in overlay.boxes:
            pixels = overlay.image(0).getchannel('A').crop((b['x'], b['y'], b['x'] + b['w'], b['y'] + b['h']))
            self.assertIsNotNone(pixels.getbbox(), b['field'])
        blank = layout.build_overlay(parsed['layout'], width=1920, height=1080, filename='a.mov', tc='01:00:00:00', fps='24', metadata={})
        self.assertTrue(any('take' in n and 'camera' in n for n in blank.notes))
        for typ in (16,64,512,1024,32768,131072,1048576,8388608,16777216,134217728,268435456,536870912,1073741824,2147483648,2097152,4194304):
            sample = data.replace(b'<Type>4</Type>', f'<Type>{typ}</Type>'.encode(), 1)
            self.assertEqual(parser.parse_xml(sample)['diagnostics'][0]['status'], 'unrecognised', typ)
        for typ in (1,2,262144,67108864):
            sample = data.replace(b'<Type>4</Type>', f'<Type>{typ}</Type>'.encode(), 1)
            d = parser.parse_xml(sample)['diagnostics'][0]
            self.assertEqual(d['status'], 'unsupported')
            self.assertEqual(d['choices'], ['omit'])

    def test_resolve_source_frame_is_timecode_based(self):
        data = (SAMPLES / '4kProxy Burn In.xml').read_bytes().replace(b'<Type>4</Type>', b'<Type>8</Type>', 1)
        parsed = parser.parse_xml(data)
        one = {'items':[parsed['layout']['items'][0]]}
        overlay = layout.build_overlay(one, width=960, height=540, filename='a.mov', tc='01:00:00:00', fps='24')
        self.assertEqual(overlay.boxes[0]['cells_fn'](12)[0], '86412')

    def test_legacy_manual_import_keeps_original_semantics(self):
        import base64
        import hashlib
        data = (SAMPLES / '4kProxy Burn In.xml').read_bytes()
        legacy = parser.parse_xml(data, {'0':'source_tc'}, auto_types=False)
        self.assertEqual(legacy['diagnostics'][0]['reason'], 'User mapped field; size, alignment and positioning are approximate')
        self.assertEqual(legacy['diagnostics'][0]['choices'], parser.LEGACY_CHOICES)
        source = {'format':'resolve-xml', 'name':'old.xml', 'sha256':hashlib.sha256(data).hexdigest(), 'xml_base64':base64.b64encode(data).decode()}
        with tempfile.TemporaryDirectory() as temp:
            store = burnin_presets.PresetStore(Path(temp))
            old = store.create('Old', legacy['layout'], origin='file', source=source, diagnostics=legacy['diagnostics'], mappings={'0':'source_tc'})
            self.assertEqual(store.get(old['id'])['diagnostics'][0]['status'], 'mapped')
            self.assertTrue(all(d['status'] == 'unrecognised' for d in store.get(old['id'])['diagnostics'][1:]))
            with self.assertRaises(StageError): store.snapshot(old['id'])

    def test_reject_xml_attacks(self):
        for data in (b'<!DOCTYPE x [<!ENTITY e "x">]><FontRenderItemVec/>', b'<wrong/>', b'x' * (parser.MAX_XML + 1), b'\xff\x00'):
            with self.subTest(data=data[:20]), self.assertRaises(StageError): parser.parse_xml(data)
        with self.assertRaises(StageError): parser.parse_xml((SAMPLES / '4kProxy Burn In.xml').read_bytes(), {'999': 'source_tc'})

    def test_store_import_mapping_and_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            store = burnin_presets.PresetStore(Path(temp))
            a = store.create('Same', {'items': []})
            b = store.import_file(SAMPLES / '4kProxy Burn In.xml')
            self.assertEqual(len(store.list()), 2)
            mapped = store.map_items(b['id'], {'0': 'source_tc', '1': 'omit'})
            self.assertEqual(mapped['layout']['items'][0]['field'], 'source_tc')
            self.assertEqual(store.get(b['id'])['source']['sha256'], b['source']['sha256'])
            store.update(a['id'], 'Renamed', {'items': []})
            store.remove(a['id'])
            self.assertEqual(len(store.list()), 1)
            self.assertEqual(len(list((Path(temp) / 'archive').glob('*.json'))), 1)
            with self.assertRaises(StageError): store.get('user:../../escape')

    def test_import_gate_integrity_and_overlay_notes(self):
        import json
        with tempfile.TemporaryDirectory() as temp:
            store = burnin_presets.PresetStore(Path(temp))
            data = (SAMPLES / '4kProxy Burn In.xml').read_bytes().replace(b'<Type>4</Type>', b'<Type>16</Type>', 1)
            rec = store.import_bytes('unknown.xml', data)
            with self.assertRaises(StageError): store.snapshot(rec['id'])
            with self.assertRaises(StageError): store.update(rec['id'], 'bypass', {'items': [layout._item('custom', .1, .1, 'left', .04, text='fake')]})
            self.assertEqual(store.get(rec['id'])['name'], rec['name'])
            rec = store.map_items(rec['id'], {'0': 'source_tc', '1': 'omit', '2': 'omit', '3': 'omit', '4': 'omit'})
            snapshot = store.snapshot(rec['id'])
            overlay = layout.build_overlay(snapshot, width=960, height=540, filename='a.mov', tc='01:00:00:00', fps='24')
            self.assertTrue(any('approximate' in n for n in overlay.notes))
            self.assertTrue(any('omitted' in n for n in overlay.notes))
            snapshot['items'].clear()
            self.assertEqual(len(store.snapshot(rec['id'])['items']), 1)
            edited_layout = {'items': [layout._item('custom', .1, .1, 'left', .04, text='edited')]}
            store.update(rec['id'], 'Edited', edited_layout)
            self.assertEqual(store.snapshot(rec['id'])['items'], edited_layout['items'])
            self.assertTrue(any('edited by user' in n for n in store.snapshot(rec['id'])['notes']))
            path = store._path(rec['id'])
            edited = json.loads(path.read_text())
            edited['diagnostics'] = []
            path.write_text(json.dumps(edited))
            with self.assertRaises(StageError): store.snapshot(rec['id'])

    def test_fake_resolve_export(self):
        data = (SAMPLES / '4kProxy Burn In.xml').read_bytes()
        class Resolve:
            def GetBurnInPresetList(self): return ['sample']
            def ExportBurnInPreset(self, name, directory):
                (Path(directory) / 'sample.xml').write_bytes(data)
                return True
        with tempfile.TemporaryDirectory() as temp:
            record = burnin_presets.PresetStore(Path(temp)).import_resolve(Resolve(), 'sample')
            self.assertEqual(record['origin'], 'resolve')
            self.assertEqual(len(record['diagnostics']), 5)

    def test_blank_custom_fields_fonts_and_sizes(self):
        for w, h in ((320, 180), (960, 540), (640, 640)):
            blank = layout.build_overlay({'items': []}, width=w, height=h, filename='a.mov', tc='01:00:00:00', fps='24')
            self.assertEqual(set(blank.frame(0)), {0})
            items = [layout._item('custom', .05, .05, 'left', .06, text='First'), layout._item('custom', .05, .5, 'left', .06, text='Second')]
            items[0]['font'] = 'A font that is not installed 123456'
            overlay = layout.build_overlay({'items': items}, width=w, height=h, filename='a.mov', tc='01:00:00:00', fps='24', custom_text='wrong')
            self.assertTrue(any('substituted' in n for n in overlay.notes))
            self.assertNotEqual(set(overlay.frame(0)), {0})
            self.assertEqual([b['text'] for b in overlay.boxes], ['First', 'Second'])

    def test_windows_data_dir(self):
        with patch.object(osdeps, 'IS_WINDOWS', True), patch.dict('os.environ', {'APPDATA': '/tmp/roaming'}):
            self.assertEqual(osdeps.user_data_dir(), Path('/tmp/roaming/Proxymity'))
