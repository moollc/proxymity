"""Every operating-system difference in Proxymity lives here (macOS and Windows 10/11).

Rule: on macOS each function does exactly what the code did before the Windows port (same commands, same signals, same flock).
The Windows branches are chosen at CALL time from `IS_WINDOWS`, so tests can force them on a Mac with fakes; what a Mac cannot prove
(real Job Objects, msvcrt locks, PowerShell speech, real paths) is exercised by `python -m proxymity.windows_selftest` on a PC.

Windows facts that are not verified yet carry [verify on PC]; the self-test prints what it found so they can be corrected.
Named `osdeps`, not `platform`, so it never shadows the standard library module.
"""
from __future__ import annotations

import errno
import os
import select
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

IS_WINDOWS = sys.platform == 'win32'

# Windows process-creation flags and a few Win32 numbers, written out so this file imports on a Mac.
CREATE_NEW_PROCESS_GROUP = 0x00000200
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
CREATE_NO_WINDOW = 0x08000000
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
PROCESS_SET_QUOTA_TERMINATE = 0x0100 | 0x0001
CREATE_SUSPENDED = 0x00000004   # the child is created with its main thread stopped, so it cannot start anything before it is in its job

# Win32 error numbers (exc.winerror) of a failed os.link, written out because Python maps several of them to the same errno. [verify on PC]
# Each number must be confirmed on a real NTFS, exFAT, FAT32 and SMB volume with `python -m proxymity.windows_selftest --output-drive`.
_NO_LINK_WINERRORS = {1: 'ERROR_INVALID_FUNCTION', 17: 'ERROR_NOT_SAME_DEVICE', 50: 'ERROR_NOT_SUPPORTED', 87: 'ERROR_INVALID_PARAMETER',
                      120: 'ERROR_CALL_NOT_IMPLEMENTED'}   # "this volume cannot make hard links" [verify on PC]
_EXISTS_WINERRORS = {80: 'ERROR_FILE_EXISTS', 183: 'ERROR_ALREADY_EXISTS'}   # never a reason to fall back [verify on PC]
# Deliberately NOT in the set: 5 ERROR_ACCESS_DENIED and 32 ERROR_SHARING_VIOLATION (a real permission or sharing problem must be reported).

# ---------------------------------------------------------------------------------------------------------------------
# Environment variables that override a default (all optional)
ENV_RESOLVE_MODULES = 'PROXYMITY_RESOLVE_MODULES'   # folder holding DaVinciResolveScript.py
ENV_RESOLVE_API = 'RESOLVE_SCRIPT_API'              # Blackmagic's own variable: the Scripting folder
ENV_RESOLVE_LIB = 'RESOLVE_SCRIPT_LIB'              # Blackmagic's own variable: fusionscript.so / fusionscript.dll
ENV_REDLINE = 'PROXYMITY_REDLINE'
ENV_FONT = 'PROXYMITY_BURNIN_FONT'
ENV_PYTHON = 'PROXYMITY_PYTHON'

MAC_SCRIPTING = '/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting'
MAC_MODULES = MAC_SCRIPTING + '/Modules'
VOICE_NAME = 'Reed'


def _win_env(name: str, default: str) -> Path:
    return Path(os.environ.get(name) or default)


# ---------------------------------------------------------------------------------------------------------------------
# Resolve scripting, REDline, LUTs, caches, fonts, runner Python
def resolve_scripting_dir() -> Path:
    """The Developer/Scripting folder. RESOLVE_SCRIPT_API wins. Windows default: Blackmagic's README [verify on PC]."""
    env = os.environ.get(ENV_RESOLVE_API)
    if env:
        return Path(env)
    if IS_WINDOWS:
        return _win_env('PROGRAMDATA', r'C:\ProgramData') / 'Blackmagic Design' / 'DaVinci Resolve' / 'Support' / 'Developer' / 'Scripting'
    return Path(MAC_SCRIPTING)


def resolve_modules() -> str:
    """Folder that holds DaVinciResolveScript.py. Order: PROXYMITY_RESOLVE_MODULES, RESOLVE_SCRIPT_API/Modules, the OS default."""
    env = os.environ.get(ENV_RESOLVE_MODULES)
    if env:
        return env
    if os.environ.get(ENV_RESOLVE_API) or IS_WINDOWS:
        return str(resolve_scripting_dir() / 'Modules')
    return MAC_MODULES


def resolve_lib_path() -> Path | None:
    """fusionscript library. RESOLVE_SCRIPT_LIB wins. Windows default C:\\Program Files\\...\\fusionscript.dll [verify on PC].
    macOS: None (DaVinciResolveScript finds its own library there, exactly as before)."""
    env = os.environ.get(ENV_RESOLVE_LIB)
    if env:
        return Path(env)
    if IS_WINDOWS:
        return _win_env('PROGRAMFILES', r'C:\Program Files') / 'Blackmagic Design' / 'DaVinci Resolve' / 'fusionscript.dll'
    return None


_dll_dirs: list = []   # os.add_dll_directory handles must stay referenced for the life of the process (at most one)


def prepare_resolve_env() -> dict:
    """Before `import DaVinciResolveScript`: on Windows set RESOLVE_SCRIPT_API / RESOLVE_SCRIPT_LIB when the user has not, and let Python
    find the DLLs next to fusionscript.dll (Python 3.8+ ignores PATH for them) [verify on PC]. macOS: changes nothing."""
    out: dict = {}
    if not IS_WINDOWS:
        return out
    os.environ.setdefault(ENV_RESOLVE_API, str(resolve_scripting_dir()))
    lib = resolve_lib_path()
    if lib is not None:
        os.environ.setdefault(ENV_RESOLVE_LIB, str(lib))
        add = getattr(os, 'add_dll_directory', None)
        if add and lib.parent.is_dir() and not _dll_dirs:
            try:
                _dll_dirs.append(add(str(lib.parent)))
            except OSError:
                pass
    out[ENV_RESOLVE_API], out[ENV_RESOLVE_LIB] = os.environ[ENV_RESOLVE_API], os.environ.get(ENV_RESOLVE_LIB, '')
    return out


def redline_candidates() -> list[Path]:
    """Where REDline may be installed, best first. PROXYMITY_REDLINE (checked by the caller) overrides all of these."""
    if IS_WINDOWS:
        pf, pf86 = _win_env('PROGRAMFILES', r'C:\Program Files'), _win_env('PROGRAMFILES(X86)', r'C:\Program Files (x86)')
        found = shutil.which('REDline')
        return [pf / 'REDCINE-X PRO 64-bit' / 'REDline.exe', pf86 / 'REDCINE-X PRO 64-bit' / 'REDline.exe',   # [verify on PC]
                *([Path(found)] if found else [])]
    return [Path('/Applications/REDCINE-X Professional/REDCINE-X PRO.app/Contents/MacOS/REDline')]


def is_executable(path: Path) -> bool:
    if not path.is_file():
        return False
    if IS_WINDOWS:
        return path.suffix.lower() in ('.exe', '.com', '.bat', '.cmd')
    return os.access(path, os.X_OK)


def lut_roots() -> tuple[Path, ...]:
    if IS_WINDOWS:   # [verify on PC]
        return (_win_env('PROGRAMDATA', r'C:\ProgramData') / 'Blackmagic Design' / 'DaVinci Resolve' / 'Support' / 'LUT',
                _win_env('APPDATA', str(Path.home() / 'AppData' / 'Roaming')) / 'Blackmagic Design' / 'DaVinci Resolve' / 'Support' / 'LUT')
    return (Path('/Library/Application Support/Blackmagic Design/DaVinci Resolve/LUT'),
            Path.home() / 'Library/Application Support/Blackmagic Design/DaVinci Resolve/LUT')


def cache_roots() -> list[Path]:
    """Resolve's cache and proxy locations: an output folder inside one of these is refused."""
    if IS_WINDOWS:   # [verify on PC]
        local = _win_env('LOCALAPPDATA', str(Path.home() / 'AppData' / 'Local'))
        return [local / 'Blackmagic Design',
                _win_env('APPDATA', str(Path.home() / 'AppData' / 'Roaming')) / 'Blackmagic Design' / 'DaVinci Resolve',
                _win_env('PROGRAMDATA', r'C:\ProgramData') / 'Blackmagic Design' / 'DaVinci Resolve']
    return [Path.home() / 'Library/Caches/Blackmagic Design',
            Path.home() / 'Library/Caches/com.blackmagic-design.DaVinciResolve',
            Path.home() / 'Library/Application Support/Blackmagic Design/DaVinci Resolve']


def user_data_dir() -> Path:
    """Persistent per-user data, outside the replaceable application install."""
    if IS_WINDOWS:
        return _win_env('APPDATA', str(Path.home() / 'AppData' / 'Roaming')) / 'Proxymity'
    return Path.home() / 'Library' / 'Application Support' / 'Proxymity'


def font_candidates() -> tuple[Path, ...]:
    """Burn-in fonts in order of preference. The strict glyph check in burnin.py still decides whether a font is good enough."""
    extra = (Path(os.environ[ENV_FONT]),) if os.environ.get(ENV_FONT) else ()
    if IS_WINDOWS:
        fonts = _win_env('WINDIR', r'C:\Windows') / 'Fonts'
        return extra + (fonts / 'arial.ttf', fonts / 'consola.ttf', fonts / 'segoeui.ttf')
    return extra + (Path('/System/Library/Fonts/Supplemental/Arial Unicode.ttf'), Path('/System/Library/Fonts/Menlo.ttc'),
                    Path('/System/Library/Fonts/HelveticaNeue.ttc'))


def tool_dirs() -> list[str]:
    """Extra folders to search for ffmpeg/ffprobe when Resolve started us with a minimal PATH."""
    return [] if IS_WINDOWS else ['/opt/homebrew/bin', '/usr/local/bin']


def minimal_path() -> str:
    return r'C:\Windows\System32;C:\Windows' if IS_WINDOWS else '/usr/bin:/bin:/usr/sbin:/sbin'


def runner_python() -> str | None:
    """Use the configured interpreter if present; otherwise the caller uses its interpreter."""
    env = os.environ.get(ENV_PYTHON)
    if env and Path(env).is_file():
        return env
    return None


def default_output_dir() -> Path:
    movies = Path.home() / ('Videos' if IS_WINDOWS else 'Movies')
    return movies if movies.is_dir() else Path.home()


def reserved_name_fix(name: str) -> str:
    """Windows only: no trailing dots/spaces, and a reserved device name (CON, NUL, COM1, ...) with or without an extension gets a leading
    underscore. On macOS the name is returned untouched."""
    if not IS_WINDOWS or not name:
        return name
    name = name.rstrip(' .') or '_'
    stem = name.split('.', 1)[0].rstrip(' ').upper()
    if stem in _RESERVED:
        name = '_' + name
    return name


_RESERVED = {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(1, 10)), *(f'LPT{i}' for i in range(1, 10)), 'COM\u00b9', 'COM\u00b2', 'COM\u00b3',
             'LPT\u00b9', 'LPT\u00b2', 'LPT\u00b3'}


def same_or_inside(child: str, root: str) -> bool:
    """child is root or below it. Case-insensitive on Windows (normcase), unchanged on macOS."""
    child, root = os.path.normcase(child), os.path.normcase(root)
    return child == root or child.startswith(root.rstrip(os.sep) + os.sep)


# ---------------------------------------------------------------------------------------------------------------------
# psutil (Windows requirement; also used by tests on a Mac that has it)
def _psutil():
    import psutil
    return psutil


def _ps_errors(fn):
    """Run fn(psutil); psutil's own errors become the OSError family the callers already handle."""
    ps = _psutil()
    try:
        return fn(ps)
    except ps.NoSuchProcess as exc:
        raise ProcessLookupError(str(exc)) from exc
    except ps.AccessDenied as exc:
        raise PermissionError(str(exc)) from exc
    except ps.Error as exc:
        raise OSError(str(exc)) from exc


# ---------------------------------------------------------------------------------------------------------------------
# Launching: lower priority, own process group
def nice_prefix(level, *, absolute: bool = False) -> list[str]:
    """macOS: the `nice -n LEVEL` prefix (`/usr/bin/nice` when absolute), exactly as before. Windows: nothing; use launch_kwargs(nice=LEVEL)."""
    if IS_WINDOWS:
        return []
    return ['/usr/bin/nice' if absolute else 'nice', '-n', str(level)]


def launch_kwargs(*, group: bool = False, nice: int = 0) -> dict:
    """Popen keyword arguments. macOS: start_new_session for a group (nice is done by the prefix). Windows: creationflags for a new process
    group and below-normal priority (nice > 0)."""
    if IS_WINDOWS:
        flags = (CREATE_NEW_PROCESS_GROUP if group else 0) | (BELOW_NORMAL_PRIORITY_CLASS if int(nice) > 0 else 0)
        return {'creationflags': flags} if flags else {}
    return {'start_new_session': True} if group else {}


# ---------------------------------------------------------------------------------------------------------------------
# Job Objects (Windows): kill a whole process tree, also when the owner dies
class JobObject:
    """A Windows Job Object with kill-on-close. Everything a member starts joins the job. Closing the last handle (or the owner dying)
    ends every member. `kernel32` is injectable so the logic runs on a Mac with a fake."""

    def __init__(self, kernel32=None):
        self.k = kernel32 if kernel32 is not None else _kernel32()
        self.handle = None
        self._setup()

    def _setup(self) -> None:
        import ctypes
        from ctypes import wintypes
        k = self.k
        for name, res, args in (('CreateJobObjectW', wintypes.HANDLE, [wintypes.LPVOID, wintypes.LPCWSTR]),
                                ('SetInformationJobObject', wintypes.BOOL, [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]),
                                ('AssignProcessToJobObject', wintypes.BOOL, [wintypes.HANDLE, wintypes.HANDLE]),
                                ('TerminateJobObject', wintypes.BOOL, [wintypes.HANDLE, wintypes.UINT]),
                                ('OpenProcess', wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]),
                                ('CloseHandle', wintypes.BOOL, [wintypes.HANDLE])):
            fn = getattr(k, name)
            try:
                fn.restype, fn.argtypes = res, args
            except AttributeError:
                pass
        handle = k.CreateJobObjectW(None, None)
        if not handle:
            raise OSError('CreateJobObjectW failed')
        info = _extended_limit_information()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k.SetInformationJobObject(handle, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)):
            k.CloseHandle(handle)
            raise OSError('SetInformationJobObject failed')
        self.handle = handle

    def assign(self, pid: int) -> None:
        h = self.k.OpenProcess(PROCESS_SET_QUOTA_TERMINATE, False, int(pid))
        if not h:
            raise OSError(f'OpenProcess failed for {pid} ({_last_error()})')
        try:
            if not self.k.AssignProcessToJobObject(self.handle, h):
                raise OSError(f'AssignProcessToJobObject failed for {pid} ({_last_error()})')
        finally:
            self.k.CloseHandle(h)

    def terminate(self, exit_code: int = 1) -> None:
        """End every member. Raises OSError when Windows says it did not (the Win32 result is checked, not assumed)."""
        if self.handle and not self.k.TerminateJobObject(self.handle, exit_code):
            raise OSError(f'TerminateJobObject failed ({_last_error()})')

    def close(self) -> None:
        h, self.handle = self.handle, None
        if h:
            self.k.CloseHandle(h)


def _kernel32():
    import ctypes
    return ctypes.WinDLL('kernel32', use_last_error=True)   # exists on Windows only


def _last_error() -> str:
    import ctypes
    getter = getattr(ctypes, 'get_last_error', None)   # Windows only
    return f'Windows error {getter()}' if getter else 'Windows error unknown'


def _extended_limit_information():
    import ctypes
    from ctypes import c_int64, c_size_t, c_ulonglong, c_uint32

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, c_ulonglong) for n in ('ReadOperationCount', 'WriteOperationCount', 'OtherOperationCount',
                                               'ReadTransferCount', 'WriteTransferCount', 'OtherTransferCount')]

    class BASIC(ctypes.Structure):
        _fields_ = [('PerProcessUserTimeLimit', c_int64), ('PerJobUserTimeLimit', c_int64), ('LimitFlags', c_uint32),
                    ('MinimumWorkingSetSize', c_size_t), ('MaximumWorkingSetSize', c_size_t), ('ActiveProcessLimit', c_uint32),
                    ('Affinity', c_size_t), ('PriorityClass', c_uint32), ('SchedulingClass', c_uint32)]

    class EXTENDED(ctypes.Structure):
        _fields_ = [('BasicLimitInformation', BASIC), ('IoInfo', IO_COUNTERS), ('ProcessMemoryLimit', c_size_t),
                    ('JobMemoryLimit', c_size_t), ('PeakProcessMemoryUsed', c_size_t), ('PeakJobMemoryUsed', c_size_t)]
    return EXTENDED()


_jobs: dict[int, JobObject] = {}   # pid -> its job; pruned on every adopt() and on release() (bounded by live processes)


def _prune_jobs() -> None:
    for pid in [p for p in _jobs if not _pid_exists(p)]:
        release(pid)


class JobError(OSError):
    """A child could not be put under its Job Object. It has been stopped; the caller must not carry on with it (fail closed)."""


def _stop_failed_child(proc) -> None:
    """Kill and reap a child we will not use, and close the pipe ends we gave it. Never raises."""
    try:
        proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=5)
    except Exception:
        pass
    for stream in (getattr(proc, 'stdin', None), getattr(proc, 'stdout', None), getattr(proc, 'stderr', None)):
        try:
            if stream:
                stream.close()
        except Exception:
            pass


def _resume_new(pid: int) -> None:
    """Let a child created with CREATE_SUSPENDED start running (psutil: NtResumeProcess) [verify on PC]."""
    _ps_errors(lambda ps: ps.Process(pid).resume())


def _attach(proc, what: str, resume: bool) -> None:
    """Put proc in a new kill-on-close Job Object (and, for a suspended child, start it afterwards). Any failure: the job handle is closed, the
    child is killed and reaped, and JobError says so in plain words."""
    _prune_jobs()
    job = None
    try:
        job = JobObject()
        job.assign(proc.pid)
        _jobs[proc.pid] = job
        if resume:
            _resume_new(proc.pid)
    except Exception as exc:
        _jobs.pop(proc.pid, None)
        if job is not None:
            try:
                job.terminate()
            except OSError:
                pass
            job.close()
        _stop_failed_child(proc)
        raise JobError(f'Could not start {what} under Windows process control ({exc}). It was stopped; nothing was left running.') from exc


def spawn_owned(argv, *, what: str = 'the process', **kw):
    """subprocess.Popen(argv, **kw), but on Windows the child is created SUSPENDED, put in a kill-on-close Job Object, and only then started, so
    it cannot start a grandchild that escapes the job, and nothing it starts can outlive us. If the job cannot be made the child is killed and
    JobError (an OSError) is raised. macOS: exactly Popen (the new session / process group does this job there)."""
    if not IS_WINDOWS:
        return subprocess.Popen(argv, **kw)  # leak-ok: handed to the caller, who owns it
    kw['creationflags'] = int(kw.get('creationflags') or 0) | CREATE_SUSPENDED
    proc = subprocess.Popen(argv, **kw)  # leak-ok: handed to the caller, or killed and reaped by _attach on failure
    _attach(proc, what, resume=True)
    return proc


def adopt(proc, what: str = 'the process') -> bool:
    """Windows: put an ALREADY RUNNING child in a kill-on-close Job Object. Prefer spawn_owned: a child that has already started a grandchild
    cannot take it into the job, so this is only for processes we did not start. A failure stops the child and raises JobError (it is never
    ignored). macOS: nothing to do (returns False). Returns True when a job was made."""
    if not IS_WINDOWS:
        return False
    _attach(proc, what, resume=False)
    return True


def release(pid: int) -> None:
    job = _jobs.pop(pid, None)
    if job is not None:
        job.close()


# ---------------------------------------------------------------------------------------------------------------------
# Signalling: one process, or a whole group/tree
def _pid_exists(pid: int) -> bool:
    return _psutil().pid_exists(pid)


_POSIX_SIGNALS = {'stop': 'SIGSTOP', 'cont': 'SIGCONT', 'term': 'SIGTERM', 'kill': 'SIGKILL'}


def _tree(ps, pid: int):
    root = ps.Process(pid)
    return [root, *root.children(recursive=True)]


def group_signal(pid: int, how: str) -> None:
    """how: 'stop' | 'cont' | 'term' | 'kill' for the group led by pid (macOS: killpg) or the process tree under pid (Windows: Job Object for
    kill, else psutil on the process and its descendants). Windows 'term' is a hard stop: there is no gentler signal there."""
    if not IS_WINDOWS:
        os.killpg(pid, getattr(signal, _POSIX_SIGNALS[how]))
        return
    job = _jobs.get(pid)
    if how == 'kill' and job is not None:
        try:
            job.terminate()
            return
        except OSError:
            pass   # Windows said the job was not ended: fall through and end the tree process by process

    def act(ps):
        for p in _tree(ps, pid):
            try:
                {'stop': p.suspend, 'cont': p.resume, 'term': p.terminate, 'kill': p.kill}[how]()
            except ps.NoSuchProcess:
                pass
    _ps_errors(act)


def group_led_by(pid: int) -> bool:
    """True when pid leads its own group/tree (we started it that way). Never raises."""
    if not IS_WINDOWS:
        try:
            return os.getpgid(pid) == pid
        except ProcessLookupError:
            return False
    return _pid_exists(pid)


def suspend_process(pid: int) -> None:
    """Stand one process still in place (the pause). Raises OSError when it cannot."""
    if not IS_WINDOWS:
        os.kill(pid, signal.SIGSTOP)
        return
    _ps_errors(lambda ps: ps.Process(pid).suspend())


def resume_process(pid: int) -> None:
    if not IS_WINDOWS:
        os.kill(pid, signal.SIGCONT)
        return
    _ps_errors(lambda ps: ps.Process(pid).resume())


def send_signal(pid: int, how: str) -> None:
    """One process: how is 'term' or 'kill'. Raises ProcessLookupError / PermissionError like os.kill."""
    if not IS_WINDOWS:
        os.kill(pid, signal.SIGTERM if how == 'term' else signal.SIGKILL)
        return
    _ps_errors(lambda ps: (ps.Process(pid).terminate if how == 'term' else ps.Process(pid).kill)())


def terminate_group_now() -> None:
    """For the supervisor's last line: end our own group (macOS killpg of our group) or every job we made (Windows), then this process."""
    if not IS_WINDOWS:
        os.killpg(os.getpgrp(), signal.SIGKILL)
        return
    for pid in list(_jobs):
        job = _jobs.get(pid)
        if job is not None:
            try:
                job.terminate()
            except OSError:
                pass   # the exit below closes every job handle, and kill-on-close ends the members
    os._exit(0)


def exec_replace(argv: list[str]) -> int:
    """macOS: os.execv (same pid, never returns). Windows has no exec: run the program, wait, and hand back its exit code. stdin is given
    explicitly (a worker never reads it) because Python on Windows only passes the redirected output handles on when at least one is redirected."""
    if not IS_WINDOWS:
        os.execv(argv[0], argv)
    return subprocess.call(argv, stdin=subprocess.DEVNULL)


def utf8_env() -> dict:
    """Windows: environment values that make a child Python read and write text as UTF-8 (its default there is the legacy code page, which would
    mangle non-ASCII clip names in the JSON protocol, manifests and reports). macOS: nothing to add. Every place that starts a Python child
    (supervisor, worker, and the Windows host that starts the supervisor) merges this in."""
    return {'PYTHONUTF8': '1', 'PYTHONIOENCODING': 'utf-8'} if IS_WINDOWS else {}


def parent_alive(parent_pid: int, identity: str | None = None) -> bool:
    """macOS: the parent is still our parent (a dead parent re-parents us). Windows keeps the old pid, so ask whether THAT process lives:
    pid and creation time (identity, from win_identity taken at start), so a new process that reused the pid does not look like the parent.
    Without an identity (it could not be read at start) only the pid is checked."""
    if not IS_WINDOWS:
        return os.getppid() == parent_pid
    try:
        return _pid_exists(parent_pid) if identity is None else win_alive(parent_pid, identity)
    except Exception:   # psutil missing or broken: never kill ourselves for a failed check
        return True


# ---------------------------------------------------------------------------------------------------------------------
# Process listing for proc_tree (identity = a string that changes if a pid is reused)
def _ident(create_time) -> str | None:
    """Full-precision identity of a process: its creation time as Python prints the float (no rounding). None when Windows gave none."""
    if not create_time:
        return None
    return repr(float(create_time))


def win_table() -> dict[int, tuple[int, str]]:
    """pid -> (ppid, identity). A process whose creation time cannot be read has no identity and is left out: it is never signalled."""
    rows = {}
    for p in _psutil().process_iter(['pid', 'ppid', 'create_time']):
        info = p.info
        ident = _ident(info.get('create_time'))
        if info.get('pid') is not None and info.get('ppid') is not None and ident is not None:
            rows[info['pid']] = (info['ppid'], ident)
    return rows


def win_scan(needle: str, tab: dict, env: bool) -> dict[int, str]:
    """Live non-zombie processes whose environment (env=True) or command line contains needle."""
    found = {}
    ps = _psutil()
    for p in ps.process_iter():
        try:
            pid = p.pid
            if pid not in tab or p.status() == ps.STATUS_ZOMBIE:
                continue
            text = ' '.join(f'{k}={v}' for k, v in p.environ().items()) if env else ' '.join(p.cmdline())
        except (ps.Error, OSError):
            continue
        if needle in text:
            found[pid] = tab[pid][1]
    return found


def win_identity(pid: int) -> str | None:
    """The process's identity, or None when it is gone or Windows gave no creation time (callers refuse None)."""
    try:
        return _ident(_psutil().Process(pid).create_time())
    except Exception:
        return None


def win_alive(pid: int, ident: str | None) -> bool:
    if ident is None:
        return False
    ps = _psutil()
    try:
        p = ps.Process(pid)
        return _ident(p.create_time()) == ident and p.status() != ps.STATUS_ZOMBIE
    except ps.Error:
        return False


# ---------------------------------------------------------------------------------------------------------------------
# What Resolve and the machine are doing (pace.py)
def find_resolve_pid() -> int | None:
    """Windows: the Resolve.exe process. (macOS keeps pace.py's pgrep.)"""
    ps = _psutil()
    for p in ps.process_iter(['pid', 'name']):
        if (p.info.get('name') or '').lower() == 'resolve.exe':
            return p.info['pid']
    return None


def cpu_seconds(pid: int) -> float | None:
    try:
        t = _psutil().Process(pid).cpu_times()
        return float(t.user + t.system)
    except Exception:
        return None


def power_status() -> tuple[str, int | None]:
    """Windows: ('ac' | 'battery', percent). No battery, or psutil missing, counts as mains."""
    try:
        b = _psutil().sensors_battery()
    except Exception:
        return ('ac', None)
    if b is None:
        return ('ac', None)
    return ('ac' if b.power_plugged else 'battery', int(b.percent))


def children_cpu_seconds() -> float:
    """CPU seconds used so far by finished child processes of this process. Windows has no such counter: 0.0 (an informational field)."""
    if IS_WINDOWS:
        return 0.0
    import resource
    r = resource.getrusage(resource.RUSAGE_CHILDREN)
    return r.ru_utime + r.ru_stime


# ---------------------------------------------------------------------------------------------------------------------
# Run lock
def _msvcrt():
    import msvcrt
    return msvcrt


def try_lock(fh) -> bool:
    """Take an exclusive, non-blocking lock on the open file; False when someone else holds it. It is released when the file is closed.
    macOS: fcntl.flock (as before). Windows: msvcrt.locking on the first byte."""
    if IS_WINDOWS:
        ms = _msvcrt()
        fh.seek(0)
        try:
            ms.locking(fh.fileno(), ms.LK_NBLCK, 1)
            return True
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EDEADLK, errno.EAGAIN):
                return False
            raise
    import fcntl
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


# ---------------------------------------------------------------------------------------------------------------------
# Burn-in overlay transport: how the drawn frames reach ffmpeg's second input
class OverlayPipe:
    """route 'fd' (macOS, as before): an os.pipe() whose read end is passed to ffmpeg as `pipe:<fd>`.
    route 'stdin' (Windows): ffmpeg reads the frames from its standard input (`pipe:0`) and we write to the child's stdin pipe. Chosen because
    Windows cannot pass an arbitrary descriptor to a child, a named pipe needs a security descriptor and a connect handshake, and stdin
    works with plain subprocess; the encoder already runs with -nostdin, which only turns off the key-press reader and does not stop a
    `pipe:0` input. Anything else that wanted ffmpeg's stdin must not be used with this route."""

    def __init__(self, route: str | None = None):
        self.route = route or os.environ.get('PROXYMITY_OVERLAY_ROUTE') or ('stdin' if IS_WINDOWS else 'fd')   # the variable is for tests and diagnosis
        self.read_fd = self.write_fd = -1
        self._proc = None
        if self.route == 'fd':
            self.read_fd, self.write_fd = os.pipe()   # leak-ok: both ends are closed by started(), close_writer() and close_all()

    def argv(self, argv: list[str], token: str) -> list[str]:
        value = str(self.read_fd) if self.route == 'fd' else '0'
        return [a.replace(token, value) for a in argv]

    def popen_kwargs(self) -> dict:
        if self.route == 'fd':
            return {'pass_fds': (self.read_fd,), 'close_fds': True}
        return {'stdin': subprocess.PIPE, 'close_fds': True}

    def started(self, proc) -> None:
        """Call right after Popen: the parent's copy of the read end is no longer needed."""
        if self.route == 'fd':
            os.close(self.read_fd)
            self.read_fd = -1
        else:
            self._proc = proc

    def write(self, data) -> int:
        if self.route == 'fd':
            return os.write(self.write_fd, data)
        return os.write(self._proc.stdin.fileno(), data)

    def close_writer(self) -> None:
        if self.route == 'fd':
            fd, self.write_fd = self.write_fd, -1
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
        elif self._proc is not None and self._proc.stdin is not None:
            try:
                self._proc.stdin.close()
            except OSError:
                pass

    def close_all(self) -> None:
        """Error path: close whatever is still open."""
        if self.read_fd >= 0:
            try:
                os.close(self.read_fd)
            except OSError:
                pass
            self.read_fd = -1
        self.close_writer()


# ---------------------------------------------------------------------------------------------------------------------
# Publishing without replacing
def no_hardlink_errnos() -> set[int]:
    """errno values meaning 'this drive cannot make hard links' (exFAT/FAT). Windows adds EINVAL (ERROR_INVALID_FUNCTION) and ENOSYS
    [verify on PC]. EACCES is not here: it is also a real permission or sharing problem, which must be reported. Use hardlink_unsupported(),
    which also reads winerror on Windows."""
    base = {errno.ENOTSUP, errno.EOPNOTSUPP, errno.EPERM, errno.EMLINK, errno.EXDEV}
    return base | ({errno.EINVAL, errno.ENOSYS} if IS_WINDOWS else set())


def hardlink_unsupported(exc: OSError) -> bool:
    """Did os.link fail because this drive cannot make hard links (so the fallback may run)? A file that already exists is never that.
    macOS: the errno set as before. Windows: the Win32 code (exc.winerror) decides when there is one, because Python maps codes 1, 50 and 87
    to EINVAL, and 5 (access denied) and 32 (sharing violation) to EACCES, which would hide real problems [verify on PC]."""
    if isinstance(exc, FileExistsError):
        return False
    if IS_WINDOWS:
        win = getattr(exc, 'winerror', None)
        if win in _EXISTS_WINERRORS:
            return False
        if win is not None:
            return win in _NO_LINK_WINERRORS
    return exc.errno in no_hardlink_errnos()


PUBLISH_ATTEMPTS = 5   # Windows only: a virus scanner or the search indexer can hold a new file for a moment (PermissionError); retried, never forever


def publish_exclusive(staged: Path, final: Path, move_fallback: bool = False) -> str:
    """Make `final` appear whole and never replace a file. Returns 'link' (hard link: atomic and exclusive; `staged` stays as evidence).
    On a drive without hard links (exFAT/FAT): by default 'copy' (the bytes go to a hidden temporary name beside `final`, are flushed, and
    only then get the final name by one rename; `staged` is kept). With move_fallback=True, 'rename': `staged` is moved into place instead, so
    a big proxy is never written twice (the proxies and reels publish this way, through encode.publish_no_replace). On Windows a PermissionError
    (a scanner or indexer holding the file) is retried PUBLISH_ATTEMPTS times before it is raised. A crash leaves at most a hidden temporary
    file, never a partial file under the final name. Raises FileExistsError when final exists."""
    for attempt in range(PUBLISH_ATTEMPTS - 1):
        try:
            return _publish_once(staged, final, move_fallback)
        except PermissionError:
            if not IS_WINDOWS:
                raise
            time.sleep(0.1 * (attempt + 1))
    return _publish_once(staged, final, move_fallback)   # the last attempt reports its own error


def _publish_once(staged: Path, final: Path, move_fallback: bool) -> str:
    try:
        os.link(staged, final)
        return 'link'
    except FileExistsError:
        raise
    except OSError as exc:
        if not hardlink_unsupported(exc):
            raise
    return _publish_by_move(staged, final) if move_fallback else _publish_by_copy(staged, final)


def _publish_by_move(staged: Path, final: Path) -> str:
    # The same rule the proxies always used: an existence check, then one rename. Windows refuses to rename over an existing name by itself.
    if final.exists() or final.is_symlink():
        raise FileExistsError(errno.EEXIST, 'File exists', str(final))
    os.rename(staged, final)
    return 'rename'


def _publish_by_copy(staged: Path, final: Path) -> str:
    tmp = final.with_name(f'.{final.name}.{uuid.uuid4().hex}.publishing')
    lock_path = final.with_name(f'.{final.name}.publish-lock')
    held = False
    try:
        with staged.open('rb') as src, tmp.open('xb') as dst:
            shutil.copyfileobj(src, dst)
            dst.flush()
            os.fsync(dst.fileno())
        with lock_path.open('ab') as lock:   # the lock is released when its file closes, also if we die
            if not try_lock(lock):
                raise FileExistsError(errno.EEXIST, 'another publication of this file is in progress', str(final))
            held = True
            if final.exists() or final.is_symlink():
                raise FileExistsError(errno.EEXIST, 'File exists', str(final))
            os.rename(tmp, final)   # atomic; Windows raises FileExistsError by itself when final exists
        return 'copy'
    finally:
        for leftover in ([tmp, lock_path] if held else [tmp]):   # our own hidden temporary file, and our own lock file (anyone locking it later sees final exists)
            try:
                leftover.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------------------------------------------------------------
# Reading a pipe with a time limit (preview frames)
def _peek_available(fd: int) -> int:
    """Windows: bytes waiting in an anonymous pipe, without blocking (PeekNamedPipe)."""
    import ctypes
    import msvcrt
    from ctypes import wintypes
    avail = wintypes.DWORD(0)
    ok = ctypes.windll.kernel32.PeekNamedPipe(wintypes.HANDLE(msvcrt.get_osfhandle(fd)), None, 0, None, ctypes.byref(avail), None)
    if not ok:
        raise BrokenPipeError('pipe closed')
    return avail.value


def read_exact(fd: int, size: int, timeout: float, *, peek=None) -> bytes:
    """Exactly `size` bytes from a pipe within `timeout` seconds, else b'' (also b'' when the pipe ends early).
    macOS: select + read, as before. Windows: select does not work on pipes, so poll for waiting bytes (`peek` is injectable)."""
    chunks, got = [], 0
    end = time.monotonic() + timeout
    peek = peek or _peek_available
    while got < size:
        left = end - time.monotonic()
        if IS_WINDOWS or peek is not _peek_available:
            if left <= 0:
                return b''
            try:
                avail = peek(fd)
            except (BrokenPipeError, OSError):
                return b''
            if avail <= 0:
                time.sleep(min(0.005, left))
                continue
            chunk = os.read(fd, min(avail, size - got))
        else:
            if left <= 0 or not select.select([fd], [], [], left)[0]:
                return b''
            chunk = os.read(fd, size - got)
        if not chunk:
            return b''
        chunks.append(chunk)
        got += len(chunk)
    return b''.join(chunks)


# ---------------------------------------------------------------------------------------------------------------------
# Voice, dialogs, opening a folder
def speak_command(text: str, who: str = VOICE_NAME) -> tuple[list[str], dict]:
    """(argv, extra Popen keyword arguments) that say `text` aloud. The text is an argument or an environment value, never part of the
    command string. macOS: announce in the user's voice, else say (unchanged). Windows: PowerShell System.Speech; if PowerShell or the
    speech assembly is missing the process just ends silently. SPEAK=0 is checked by the callers."""
    if IS_WINDOWS:
        script = ('try { Add-Type -AssemblyName System.Speech; '
                  '(New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak($env:PROXYMITY_SPEAK_TEXT) } catch { }')
        return (['powershell.exe', '-NoProfile', '-NonInteractive', '-WindowStyle', 'Hidden', '-Command', script],
                {'env': {**os.environ, 'PROXYMITY_SPEAK_TEXT': text}, 'creationflags': CREATE_NO_WINDOW})
    return (['/bin/sh', '-c', f'if command -v announce >/dev/null 2>&1; then announce {who} "$1" || true; else say "$1" || true; fi', 'sh', text],
            {'start_new_session': True})


def choose_folder(prompt: str) -> str:
    """Folder chooser for the classic launcher. '' when cancelled or unavailable."""
    if IS_WINDOWS:
        # UTF-8 on both sides: PowerShell writes its redirected output in UTF-8 (no byte-order mark) and we decode the bytes as UTF-8, so a
        # folder name outside the legacy code page survives [verify on PC].
        script = ('[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false); '
                  'Add-Type -AssemblyName System.Windows.Forms; $d = New-Object System.Windows.Forms.FolderBrowserDialog; '
                  '$d.Description = $env:PROXYMITY_PROMPT; if ($d.ShowDialog() -eq "OK") { [Console]::Out.Write($d.SelectedPath) }')
        try:
            out = subprocess.run(['powershell.exe', '-NoProfile', '-STA', '-Command', script], capture_output=True, check=False,
                                 env={**os.environ, 'PROXYMITY_PROMPT': prompt}, creationflags=CREATE_NO_WINDOW)
        except OSError:
            return ''
        return out.stdout.decode('utf-8', 'replace').strip() if out.returncode == 0 else ''
    script = 'POSIX path of (choose folder with prompt "' + prompt.replace('"', '') + '")'
    result = subprocess.run(['osascript', '-e', script], capture_output=True, text=True, check=False)
    return result.stdout.strip() if result.returncode == 0 else ''


def open_path(path) -> None:
    """Show a file or folder in the system's file manager / default app."""
    if not path or not Path(path).exists():
        return
    if IS_WINDOWS:
        os.startfile(str(path))  # type: ignore[attr-defined]  (Windows only)
        return
    subprocess.Popen(['open', str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # leak-ok: hands the path to the system and returns
