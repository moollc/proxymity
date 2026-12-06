"""Fixture-only typed bridge. The caller chooses the trusted fixture file path.

No paths or executable operations are accepted from requests. One JSON document
contains settings and profiles; save_profile stages until save_settings commits.
"""
import copy
import json
import os
import sys
import uuid
from pathlib import Path

HERE_ = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE_), str(HERE_.parent)]
from proxymity import ui_settings as actual
from settings_service import SettingsService, FIELDS, _profile, _name
from live_queue_view import LiveQueueService

FIXTURE = {'project_id':'fixture-project','project_name':'Fixture only','clips':[{'clip_id':'fixture-a','name':'Fixture A','path':'/fixture/a.mov','source_properties':{'Resolution':'4096 x 2160','FPS':'23.976','Start TC':'20:16:37:19'},'audio_mapping':{'embedded_audio_channels':2}},{'clip_id':'fixture-b','name':'Fixture B','path':'/fixture/b.mov','source_properties':{'Resolution':'1920 x 1080','FPS':'24','Start TC':'01:00:00:00'},'audio_mapping':{'embedded_audio_channels':1}}]}

class FixtureStore:
    def __init__(self, path):
        self.path = Path(path)
        self.pending = None
        if self.path.exists():
            raw = json.loads(self.path.read_text(encoding='utf-8'))
            if type(raw) is not dict or set(raw) != {'settings','profiles'} or type(raw['profiles']) is not dict:
                raise ValueError('Corrupt fixture store')
            SettingsService._validated_settings(raw['settings'])
            for name, profile in raw['profiles'].items():
                if _name(name) != name or type(profile) is not dict or set(profile) != set(FIELDS) or _profile(profile) != profile:
                    raise ValueError('Corrupt fixture profile')
            if SettingsService._validated_settings(raw['settings']) != raw['settings']:
                raise ValueError('Noncanonical fixture settings')
            self.data = raw
        else:
            self.data = {'settings': dict(actual.DEFAULT_SETTINGS, output='fixture-only'), 'profiles': {k:_profile(v) for k,v in actual.BUILTIN_PROFILES.items()}}
    def load_settings(self): return copy.deepcopy(self.data['settings'])
    def load_profiles(self): return copy.deepcopy(self.data['profiles'])
    def _commit(self, candidate):
        # Atomic visibility from same-directory replace; durability on power loss is not claimed.
        temp = self.path.with_name(self.path.name + '.' + uuid.uuid4().hex + '.next')
        try:
            with temp.open('x', encoding='utf-8') as stream:
                json.dump(candidate, stream, ensure_ascii=False)
                stream.flush(); os.fsync(stream.fileno())
            os.replace(temp, self.path)
        except Exception:
            self.pending = None
            raise
        self.data = candidate
        self.pending = None
    def save_profile(self, name, data):
        candidate = copy.deepcopy(self.data)
        candidate['profiles'][name] = copy.deepcopy(data)
        self.pending = candidate
        return copy.deepcopy(candidate['profiles'])
    def save_settings(self, data):
        candidate = copy.deepcopy(self.pending if self.pending is not None else self.data)
        candidate['settings'].update(data)
        SettingsService._validated_settings(candidate['settings'])
        self._commit(candidate)
        return copy.deepcopy(candidate['settings'])
    def reset_settings(self):
        candidate = copy.deepcopy(self.data)
        candidate['settings'] = dict(actual.DEFAULT_SETTINGS, output='fixture-only')
        self._commit(candidate)
        return copy.deepcopy(candidate['settings'])

class Bridge:
    def __init__(self, store):
        self.settings = SettingsService(store)
        self.queue = LiveQueueService(lambda: FIXTURE)
        self.queue.refresh()
        self.busy = False
    def set_busy_from_host(self, value):
        if type(value) is not bool: raise TypeError('busy must be boolean')
        self.settings.set_busy(value); self.queue.set_busy(value); self.busy = value
    def handle(self, request):
        if type(request) is not dict or set(request) != {'action','payload'} or type(request['action']) is not str or type(request['payload']) is not dict:
            raise ValueError('Invalid request')
        a, p = request['action'], request['payload']
        if a == 'state' and not p: pass
        elif a == 'include' and set(p) == {'id','included'} and type(p['id']) is str and type(p['included']) is bool: self.queue.set_included(p['id'], p['included'])
        elif a == 'inspect' and set(p) == {'id'} and type(p['id']) is str: self.queue.inspect(p['id'])
        elif a == 'refresh' and not p: self.queue.refresh()
        elif a == 'update' and set(p) == {'changes'} and type(p['changes']) is dict:
            changes = p['changes']
            for key, value in changes.items():
                if key in ('b24','b60') and (type(value) is not int or not 100 <= value <= 200000): raise ValueError('Bitrate must be a whole number from 100 to 200000')
            self.settings.update(changes)
        elif a == 'persist' and not p: self.settings.persist_controls()
        elif a == 'apply' and set(p) == {'name'} and type(p['name']) is str: self.settings.apply_profile(p['name'])
        elif a == 'save' and set(p) == {'name'} and type(p['name']) is str: self.settings.save_profile(p['name'])
        elif a == 'reset' and not p: self.settings.reset()
        else: raise ValueError('Action or payload not allowed')
        q = self.queue.state()
        return {'fixture': True, 'clips':[{'id':x['clip_id'], 'name':x['name'], 'included':x['included'], 'resolution':x['resolution'], 'fps':x['fps'], 'source_timecode':x['source_timecode'], 'embedded_audio_channels':x['embedded_audio_channels']} for x in q['clips']], 'inspected':q['inspected_id'], 'selected_count':q['selected_count'], 'routing':q['routing'], 'settings_state':self.settings.state(), 'busy':self.busy, 'generation_available':False, 'native_preset_rendering':False, 'native_fitting':False, 'auto_link':False}

def main():
    # The path is supplied by the fixture test host, never by web content.
    if len(sys.argv) != 2: raise SystemExit('Expected trusted fixture file path')
    bridge = Bridge(FixtureStore(sys.argv[1]))
    for line in sys.stdin:
        try:
            if len(line) > 8192: raise ValueError('Request too large')
            result = {'ok':True, 'state':bridge.handle(json.loads(line))}
        except Exception as exc:
            result = {'ok':False, 'error':str(exc)}
        print(json.dumps(result, separators=(',',':')), flush=True)
if __name__ == '__main__': main()
