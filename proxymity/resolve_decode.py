"""Decode camera files that ffmpeg cannot read (RED R3D) through Resolve itself.

Resolve already plays these files, so we ask it for frames: MediaPoolItem.ExportFrame(frameOffset, options) returns a decoded
still without touching the project (no timeline, no page change, no playhead move, no render queue, no import). The frames go
to ffmpeg, which writes one temporary "decoded" .mov (ProRes 422 HQ, tagged Rec.709 limited) that the normal proxy
pipeline then treats as the source clip, so the burn-in, LUT, format, routing and QA code is shared and unchanged.
AUDIO is not available from Resolve's API, so it is read straight from the R3D files (proxymity/r3d_audio.py: exact samples,
one mono track per camera channel, same layout as an MXF) and muxed into that same temporary file. If the audio cannot be read
the clip fails: it never ships silent.

Known limits (reported to the user, never hidden):
  * ExportFrame caps at the timeline resolution (verified: asking for 3072 or 6144 wide returns 1920x1080), so a decoded
    clip is at most MAX_EXPORT_W wide, whatever the size setting says.
  * The look is what Resolve shows for the clip in the Media Pool (project colour management, no grade, no LUT).
All Resolve calls hold LOCK. Reasons are fixed strings: no path and no tool text leaves this module.
"""
from __future__ import annotations

import base64
import io
import os
import shutil
import subprocess
import sys
import threading
import time
from . import osdeps
from . import r3d_audio
from . import redline_decode
from . import resolve_render
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable

MODULES = osdeps.resolve_modules()   # PROXYMITY_RESOLVE_MODULES / RESOLVE_SCRIPT_API, else the OS default
RESOLVE_ONLY_EXT = {'.r3d'}
MAX_EXPORT_W = 1920
from .common import SUPPORTED_RATES, RATES_TEXT
OK_RATES = SUPPORTED_RATES
AUDIO_NOTE = 'Decoded by Resolve; audio read straight from the R3D file'
NO_AUDIO_NOTE = 'Decoded by Resolve (this clip has no audio)'
WAIT_CAP_S = 6 * 3600       # how long a decode waits for a busy, restarting or crashed Resolve before giving up
WAIT_STEP_S = 5.0
INDEX_TTL_S = 30.0
INDEX_MISS_RETRY_S = 5.0
BAR_MEAN_LIMIT = 10.0          # letterbox bars must be near black, otherwise Resolve is cropping and our crop would be wrong
LOCK = threading.RLock()
_state: dict[str, Any] = {'resolve': None, 'index': None, 'index_all': None, 'index_t': 0.0, 'miss_t': 0.0}


class DecodeError(Exception):
    """Carries a fixed, path-free reason."""


def is_resolve_only(path: str | os.PathLike | None) -> bool:
    return bool(path) and Path(str(path)).suffix.lower() in RESOLVE_ONLY_EXT


def _resolve():
    with LOCK:
        if _state['resolve'] is None:
            if MODULES not in sys.path:
                sys.path.append(MODULES)
            osdeps.prepare_resolve_env()
            try:
                import DaVinciResolveScript as dvr  # type: ignore
                app = dvr.scriptapp('Resolve')
            except Exception:
                app = None
            if app is None:
                raise DecodeError('Resolve is not reachable')
            _state['resolve'] = app
        return _state['resolve']


def _reset() -> None:
    with LOCK:
        _state.update(resolve=None, index=None, index_all=None, index_t=0.0)


def _walk(folder, out: dict, every: dict | None = None) -> None:
    for clip in folder.GetClipList() or []:
        try:
            path = clip.GetClipProperty('File Path')
        except Exception:
            continue
        if path:
            out[os.path.abspath(str(path))] = clip
            if every is not None:
                every.setdefault(os.path.abspath(str(path)), []).append(clip)
    for sub in folder.GetSubFolderList() or []:
        _walk(sub, out, every)


def find_item(path: str):
    """The Media Pool item of the current project whose File Path is `path` (index cached for INDEX_TTL_S)."""
    key = os.path.abspath(str(path))
    with LOCK:
        now = time.monotonic()
        idx = _state['index']
        stale = idx is None or now - _state['index_t'] > INDEX_TTL_S
        if not stale and key in idx:
            return idx[key]
        if not stale and now - _state['miss_t'] < INDEX_MISS_RETRY_S:
            return None
        try:
            project = _resolve().GetProjectManager().GetCurrentProject()
            if not project:
                raise DecodeError('no project is open in Resolve')
            fresh: dict = {}
            fresh_all: dict = {}
            _walk(project.GetMediaPool().GetRootFolder(), fresh, fresh_all)
        except DecodeError:
            raise
        except Exception:
            _reset()
            raise DecodeError('Resolve did not answer')
        _state.update(index=fresh, index_all=fresh_all, index_t=now, miss_t=now)
        return fresh.get(key)


def find_items(path: str) -> list:
    """Every Media Pool item whose File Path is `path` (the same file can be in the pool twice); [] when there is none."""
    first = find_item(path)
    if first is None:
        return []
    with LOCK:
        every = (_state.get('index_all') or {}).get(os.path.abspath(str(path)))
    return list(every) if every else [first]


def _rate(text: Any) -> Fraction | None:
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    for known in OK_RATES:
        if abs(float(known) - value) < 0.005:
            return known
    return Fraction(value).limit_denominator(1000)


def clip_info(item) -> dict[str, Any]:
    """Geometry, rate, frames, start timecode and audio channel count as Resolve reports them."""
    with LOCK:
        try:
            props = item.GetClipProperty() or {}
        except Exception:
            _reset()
            raise DecodeError('Resolve did not answer')
    try:
        width, height = (int(x) for x in str(props.get('Resolution', '')).lower().split('x'))
        frames = int(str(props.get('Frames')).strip())
    except (TypeError, ValueError):
        raise DecodeError('Resolve did not report the clip size or length')
    rate = _rate(props.get('FPS'))
    if rate is None or width <= 0 or height <= 0 or frames <= 0:
        raise DecodeError('Resolve did not report the clip size or length')
    tc = str(props.get('Start TC') or '').strip()
    try:
        channels = int(str(props.get('Audio Ch') or 0))
    except ValueError:
        channels = 0
    # Resolve's "Audio Ch" property is not reliable for RED (A001_A008_1031ZD has 4 channels and Resolve said 1, which made the
    # audio 4x too long and failed the whole batch). The R3D file states its channel count exactly: it wins.
    fpath = str(props.get('File Path') or '')
    if fpath.lower().endswith('.r3d'):
        pr = r3d_audio.probe(fpath)
        if pr.get('ok') and pr.get('channels'):
            channels = int(pr['channels'])
    return {'width': width, 'height': height, 'fps': rate, 'frames': frames, 'timecode': tc or None,
            'drop_frame': ';' in tc, 'audio_channels': max(0, channels)}


def support(path: str) -> dict[str, Any]:
    """Same shape as clip_support.check()."""
    try:
        item = find_item(path)
        if item is None:
            return {'status': 'ready', 'ok': False, 'reason': 'Resolve cannot see this clip in the open project'}
        info = clip_info(item)
    except DecodeError as exc:
        return {'status': 'ready', 'ok': False, 'reason': str(exc)}
    if info['fps'] not in OK_RATES:
        text = f"{float(info['fps']):.3f}".rstrip('0').rstrip('.')
        return {'status': 'ready', 'ok': False, 'reason': f'frame rate {text} fps is not supported (supported: {RATES_TEXT})'}
    if not info['timecode']:
        return {'status': 'ready', 'ok': False, 'reason': 'no source timecode'}
    if info['audio_channels'] <= 0:
        return {'status': 'ready', 'ok': True, 'reason': None, 'note': NO_AUDIO_NOTE}
    pr = r3d_audio.probe(path)
    if not pr['ok']:
        return {'status': 'ready', 'ok': False, 'reason': 'R3D audio could not be read: ' + str(pr['reason'])}
    return {'status': 'ready', 'ok': True, 'reason': None, 'note': AUDIO_NOTE}


def target_size(src_w: int, src_h: int, divisor: int) -> tuple[int, int]:
    """Even output size: the requested fraction of the source, capped at what ExportFrame can deliver."""
    width = max(2, (min(src_w // max(1, divisor), MAX_EXPORT_W) // 2) * 2)
    height = max(2, (round(src_h * width / src_w) // 2) * 2)
    return width, height


def render_size(src_w: int, src_h: int, divisor: int) -> tuple[int, int]:
    """Even output size for the render-queue route: exactly the requested fraction of the camera picture (no timeline-size cap)."""
    width = max(2, (src_w // max(1, divisor) // 2) * 2)
    height = max(2, (round(src_h * width / src_w) // 2) * 2)
    return width, height


def _content_box(img_w: int, img_h: int, src_w: int, src_h: int) -> tuple[int, int, int, int]:
    scale = min(img_w / src_w, img_h / src_h)
    cw, ch = min(img_w, round(src_w * scale)), min(img_h, round(src_h * scale))
    return (img_w - cw) // 2, (img_h - ch) // 2, cw, ch


def grab_frame(item, info: dict[str, Any], offset: int, width: int, height: int, fmt: str = 'png'):
    """One decoded frame as an RGB PIL image of exactly width x height (letterbox bars cropped away).
    fmt 'png' is lossless (proxy decoding); 'jpg' is much cheaper to export and transfer (on-screen previews)."""
    from PIL import Image, ImageStat
    res = None
    for attempt in range(4):   # Resolve can be busy for a moment (loading, saving, being restarted): retry before failing a long decode
        with LOCK:
            try:
                res = item.ExportFrame(int(offset), {'outputType': 'encodedString', 'encodedImageFormat': fmt, 'maxDimension': int(width)})
            except Exception:
                _reset()
                res = None
        if isinstance(res, dict) and res.get('success') and res.get('data'):
            break
        time.sleep(0.5 * (attempt + 1))
    else:
        raise DecodeError('Resolve could not decode this frame' if isinstance(res, dict) else 'Resolve did not answer')
    if not isinstance(res, dict) or not res.get('success') or not res.get('data'):
        raise DecodeError('Resolve could not decode this frame')
    try:
        img = Image.open(io.BytesIO(base64.b64decode(res['data']))).convert('RGB')
    except Exception:
        raise DecodeError('Resolve returned an unreadable frame')
    x0, y0, cw, ch = _content_box(img.width, img.height, info['width'], info['height'])
    if (cw, ch) != img.size:
        bars = []
        gy, gx = max(1, y0 // 3), max(1, x0 // 3)   # keep a guard band next to the picture: resampling blurs the edge
        if y0 > gy:
            bars += [img.crop((0, 0, img.width, y0 - gy)), img.crop((0, y0 + ch + gy, img.width, img.height))]
        if x0 > gx:
            bars += [img.crop((0, 0, x0 - gx, img.height)), img.crop((x0 + cw + gx, 0, img.width, img.height))]
        if any(ImageStat.Stat(b).mean[0] > BAR_MEAN_LIMIT for b in bars if b.width and b.height):
            raise DecodeError('Resolve is cropping this clip instead of fitting it (check the project scaling setting)')
        img = img.crop((x0, y0, x0 + cw, y0 + ch))
    if img.size != (width, height):
        img = img.resize((width, height), Image.LANCZOS)
    return img


def preview_image(path: str, width: int | None = None, divisor: int = 4, fmt: str = 'png'):
    """First frame for the page: returns (image, info). `width` given = thumbnail of that width; else the proxy size."""
    item = find_item(path)
    if item is None:
        raise DecodeError('Resolve cannot see this clip in the open project')
    info = clip_info(item)
    if width is not None:
        w = max(2, (min(width, info['width']) // 2) * 2)
        h = max(2, (round(info['height'] * w / info['width']) // 2) * 2)
    else:
        w, h = target_size(info['width'], info['height'], divisor)
    return grab_frame(item, info, 0, w, h, fmt), info


def _ffprobe_frames(path: Path) -> int:
    out = subprocess.run([shutil.which('ffprobe') or 'ffprobe', '-v', 'error', '-select_streams', 'v:0', '-count_packets',
                          '-show_entries', 'stream=nb_read_packets', '-of', 'csv=p=0', str(path)],
                         stdin=subprocess.DEVNULL, capture_output=True, timeout=120, check=False)
    try:
        return int(out.stdout.decode().split()[0])   # ffprobe prints the count once per matching stream entry
    except (ValueError, IndexError):
        return -1


def _ffprobe_dims(path: Path) -> tuple[int, int] | None:
    out = subprocess.run([shutil.which('ffprobe') or 'ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                          'stream=width,height', '-of', 'csv=p=0:s=x', str(path)], stdin=subprocess.DEVNULL, capture_output=True, timeout=60, check=False)
    try:
        w, h = out.stdout.decode().split()[0].split('x')
        return int(w), int(h)
    except (ValueError, IndexError):
        return None


def _adopt_earlier_decode(clip_dir: Path, stem: str, final: Path, frames: int, width: int, height: int) -> bool:
    """A run that stopped (Resolve hiccup, closed window, a publish problem) leaves its finished decoded files behind. Hard-link the newest
    matching one (same clip, same frame count and size) into this run, so the same RED clip is never decoded twice."""
    try:
        runs = clip_dir.parent.parent.parent    # runs/production/<run>/resolve-decode/<clip> -> runs/production
        if not runs.is_dir():
            return False
        cands = sorted(runs.glob(f'*/resolve-decode/{clip_dir.name}/a2/{stem}.mov'), key=lambda p: p.stat().st_mtime, reverse=True)
        for c in cands:
            if c == final:
                continue
            if _ffprobe_frames(c) == frames and _ffprobe_dims(c) == (width, height):   # a half-written file is named *.decode.partial.mov, never this
                final.parent.mkdir(parents=True, exist_ok=True)
                os.link(c, final)
                return True
    except OSError:
        pass
    return False


def decode_clip(path: str, dest_dir: Path, divisor: int, *, cancel_file: str | None = None,
                progress: Callable[[int, int], None] | None = None,
                status: Callable[[str | None], None] | None = None, method: str = 'frames') -> dict[str, Any]:
    """Write <dest_dir>/<stem>.mov from Resolve frames. Returns the decoded-file record. Raises DecodeError / KeyboardInterrupt."""
    item = find_item(path)
    if item is None:
        raise DecodeError('Resolve cannot see this clip in the open project')
    info = clip_info(item)
    if info['fps'] not in OK_RATES or not info['timecode']:
        raise DecodeError('clip rate or timecode is not supported')
    use_render = method == 'render' and not _state.get('render_off') and info['fps'] in resolve_render.RATE_TEXT
    # REDline (RED's own decoder, installed by the user) is tried first on every route except the explicit Resolve-render opt-in:
    # it never touches Resolve. Any failure falls back to the frame-by-frame route for the rest of the run.
    use_redline = (method in ('frames', 'redline') and not _state.get('redline_off') and Path(path).suffix.lower() == '.r3d'
                   and redline_decode.supports(divisor))
    width, height = (render_size if (use_render or use_redline) else target_size)(info['width'], info['height'], divisor)
    frames, rate = info['frames'], info['fps']
    dest_dir.mkdir(parents=True, exist_ok=True)
    clip_dir = dest_dir
    dest_dir = dest_dir / 'a2'   # layout version: a decoded file from the old silent-audio layout is never reused
    dest_dir.mkdir(parents=True, exist_ok=True)
    final = dest_dir / (Path(path).stem + '.mov')
    if not final.exists():
        _adopt_earlier_decode(clip_dir, Path(path).stem, final, frames, width, height)
    partial = dest_dir / (Path(path).stem + '.decode.partial.mov')
    if final.exists() and _ffprobe_frames(final) == frames:
        return {'path': str(final), 'width': width, 'height': height, 'frames': frames, 'reused': True, **_record(info)}
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        raise DecodeError('ffmpeg tool unavailable')
    seconds = f'{float(Fraction(frames) / rate):.6f}'
    n_aud = info['audio_channels']
    raw = dest_dir / (Path(path).stem + '.audio.s24')
    arate = 48000
    if n_aud:
        try:
            meta = r3d_audio.extract(path, n_aud, raw, expect_seconds=float(Fraction(frames) / rate),
                                     cancel=(lambda: (_ for _ in ()).throw(KeyboardInterrupt('cancel requested')) if cancel_file and Path(cancel_file).exists() else None))
        except r3d_audio.R3DAudioError as exc:
            raise DecodeError('R3D audio could not be read: ' + str(exc))
        arate = meta['rate']
    if use_redline:
        try:
            return _decode_via_redline(info, path, dest_dir, partial, final, width, height, divisor, ffmpeg, seconds, n_aud, raw, arate,
                                       cancel_file=cancel_file, progress=progress, status=status)
        except redline_decode.RedlineError as exc:
            _state['redline_off'] = str(exc)   # not tried again in this run: the frame-by-frame route carries on, slower
            try:
                (dest_dir / 'redline-fallback.log').write_text(f'{time.strftime("%H:%M:%S")} REDline route not used: {exc}\n', encoding='utf-8')
            except OSError:
                pass
            width, height = target_size(info['width'], info['height'], divisor)
    if use_render:
        try:
            return _decode_via_render(item, info, path, dest_dir, partial, final, width, height, ffmpeg, seconds, n_aud, raw, arate,
                                      cancel_file=cancel_file, progress=progress, status=status)
        except resolve_render.RenderError as exc:
            _state['render_off'] = str(exc)   # not tried again in this run: the frame-by-frame route carries on, slower
            try:
                (dest_dir / 'render-fallback.log').write_text(f'{time.strftime("%H:%M:%S")} render route not used: {exc}\n', encoding='utf-8')
            except OSError:
                pass
            width, height = target_size(info['width'], info['height'], divisor)
    argv = [ffmpeg, '-nostdin', '-y', '-hide_banner', '-v', 'error',
            '-f', 'rawvideo', '-pixel_format', 'rgb24', '-video_size', f'{width}x{height}', '-framerate', f'{rate.numerator}/{rate.denominator}', '-i', 'pipe:0']
    graph = ['[0:v]scale=in_range=full:out_range=tv:out_color_matrix=bt709,format=yuv422p10le[v]']
    if n_aud:
        argv += ['-f', 's24le', '-ar', str(arate), '-ac', str(n_aud), '-i', str(raw)]
        graph.append(f'[1:a]asplit={n_aud}' + ''.join(f'[s{k}]' for k in range(n_aud)))
        for k in range(n_aud):   # one mono track per camera channel, trimmed/padded to the picture length
            graph.append(f'[s{k}]pan=mono|c0=c{k},apad=whole_dur={seconds},atrim=duration={seconds},asetpts=PTS-STARTPTS[a{k}]')
    argv += ['-filter_complex', ';'.join(graph), '-map', '[v]'] + [x for k in range(n_aud) for x in ('-map', f'[a{k}]')]
    argv += ['-c:v', 'prores_ks', '-profile:v', '3', '-vendor', 'apl0', '-pix_fmt', 'yuv422p10le',
             '-color_range', 'tv', '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709',
             '-frames:v', str(frames), '-timecode', info['timecode']]
    if n_aud:
        argv += ['-c:a', 'pcm_s24le', '-ar', str(arate)]
    argv += ['-f', 'mov', str(partial)]
    log = (dest_dir / (Path(path).stem + '.decode.log')).open('w', encoding='utf-8')
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log, close_fds=True)
    ok = False
    from . import pace
    gov = pace.Governor(cancel_file, mode='decode', on_change=status)
    try:
        for index in range(frames):
            if cancel_file and Path(cancel_file).exists():
                raise KeyboardInterrupt('cancel requested')
            img, item = _grab_patiently(path, item, info, index, width, height, gov, cancel_file, status)
            try:
                proc.stdin.write(img.tobytes())
            except (BrokenPipeError, OSError):
                raise DecodeError('the picture writer stopped')
            if progress and (index % 8 == 0 or index == frames - 1):
                progress(index + 1, frames)
        proc.stdin.close()
        if proc.wait() != 0:
            raise DecodeError('the picture writer failed')
        ok = True
    finally:
        if not ok and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        log.close()
    if _ffprobe_frames(partial) != frames:
        raise DecodeError('decoded picture file has the wrong frame count')
    os.replace(partial, final)
    return {'path': str(final), 'width': width, 'height': height, 'frames': frames, 'reused': False, **_record(info)}


def _decode_via_render(item, info, path, dest_dir, partial, final, width, height, ffmpeg, seconds, n_aud, raw, arate, *, cancel_file, progress, status):
    """Resolve renders the picture (resolve_render), ffmpeg adds the camera audio (one mono track per channel) and the timecode."""
    frames = info['frames']
    work = dest_dir / f'.render-{os.getpid()}'
    try:
        rendered = resolve_render.render_clip(_resolve(), item, info, width, height, work, Path(path).stem, cancel_file=cancel_file,
                                              progress=progress, status=status)
        if _ffprobe_dims(rendered) != (width, height):
            raise resolve_render.RenderError('Resolve rendered the wrong picture size')
        if _ffprobe_frames(rendered) != frames:
            raise resolve_render.RenderError('Resolve rendered the wrong number of frames')
        return _mux_picture(rendered, info, path, dest_dir, partial, final, width, height, ffmpeg, seconds, n_aud, raw, arate, 'render')
    finally:
        shutil.rmtree(work, ignore_errors=True)   # this module's own temporary folder (the rendered intermediate)


def _mux_picture(rendered, info, path, dest_dir, partial, final, width, height, ffmpeg, seconds, n_aud, raw, arate, method):
    """A picture file made by another engine (Resolve render queue, REDline) + the camera audio (one mono track per channel) + the timecode."""
    frames = info['frames']
    argv = [ffmpeg, '-nostdin', '-y', '-hide_banner', '-v', 'error', '-i', str(rendered)]
    graph = []
    if n_aud:
        argv += ['-f', 's24le', '-ar', str(arate), '-ac', str(n_aud), '-i', str(raw)]
        graph.append(f'[1:a]asplit={n_aud}' + ''.join(f'[s{k}]' for k in range(n_aud)))
        for k in range(n_aud):
            graph.append(f'[s{k}]pan=mono|c0=c{k},apad=whole_dur={seconds},atrim=duration={seconds},asetpts=PTS-STARTPTS[a{k}]')
        argv += ['-filter_complex', ';'.join(graph)]
    argv += ['-map', '0:v:0'] + [x for k in range(n_aud) for x in ('-map', f'[a{k}]')] + ['-c:v', 'copy']
    if n_aud:
        argv += ['-c:a', 'pcm_s24le', '-ar', str(arate)]
    argv += ['-timecode', info['timecode'], '-f', 'mov', str(partial)]
    log = (dest_dir / (Path(path).stem + '.decode.log')).open('w', encoding='utf-8')
    try:
        done = subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=log, close_fds=True)
    finally:
        log.close()
    if done.returncode != 0:
        raise DecodeError('the picture writer failed')
    if _ffprobe_frames(partial) != frames:
        raise DecodeError('decoded picture file has the wrong frame count')
    os.replace(partial, final)
    return {'path': str(final), 'width': width, 'height': height, 'frames': frames, 'reused': False, 'method': method, **_record(info)}


def _decode_via_redline(info, path, dest_dir, partial, final, width, height, divisor, ffmpeg, seconds, n_aud, raw, arate, *, cancel_file, progress, status):
    """REDline decodes the picture (redline_decode), ffmpeg adds the camera audio and the timecode. Wrong size or frame count = RedlineError (fall back)."""
    frames = info['frames']
    work = dest_dir / f'.redline-{os.getpid()}'
    try:
        rendered = redline_decode.render_clip(path, frames, divisor, work, Path(path).stem, cancel_file=cancel_file, progress=progress, status=status,
                                              size=(width, height), natural=(info['width'] // max(1, divisor), info['height'] // max(1, divisor)))
        if _ffprobe_dims(rendered) != (width, height):
            raise redline_decode.RedlineError('REDline made the wrong picture size')
        if _ffprobe_frames(rendered) != frames:
            raise redline_decode.RedlineError('REDline made the wrong number of frames')
        return _mux_picture(rendered, info, path, dest_dir, partial, final, width, height, ffmpeg, seconds, n_aud, raw, arate, 'redline')
    finally:
        shutil.rmtree(work, ignore_errors=True)   # this module's own temporary folder (REDline's intermediate)


def _grab_patiently(path, item, info, index, width, height, gov, cancel_file, status):
    """One frame, however long Resolve takes. Resolve may be busy (transcribing, rendering, loading), restarting, or gone: a long decode
    waits for it (still reading only) instead of failing, and carries on from this same frame. Pause / a rendering Resolve also stop it.
    A frame that Resolve answers for but cannot decode fails after three tries. Returns (image, the possibly refreshed item)."""
    fails, down_since, waiting = 0, None, False
    while True:
        gov.wait_while_paused(cancel_file)
        if cancel_file and Path(cancel_file).exists():
            raise KeyboardInterrupt('cancel requested')
        try:
            img = grab_frame(item, info, index, width, height, 'jpg')   # jpg: about 1.8x faster than png from Resolve, within ~50 dB of it (measured)
        except DecodeError as exc:
            now = time.monotonic()
            down_since = down_since or now
            if now - down_since > WAIT_CAP_S:
                raise DecodeError('Resolve did not come back in time')
            try:
                fresh = find_item(path)
            except DecodeError:
                fresh = None      # Resolve is not reachable (busy, restarting or crashed) or no project is open yet
            if fresh is not None:
                item = fresh
                fails += 1
                if fails >= 3:
                    raise exc     # Resolve answers but cannot decode this frame
            else:
                fails = 0
            if status and not waiting:
                status('waiting for Resolve')
            waiting = True
            end = time.monotonic() + WAIT_STEP_S
            while time.monotonic() < end:
                if cancel_file and Path(cancel_file).exists():
                    raise KeyboardInterrupt('cancel requested')
                time.sleep(0.25)
            continue
        if waiting and status:
            status(None)
        return img, item


def _record(info: dict[str, Any]) -> dict[str, Any]:
    return {'source_width': info['width'], 'source_height': info['height'], 'fps': str(info['fps']),
            'timecode': info['timecode'], 'audio_channels': info['audio_channels'], 'audio': 'read_from_r3d_file',
            'decoder': 'resolve_exportframe'}


def discard_decoded(path: str | None) -> None:
    """Remove this module's own temporary decoded-picture file (and its log) after the proxy is published."""
    if not path:
        return
    p = Path(path)
    for target in (p, p.with_name(p.stem + '.decode.log'), p.with_name(p.stem + '.audio.s24')):
        try:
            if target.is_file() and target.parent.name != '' and 'resolve-decode' in target.parts:
                target.unlink()
        except OSError:
            pass
