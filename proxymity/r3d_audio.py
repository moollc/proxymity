"""Read the audio of a RED R3D clip straight from its files (read-only, no Resolve, no SDK).

What an R3D file is (checked on KOMODO 6K clips; verified against frame counts, durations and Resolve's own clip properties):
  * a header chunk `RED2` at offset 0, then a list of chunks, each: u32 big-endian size, 4-byte tag, payload, padded to 4096.
  * `RDI\\x01` chunks are video frames; `RDA\\x01` chunks are audio blocks: a 128-byte header, then 24000 samples per channel
    (0.5 s at 48 kHz) as little-endian 32-bit words whose low 24 bits are the signed sample. Channels are interleaved.
    Header fields (big-endian u32): +88 sample rate, +92 sample width byte (0x18 = 24 bit) in the top byte, +96 word count.
  * a long clip is split into `<name>_001.R3D`, `_002.R3D`, ... which continue one another; the audio runs on across them.
We only read chunk headers (a seek per chunk) and the audio payloads, so a clip of several GB costs a few tens of MB of I/O.
Anything unexpected raises R3DAudioError with a fixed, path-free reason: the caller must fail the clip rather than ship silence.
"""
from __future__ import annotations

import os
import re
import struct
import threading
from pathlib import Path
from typing import Callable

AUDIO_TAG = b'RDA\x01'
VIDEO_TAG = b'RDI\x01'
ALIGN = 4096
HEADER_BYTES = 128
RATE_OFF, WIDTH_OFF, WORDS_OFF = 88, 92, 96
_probe_cache: dict = {}
_probe_lock = threading.Lock()


class R3DAudioError(Exception):
    """Carries a fixed, path-free reason."""


def segment_files(path: str | os.PathLike) -> list[Path]:
    """`X_001.R3D`, `X_002.R3D`, ... that exist consecutively from 001 (just the file itself if it has no _NNN suffix)."""
    p = Path(path)
    m = re.match(r'^(.*)_(\d{3})$', p.stem)
    if not m:
        return [p] if p.is_file() else []
    out, n = [], 1
    while True:
        seg = p.with_name(f'{m.group(1)}_{n:03d}{p.suffix}')
        if not seg.is_file():
            break
        out.append(seg)
        n += 1
    return out


def _chunks(fh, size: int, want: bytes | None = None):
    """Yield (offset, chunk_size, tag) for each chunk after the header; stepping by size, rescanning by 4096 over zero padding."""
    pos = ALIGN
    while pos + 8 <= size:
        fh.seek(pos)
        head = fh.read(8)
        if len(head) < 8:
            return
        sz, tag = struct.unpack('>I4s', head)
        if tag in (AUDIO_TAG, VIDEO_TAG) and 8 <= sz <= size - pos:
            if want is None or tag == want:
                yield pos, sz, tag
            pos = (pos + sz + ALIGN - 1) // ALIGN * ALIGN
        else:
            pos += ALIGN   # padding or an unknown chunk: look at the next aligned slot


def _audio_header(fh, pos: int, sz: int) -> tuple[int, int, int, int]:
    """(data_offset, words, rate, bits) of the audio block at pos."""
    fh.seek(pos)
    head = fh.read(HEADER_BYTES)
    if len(head) < HEADER_BYTES:
        raise R3DAudioError('audio block is cut short')
    rate = struct.unpack('>I', head[RATE_OFF:RATE_OFF + 4])[0]
    bits = head[WIDTH_OFF]
    words = struct.unpack('>I', head[WORDS_OFF:WORDS_OFF + 4])[0]
    if bits != 24 or rate not in (44100, 48000, 96000) or words <= 0 or words * 4 + HEADER_BYTES > sz:
        raise R3DAudioError('audio block layout is not the one this reader knows')
    return pos + sz - words * 4, words, rate, bits


def probe(path: str, max_chunks: int = 80) -> dict:
    """Cheap check (first audio block of the first file only). Returns {'ok': bool, 'rate': int, 'segments': n, 'reason': str|None}."""
    try:
        st = os.stat(path)
    except OSError:
        return {'ok': False, 'rate': 0, 'segments': 0, 'reason': 'media offline or missing'}
    key = (os.path.abspath(path), st.st_mtime_ns, st.st_size)
    with _probe_lock:
        hit = _probe_cache.get(key)
    if hit is not None:
        return hit
    res = {'ok': False, 'rate': 0, 'segments': 0, 'channels': 0, 'reason': 'no audio block found in the R3D file'}
    try:
        segs = segment_files(path)
        res['segments'] = len(segs)
        if segs:
            with segs[0].open('rb') as fh:
                size = fh.seek(0, 2)
                head = None
                fh.seek(0)
                head = fh.read(8)
                if len(head) == 8 and head[4:8] == b'RED2':
                    for i, (pos, sz, tag) in enumerate(_chunks(fh, size, AUDIO_TAG)):
                        _off, words, rate, _bits = _audio_header(fh, pos, sz)
                        # a block holds half a second of every channel, so the channel count is exact
                        per_channel = rate // 2
                        chans = words // per_channel if per_channel and words % per_channel == 0 else 0
                        res.update(ok=True, rate=rate, channels=chans if 1 <= chans <= 64 else 0, reason=None)
                        break
                else:
                    res['reason'] = 'not an R3D file'
    except R3DAudioError as exc:
        res['reason'] = str(exc)
    except OSError:
        res['reason'] = 'R3D file could not be read'
    with _probe_lock:
        if len(_probe_cache) > 128:
            _probe_cache.clear()
        _probe_cache[key] = res
    return res


def extract(path: str, channels: int, out_raw: str | os.PathLike, *, expect_seconds: float | None = None,
            cancel: Callable[[], None] | None = None) -> dict:
    """Write every audio sample of the clip as raw interleaved signed 24-bit little-endian (`-f s24le -ac channels -ar rate`).
    Returns {'rate','samples' (per channel),'seconds','blocks','segments'}. `expect_seconds` (the video length) must agree to
    within one block, which also proves the channel count is right."""
    if channels <= 0:
        raise R3DAudioError('clip has no audio channels')
    import numpy as np
    segs = segment_files(path)
    if not segs:
        raise R3DAudioError('R3D file could not be read')
    rate, blocks, total_words = None, 0, 0
    out_raw = Path(out_raw)
    tmp = out_raw.with_name(out_raw.name + '.part')
    try:
        with tmp.open('wb') as out:
            for seg in segs:
                with seg.open('rb') as fh:
                    size = fh.seek(0, 2)
                    fh.seek(0)
                    if fh.read(8)[4:8] != b'RED2':
                        raise R3DAudioError('not an R3D file')
                    for pos, sz, _tag in _chunks(fh, size, AUDIO_TAG):
                        if cancel:
                            cancel()
                        off, words, r, _bits = _audio_header(fh, pos, sz)
                        if rate is None:
                            rate = r
                        elif r != rate:
                            raise R3DAudioError('audio sample rate changes inside the clip')
                        if words % channels:
                            raise R3DAudioError('audio block does not divide into the clip channel count')
                        fh.seek(off)
                        data = fh.read(words * 4)
                        if len(data) != words * 4:
                            raise R3DAudioError('audio block is cut short')
                        out.write(np.frombuffer(data, dtype=np.uint8).reshape(-1, 4)[:, :3].tobytes())
                        blocks += 1
                        total_words += words
            out.flush()
            os.fsync(out.fileno())
        if not blocks or rate is None:
            raise R3DAudioError('no audio block found in the R3D file')
        samples = total_words // channels
        seconds = samples / rate
        if expect_seconds is not None and abs(seconds - expect_seconds) > 0.6:
            raise R3DAudioError('audio length does not match the video length')
        os.replace(tmp, out_raw)
    except BaseException:
        try:
            if tmp.exists():
                tmp.unlink()   # this module's own partial temp file
        except OSError:
            pass
        raise
    return {'rate': rate, 'samples': samples, 'seconds': seconds, 'blocks': blocks, 'segments': len(segs)}


def read_samples(path: str, channels: int, cancel: Callable[[], None] | None = None):
    """The whole clip's audio in memory: an int32 array (samples, channels), values in the signed 24-bit range."""
    import numpy as np
    if channels <= 0:
        raise R3DAudioError('clip has no audio channels')
    parts = []
    for seg in segment_files(path):
        with seg.open('rb') as fh:
            size = fh.seek(0, 2)
            fh.seek(0)
            if fh.read(8)[4:8] != b'RED2':
                raise R3DAudioError('not an R3D file')
            for pos, sz, _tag in _chunks(fh, size, AUDIO_TAG):
                if cancel:
                    cancel()
                off, words, _r, _b = _audio_header(fh, pos, sz)
                if words % channels:
                    raise R3DAudioError('audio block does not divide into the clip channel count')
                fh.seek(off)
                raw = np.frombuffer(fh.read(words * 4), dtype='<i4') & 0xFFFFFF
                parts.append(np.where(raw >= 1 << 23, raw - (1 << 24), raw).astype(np.int32).reshape(-1, channels))
    if not parts:
        raise R3DAudioError('no audio block found in the R3D file')
    return np.concatenate(parts)
