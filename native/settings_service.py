"""Staged settings service; injected persistence only, no Resolve or path operations."""
from __future__ import annotations
import copy
import threading
from typing import Any, Protocol
from proxymity import ui_settings as actual
from proxymity.formats import validate_format, validate_prores_encoder
from proxymity.burnin_layout import validate_style_reference as validate_style
from proxymity.luts import validate_lut_id
from proxymity import hwdecode

FIELDS = ('b24', 'b60', 'size', 'burn_enabled', 'burnname', 'burntc', 'burn_frame', 'burn_rate', 'burn_res', 'burn_custom', 'verify_full_hash', 'format', 'lut_id', 'replicate', 'replicate_levels', 'burnin_style', 'decode_quiet', 'hw_decode', 'prores_encoder')
BOOLS = ('burn_enabled', 'burnname', 'burntc', 'burn_frame', 'burn_rate', 'burn_res', 'verify_full_hash', 'replicate', 'decode_quiet', 'hw_decode')
CAPABILITIES = {'native_preset_rendering': False, 'native_fit': False, 'automatic_linking': False}

class Store(Protocol):
    def load_settings(self) -> dict: ...
    def load_profiles(self) -> dict: ...
    def save_settings(self, data: dict) -> dict: ...
    def save_profile(self, name: str, data: dict) -> dict: ...
    def reset_settings(self) -> dict: ...

class IsolatedFileStore:
    """Trusted caller supplies separate fixture paths; never expose paths over a bridge."""
    def __init__(self, settings_path, profiles_path):
        if settings_path is None or profiles_path is None or settings_path == profiles_path:
            raise ValueError('Explicit distinct paths required')
        self.settings_path, self.profiles_path = settings_path, profiles_path
    def load_settings(self): return actual.load_settings(self.settings_path)
    def load_profiles(self): return actual.load_profiles(self.profiles_path)
    def save_settings(self, data): return actual.save_settings(data, self.settings_path)
    def save_profile(self, name, data): return actual.save_profile(name, data, self.profiles_path)
    def reset_settings(self): return actual.reset_settings(self.settings_path)

def _profile(data: Any) -> dict:
    if not isinstance(data, dict) or set(data) - set(FIELDS):
        raise ValueError('Invalid profile fields')
    merged = {k: data.get(k, actual.DEFAULT_SETTINGS[k]) for k in FIELDS}
    for k in BOOLS:
        if type(merged[k]) is not bool: raise TypeError(f'{k} must be boolean')
    # The real validator intentionally accepts numeric text and canonicalizes scale.
    for k in ('b24', 'b60'):
        if type(merged[k]) not in (str, int): raise TypeError(f'{k} must be integer or text')
        merged[k] = actual.validate_bitrate(merged[k], k)
    if type(merged['size']) is not str: raise TypeError('size must be text')
    merged['size'] = actual.validate_scale(merged['size'])[1]
    merged['format'] = validate_format(merged['format'])
    merged['prores_encoder'] = validate_prores_encoder(merged['prores_encoder'])
    merged['burnin_style'] = validate_style(merged['burnin_style'])
    if type(merged['burn_custom']) is not str: raise TypeError('burn_custom must be text')
    merged['burn_custom'] = actual.validate_burn_custom(merged['burn_custom'])
    if type(merged['lut_id']) is not str: raise TypeError('lut_id must be text')
    merged['lut_id'] = validate_lut_id(merged['lut_id'])
    if type(merged['replicate_levels']) not in (int, str): raise TypeError('replicate_levels must be a whole number')
    merged['replicate_levels'] = actual.validate_levels(merged['replicate_levels'])
    return merged

def _name(name: Any) -> str:
    if type(name) is not str or not name.strip() or len(name.strip()) > 200:
        raise ValueError('Profile name must be nonempty text, at most 200 characters')
    return name.strip()

class SettingsService:
    def __init__(self, store: Store):
        self._store, self._lock, self._busy = store, threading.RLock(), False
        loaded = store.load_settings()
        self._settings = self._validated_settings(loaded)
    @staticmethod
    def _validated_settings(data):
        required = set(actual.DEFAULT_SETTINGS) - {'burn_frame', 'burn_rate', 'burn_res', 'burn_custom', 'format', 'lut_id', 'replicate', 'replicate_levels', 'burnin_style', 'decode_quiet', 'hw_decode', 'prores_encoder'}  # older settings files lack these: defaults apply
        if not isinstance(data, dict) or not required <= set(data) or set(data) - set(actual.DEFAULT_SETTINGS): raise ValueError('Invalid settings')
        result = _profile({k: data.get(k, actual.DEFAULT_SETTINGS[k]) for k in FIELDS})
        if type(data['output']) is not str or not data['output'].strip(): raise ValueError('Invalid output')
        result['output'] = data['output']
        result['active_profile'] = _name(data['active_profile'])
        return result
    def set_busy(self, busy: bool):
        if type(busy) is not bool: raise TypeError('busy must be boolean')
        with self._lock: self._busy = busy
    def _idle(self):
        if self._busy: raise RuntimeError('Settings are locked while busy')
    def state(self):
        with self._lock:
            return {'settings': copy.deepcopy(self._settings), 'profiles': sorted(self._store.load_profiles()),
                    'busy': self._busy, 'capabilities': dict(CAPABILITIES), 'hw_decode': hwdecode.support()}
    def update(self, changes: dict):
        """Edit controls in memory; output is intentionally only set by trusted host."""
        with self._lock:
            self._idle()
            if type(changes) is not dict or set(changes) - set(FIELDS): raise ValueError('Invalid control fields')
            candidate = _profile({k: changes.get(k, self._settings[k]) for k in FIELDS})
            self._settings.update(candidate)
    def set_output_from_host(self, output: str):
        with self._lock:
            self._idle()
            if type(output) is not str or not output.strip(): raise ValueError('Invalid output')
            self._settings['output'] = output.strip()
    def persist_controls(self):
        with self._lock:
            self._idle()
            saved = self._store.save_settings(copy.deepcopy(self._settings))
            self._settings = self._validated_settings(saved)
    def apply_profile(self, name: str):
        with self._lock:
            self._idle(); name = _name(name)
            profiles = self._store.load_profiles()
            if name not in profiles: raise ValueError('Profile not found')
            candidate = _profile(profiles[name])
            self._store.save_settings({'active_profile': name})
            self._settings.update(candidate, active_profile=name)
    def save_profile(self, name: str):
        with self._lock:
            self._idle(); name = _name(name)
            candidate = _profile({k: self._settings[k] for k in FIELDS})
            self._store.save_profile(name, candidate)
            self._store.save_settings({'active_profile': name})
            self._settings['active_profile'] = name
    def reset(self):
        with self._lock:
            self._idle()
            result = self._store.reset_settings()
            self._settings = self._validated_settings(result)
