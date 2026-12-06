import errno
import json
import os
import subprocess
import signal
import hashlib
import threading
import time
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'native'))
import console_events
import backend_prod
from prod_driver import ProductionDriver
from prod_selection import selection_fingerprint
from proxymity import encode
from proxymity.burnin_presets import PresetStore
from proxymity.burnin_layout import layout_for, validate_layout
from proxymity.burnin_resolve_parser import parse_xml
from proxymity.common import StageError
from winhost.bridge import Bridge
from tests.repo_layout import burnin_sample_dir

SAMPLE = burnin_sample_dir() / '4kProxy Burn In.xml'

class Hardening(unittest.TestCase):
    def test_nohardlink_resume_published(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t); part=root/'p.mov'; final=root/'f.mov'; part.write_bytes(b'good')
            proof=encode._artifact_proof(part,None)
            with patch.object(os, 'link', side_effect=OSError(errno.ENOTSUP,'no hardlink')):
                self.assertEqual(encode.publish_no_replace(part,final),'rename')
            prior={'state':'published','fingerprint':'fp','partial_path':str(part),'final_path':str(final),'publication_proof':proof,'qa':{'status':'PASS'}}
            (root/'manifest.json').write_text(json.dumps({'jobs':{'c':prior}}))
            job={'clip_id':'c','fingerprint':'fp','mode':'production'}
            with patch.object(encode,'_validate_job_fingerprint'), patch('proxymity.qa.verify_production_job',return_value={'status':'PASS'}):
                self.assertEqual(encode._run_job_locked(job,root,resume=True)['state'],'published')
            final.write_bytes(b'evil')
            with patch.object(encode,'_validate_job_fingerprint'), self.assertRaises(StageError):
                encode._run_job_locked(job,root,resume=True)

    def test_resume_other_output_refused(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t); a=root/'a'; b=root/'b'; a.mkdir();b.mkdir()
            live={'project_id':'p','clips':[]}; req={'request':{'output_root':str(a)}}
            (root/'request.json').write_text(json.dumps(req)); (root/'manifest.json').write_text('original')
            grants=Mock(output=b); driver=ProductionDriver(grants,settings_path=root/'s',recent_path=root/'r')
            entry={'fingerprint':selection_fingerprint(live),'sources':{}}
            driver.registry=Mock(return_value=Mock(classify=Mock(return_value=(root,entry,'interrupted'))))
            with self.assertRaisesRegex(StageError,'different output folder'):
                driver.prepare_existing(root,live,'resume',{})
            self.assertEqual((root/'manifest.json').read_text(),'original')

    def test_resume_never_recreates_missing_output(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t); srcdir=root/'sources'; srcdir.mkdir(); src=srcdir/'clip.mov'; src.write_bytes(b'x')
            missing=root/'missing'
            spec={'mode':'production','production_enabled':True,'protected_sources':True,'execution_enabled':True,
                  'resume_requested':True,'clip':{'path':str(src)},'audio_plan':{'status':'planned','blockers':[]},
                  'inputs':[{'input_id':'original','path':str(src)}],'output_root':str(missing)}
            with self.assertRaisesRegex(StageError, 'different output folder'):
                encode.build_job(spec)
            self.assertFalse(missing.exists())

    def test_scratch_preset_import_cleans_up(self):
        with tempfile.TemporaryDirectory() as t:
            store=PresetStore(Path(t)); paths=[]; data=SAMPLE.read_bytes()
            def export(name,folder):
                paths.append(Path(folder)); (Path(folder)/'preset.xml').write_bytes(data); return True
            resolve=Mock(GetBurnInPresetList=lambda:['example'],ExportBurnInPreset=export)
            store.import_resolve(resolve,'example')
            self.assertTrue(paths and all(not p.exists() for p in paths))
            def bad(name,folder): paths.append(Path(folder)); return False
            with self.assertRaises(StageError):store.import_resolve(Mock(GetBurnInPresetList=lambda:['bad'],ExportBurnInPreset=bad),'bad')
            self.assertFalse(paths[-1].exists())

    def test_console_count_and_bytes(self):
        ring=console_events.ConsoleRing()
        for _ in range(2000):ring.append('info','worker','x'*600,detail='z'*2000)
        rows,latest,truncated=ring.since(1)
        self.assertLessEqual(len(rows),200);self.assertLess(len(json.dumps(rows).encode()),600000)
        self.assertTrue(truncated);self.assertGreater(latest,1)

    def test_invalid_preset_does_not_break_state(self):
        with tempfile.TemporaryDirectory() as t:
            store=PresetStore(Path(t)); good=store.create('valid',{'items':[]})
            (Path(t)/'restored-deadbeef.json').write_text('{}')
            (Path(t)/'07000000-0000-0000-0000-000000000000.json').write_text('{')
            (Path(t)/'08000000-0000-0000-0000-000000000000.json').write_text(json.dumps({'version':1,'id':'wrong'}))
            backend=backend_prod.ProductionBackend.__new__(backend_prod.ProductionBackend);backend.burnin_store=store
            backend._burnin_resolve_names=[];backend._burnin_resolve_error=None;backend.reader_kind='injected-test';backend._burnin_last_action=None
            state=backend._burnin_state('classic',{'settings_state':{'settings':{'burn_enabled':True}}})
            self.assertIn(good['id'],[o['id'] for o in state['options']]);self.assertEqual(len(state['invalid']),3)
            self.assertNotIn(t,json.dumps(state['invalid']))

    def test_export_scratch_clean_after_success_and_failure(self):
        with tempfile.TemporaryDirectory() as t:
            backend=backend_prod.ProductionBackend.__new__(backend_prod.ProductionBackend);backend.burnin_store=PresetStore(Path(t))
            xml=SAMPLE.read_bytes()
            def export(name,folder): (Path(folder)/'preset.xml').write_bytes(xml);return True
            paths=[]
            def tracked(name,folder):
                paths.append(Path(folder)); return export(name,folder)
            def failed(name,folder):
                paths.append(Path(folder)); return False
            backend._export_resolve_burnin(Mock(ExportBurnInPreset=tracked),'example')
            with self.assertRaises(StageError):backend._export_resolve_burnin(Mock(ExportBurnInPreset=failed),'bad')
            self.assertTrue(all(not p.exists() for p in paths))
            scratch=Path(t)/'scratch';self.assertFalse(scratch.exists() and list(scratch.iterdir()))

    def test_refresh_releases_export_directory(self):
        with tempfile.TemporaryDirectory() as t:
            backend=backend_prod.ProductionBackend.__new__(backend_prod.ProductionBackend)
            backend.burnin_store=PresetStore(Path(t)); backend.lock=threading.RLock()
            backend.controller=Mock(); backend.controller._busy.return_value=False
            backend._respond=Mock(return_value={});paths=[];data=SAMPLE.read_bytes()
            def export(name,folder):
                paths.append(Path(folder)); (Path(folder)/'preset.xml').write_bytes(data);return True
            backend._resolve_burnin_app=Mock(return_value=Mock(GetBurnInPresetList=lambda:['example'],ExportBurnInPreset=export))
            backend._burnin_action('burnin_refresh',{})
            self.assertEqual(backend._burnin_resolve_names,['example'])
            self.assertTrue(paths and all(not p.exists() for p in paths))

    def test_long_layout_and_import_refused(self):
        item=layout_for('dailies')['items'][0]; item['text']='x'*201
        with self.assertRaises(StageError):validate_layout({'items':[item]})
        xml=SAMPLE.read_bytes(); xml=xml.replace(b'<Text/>',b'<Text>'+b'x'*201+b'</Text>',1)
        with self.assertRaises(StageError):parse_xml(xml)

    def test_bridge_depth_log_and_grant(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);sent=[]
            host=Bridge(token='t',backend=lambda x:(sent.append(x) or {'ok':True}),choose=lambda a:str(root),opener=lambda p:None,run_root=str(root/'missing'))
            def req(action,payload,rid):return host.dispatch({'token':'t','request':{'id':rid,'action':action,'payload':payload}},main_frame=True)
            self.assertTrue(req('log_client',{'kind':'error','message':'oops','where':'page'},'request-1')['ok'])
            self.assertFalse(req('log_client',{'kind':'error','message':{'kind':'nested'}},'request-2')['ok'])
            v='x'
            for _ in range(40):v=[v]
            self.assertFalse(req('update',{'changes':v},'request-3')['ok'])
            for _ in range(600):v=[v]
            self.assertFalse(req('update',{'changes':v},'request-4')['ok'])
            self.assertFalse(req('choose_output',{},'request-5')['ok']);self.assertEqual(len(sent),1)

    def test_guard_bad_envelope_no_traceback(self):
        result=subprocess.run([sys.executable,str(ROOT/'native/guard_prod.py')],capture_output=True,text=True,env={**os.environ,'PYTHONPATH':str(ROOT)})
        self.assertEqual(result.returncode,2);self.assertNotIn('Traceback',result.stderr)

    def test_guard_stops_its_worker_on_guard_only_term(self):
        if os.name == 'nt': self.skipTest('POSIX process group test')
        with tempfile.TemporaryDirectory() as t:
            root = Path(t); pkg = root/'proxymity'; pkg.mkdir()
            (pkg/'__init__.py').write_text("__path__.append(" + repr(str(ROOT/'proxymity')) + ")")
            pidfile = root/'worker.pid'
            (pkg/'production_worker.py').write_text("import os,time\nfrom pathlib import Path\nPath(" + repr(str(pidfile)) + ").write_text(str(os.getpid()))\ntime.sleep(60)\n")
            (root/'backend-run-index.json').write_text('{}'); control = root/'control.json'; control.write_text('{}')
            envfile = root/'env.json'
            envfile.write_text(json.dumps({'workspace':str(root),'control':str(control),'report':str(root/'report.json'),
                                            'control_sha256':hashlib.sha256(control.read_bytes()).hexdigest(),
                                            'identities':{},'parent_pid':os.getpid()}))
            proc=subprocess.Popen([sys.executable,str(ROOT/'native/guard_prod.py'),str(envfile)],start_new_session=True, cwd=str(root),
                                  env={**os.environ,'PYTHONPATH':str(root)})
            try:
                for _ in range(200):
                    if pidfile.exists(): break
                    time.sleep(.02)
                self.assertTrue(pidfile.exists()); worker=int(pidfile.read_text())
                os.kill(proc.pid,signal.SIGTERM); proc.wait(timeout=5)
                for _ in range(100):
                    status=subprocess.run(['ps','-o','stat=','-p',str(worker)],capture_output=True,text=True).stdout.strip()
                    if not status or status.startswith('Z'): break
                    time.sleep(.02)
                self.assertTrue(not status or status.startswith('Z'), status)
            finally:
                if proc.poll() is None:
                    os.killpg(proc.pid,signal.SIGKILL);proc.wait()

    def test_guard_bad_report_is_clean_and_does_not_overwrite(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);report=root/'report.json';report.write_text('original')
            envfile=root/'env.json';envfile.write_text(json.dumps({'report':str(report),'workspace':str(root/'missing')}))
            result=subprocess.run([sys.executable,str(ROOT/'native/guard_prod.py'),str(envfile)],capture_output=True,text=True,env={**os.environ,'PYTHONPATH':str(ROOT)})
            self.assertEqual(result.returncode,2);self.assertNotIn('Traceback',result.stderr);self.assertEqual(report.read_text(),'original')

    def test_guard_refuses_existing_report_with_valid_envelope(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t); (root/'backend-run-index.json').write_text('{}')
            control=root/'control';control.write_text('{}');report=root/'report';report.write_text('preserved')
            envfile=root/'envelope';envfile.write_text(json.dumps({'workspace':str(root),'control':str(control),'report':str(report),
                'control_sha256':hashlib.sha256(control.read_bytes()).hexdigest(),'identities':{}}))
            result=subprocess.run([sys.executable,str(ROOT/'native/guard_prod.py'),str(envfile)],
                                  capture_output=True,text=True,env={**os.environ,'PYTHONPATH':str(ROOT)})
            self.assertEqual(result.returncode,2)
            self.assertIn('report already exists',result.stderr)
            self.assertNotIn('Traceback',result.stderr)
            self.assertEqual(report.read_text(),'preserved')

    def test_console_snapshot_is_bounded(self):
        backend=backend_prod.ProductionBackend.__new__(backend_prod.ProductionBackend)
        backend.console_ring=console_events.ConsoleRing();backend._console_progress_watch=Mock()
        backend._console_legacy_tab=Mock(return_value={'console_reply':{'text':'\U0001f600'*1000000}})
        reply=backend._console({'since_seq':1,'snapshot':'full'})
        self.assertLess(len(json.dumps(reply).encode()),250000)
        self.assertTrue(reply['console_stream']['truncated'])

    def test_resolve_refresh_holds_lock_documented(self):
        backend=backend_prod.ProductionBackend.__new__(backend_prod.ProductionBackend)
        backend.lock=threading.RLock();backend.controller=Mock();backend.controller._busy.return_value=False
        entered=threading.Event();release=threading.Event()
        def slow(): entered.set(); release.wait(2);return Mock(GetBurnInPresetList=lambda:[])
        backend._resolve_burnin_app=slow;backend._respond=Mock(return_value={})
        thread=threading.Thread(target=backend._burnin_action,args=('burnin_refresh',{}));thread.start()
        try:
            self.assertTrue(entered.wait(1));self.assertFalse(backend.lock.acquire(timeout=.05))
        finally: release.set();thread.join(3)

    def test_duplicate_output_message(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'final.mov';p.write_bytes(b'x')
            with self.assertRaisesRegex(StageError,'Replicate source folders'):
                encode.prepare_output_paths(p,Path(t)/'part.mov',resume=False)

if __name__ == '__main__': unittest.main()
