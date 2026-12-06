import json
import os
import subprocess
import sys
import threading
import time
import unittest
import uuid
from unittest.mock import patch
from proxymity.common import StageError, evidence, run_json
from proxymity.ui_controller import prepare_retry_request, safe_cancel_worker
from proxymity.ui_routing import parse_slot_routing
from proxymity.qa import _frame_summary
from proxymity.production import compare_selected_mapping
from proxymity.ui_settings import save_settings, load_settings, validate_profile_data

from tests.repo_layout import checkout_root

ROOT = checkout_root() / 'tests' / 'fixtures' / '_scratch'

class BackendRegressions(unittest.TestCase):
    def setUp(self):
        self.d = ROOT / uuid.uuid4().hex
        self.d.mkdir(parents=True)
        self.cache = self.d / 'cache'

    def test_cache_reuse_ctime_invalidation_and_race(self):
        source = self.d / 'source'; source.write_bytes(b'one')
        calls = []
        with patch.dict(os.environ, {'PROXYMITY_EVIDENCE_CACHE': str(self.cache)}):
            def acquire(): calls.append(1); return source.read_text()
            self.assertEqual(evidence(source, 'test', acquire), 'one')
            self.assertEqual(evidence(source, 'test', acquire), 'one')
            self.assertEqual(len(calls), 1)
            old = source.stat(); source.write_bytes(b'two'); os.utime(source, ns=(old.st_atime_ns, old.st_mtime_ns))
            self.assertEqual(evidence(source, 'test', acquire), 'two')
            self.assertEqual(len(calls), 2)
            def race(): source.write_bytes(b'other'); return 'bad'
            with self.assertRaises(StageError): evidence(source, 'race', race)
            self.assertEqual(evidence(source, 'race', lambda: 'good'), 'good')
            self.assertEqual(evidence(source, 'race', lambda: 'forced', verify_full=True), 'forced')

    def test_cancel_kills_owned_probe_child(self):
        flag = self.d / 'cancel'; pidfile = self.d / 'pid'
        def cancel():
            for _ in range(100):
                if pidfile.exists(): break
                time.sleep(.02)
            flag.write_text('cancel', encoding='utf-8')
        thread = threading.Thread(target=cancel); thread.start()
        cmd = [sys.executable, '-c', 'import os,time,sys; open(sys.argv[1],"w").write(str(os.getpid())); time.sleep(30)', str(pidfile)]
        with self.assertRaises(KeyboardInterrupt): run_json(cmd, str(flag))
        thread.join(); pid = int(pidfile.read_text())
        with self.assertRaises(ProcessLookupError): os.kill(pid, 0)

    def test_cancel_does_not_kill_worker_behind_its_child(self):
        proc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(2)'])
        try:
            self.assertFalse(safe_cancel_worker(proc, self.d / 'cancel', timeout=.05))
            self.assertIsNone(proc.poll())
        finally:
            proc.terminate(); proc.wait()

    def test_retry_new_paths_and_pending_included(self):
        folder = self.d / 'old'; folder.mkdir()
        old = folder / 'partial.mov'; old.write_bytes(b'preserved')
        mapping = {'embedded_audio_channels': 1}
        spec = {'run_id':'old','output_root':str(folder/'out'),'run_dir':str(folder/'run'), 'native':{'project_id':'p','clip_id':'c','source_path':'/clip'},'qa':{'source_media_pool_mapping':mapping}}
        (folder/'worker.json').write_text(json.dumps({'specs':[spec]}))
        (folder/'report.json').write_text(json.dumps({'status':'FAIL','jobs':[]}))
        snapshot = {'project_id':'p','clips':[{'clip_id':'c','path':'/clip','audio_mapping':mapping,'existing_proxy':''}]}
        one = prepare_retry_request(folder, snapshot); two = prepare_retry_request(folder, snapshot)
        self.assertNotEqual(one['run_dir'], two['run_dir'])
        self.assertNotEqual(one['specs'][0]['output_root'], spec['output_root'])
        self.assertFalse(json.loads(one['control_path'].read_text())['resume'])
        self.assertEqual(old.read_bytes(), b'preserved')
        snapshot['clips'][0]['audio_mapping'] = {}
        with self.assertRaises(StageError): prepare_retry_request(folder, snapshot)

    def test_zero_and_unknown_mapping(self):
        parsed = parse_slot_routing({'audio_mapping': {'embedded_audio_channels': 2, 'track_mapping': {'1': {'channel_idx':[0]}}}})
        self.assertIn('Silence', parsed['slots'][0]['desc'])
        self.assertEqual(parse_slot_routing({'audio_mapping':{}})['original_channels'], 0)

    def test_selected_timeline_conflict_detected(self):
        pool = {'embedded_audio_channels': 4, 'linked_audio': {}, 'track_mapping': {'1': {'channel_idx': [5], 'mute': False}, '2': {'channel_idx': [6], 'mute': False}}}
        item = {'embedded_audio_channels': 4, 'linked_audio': {}, 'track_mapping': {'1': {'channel_idx': [6], 'mute': False}}}
        self.assertEqual(compare_selected_mapping(pool, item), 'conflict')
        item['track_mapping']['1']['channel_idx'] = [5]
        self.assertEqual(compare_selected_mapping(pool, item), 'selected_slots_match')
        self.assertEqual(compare_selected_mapping(pool, None), 'unavailable')

    def test_full_hash_setting_and_profile_persist(self):
        settings = self.d / 'settings.json'
        save_settings({'verify_full_hash': True}, path=settings)
        self.assertTrue(load_settings(path=settings)['verify_full_hash'])
        self.assertTrue(validate_profile_data({'verify_full_hash': True})['verify_full_hash'])

    def test_stream_frame_count_real_pilot(self):
        from tests.repo_layout import optional_integration_media_dir
        media = optional_integration_media_dir()
        if media is None:
            self.skipTest('optional integration media fixture not configured (set PROXYMITY_INTEGRATION_MEDIA_DIR)')
        source = next(media.glob('**/identity8.mov'), None)
        if source is None:
            self.skipTest('identity8.mov not under PROXYMITY_INTEGRATION_MEDIA_DIR')
        count, non_i = _frame_summary(source)
        self.assertEqual((count, non_i), (120, 0))
