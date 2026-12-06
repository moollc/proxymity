"""Scrub and play the SELECTED SOURCE clip before any render (the design's transport bar).

The page asks for one frame number of the inspected clip and gets back one JPEG data URI of the output look (proxy
geometry, burn-in with that frame's timecode, baked LUT). Nothing is rendered or written; sources are only read.
 * ffmpeg-readable clips: ONE streaming ffmpeg reader per clip. Consecutive frame numbers (playback) are read from the running
   pipe, so playback runs at the clip's rate when the machine keeps up; a jump (scrub) restarts the reader at that frame.
 * RED R3D (and anything else only Resolve reads): Resolve's read-only ExportFrame, one call per frame (about 5 per second).
Reasons are fixed strings: no path and no tool text ever leaves this module.
"""
from __future__ import annotations

import collections
import json
import os
import subprocess
import threading
import time
from fractions import Fraction

import preview_media
from preview_media import PreviewError
from proxymity import osdeps, resolve_decode
from proxymity.burnin import _frame_tc
from proxymity.burnin_layout import build_overlay
from proxymity.luts import filter_steps

DISPLAY_W = 960
LO_W = 640               # Resolve exports 640 wide in about 50-70 ms but 720+ in 150 ms: playing and dragging use 640, a still uses full size
READ_TIMEOUT_S = 12
IDLE_CLOSE_S = 6
SKIP_AHEAD = 6          # a jump of up to this many frames is read through instead of restarting ffmpeg
JPEG_LIMIT = 260 * 1024
INFO_CACHE_LIMIT = 64
POSTER_LIMIT = 64        # frame 0 of this many clips is kept apart from the playback cache, so clicking back to a clip is instant
PREFETCH_MAX = 6         # neighbours warmed in the background, never while a job runs or a request was served in the last 0.7 s
FRAME_CACHE_LIMIT = 24   # decoded frames kept (about 1.4 MB each) so stepping around the playhead never restarts a decoder
LEAD_IN = 6              # a restarted reader begins this many frames early and keeps them
LUT_FRAME_LIMIT = 24     # frames kept AFTER a LUT is applied (per LUT), so stepping back and forth never re-applies it
LUT_PIPE_LIMIT = 3       # in-process LUT graphs kept (a LUT is parsed once per graph, not once per frame)


class FrameError(Exception):
    """Carries a fixed, path-free reason."""


def _even(value: float) -> int:
    return max(2, (int(round(value)) // 2) * 2)


class _LutGraph:
    """The LUT as an in-process libavfilter graph (PyAV) for one frame size: push a frame, get that frame back. Same filters and the
    same prepared LUT files as the encoder uses, so the preview matches the proxy. The decoder is independent of the LUT, so
    changing the LUT while playing only re-applies it to the frame being shown, and the LUT is parsed once per graph."""

    def __init__(self, steps: list, w: int, h: int):
        import av
        from fractions import Fraction as F
        self.av, self.w, self.h = av, w, h
        self.graph = av.filter.Graph()
        self.src = self.graph.add_buffer(width=w, height=h, format='rgb24', time_base=F(1, 25))
        node = self.src
        for name, opts, _text in steps:
            nxt = self.graph.add(name, ':'.join(f'{k}={v}' for k, v in opts.items()))
            node.link_to(nxt)
            node = nxt
        sink = self.graph.add('buffersink')
        node.link_to(sink)
        self.graph.configure()
        self.sink = sink
        self.pts = 0
        self.used = time.monotonic()

    def apply(self, rgb):
        import numpy as np
        if rgb.size != (self.w, self.h):
            raise FrameError('LUT could not be applied')
        frame = self.av.VideoFrame.from_ndarray(np.asarray(rgb), format='rgb24')
        frame.pts = self.pts
        self.pts += 1
        self.src.push(frame)
        out = self.sink.pull()
        self.used = time.monotonic()
        return out.to_ndarray(format='rgb24')

    def close(self) -> None:
        self.graph = self.src = self.sink = None


class FrameService:
    def __init__(self):
        self._lock = threading.RLock()
        self._info_lock = threading.Lock()   # the clip-facts cache must stay readable while a decode holds _lock
        self._info: dict = {}
        self._reader: dict | None = None
        self._renderers: dict = {}
        self._frames: collections.OrderedDict = collections.OrderedDict()
        self._lutframes: collections.OrderedDict = collections.OrderedDict()
        self._pipes: collections.OrderedDict = collections.OrderedDict()
        self._posters: collections.OrderedDict = collections.OrderedDict()
        self._pf_cond = threading.Condition()
        self._pf_queue: list = []
        self._pf_enabled = None
        self._last_use = 0.0
        threading.Thread(target=self._idle_loop, daemon=True, name='frame-idle').start()
        threading.Thread(target=self._prefetch_loop, daemon=True, name='frame-prefetch').start()

    # ---- clip facts -----------------------------------------------------------------------------
    def info(self, path: str) -> dict:
        try:
            st = os.stat(path)
        except OSError:
            raise FrameError('media offline or missing')
        key = (os.path.abspath(path), st.st_mtime_ns, st.st_size)
        with self._info_lock:
            hit = self._info.get(key)
        if hit is not None:
            return hit
        if resolve_decode.is_resolve_only(path):
            try:
                item = resolve_decode.find_item(path)
                if item is None:
                    raise FrameError('Resolve cannot see this clip in the open project')
                ci = resolve_decode.clip_info(item)
            except resolve_decode.DecodeError as exc:
                raise FrameError(str(exc))
            width, height, fps, frames = ci['width'], ci['height'], ci['fps'], ci['frames']
            timecode, drop, via = ci['timecode'], bool(ci['drop_frame']), 'resolve'
        else:
            try:
                base = preview_media._probe(path)
            except PreviewError as exc:
                raise FrameError(str(exc))
            width, height, fps, timecode = base['width'], base['height'], base['fps'], base['timecode']
            drop, via = bool(timecode and ';' in timecode), 'ffmpeg'
            frames = self._count_frames(path, fps)
        if not timecode:
            timecode = '00:00:00:00'
        pw, ph = (resolve_decode.target_size(width, height, 4) if via == 'resolve'
                  else (max(2, (width // 4 // 2) * 2), max(2, (height // 4 // 2) * 2)))
        dw = min(DISPLAY_W, pw)
        dh = _even(ph * dw / pw)
        info = {'frames': int(frames), 'fps': fps, 'timecode': timecode, 'drop': drop, 'via': via,
                'proxy_w': pw, 'proxy_h': ph, 'disp_w': dw, 'disp_h': dh, 'src_w': width, 'src_h': height}
        with self._info_lock:
            if len(self._info) >= INFO_CACHE_LIMIT:
                self._info.pop(next(iter(self._info)))
            self._info[key] = info
        return info

    @staticmethod
    def _count_frames(path: str, fps: Fraction) -> int:
        try:
            out = subprocess.run([preview_media._tool('ffprobe'), '-v', 'error', '-select_streams', 'v:0', '-print_format', 'json',
                                  '-show_entries', 'stream=nb_frames,duration:format=duration', path],
                                 stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False)
            data = json.loads(out.stdout.decode('utf-8', 'replace'))
        except (subprocess.TimeoutExpired, ValueError, PreviewError):
            raise FrameError('clip length unavailable')
        stream = (data.get('streams') or [{}])[0]
        if str(stream.get('nb_frames', '')).isdigit() and int(stream['nb_frames']) > 0:
            return int(stream['nb_frames'])
        for value in (stream.get('duration'), (data.get('format') or {}).get('duration')):
            try:
                seconds = float(value)
            except (TypeError, ValueError):
                continue
            if seconds > 0:
                return max(1, int(round(seconds * float(fps))))
        raise FrameError('clip length unavailable')

    # ---- frames ---------------------------------------------------------------------------------
    def frame(self, path: str, n: int, *, name: str, show_name: bool, show_tc: bool, lut: str | None = None, lo: bool = False, style: str = '',
              show_frame: bool = True, show_rate: bool = True, show_res: bool = False, custom_text: str = '') -> dict:
        t0 = time.monotonic()
        info = self.info(path)
        if not 0 <= n < info['frames']:
            raise FrameError('frame is outside the clip')
        with self._lock:
            self._last_use = time.monotonic()
            dw, dh = info['disp_w'], info['disp_h']
            if lo and info['via'] == 'resolve' and dw > LO_W:
                dw, dh = LO_W, _even(info['proxy_h'] * LO_W / info['proxy_w'])
            ck = (os.path.abspath(path), dw, '', n)
            img = self._frames.get(ck)
            if img is None and n == 0:
                img = self._posters.get((ck[0], dw))
                if img is not None:
                    self._posters.move_to_end((ck[0], dw))
                    self._remember(ck, img)
            if img is None:
                try:
                    img = self._decode_r3d(path, n, info, dw, dh) if info['via'] == 'resolve' else self._decode_ffmpeg(path, n, info)
                finally:
                    self._last_use = time.monotonic()
                self._remember(ck, img)
                if n == 0:
                    self._posters[(ck[0], dw)] = img
                    while len(self._posters) > POSTER_LIMIT:
                        self._posters.popitem(last=False)
            else:
                self._frames.move_to_end(ck)
            if lut:
                img = self._with_lut(img, ck, lut)
        any_burn = show_name or show_tc or (bool(style) and style != 'classic' and (show_frame or show_rate or show_res or bool(custom_text) or (isinstance(style, dict) and any(i.get('field') == 'custom' and i.get('text') for i in style.get('items', [])))))
        if any_burn:
            img = self._burn(img, info, n, name, show_name, show_tc, style, show_frame, show_rate, show_res, custom_text)
        try:
            uri = preview_media._data_uri(preview_media._jpeg(img.convert('RGB'), JPEG_LIMIT))
        except PreviewError as exc:
            raise FrameError(str(exc))
        rate = info['fps']
        return {'n': n, 'frames': info['frames'], 'fps': str(rate), 'tc': _frame_tc(info['timecode'], rate, n, info['drop']),
                'tc_start': info['timecode'], 'tc_end': _frame_tc(info['timecode'], rate, info['frames'] - 1, info['drop']),
                'width': img.width, 'height': img.height, 'uri': uri, 'ms': int((time.monotonic() - t0) * 1000),
                'via': info['via'], 'lo': bool(lo and info['via'] == 'resolve' and img.width < info['disp_w'])}

    # ---- background warm-up of frame 0 for the neighbours of the clip being looked at ----------------
    def prefetch(self, paths, enabled=None) -> None:
        """Warm frame 0 of these clips (ffmpeg-readable only; never R3D, which would go through Resolve). Replaces the previous list."""
        with self._pf_cond:
            self._pf_queue = list(paths)[:PREFETCH_MAX]
            self._pf_enabled = enabled
            self._pf_cond.notify_all()

    def _poster_decode(self, path: str, info: dict):
        from PIL import Image
        w, h = info['disp_w'], info['disp_h']
        proc = subprocess.Popen([*osdeps.nice_prefix(10, absolute=True), preview_media._tool('ffmpeg'), '-nostdin', '-v', 'error', '-i', path, '-map', '0:v:0',
                                 '-an', '-sn', '-dn', '-frames:v', '1', '-vf', f'scale={w}:{h}', '-pix_fmt', 'rgb24', '-f', 'rawvideo', 'pipe:1'],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, close_fds=True,
                                **osdeps.launch_kwargs(nice=10))
        try:
            data = self._read_exact(proc, w * h * 3)
        finally:
            try:
                proc.kill()
                proc.stdout.close()
                proc.wait(timeout=3)
            except Exception:
                pass
        if len(data) != w * h * 3:
            raise FrameError('frame could not be decoded')
        return Image.frombytes('RGB', (w, h), data)

    def _prefetch_loop(self) -> None:
        while True:
            with self._pf_cond:
                while not self._pf_queue:
                    self._pf_cond.wait()
                path = self._pf_queue.pop(0)
                enabled = self._pf_enabled
            try:
                if enabled is not None and not enabled():
                    continue
                if resolve_decode.is_resolve_only(path):
                    continue
                while time.monotonic() - self._last_use < 0.7:   # whatever the user is doing goes first
                    time.sleep(0.2)
                info = self.info(path)
                if info['via'] != 'ffmpeg':
                    continue
                pk = (os.path.abspath(path), info['disp_w'])
                with self._lock:
                    if pk in self._posters:
                        continue
                img = self._poster_decode(path, info)
                with self._lock:
                    self._posters[pk] = img
                    while len(self._posters) > POSTER_LIMIT:
                        self._posters.popitem(last=False)
            except Exception:   # a warm-up that fails is simply not warm (nothing the user needs to see)
                continue

    def _with_lut(self, img, ck, lut: str):
        """The LUT is applied to the decoded frame (never inside the decoder), by one in-process filter graph per LUT and size."""
        from PIL import Image
        lk = ck[:2] + (lut,) + ck[3:]
        hit = self._lutframes.get(lk)
        if hit is not None:
            self._lutframes.move_to_end(lk)
            return hit
        rgb = img.convert('RGB')
        res = None
        try:
            steps = filter_steps(lut)
            pk = (lut, rgb.width, rgb.height)
            graph = self._pipes.get(pk)
            if graph is None:
                graph = self._pipes[pk] = _LutGraph(steps, rgb.width, rgb.height)
                while len(self._pipes) > LUT_PIPE_LIMIT:
                    self._pipes.popitem(last=False)[1].close()
            else:
                self._pipes.move_to_end(pk)
            res = Image.fromarray(graph.apply(rgb), 'RGB')
        except Exception:
            self._pipes.pop((lut, rgb.width, rgb.height), None)
            try:   # last resort: the one-shot ffmpeg path (slower: it parses the LUT per call)
                res = preview_media._apply_lut(rgb, lut)
            except PreviewError as exc:
                raise FrameError(str(exc))
        self._lutframes[lk] = res
        while len(self._lutframes) > LUT_FRAME_LIMIT:
            self._lutframes.popitem(last=False)
        return res

    def _remember(self, ck, img) -> None:
        self._frames[ck] = img
        self._frames.move_to_end(ck)
        while len(self._frames) > FRAME_CACHE_LIMIT:
            self._frames.popitem(last=False)

    def _burn(self, img, info: dict, n: int, name: str, show_name: bool, show_tc: bool, style: str = '',
              show_frame: bool = True, show_rate: bool = True, show_res: bool = False, custom_text: str = ''):
        key = (name, info['timecode'], str(info['fps']), info['drop'], info['proxy_w'], info['proxy_h'], show_name, show_tc, json.dumps(style, sort_keys=True) if isinstance(style, dict) else style,
               show_frame, show_rate, show_res, custom_text, info.get('frames'))
        with self._lock:
            ren = self._renderers.get(key)
            if ren is None:
                try:
                    ren = build_overlay(style or None, width=info['proxy_w'], height=info['proxy_h'], filename=name, tc=info['timecode'], fps=str(info['fps']),
                                        drop=info['drop'], show_name=show_name, show_tc=show_tc, show_frame=show_frame, show_rate=show_rate,
                                        show_res=show_res, custom_text=custom_text, source_size=(info['src_w'], info['src_h']),
                                        frame_count=info.get('frames'))
                except (RuntimeError, ValueError):
                    raise FrameError('burn-in text cannot be rendered safely')
                if len(self._renderers) > 8:
                    self._renderers.clear()
                self._renderers[key] = ren
        base = img.convert('RGBA')
        ren.paste_onto(base, n, img.width / info['proxy_w'])
        return base

    def _decode_r3d(self, path: str, n: int, info: dict, dw: int, dh: int):
        try:
            item = resolve_decode.find_item(path)
            if item is None:
                raise FrameError('Resolve cannot see this clip in the open project')
            ci = resolve_decode.clip_info(item)
            img = resolve_decode.grab_frame(item, ci, n, dw, dh, 'jpg')
        except resolve_decode.DecodeError as exc:
            raise FrameError(str(exc))
        return img

    def _decode_ffmpeg(self, path: str, n: int, info: dict):
        from PIL import Image
        w, h = info['disp_w'], info['disp_h']
        size = w * h * 3
        key = (os.path.abspath(path), w, h)
        r = self._reader
        if r is not None and (r['key'] != key or r['proc'].poll() is not None or not (0 <= n - r['next'] <= SKIP_AHEAD)):
            self._close_reader()
            r = None
        if r is None:
            start = max(0, n - LEAD_IN)
            seconds = f"{float(Fraction(start) / info['fps']):.6f}"
            vf = f'scale={w}:{h}'
            try:
                proc = subprocess.Popen([preview_media._tool('ffmpeg'), '-nostdin', '-v', 'error', '-ss', seconds, '-i', path,  # leak-ok: stored in self._reader and closed by _close_reader()
                                         '-map', '0:v:0', '-an', '-sn', '-dn', '-vf', vf, '-pix_fmt', 'rgb24', '-f', 'rawvideo', 'pipe:1'],
                                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, close_fds=True)
            except (OSError, PreviewError):
                raise FrameError('ffmpeg tool unavailable')
            r = self._reader = {'key': key, 'proc': proc, 'next': start}
        data = b''
        while r['next'] <= n:
            data = self._read_exact(r['proc'], size)
            if len(data) != size:
                self._close_reader()
                raise FrameError('frame could not be decoded')
            self._remember((key[0], w, '', r['next']), Image.frombytes('RGB', (w, h), data))
            r['next'] += 1
        return Image.frombytes('RGB', (w, h), data)

    @staticmethod
    def _read_exact(proc, size: int) -> bytes:
        return osdeps.read_exact(proc.stdout.fileno(), size, READ_TIMEOUT_S)   # select on macOS; a polled read where select cannot watch a pipe (Windows)

    # ---- lifecycle ------------------------------------------------------------------------------
    def _close_reader(self) -> None:
        r, self._reader = self._reader, None
        if r is None:
            return
        proc = r['proc']
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.stdout.close()
            proc.wait(timeout=3)
        except Exception:
            pass

    def _close_pipes(self) -> None:
        pipes, self._pipes = list(self._pipes.values()), collections.OrderedDict()
        for p in pipes:
            p.close()

    def close(self) -> None:
        with self._lock:
            self._close_reader()
            self._close_pipes()

    def _idle_loop(self) -> None:
        while True:
            time.sleep(2)
            with self._lock:
                if self._reader is not None and time.monotonic() - self._last_use > IDLE_CLOSE_S:
                    self._close_reader()
                if self._pipes and time.monotonic() - self._last_use > IDLE_CLOSE_S * 3:
                    self._close_pipes()
