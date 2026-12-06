"""Per-clip support check for the native utility: the encoder accepts only 23.976/24 and 59.94/60 fps clips that carry
source timecode. This module tells the page which clips will be skipped and why, so one unsupported clip does not abort a
whole batch. Read only: ffprobe on the source. Reasons are fixed strings and never contain a path."""
import os
import threading
from collections import deque
from fractions import Fraction

import preview_media
from proxymity import resolve_decode

from proxymity.common import SUPPORTED_RATES, RATES_TEXT

OK_RATES = set(SUPPORTED_RATES)
CACHE_LIMIT = 256


def _fmt(rate: Fraction) -> str:
    return f'{float(rate):.3f}'.rstrip('0').rstrip('.')


def check(path):
    """Blocking. Returns {'status':'ready','ok':bool,'reason':str|None}."""
    if not path:
        return {'status': 'ready', 'ok': False, 'reason': 'no source path'}
    try:
        os.stat(path)
    except OSError:
        return {'status': 'ready', 'ok': False, 'reason': 'media offline or missing'}
    if resolve_decode.is_resolve_only(path):
        return resolve_decode.support(path)   # ffmpeg cannot read these; Resolve decodes them (picture only)
    try:
        info = preview_media._probe(path)
    except preview_media.PreviewError as exc:
        why = str(exc)
        if why == 'media could not be probed':
            why = "Format not readable by this tool (camera-raw formats such as Blackmagic RAW, ARRIRAW, Canon RAW and ProRes RAW are not supported yet); use Resolve's own proxy generation"
        return {'status': 'ready', 'ok': False, 'reason': why}
    except Exception:
        return {'status': 'ready', 'ok': False, 'reason': "Format not readable by this tool (camera-raw formats such as Blackmagic RAW, ARRIRAW, Canon RAW and ProRes RAW are not supported yet); use Resolve's own proxy generation"}
    if info['fps'] not in OK_RATES:
        return {'status': 'ready', 'ok': False,
                'reason': f"frame rate {_fmt(info['fps'])} fps is not supported (supported: {RATES_TEXT})"}
    # No timecode is fine: the proxy counts from 00:00:00:00, as Resolve does for such a clip.
    return {'status': 'ready', 'ok': True, 'reason': None, 'note': None if info.get('timecode') else 'no source timecode: counting from 00:00:00:00'}


class SupportService:
    def __init__(self):
        self._lock = threading.Lock()
        self._cache = {}
        self._queue = deque()
        self._queued = set()
        self._wake = threading.Event()
        threading.Thread(target=self._loop, daemon=True, name='clip-support').start()

    @staticmethod
    def _key(path):
        try:
            st = os.stat(path)
            return (os.path.abspath(path), st.st_mtime_ns, st.st_size)
        except OSError:
            return (os.path.abspath(path), None, None)

    def get(self, path):
        """Never blocks: cached result, or pending (and the check is queued)."""
        if not path:
            return {'status': 'ready', 'ok': False, 'reason': 'no source path'}
        key = self._key(path)
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None:
                return dict(hit)
            if key not in self._queued:
                self._queued.add(key)
                self._queue.append((key, path))
                self._wake.set()
        return {'status': 'pending', 'ok': None, 'reason': None}

    def check_now(self, path):
        key = self._key(path) if path else None
        if key is not None:
            with self._lock:
                hit = self._cache.get(key)
            if hit is not None:
                return dict(hit)
        res = check(path)
        if key is not None:
            self._store(key, res)
        return res

    def _store(self, key, res):
        with self._lock:
            if len(self._cache) >= CACHE_LIMIT:
                self._cache.pop(next(iter(self._cache)))
            self._cache[key] = res
            self._queued.discard(key)

    def _loop(self):
        while True:
            self._wake.wait()
            while True:
                with self._lock:
                    if not self._queue:
                        self._wake.clear()
                        break
                    key, path = self._queue.popleft()
                self._store(key, check(path))
