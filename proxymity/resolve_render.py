"""RED decode through Resolve's own render queue (the engine that plays the clip back in real time).

Why this is faster than asking for pictures one at a time (resolve_decode.grab_frame):
  * ExportFrame is a one-shot call: every frame starts the whole pipeline again (read, debayer, scale to the TIMELINE size, encode a
    jpg/png, base64 it over the scripting bridge) and nothing overlaps. Measured on this machine: ~74 ms per frame at best.
  * The render queue streams: it reads ahead, keeps several frames in flight and hands them straight to the encoder in memory.
    Measured: ~40 ms per frame (22-26 fps), whatever the output size (1536x810 and 6144x3240 took the same time), so any size the
    user picks costs the same and is exact (ExportFrame cannot go above the timeline size).

What it does for one clip: makes a throw-away timeline (camera-shaped, at the wanted output size and the clip's frame rate), renders it
to a ProRes 422 LT file in a temporary folder, waits for it, then deletes the job and the timeline and puts back what the user had
(current timeline, page, Deliver settings). The caller muxes the audio (read from the R3D files) onto that picture file.

Things Resolve does that this module is written around (all measured, see HANDOVER 2026-11-05):
  * While a job renders, Resolve makes the job's timeline the CURRENT timeline. Everything is restored afterwards.
  * StartRendering can return False (the first start after a timeline change); a start is retried until the job leaves 'Ready'.
  * CreateTimelineFromClips/AppendToTimeline `endFrame` is exclusive.
  * A timeline must be given its size and frame rate while it is EMPTY.
Leftovers of a crashed run (timelines, jobs, presets named zz_proxymity_*) are swept at the start of the next one.
Reasons are fixed strings; no path or tool text leaves this module.
"""
from __future__ import annotations

import os
import time
import uuid
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable

PREFIX = 'zz_proxymity_'
CODEC_NAME = 'Apple ProRes 422 LT'
CODEC_ID = 'ProRes422LT'
RATE_TEXT = {Fraction(24): '24', Fraction(24000, 1001): '23.976', Fraction(60): '60', Fraction(60000, 1001): '59.94'}
START_WAIT_S = 90.0        # how long a refused StartRendering is retried
STALL_S = 180.0            # no progress at all for this long: the render is stuck
OWN_RENDER_FLAG = 'OWN_RENDER'   # in the run folder while we render: the pace governor must not treat our own render as the user's


class RenderError(Exception):
    """Carries a fixed, path-free reason. The caller falls back to the frame-by-frame route."""


def _exists(path) -> bool:
    return bool(path) and Path(path).exists()


def _call(fn, *args):
    try:
        return fn(*args)
    except Exception:
        raise RenderError('Resolve did not answer')


def sweep(app, project) -> int:
    """Remove what an earlier, crashed run left behind (only things named zz_proxymity_*). Returns how many things were removed."""
    removed = 0
    try:
        for job in project.GetRenderJobList() or []:
            if str(job.get('TimelineName') or '').startswith(PREFIX) or str(job.get('RenderJobName') or '').startswith(PREFIX):
                removed += bool(project.DeleteRenderJob(job.get('JobId')))
    except Exception:
        pass
    try:
        current = project.GetCurrentTimeline()
        stale = []
        for index in range(1, int(project.GetTimelineCount() or 0) + 1):
            tl = project.GetTimelineByIndex(index)
            if tl is not None and str(tl.GetName() or '').startswith(PREFIX) and not (current is not None and tl.GetName() == current.GetName()):
                stale.append(tl)
        if stale:
            removed += len(stale) if project.GetMediaPool().DeleteTimelines(stale) else 0
    except Exception:
        pass
    try:
        listing = getattr(project, 'GetRenderPresetList', None)
        for name in (listing() if listing else []) or []:
            if str(name).startswith(PREFIX):
                removed += bool(project.DeleteRenderPreset(name))
    except Exception:
        pass
    return removed


def _start(project, job: str, cancel_file, status=None) -> None:
    """Start one job and make sure it really started. Resolve renders one job at a time, so while the USER's own render is running
    (it refuses ours) we wait for it for as long as it takes; a refusal while Resolve is idle is retried for START_WAIT_S."""
    end = time.monotonic() + START_WAIT_S
    waiting = False
    while True:
        if _exists(cancel_file):
            raise KeyboardInterrupt('cancel requested')
        if _call(project.IsRenderingInProgress):
            if status and not waiting:
                status('Resolve is rendering')
            waiting = True
            end = time.monotonic() + START_WAIT_S
            time.sleep(1.0)
            continue
        if waiting and status:
            status(None)
        waiting = False
        accepted = bool(_call(project.StartRendering, [job]))
        settle = time.monotonic() + (4.0 if accepted else 0.0)
        while accepted and time.monotonic() < settle:
            state = str((_call(project.GetRenderJobStatus, job) or {}).get('JobStatus') or '')
            if state in ('Rendering', 'Complete'):
                return
            if state in ('Failed', 'Cancelled', 'Background Render Cancelled'):
                raise RenderError('Resolve could not render this clip')
            time.sleep(0.2)
        if time.monotonic() > end:
            raise RenderError('Resolve would not start the render')
        time.sleep(1.0)


def _same(read, value: str) -> bool:
    """Resolve reports numbers as numbers (the frame rate 24 comes back as 24.0): compare them as numbers."""
    try:
        return abs(float(read) - float(value)) < 0.001
    except (TypeError, ValueError):
        return str(read) == value


def _configure_timeline(project, media_pool, timeline, item, frames: int, width: int, height: int, fps: Fraction) -> None:
    """Give the EMPTY timeline the camera picture's size and rate, then put the whole clip on it."""
    _call(project.SetCurrentTimeline, timeline)
    wanted = (('useCustomSettings', '1'), ('timelineResolutionWidth', str(width)), ('timelineResolutionHeight', str(height)),
              ('timelineFrameRate', RATE_TEXT[fps]))
    for key, value in wanted:
        _call(timeline.SetSetting, key, value)
    for key, value in wanted:
        if not _same(_call(timeline.GetSetting, key), value):
            raise RenderError('Resolve would not take the render timeline settings')
    placed = _call(media_pool.AppendToTimeline, [{'mediaPoolItem': item, 'startFrame': 0, 'endFrame': frames}])
    if not placed:
        raise RenderError('Resolve could not put the clip on the render timeline')


def _attempt(app, project, item, info: dict[str, Any], width: int, height: int, work_dir: Path, stem: str, *, cancel_file, pause_file,
             own_flag, progress, status) -> Path | None:
    """One render of the whole clip. Returns the rendered file, or None when the user paused (everything already put back)."""
    media_pool = _call(project.GetMediaPool)
    frames, fps = int(info['frames']), info['fps']
    if fps not in RATE_TEXT:
        raise RenderError('clip rate is not supported')
    orig_timeline, orig_page = _call(project.GetCurrentTimeline), _call(app.GetCurrentPage)
    preset = f'{PREFIX}restore_{os.getpid()}'
    timeline = job = None
    paused = False
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        if own_flag:
            Path(own_flag).write_text('our own render\n', encoding='utf-8')
        try:
            project.DeleteRenderPreset(preset)
        except Exception:
            pass
        if not _call(project.SaveAsNewRenderPreset, preset):
            raise RenderError('Resolve would not keep the Deliver settings safe')
        codecs = _call(project.GetRenderCodecs, 'mov') or {}
        if CODEC_ID not in codecs.values():
            raise RenderError('Resolve has no ProRes 422 LT')
        timeline = _call(media_pool.CreateEmptyTimeline, f'{PREFIX}{uuid.uuid4().hex[:8]}')   # kept in `timeline` at once so the cleanup below always removes it
        if not timeline:
            raise RenderError('Resolve could not make the render timeline')
        _configure_timeline(project, media_pool, timeline, item, frames, width, height, fps)
        if not (_call(project.SetCurrentRenderFormatAndCodec, 'mov', CODEC_ID) and _call(project.SetCurrentRenderMode, 1)):
            raise RenderError('Resolve would not take the render format')
        if not _call(project.SetRenderSettings, {'SelectAllFrames': True, 'TargetDir': str(work_dir), 'CustomName': stem, 'FormatWidth': width,
                                               'FormatHeight': height, 'ExportVideo': True, 'ExportAudio': False}):
            raise RenderError('Resolve would not take the render settings')
        job = _call(project.AddRenderJob)
        if not job:
            raise RenderError('Resolve would not queue the render')
        time.sleep(1.0)   # the timeline is current and settling; a start straight away is the one most often refused
        _start(project, job, cancel_file, status)
        last_pct, last_move = -1, time.monotonic()
        while True:
            if _exists(cancel_file):
                _call(project.StopRendering)
                raise KeyboardInterrupt('cancel requested')
            if _exists(pause_file):
                _call(project.StopRendering)
                paused = True
                return None
            st = _call(project.GetRenderJobStatus, job) or {}
            state = str(st.get('JobStatus') or '')
            if state == 'Complete':
                break
            if state in ('Failed', 'Cancelled', 'Background Render Cancelled'):
                raise RenderError('Resolve could not render this clip')
            pct = int(st.get('CompletionPercentage') or 0)
            if pct != last_pct:
                last_pct, last_move = pct, time.monotonic()
                if progress:
                    progress(min(frames, int(frames * pct / 100)), frames)
            elif time.monotonic() - last_move > STALL_S:
                _call(project.StopRendering)
                raise RenderError('Resolve stopped making progress')
            time.sleep(0.4)
        made = sorted(p for p in work_dir.glob('*.mov') if not p.name.startswith('.'))
        if len(made) != 1:
            raise RenderError('Resolve did not write the rendered file')
        if progress:
            progress(frames, frames)
        return made[0]
    finally:
        # Put back what the user had, whatever happened (cancel, error, Resolve restarted).
        for step in (lambda: project.DeleteRenderJob(job) if job else None,
                     lambda: project.SetCurrentTimeline(orig_timeline) if orig_timeline is not None else None,
                     lambda: media_pool.DeleteTimelines([timeline]) if timeline is not None else None,
                     lambda: project.LoadRenderPreset(preset),
                     lambda: project.DeleteRenderPreset(preset),
                     lambda: app.OpenPage(orig_page) if orig_page else None):
            try:
                step()
            except Exception:
                pass
        if own_flag:
            try:
                Path(own_flag).unlink()
            except OSError:
                pass
        if paused and status:
            status('paused by you')


def render_clip(app, item, info: dict[str, Any], width: int, height: int, work_dir: Path, stem: str, *, cancel_file=None,
                progress: Callable[[int, int], None] | None = None, status: Callable[[str | None], None] | None = None) -> Path:
    """Render the whole clip at width x height and return the rendered picture file (inside work_dir). Raises RenderError or
    KeyboardInterrupt. A user pause stops the render and restarts the clip from its first frame when they carry on."""
    project = _call(lambda: app.GetProjectManager().GetCurrentProject())
    if not project:
        raise RenderError('no project is open in Resolve')
    run_dir = Path(cancel_file).parent if cancel_file else None
    pause_file = (run_dir / 'PAUSE') if run_dir else None
    own_flag = (run_dir / OWN_RENDER_FLAG) if run_dir else None
    sweep(app, project)
    while True:
        out = _attempt(app, project, item, info, width, height, work_dir, stem, cancel_file=cancel_file, pause_file=pause_file,
                       own_flag=own_flag, progress=progress, status=status)
        if out is not None:
            if status:
                status(None)
            return out
        while _exists(pause_file):       # paused by the user: stand still until they carry on (or cancel)
            if _exists(cancel_file):
                raise KeyboardInterrupt('cancel requested')
            time.sleep(0.5)
        for stale in work_dir.glob('*'):  # the half-made file of the stopped render
            try:
                stale.unlink()
            except OSError:
                pass
        if status:
            status(None)
