"""Platform-independent authority boundary for Proxymity's Windows host.

The GUI adapter MUST supply frame identity from the browser itself, never from
renderer data. A caller that cannot establish it must not invoke this bridge.
"""
from __future__ import annotations

import json
import ntpath
import os
import re
import threading
from collections import OrderedDict
from urllib.parse import urlsplit

MAX_REQUEST = 8192
MAX_REPLY = 2097152
MAX_QUEUED = 32
MAX_RECENT = 512
ID = re.compile(r'^[A-Za-z0-9-]{8,64}$')
MEDIA_ID = re.compile(r'^p[0-9a-f]{24}$')
ACTIONS = frozenset(('state','refresh','auto_refresh','inspect','include','update','persist','apply','save','reset',
                     'generate','cancel','finish_stop','resume','retry','open_output','open_report','open_log','job_state',
                     'list_save','list_load','list_remove','frame','routing','pause','levels','audio','voice','voice_config',
                     'console','console_save','follow','reel_arm','reel_clear','reel_now','reel_cancel','voice_test','log_client','autolink',
                     'link_now','open_proxy','choose_output','choose_run',
                     'burnin_list','burnin_refresh','burnin_import_resolve','burnin_import_file','burnin_create','burnin_update',
                     'burnin_remove','burnin_select','burnin_map','burnin_preview'))
MAX_BURNIN_FILE = 524288   # the host reads at most 512 KiB of a preset file (BURNIN-CONTRACT.md; Authority.MaxBurninFileBytes)
FORBIDDEN_FIELDS = frozenset(('output_dir','run_root','run_dir','path','output','folder','report_path','log_path','grant','kind','request'))


def navigation_allowed(url, *, main, allowed_url):
    return (main and url == allowed_url) or (not main and url == 'about:blank')


def media_id(url):
    p = urlsplit(url)
    if p.scheme != 'proxymedia' or p.path or p.query or p.fragment or p.username or p.password or p.port:
        raise ValueError('Invalid media address')
    if not MEDIA_ID.fullmatch(p.netloc):
        raise ValueError('Invalid media id')
    return p.netloc


def inside(child, root, *, windows=False, realpath=None):
    """Compare resolved existing paths by component, including drives and junctions."""
    if not isinstance(child,str) or not isinstance(root,str) or not child or not root:
        return False
    try:
        if realpath is None:
            # strict resolves junctions/reparse points on Windows and rejects missing paths.
            from pathlib import Path
            realpath = lambda p: str(Path(p).resolve(strict=True))
        a,b=realpath(child),realpath(root)
        mod=ntpath if windows else os.path
        if not mod.isabs(a) or not mod.isabs(b):return False
        if windows:
            a,b=ntpath.normcase(ntpath.normpath(a)),ntpath.normcase(ntpath.normpath(b))
        return mod.commonpath((a,b)) == b
    except (ValueError,OSError,TypeError):
        return False


def forbidden(value, depth=0, allow_top_kind=False):
    if depth > 32:return True
    if isinstance(value,dict):
        return any(not isinstance(k,str) or (k in FORBIDDEN_FIELDS and not (allow_top_kind and depth == 0 and k == 'kind')) or forbidden(v, depth+1) for k,v in value.items())
    if isinstance(value,list):return any(forbidden(v, depth+1) for v in value)
    if isinstance(value,str):
        lower=value.lower()
        return ('\x00' in value or value.startswith(('/', '~', '\\')) or lower.startswith('file:') or
                bool(ntpath.splitdrive(value)[0]) or any(x == '..' for x in value.replace('\\','/').split('/')))
    return not isinstance(value,(int,float,bool,type(None)))


class Bridge:
    def __init__(self, *, token, backend, choose, opener, run_root, windows=False, canonical=None, isdir=None, writable=None, read_file=None):
        self.token,self.backend,self.choose,self.opener=token,backend,choose,opener
        self.read_file=read_file or (lambda p: open(p,'rb').read())
        self.run_root,self.windows=run_root,windows
        self.canonical=canonical or (lambda p: os.path.realpath(p,strict=True))
        self.isdir=isdir or os.path.isdir;self.writable=writable or (lambda p: os.access(p,os.W_OK))
        self.output=self.run=None
        self.lock=threading.RLock();self.dialog=threading.Lock();self.pending=0;self.ledger=OrderedDict()

    def _inside(self,path,root):return inside(path,root,windows=self.windows,realpath=self.canonical)

    def dispatch(self, body, *, main_frame):
        if main_frame is not True:return None
        if not isinstance(body,dict) or set(body)!={'token','request'} or body.get('token')!=self.token:return None
        req=body.get('request')
        if not isinstance(req,dict):return None
        rid=req.get('id')
        if not isinstance(rid,str) or not ID.fullmatch(rid):return {'ok':False,'error':'request id missing or invalid; not executed'}
        if set(req)!={'id','action','payload'} or not isinstance(req.get('payload'),dict):return {'ok':False,'error':'Invalid request','request_id':rid}
        action,payload=req['action'],req['payload']
        if not isinstance(action,str) or action not in ACTIONS:return {'ok':False,'error':'Action not allowed','request_id':rid}
        try:
            if len(json.dumps({'kind':'renderer','request':{'action':action,'payload':payload}},ensure_ascii=False,allow_nan=False).encode())>MAX_REQUEST:
                raise ValueError('request too large')
            if forbidden(payload, allow_top_kind=action=='log_client'):raise ValueError('Path or grant fields are not accepted from the page')
            tracked=action!='state'
            if tracked:
                with self.lock:
                    entry=self.ledger.get(rid)
                    if not entry:
                        event=threading.Event();self.ledger[rid]=(event,{})
                if entry:
                    done,_=entry
                    if not done.wait(20):return {'ok':False,'error':'Request still in progress','request_id':rid,'duplicate':True}
                    with self.lock:reply=self.ledger.get(rid,(None,{'ok':False,'error':'Request expired','request_id':rid}))[1]
                    return {**reply,'duplicate':True}
            else:event=None
            try:
                if action in ('choose_output','choose_run'):
                    out=self._folder(action,payload)
                elif action=='burnin_import_file':
                    out=self._burnin_file(payload)
                else:
                    with self.lock:
                        if self.pending>=MAX_QUEUED:raise ValueError('request queue full')
                        self.pending+=1
                    try:out=self.backend({'kind':'renderer','request':{'action':action,'payload':payload}})
                    finally:
                        with self.lock:self.pending-=1
                    out=self._reply(out,allow_open=True)
            except Exception as exc:out={'ok':False,'error':str(exc) or 'Request failed'}
            out['request_id']=rid
            if tracked:
                with self.lock:
                    self.ledger[rid]=(event,out);event.set()
                    while len(self.ledger)>MAX_RECENT:
                        first,(done,_)=next(iter(self.ledger.items()))
                        if not done.is_set():break
                        self.ledger.pop(first)
            return out
        except (ValueError,TypeError,OverflowError,RecursionError) as exc:
            return {'ok':False,'error':str(exc),'request_id':rid}

    def _reply(self,reply,*,allow_open=False):
        if not isinstance(reply,dict):raise ValueError('backend reply not an object')
        if len(json.dumps(reply,ensure_ascii=False,allow_nan=False).encode())>MAX_REPLY:raise ValueError('backend reply too large')
        out=dict(reply);path=out.pop('open_path',None)
        if path is not None:
            if not allow_open or not isinstance(path,str) or not (self._inside(path,self.output) or self._inside(path,self.run)):
                return {'ok':False,'error':'Open refused: that item is outside the granted output and run folders.'}
            self.opener(self.canonical(path))
        return out

    def _burnin_file(self,payload):
        """Host-only, as winhost-cs Authority.BurninFile: the host's own file chooser, a size limit, then the host-only burnin_file message."""
        if payload:raise ValueError('Payload not allowed')
        if not self.dialog.acquire(blocking=False):raise ValueError('A chooser dialog is already open')
        try:path=self.choose('burnin_import_file')
        finally:self.dialog.release()
        if not path:return self._reply(self.backend({'kind':'renderer','request':{'action':'state','payload':{}}}))
        name=path.replace('\\','/').rsplit('/',1)[-1]
        if not name.strip():raise ValueError('That file cannot be used')
        try:data=self.read_file(path)
        except OSError:raise ValueError('Could not read the preset file') from None
        if len(data)>MAX_BURNIN_FILE:raise ValueError('Preset file is too large (max 512 KB)')
        import base64
        return self._reply(self.backend({'kind':'burnin_file','payload':{'name':name,'xml_base64':base64.b64encode(data).decode('ascii')}}))

    def _folder(self,action,payload):
        if payload:raise ValueError('Payload not allowed')
        if not self.dialog.acquire(blocking=False):raise ValueError('A folder dialog is already open')
        try:path=self.choose(action)
        finally:self.dialog.release()
        if not path:raise ValueError('Folder choice cancelled')
        try:real=self.canonical(path)
        except (ValueError,OSError):raise ValueError('That folder cannot be used.') from None
        if not self.isdir(real):raise ValueError('That folder cannot be used.')
        if action=='choose_output':
            if not self.writable(real):raise ValueError('That folder cannot be used. Choose an existing, writable folder.')
            try:run=self.canonical(self.run_root)
            except (ValueError,OSError):raise ValueError('The run folder is unavailable. Choose the output folder again.') from None
            out=self._reply(self.backend({'kind':'grant','payload':{'output_dir':real,'run_root':run}}))
            if out.get('ok'):self.output,self.run=real,run
            return out
        if not self._inside(real,self.run):raise ValueError('That folder cannot be used. Choose a saved run folder inside the run root.')
        return self._reply(self.backend({'kind':'choose_run','payload':{'run_dir':real}}))

    def resolve_media(self,url):
        ident=media_id(url)
        reply=self.backend({'kind':'media_resolve','payload':{'id':ident}})
        if not isinstance(reply,dict) or not reply.get('ok') or not isinstance(reply.get('path'),str):raise ValueError('Media unavailable')
        real=self.canonical(reply['path'])
        if not self._inside(real,self.output) or not os.path.isfile(real):raise ValueError('Media unavailable')
        return real
