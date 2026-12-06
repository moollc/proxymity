"""RED decode through REDline, RED's own command-line decoder (installed with REDCINE-X PRO).

Why: ffmpeg cannot read R3D, and every Resolve route either is slow (ExportFrame, one frame per call) or takes over the user's
session (render queue). REDline decodes the clip itself, so Resolve is never touched and the user is never interrupted.
Measured on this machine (HANDOVER 2026-11-06): quarter size, ProRes Proxy, 600 frames: 36 fps at nice 10 (Intel binary under Rosetta);
the picture matches Resolve's own decode of the same frame at 45.6 dB (needs --useMeta AND --metaIgnoreFrameGuide).

Licence: REDline is RED's business-use software. Proxymity only CALLS a copy the user installed; it never bundles or ships it.

One clip per call: REDline writes a ProRes 422 Proxy picture file in work_dir (its own audio is ignored, the caller muxes the camera
channels read from the R3D files). Pause = SIGSTOP of the REDline process group (it carries on where it was), cancel = kill + KeyboardInterrupt.
Reasons are fixed strings; no path or tool text leaves this module.
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

from . import osdeps

DEFAULT_PATH = osdeps.redline_candidates()[0]   # Windows: Program Files\REDCINE-X PRO 64-bit\REDline.exe [verify on PC]
ENV = 'PROXYMITY_REDLINE'          # path override; empty or 'off' switches the REDline route off (tests, trouble-shooting)
NICE = '10'                        # measured: nice 10 keeps full speed (36 fps); `taskpolicy -b` drops it to 6.5 fps, never use it
RES_FOR_DIVISOR = {1: 1, 2: 3, 4: 4, 8: 8}   # REDline --res: full, half (normal), quarter, eighth. Sizes are verified after every clip.
STALL_S = 300.0                    # no new frame for this long: stuck. (A very first run on a GPU may compile OpenCL kernels, up to minutes.)
_FRAME = re.compile(rb'Export Job frame complete\.\s+(\d+)')


class RedlineError(Exception):
    pass


def executable() -> Path | None:
    """The REDline to use, or None when it is not installed (or switched off)."""
    raw = os.environ.get(ENV)
    if raw is not None and raw.strip().lower() in ('', 'off', 'none', '0'):
        return None
    for path in ([Path(raw)] if raw else [DEFAULT_PATH, *osdeps.redline_candidates()[1:]]):
        if osdeps.is_executable(path):
            return path
    return None


def supports(divisor: int) -> bool:
    return executable() is not None and int(divisor) in RES_FOR_DIVISOR


def _exists(path) -> bool:
    return bool(path) and Path(path).exists()


def _signal_group(proc: subprocess.Popen, how: str) -> None:
    """how: 'stop' | 'cont' | 'term' | 'kill' for REDline's whole process group (macOS) or process tree (Windows)."""
    try:
        osdeps.group_signal(proc.pid, how)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _stop(proc: subprocess.Popen) -> None:
    _signal_group(proc, 'cont')   # a stopped process cannot act on SIGTERM
    _signal_group(proc, 'term')
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        _signal_group(proc, 'kill')
        proc.wait()


def render_clip(path: str, frames: int, divisor: int, work_dir: Path, stem: str, *, cancel_file: str | None = None,
                progress: Callable[[int, int], None] | None = None, status: Callable[[str | None], None] | None = None,
                size: tuple[int, int] | None = None, natural: tuple[int, int] | None = None) -> Path:
    """Decode the whole clip at 1/divisor size to a ProRes 422 Proxy file in work_dir and return it. Raises RedlineError or KeyboardInterrupt.
    size = the exact picture size wanted; natural = what REDline makes by itself at this --res (source size // divisor). When they differ
    (an odd height at 1/8 of 3240) REDline is told to resize to `size`, so the picture always has the same even size as the other routes."""
    exe = executable()
    if exe is None:
        raise RedlineError('REDline is not installed')
    if int(divisor) not in RES_FOR_DIVISOR:
        raise RedlineError('this size is not available through REDline')
    work_dir.mkdir(parents=True, exist_ok=True)
    for stale in work_dir.glob('*.mov'):
        try:
            stale.unlink()
        except OSError:
            pass
    pause_file = (Path(cancel_file).parent / 'PAUSE') if cancel_file else None
    argv = [*osdeps.nice_prefix(NICE, absolute=True), str(exe), '--i', str(path), '--outDir', str(work_dir), '--o', stem, '--format', '201', '--PRcodec', '3',
            '--res', str(RES_FOR_DIVISOR[int(divisor)]), '--useMeta', '--metaIgnoreFrameGuide']
    if size and natural and tuple(size) != tuple(natural):
        argv += ['--resizeX', str(int(size[0])), '--resizeY', str(int(size[1]))]
    log = (work_dir / '.redline.log').open('wb')
    try:   # Windows: created suspended, put in a Job Object, then started, so the whole tree ends with it; macOS: Popen, the process group does that
        proc = osdeps.spawn_owned(argv, what='REDline', stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, close_fds=True,
                                  **osdeps.launch_kwargs(group=True, nice=int(NICE)))
    except OSError as exc:
        log.close()
        raise RedlineError('REDline could not be started' + (f': {exc}' if isinstance(exc, osdeps.JobError) else ''))
    state = {'frames': 0, 'moved': time.monotonic()}
    lock = threading.Lock()

    def pump() -> None:
        for line in iter(proc.stdout.readline, b''):
            log.write(line)
            m = _FRAME.search(line)
            if m:
                with lock:
                    state['frames'], state['moved'] = int(m.group(1)) + 1, time.monotonic()

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    paused, last = False, -1
    try:
        while proc.poll() is None:
            if _exists(cancel_file):
                _stop(proc)
                raise KeyboardInterrupt('cancel requested')
            if _exists(pause_file):
                if not paused:
                    _signal_group(proc, 'stop')
                    paused = True
                    if status:
                        status('paused by you')
                with lock:
                    state['moved'] = time.monotonic()   # standing still on purpose is not a stall
                time.sleep(0.5)
                continue
            if paused:
                _signal_group(proc, 'cont')
                paused = False
                if status:
                    status(None)
            with lock:
                done, moved = state['frames'], state['moved']
            if done != last:
                last = done
                if progress:
                    progress(min(frames, done), frames)
            elif time.monotonic() - moved > STALL_S:
                _stop(proc)
                raise RedlineError('REDline stopped making progress')
            time.sleep(0.25)
        reader.join(timeout=5)
        if proc.returncode != 0:
            raise RedlineError('REDline could not decode this clip')
        made = sorted(p for p in work_dir.glob('*.mov') if not p.name.startswith('.'))
        if len(made) != 1:
            raise RedlineError('REDline did not write the decoded file')
        if progress:
            progress(frames, frames)
        return made[0]
    except BaseException:
        if proc.poll() is None:
            _stop(proc)
        raise
    finally:
        reader.join(timeout=5)
        osdeps.release(proc.pid)
        for f in (proc.stdout, log):
            try:
                f.close()
            except (OSError, ValueError):
                pass
