"""Hardware decoding (Apple VideoToolbox) for the source picture, with proof before trust.

Why: decoding 4K is by far the biggest cost of making a proxy. The Mac's media engine decodes the same frames, bit for bit, at roughly
twice the speed of the CPU settings Proxymity uses, with almost no CPU and far less power (measured on the user's Sony XAVC-I clips).

How it stays safe:
 * only codecs and picture formats that are known to map onto VideoToolbox's output formats are even tried (VT_FORMATS);
 * the first time a (codec, profile, picture format, size) is seen, six real frames are decoded BOTH ways and their checksums compared;
   hardware is used only when every frame is identical; the verdict (good or bad, with the reason) is remembered on disk;
 * the ffmpeg command is rewritten only when it has exactly the expected shape; otherwise the software path runs untouched;
 * a setting ("Hardware decoding") and the environment variable PROXYMITY_HWDECODE=0 switch it off;
 * the plan and its fingerprint are never changed: like the thread count, this is decided when the job runs.
Stdlib only.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import osdeps

# Source picture format -> (what VideoToolbox hands back, the format the software decoder produces). The pair is converted with format=,
# a lossless repack, so the rest of the filter graph sees exactly what it sees today.
VT_FORMATS = {
    'yuv420p': ('nv12', 'yuv420p'),
    'yuv420p10le': ('p010le', 'yuv420p10le'),
    'yuv422p10le': ('p210le', 'yuv422p10le'),
}
CODECS = {'h264', 'hevc', 'prores'}
CHECK_FRAMES = 6
CHECK_TIMEOUT_S = 90
_VIDEO_CHAIN = '[0:v:0]scale='    # the source video's chain in the planned filter graph (audio chains come first, so it is found, not assumed at the start)

_lock = threading.Lock()
_mem: dict = {}   # bounded: one entry per (codec, profile, picture format, size) the process has seen


def cache_path() -> Path:
    return Path(os.environ.get('PROXYMITY_HWCACHE') or Path(__file__).resolve().parents[1] / 'runs' / 'hwdecode-cache.json')


def enabled_by_environment() -> bool:
    return os.environ.get('PROXYMITY_HWDECODE', '1') not in ('0', 'off', 'false', 'no')


def _ffmpeg_version() -> str:
    try:
        out = subprocess.run(['ffmpeg', '-version'], capture_output=True, text=True, timeout=10).stdout.splitlines()[0]
        return out[:60]
    except (OSError, subprocess.TimeoutExpired, IndexError):
        return 'unknown'


def _load() -> dict:
    try:
        d = json.loads(cache_path().read_text(encoding='utf-8'))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(d: dict) -> None:
    try:
        p = cache_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix('.tmp')
        tmp.write_text(json.dumps(d, indent=1, sort_keys=True), encoding='utf-8')
        os.replace(tmp, p)
    except OSError:
        pass


def _md5s(args: list, timeout: int) -> list:
    """Frame checksums printed by ffmpeg's framemd5 muxer ([] when ffmpeg failed)."""
    try:
        out = subprocess.run(args, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if out.returncode != 0:
        return []
    return [ln.rsplit(',', 1)[-1].strip() for ln in out.stdout.splitlines() if ln and not ln.startswith('#')]


def self_check(path: str, pix_fmt: str, seek_seconds: float, runner=_md5s) -> dict:
    """Decode CHECK_FRAMES real frames with the CPU and with VideoToolbox and compare every checksum. {'ok': bool, 'why': str}."""
    vt, sw = VT_FORMATS[pix_fmt]
    common = [*osdeps.nice_prefix(10), 'ffmpeg', '-nostdin', '-v', 'error']
    ss = [] if seek_seconds <= 0 else ['-ss', f'{seek_seconds:.3f}']
    tail = ['-map', '0:v:0', '-frames:v', str(CHECK_FRAMES), '-an']
    soft = runner(common + ['-threads', '2', *ss, '-i', path, *tail, '-vf', f'format={sw}', '-f', 'framemd5', '-'], CHECK_TIMEOUT_S)
    if len(soft) < 1:
        return {'ok': False, 'why': 'the CPU decode of the check frames failed'}
    hard = runner(common + ['-hwaccel', 'videotoolbox', '-hwaccel_output_format', 'videotoolbox_vld', *ss, '-i', path, *tail,
                            '-vf', f'hwdownload,format={vt},format={sw}', '-f', 'framemd5', '-'], CHECK_TIMEOUT_S)
    if not hard:
        return {'ok': False, 'why': 'the hardware decoder did not accept this footage'}
    if hard != soft:
        return {'ok': False, 'why': 'hardware frames differ from the CPU decoder'}
    return {'ok': True, 'why': f'{len(soft)} frames identical to the CPU decoder'}


def _software(why: str) -> dict:
    return {'use': False, 'mode': 'software', 'why': why}


def support() -> dict:
    """Can this computer decode the source picture in hardware at all? {'available': bool, 'why': str}. Apple VideoToolbox only, so far:
    Windows (D3D11VA, NVDEC, QSV) is not built. The page reads this flag to disable its control and say why (WINDOWS-AUDIT 2). Each job still
    proves the hardware frames before it uses them (plan)."""
    if sys.platform == 'darwin':
        return {'available': True, 'why': ''}
    return {'available': False, 'why': 'Not on Windows yet'}


def plan(job: dict, runner=_md5s) -> dict:
    """What to do for this job: {'use': bool, 'mode': 'videotoolbox'|'software', 'why': str, 'vt': fmt, 'sw': fmt}. Never raises."""
    try:
        if sys.platform != 'darwin':
            return _software('not a Mac')
        if not enabled_by_environment():
            return _software('switched off')
        clip = job['spec']['clip']
        video = next((s for s in clip.get('streams', []) if s.get('codec_type') == 'video'), None)
        if not video:
            return _software('no video stream found')
        codec, pix_fmt = video.get('codec_name'), video.get('pix_fmt')
        if codec not in CODECS:
            return _software(f'{codec} is not decoded by the hardware')
        if pix_fmt not in VT_FORMATS:
            return _software(f'picture format {pix_fmt} is not supported by the hardware path')
        key = '|'.join(str(x) for x in (codec, video.get('profile'), pix_fmt, video.get('width'), video.get('height'), _ffmpeg_version()))
        with _lock:
            verdict = _mem.get(key)
            if verdict is None:
                verdict = _load().get(key)
            if verdict is None:
                dur = float((clip.get('video') or {}).get('duration_seconds') or 0)
                verdict = self_check(clip['path'], pix_fmt, min(30.0, dur * 0.1), runner)
                verdict['checked'] = time.strftime('%Y-%m-%d %H:%M:%S')
                disk = _load()
                if len(disk) > 200:
                    disk = {}
                disk[key] = verdict
                _save(disk)
            _mem[key] = verdict
            if len(_mem) > 100:
                _mem.clear()
        if not verdict.get('ok'):
            return _software('self-check: ' + str(verdict.get('why')))
        vt, sw = VT_FORMATS[pix_fmt]
        return {'use': True, 'mode': 'videotoolbox', 'why': str(verdict.get('why')), 'vt': vt, 'sw': sw}
    except Exception as exc:   # a speed-up must never be able to stop a run
        return _software(f'not used ({type(exc).__name__})')


def apply(argv: list, p: dict) -> list:
    """The planned command with hardware decoding for the SOURCE video only, or the command unchanged when its shape is not exactly as expected."""
    if not p.get('use'):
        return list(argv)
    try:
        first = argv.index('-i')
        gi = argv.index('-filter_complex')
        graph = argv[gi + 1]
    except (ValueError, IndexError):
        return list(argv)
    if graph.count(_VIDEO_CHAIN) != 1 or graph.count('[0:v:0]') != 1 or re.search(r'-hwaccel', ' '.join(str(a) for a in argv)):
        return list(argv)
    out = list(argv)
    out[gi + 1] = graph.replace(_VIDEO_CHAIN, f"[0:v:0]hwdownload,format={p['vt']},format={p['sw']},scale=", 1)
    out[first:first] = ['-hwaccel', 'videotoolbox', '-hwaccel_output_format', 'videotoolbox_vld']
    return out
