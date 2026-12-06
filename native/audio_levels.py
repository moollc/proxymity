"""Per-frame audio levels of a clip's source channels, for the live meters under the output channel cards.

One background thread computes, per source channel, the peak level of every video frame (a few KB per clip) and the page indexes
into that table with the playhead, so the meters move while playing, scrubbing, in the Src and the Ren view, and cost nothing
during playback. Reads only; reasons are fixed strings and no path leaves this module.
 * R3D: samples straight from the camera files (proxymity/r3d_audio.py).
 * everything else: ONE ffmpeg decodes all audio streams (merged side by side, the same channel order the encoder uses).
Level = peak, mapped -60 dBFS..0 dBFS to 0..255.
"""
from __future__ import annotations

import collections
import os
import subprocess
import threading
from fractions import Fraction

from proxymity import r3d_audio, resolve_decode
import preview_media

FLOOR_DB = 60.0
DECODE_TIMEOUT_S = 240
CACHE_LIMIT = 6


class LevelError(Exception):
    """Carries a fixed, path-free reason."""


def _quantise(samples, full_scale: float, rate: int, fps: Fraction, frames: int):
    """(samples, channels) ints -> list of per-channel uint8 arrays, one value per video frame."""
    import numpy as np
    n = samples.shape[0]
    edges = (np.arange(frames, dtype=np.float64) * rate / float(fps)).astype(np.int64)
    edges = edges[edges < n]
    if len(edges) == 0:
        raise LevelError('audio is empty')
    peaks = np.maximum.reduceat(np.abs(samples.astype(np.int64)), edges, axis=0).astype(np.float64)
    db = 20.0 * np.log10(np.maximum(peaks, 1.0) / full_scale)
    lvl = np.clip((db + FLOOR_DB) / FLOOR_DB, 0.0, 1.0) * 255.0
    out = np.zeros((frames, samples.shape[1]), dtype=np.uint8)
    out[:len(edges)] = np.rint(lvl).astype(np.uint8)
    return [out[:, c].copy() for c in range(samples.shape[1])]


def _ffmpeg_samples(path: str, out_rate=None, info=None):
    """All audio streams of a file as one int16 array (samples, channels) plus the sample rate."""
    import numpy as np
    probe = subprocess.run([preview_media._tool('ffprobe'), '-v', 'error', '-select_streams', 'a', '-show_entries', 'stream=channels,sample_rate',
                            '-of', 'csv=p=0', path], stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False)
    rows = [r.split(',') for r in probe.stdout.decode().split() if r]
    try:
        streams = [(int(r[1]), int(r[0])) for r in rows]   # ffprobe csv order is sample_rate,channels -> (channels, rate)
    except (ValueError, IndexError):
        raise LevelError('audio could not be read')
    if not streams:
        raise LevelError('this clip has no audio')
    rate = streams[0][1]
    k = len(streams)
    argv = [preview_media._tool('ffmpeg'), '-nostdin', '-v', 'error', '-i', path, '-vn', '-sn', '-dn']
    if k == 1:
        argv += ['-map', '0:a:0']
    else:
        argv += ['-filter_complex', ''.join(f'[0:a:{i}]' for i in range(k)) + f'amerge=inputs={k}[a]', '-map', '[a]']
    if info is not None:
        info['rate'] = rate
    if out_rate:
        rate = out_rate
    argv += ['-ar', str(rate), '-f', 's16le', 'pipe:1']
    out = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=DECODE_TIMEOUT_S, check=False)
    if out.returncode != 0 or not out.stdout:
        raise LevelError('audio could not be decoded')
    total = sum(c for c, _ in streams)
    data = np.frombuffer(out.stdout, dtype='<i2')
    if len(data) % total:
        data = data[:len(data) - len(data) % total]
    return data.reshape(-1, total), rate


class LevelService:
    def __init__(self):
        self._cond = threading.Condition()
        self._queue: collections.deque = collections.deque()
        self._results: collections.OrderedDict = collections.OrderedDict()
        self._queued: set = set()
        threading.Thread(target=self._loop, daemon=True, name='audio-levels').start()

    @staticmethod
    def key(path: str, frames: int, fps: Fraction, channels: int):
        st = os.stat(path)
        return (os.path.abspath(path), st.st_mtime_ns, st.st_size, frames, str(fps), channels)

    def get(self, path: str, frames: int, fps: Fraction, channels: int) -> dict:
        """Never blocks: the result, or pending (and the work is queued)."""
        try:
            key = self.key(path, frames, fps, channels)
        except OSError:
            return {'status': 'unavailable', 'reason': 'media offline or missing'}
        with self._cond:
            hit = self._results.get(key)
            if hit is not None:
                self._results.move_to_end(key)
                return hit
            if key not in self._queued:
                self._queued.add(key)
                self._queue.append((key, path, frames, fps, channels))
                self._cond.notify_all()
        return {'status': 'pending'}

    def _compute(self, path: str, frames: int, fps: Fraction, channels: int) -> dict:
        if resolve_decode.is_resolve_only(path):
            try:
                samples = r3d_audio.read_samples(path, channels)
            except r3d_audio.R3DAudioError as exc:
                raise LevelError(str(exc))
            pr = r3d_audio.probe(path)
            rate, full = pr['rate'] or 48000, float(1 << 23)
        else:
            try:
                samples, rate = _ffmpeg_samples(path)
            except (subprocess.TimeoutExpired, OSError, preview_media.PreviewError):
                raise LevelError('audio could not be read')
            full = 32768.0
        chans = _quantise(samples, full, rate, fps, frames)
        return {'status': 'ready', 'frames': frames, 'channels': chans}

    def _loop(self):
        while True:
            with self._cond:
                while not self._queue:
                    self._cond.wait()
                key, path, frames, fps, channels = self._queue.popleft()
            try:
                res = self._compute(path, frames, fps, channels)
            except LevelError as exc:
                res = {'status': 'unavailable', 'reason': str(exc)}
            except Exception:
                res = {'status': 'unavailable', 'reason': 'audio levels failed'}
            with self._cond:
                self._results[key] = res
                self._results.move_to_end(key)
                while len(self._results) > CACHE_LIMIT:
                    self._results.popitem(last=False)
                self._queued.discard(key)


# ======================================================================================================================
# Sound monitor: what the user HEARS and SEES for each output channel, from the camera files AND linked recordings.
# One decode per file (all its channels, at MON_RATE, mono per channel); everything per output channel is then a cheap slice:
#   * peaks per video frame (the waveform and the meter),
#   * 4-second chunks of 16-bit PCM (the page plays them with Web Audio, so it works in the Source view before any render,
#     and every "Hear" tick really works; the browser's own <video> can only play ONE audio track at a time).
# A linked recording is read exactly as the encoder reads it (Resolve's sync offset): recording time = clip time + offset/rate.
# Read-only. Reasons are fixed strings; no path leaves this module.
# ======================================================================================================================
MON_RATE = 16000
CHUNK_S = 4
CACHE_BYTES = 256 * 1024 * 1024


def _to_mon_int16(x, rate: int, full_scale: float):
    """float-able (samples, channels) at `rate` -> int16 (samples', channels) at MON_RATE (box average)."""
    import numpy as np
    x = np.asarray(x)
    ch = x.shape[1]
    ratio = rate / MON_RATE
    out = None
    for c in range(ch):
        col = x[:, c].astype(np.float32) / np.float32(full_scale)
        if rate == MON_RATE:
            y = col
        elif rate % MON_RATE == 0:
            k = rate // MON_RATE
            m = len(col) // k
            y = col[:m * k].reshape(m, k).mean(axis=1)
        else:
            m = int(len(col) / ratio)
            pos = np.arange(m, dtype=np.float64) * ratio
            y = np.interp(pos, np.arange(len(col), dtype=np.float64), col).astype(np.float32)
        y16 = np.clip(np.rint(y * 32767.0), -32768, 32767).astype(np.int16)
        if out is None:
            out = np.zeros((len(y16), ch), dtype=np.int16)
        out[:, c] = y16[:len(out)]
    return out


def source_table(mapping: dict) -> dict:
    """Global source index (1-based, as Resolve numbers them) -> {'kind':'camera','ch':i} or {'kind':'linked',...}."""
    n = mapping.get('embedded_audio_channels') if isinstance(mapping.get('embedded_audio_channels'), int) else 0
    table = {i: {'kind': 'camera', 'ch': i} for i in range(1, n + 1)}
    linked = mapping.get('linked_audio') if isinstance(mapping.get('linked_audio'), dict) else {}
    nxt = n + 1
    for key in sorted(linked, key=lambda x: int(x) if str(x).isdigit() else 0):
        v = linked[key]
        if not isinstance(v, dict):
            continue
        try:
            chs = max(0, int(v.get('channels') or 0))
        except (TypeError, ValueError):
            chs = 0
        try:
            off = int(v.get('offset') or 0)
        except (TypeError, ValueError):
            off = 0
        for lc in range(1, chs + 1):
            table[nxt] = {'kind': 'linked', 'path': v.get('path') or '', 'ch': lc, 'offset': off}
            nxt += 1
    return table


class MonitorService:
    """Never blocks the caller: get() returns pending (and queues the decode) until the file's audio is ready."""

    def __init__(self):
        self._cond = threading.Condition()
        self._queue: collections.deque = collections.deque()
        self._files: collections.OrderedDict = collections.OrderedDict()   # key -> {'status', 'data'|'reason', 'rate'}
        self._queued: set = set()
        self._peaks: dict = {}
        threading.Thread(target=self._loop, daemon=True, name='audio-monitor').start()

    @staticmethod
    def file_key(kind: str, path: str, channels: int = 0):
        st = os.stat(path)
        return (kind, os.path.abspath(path), st.st_mtime_ns, st.st_size, channels)

    def get(self, kind: str, path: str, channels: int = 0) -> dict:
        try:
            key = self.file_key(kind, path, channels)
        except OSError:
            return {'status': 'unavailable', 'reason': 'recording not found'}
        with self._cond:
            hit = self._files.get(key)
            if hit is not None:
                self._files.move_to_end(key)
                return hit
            if key not in self._queued:
                self._queued.add(key)
                self._queue.append((key, kind, path, channels))
                self._cond.notify_all()
        return {'status': 'pending'}

    def _decode(self, kind: str, path: str, channels: int) -> dict:
        if kind == 'r3d':
            try:
                samples = r3d_audio.read_samples(path, channels)
            except r3d_audio.R3DAudioError as exc:
                raise LevelError(str(exc))
            rate = r3d_audio.probe(path)['rate'] or 48000
            data = _to_mon_int16(samples, rate, float(1 << 23))
        else:
            meta = {}
            try:
                samples, rate = _ffmpeg_samples(path, out_rate=MON_RATE, info=meta)
            except (subprocess.TimeoutExpired, OSError, preview_media.PreviewError):
                raise LevelError('audio could not be read')
            data = samples if rate == MON_RATE else _to_mon_int16(samples, rate, 32768.0)
            rate = meta.get('rate') or 48000
        return {'status': 'ready', 'data': data, 'rate': MON_RATE, 'src_rate': rate}

    def _loop(self):
        while True:
            with self._cond:
                while not self._queue:
                    self._cond.wait()
                key, kind, path, channels = self._queue.popleft()
            try:
                res = self._decode(kind, path, channels)
            except LevelError as exc:
                res = {'status': 'unavailable', 'reason': str(exc)}
            except Exception:
                res = {'status': 'unavailable', 'reason': 'audio could not be read'}
            with self._cond:
                self._files[key] = res
                self._files.move_to_end(key)
                total = lambda: sum(v['data'].nbytes for v in self._files.values() if v.get('data') is not None)
                while len(self._files) > 1 and total() > CACHE_BYTES:
                    self._files.popitem(last=False)
                self._queued.discard(key)

    # ---- slices of a decoded file -------------------------------------------------------------------
    @staticmethod
    def shift_samples(offset_samples: int, file_rate: int) -> int:
        """Recording time = clip time + offset/file_rate, so the file sample for output sample i is i - shift with shift = -offset."""
        return -int(round(offset_samples * MON_RATE / float(file_rate or 48000)))

    @staticmethod
    def out_samples(frames: int, fps: Fraction) -> int:
        return int(-(-frames * MON_RATE * fps.denominator // fps.numerator)) if isinstance(fps, Fraction) else int(frames * MON_RATE / float(fps))

    @staticmethod
    def aligned(data, ch: int, shift: int, total: int, a: int, b: int):
        """int16 array for output samples [a, b) of one source channel, zero where the recording does not cover."""
        import numpy as np
        b = min(b, total)
        out = np.zeros(max(0, b - a), dtype=np.int16)
        if ch < 1 or ch > data.shape[1] or len(out) == 0:
            return out
        lo, hi = a - shift, b - shift
        s0, s1 = max(lo, 0), min(hi, data.shape[0])
        if s1 > s0:
            out[s0 - lo:s1 - lo] = data[s0:s1, ch - 1]
        return out

    def frame_peaks(self, fkey, data, ch: int, shift: int, frames: int, fps: Fraction):
        """uint8 per video frame (dB mapped like the old meters) for one source channel; cached per file version."""
        ck = (fkey, ch, shift, frames, str(fps))
        hit = self._peaks.get(ck)
        if hit is not None:
            return hit
        total = self.out_samples(frames, fps)
        col = self.aligned(data, ch, shift, total, 0, total)
        if len(col) == 0:
            raise LevelError('audio is empty')
        arr = _quantise(col.reshape(-1, 1), 32768.0, MON_RATE, fps, frames)[0]
        if len(self._peaks) > 256:
            self._peaks.clear()
        self._peaks[ck] = arr
        return arr
