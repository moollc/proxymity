"""Playback ids for finished proxies of the CURRENT run.

The page only ever receives opaque ids (p + 24 hex). A host-only message (kind media_resolve) turns an id into a path,
and the host re-checks that the real path is inside its granted output root before it streams anything.
Rules here:
- an id is minted only for a job whose manifest state is 'published' with qa.status PASS, whose final_path is a
  regular file, and whose realpath is inside the granted output root (symlinks resolved);
- only jobs of the run folder the driver is currently using are listed; a new run clears the registry;
- resolve() re-checks the stored real path at every call (a symlink swapped in after minting is refused);
- no path, no ffprobe text and no exception text ever leaves this module in a page-bound value.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import threading
from pathlib import Path

from proxymity import osdeps

ID_RE = re.compile(r'^p[0-9a-f]{24}$')
MAX_IDS = 256
FAILED_STATES = {'failed', 'qa_failed', 'interrupted', 'cancelled'}


class PlaybackError(Exception):
    """Fixed reason strings only."""


def _inside(child: str, root: str) -> bool:
    return osdeps.same_or_inside(child, root)   # case-insensitive on Windows, exact on macOS


def _regular_file(path: str) -> bool:
    try:
        return stat.S_ISREG(os.stat(path).st_mode)
    except OSError:
        return False


def _probe_duration(path: str) -> float | None:
    try:
        from preview_media import _tool
        out = subprocess.run([_tool('ffprobe'), '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', path],
                             capture_output=True, text=True, timeout=15, check=False)
        return round(float(out.stdout.strip()), 3) if out.returncode == 0 and out.stdout.strip() else None
    except Exception:  # missing tool, timeout, odd output: no duration, never an error text
        return None


class PlaybackRegistry:
    def __init__(self):
        self._nonce = secrets.token_hex(16)
        self._lock = threading.Lock()
        self._run = None          # real run folder the ids belong to
        self._ids: dict[str, dict] = {}   # id -> {'path': real file, 'sha': output sha, 'duration': float|None}  # leak-ok: bounded: ids are only added while fewer than MAX_IDS (256) exist, and cleared with a new run
        self._rows: list[dict] = []       # page-safe entries for the current run
        self._dur: dict = {}              # (path, mtime_ns, size) -> seconds

    def clip_duration(self, path):
        if not path:
            return None
        try:
            st = os.stat(path)
        except OSError:
            return None
        key = (path, st.st_mtime_ns, st.st_size)
        with self._lock:
            if key in self._dur:
                return self._dur[key]
        value = _probe_duration(path)
        with self._lock:
            if len(self._dur) > 512:
                self._dur.clear()
            self._dur[key] = value
        return value

    def clear(self):
        with self._lock:
            self._run, self._ids, self._rows = None, {}, []

    def refresh(self, run_dir, out_root: str | None) -> list[dict]:
        """Page-safe list for the current run: id, clip_id, name, duration, status. Never a path."""
        if run_dir is None or out_root is None:
            self.clear()
            return []
        run = os.path.realpath(str(run_dir))
        root = os.path.realpath(out_root)
        with self._lock:
            if run != self._run:
                self._run, self._ids, self._rows = run, {}, []
            rows = []
            # run/<clip uuid>/<variant folder>/manifest.json (one folder per clip, as the production worker writes them)
            manifests = sorted(Path(run).glob('*/*/manifest.json'))
            for man in manifests:
                try:
                    data = json.loads(man.read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    continue
                jobs = data.get('jobs') if isinstance(data, dict) else None
                if not isinstance(jobs, dict):
                    continue
                for clip_id, rec in jobs.items():
                    if not isinstance(rec, dict):
                        continue
                    state = rec.get('state')
                    final = rec.get('final_path')
                    name = Path(final).stem if isinstance(final, str) and final else str(clip_id)[:8]
                    if state == 'published' and (rec.get('qa') or {}).get('status') == 'PASS' and isinstance(final, str):
                        real = os.path.realpath(final)
                        if not (_regular_file(real) and _inside(real, root)):
                            rows.append({'id': None, 'clip_id': str(clip_id), 'name': name, 'duration': None, 'status': 'refused'})
                            continue
                        digest = str(rec.get('output_sha256') or '')
                        pid = 'p' + hashlib.sha256((self._nonce + real + digest).encode()).hexdigest()[:24]
                        if pid not in self._ids and len(self._ids) < MAX_IDS:
                            self._ids[pid] = {'path': real, 'sha': digest, 'duration': _probe_duration(real)}
                        if pid in self._ids:
                            rows.append({'id': pid, 'clip_id': str(clip_id), 'name': name,
                                         'duration': self._ids[pid]['duration'], 'status': 'ready'})
                    elif state in FAILED_STATES:
                        rows.append({'id': None, 'clip_id': str(clip_id), 'name': name, 'duration': None, 'status': 'failed'})
            self._rows = rows
            return [dict(r) for r in rows]

    def ready_paths(self) -> list:
        """(clip_id, real proxy path) of every finished, QA-passed proxy of the current run. Host/backend use only; never reaches the page."""
        with self._lock:
            return [(r['clip_id'], self._ids[r['id']]['path']) for r in self._rows if r.get('status') == 'ready' and r.get('id') in self._ids]

    def resolve(self, pid, out_root: str | None) -> str:
        """Host-only: id -> real path, re-checked now. Raises PlaybackError with a fixed reason."""
        if type(pid) is not str or not ID_RE.match(pid):
            raise PlaybackError('id refused')
        if out_root is None:
            raise PlaybackError('no output folder granted')
        with self._lock:
            entry = self._ids.get(pid)
        if entry is None:
            raise PlaybackError('unknown or expired id')
        real = os.path.realpath(entry['path'])
        root = os.path.realpath(out_root)
        if not (_regular_file(real) and _inside(real, root)):
            raise PlaybackError('file is not an output of the granted folder')
        return real
