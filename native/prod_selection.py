"""Selection fingerprint (trust rule 3) and stable source identity. Read-only; never writes to Resolve."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
from typing import Any
from proxymity.common import identity, StageError

IDENTITY_KEYS = ('path', 'device', 'inode', 'size_bytes', 'mtime_ns')


def canonical_sha(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), default=str).encode('utf-8')).hexdigest()


def stable_identity(path: str | Path) -> dict[str, Any]:
    """Device/inode/size/mtime of a source. ctime is left out on purpose: chmod must not look like a source change."""
    try:
        full = identity(str(path))
    except OSError:
        return {'path': str(path), 'missing': True}
    return {k: full[k] for k in IDENTITY_KEYS}


def source_paths(snapshot: dict[str, Any]) -> list[str]:
    """Every source file a job would read: the clip itself plus each linked-audio file."""
    paths: list[str] = []
    for row in snapshot.get('clips', []):
        paths.append(str(row['path']))
        mapping = row.get('audio_mapping')
        linked = mapping.get('linked_audio') if isinstance(mapping, dict) else None
        if isinstance(linked, dict):
            for entry in linked.values():
                if isinstance(entry, dict) and entry.get('path'):
                    paths.append(str(entry['path']))
    return paths


def selection_fingerprint(snapshot: Any) -> str:
    """Fingerprint of (project, clip ids, paths, source identities, audio mappings) for a snapshot."""
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get('clips'), list):
        raise StageError('Selection unavailable; refresh')
    clips = []
    for row in sorted(snapshot['clips'], key=lambda r: str(r.get('clip_id'))):
        sources = [stable_identity(p) for p in source_paths({'clips': [row]})]
        clips.append({'clip_id': row.get('clip_id'), 'path': row.get('path'), 'sources': sources,
                      'audio_mapping': row.get('audio_mapping')})
    return canonical_sha({'project_id': snapshot.get('project_id'), 'clips': clips})
