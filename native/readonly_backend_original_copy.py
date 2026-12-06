"""Staged read-only Resolve bridge. No renderer paths or job operations."""
import copy, json, os, subprocess, sys
from pathlib import Path
HERE_=Path(__file__).resolve().parent
sys.path[:0]=[str(HERE_),str(HERE_.parent)]
from proxymity import osdeps as _osdeps   # the Resolve module folder of this computer (macOS: the same folder as before)
sys.path.insert(2,_osdeps.resolve_modules())
from fixture_bridge import Bridge
from live_queue_view import LiveQueueService
from settings_service import SettingsService, _profile
from proxymity import ui_settings
from proxymity.production import resolve_snapshot

class MemoryStore:
 def __init__(self):
  self.settings=dict(ui_settings.DEFAULT_SETTINGS,output='unavailable'); self.profiles={k:_profile(v) for k,v in ui_settings.BUILTIN_PROFILES.items()}; self.pending=None
 def load_settings(self): return copy.deepcopy(self.settings)
 def load_profiles(self): return copy.deepcopy(self.profiles)
 def save_profile(self,name,data): self.pending=(name,copy.deepcopy(data)); return self.load_profiles()
 def save_settings(self,data):
  self.settings=copy.deepcopy(data)
  if self.pending: self.profiles[self.pending[0]]=self.pending[1]; self.pending=None
  return self.load_settings()
 def reset_settings(self): self.settings=dict(ui_settings.DEFAULT_SETTINGS,output='unavailable'); return self.load_settings()

def live_reader():
 import DaVinciResolveScript
 resolve=DaVinciResolveScript.scriptapp('Resolve')
 if not resolve: raise RuntimeError('Resolve unavailable')
 return resolve_snapshot(resolve)

class ReadOnlyBridge(Bridge):
 def __init__(self,reader=live_reader):
  self.reader=reader; self.settings=SettingsService(MemoryStore()); self.busy=False; self.queue=LiveQueueService(reader); self.connected=False; self.status='Not connected'; self.refresh()
 def refresh(self):
  try:
   q=LiveQueueService(self.reader); q.refresh(); self.queue=q; self.connected=True; self.status='Read-only snapshot; refresh to update'
  except Exception:
   self.queue=LiveQueueService(self.reader); self.connected=False; self.status='Resolve unavailable or snapshot invalid; refresh to retry'
 def handle(self,r):
  if type(r) is not dict or set(r)!={'action','payload'} or type(r['action']) is not str or type(r['payload']) is not dict: raise ValueError('Invalid request')
  a,p=r['action'],r['payload']
  if a=='refresh' and not p: self.refresh()
  elif a in ('inspect','include'):
   if set(p)!=({'id'} if a=='inspect' else {'id','included'}) or type(p.get('id')) is not str or not 0<len(p['id'])<=256 or (a=='include' and type(p['included']) is not bool): raise ValueError('Invalid selection')
   old=self.queue.state(); probe=LiveQueueService(self.reader)
   try:
    probe.refresh(); fresh=probe.state()
    if old['project_id']!=fresh['project_id'] or [c['clip_id'] for c in old['clips']]!=[c['clip_id'] for c in fresh['clips']]:
     self.queue=probe; self.connected=True; self.status='Project or selection changed; refreshed'; raise ValueError('Project or selection changed; refreshed')
   except ValueError as exc:
    if str(exc)=='Project or selection changed; refreshed': raise
    self.queue=LiveQueueService(self.reader); self.connected=False; self.status='Snapshot invalid; refresh to retry'; raise ValueError('Snapshot invalid; refresh to retry')
   except Exception:
    self.queue=LiveQueueService(self.reader); self.connected=False; self.status='Resolve unavailable; refresh to retry'; raise ValueError('Resolve unavailable; refresh to retry')
   for row in old['clips']:
    if not row['included']: probe.set_included(row['clip_id'],False)
   if old['inspected_id']: probe.inspect(old['inspected_id'])
   self.queue=probe
   if a=='inspect': self.queue.inspect(p['id'])
   else: self.queue.set_included(p['id'],p['included'])
  elif a in ('state','update','persist','apply','save','reset'):
   super().handle(r)
  else: raise ValueError('Action or payload not allowed')
  q=self.queue.state(); routing=q['routing']; slots=[]
  if routing:
   slots=[{'slot':x['slot'],'desc':x['desc']} for x in routing.get('slots',[])]
  return {'fixture':False,'connected':self.connected,'status':self.status,'project_name':q['project_name'],'clips':[{'id':x['clip_id'],'name':x['name'],'included':x['included'],'resolution':x['resolution'],'fps':x['fps'],'source_timecode':x['source_timecode'],'embedded_audio_channels':x['embedded_audio_channels']} for x in q['clips']], 'inspected':q['inspected_id'],'selected_count':q['selected_count'],'routing':{'slots':slots},'settings_state':self.settings.state(),'busy':False,'generation_available':False,'native_preset_rendering':False,'native_fitting':False,'auto_link':False,'job':{'message':'Generation unavailable in read-only staging','report':None,'can_resume':False,'can_retry':False,'cancel_requested':False}}

def main():
 b=ReadOnlyBridge(); outcome='failed'
 try:
  for line in sys.stdin:
   try:
    if len(line.encode())>8192: raise ValueError('Request too large')
    out={'ok':True,'state':b.handle(json.loads(line))}
   except Exception: out={'ok':False,'error':'Invalid request or state changed; refresh'}
   print(json.dumps(out,separators=(',',':')),flush=True)
  outcome='passed'
 finally:
  if os.environ.get('SPEAK','1')!='0':
   try: subprocess.Popen([str(Path.home()/'.local/bin/announce'),'Sol','Read-only bridge finished, '+outcome],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)  # leak-ok: legacy copy: speaks once as the process ends
   except OSError: pass
if __name__=='__main__': main()
