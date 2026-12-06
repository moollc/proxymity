"""Persistent, recoverable user burn-in presets; Resolve is only read/exported."""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import tempfile
import uuid
from pathlib import Path

from . import osdeps
from .burnin_layout import validate_layout
from .burnin_resolve_parser import MAX_XML, parse_xml
from .common import StageError
from .ui_settings import atomic_write_text


class PresetStore:
    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root is not None else osdeps.user_data_dir() / 'Burn-in Presets'
        self.invalid = []

    @staticmethod
    def _id(value):
        if not isinstance(value, str) or not value.startswith('user:'):
            raise StageError('Invalid user preset ID')
        try:
            canonical = str(uuid.UUID(value[5:]))
        except ValueError:
            raise StageError('Invalid user preset ID') from None
        if value != 'user:' + canonical:
            raise StageError('Invalid user preset ID')
        return value

    @staticmethod
    def _name(value):
        if not isinstance(value, str) or not value.strip() or len(value) > 120 or any(ord(c) < 32 for c in value):
            raise StageError('Invalid preset name')
        return value.strip()

    def _path(self, ident):
        return self.root / (self._id(ident)[5:] + '.json')

    @staticmethod
    def _verify_import(record):
        source = record.get('source')
        if not isinstance(source, dict) or source.get('format') != 'resolve-xml':
            raise StageError('Imported preset has no original Resolve XML')
        try:
            data = base64.b64decode(source['xml_base64'], validate=True)
        except (ValueError, KeyError, TypeError) as exc:
            raise StageError('Invalid original preset data') from exc
        if len(data) > MAX_XML or hashlib.sha256(data).hexdigest() != source.get('sha256'):
            raise StageError('Original preset data hash changed')
        parsed = parse_xml(data, record.get('mappings'), auto_types=record.get('auto_types', False))
        override = record.get('layout_override')
        if override is not None:
            validate_layout(override)
            if any(d.get('status') in ('unrecognised', 'unsupported') for d in parsed['diagnostics']):
                raise StageError('Cannot edit an unresolved imported preset')
        expected_layout = parsed['layout'] if override is None else override
        if expected_layout != record.get('layout') or parsed['diagnostics'] != record.get('diagnostics'):
            raise StageError('Imported preset layout or diagnostics do not match its original and mappings')
        return data

    def snapshot(self, ident):
        """Validated render snapshot; unresolved imported items are never silently omitted."""
        record = self.get(ident)
        if record['origin'] in ('file', 'resolve'):
            if any(d.get('status') in ('unrecognised', 'unsupported') for d in record['diagnostics']):
                raise StageError('Map or omit each unresolved Resolve field before use')
        result = copy.deepcopy(record['layout'])
        result['notes'] = [f"Item {d['index']}: {d['reason']}" for d in record.get('diagnostics', [])
                           if d.get('status') in ('recognised', 'mapped', 'omitted', 'approximate')]
        if record.get('layout_override') is not None:
            result['notes'].append('Imported preset layout edited by user')
        return result

    def get(self, ident):
        try:
            record = json.loads(self._path(ident).read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            raise StageError('User preset is missing or invalid') from exc
        if not isinstance(record, dict) or record.get('version') != 1 or record.get('id') != ident:
            raise StageError('User preset is invalid or has an unsupported version')
        validate_layout(record.get('layout'))
        if record.get('origin') not in ('created', 'resolve', 'file'):
            raise StageError('Invalid preset origin')
        self._name(record.get('name'))
        if not isinstance(record.get('diagnostics'), list) or any(not isinstance(d, dict) for d in record['diagnostics']):
            raise StageError('Invalid preset diagnostics')
        if record['origin'] in ('file', 'resolve'):
            self._verify_import(record)
        return record

    def list(self):
        if not self.root.exists():
            self.invalid = []
            return []
        records, invalid = [], []
        for path in sorted(self.root.glob('*.json')):
            try:
                records.append(self.get('user:' + path.stem))
            except (StageError, UnicodeError, OSError, KeyError, TypeError):
                if len(invalid) < 100:
                    invalid.append({'name': path.name[:120], 'reason': 'Invalid or unreadable preset'})
        self.invalid = invalid
        return records

    def create(self, name, layout, *, origin='created', source=None, diagnostics=None, mappings=None, auto_types=False):
        if origin not in ('created', 'resolve', 'file'):
            raise StageError('Invalid preset origin')
        record = {'version': 1, 'id': 'user:' + str(uuid.uuid4()), 'name': self._name(name), 'origin': origin,
                  'layout': copy.deepcopy(validate_layout(layout)), 'diagnostics': copy.deepcopy(diagnostics or []),
                  'source': copy.deepcopy(source), 'mappings': copy.deepcopy(mappings or {})}
        if origin in ('file', 'resolve'):
            if auto_types:
                record['auto_types'] = True
            self._verify_import(record)
        elif source is not None or diagnostics or mappings:
            raise StageError('Created presets cannot carry imported diagnostics')
        self._save(record)
        return record

    def _save(self, record):
        atomic_write_text(self._path(record['id']), json.dumps(record, ensure_ascii=False, indent=2) + '\n')

    def update(self, ident, name, layout):
        record = self.get(ident)
        validated = copy.deepcopy(validate_layout(layout))
        if record['origin'] in ('file', 'resolve') and validated != record['layout']:
            if any(d.get('status') in ('unrecognised', 'unsupported') for d in record['diagnostics']):
                raise StageError('Map or omit each unresolved Resolve field before editing')
            record['layout_override'] = copy.deepcopy(validated)
        record['name'], record['layout'] = self._name(name), validated
        self._save(record)
        return record

    def remove(self, ident):
        record = self.get(ident)
        archive = self.root / 'archive'
        archive.mkdir(parents=True, exist_ok=True)
        target = archive / (ident[5:] + '-' + uuid.uuid4().hex + '.json')
        os.rename(self._path(ident), target)
        return record

    def import_bytes(self, name, data, *, origin='file'):
        parsed = parse_xml(data)
        source = {'format': 'resolve-xml', 'name': self._name(name), 'sha256': hashlib.sha256(data).hexdigest(),
                  'xml_base64': base64.b64encode(data).decode('ascii')}
        return self.create(name, parsed['layout'], origin=origin, source=source, diagnostics=parsed['diagnostics'], auto_types=True)

    def import_file(self, path):
        path = Path(path)
        with path.open('rb') as stream:
            data = stream.read(MAX_XML + 1)
        return self.import_bytes(path.name, data)

    def import_resolve(self, resolve, name):
        name = self._name(name)
        names = resolve.GetBurnInPresetList()
        if not isinstance(names, list) or name not in names:
            raise StageError('Resolve preset is unavailable')
        with tempfile.TemporaryDirectory(prefix='proxymity-burnin-') as temp:
            scratch = Path(temp)
            if not resolve.ExportBurnInPreset(name, str(scratch)):
                raise StageError('Resolve preset export failed')
            files = [p for p in scratch.iterdir() if p.is_file() and not p.is_symlink() and p.suffix.lower() == '.xml']
            if len(files) != 1:
                raise StageError('Resolve preset export did not produce one XML file')
            with files[0].open('rb') as stream:
                data = stream.read(MAX_XML + 1)
        return self.import_bytes(name, data, origin='resolve')

    def map_items(self, ident, mappings):
        record = self.get(ident)
        if record['origin'] not in ('file', 'resolve'):
            raise StageError('Only imported Resolve presets can be mapped')
        if not isinstance(mappings, dict):
            raise StageError('Invalid Resolve field mapping')
        data = self._verify_import(record)
        if record.get('layout_override') is not None:
            raise StageError('An edited imported layout cannot be remapped; import a new copy')
        merged = {**record.get('mappings', {}), **mappings}
        parsed = parse_xml(data, merged, auto_types=record.get('auto_types', False))
        record.update(layout=parsed['layout'], diagnostics=parsed['diagnostics'], mappings=merged)
        self._save(record)
        return record
