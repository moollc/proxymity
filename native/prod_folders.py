"""Folder grants and folder rules (trust rules 1, 2 and 4). Paths come only from the host; the page never supplies one."""
from __future__ import annotations
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any
from proxymity import osdeps
from proxymity.common import StageError
from proxymity.ui_native import recent_state
from proxymity.ui_settings import atomic_write_text

# Resolve's cache and proxy locations on macOS. Injectable in tests; the live location in a user's project is not discovered here.
CACHE_ROOTS = osdeps.cache_roots()
PROXYMITY_FOLDER_NAMES = {'CacheClip', 'Proxy Media'}
MAX_WALK = 20000
INDEX_NAME = 'backend-run-index.json'


def _is_link(p: Path) -> bool:
    """A symlink, or on Windows a junction (mount point), both of which can lead out of a granted folder.
    os.path.isjunction exists from Python 3.12; on 3.11 the reparse tag in lstat says the same."""
    if p.is_symlink():
        return True
    isjunction = getattr(os.path, 'isjunction', None)
    if isjunction is not None:
        return bool(isjunction(p))
    try:
        return getattr(os.lstat(p), 'st_reparse_tag', 0) == 0xA0000003   # IO_REPARSE_TAG_MOUNT_POINT
    except OSError:
        return False


def _real_dir(value: Any, label: str) -> Path:
    if type(value) is not str or not value.strip() or '\x00' in value or not os.path.isabs(value):
        raise StageError(f'{label}: the host must supply an absolute folder')
    try:
        real = Path(value).resolve(strict=True)
    except OSError:
        raise StageError(f'{label} does not exist')
    if not real.is_dir():
        raise StageError(f'{label} is not a folder')
    return real


class Grants:
    """Session-held host grants. Renderer messages never reach grant()."""

    def __init__(self, cache_roots=None):
        self.output: Path | None = None
        self.run_root: Path | None = None
        self.cache_roots = [Path(p) for p in (cache_roots or CACHE_ROOTS)]

    def grant(self, payload: Any) -> None:
        if type(payload) is not dict or set(payload) != {'output_dir', 'run_root'}:
            raise StageError('A grant must carry exactly output_dir and run_root')
        out = _real_dir(payload['output_dir'], 'Output folder')
        run = _real_dir(payload['run_root'], 'Run root')
        if out == run or run in out.parents or out in run.parents:
            raise StageError('Output folder and run root must be separate, non-nested folders')
        self.output, self.run_root = out, run

    def check_current(self) -> None:
        """Re-resolve each grant: refuse if a folder was replaced or re-pointed by a symlink since it was granted."""
        if self.output is None or self.run_root is None:
            raise StageError('Choose an output folder and a run root first (host folder grant)')
        if _real_dir(str(self.output), 'Output folder') != self.output or _real_dir(str(self.run_root), 'Run root') != self.run_root:
            raise StageError('A granted folder moved or was replaced; grant it again')


def check_output(out: Path, sources: list[str], proxies: list[str], cache_roots) -> dict[str, Any]:
    """Refuse an output folder that is unsafe. Never overwrites: the worker still refuses an existing output."""
    if not os.access(out, os.W_OK | os.X_OK):
        raise StageError('Output folder is not writable')
    for src in sources:
        sdir = Path(src).parent.resolve()
        if out == sdir or sdir in out.parents:
            raise StageError('Output folder is inside a selected source folder')
        if out in sdir.parents:
            raise StageError('Output folder contains a selected source folder')
    for cache in list(cache_roots) + [Path(p).parent for p in proxies]:
        cache = Path(cache).resolve()
        if out == cache or cache in out.parents:
            raise StageError('Output folder is inside a Resolve cache or proxy folder')
    if any(part in PROXYMITY_FOLDER_NAMES for part in out.parts):
        raise StageError('Output folder is inside a Resolve cache or proxy folder')
    walked = 0
    for root, dirs, files in os.walk(out, followlinks=False):
        for name in dirs + files:
            walked += 1
            if walked > MAX_WALK:
                raise StageError('Output folder has too many items to verify symlinks; choose a smaller folder')
            p = Path(root) / name
            if _is_link(p):
                target = p.resolve()
                if target != out and out not in target.parents:
                    raise StageError('Output folder contains a symlink or junction whose target is outside it')
    return {'writable': True, 'entries_walked': walked}


def _sha(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


class RunRegistry:
    """Run folders this backend created under the granted run root, plus its manifest-check record."""

    def __init__(self, root: Path):
        self.root = Path(root).resolve(strict=True)
        self.index = self.root / INDEX_NAME
        self.entries = self._load()

    def _load(self) -> list[dict[str, Any]]:
        try:
            data = json.loads(self.index.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as exc:
            raise StageError('Run index unreadable; refusing to use the run root') from exc
        if not isinstance(data, list):
            raise StageError('Run index malformed; refusing to use the run root')
        return data

    def _save(self) -> None:
        atomic_write_text(self.index, json.dumps(self.entries, indent=1, sort_keys=True) + '\n')

    def create_run(self) -> Path:
        """New run folder by exclusive creation (mkdir fails if the name exists)."""
        name = time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:8]
        path = self.root / name
        try:
            os.mkdir(path)
        except FileExistsError:
            raise StageError('Run folder already exists; nothing started')
        return path

    def record(self, run_dir: Path, *, parent: str | None, fingerprint: str, sources: dict, clip_ids: list, project_id: Any) -> None:
        rel = Path(run_dir).resolve(strict=True).relative_to(self.root).as_posix()
        if any(e['rel'] == rel for e in self.entries):
            raise StageError('Run already recorded')
        self.entries.append({'rel': rel, 'parent': parent, 'fingerprint': fingerprint, 'sources': sources,
                             'clip_ids': sorted(clip_ids), 'project_id': project_id, 'manifest_sha256': None})
        self._save()

    def find(self, path: Any) -> tuple[Path, dict[str, Any]]:
        """Resolve a host-supplied run folder and require it to be one this backend recorded, with no symlink on the way."""
        if isinstance(path, Path):
            path = str(path)
        if type(path) is not str or not os.path.isabs(path):
            raise StageError('Run folder must be an absolute path')
        given = Path(path)
        try:
            below = given.relative_to(self.root)
        except ValueError:
            below = None
        if below is not None:  # check the path as given, before resolution: a symlink to a recorded run is still refused
            cur = self.root
            for part in below.parts:
                cur = cur / part
                if _is_link(cur):
                    raise StageError('Run folder path contains a symlink or junction')
        try:
            real = given.resolve(strict=True)
        except OSError:
            raise StageError('Run folder does not exist')
        try:
            rel = real.relative_to(self.root).as_posix()
        except ValueError:
            raise StageError('Run folder is outside the granted run root')
        cur = self.root
        for part in Path(rel).parts:
            cur = cur / part
            if _is_link(cur):
                raise StageError('Run folder path contains a symlink or junction')
        if not real.is_dir():
            raise StageError('Run folder is not a folder')
        entry = next((e for e in self.entries if e['rel'] == rel), None)
        if entry is None:
            raise StageError('Not a run this backend created under the granted run root; refused')
        return real, entry

    def classify(self, path: Any) -> tuple[Path, dict[str, Any], str]:
        """Find, then check the manifest (worker.json) against the record. First verification records its hash; later ones must match."""
        real, entry = self.find(path)
        worker = real / 'worker.json'
        if worker.is_file():
            digest = _sha(worker)
            if entry['manifest_sha256'] is None:
                entry['manifest_sha256'] = digest
                self._save()
            elif entry['manifest_sha256'] != digest:
                raise StageError('Run manifest changed since it was recorded; refused')
            try:
                specs = json.loads(worker.read_text(encoding='utf-8')).get('specs') or []
                ids = {s['native']['clip_id'] for s in specs}
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise StageError('Run manifest unreadable; refused') from exc
            if not ids or not ids <= set(entry['clip_ids']):
                raise StageError('Run manifest clips do not match the recorded selection; refused')
        return real, entry, recent_state(real)
