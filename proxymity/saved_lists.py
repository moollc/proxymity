"""Saved lists: a named set of clips together with the settings they were made with, kept as small JSON files beside the app's settings.

A list stores, for every clip, its Resolve clip id, name, file path and whether it was ticked; the settings (burn-in, format, size, LUT id, bitrates...);
the per-clip audio routing the user chose; the Resolve project it came from; and the NAME of the output folder (never a usable path: the output folder
is a host grant and a list cannot change it). Removing a list moves its file to `.removed/` (nothing is ever deleted)."""
from __future__ import annotations
import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any
from .common import StageError
from .ui_settings import atomic_write_text

SCHEMA = 1
NAME_MAX = 80
CLIPS_MAX = 2000
SETTING_KEYS = ('b24', 'b60', 'size', 'burn_enabled', 'burnname', 'burntc', 'burn_frame', 'burn_rate', 'burn_res', 'burn_custom',
                'verify_full_hash', 'format', 'lut_id', 'replicate', 'replicate_levels',
                'burnin_style', 'decode_quiet', 'hw_decode', 'prores_encoder', 'active_profile')


def clean_name(name: Any) -> str:
    if not isinstance(name, str):
        raise StageError('Give the list a name')
    n = re.sub(r'\s+', ' ', re.sub(r'[\x00-\x1f\x7f]+', ' ', name)).strip()
    if not n or len(n) > NAME_MAX:
        raise StageError(f'Give the list a name of 1 to {NAME_MAX} characters')
    return n


def file_stem(name: str) -> str:
    slug = re.sub(r'[^A-Za-z0-9]+', '-', name).strip('-').lower()[:40] or 'list'
    return f"{slug}-{hashlib.sha1(name.casefold().encode('utf-8')).hexdigest()[:8]}"   # two names never share a file


def _routing_out(routing: Any, ids: set) -> dict:
    out: dict = {}
    for cid, slots in (routing or {}).items():
        if cid in ids and isinstance(slots, dict):
            clean = {str(int(k)): int(v) for k, v in slots.items() if str(k).lstrip('-').isdigit() and isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 64 and 1 <= int(k) <= 64}
            if clean:
                out[cid] = clean
    return out


def validate(data: Any) -> dict[str, Any]:
    """A list read from disk is data, not code: anything odd is refused, only whitelisted settings and plain values are kept."""
    if not isinstance(data, dict) or data.get('schema') != SCHEMA:
        raise StageError('This list was saved by a different version and cannot be read')
    name = clean_name(data.get('name'))
    clips = data.get('clips')
    if not isinstance(clips, list) or not clips or len(clips) > CLIPS_MAX:
        raise StageError('This list has no clips, or too many')
    rows = []
    for c in clips:
        if not isinstance(c, dict) or not isinstance(c.get('clip_id'), str) or not c['clip_id'] or len(c['clip_id']) > 256:
            raise StageError('This list has a damaged clip entry')
        rows.append({'clip_id': c['clip_id'], 'name': str(c.get('name', ''))[:300], 'path': str(c.get('path', ''))[:2000], 'included': bool(c.get('included'))})
    settings = {k: v for k, v in (data.get('settings') or {}).items() if k in SETTING_KEYS and isinstance(v, (bool, int, str)) and (not isinstance(v, str) or len(v) < 300)} \
        if isinstance(data.get('settings'), dict) else {}
    routing = _routing_out({cid: {int(k): v for k, v in s.items() if str(k).isdigit()} for cid, s in (data.get('routing') or {}).items() if isinstance(s, dict)}, {r['clip_id'] for r in rows}) \
        if isinstance(data.get('routing'), dict) else {}
    return {'schema': SCHEMA, 'name': name, 'saved': str(data.get('saved', ''))[:20], 'project_id': str(data.get('project_id', ''))[:100], 'project_name': str(data.get('project_name', ''))[:200],
            'output_name': str(data.get('output_name', ''))[:200], 'clips': rows, 'settings': settings, 'routing': routing}


def meta(data: dict[str, Any]) -> dict[str, Any]:
    return {'name': data['name'], 'clips': len(data['clips']), 'included': sum(1 for c in data['clips'] if c['included']), 'project': data['project_name'], 'saved': data['saved']}


class SavedLists:
    def __init__(self, folder):
        self.folder = Path(folder)

    def _path(self, name: str) -> Path:
        return self.folder / (file_stem(name) + '.json')

    def save(self, name: str, *, project_id: str, project_name: str, clips: list, settings: dict, routing: dict | None = None, output_name: str = '', replace: bool = False) -> dict:
        name = clean_name(name)
        path = self._path(name)
        if path.exists() and not replace:
            raise StageError(f'A list named "{name}" already exists')
        rows = [{'clip_id': str(c['clip_id']), 'name': str(c.get('name', '')), 'path': str(c.get('path', '')), 'included': bool(c.get('included'))} for c in clips if c.get('clip_id')]
        if not rows:
            raise StageError('There are no clips to save')
        if len(rows) > CLIPS_MAX:
            raise StageError(f'A list can hold at most {CLIPS_MAX} clips')
        data = validate({'schema': SCHEMA, 'name': name, 'saved': time.strftime('%Y-%m-%d %H:%M'), 'project_id': project_id, 'project_name': project_name, 'output_name': output_name,
                         'clips': rows, 'settings': {k: settings[k] for k in SETTING_KEYS if k in settings},
                         'routing': {cid: {str(k): v for k, v in s.items()} for cid, s in (routing or {}).items() if isinstance(s, dict)}})
        self.folder.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=1) + '\n')
        return meta(data)

    def exists(self, name: str) -> bool:
        return self._path(clean_name(name)).is_file()

    def list(self) -> list[dict[str, Any]]:
        out = []
        for f in sorted(self.folder.glob('*.json')) if self.folder.is_dir() else []:
            try:
                out.append(meta(validate(json.loads(f.read_text(encoding='utf-8')))))
            except (OSError, ValueError, StageError):
                continue                      # a damaged file never breaks the list
        return sorted(out, key=lambda m: (m['saved'], m['name'].casefold()), reverse=True)

    def load(self, name: str) -> dict[str, Any]:
        path = self._path(clean_name(name))
        try:
            return validate(json.loads(path.read_text(encoding='utf-8')))
        except FileNotFoundError:
            raise StageError('That list no longer exists')
        except (OSError, ValueError):
            raise StageError('That list could not be read')

    def remove(self, name: str) -> None:
        """Moves the file to `.removed/` with a time stamp. Never deletes."""
        path = self._path(clean_name(name))
        if not path.is_file():
            raise StageError('That list no longer exists')
        aside = self.folder / '.removed'
        aside.mkdir(exist_ok=True)
        dest = aside / f"{path.stem}-{time.strftime('%Y%m%d-%H%M%S')}.json"
        os.replace(path, dest)
