"""User-chosen LUT for production encodes (staged, Run I).

The page never sends a path. This backend lists candidates from the two Resolve LUT folders (.cube and .3dl; ffmpeg lut3d
reads both; other extensions are counted and skipped), gives each a stable id (hash of real path + mtime + size), and
accepts only an id from the current list. A LUT must be a regular file whose REAL path (after symlink resolution) is under
one of those folders. ffmpeg parse verdicts are cached per (id, mtime, size).

Resolve's own .cube files are not all readable by ffmpeg as they are: most carry `LUT_3D_INPUT_RANGE` / `LUT_1D_INPUT_RANGE`
lines, many are 1D tables (`LUT_1D_SIZE`, ffmpeg needs `lut1d` for those) and a few hold a 1D shaper plus a 3D table. For those,
`ffmpeg_filter()` writes a small app-owned sibling copy (the original is never touched) and returns the filter chain
(`lut1d` then `lut3d`, as Resolve applies them). Every place that applies a LUT, preview and encode, uses that one function.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .common import StageError
from . import osdeps

DEFAULT_ROOTS = osdeps.lut_roots()
EXTENSIONS = ('.cube', '.3dl')
CAP = 600
SCAN_TTL_S = 5.0
PROBE_TIMEOUT_S = 20
_ID = re.compile(r'^[0-9a-f]{16}$')
_PREP_DIR = Path(tempfile.gettempdir()) / 'proxymity-lut-cache'
PREP_VERSION = 3   # bump when the way prepared files are written changes (they are cached by this)
_prep_lock = threading.Lock()
_prep_memo: dict = {}   # (real path, mtime_ns, size) -> filter chain string
_NUM = re.compile(r'^[-+.\d]')


def validate_lut_id(value: Any) -> str:
    """Empty means no LUT. Anything else must be the 16-hex id produced by this module (never a path)."""
    if type(value) is not str:
        raise StageError('LUT id must be text')
    if value == '':
        return ''
    if not _ID.match(value):
        raise StageError('LUT id is not valid')
    return value


def filter_path(path: Any) -> str:
    """Escape a file path for use as a value inside an ffmpeg filtergraph option."""
    return ''.join('\\' + c if c in "\\:'[],;" else c for c in str(path))


def _split_cube(real: Path):
    """Parse a .cube into (n1, n3, range1, range3, domain, rows1, rows3, ok). Rows stay as the file's own text."""
    n1 = n3 = 0
    r1 = r3 = None
    dmin = dmax = None
    rows: list[bytes] = []
    with real.open('rb') as fh:
        for raw in fh:
            t = raw.strip()
            if not t or t.startswith(b'#'):
                continue
            if _NUM.match(t.decode('latin1')):
                rows.append(t)
                continue
            parts = t.decode('latin1').split()
            key = parts[0].upper()
            try:
                if key == 'LUT_1D_SIZE':
                    n1 = int(parts[1])
                elif key == 'LUT_3D_SIZE':
                    n3 = int(parts[1])
                elif key == 'LUT_1D_INPUT_RANGE':
                    r1 = (parts[1], parts[2])
                elif key == 'LUT_3D_INPUT_RANGE':
                    r3 = (parts[1], parts[2])
                elif key == 'DOMAIN_MIN':
                    dmin = parts[1:4]
                elif key == 'DOMAIN_MAX':
                    dmax = parts[1:4]
            except (IndexError, ValueError):
                raise StageError('LUT file header is not valid')
    need1, need3 = n1, n3 ** 3 if n3 else 0
    if len(rows) != need1 + need3 or need1 + need3 == 0:
        raise StageError('LUT table size does not match its header')
    return n1, n3, r1, r3, (dmin, dmax), rows[:need1], rows[need1:]


def _write_cube(dest: Path, size_key: str, size: int, rng, domain, rows) -> None:
    lo, hi = rng if rng else (None, None)
    if lo is None and domain[0] and domain[1]:
        lo, hi = domain[0][0], domain[1][0]
    if size_key == 'LUT_1D_SIZE' and lo is not None and float(lo) != 0.0:
        # ffmpeg's lut1d honours DOMAIN_MAX but not a non-zero DOMAIN_MIN, so resample the table onto a domain that starts at 0
        import numpy as np
        flo, fhi = float(lo), float(hi)
        tab = np.array([[float(v) for v in r.split()[:3]] for r in rows], dtype=np.float64)
        x = np.linspace(0.0, fhi, size)
        pos = np.clip((x - flo) / (fhi - flo), 0.0, 1.0) * (size - 1)
        grid = np.arange(size)
        cols = [np.interp(pos, grid, tab[:, c]) for c in range(3)]
        rows = [(' '.join(f'{cols[c][i]:.10f}' for c in range(3))).encode('ascii') for i in range(size)]
        lo = '0'
    head = [f'{size_key} {size}']
    if lo is not None and (float(lo), float(hi)) != (0.0, 1.0):
        head += [f'DOMAIN_MIN {lo} {lo} {lo}', f'DOMAIN_MAX {hi} {hi} {hi}']
    tmp = dest.with_name(dest.name + f'.{os.getpid()}.part')
    with tmp.open('wb') as out:
        out.write(('\n'.join(head) + '\n').encode('ascii'))
        out.write(b'\n'.join(rows))
        out.write(b'\n')
    os.replace(tmp, dest)


def filter_steps(path: Any) -> list:
    """The LUT as structured filter steps [(name, {option: value}, cli_text)], see the module note. Raises StageError for a file it
    cannot make safe. `ffmpeg_filter` joins the cli_text parts; in-process users (PyAV) take name + options."""
    real = Path(str(path))
    st = real.stat()
    key = (str(real), st.st_mtime_ns, st.st_size)
    with _prep_lock:
        hit = _prep_memo.get(key)
        if hit is not None:
            return hit
        def step(name, opts, text=None):
            return (name, opts, text or (name + '=' + ':'.join(f'{k}={filter_path(v)}' for k, v in opts.items())))
        suffix = real.suffix.lower()
        if suffix != '.cube':
            steps = [step('lut3d', {'file': str(real), 'interp': 'tetrahedral'})]
        else:
            n1, n3, r1, r3, domain, rows1, rows3 = _split_cube(real)
            if not n1 and not r3 and n3:
                steps = [step('lut3d', {'file': str(real), 'interp': 'tetrahedral'})]
            else:
                _PREP_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
                tag = hashlib.sha256(json.dumps([PREP_VERSION, key]).encode('utf-8')).hexdigest()[:20]
                steps = []
                if n1:
                    dest = _PREP_DIR / f'{tag}-1d.cube'
                    if not dest.is_file() or dest.stat().st_size == 0:
                        _write_cube(dest, 'LUT_1D_SIZE', n1, r1, domain, rows1)
                    steps.append(step('lut1d', {'file': str(dest), 'interp': 'linear'}))
                if n3:
                    dest = _PREP_DIR / f'{tag}-3d.cube'
                    lo3, hi3 = (float(r3[0]), float(r3[1])) if r3 else (0.0, 1.0)
                    if (lo3, hi3) != (0.0, 1.0):
                        # ffmpeg's lut3d does not map a non-default input range reliably: scale the picture into 0..1 first
                        expr = f"clip((val/maxval-({lo3!r}))/({hi3 - lo3!r}),0,1)*maxval"
                        text = f"lutrgb=r='{expr}':g='{expr}':b='{expr}'".replace(',', '\\,')
                        steps.append(('lutrgb', {'r': expr, 'g': expr, 'b': expr}, text))
                    if not dest.is_file() or dest.stat().st_size == 0:
                        _write_cube(dest, 'LUT_3D_SIZE', n3, None, (None, None), rows3)
                    steps.append(step('lut3d', {'file': str(dest), 'interp': 'tetrahedral'}))
        if len(_prep_memo) > 256:
            _prep_memo.clear()
        _prep_memo[key] = steps
        return steps


def ffmpeg_filter(path: Any) -> str:
    """The ffmpeg command-line filter chain that applies this LUT file (see the module note)."""
    return ','.join(text for _n, _o, text in filter_steps(path))


def _inside(real: Path, roots: list[Path]) -> bool:
    return any(real.is_relative_to(root) for root in roots)


class LutService:
    def __init__(self, roots: Any = None, ffmpeg: str = 'ffmpeg'):
        self.roots = tuple(Path(r) for r in (roots if roots is not None else DEFAULT_ROOTS))
        self.ffmpeg = ffmpeg
        self._lock = threading.RLock()
        self._scan_at = 0.0
        self._scan: dict[str, Any] | None = None
        self._verdicts: dict[tuple, dict[str, Any]] = {}  # leak-ok: one tiny entry per LUT file version; bounded by the LUT folder

    def _real_roots(self) -> list[Path]:
        found = []
        for root in self.roots:
            try:
                found.append(root.resolve(strict=True))
            except OSError:
                pass
        return found

    @staticmethod
    def _id(real: Path, st: os.stat_result) -> str:
        return hashlib.sha256(json.dumps([str(real), st.st_mtime_ns, st.st_size], separators=(',', ':')).encode('utf-8')).hexdigest()[:16]

    def scan(self, force: bool = False) -> dict[str, Any]:
        with self._lock:
            if not force and self._scan is not None and time.monotonic() - self._scan_at < SCAN_TTL_S:
                return self._scan
            entries: list[dict[str, Any]] = []
            skipped = {'other_extension': 0, 'not_regular_or_outside_folders': 0, 'over_cap': 0}
            roots = self._real_roots()
            seen: set[str] = set()
            for root in self.roots:
                if not root.is_dir():
                    continue
                for dirpath, _dirnames, filenames in os.walk(root, followlinks=False):
                    for name in sorted(filenames):
                        p = Path(dirpath) / name
                        if p.suffix.lower() not in EXTENSIONS:
                            skipped['other_extension'] += 1
                            continue
                        try:
                            real = p.resolve(strict=True)
                            st = real.stat()
                            if not _inside(real, roots) or not real.is_file():
                                raise OSError('not a regular file under the LUT folders')
                        except OSError:
                            skipped['not_regular_or_outside_folders'] += 1
                            continue
                        if str(real) in seen:
                            continue
                        seen.add(str(real))
                        entries.append({'id': self._id(real, st), 'name': p.relative_to(root).with_suffix('').as_posix(),
                                        'real': str(real), 'size_bytes': st.st_size, 'mtime_ns': st.st_mtime_ns})
            entries.sort(key=lambda e: (e['name'].lower(), e['id']))
            if len(entries) > CAP:
                skipped['over_cap'] = len(entries) - CAP
                entries = entries[:CAP]
            self._scan = {'entries': entries, 'skipped': skipped, 'cap': CAP}
            self._scan_at = time.monotonic()
            return self._scan

    def find(self, lut_id: str) -> dict[str, Any] | None:
        """Cached list only (used by polls); never probes ffmpeg."""
        lut_id = validate_lut_id(lut_id)
        return next((e for e in self.scan()['entries'] if e['id'] == lut_id), None) if lut_id else None

    def lookup(self, lut_id: str) -> dict[str, Any]:
        """Fresh list for a selection or a job: the id must be in the current listing."""
        lut_id = validate_lut_id(lut_id)
        if not lut_id:
            raise StageError('No LUT selected')
        entry = next((e for e in self.scan(force=True)['entries'] if e['id'] == lut_id), None)
        if entry is None:
            raise StageError('LUT is not in the current list (refresh the LUT list); no LUT used')
        return entry

    def verdict(self, entry: dict[str, Any]) -> dict[str, Any]:
        """One tiny lut3d run per file version; the verdict is cached."""
        key = (entry['id'], entry['mtime_ns'], entry['size_bytes'])
        with self._lock:
            cached = self._verdicts.get(key)
        if cached is not None:
            return cached
        try:
            chain = ffmpeg_filter(entry['real'])
        except (StageError, OSError) as exc:
            result = {'ok': False, 'reason': str(exc) if isinstance(exc, StageError) else 'LUT file could not be read'}
            with self._lock:
                self._verdicts[key] = result
            return result
        argv = [self.ffmpeg, '-nostdin', '-hide_banner', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=gray:s=16x16:d=0.04',
                '-vf', chain, '-frames:v', '1', '-f', 'null', '-']
        try:
            out = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=PROBE_TIMEOUT_S, check=False)
            ok = out.returncode == 0 and not out.stderr.strip()
            result = {'ok': ok, 'reason': None if ok else 'LUT could not be parsed by ffmpeg'}
        except subprocess.TimeoutExpired:
            result = {'ok': False, 'reason': 'LUT probe timed out'}
        with self._lock:
            self._verdicts[key] = result
        return result

    def resolve_for_job(self, lut_id: str, sha256_of: Callable[[Path], str]) -> dict[str, Any]:
        """Everything the job fingerprint needs: real path, size, mtime, sha256. Refuses rather than guessing."""
        entry = self.lookup(lut_id)
        verdict = self.verdict(entry)
        if not verdict['ok']:
            raise StageError(f"LUT '{entry['name']}' refused: {verdict['reason']}")
        roots = self._real_roots()
        real = Path(entry['real']).resolve(strict=True)
        if not _inside(real, roots) or not real.is_file():
            raise StageError('LUT refused: not a regular file in the LUT folders (symlink or moved)')
        st = real.stat()
        if self._id(real, st) != entry['id']:
            raise StageError('LUT changed since it was listed; refresh the LUT list')
        return {'id': entry['id'], 'name': entry['name'], 'path': str(real), 'size_bytes': st.st_size,
                'mtime_ns': st.st_mtime_ns, 'sha256': sha256_of(real), 'roots': [str(r) for r in roots]}

    def summary(self, selected_id: str) -> dict[str, Any]:
        scan = self.scan()
        status, name = 'none', ''
        if selected_id:
            hit = next((e for e in scan['entries'] if e['id'] == selected_id), None)
            if hit is None:
                status = 'not_in_list'
            else:
                name = hit['name']
                cached = self._verdicts.get((hit['id'], hit['mtime_ns'], hit['size_bytes']))
                status = 'not_checked' if cached is None else ('ready' if cached['ok'] else 'unparseable')
        return {'selected': selected_id or '', 'selected_name': name, 'status': status,
                'options': [{'id': e['id'], 'name': e['name']} for e in scan['entries']],
                'skipped': dict(scan['skipped']), 'cap': CAP,
                'folders_present': sum(1 for r in self.roots if r.is_dir())}


def check_spec_lut(lut: Any) -> Path:
    """Build-time check on the job's LUT record: the recorded real path must still be a regular file under its folders."""
    if type(lut) is not dict or not isinstance(lut.get('path'), str) or not isinstance(lut.get('roots'), list):
        raise StageError('LUT record is malformed')
    raw = Path(lut['path'])
    real = raw.resolve(strict=True)
    if str(real) != str(raw):
        raise StageError('LUT refused: path is not the real file (symlink)')
    roots = [Path(r).resolve(strict=True) for r in lut['roots'] if Path(r).exists()]
    if not _inside(real, roots) or not real.is_file():
        raise StageError('LUT refused: not a regular file in the LUT folders')
    return real
