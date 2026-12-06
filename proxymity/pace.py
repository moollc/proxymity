"""How hard a proxy run pushes the machine, and when it steps aside (Proxymity's pace governor).

Policy: on mains power proxies run flat out; on battery they are gentle. A run steps aside, by stopping its
ffmpeg in place (SIGSTOP) and carrying on from the same frame (SIGCONT), when
  * the user presses Pause (control file PAUSE in the run folder)           -> reason "paused by you"
  * Resolve is rendering (its own API says so)                              -> "Resolve is rendering"
  * Resolve is using nearly the whole machine for a while (transcribing, heavy playback or caching) -> "Resolve is busy"
  * Resolve's scripting API stops answering                                 -> "Resolve is not responding"
  * on battery and under 20%                                                -> "battery is low"
"Resume now" (control file GO) overrides an automatic pause until the condition has cleared once. Everything is read-only with
respect to Resolve. A run that only needs ffmpeg (every format except R3D) never depends on Resolve being alive: if Resolve
crashes, it keeps going. R3D decoding needs Resolve for its pictures and waits for it to come back (see resolve_decode).
Decisions are appended to pace.log in the run folder so the thresholds can be tuned from real use.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from . import osdeps

MODULES = osdeps.resolve_modules()   # PROXYMITY_RESOLVE_MODULES / RESOLVE_SCRIPT_API, else the OS default
CPU_BUSY_FRACTION = 0.85    # Resolve using at least this share of ALL cores (8 cores: 680 %)...
BUSY_AFTER_S = 6.0          # ...for this long before the run steps aside
CLEAR_AFTER_S = 8.0         # and it must stay calm this long before the run carries on
LOW_BATTERY_PCT = 20
SAMPLE_S = 2.0
API_PROBE_S = 6.0
API_TIMEOUT_S = 5.0
POWER_TTL_S = 10.0

_power_cache = {'t': 0.0, 'value': ('ac', None)}


def power() -> tuple[str, int | None]:
    """('ac' | 'battery', charge percent or None). Unknown counts as mains (a desktop Mac has no battery)."""
    forced = os.environ.get('PROXYMITY_POWER')   # tests and diagnosis: pretend to be on 'battery' or 'ac'
    if forced in ('battery', 'ac'):
        return (forced, None)
    now = time.monotonic()
    if now - _power_cache['t'] < POWER_TTL_S:
        return _power_cache['value']
    value: tuple[str, int | None] = ('ac', None)
    if osdeps.IS_WINDOWS:
        value = osdeps.power_status()
        _power_cache.update(t=now, value=value)
        return value
    try:
        text = subprocess.run(['pmset', '-g', 'batt'], capture_output=True, timeout=3, check=False).stdout.decode('utf-8', 'replace')
        src = 'battery' if "'Battery Power'" in text.splitlines()[0] else 'ac' if text else 'ac'
        m = re.search(r'(\d+)%', text)
        value = (src, int(m.group(1)) if m else None)
    except (OSError, subprocess.TimeoutExpired, IndexError):
        pass
    _power_cache.update(t=now, value=value)
    return value


def tuning() -> dict:
    """Process priority and thread count for an ffmpeg encode: flat out on mains, gentle on battery."""
    src, pct = power()
    if src == 'battery':
        return {'power': 'battery', 'percent': pct, 'nice': 10, 'threads': 2}
    return {'power': 'ac', 'percent': pct, 'nice': 0, 'threads': 0}   # threads 0 = ffmpeg picks (all cores)


def apply_threads(argv: list, threads: int) -> list:
    """The planned command with every `-threads N` set to the current policy (the plan itself, and its fingerprint, stay as they are)."""
    out = list(argv)
    for i in range(len(out) - 1):
        if out[i] == '-threads' and str(out[i + 1]).isdigit():
            out[i + 1] = str(threads)
    return out


def terminate(proc) -> None:
    """SIGTERM that also works on a process we stopped (a stopped process only acts on TERM once continued)."""
    try:
        osdeps.resume_process(proc.pid)
    except OSError:
        pass
    proc.terminate()


# ---- what Resolve is doing --------------------------------------------------------------------------

def _resolve_pid() -> int | None:
    if osdeps.IS_WINDOWS:
        try:
            return osdeps.find_resolve_pid()
        except Exception:   # psutil missing: Resolve is simply not seen
            return None
    try:
        out = subprocess.run(['pgrep', '-f', r'DaVinci Resolve\.app/Contents/MacOS/Resolve$'], capture_output=True, timeout=3).stdout.decode()
        pids = [int(x) for x in out.split() if x.isdigit()]
        return pids[0] if pids else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _cpu_seconds(pid: int) -> float | None:
    """Total CPU time used by the process so far (ps TIME: [dd-][hh:]mm:ss.cc)."""
    if osdeps.IS_WINDOWS:
        return osdeps.cpu_seconds(pid)
    try:
        text = subprocess.run(['ps', '-o', 'time=', '-p', str(pid)], capture_output=True, timeout=3).stdout.decode().strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    if not text:
        return None
    try:
        days = 0
        if '-' in text:
            d, text = text.split('-', 1)
            days = int(d)
        parts = [float(p) for p in text.split(':')]
        secs = 0.0
        for p in parts:
            secs = secs * 60 + p
        return days * 86400 + secs
    except ValueError:
        return None


class Sampler:
    """One background thread per process: Resolve's CPU use every 2 s and a read-only API probe every 6 s."""

    def __init__(self):
        self._lock = threading.Lock()
        self._snap = {'cpu_pct': None, 'running': None, 'rendering': None, 'api_slow': False, 'ts': 0.0}  # leak-ok: a fixed set of keys, updated in place
        self._thread: threading.Thread | None = None
        self._app = None

    def start(self) -> None:
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._loop, name='pace-sampler', daemon=True)
                self._thread.start()

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._snap)

    def _probe_api(self) -> tuple[bool | None, bool]:
        """(rendering, slow): rendering is None when the API cannot say; slow when the call did not return in time."""
        box: dict = {}

        def work():
            try:
                if MODULES not in sys.path:
                    sys.path.append(MODULES)
                osdeps.prepare_resolve_env()
                if self._app is None:
                    import DaVinciResolveScript as dvr  # type: ignore
                    self._app = dvr.scriptapp('Resolve')
                proj = self._app.GetProjectManager().GetCurrentProject() if self._app else None
                box['rendering'] = bool(proj.IsRenderingInProgress()) if proj else False
            except Exception:
                self._app = None
        t = threading.Thread(target=work, daemon=True)
        t.start()
        t.join(API_TIMEOUT_S)
        if t.is_alive():
            return None, True
        return box.get('rendering'), False

    def _loop(self) -> None:
        pid, last_cpu, last_t, last_api = None, None, 0.0, 0.0
        while True:
            now = time.monotonic()
            if pid is None or _cpu_seconds(pid) is None:
                pid, last_cpu = _resolve_pid(), None
            cpu_pct = None
            if pid is not None:
                cpu = _cpu_seconds(pid)
                if cpu is not None and last_cpu is not None and now > last_t:
                    cpu_pct = max(0.0, (cpu - last_cpu) / (now - last_t) * 100.0)
                last_cpu, last_t = cpu, now
            rendering, slow = None, False
            if pid is not None and now - last_api >= API_PROBE_S:
                last_api = now
                rendering, slow = self._probe_api()
                with self._lock:
                    self._snap.update(rendering=rendering, api_slow=slow)
            with self._lock:
                self._snap.update(cpu_pct=cpu_pct, running=pid is not None, ts=now)
            time.sleep(SAMPLE_S)


_sampler = Sampler()


class Governor:
    """Decides, once per tick, whether the run should be stopped, and stops/continues an ffmpeg process accordingly."""

    def __init__(self, cancel_file: str | os.PathLike | None, mode: str = 'encode', *, sampler=None,
                 on_change: Callable[[str | None], None] | None = None, cores: int | None = None):
        self.dir = Path(cancel_file).parent if cancel_file else None
        self.mode = mode                       # 'decode': Resolve's own CPU is ours, so only its API state counts
        self.sampler = sampler or _sampler
        if sampler is None:
            self.sampler.start()
        self.on_change = on_change
        self.cores = cores or os.cpu_count() or 4
        self.reason: str | None = None
        self.paused_s = 0.0
        self._auto: str | None = None
        self._above: float | None = None
        self._below: float | None = None
        self._stopped = False
        self._since = time.monotonic()

    # control files written by the backend (the page never touches the disk)
    def _flag(self, name: str) -> bool:
        return bool(self.dir) and (self.dir / name).exists()

    def _log(self, text: str) -> None:
        if self.dir:
            try:
                with (self.dir / 'pace.log').open('a', encoding='utf-8') as fh:
                    fh.write(f"{time.strftime('%H:%M:%S')} {text}\n")
            except OSError:
                pass

    def _busy_reason(self, snap: dict) -> str | None:
        src, pct = power()
        if src == 'battery' and pct is not None and pct < LOW_BATTERY_PCT:
            return 'battery is low'
        if snap.get('rendering') and not self._flag('OWN_RENDER'):   # OWN_RENDER: the render is ours (resolve_render), not the user's
            return 'Resolve is rendering'
        if snap.get('api_slow'):
            return 'Resolve is not responding'
        cpu = snap.get('cpu_pct')
        if self.mode == 'encode' and cpu is not None and cpu >= CPU_BUSY_FRACTION * 100.0 * self.cores:
            return 'Resolve is busy'
        return None

    def evaluate(self) -> str | None:
        """The reason to stand still right now, or None to run."""
        if self._flag('PAUSE'):
            return 'paused by you'
        now = time.monotonic()
        busy = self._busy_reason(self.sampler.snapshot())
        if busy:
            self._below = None
            self._above = self._above or now
            if self._auto is None and now - self._above >= BUSY_AFTER_S:
                self._auto = busy
                self._log(f'auto-pause: {busy} (cpu={self.sampler.snapshot().get("cpu_pct")})')
            elif self._auto is not None:
                self._auto = busy
        else:
            self._above = None
            if self._auto is not None:
                self._below = self._below or now
                if now - self._below >= CLEAR_AFTER_S:
                    self._log(f'auto-pause cleared ({self._auto})')
                    self._auto = None
                    self._below = None
                    if self._flag('GO'):
                        try:
                            (self.dir / 'GO').unlink()   # this run's own control file
                        except OSError:
                            pass
        if self._auto is not None and not self._flag('GO'):
            return self._auto
        return None

    def paused_total(self) -> float:
        """Seconds this run has stood still so far (for the time-left estimate)."""
        return self.paused_s + (time.monotonic() - self._since if self.reason is not None else 0.0)

    def _transition(self, reason: str | None) -> None:
        now = time.monotonic()
        if self.reason is not None:
            self.paused_s += now - self._since
        if reason != self.reason:
            self._log(f'{"stopped: " + reason if reason else "running again"}')
        self.reason, self._since = reason, now
        if self.on_change:
            try:
                self.on_change(reason)
            except Exception:
                pass

    def apply(self, proc) -> str | None:
        """Call every tick with the running ffmpeg. Returns the reason it is stopped, or None."""
        reason = self.evaluate()
        if reason != self.reason:
            self._transition(reason)
        if reason and not self._stopped:
            try:
                osdeps.suspend_process(proc.pid)
                self._stopped = True
            except OSError:
                pass
        elif not reason and self._stopped:
            try:
                osdeps.resume_process(proc.pid)
            except OSError:
                pass
            self._stopped = False
        return reason

    def wait_while_paused(self, cancel_file: str | os.PathLike | None = None, sleep: float = 0.5) -> None:
        """For work done in this process (R3D decoding): block while the run should stand still. Cancel ends the wait."""
        while True:
            reason = self.evaluate()
            if reason != self.reason:
                self._transition(reason)
            if not reason:
                return
            if cancel_file and Path(cancel_file).exists():
                raise KeyboardInterrupt('cancel requested')
            time.sleep(sleep)

    def release(self, proc=None) -> None:
        if proc is not None and self._stopped:
            try:
                osdeps.resume_process(proc.pid)
            except OSError:
                pass
        self._stopped = False
        if self.reason is not None:
            self._transition(None)
