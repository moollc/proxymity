"""Real thumbnails and output-look previews for the production page (staged, NOT installed).

Sources are only read: ffprobe and ffmpeg run as child processes of this module and are stopped by subprocess on timeout.
All decoding runs on ONE background thread. Callers (state polls, Generate) only register wanted slots and read results,
so a slow, stalled or offline source never blocks a poll. Cache key: (kind, realpath, mtime_ns, size, burn-in flags,
geometry rule). Reasons are fixed strings: no path and no ffmpeg text ever leaves this module.

Preview geometry and burn-in follow the encoder: scale_divisor 4 (proxymity/encode.py), strip height min(64, h),
burn-in from proxymity/burnin.py make_caption_renderer, timecode and drop-frame from ffprobe tags like proxymity/preflight.py.
"""
from __future__ import annotations

import base64
import collections
import hashlib
import io
import json
import os
import shutil
import subprocess
import threading
import time
from fractions import Fraction
from pathlib import Path

try:
    from PIL import Image
    from proxymity.burnin import STRIP_HEIGHT
    from proxymity.burnin_layout import build_overlay
    from proxymity.luts import ffmpeg_filter
    from proxymity import resolve_decode
    IMPORT_ERROR = None
except Exception as exc:  # reported to the page as a fixed reason, never as text
    Image = None
    build_overlay = None
    STRIP_HEIGHT = 64
    IMPORT_ERROR = exc

THUMB_WIDTH = 320
THUMB_MAX_BYTES = 60 * 1024
PREVIEW_MAX_BYTES = 400 * 1024
PREVIEW_DIVISOR = 4            # encoder default scale_divisor
MAX_FRAME_PIXELS = 40_000_000  # huge-frame guard (refuses e.g. 16384x8192)
PROBE_TIMEOUT_S = 30
DECODE_TIMEOUT_S = 60
CACHE_LIMIT = 64
JPEG_QUALITIES = (88, 82, 75, 68, 60, 52, 45)
TC_KEYS = ('timecode', 'time_code')
RULE = f'thumb{THUMB_WIDTH}-preview-div{PREVIEW_DIVISOR}-strip{STRIP_HEIGHT}-v1'


class PreviewError(Exception):
    """Carries a fixed, path-free reason for the page."""


def _tool(name: str) -> str:
    found = shutil.which(name)
    if not found:
        raise PreviewError(f'{name} tool unavailable')
    return found


def _probe(path: str) -> dict:
    try:
        out = subprocess.run([_tool('ffprobe'), '-v', 'error', '-print_format', 'json', '-show_format', '-show_streams', path],
                             stdin=subprocess.DEVNULL, capture_output=True, timeout=PROBE_TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired:
        raise PreviewError('media probe timed out')
    if out.returncode != 0:
        raise PreviewError('media could not be probed')
    try:
        data = json.loads(out.stdout.decode('utf-8', 'replace'))
    except ValueError:
        raise PreviewError('media could not be probed')
    streams = data.get('streams') or []
    video = next((s for s in streams if s.get('codec_type') == 'video'), None)
    if video is None or not video.get('width') or not video.get('height'):
        raise PreviewError('no video stream')
    fps = None
    for key in ('avg_frame_rate', 'r_frame_rate'):
        text = video.get(key)
        if not text:
            continue
        try:
            rate = Fraction(text)
        except (ValueError, ZeroDivisionError):
            continue
        if rate > 0:
            fps = rate
            break
    if fps is None:
        raise PreviewError('frame rate unavailable')
    timecode = None
    for tags in [(data.get('format') or {}).get('tags') or {}] + [s.get('tags') or {} for s in streams]:
        for key, value in tags.items():
            if key.lower() in TC_KEYS and value and timecode is None:
                timecode = str(value)
    return {'width': int(video['width']), 'height': int(video['height']), 'fps': fps, 'timecode': timecode}


def _decode_rgb(path: str, width: int, height: int, lut: str | None = None) -> 'Image.Image':
    argv = [_tool('ffmpeg'), '-nostdin', '-v', 'error', '-i', path, '-map', '0:v:0', '-frames:v', '1', '-an', '-sn', '-dn',
            '-vf', f'scale={width}:{height}' + (f",{_lut_chain(lut)}" if lut else ''), '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1']
    try:
        out = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=DECODE_TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired:
        raise PreviewError('first frame decode timed out')
    if out.returncode != 0 or len(out.stdout) != width * height * 3:
        raise PreviewError('first frame could not be decoded')
    return Image.frombytes('RGB', (width, height), out.stdout)


def _lut_chain(lut: str) -> str:
    try:
        return ffmpeg_filter(lut)
    except Exception:   # StageError / unreadable file: a fixed reason, never the path
        raise PreviewError('LUT could not be applied')


def _apply_lut(img: 'Image.Image', lut: str) -> 'Image.Image':
    argv = [_tool('ffmpeg'), '-nostdin', '-v', 'error', '-f', 'rawvideo', '-pixel_format', 'rgb24', '-video_size', f'{img.width}x{img.height}',
            '-i', 'pipe:0', '-vf', _lut_chain(lut), '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1']
    try:
        out = subprocess.run(argv, input=img.convert('RGB').tobytes(), capture_output=True, timeout=DECODE_TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired:
        raise PreviewError('first frame decode timed out')
    if out.returncode != 0 or len(out.stdout) != img.width * img.height * 3:
        raise PreviewError('LUT could not be applied')
    return Image.frombytes('RGB', img.size, out.stdout)


def _compute_resolve(kind: str, path: str, show_name: bool, show_tc: bool, lut: str | None, style: str = '',
                     show_frame: bool = True, show_rate: bool = True, show_res: bool = False, custom_text: str = '') -> dict:
    """Camera files ffmpeg cannot read (RED R3D): Resolve decodes the first frame (read-only ExportFrame)."""
    try:
        if kind == 'thumb':
            img, info = resolve_decode.preview_image(path, width=THUMB_WIDTH, fmt='jpg')
            return {'uri': _data_uri(_jpeg(img, THUMB_MAX_BYTES)), 'width': img.width, 'height': img.height,
                    'source_width': info['width'], 'source_height': info['height']}
        img, info = resolve_decode.preview_image(path, divisor=PREVIEW_DIVISOR)
    except resolve_decode.DecodeError as exc:
        raise PreviewError(str(exc))
    timecode = info['timecode']
    if show_tc and not timecode:
        raise PreviewError('source timecode unavailable')
    if lut:
        img = _apply_lut(img, lut)
    any_burn = show_name or show_tc or (bool(style) and style != 'classic' and (show_frame or show_rate or show_res or bool(custom_text) or (isinstance(style, dict) and any(i.get('field') == 'custom' and i.get('text') for i in style.get('items', [])))))
    if any_burn:
        img = _burn(img, Path(path).name, timecode, info['fps'], show_name, show_tc, bool(info['drop_frame']), style, (info['width'], info['height']),
                    show_frame=show_frame, show_rate=show_rate, show_res=show_res, custom_text=custom_text)
    return {'uri': _data_uri(_jpeg(img, PREVIEW_MAX_BYTES)), 'width': img.width, 'height': img.height,
            'source_width': info['width'], 'source_height': info['height'], 'fps': str(info['fps']), 'timecode': timecode or '',
            'drop_frame': bool(info['drop_frame']), 'burn_name': bool(show_name), 'burn_tc': bool(show_tc), 'lut_applied': bool(lut),
            'decoded_by': 'resolve', 'notes': img.info.get('burnin_notes', [])}


def _burn(img: 'Image.Image', name: str, timecode: str | None, fps: Fraction, show_name: bool, show_tc: bool, drop: bool, style: str = '', source_size=None,
          show_frame: bool = True, show_rate: bool = True, show_res: bool = False, custom_text: str = '') -> 'Image.Image':
    width, height = img.size
    base = img.convert('RGBA')
    try:
        overlay = build_overlay(style or None, width=width, height=height, filename=name, tc=timecode or '00:00:00:00', fps=str(fps),
                                drop=drop, show_name=show_name, show_tc=show_tc, show_frame=show_frame, show_rate=show_rate,
                                show_res=show_res, custom_text=custom_text, source_size=source_size)
        overlay.paste_onto(base, 0)
    except Exception:
        raise PreviewError('burn-in text cannot be rendered safely')
    result = base.convert('RGB')
    result.info['burnin_notes'] = list(overlay.notes)
    return result


def _jpeg(img: 'Image.Image', limit: int) -> bytes:
    for quality in JPEG_QUALITIES:
        buf = io.BytesIO()
        img.save(buf, format='JPEG', quality=quality)
        data = buf.getvalue()
        if len(data) <= limit:
            return data
    raise PreviewError('image too large to send')


def _data_uri(data: bytes) -> str:
    return 'data:image/jpeg;base64,' + base64.b64encode(data).decode('ascii')


def compute(kind: str, path: str, show_name: bool, show_tc: bool, lut: str | None = None, style: str = '',
            show_frame: bool = True, show_rate: bool = True, show_res: bool = False, custom_text: str = '') -> dict:
    """Blocking work for one slot. Raises PreviewError with a fixed reason. Never called on the poll thread."""
    if Image is None:
        raise PreviewError('image library unavailable')
    try:
        os.stat(path)
    except OSError:
        raise PreviewError('media offline or missing')
    if not os.access(path, os.R_OK):
        raise PreviewError('source not readable')
    if resolve_decode.is_resolve_only(path):
        return _compute_resolve(kind, path, show_name, show_tc, lut, style, show_frame, show_rate, show_res, custom_text)
    info = _probe(path)
    width, height, fps = info['width'], info['height'], info['fps']
    if width * height > MAX_FRAME_PIXELS:
        raise PreviewError('frame too large for preview')
    timecode = info['timecode']
    drop = bool(timecode and ';' in timecode)
    if kind == 'thumb':
        tw = max(2, (min(THUMB_WIDTH, width) // 2) * 2)
        th = max(2, (round(height * tw / width) // 2) * 2)
        img = _decode_rgb(path, tw, th)
        return {'uri': _data_uri(_jpeg(img, THUMB_MAX_BYTES)), 'width': tw, 'height': th,
                'source_width': width, 'source_height': height}
    # preview: encoder geometry and burn-in
    if show_tc and not timecode:
        raise PreviewError('source timecode unavailable')
    pw = max(2, (width // PREVIEW_DIVISOR // 2) * 2)
    ph = max(2, (height // PREVIEW_DIVISOR // 2) * 2)
    img = _decode_rgb(path, pw, ph, lut)
    any_burn = show_name or show_tc or (bool(style) and style != 'classic' and (show_frame or show_rate or show_res or bool(custom_text) or (isinstance(style, dict) and any(i.get('field') == 'custom' and i.get('text') for i in style.get('items', [])))))
    if any_burn:
        img = _burn(img, Path(path).name, timecode, fps, show_name, show_tc, drop, style, (width, height),
                    show_frame=show_frame, show_rate=show_rate, show_res=show_res, custom_text=custom_text)
    return {'uri': _data_uri(_jpeg(img, PREVIEW_MAX_BYTES)), 'width': pw, 'height': ph,
            'source_width': width, 'source_height': height, 'fps': str(fps), 'timecode': timecode or '',
            'drop_frame': drop, 'burn_name': bool(show_name), 'burn_tc': bool(show_tc), 'lut_applied': bool(lut), 'notes': img.info.get('burnin_notes', [])}


def _key(kind: str, real: str, st: os.stat_result, show_name: bool, show_tc: bool, lut_key: str = '', style: str = '',
         show_frame: bool = True, show_rate: bool = True, show_res: bool = False, custom_text: str = '') -> str:
    extra = [bool(show_frame), bool(show_rate), bool(show_res), custom_text or ''] if (style and style != 'classic') else []
    raw = json.dumps([kind, real, st.st_mtime_ns, st.st_size, bool(show_name), bool(show_tc), RULE] + ([f'lut:{lut_key}'] if lut_key else []) + ([f'style:{style}', *extra] if style and style != 'classic' else []), separators=(',', ':'))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def slot_id(kind: str, path: str, show_name: bool = False, show_tc: bool = False, lut_key: str = '', style: str = '',
            show_frame: bool = True, show_rate: bool = True, show_res: bool = False, custom_text: str = '') -> str:
    extra = [bool(show_frame), bool(show_rate), bool(show_res), custom_text or ''] if (style and style != 'classic') else []
    raw = json.dumps([kind, path, bool(show_name), bool(show_tc)] + ([f'lut:{lut_key}'] if lut_key else []) + ([f'style:{style}', *extra] if style and style != 'classic' else []), separators=(',', ':'))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:32]


class PreviewService:
    def __init__(self, cache_limit: int = CACHE_LIMIT):
        self._cond = threading.Condition()
        self._queue: collections.deque = collections.deque()
        self._queued: set = set()
        self._wanted: set = set()
        self._results: dict = {}
        self._cache: collections.OrderedDict = collections.OrderedDict()
        self._cache_limit = cache_limit
        self.stats = {'computed': 0, 'cache_hits': 0, 'failed': 0, 'slow_ms_max': 0}  # leak-ok: four fixed counters, updated in place
        self._thread = threading.Thread(target=self._loop, name='proxy-preview', daemon=True)
        self._thread.start()

    # ---- non-blocking API used by state polls -------------------------------------------------
    def want(self, specs: list) -> None:
        """specs: dicts with slot, kind, path, show_name, show_tc, priority. Replaces the wanted set; never touches the disk."""
        with self._cond:
            self._wanted = {s['slot'] for s in specs}
            for s in specs:
                slot = s['slot']
                if slot in self._queued:
                    continue
                if slot in self._results and self._results[slot]['status'] != 'pending':
                    continue
                self._results.setdefault(slot, {'status': 'pending'})
                self._queued.add(slot)
                if s.get('priority'):
                    self._queue.appendleft(dict(s))
                else:
                    self._queue.append(dict(s))
            self._cond.notify_all()

    RESULT_LIMIT = 400   # finished pictures kept (thumbnails and previews are data URIs of 60-260 KB each)

    def _prune_results(self) -> None:
        """Called with the lock held: drop the oldest finished results that are no longer wanted, so a long session cannot grow without limit."""
        if len(self._results) <= self.RESULT_LIMIT:
            return
        for slot in list(self._results):
            if len(self._results) <= self.RESULT_LIMIT:
                break
            if slot not in self._wanted and slot not in self._queued:
                del self._results[slot]

    def entry(self, slot: str | None) -> dict:
        with self._cond:
            if slot is None:
                return {'status': 'unavailable', 'reason': 'no clip inspected'}
            return dict(self._results.get(slot, {'status': 'pending'}))

    def snapshot_stats(self) -> dict:
        with self._cond:
            return dict(self.stats)

    # ---- worker -------------------------------------------------------------------------------
    def run_now(self, kind: str, path: str, show_name: bool = False, show_tc: bool = False, lut: str | None = None, lut_key: str = '', style: str = '',
                show_frame: bool = True, show_rate: bool = True, show_res: bool = False, custom_text: str = '') -> dict:
        """Synchronous path for tests and proofs only; same cache and same code as the worker."""
        return self._run({'kind': kind, 'path': path, 'show_name': show_name, 'show_tc': show_tc, 'lut': lut, 'lut_key': lut_key, 'style': style,
                          'show_frame': show_frame, 'show_rate': show_rate, 'show_res': show_res, 'custom_text': custom_text})

    def _run(self, job: dict) -> dict:
        t0 = time.monotonic()
        try:
            st = os.stat(job['path'])
            # The path as given, not realpath: the burn-in shows the name it carries, so two names must not share a key.
            key = _key(job['kind'], os.path.abspath(job['path']), st, job['show_name'], job['show_tc'], job.get('lut_key', ''), job.get('style', ''),
                       job.get('show_frame', True), job.get('show_rate', True), job.get('show_res', False), job.get('custom_text', ''))
        except OSError:
            return {'status': 'unavailable', 'reason': 'media offline or missing'}
        with self._cond:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                self.stats['cache_hits'] += 1
                return dict(cached, from_cache=True)
        try:
            entry = dict(compute(job['kind'], job['path'], job['show_name'], job['show_tc'], job.get('lut'), job.get('style', ''),
                                 job.get('show_frame', True), job.get('show_rate', True), job.get('show_res', False), job.get('custom_text', '')), status='ready')
            entry['ver'] = hashlib.sha256(key.encode('utf-8')).hexdigest()[:16]
        except PreviewError as exc:
            entry = {'status': 'unavailable', 'reason': str(exc)}
        except Exception:  # never leak exception text (it may contain paths)
            entry = {'status': 'unavailable', 'reason': 'preview failed'}
        ms = int((time.monotonic() - t0) * 1000)
        entry['ms'] = ms
        with self._cond:
            self._cache[key] = dict(entry)
            self._cache.move_to_end(key)
            while len(self._cache) > self._cache_limit:
                self._cache.popitem(last=False)
            self.stats['computed'] += 1
            self.stats['slow_ms_max'] = max(self.stats['slow_ms_max'], ms)
            if entry['status'] != 'ready':
                self.stats['failed'] += 1
        return entry

    def _loop(self) -> None:
        while True:
            with self._cond:
                while not self._queue:
                    self._cond.wait()
                job = self._queue.popleft()
                slot = job['slot']
                if slot not in self._wanted:
                    # Selection moved on: drop the job; a later want() re-queues it.
                    self._queued.discard(slot)
                    self._results[slot] = {'status': 'pending'}
                    continue
            entry = self._run(job)
            with self._cond:
                self._queued.discard(slot)
                self._results[slot] = entry
                self._prune_results()
