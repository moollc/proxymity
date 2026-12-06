"""Proxymity self-test for a Windows PC (it also runs on a Mac, where the Windows-only checks are skipped and listed).

    python -m proxymity.windows_selftest [--out FILE.json] [--output-drive FOLDER] [--resolve] [--only a,b] [--keep]

Real checks, no mocks: Python and ffmpeg, the Resolve scripting module, the run lock, Job Objects ending a child tree, pause and resume,
low priority, the process table, the burn-in overlay carried into a real 2-second ffmpeg encode (with the strict glyph check), hard links and
the exFAT fallback on the output drive, fonts, long paths, reserved file names, a pipe read with a time limit and the supervisor end to end.
Writes one JSON file and prints a plain table. Exit status: 0 all good, 1 a check failed, 2 a bad --only/--output-drive argument, 3 nothing was
verified (every check skipped or informational). Everything the checks write goes into a fresh temporary folder. With --output-drive the hard
link check makes ONE new, uniquely named folder inside the folder you give (created exclusively, so nothing that exists there is opened, changed
or removed) and removes only the files it made itself. `paths_report` is information, not a pass: it is listed as INFO.
Resolve is only contacted on Windows, or on a Mac when --resolve is given (a read-only version question).
"""
from __future__ import annotations

import argparse
import errno
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import osdeps

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / 'native'
CHECKS: list = []
INFO_CHECKS: set = set()   # checks that only report facts: shown as INFO, never counted as a pass
PY = sys.executable
FFMPEG = 'ffmpeg'
OVERLAY_DEADLINE = 60.0   # seconds allowed for the whole overlay encode; then ffmpeg is ended and the check fails (tests shorten it)


class Skip(Exception):
    """A check that cannot run here. windows_only=True means it needs Windows."""

    def __init__(self, why: str, windows_only: bool = False):
        super().__init__(why)
        self.windows_only = windows_only


def check(name: str, info: bool = False):
    def deco(fn):
        CHECKS.append((name, fn))
        if info:
            INFO_CHECKS.add(name)
        return fn
    return deco


class UsageError(ValueError):
    """A bad command-line selection (unknown check name, empty --only, missing --output-drive folder)."""


# ---- helpers ------------------------------------------------------------------------------------------------------
def _alive(pid: int) -> bool:
    try:
        import psutil
        return psutil.pid_exists(pid) and psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except ImportError:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    except Exception:
        return False


def _wait_dead(pids, timeout=6.0) -> list[int]:
    end = time.monotonic() + timeout
    left = list(pids)
    while left and time.monotonic() < end:
        left = [p for p in left if _alive(p)]
        if left:
            time.sleep(0.1)
    return left


_TREE = ("import subprocess,sys,time\nc=subprocess.Popen([sys.executable,'-c','import time; time.sleep(120)'])\n"
         "print(c.pid,flush=True)\ntime.sleep(120)\n")


def _spawn_tree(owned: bool = False, **kw):
    if owned:   # Windows: created suspended, put in the Job Object, then started (the child starts its own child at once)
        return osdeps.spawn_owned([PY, '-c', _TREE], what='the self-test child', stdout=subprocess.PIPE, text=True, **kw)
    p = subprocess.Popen([PY, '-c', _TREE], stdout=subprocess.PIPE, text=True, **kw)  # leak-ok: ended and reaped by _reap() in the check's finally block
    return p


def _readline_within(stream, seconds: float) -> str:
    """One line from a child's stdout, or '' after `seconds` (never blocks the check forever)."""
    box = []
    t = threading.Thread(target=lambda: box.append(stream.readline()), daemon=True)
    t.start()
    t.join(seconds)
    return box[0] if box else ''


def _child_pid(p) -> int:
    """The grandchild's pid, which the child prints at once. If nothing comes in 20 s the child never started running (for example it was
    created suspended and not resumed), and that is a failure, not a hang."""
    said = _readline_within(p.stdout, 20).strip()
    if not said.isdigit():
        raise AssertionError(f'the child printed {said!r} instead of its child\'s pid within 20 s: it did not start running')
    return int(said)


class _Wrote:
    """Writes to a pipe from a thread until it fails (or `cap` bytes), so a blocked or broken pipe cannot hang the check itself."""

    def __init__(self, write, cap: int = 64 * 1024 * 1024):
        self.error, self.written = None, 0

        def go():
            try:
                while self.written < cap:
                    self.written += write(b'x' * 65536)
            except OSError as exc:
                self.error = exc
        self.thread = threading.Thread(target=go, daemon=True)
        self.thread.start()

    def finished_within(self, seconds: float) -> bool:
        self.thread.join(seconds)
        return not self.thread.is_alive()


def _reap(*procs):
    for p in procs:
        try:
            if p.poll() is None:
                p.kill()
            p.wait(timeout=5)
        except Exception:
            pass
        for s in (p.stdout, p.stdin):
            try:
                if s:
                    s.close()
            except Exception:
                pass


def _run(argv, timeout=60, **kw):
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL, **kw)


# ---- the checks ---------------------------------------------------------------------------------------------------
@check('python_version')
def _python(ctx):
    v = sys.version_info
    if v < (3, 11):
        raise AssertionError(f'Python {v.major}.{v.minor} is too old; 3.11 or newer is needed')
    return f'Python {v.major}.{v.minor}.{v.micro} ({PY})'


@check('platform')
def _platform(ctx):
    return f'{platform.platform()} {platform.machine()}; IS_WINDOWS={osdeps.IS_WINDOWS}'


@check('ffmpeg_libx264')
def _ffmpeg(ctx):
    ff, fp = shutil.which('ffmpeg'), shutil.which('ffprobe')
    if not ff or not fp:
        raise AssertionError(f'ffmpeg and ffprobe must be on PATH (ffmpeg={ff}, ffprobe={fp})')
    version = _run([ff, '-version']).stdout.splitlines()[0]
    if 'libx264' not in _run([ff, '-hide_banner', '-encoders']).stdout:
        raise AssertionError('this ffmpeg has no libx264 encoder')
    return f'{version}; libx264 present'


@check('psutil')
def _psutil(ctx):
    try:
        import psutil
    except ImportError:
        if osdeps.IS_WINDOWS:
            raise AssertionError('psutil is not installed: pip install psutil')
        raise Skip('psutil is only required on Windows', windows_only=True)
    return f'psutil {psutil.__version__}'


@check('resolve_scripting')
def _resolve(ctx):
    if not osdeps.IS_WINDOWS and not ctx['resolve']:
        raise Skip('Resolve is only contacted on Windows (or with --resolve on a Mac)', windows_only=True)
    modules = Path(osdeps.resolve_modules())
    if not (modules / 'DaVinciResolveScript.py').is_file():
        raise Skip(f'Resolve scripting module not found in {modules} (set PROXYMITY_RESOLVE_MODULES; Resolve Studio needed)')
    if modules.as_posix() not in [Path(p).as_posix() for p in sys.path]:
        sys.path.append(str(modules))
    osdeps.prepare_resolve_env()
    try:
        import DaVinciResolveScript as dvr  # type: ignore
    except Exception as exc:
        raise AssertionError(f'DaVinciResolveScript would not import: {exc!r} (lib {osdeps.resolve_lib_path()})')
    box = {}
    t = threading.Thread(target=lambda: box.setdefault('app', dvr.scriptapp('Resolve')), daemon=True)
    t.start()
    t.join(15)
    if t.is_alive():
        raise AssertionError('Resolve did not answer within 15 s')
    if box.get('app') is None:
        raise Skip(f'module imports from {modules}; Resolve is not open (external scripting must be set to Local)')
    return f"module from {modules}; Resolve {box['app'].GetVersionString()}"


@check('run_lock')
def _lock(ctx):
    path = ctx['tmp'] / 'run.lock'
    with path.open('a') as a:
        if not osdeps.try_lock(a):
            raise AssertionError('first lock was refused')
        refused = []
        for _ in range(2):
            with path.open('a') as b:
                refused.append(not osdeps.try_lock(b))
        if refused != [True, True]:
            raise AssertionError(f'second and third lock were not refused: {refused}')
    with path.open('a') as c:
        if not osdeps.try_lock(c):
            raise AssertionError('lock was not released when the first file closed')
    return 'held once, refused twice, free again after close (' + ('msvcrt' if osdeps.IS_WINDOWS else 'flock') + ')'


@check('run_lock_two_processes')
def _lock_two_processes(ctx):
    """A second process holds the lock: this process must be refused; when that process is killed the lock must be free."""
    path = ctx['tmp'] / 'run2.lock'
    code = ("import sys, time\nsys.path.insert(0, sys.argv[1])\nfrom proxymity import osdeps\nf = open(sys.argv[2], 'a')\n"
            "print('HELD' if osdeps.try_lock(f) else 'REFUSED', flush=True)\ntime.sleep(120)\n")
    holder = subprocess.Popen([PY, '-c', code, str(ROOT), str(path)], stdout=subprocess.PIPE, text=True)  # leak-ok: ended and reaped by _reap() below
    try:
        said = _readline_within(holder.stdout, 30).strip()
        if said != 'HELD':
            raise AssertionError(f'the other process did not get the lock (it said {said!r})')
        with path.open('a') as mine:
            if osdeps.try_lock(mine):
                raise AssertionError('this process was given the lock while another process held it')
        holder.kill()
        holder.wait(timeout=10)
        end = time.monotonic() + 10
        while True:
            with path.open('a') as again:
                if osdeps.try_lock(again):
                    break
            if time.monotonic() > end:
                raise AssertionError('the lock was not free 10 s after the process holding it was killed')
            time.sleep(0.2)
    finally:
        _reap(holder)
    return 'another process held it and this one was refused; after that process was killed the lock was free (' + ('msvcrt' if osdeps.IS_WINDOWS else 'flock') + ')'


@check('job_object_kills_tree')
def _job_tree(ctx):
    for attempt in range(5):   # the child starts its own child at once: this used to be a race, so it is run several times
        p = _spawn_tree(owned=True, **osdeps.launch_kwargs(group=True))
        child = None
        try:
            child = _child_pid(p)
            osdeps.group_signal(p.pid, 'kill')
            try:
                p.wait(timeout=5)   # reap it: an unreaped child still counts as alive
            except subprocess.TimeoutExpired:
                pass
            left = ([p.pid] if p.poll() is None else []) + _wait_dead([child])
            if left:
                raise AssertionError(f'still alive after kill (run {attempt + 1} of 5): {left}')
        finally:
            _reap(p)
            osdeps.release(p.pid)
            if child and _alive(child):
                try:
                    osdeps.send_signal(child, 'kill')
                except OSError:
                    pass
    return ('Job Object' if osdeps.IS_WINDOWS else 'process group') + ' ended the child and its grandchild, 5 runs out of 5'


@check('job_object_kill_on_close')
def _job_close(ctx):
    if not osdeps.IS_WINDOWS:
        raise Skip('Job Objects exist on Windows only', windows_only=True)
    p = _spawn_tree(owned=True, **osdeps.launch_kwargs(group=True))
    child = None
    try:
        child = _child_pid(p)
        osdeps.release(p.pid)   # closes the last handle: kill-on-close must end both
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        left = ([p.pid] if p.poll() is None else []) + _wait_dead([child])
        if left:
            raise AssertionError(f'kill-on-close did not end: {left}')
        return 'closing the job handle ended the child and grandchild'
    finally:
        _reap(p)


@check('pause_resume')
def _pause(ctx):
    path = ctx['tmp'] / 'ticks.bin'
    code = "import sys,time\nf=open(sys.argv[1],'ab',buffering=0)\nwhile True:\n    f.write(b'.'); time.sleep(0.05)\n"
    p = subprocess.Popen([PY, '-c', code, str(path)])  # leak-ok: ended and reaped by _reap() in the check's finally block
    try:
        time.sleep(0.6)
        grew = path.stat().st_size
        if grew < 3:
            raise AssertionError('the test child did not run')
        osdeps.suspend_process(p.pid)
        time.sleep(0.4)
        s2 = path.stat().st_size
        time.sleep(0.6)
        s3 = path.stat().st_size
        if s3 != s2:
            raise AssertionError(f'the child kept running while suspended ({s2} -> {s3})')
        osdeps.resume_process(p.pid)
        time.sleep(0.6)
        s4 = path.stat().st_size
        if s4 <= s3:
            raise AssertionError('the child did not continue after resume')
        return f'stood still at {s2} bytes for 0.6 s, then carried on to {s4}'
    finally:
        try:
            osdeps.resume_process(p.pid)
        except OSError:
            pass
        _reap(p)


@check('low_priority')
def _priority(ctx):
    sleeper = "import time; time.sleep(30)"
    p = subprocess.Popen([*osdeps.nice_prefix(10), PY, '-c', sleeper], **osdeps.launch_kwargs(nice=10))  # leak-ok: ended and reaped by _reap() in the check's finally block
    try:
        time.sleep(0.5)
        if osdeps.IS_WINDOWS:
            import psutil
            got, want = psutil.Process(p.pid).nice(), psutil.BELOW_NORMAL_PRIORITY_CLASS
            ok = got == want
        else:
            got = _run(['ps', '-o', 'nice=', '-p', str(p.pid)]).stdout.strip()
            want, ok = '10', got == '10'
        if not ok:
            raise AssertionError(f'priority is {got}, expected {want}')
        return f'child runs at lower priority ({got})'
    finally:
        _reap(p)


@check('process_table_and_owner_tag')
def _proctree(ctx):
    import uuid
    if str(NATIVE) not in sys.path:
        sys.path.append(str(NATIVE))
    import proc_tree
    tag = uuid.uuid4().hex
    p = subprocess.Popen([PY, '-c', 'import time; time.sleep(60)'], env={**os.environ, proc_tree.OWNER_ENV: tag})
    try:
        time.sleep(0.5)
        tab = proc_tree.table()
        if p.pid not in tab:
            raise AssertionError('the process table does not list the child')
        if p.pid not in proc_tree.descendants(os.getpid(), tab):
            raise AssertionError('the parent walk does not find the child')
        if p.pid not in proc_tree.tagged(tag, tab):
            raise AssertionError('the owner tag does not find the child')
        ident = proc_tree.lstart_of(p.pid)
        rep = proc_tree.terminate({p.pid: ident}, grace=1.0)
        if rep['survivors'] or p.wait(timeout=5) is None:
            raise AssertionError(f'terminate left survivors: {rep}')
        return f'{len(tab)} processes listed; child found by parent walk and by owner tag; terminate ended it'
    finally:
        _reap(p)


def _encode_with_overlay(ctx, route: str) -> str:
    from . import burnin
    w, h, sh, fps = 640, 360, 64, 30
    renderer, strip_h = burnin.make_caption_renderer(width=w, filename='SELFTEST_Zo\u00eb_\u00dcn\u00ef_A001.mov', tc='01:00:00:00', fps=f'{fps}/1', strip_height=sh)
    out = ctx['tmp'] / f'overlay-Zo\u00eb-{route}.mp4'   # a non-ASCII output name goes through ffmpeg's command line too
    overlay = osdeps.OverlayPipe(route)
    token = '__TOKEN__'
    argv = [FFMPEG, '-nostdin', '-n', '-hide_banner', '-v', 'error', '-f', 'lavfi', '-i', f'color=c=0x303030:s={w}x{h}:r={fps}:d=2',
            '-f', 'rawvideo', '-pixel_format', 'rgba', '-video_size', f'{w}x{strip_h}', '-framerate', f'{fps}/1', '-i', 'pipe:' + token,
            '-filter_complex', f'[0:v][1:v]overlay=0:{h - strip_h}:shortest=1[v]', '-map', '[v]', '-c:v', 'libx264', '-preset', 'ultrafast',
            '-pix_fmt', 'yuv420p', '-frames:v', str(2 * fps), str(out)]
    argv = overlay.argv(argv, token)
    errors = []

    def produce():
        try:
            for i in range(2 * fps):
                payload = memoryview(renderer(i))
                while payload:
                    n = overlay.write(payload)
                    payload = payload[n:]
        except BaseException as exc:
            errors.append(exc)
        finally:
            overlay.close_writer()
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **overlay.popen_kwargs())
    overlay.started(proc)
    t = threading.Thread(target=produce, daemon=True)
    t.start()
    logbox = []
    drain = threading.Thread(target=lambda: logbox.append(proc.stdout.read()), daemon=True)   # drained at the same time, so a stuck pipe cannot hang us
    drain.start()
    timed_out = False
    try:
        try:
            proc.wait(timeout=OVERLAY_DEADLINE)   # one deadline for the whole process
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
    finally:
        overlay.close_all()
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=10)   # reaped
        except subprocess.TimeoutExpired:
            pass
        drain.join(10)
        t.join(10)
        _reap(proc)
    log = (logbox[0] if logbox else b'').decode('utf-8', 'replace')
    if timed_out:
        raise AssertionError(f'ffmpeg did not finish within {OVERLAY_DEADLINE:.0f} s; it was ended. Output so far: {log[-300:]}')
    if proc.returncode != 0 or errors:
        raise AssertionError(f'ffmpeg returned {proc.returncode}; producer {errors[:1]}; {log[-300:]}')
    frames = _run(['ffprobe', '-v', 'error', '-count_frames', '-select_streams', 'v:0', '-show_entries', 'stream=nb_read_frames', '-of', 'csv=p=0', str(out)]).stdout.strip()
    if frames != str(2 * fps):
        raise AssertionError(f'expected {2 * fps} frames, got {frames!r}')
    raw = subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-i', str(out), '-vf', 'select=eq(n\\,30)', '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
                         capture_output=True, timeout=60).stdout
    from PIL import Image
    img = Image.frombytes('RGB', (w, h), raw)
    strip, top = img.crop((0, h - strip_h, w, h)), img.crop((0, 0, w, h - strip_h))
    raw_strip = strip.tobytes()
    bright = sum(1 for i in range(0, len(raw_strip), 3) if min(raw_strip[i:i + 3]) > 200)
    spread = max(hi - lo for lo, hi in top.getextrema())
    if bright < 30:
        raise AssertionError(f'burn-in text not found in the picture ({bright} bright pixels in the strip)')
    if spread > 12:
        raise AssertionError(f'the picture above the strip is not plain ({spread})')
    return f'route {route}: {2 * fps} frames, {bright} text pixels burned in'


@check('overlay_transport_encode')
def _overlay(ctx):
    routes = ['stdin' if osdeps.IS_WINDOWS else 'fd']
    if not osdeps.IS_WINDOWS:
        routes.append('stdin')   # the Windows route, proved here with the same real ffmpeg
    details = [_encode_with_overlay(ctx, r) for r in routes]
    return '; '.join(details)


@check('burnin_glyph_check')
def _glyphs(ctx):
    from PIL import ImageFont
    from . import burnin
    path = burnin._font_path()
    font = ImageFont.truetype(str(path), 20, index=0)
    burnin._font_supports(font, 'A001_C002.mov', path, 20)
    try:
        burnin._font_supports(font, '\U0010ffff', path, 20)
    except ValueError:
        return f'{path.name}: accepts ordinary names and refuses a character the font lacks (lossy burn-in is not allowed)'
    raise AssertionError(f'{path.name}: the strict glyph check accepted a missing glyph')


@check('fonts_found')
def _fonts(ctx):
    found = [str(p) for p in burnin_fonts() if p.is_file()]
    if not found:
        raise AssertionError('none of the burn-in fonts exist: ' + ', '.join(str(p) for p in burnin_fonts()))
    return f'{len(found)} of {len(burnin_fonts())} found: ' + ', '.join(Path(f).name for f in found)


def burnin_fonts():
    return list(osdeps.font_candidates())


def _link_error(code: int, winerror: int | None = None) -> OSError:
    exc = OSError(code, 'no hard links')
    if winerror is not None:
        exc.winerror = winerror   # a real Windows error carries this; the fake needs it too
    return exc


@check('hard_link_and_exfat_fallback')
def _links(ctx):
    from unittest import mock
    from . import encode
    from .common import StageError
    # A new, uniquely named folder, created exclusively: nothing that already exists on the drive is opened, changed or removed.
    folder = Path(tempfile.mkdtemp(prefix='proxymity-selftest-links-', dir=ctx['drive']))
    made: list = []

    def new(name: str, data: bytes) -> Path:
        path = folder / name
        with path.open('xb') as f:   # exclusive create: never truncates
            f.write(data)
        made.append(path)
        return path

    def body() -> str:
        a = new('a.bin', b'x' * 1000)
        b = folder / 'b.bin'
        try:
            os.link(a, b)
            made.append(b)
            native = 'hard links work on ' + str(ctx['drive'])
        except OSError as exc:
            native = f'no hard links on {ctx["drive"]} (errno {exc.errno}, winerror {getattr(exc, "winerror", None)}); the fallback is what runs there'
        partial, final = new('p.partial', b'payload'), folder / 'f.mov'
        how = encode.publish_no_replace(partial, final)
        made.append(final)
        if final.read_bytes() != b'payload':
            raise AssertionError('published file is wrong')
        partial2 = new('p2.partial', b'other')
        try:
            encode.publish_no_replace(partial2, final)
            raise AssertionError('publish replaced an existing file')
        except StageError:
            pass
        cases = [(errno.ENOTSUP, None)] + ([(errno.EINVAL, 1), (errno.EINVAL, 50), (errno.EINVAL, 87)] if osdeps.IS_WINDOWS else [])
        results = []
        for n, (code, win) in enumerate(cases):
            p3, f3 = new(f'p{n}.partial', b'z'), folder / f'f{n}.mov'
            with mock.patch('os.link', side_effect=_link_error(code, win)):
                results.append(encode.publish_no_replace(p3, f3))
            made.append(f3)
        if set(results) != {'rename'}:
            raise AssertionError(f'fallback did not rename: {results}')
        # a real permission or sharing problem must be reported, never answered with the fallback
        denied = [(errno.EACCES, 5), (errno.EACCES, 32)] if osdeps.IS_WINDOWS else [(errno.EACCES, None)]
        for n, (code, win) in enumerate(denied):
            p4, f4 = new(f'd{n}.partial', b'z'), folder / f'd{n}.mov'
            with mock.patch('os.link', side_effect=_link_error(code, win)):
                try:
                    encode.publish_no_replace(p4, f4)
                    made.append(f4)
                    raise AssertionError(f'a permission error (errno {code}, winerror {win}) was treated as "no hard links"')
                except StageError:
                    pass
        rep_staged, rep = new('r.next', b'{"ok": true}'), folder / 'report.json'
        kind = osdeps.publish_exclusive(rep_staged, rep)
        made.append(rep)
        try:
            osdeps.publish_exclusive(rep_staged, rep)
            raise AssertionError('report publication replaced a file')
        except FileExistsError:
            pass
        rep2 = folder / 'report2.json'
        with mock.patch('os.link', side_effect=_link_error(errno.ENOTSUP)):
            copied = osdeps.publish_exclusive(rep_staged, rep2)   # the no-hard-link route, simulated
        made.append(rep2)
        if copied != 'copy' or rep2.read_bytes() != b'{"ok": true}':
            raise AssertionError(f'the copy route gave {copied!r} / {rep2.read_bytes()!r}')
        return (f'{native}; publish -> {how}; simulated no-link drive -> rename (errno/winerror {cases}); '
                f'permission errors refused; report -> {kind}, copy route -> {copied}')

    try:
        detail = body()
    finally:
        for f in made:   # only what this test made
            try:
                f.unlink()
            except OSError:
                pass
        leftovers = sorted(p.name for p in folder.iterdir())
        try:
            folder.rmdir()
        except OSError:
            sys.stderr.write(f'hard_link check: {folder} still holds {leftovers} (not made by the test body; left for you to look at)\n')
    return detail


@check('long_path')
def _longpath(ctx):
    base = ctx['tmp']
    deep = base
    while len(str(deep)) < 320:
        deep = deep / ('d' * 40)
    try:
        deep.mkdir(parents=True)
        f = deep / 'clip.bin'
        f.write_bytes(b'ok')
        ok = f.read_bytes() == b'ok'
    except OSError as exc:
        raise AssertionError(f'a path of {len(str(deep))} characters failed ({exc}). Enable long paths: set the registry value '
                             'HKLM\\SYSTEM\\CurrentControlSet\\Control\\FileSystem\\LongPathsEnabled to 1 and restart')
    if not ok:
        raise AssertionError('long path read back wrong')
    return f'a path of {len(str(f))} characters works'


@check('reserved_file_names')
def _reserved(ctx):
    from unittest import mock
    from . import production
    names = ['CON', 'con.txt', 'NUL.mov', 'COM1', 'aux', 'LPT9.x', 'clip.', 'clip ', 'Console', 'data']
    with mock.patch.object(osdeps, 'IS_WINDOWS', True):
        fixed = [osdeps.reserved_name_fix(n) for n in names]
        safe = production.safe('CON')
    reserved = {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(1, 10)), *(f'LPT{i}' for i in range(1, 10))}
    for old, new in zip(names, fixed):
        stem = new.split('.', 1)[0].upper()
        if stem in reserved or new != new.rstrip(' .'):
            raise AssertionError(f'{old!r} -> {new!r} is still a bad Windows name')
    if safe != '_CON':
        raise AssertionError(f"production.safe('CON') gave {safe!r}")
    if osdeps.IS_WINDOWS:
        for new in fixed:
            (ctx['tmp'] / new).write_bytes(b'x')   # real creation proves each fixed name is legal here
    return 'cleaned names: ' + ', '.join(f'{a}->{b}' for a, b in zip(names, fixed) if a != b) + ('' if osdeps.IS_WINDOWS else ' (simulated; real creation runs on Windows)')


@check('console_path_scrub')
def _scrub(ctx):
    if str(NATIVE) not in sys.path:
        sys.path.append(str(NATIVE))
    import console_text
    text = console_text.scrub(r'wrote D:\Media\Day1\A001\clip.mov and \\nas\share\Proxies\x\y.mov ok', home=r'C:\Users\me')
    if r'D:\Media' in text or r'\\nas' in text or 'A001' not in text:
        raise AssertionError(f'Windows paths were not shortened: {text!r}')
    return text


@check('pipe_read_with_time_limit')
def _readexact(ctx):
    code = "import sys,time\nfor _ in range(3):\n    sys.stdout.buffer.write(b'x'*1000); sys.stdout.buffer.flush(); time.sleep(0.2)\n"
    p = subprocess.Popen([PY, '-c', code], stdout=subprocess.PIPE)  # leak-ok: ended and reaped by _reap() in the check's finally block
    try:
        got = osdeps.read_exact(p.stdout.fileno(), 3000, 8.0)
        if len(got) != 3000:
            raise AssertionError(f'read {len(got)} of 3000 bytes')
    finally:
        _reap(p)
    p = subprocess.Popen([PY, '-c', "import sys,time\nsys.stdout.buffer.write(b'y'*10); sys.stdout.buffer.flush(); time.sleep(4)\n"], stdout=subprocess.PIPE)  # leak-ok: ended and reaped by _reap() in the check's finally block
    try:
        t0 = time.monotonic()
        got = osdeps.read_exact(p.stdout.fileno(), 100, 0.6)
        waited = time.monotonic() - t0
        if got != b'' or waited > 2.0:
            raise AssertionError(f'a stalled pipe must give b"" within the limit (got {len(got)} bytes after {waited:.1f}s)')
    finally:
        _reap(p)
    return 'exact read in pieces; a stalled pipe returned empty after the limit'


@check('supervisor_end_to_end')
def _supervisor(ctx):
    backend = ctx['tmp'] / 'echo_backend.py'
    backend.write_text("import sys\nfor line in sys.stdin:\n    sys.stdout.write(line); sys.stdout.flush()\n", encoding='utf-8')
    report = ctx['tmp'] / 'supervisor-report.json'
    p = subprocess.Popen([PY, str(NATIVE / 'supervisor.py'), str(backend)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         env={**os.environ, 'PROXYMITY_SUPERVISOR_REPORT': str(report)}, **osdeps.launch_kwargs(group=True))
    try:
        p.stdin.write(b'ping\n')
        p.stdin.flush()
        box = {}
        t = threading.Thread(target=lambda: box.setdefault('line', p.stdout.readline()), daemon=True)
        t.start()
        t.join(15)
        if box.get('line', b'').strip() != b'ping':
            raise AssertionError(f'the backend did not echo through the supervisor: {box.get("line")!r}')
        p.stdin.close()
        p.wait(timeout=20)
    finally:
        _reap(p)
    rep = json.loads(report.read_text(encoding='utf-8'))
    if rep.get('reason') != 'eof' or rep.get('survivors'):
        raise AssertionError(f'unexpected shutdown report: {rep}')
    return f"relayed a message, shut down on host EOF ({rep['reason']}), no survivors, backend exited in 2 s: {rep.get('backend_exit_within_2s')}"


@check('speech')
def _speech(ctx):
    from unittest import mock
    from . import voice
    with mock.patch.dict(os.environ, {'SPEAK': '0'}), mock.patch('subprocess.Popen', side_effect=AssertionError('spoke with SPEAK=0')):
        voice.speak('silent')
    if not osdeps.IS_WINDOWS:
        return 'SPEAK=0 keeps it silent (the Windows speech route runs on Windows)'
    out = _run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', "Add-Type -AssemblyName System.Speech; 'speech-ok'"])
    if 'speech-ok' not in out.stdout:
        raise AssertionError('PowerShell cannot load System.Speech: ' + out.stderr[-200:])
    return 'SPEAK=0 keeps it silent; PowerShell System.Speech loads (nothing was spoken)'


def _make_junction(link: Path, target: Path) -> None:
    done = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(target)], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
    if done.returncode != 0:
        raise AssertionError(f'mklink /J failed: {(done.stdout + done.stderr).strip()}')


def _symlink(link: Path, target: Path) -> None:
    os.symlink(target, link, target_is_directory=True)


@check('folder_link_escape')
def _escape(ctx):
    """A link inside the output folder that points outside it, and a link that stands in for a recorded run folder, must both be refused.
    macOS: a symlink. Windows: a symlink (when this account may make one) and a junction (mklink /J). FAILS if a link is accepted."""
    if str(NATIVE) not in sys.path:
        sys.path.append(str(NATIVE))
    import prod_folders
    from proxymity.common import StageError
    kinds = [('symlink', _symlink)] + ([('junction', _make_junction)] if osdeps.IS_WINDOWS else [])
    failures, tested, notes = [], [], []
    for kind, make in kinds:
        base = Path(tempfile.mkdtemp(prefix=f'link-{kind}-', dir=ctx['tmp'])).resolve()
        out, outside = base / 'out', base / 'outside'
        out.mkdir()
        outside.mkdir()
        (outside / 'secret.bin').write_bytes(b'x')
        try:
            make(out / 'escape', outside)
        except OSError as exc:
            notes.append(f'{kind} not tested: this account cannot make one ({exc})')
            continue
        tested.append(kind)
        try:
            prod_folders.check_output(out, [], [], [])
            failures.append(f'{kind}: check_output accepted an output folder holding a link to a folder outside it')
        except StageError:
            pass
        (base / 'runs').mkdir()
        reg = prod_folders.RunRegistry(base / 'runs')
        run = reg.create_run()
        reg.record(run, parent=None, fingerprint='f', sources={}, clip_ids=[], project_id=None)
        reg.find(str(run))   # the real folder is accepted, so a refusal below is about the link
        alias = reg.root / 'alias'
        make(alias, run)
        try:
            reg.find(str(alias))
            failures.append(f'{kind}: RunRegistry.find accepted a {kind} standing in for a recorded run folder')
        except StageError:
            pass
    if failures:
        raise AssertionError('; '.join(failures))
    if not tested:
        raise Skip('; '.join(notes) or 'no kind of link could be made')
    return 'refused: ' + ', '.join(tested) + ' (output folder escape and run folder alias)' + ('; ' + '; '.join(notes) if notes else '')


@check('pipe_edge_cases')
def _pipe_edges(ctx):
    """What a pipe does at its edges: the writer ends early; the reader is gone; the reader stops listening. Each must end in an error or an
    empty answer within seconds, never a hang. FAILS on a hang or on a write that succeeds into a pipe nobody reads."""
    p = subprocess.Popen([PY, '-c', "import sys\nsys.stdout.buffer.write(b'z' * 10)\nsys.stdout.buffer.flush()"], stdout=subprocess.PIPE)  # leak-ok: reaped by _reap()
    try:
        t0 = time.monotonic()
        got = osdeps.read_exact(p.stdout.fileno(), 100, 8.0)
        waited = time.monotonic() - t0
        if got != b'' or waited > 5:
            raise AssertionError(f'the writer ended after 10 of 100 bytes: expected an empty answer at once, got {len(got)} bytes after {waited:.1f} s')
    finally:
        _reap(p)
    ov = osdeps.OverlayPipe('stdin')
    p = subprocess.Popen([PY, '-c', 'pass'], stdout=subprocess.DEVNULL, **ov.popen_kwargs())  # leak-ok: reaped by _reap()
    ov.started(p)
    try:
        p.wait(timeout=15)
        w = _Wrote(ov.write)
        if not w.finished_within(10):
            raise AssertionError('writing to a pipe whose reader has exited did not end within 10 s')
        if w.error is None:
            raise AssertionError(f'{w.written} bytes were accepted by a pipe whose reader has exited; an error was expected')
    finally:
        ov.close_all()
        _reap(p)
    ov = osdeps.OverlayPipe('stdin')
    p = subprocess.Popen([PY, '-c', 'import time; time.sleep(120)'], stdout=subprocess.DEVNULL, **ov.popen_kwargs())  # leak-ok: reaped by _reap()
    ov.started(p)
    try:
        w = _Wrote(ov.write)
        time.sleep(1.5)   # the child never reads, so the pipe fills and the writer blocks
        p.kill()
        p.wait(timeout=10)
        if not w.finished_within(10):
            raise AssertionError('a writer stayed blocked for 10 s after the reader was killed')
    finally:
        ov.close_all()
        _reap(p)
    return 'early end of input -> empty answer at once; write to a dead reader -> error; blocked writer freed when the reader is killed'


@check('paths_report', info=True)
def _paths(ctx):
    """Information only (shown as INFO, never counted as a pass): what this PC has, so the [verify on PC] defaults can be corrected."""
    def one(p):
        return f'{p} [{"found" if Path(p).exists() else "missing"}]'
    lib = osdeps.resolve_lib_path()
    red = [one(p) for p in osdeps.redline_candidates()]
    return ('modules ' + one(osdeps.resolve_modules()) + '; lib ' + (one(lib) if lib else 'n/a') + '; REDline ' + ' | '.join(red)
            + '; LUT ' + ' | '.join(one(p) for p in osdeps.lut_roots()) + '; caches ' + ' | '.join(one(p) for p in osdeps.cache_roots()))


# ---- runner -------------------------------------------------------------------------------------------------------
def select(only) -> set | None:
    """Validate a --only selection: every name must be a real check and the selection must not be empty."""
    if only is None:
        return None
    names = {n for n, _ in CHECKS}
    wanted = {n.strip() for n in only if n.strip()}
    if not wanted:
        raise UsageError('--only needs at least one check name. Names: ' + ', '.join(sorted(names)))
    unknown = sorted(wanted - names)
    if unknown:
        raise UsageError('unknown check name(s): ' + ', '.join(unknown) + '. Names: ' + ', '.join(sorted(names)))
    return wanted


def run(only=None, out=None, drive=None, resolve=False, keep=False) -> dict:
    only = select(only)
    if drive is not None and not Path(drive).is_dir():
        raise UsageError(f'--output-drive {drive!r} is not an existing folder')
    tmp_ctx = tempfile.TemporaryDirectory(prefix='proxymity-selftest-', ignore_cleanup_errors=True)
    tmp = Path(tmp_ctx.name)
    ctx = {'tmp': tmp, 'drive': Path(drive) if drive else tmp, 'resolve': resolve}
    rows = []
    for name, fn in CHECKS:
        if only and name not in only:
            continue
        t0 = time.monotonic()
        row = {'name': name, 'status': 'pass', 'detail': '', 'windows_only_skip': False}
        try:
            row['detail'] = fn(ctx) or ''
            if name in INFO_CHECKS:
                row['status'] = 'info'
        except Skip as exc:
            row.update(status='skip', detail=str(exc), windows_only_skip=exc.windows_only)
        except AssertionError as exc:
            row.update(status='fail', detail=str(exc))
        except Exception as exc:
            row.update(status='fail', detail=f'{type(exc).__name__}: {exc}')
        row['seconds'] = round(time.monotonic() - t0, 2)
        rows.append(row)
    summary = {s: sum(1 for r in rows if r['status'] == s) for s in ('pass', 'fail', 'skip', 'info')}
    result = {'when': time.strftime('%Y-%m-%d %H:%M:%S'), 'platform': platform.platform(), 'python': sys.version.split()[0], 'is_windows': osdeps.IS_WINDOWS,
              'summary': summary, 'skipped_windows_only': [r['name'] for r in rows if r['windows_only_skip']], 'checks': rows}
    if keep:
        result['temp_folder'] = str(tmp)
        tmp_ctx._finalizer.detach()   # leave the folder for inspection
    else:
        tmp_ctx.cleanup()
    path = Path(out) if out else Path.cwd() / time.strftime('windows-selftest-%Y%m%d-%H%M%S.json')
    path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding='utf-8')
    result['json_file'] = str(path)
    return result


def table(result: dict) -> str:
    lines = [f"{'check':<30} {'result':<6} {'sec':>5}  detail", '-' * 100]
    for r in result['checks']:
        detail = r['detail'].replace('\n', ' ')
        lines.append(f"{r['name']:<30} {r['status'].upper():<6} {r['seconds']:>5}  {detail[:150]}{'...' if len(detail) > 150 else ''}")
    s = result['summary']
    lines += ['-' * 100, f"{s['pass']} passed, {s['fail']} failed, {s['skip']} skipped, {s['info']} information only (INFO is not a pass)"
              + ('' if result['is_windows'] else ' (this is not Windows)')]
    if result['skipped_windows_only']:
        lines.append('Skipped because they need Windows: ' + ', '.join(result['skipped_windows_only']))
    lines.append('JSON file: ' + result['json_file'])
    return '\n'.join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='python -m proxymity.windows_selftest', description=__doc__.split('\n\n')[0])
    ap.add_argument('--out', help='JSON result file (default: windows-selftest-<time>.json in the current folder)')
    ap.add_argument('--output-drive', help='a folder on the drive proxies are written to (hard link and exFAT fallback check); default: a temporary folder')
    ap.add_argument('--resolve', action='store_true', help='also ask a running Resolve for its version (always on Windows)')
    ap.add_argument('--only', help='comma-separated check names (an unknown or empty selection is refused)')
    ap.add_argument('--keep', action='store_true', help='keep the temporary folder')
    args = ap.parse_args(argv)
    try:
        result = run(only=args.only.split(',') if args.only is not None else None, out=args.out, drive=args.output_drive, resolve=args.resolve, keep=args.keep)
    except UsageError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    print(table(result))
    if result['summary']['fail']:
        return 1
    if result['summary']['pass'] == 0:
        print('Nothing was verified: no check passed (all were skipped or information only).', file=sys.stderr)
        return 3
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
