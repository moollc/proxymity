"""Output formats for the production encoder (staged, Run I).

All formats share: QuickTime .mov container, quarter/half/full size rule, burn-in overlay, one mono 16-bit PCM stream per
original embedded channel slot at 48 kHz, and the source timecode. Only H.264 uses a bitrate target; ProRes and DNxHR are
intra-only with a variable bitrate, so the page must show the bitrate fields as 'not used' for them (state flag has_bitrate).

Choices (read by Resolve / QuickTime, checked by ffprobe in proofs):
- H.264 All-I: unchanged from the current behaviour (libx264 high, yuv420p, GOP 1, no B-frames, bitrate from settings).
- ProRes 422 Proxy / LT: 10-bit 4:2:2 (yuv422p10le), intra-only by design. Two encoders (setting "ProRes encoder"):
    ffmpeg (DEFAULT, unchanged): prores_ks profiles 0 and 1, vendor apl0 so QuickTime treats the file as Apple ProRes.
    apple: prores_videotoolbox profiles 0 and 1 (Apple's own encoder, part of macOS). It takes no -vendor. It is offered only when
           ffmpeg lists it AND a one-frame test encode with the real arguments succeeds (apple_prores_probe); otherwise a saved
           'apple' choice runs as 'ffmpeg' and says so (resolve_prores_encoder).
- DNxHR LB: dnxhd with profile dnxhr_lb, 8-bit 4:2:2 (yuv422p). Resolve reads DNxHR LB natively; intra-only by design.
"""
from __future__ import annotations

import os
import subprocess
import threading
from typing import Any, Callable

from .common import StageError

DEFAULT_FORMAT = 'h264_allI'
ORDER = ('h264_allI', 'prores_422_proxy', 'prores_422_lt', 'dnxhr_lb')
FORMATS: dict[str, dict[str, Any]] = {
    'h264_allI': {'label': 'H.264 All-I (.mov)', 'has_bitrate': True, 'codec': 'h264', 'profile': 'High', 'pix_fmt': 'yuv420p'},
    'prores_422_proxy': {'label': 'ProRes 422 Proxy (.mov)', 'has_bitrate': False, 'codec': 'prores', 'profile': 'Proxy',
                         'pix_fmt': 'yuv422p10le', 'prores_profile': '0'},
    'prores_422_lt': {'label': 'ProRes 422 LT (.mov)', 'has_bitrate': False, 'codec': 'prores', 'profile': 'LT',
                      'pix_fmt': 'yuv422p10le', 'prores_profile': '1'},
    'dnxhr_lb': {'label': 'DNxHR LB (.mov)', 'has_bitrate': False, 'codec': 'dnxhd', 'profile': 'DNXHR LB',
                 'pix_fmt': 'yuv422p'},
}

DEFAULT_PRORES_ENCODER = 'ffmpeg'
PRORES_ENCODERS = ('ffmpeg', 'apple')
PRORES_ENCODER_LABELS = {'ffmpeg': 'ffmpeg', 'apple': 'Apple'}
ENCODER_NAMES = {'ffmpeg': 'prores_ks', 'apple': 'prores_videotoolbox'}   # the ffmpeg encoder behind each choice (recorded per proxy for audit)
APPLE_UNAVAILABLE = 'This ffmpeg or Mac has no Apple ProRes encoder'


def validate_format(value: Any) -> str:
    if type(value) is not str or value not in FORMATS:
        raise StageError('Output format must be one of the offered formats')
    return value


def validate_prores_encoder(value: Any) -> str:
    if type(value) is not str or value not in PRORES_ENCODERS:
        raise StageError('ProRes encoder must be ffmpeg or Apple')
    return value


def has_bitrate(fmt: str) -> bool:
    return bool(FORMATS[validate_format(fmt)]['has_bitrate'])


def is_prores(fmt: str) -> bool:
    return FORMATS[validate_format(fmt)]['codec'] == 'prores'


def options() -> list[dict[str, Any]]:
    return [{'id': key, 'label': FORMATS[key]['label'], 'has_bitrate': FORMATS[key]['has_bitrate']} for key in ORDER]


def video_args(fmt: str, video_bitrate_kbps: Any = None, prores_encoder: str = DEFAULT_PRORES_ENCODER) -> list[str]:
    """ffmpeg video-encoder arguments for one format (no filters, no container options).
    prores_encoder only matters for the two ProRes formats; with the default 'ffmpeg' the list is exactly what it always was."""
    fmt = validate_format(fmt)
    spec = FORMATS[fmt]
    if fmt == DEFAULT_FORMAT:
        kbps = int(video_bitrate_kbps or 0)
        if kbps <= 0:
            raise StageError('H.264 needs a positive bitrate')
        return ['-c:v', 'libx264', '-profile:v', 'high', '-pix_fmt', 'yuv420p', '-g', '1', '-bf', '0', '-b:v', f'{kbps}k']
    if spec['codec'] == 'prores':
        if validate_prores_encoder(prores_encoder) == 'apple':
            # No -vendor (private to prores_ks). -allow_sw lets VideoToolbox use its software path on a Mac without the media engine block.
            return ['-c:v', 'prores_videotoolbox', '-profile:v', spec['prores_profile'], '-allow_sw', '1', '-pix_fmt', spec['pix_fmt']]
        return ['-c:v', 'prores_ks', '-profile:v', spec['prores_profile'], '-vendor', 'apl0', '-pix_fmt', spec['pix_fmt']]
    return ['-c:v', 'dnxhd', '-profile:v', 'dnxhr_lb', '-pix_fmt', spec['pix_fmt']]


def encoder_name(fmt: str, prores_encoder: str = DEFAULT_PRORES_ENCODER) -> str:
    """The ffmpeg encoder that makes this format (written into the manifest for every proxy)."""
    fmt = validate_format(fmt)
    codec = FORMATS[fmt]['codec']
    if codec == 'prores':
        return ENCODER_NAMES[validate_prores_encoder(prores_encoder)]
    return 'libx264' if codec == 'h264' else 'dnxhd'


# ---- Apple ProRes availability (probe once, remember for the life of the process = one run in the worker) ----

Runner = Callable[[list], 'tuple[int, str]']
_probe_lock = threading.Lock()
_probe_cache: dict[str, Any] | None = None


def _run(argv: list) -> tuple[int, str]:
    done = subprocess.run(argv, capture_output=True, text=True, timeout=45, stdin=subprocess.DEVNULL)
    return done.returncode, (done.stdout or '') + (done.stderr or '')


def reset_probe_cache() -> None:
    global _probe_cache
    with _probe_lock:
        _probe_cache = None


def apple_prores_probe(runner: Runner | None = None) -> dict[str, Any]:
    """{'available': bool, 'reason': plain words when not available, 'detail': what was seen}.
    Available only if `ffmpeg -encoders` lists prores_videotoolbox AND a one-frame encode with the production arguments succeeds.
    A caller-supplied runner (tests) is never cached; PROXYMITY_APPLE_PRORES=off forces 'not available'."""
    global _probe_cache
    if runner is None and os.environ.get('PROXYMITY_APPLE_PRORES', '').lower() in ('0', 'off', 'false', 'no'):
        return {'available': False, 'reason': APPLE_UNAVAILABLE, 'detail': 'switched off by PROXYMITY_APPLE_PRORES'}
    if runner is None:
        with _probe_lock:
            if _probe_cache is not None:
                return dict(_probe_cache)
    run = runner or _run
    result: dict[str, Any]
    try:
        rc, text = run(['ffmpeg', '-hide_banner', '-encoders'])
        if rc != 0 or 'prores_videotoolbox' not in text:
            result = {'available': False, 'reason': APPLE_UNAVAILABLE, 'detail': 'ffmpeg does not list prores_videotoolbox'}
        else:
            argv = ['ffmpeg', '-nostdin', '-hide_banner', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=black:s=128x72:r=24',
                    '-frames:v', '1', *video_args('prores_422_proxy', None, 'apple'), '-f', 'null', '-']
            rc, text = run(argv)
            result = ({'available': True, 'reason': '', 'detail': 'one-frame test encode passed'} if rc == 0
                      else {'available': False, 'reason': APPLE_UNAVAILABLE, 'detail': 'one-frame test encode failed: ' + text.strip()[-200:]})
    except (OSError, subprocess.SubprocessError) as exc:
        result = {'available': False, 'reason': APPLE_UNAVAILABLE, 'detail': f'probe could not run: {exc}'}
    if runner is None:
        with _probe_lock:
            _probe_cache = dict(result)
    return result


def resolve_prores_encoder(requested: Any, fmt: str, probe: dict[str, Any] | None = None) -> tuple[str, str]:
    """(encoder that will really be used, visible message or ''). 'ffmpeg' is returned without probing anything.
    A saved 'apple' on a Mac without it becomes 'ffmpeg' plus a message; it never fails the run. Non-ProRes formats ignore the setting."""
    asked = validate_prores_encoder(requested)
    if asked == 'ffmpeg' or not is_prores(fmt):
        return 'ffmpeg', ''
    found = probe if probe is not None else apple_prores_probe()
    if found.get('available'):
        return 'apple', ''
    return 'ffmpeg', f"ProRes encoder: Apple was chosen but {APPLE_UNAVAILABLE.lower()}; the ffmpeg encoder was used instead."


def prores_state(settings: dict[str, Any], probe: dict[str, Any] | None = None) -> dict[str, Any]:
    """What the page needs for the 'ProRes encoder' control (state.formats.prores_encoder)."""
    sel = settings.get('prores_encoder', DEFAULT_PRORES_ENCODER)
    sel = sel if sel in PRORES_ENCODERS else DEFAULT_PRORES_ENCODER
    fmt = settings.get('format', DEFAULT_FORMAT)
    used = fmt in FORMATS and is_prores(fmt)
    found = probe if probe is not None else (apple_prores_probe() if (used or sel == 'apple') else {'available': True, 'reason': ''})
    effective = 'apple' if sel == 'apple' and found.get('available') else 'ffmpeg'
    return {'selected': sel, 'effective': effective, 'used': used, 'apple_available': bool(found.get('available')),
            'reason': found.get('reason', ''), 'options': [{'id': k, 'label': PRORES_ENCODER_LABELS[k]} for k in PRORES_ENCODERS]}
