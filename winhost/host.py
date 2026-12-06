#!/usr/bin/env python3
"""W2 host prototype. Windows GUI is intentionally disabled until native guards exist.

--cocoa-test opens the real page in a temporary, guarded Cocoa test window.
This prototype must not be installed or used to open production projects.
"""
from __future__ import annotations
import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

from bridge import Bridge


class Backend:
    """One serialized NDJSON exchange at a time; late replies stay with their request."""
    def __init__(self,python,script,data):
        data=Path(data);data.mkdir(parents=True,exist_ok=True)
        args=[python,script,'--settings',str(data/'backend-settings.json'),'--profiles',str(data/'backend-profiles.json'),
              '--recent',str(data/'backend-recent.json')]
        self.process=subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,bufsize=1)
        self.pool=concurrent.futures.ThreadPoolExecutor(max_workers=1,thread_name_prefix='proxymity-backend')
        self.stderr=bytearray();self.stderr_thread=threading.Thread(target=self._drain,daemon=True);self.stderr_thread.start()
    def _drain(self):
        while True:
            chunk=self.process.stderr.read(4096)
            if not chunk:break
            self.stderr.extend(chunk.encode(errors='replace'))
            if len(self.stderr)>65536:del self.stderr[:-65536]
    def _send(self,body):
        if self.process.poll() is not None:raise RuntimeError('Backend closed')
        raw=json.dumps(body,ensure_ascii=False,allow_nan=False,separators=(',',':'))
        if len(raw.encode())>8192:raise ValueError('request too large')
        self.process.stdin.write(raw+'\n');self.process.stdin.flush()
        line=self.process.stdout.readline(2097154)
        if not line or len(line.encode())>2097152 or not line.endswith('\n'):raise RuntimeError('Backend reply missing or too large')
        result=json.loads(line)
        if not isinstance(result,dict):raise RuntimeError('Backend reply is not an object')
        return result
    def send(self,body):
        try:return self.pool.submit(self._send,body).result(timeout=20)
        except concurrent.futures.TimeoutError:raise RuntimeError('Resolve is slow to answer right now; the app is waiting and will carry on') from None
    def close(self):
        # Signal EOF first. Kill only this process and its descendants if needed.
        try:self.process.stdin.close()
        except (OSError,ValueError):pass
        try:self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                import psutil
                parent=psutil.Process(self.process.pid);children=parent.children(recursive=True)
                for child in reversed(children):
                    try:child.terminate()
                    except psutil.Error:pass
                parent.terminate();_,alive=psutil.wait_procs(children+[parent],timeout=2)
                for child in alive:
                    try:child.kill()
                    except psutil.Error:pass
            except Exception:
                if os.name=='nt':subprocess.run(['taskkill','/PID',str(self.process.pid),'/T','/F'],capture_output=True,timeout=10)
                else:self.process.kill()
            self.process.wait(timeout=10)
        self.pool.shutdown(wait=True,cancel_futures=True)
        self.stderr_thread.join(timeout=2)
        for stream in (self.process.stdout,self.process.stderr):
            try:stream.close()
            except (OSError,ValueError):pass
        return self.process.returncode


def cocoa_test(python,backend_path,page_path,data):
    """Native WK frame and navigation guards, used only for the requested Mac proof."""
    import webview
    from Foundation import NSObject, NSJSONSerialization
    from PyObjCTools import AppHelper
    from WebKit import WKNavigationActionPolicyAllow, WKNavigationActionPolicyCancel
    import secrets
    from bridge import navigation_allowed
    token=secrets.token_hex(32);backend=Backend(python,backend_path,data);transcript=[]
    run_root=Path(data)/'runs';run_root.mkdir(parents=True,exist_ok=True)
    output=Path(data)/'output';output.mkdir(parents=True,exist_ok=True)
    bridge=Bridge(token=token,backend=backend.send,choose=lambda action:str(output if action=='choose_output' else run_root),
                  opener=lambda path:None,run_root=str(run_root))
    page=Path(page_path).read_text(encoding='utf-8')
    window=webview.create_window('Proxymity',html='<html><body>Preparing test…</body></html>',width=1200,height=774,min_size=(960,614))
    keep=[]
    class Handler(NSObject):
        def userContentController_didReceiveScriptMessage_(self, controller, message):
            data_obj,_=NSJSONSerialization.dataWithJSONObject_options_error_(message.body(),0,None)
            body=json.loads(bytes(data_obj));main=bool(message.frameInfo().isMainFrame())
            def work():
                reply=bridge.dispatch(body,main_frame=main)
                if reply is not None:
                    transcript.append({'action':body.get('request',{}).get('action'),'ok':reply.get('ok'),'error':reply.get('error')})
                    window.evaluate_js('receiveBridge('+json.dumps(reply,ensure_ascii=False)+')')
            threading.Thread(target=work,daemon=True).start()
    class Delegate(NSObject):
        def webView_decidePolicyForNavigationAction_decisionHandler_(self,view,action,handler):
            frame=action.targetFrame();url=str(action.request().URL().absoluteString())
            allowed=bool(frame) and navigation_allowed(url,main=bool(frame.isMainFrame()),allowed_url='about:blank')
            handler(WKNavigationActionPolicyAllow if allowed else WKNavigationActionPolicyCancel)
        def webView_didFinishNavigation_(self,view,navigation):
            view.evaluateJavaScript_completionHandler_('startProduction('+json.dumps(token)+')',None)
    class UIDelegate(NSObject):
        def webView_createWebViewWithConfiguration_forNavigationAction_windowFeatures_(self,view,config,action,features):return None
    def install():
        view=window.native.contentView();handler=Handler.alloc().init();delegate=Delegate.alloc().init();ui=UIDelegate.alloc().init()
        keep.extend([view,handler,delegate,ui]);view.configuration().userContentController().addScriptMessageHandler_name_(handler,'proxy')
        view.setNavigationDelegate_(delegate);view.setUIDelegate_(ui);view.loadHTMLString_baseURL_(page,None)
    def runner():
        if not window.events.shown.wait(20):raise RuntimeError('Window did not open')
        AppHelper.callAfter(install)
        # A single scheduled check after page load; no watcher loop.
        threading.Event().wait(4)
        print(json.dumps({'kind':'page','requests':transcript},ensure_ascii=False),flush=True)
        print(json.dumps({'kind':'hostile','subframe':bridge.dispatch({'token':token,'request':{'id':'bad-00001','action':'state','payload':{}}},main_frame=False),
                          'path':bridge.dispatch({'token':token,'request':{'id':'bad-00002','action':'choose_output','payload':{'path':'/tmp'}}},main_frame=True)}),flush=True)
        window.destroy()
    try:
        webview.start(runner,gui='cocoa',debug=False)
    finally:
        code=backend.close();print(json.dumps({'kind':'shutdown','pid':backend.process.pid,'exit':code,'stderr':backend.stderr.decode(errors='replace')[-1000:]}),flush=True)
    return 0


def main():
    args=sys.argv[1:]
    if args==['--selftest']:
        from bridge import navigation_allowed, media_id
        print('navigation refusal:',not navigation_allowed('https://example.com',main=True,allowed_url='about:blank'))
        print('media id:',media_id('proxymedia://p'+'a'*24));return 0
    if len(args)==5 and args[0]=='--cocoa-test' and sys.platform=='darwin':return cocoa_test(*args[1:])
    if len(args)!=4:
        print('Usage: host <python> <backend_prod.py> <page.html> <data dir>',file=sys.stderr);return 2
    print('Proxymity Windows host is not ready: native frame, navigation and media guards are not installed.',file=sys.stderr)
    return 1


if __name__=='__main__':
    started=time.monotonic();code=1
    try:code=main()
    finally:
        if sys.platform=='darwin' and time.monotonic()-started>60 and os.environ.get('SPEAK','1')!='0':
            voice=os.environ.get('PROXYMITY_ANNOUNCE_VOICE','Proxymity')
            try:subprocess.Popen([str(Path.home()/'.local/bin/announce'),voice,'Proxymity host finished, '+('passed' if code==0 else 'failed')],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
            except OSError:pass
    sys.exit(code)
