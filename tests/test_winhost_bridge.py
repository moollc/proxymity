"""Hostile input tests for the Windows bridge, independent of GUI or Resolve."""
import importlib.util
import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('w2bridge',ROOT/'winhost'/'bridge.py')
b=importlib.util.module_from_spec(spec);spec.loader.exec_module(b)

class BridgeTest(unittest.TestCase):
    def setUp(self):
        self.root=Path(tempfile.mkdtemp(prefix='proxymity-w2-test-'))
        self.output=self.root/'output';self.run=self.root/'runs';self.output.mkdir();self.run.mkdir()
        self.sent=[];self.opened=[];self.choice=str(self.output)
        self.host=b.Bridge(token='secret',backend=self.backend,choose=lambda action:self.choice,opener=self.opened.append,run_root=str(self.run))
    def tearDown(self):
        subprocess.run(['moved',str(self.root)],env={**os.environ,'MOVED_BY':'proxymity-tests'},capture_output=True,check=True)
    def backend(self,envelope):self.sent.append(envelope);return {'ok':True,'state':{'ok':True}}
    def request(self, action='state',payload=None,rid='request-123',**kw):
        return self.host.dispatch({'token':'secret','request':{'id':rid,'action':action,'payload':payload if payload is not None else {}}},main_frame=kw.get('main',True))
    def test_main_frame_and_token_required(self):
        self.assertIsNone(self.request(main=False));self.assertIsNone(self.host.dispatch({'token':'bad','request':{}},main_frame=True));self.assertEqual(self.sent,[])
    def test_request_id_shape_and_stripping(self):
        for rid in ('','short','a'*65,'request_123'):
            self.assertFalse(self.request(rid=rid)['ok'])
        self.assertTrue(self.request(rid='request-123')['ok']);self.assertEqual(self.sent[-1],{'kind':'renderer','request':{'action':'state','payload':{}}})
    def test_actions_and_envelope_shape(self):
        self.assertFalse(self.request('grant')['ok']);self.assertFalse(self.request('evil')['ok'])
        bad={'token':'secret','request':{'id':'request-123','action':'state','payload':{},'kind':'grant'}}
        self.assertFalse(self.host.dispatch(bad,main_frame=True)['ok']);self.assertEqual(self.sent,[])
    def test_oversize_and_nested_paths(self):
        self.assertFalse(self.request('update',{'text':'x'*9000})['ok'])
        for value in ('../a','..\\a','C:\\secret','C:relative','\\\\server\\share','/tmp/a','file:///tmp/a','~/x'):
            with self.subTest(value=value):self.assertFalse(self.request('update',{'changes':{'x':[value]}},rid='r-'+str(abs(hash(value))))['ok'])
        self.assertFalse(self.request('update',{'nested':{'path':'a'}})['ok']);self.assertEqual(self.sent,[])
    def test_duplicate_ids_are_idempotent_but_state_is_fresh(self):
        self.assertTrue(self.request('refresh')['ok']);again=self.request('refresh');self.assertTrue(again['duplicate']);self.assertEqual(len(self.sent),1)
        self.request('state');self.request('state');self.assertEqual(len(self.sent),3)
    def test_pending_duplicate_waits_and_does_not_execute_twice(self):
        entered=threading.Event();release=threading.Event();results=[]
        def slow(e):self.sent.append(e);entered.set();self.assertTrue(release.wait(3));return {'ok':True}
        self.host.backend=slow
        a=threading.Thread(target=lambda:results.append(self.request('refresh')));c=threading.Thread(target=lambda:results.append(self.request('refresh')))
        a.start();self.assertTrue(entered.wait(2));c.start();release.set();a.join(3);c.join(3)
        self.assertFalse(a.is_alive() or c.is_alive());self.assertEqual(len(self.sent),1);self.assertEqual(sum(x.get('duplicate',False) for x in results),1)
    def test_folder_owned_by_host_and_run_contained(self):
        self.assertFalse(self.request('choose_output',{'path':str(self.output)})['ok']);self.assertEqual(self.sent,[])
        self.assertTrue(self.request('choose_output')['ok']);self.assertEqual(self.sent[-1]['kind'],'grant')
        self.choice=str(self.root);self.assertFalse(self.request('choose_run',rid='choose-123')['ok'])
        self.choice=str(self.run);self.assertTrue(self.request('choose_run',rid='choose-456')['ok']);self.assertEqual(self.sent[-1]['kind'],'choose_run')
    def test_one_folder_dialog(self):
        self.host.dialog.acquire()
        try:self.assertFalse(self.request('choose_output')['ok'])
        finally:self.host.dialog.release()
        self.assertEqual(self.sent,[])
    def test_open_path_must_resolve_inside_a_grant(self):
        self.request('choose_output');inside=self.output/'ok';inside.write_text('ok');outside=self.root/'other';outside.write_text('no')
        self.host.backend=lambda e:{'ok':True,'open_path':str(inside)}
        self.assertNotIn('open_path',self.request('open_output',rid='open-12345'));self.assertEqual(self.opened,[str(inside.resolve())])
        self.host.backend=lambda e:{'ok':True,'open_path':str(outside)}
        self.assertFalse(self.request('open_output',rid='open-67890')['ok']);self.assertEqual(len(self.opened),1)
    def test_symlink_escape_rejected(self):
        self.request('choose_output');outside=self.root/'outside';outside.mkdir();file=outside/'secret';file.write_text('x');link=self.output/'link';link.symlink_to(outside,target_is_directory=True)
        self.host.backend=lambda e:{'ok':True,'open_path':str(link/'secret')}
        self.assertFalse(self.request('open_output',rid='open-12345')['ok']);self.assertEqual(self.opened,[])
    def test_windows_components_drives_unc_and_reparse(self):
        canon=lambda p:{r'C:\\out\\junction\\x':r'D:\\private\\x'}.get(p,p)
        self.assertTrue(b.inside(r'C:\\out\\a',r'C:\\out',windows=True,realpath=canon))
        for child in (r'C:\\outside\\x',r'C:\\out\\..\\secret',r'D:\\out\\x',r'\\\\srv\\share\\x',r'C:\\out\\junction\\x'):
            with self.subTest(child=child):self.assertFalse(b.inside(child,r'C:\\out',windows=True,realpath=canon))
    def test_navigation_and_media_scheme(self):
        self.assertTrue(b.navigation_allowed('file:///page',main=True,allowed_url='file:///page'))
        self.assertTrue(b.navigation_allowed('about:blank',main=False,allowed_url='file:///page'))
        self.assertFalse(b.navigation_allowed('https://example.com',main=True,allowed_url='file:///page'))
        self.assertFalse(b.navigation_allowed('file:///page',main=False,allowed_url='file:///page'))
        good='p'+'a'*24;self.assertEqual(b.media_id('proxymedia://'+good),good)
        for value in ('proxymedia://'+good+'/x','proxymedia://'+good+'?x=1','proxymedia://P'+'a'*24,'proxymedia://'+good+'#x','file://'+good):
            with self.subTest(value=value),self.assertRaises(ValueError):b.media_id(value)
    def test_media_inside_output_and_regular_file_only(self):
        self.request('choose_output');path=self.output/'proxy.mov';path.write_bytes(b'data');ident='p'+'a'*24
        self.host.backend=lambda e:{'ok':True,'path':str(path)}
        self.assertEqual(self.host.resolve_media('proxymedia://'+ident),str(path.resolve()))
        self.host.backend=lambda e:{'ok':True,'path':str(self.root/'nope')}
        with self.assertRaises((ValueError,OSError)):self.host.resolve_media('proxymedia://'+ident)
    def test_large_backend_reply_and_open_stripped(self):
        self.host.backend=lambda e:{'ok':True,'data':'x'*(b.MAX_REPLY+1)}
        self.assertFalse(self.request()['ok'])

if __name__=='__main__':unittest.main()
