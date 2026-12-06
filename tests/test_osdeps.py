"""The operating-system layer (proxymity/osdeps.py).

Part 1 runs on whatever OS this is and checks that macOS behaviour is exactly what it was before the Windows port.
Part 2 forces IS_WINDOWS on (a fake psutil, a fake msvcrt, a fake kernel32) and runs every Windows branch on the Mac; with a real psutil
installed, the tree and pause tests also run against real processes through psutil. Real Windows behaviour (Job Objects, msvcrt locks,
PowerShell) is only proved by `python -m proxymity.windows_selftest` on a PC.
"""
import errno
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path, PureWindowsPath
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'native'))

from proxymity import osdeps  # noqa: E402

REAL_WINDOWS = osdeps.IS_WINDOWS
PY = sys.executable
SLEEP = [PY, '-c', 'import time; time.sleep(60)']


def force_windows():
    return mock.patch.object(osdeps, 'IS_WINDOWS', True)


class FakeProcess:
    def __init__(self, ps, pid, ppid=1, create=1000.0, name='x.exe', env=None, cmd=None, parent=None):
        self.ps, self.pid, self.ppid_, self._create, self.name_ = ps, pid, ppid, create, name
        self._env, self._cmd, self.children_ = env or {}, cmd or [name], []
        self.status_ = 'running'
        self.info = {}

    def children(self, recursive=False):
        out = []
        for c in self.children_:
            out.append(c)
            if recursive:
                out += c.children(recursive=True)
        return out

    def _act(self, what):
        if self.pid in self.ps.denied:
            raise self.ps.AccessDenied(self.pid)
        self.ps.calls.append((what, self.pid))
        if what in ('terminate', 'kill'):
            self.ps.procs.pop(self.pid, None)

    def suspend(self): self._act('suspend')
    def resume(self): self._act('resume')
    def terminate(self): self._act('terminate')
    def kill(self): self._act('kill')
    def create_time(self): return self._create
    def status(self): return self.status_
    def environ(self): return dict(self._env)
    def cmdline(self): return list(self._cmd)
    def cpu_times(self): return mock.Mock(user=2.5, system=0.5)
    def nice(self): return 16384


class FakePsutil:
    STATUS_ZOMBIE = 'zombie'
    BELOW_NORMAL_PRIORITY_CLASS = 16384

    class Error(Exception):
        pass

    class NoSuchProcess(Error):
        pass

    class AccessDenied(Error):
        pass

    def __init__(self):
        self.procs, self.calls, self.denied, self.battery = {}, [], set(), None

    def add(self, pid, ppid=1, **kw):
        p = FakeProcess(self, pid, ppid, **kw)
        self.procs[pid] = p
        parent = self.procs.get(ppid)
        if parent:
            parent.children_.append(p)
        return p

    def Process(self, pid):
        if pid not in self.procs:
            raise self.NoSuchProcess(pid)
        return self.procs[pid]

    def pid_exists(self, pid): return pid in self.procs

    def process_iter(self, attrs=None):
        for p in list(self.procs.values()):
            p.info = {'pid': p.pid, 'ppid': p.ppid_, 'create_time': p._create, 'name': p.name_}
            yield p

    def sensors_battery(self): return self.battery


def fake_world():
    ps = FakePsutil()
    ps.add(os.getppid(), 1, name='parent.exe')   # an older test's backend watchdog thread asks osdeps.parent_alive(our real parent): it must still be alive here
    root = ps.add(100, 1, name='backend.exe')
    ps.add(101, 100, name='ffmpeg.exe', env={'PROXYMITY_OWNED_TAG': 'abc123', 'A': 'b'}, cmd=['ffmpeg.exe', '-i', 'C:\\run\\folder\\x.mov'])
    ps.add(102, 101, name='grandchild.exe')
    ps.add(200, 1, name='Resolve.exe')
    return ps, root


# =====================================================================================================================
@unittest.skipIf(REAL_WINDOWS, 'macOS behaviour; the Windows branches are tested below and by the self-test')
class MacBehaviourUnchanged(unittest.TestCase):
    def test_nice_prefix_and_launch_kwargs_are_what_they_were(self):
        self.assertEqual(osdeps.nice_prefix(10), ['nice', '-n', '10'])
        self.assertEqual(osdeps.nice_prefix(0), ['nice', '-n', '0'])
        self.assertEqual(osdeps.nice_prefix('10', absolute=True), ['/usr/bin/nice', '-n', '10'])
        self.assertEqual(osdeps.launch_kwargs(), {})
        self.assertEqual(osdeps.launch_kwargs(nice=10), {})
        self.assertEqual(osdeps.launch_kwargs(group=True, nice=10), {'start_new_session': True})

    def test_speak_command_is_the_old_shell_line(self):
        argv, extra = osdeps.speak_command('hello "there"')
        self.assertEqual(argv[:2], ['/bin/sh', '-c'])
        self.assertEqual(argv[2], 'if command -v announce >/dev/null 2>&1; then announce Reed "$1" || true; else say "$1" || true; fi')
        self.assertEqual(argv[3:], ['sh', 'hello "there"'])
        self.assertEqual(extra, {'start_new_session': True})

    def test_paths_and_names_are_the_old_ones(self):
        with mock.patch.dict(os.environ):
            for k in (osdeps.ENV_RESOLVE_MODULES, osdeps.ENV_RESOLVE_API, osdeps.ENV_RESOLVE_LIB, osdeps.ENV_FONT):
                os.environ.pop(k, None)
            self.assertEqual(osdeps.resolve_modules(), '/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting/Modules')
            self.assertIsNone(osdeps.resolve_lib_path())
            before = dict(os.environ)
            self.assertEqual(osdeps.prepare_resolve_env(), {})
            self.assertEqual(dict(os.environ), before)   # nothing is set on a Mac
            self.assertEqual([p.name for p in osdeps.font_candidates()], ['Arial Unicode.ttf', 'Menlo.ttc', 'HelveticaNeue.ttc'])
        self.assertEqual(osdeps.lut_roots()[0], Path('/Library/Application Support/Blackmagic Design/DaVinci Resolve/LUT'))
        self.assertEqual(osdeps.cache_roots()[0], Path.home() / 'Library/Caches/Blackmagic Design')
        self.assertEqual(osdeps.redline_candidates(), [Path('/Applications/REDCINE-X Professional/REDCINE-X PRO.app/Contents/MacOS/REDline')])
        self.assertEqual(osdeps.tool_dirs(), ['/opt/homebrew/bin', '/usr/local/bin'])
        self.assertEqual(osdeps.reserved_name_fix('CON'), 'CON')
        self.assertEqual(osdeps.reserved_name_fix('clip.'), 'clip.')

    def test_resolve_modules_env_precedence(self):
        with mock.patch.dict(os.environ, {osdeps.ENV_RESOLVE_API: '/api'}):
            os.environ.pop(osdeps.ENV_RESOLVE_MODULES, None)
            self.assertEqual(osdeps.resolve_modules(), str(Path('/api') / 'Modules'))
            os.environ[osdeps.ENV_RESOLVE_MODULES] = '/mods'
            self.assertEqual(osdeps.resolve_modules(), '/mods')

    def test_font_override_comes_first(self):
        with mock.patch.dict(os.environ, {osdeps.ENV_FONT: '/x/my.ttf'}):
            self.assertEqual(osdeps.font_candidates()[0], Path('/x/my.ttf'))

    def test_run_lock_is_flock_held_once_and_refused_twice(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'lock'
            with path.open('a') as a:
                self.assertTrue(osdeps.try_lock(a))
                for _ in range(2):
                    with path.open('a') as b:
                        self.assertFalse(osdeps.try_lock(b))
            with path.open('a') as c:
                self.assertTrue(osdeps.try_lock(c))

    def test_encode_refuses_a_locked_run(self):
        from proxymity import encode
        from proxymity.common import StageError
        with tempfile.TemporaryDirectory() as d:
            with (Path(d) / '.proxymity.lock').open('a') as held:
                self.assertTrue(osdeps.try_lock(held))
                with self.assertRaises(StageError) as cm:
                    encode.run_job({}, Path(d))
                self.assertIn('already locked', str(cm.exception))

    def test_publish_exclusive_links_then_copies_without_replacing(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / 's').write_bytes(b'one')
            self.assertEqual(osdeps.publish_exclusive(d / 's', d / 'a'), 'link')
            self.assertEqual(os.stat(d / 's').st_ino, os.stat(d / 'a').st_ino)
            with mock.patch('os.link', side_effect=OSError(errno.ENOTSUP, 'no links')):
                self.assertEqual(osdeps.publish_exclusive(d / 's', d / 'b'), 'copy')
            self.assertEqual((d / 'b').read_bytes(), b'one')
            self.assertTrue((d / 's').exists())   # the staged file is kept
            with self.assertRaises(FileExistsError):
                osdeps.publish_exclusive(d / 's', d / 'a')
            with mock.patch('os.link', side_effect=OSError(errno.ENOTSUP, 'no links')), self.assertRaises(FileExistsError):
                osdeps.publish_exclusive(d / 's', d / 'b')   # the copy fallback never replaces either
            with mock.patch('os.link', side_effect=OSError(errno.EIO, 'disk')), self.assertRaises(OSError):
                osdeps.publish_exclusive(d / 's', d / 'c')

    def test_group_signal_stops_continues_and_ends_a_real_group(self):
        p = subprocess.Popen(SLEEP, **osdeps.launch_kwargs(group=True))
        try:
            self.assertTrue(osdeps.group_led_by(p.pid))
            osdeps.group_signal(p.pid, 'stop')
            time.sleep(0.3)
            self.assertTrue(subprocess.run(['ps', '-o', 'stat=', '-p', str(p.pid)], capture_output=True, text=True).stdout.strip().startswith('T'))
            osdeps.group_signal(p.pid, 'cont')
            osdeps.group_signal(p.pid, 'term')
            self.assertIsNotNone(p.wait(timeout=5))
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
        self.assertFalse(osdeps.group_led_by(p.pid))

    def test_suspend_resume_and_send_signal_on_a_real_process(self):
        p = subprocess.Popen(SLEEP)
        try:
            osdeps.suspend_process(p.pid)
            time.sleep(0.3)
            self.assertTrue(subprocess.run(['ps', '-o', 'stat=', '-p', str(p.pid)], capture_output=True, text=True).stdout.strip().startswith('T'))
            osdeps.resume_process(p.pid)
            osdeps.send_signal(p.pid, 'term')
            self.assertIsNotNone(p.wait(timeout=5))
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
        with self.assertRaises(ProcessLookupError):
            osdeps.send_signal(p.pid, 'kill')

    def test_parent_alive_and_children_cpu_and_adopt(self):
        self.assertTrue(osdeps.parent_alive(os.getppid()))
        self.assertFalse(osdeps.parent_alive(os.getppid() + 1))
        self.assertGreaterEqual(osdeps.children_cpu_seconds(), 0.0)
        self.assertFalse(osdeps.adopt(mock.Mock(pid=1)))
        osdeps.release(1)   # a no-op

    def test_overlay_pipe_fd_route_is_the_old_pipe_fd(self):
        o = osdeps.OverlayPipe()
        self.assertEqual(o.route, 'fd')
        argv = o.argv(['ffmpeg', '-i', 'pipe:__T__'], '__T__')
        self.assertEqual(argv, ['ffmpeg', '-i', f'pipe:{o.read_fd}'])
        kw = o.popen_kwargs()
        self.assertEqual(kw, {'pass_fds': (o.read_fd,), 'close_fds': True})
        code = 'import os,sys; fd=int(sys.argv[1]); print(len(os.read(fd,100)))'
        p = subprocess.Popen([PY, '-c', code, str(o.read_fd)], stdout=subprocess.PIPE, text=True, **kw)
        o.started(p)
        self.assertEqual(o.read_fd, -1)
        self.assertEqual(o.write(b'12345'), 5)
        o.close_writer()
        o.close_writer()   # idempotent
        self.assertEqual(p.communicate(timeout=10)[0].strip(), '5')
        o.close_all()

    def test_overlay_pipe_stdin_route_works_on_a_mac_too(self):
        o = osdeps.OverlayPipe('stdin')
        self.assertEqual(o.argv(['-i', 'pipe:__T__'], '__T__'), ['-i', 'pipe:0'])
        kw = o.popen_kwargs()
        self.assertEqual(kw['stdin'], subprocess.PIPE)
        p = subprocess.Popen([PY, '-c', 'import sys; print(len(sys.stdin.buffer.read()))'], stdout=subprocess.PIPE, text=True, **kw)
        o.started(p)
        self.assertEqual(o.write(b'abcdef'), 6)
        o.close_writer()
        try:
            # not communicate(): on Python 3.12 it flushes the stdin that close_writer already closed
            self.assertEqual(p.stdout.read().strip(), '6')
            self.assertEqual(p.wait(timeout=10), 0)
        finally:
            p.stdout.close()

    def test_overlay_route_can_be_chosen_by_environment(self):
        with mock.patch.dict(os.environ, {'PROXYMITY_OVERLAY_ROUTE': 'stdin'}):
            self.assertEqual(osdeps.OverlayPipe().route, 'stdin')

    def test_read_exact_selects_and_times_out(self):
        code = "import sys,time\nsys.stdout.buffer.write(b'x'*5); sys.stdout.buffer.flush(); time.sleep(3)\n"
        p = subprocess.Popen([PY, '-c', code], stdout=subprocess.PIPE)
        try:
            self.assertEqual(osdeps.read_exact(p.stdout.fileno(), 5, 5), b'xxxxx')
            t0 = time.monotonic()
            self.assertEqual(osdeps.read_exact(p.stdout.fileno(), 5, 0.3), b'')
            self.assertLess(time.monotonic() - t0, 1.5)
        finally:
            p.kill()
            p.wait()
            p.stdout.close()

    def test_same_or_inside(self):
        self.assertTrue(osdeps.same_or_inside('/a/b/c', '/a/b'))
        self.assertFalse(osdeps.same_or_inside('/a/bc', '/a/b'))
        self.assertFalse(osdeps.same_or_inside('/A/b/c', '/a/b'))   # exact on macOS, as before

    def test_encode_command_still_starts_with_nice(self):
        from proxymity import pace
        with mock.patch.object(pace, 'power', return_value=('battery', 60)):
            tune = pace.tuning()
        self.assertEqual([*osdeps.nice_prefix(tune['nice']), 'ffmpeg'], ['nice', '-n', '10', 'ffmpeg'])

    def test_run_voice_and_announce_use_the_old_command(self):
        from proxymity import voice
        with mock.patch.dict(os.environ), mock.patch('proxymity.voice.subprocess.Popen') as pop:
            os.environ.pop('SPEAK', None)
            voice.speak('done')
        argv, kw = pop.call_args[0][0], pop.call_args[1]
        self.assertEqual(argv[:2], ['/bin/sh', '-c'])
        self.assertTrue(kw['start_new_session'])


# =====================================================================================================================
class WindowsBranches(unittest.TestCase):
    """Everything below forces IS_WINDOWS on. Paths are compared as text because a Mac joins them with '/'."""

    def env(self, **kw):
        base = {k: v for k, v in os.environ.items() if k not in (osdeps.ENV_RESOLVE_MODULES, osdeps.ENV_RESOLVE_API, osdeps.ENV_RESOLVE_LIB,
                                                                osdeps.ENV_FONT, osdeps.ENV_PYTHON)}
        base.update(PROGRAMDATA='C:\\PD', PROGRAMFILES='C:\\PF', WINDIR='C:\\WIN', APPDATA='C:\\AD', LOCALAPPDATA='C:\\LAD')
        base.update(kw)
        return mock.patch.dict(os.environ, base, clear=True)

    def test_priority_group_and_flags(self):
        with force_windows():
            self.assertEqual(osdeps.nice_prefix(10), [])
            self.assertEqual(osdeps.nice_prefix(0, absolute=True), [])
            self.assertEqual(osdeps.launch_kwargs(), {})
            self.assertEqual(osdeps.launch_kwargs(nice=0), {})
            self.assertEqual(osdeps.launch_kwargs(nice=10), {'creationflags': 0x4000})
            self.assertEqual(osdeps.launch_kwargs(group=True), {'creationflags': 0x200})
            self.assertEqual(osdeps.launch_kwargs(group=True, nice=10), {'creationflags': 0x4200})

    def test_resolve_paths_and_env_overrides(self):
        with force_windows(), self.env():
            sc = str(Path('C:\\PD') / 'Blackmagic Design' / 'DaVinci Resolve' / 'Support' / 'Developer' / 'Scripting')
            self.assertEqual(str(osdeps.resolve_scripting_dir()), sc)
            self.assertEqual(osdeps.resolve_modules(), str(Path(sc) / 'Modules'))
            self.assertEqual(str(osdeps.resolve_lib_path()), str(Path('C:\\PF') / 'Blackmagic Design' / 'DaVinci Resolve' / 'fusionscript.dll'))
        with force_windows(), self.env(**{osdeps.ENV_RESOLVE_API: 'D:\\api'}):
            self.assertEqual(osdeps.resolve_modules(), str(Path('D:\\api') / 'Modules'))
        with force_windows(), self.env(**{osdeps.ENV_RESOLVE_MODULES: 'E:\\m', osdeps.ENV_RESOLVE_API: 'D:\\api', osdeps.ENV_RESOLVE_LIB: 'F:\\lib.dll'}):
            self.assertEqual(osdeps.resolve_modules(), 'E:\\m')
            self.assertEqual(str(osdeps.resolve_lib_path()), 'F:\\lib.dll')

    def test_prepare_resolve_env_sets_defaults_and_dll_folder(self):
        with tempfile.TemporaryDirectory() as d:
            lib = Path(d) / 'fusionscript.dll'
            lib.write_bytes(b'x')
            added = []
            with force_windows(), self.env(**{osdeps.ENV_RESOLVE_LIB: str(lib)}), mock.patch.object(osdeps, '_dll_dirs', []), \
                    mock.patch.object(os, 'add_dll_directory', create=True, side_effect=lambda p: added.append(p) or 'handle'):
                out = osdeps.prepare_resolve_env()
                self.assertEqual(os.environ[osdeps.ENV_RESOLVE_LIB], str(lib))
                self.assertIn(osdeps.ENV_RESOLVE_API, out)
                self.assertEqual(added, [str(lib.parent)])
                osdeps.prepare_resolve_env()
                self.assertEqual(len(added), 1)   # only once

    def test_redline_lut_cache_font_python_output_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            exe, txt = Path(d) / 'REDline.exe', Path(d) / 'REDline.txt'
            exe.write_bytes(b'x')
            txt.write_bytes(b'x')
            with force_windows():
                self.assertTrue(osdeps.is_executable(exe))
                self.assertFalse(osdeps.is_executable(txt))
                self.assertFalse(osdeps.is_executable(Path(d) / 'nope.exe'))
                with self.env():
                    self.assertEqual(osdeps.redline_candidates()[0].name, 'REDline.exe')
                    self.assertIn('REDCINE-X PRO 64-bit', str(osdeps.redline_candidates()[0]))
                    self.assertEqual([p.name for p in osdeps.font_candidates()], ['arial.ttf', 'consola.ttf', 'segoeui.ttf'])
                    self.assertTrue(str(osdeps.font_candidates()[0]).startswith('C:\\WIN'))
                    self.assertEqual(len(osdeps.lut_roots()), 2)
                    self.assertTrue(str(osdeps.lut_roots()[0]).startswith('C:\\PD'))
                    self.assertTrue(str(osdeps.cache_roots()[0]).startswith('C:\\LAD'))
                    self.assertEqual(osdeps.tool_dirs(), [])
                with mock.patch.object(Path, 'home', return_value=Path(d)):
                    self.assertIsNone(osdeps.runner_python())
                    py = Path(d) / 'mcp-servers' / 'davinci-resolve-mcp' / 'venv' / 'Scripts' / 'python.exe'
                    py.parent.mkdir(parents=True)
                    py.write_bytes(b'x')
                    self.assertIsNone(osdeps.runner_python())  # Do not select a developer-specific venv.
                    (Path(d) / 'Videos').mkdir()
                    self.assertEqual(osdeps.default_output_dir(), Path(d) / 'Videos')

    def test_redline_executable_finds_a_windows_exe_from_the_environment(self):
        from proxymity import redline_decode
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d) / 'REDline.exe'
            exe.write_bytes(b'x')
            with force_windows(), mock.patch.dict(os.environ, {redline_decode.ENV: str(exe)}):
                self.assertEqual(redline_decode.executable(), exe)
            with force_windows(), mock.patch.dict(os.environ, {redline_decode.ENV: str(Path(d) / 'REDline.txt')}):
                self.assertIsNone(redline_decode.executable())

    def test_reserved_and_bad_file_names(self):
        with force_windows():
            fix = osdeps.reserved_name_fix
            for bad in ('CON', 'con', 'NUL', 'aux', 'PRN', 'COM1', 'com9', 'LPT1', 'CON.mov', 'nul.txt', 'COM1.tar.gz', 'CON .mov'):
                self.assertTrue(fix(bad).startswith('_'), bad)
            self.assertEqual(fix('clip.'), 'clip')
            self.assertEqual(fix('clip  . '), 'clip')
            self.assertEqual(fix('...'), '_')
            for ok in ('Console', 'CONFIG', 'clip', 'COM10', 'LPT0', 'a.CON', 'A001_C002.mov'):
                self.assertEqual(fix(ok), ok, ok)
            self.assertEqual(fix(''), '')
            from proxymity import production, reel
            self.assertEqual(production.safe('CON'), '_CON')
            self.assertEqual(production.safe('a/b?c'), 'a_b_c')
            self.assertEqual(reel.validate_request({'name': 'NUL'})['name'], '_NUL')
            self.assertEqual(reel.validate_request({'name': 'Day 1. '})['name'], 'Day 1')
        self.assertEqual(production.safe('CON'), 'CON')   # macOS: untouched
        self.assertEqual(reel.validate_request({'name': 'NUL'})['name'], 'NUL')

    def test_replicated_folders_ignore_the_drive(self):
        from proxymity import production
        with mock.patch.object(production, 'Path', PureWindowsPath):
            self.assertEqual(production.replicated_folders('D:\\Media\\Day1\\A001\\x.mov', 2), ('Day1', 'A001'))
            self.assertEqual(production.replicated_folders('D:\\Media\\Day1\\A001\\x.mov', 5), ('Media', 'Day1', 'A001'))
            self.assertEqual(production.replicated_folders('\\\\nas\\share\\Day1\\x.mov', 5), ('Day1',))
        self.assertEqual(production.replicated_folders('/Volumes/SSD/Day1/A001/x.mov', 2), ('Day1', 'A001'))

    def test_try_lock_with_a_fake_msvcrt(self):
        calls = []

        class FakeMs:
            LK_NBLCK = 2
            held = False

            def locking(self, fd, mode, n):
                calls.append((mode, n))
                if self.held:
                    raise OSError(errno.EACCES, 'locked')
                self.held = True
        ms = FakeMs()
        with force_windows(), mock.patch.dict(sys.modules, {'msvcrt': ms}), tempfile.TemporaryDirectory() as d:
            with (Path(d) / 'l').open('a') as f:
                self.assertTrue(osdeps.try_lock(f))
                self.assertFalse(osdeps.try_lock(f))
                self.assertFalse(osdeps.try_lock(f))
            self.assertEqual(calls, [(2, 1)] * 3)
            ms.locking = mock.Mock(side_effect=OSError(errno.EBADF, 'bad'))
            with (Path(d) / 'l2').open('a') as f, self.assertRaises(OSError):
                osdeps.try_lock(f)

    def test_the_fcntl_import_is_not_needed_on_windows(self):
        class FakeMs:
            LK_NBLCK = 2
            def locking(self, *a): pass
        with force_windows(), mock.patch.dict(sys.modules, {'msvcrt': FakeMs(), 'fcntl': None}), tempfile.TemporaryDirectory() as d:
            with (Path(d) / 'l').open('a') as f:
                self.assertTrue(osdeps.try_lock(f))

    def test_hard_link_fallback_errnos(self):
        with force_windows():
            self.assertTrue({errno.EINVAL, errno.EPERM, errno.EXDEV} <= osdeps.no_hardlink_errnos())
            self.assertNotIn(errno.EACCES, osdeps.no_hardlink_errnos())   # access denied / sharing violation are real problems
        self.assertNotIn(errno.EINVAL, osdeps.no_hardlink_errnos())
        from proxymity import encode
        from proxymity.common import StageError
        with tempfile.TemporaryDirectory() as d, force_windows():
            d = Path(d)
            (d / 'p').write_bytes(b'v')
            with mock.patch('os.link', side_effect=OSError(errno.EINVAL, 'ERROR_INVALID_FUNCTION')):
                self.assertEqual(encode.publish_no_replace(d / 'p', d / 'f'), 'rename')
            self.assertEqual((d / 'f').read_bytes(), b'v')
        with tempfile.TemporaryDirectory() as d:   # macOS rules: EINVAL is a real error there
            d = Path(d)
            (d / 'p').write_bytes(b'v')
            with mock.patch('os.link', side_effect=OSError(errno.EINVAL, 'x')), self.assertRaises(StageError):
                encode.publish_no_replace(d / 'p', d / 'f')

    def test_job_object_calls_in_order_and_kill_on_close_flag(self):
        class K:
            def __init__(self): self.calls = []
            def CreateJobObjectW(self, a, b): self.calls.append(('create',)); return 77
            def SetInformationJobObject(self, h, cls, ptr, size):
                self.calls.append(('set', h, cls, size)); return 1
            def OpenProcess(self, access, inherit, pid): self.calls.append(('open', access, pid)); return 5
            def AssignProcessToJobObject(self, h, p): self.calls.append(('assign', h, p)); return 1
            def TerminateJobObject(self, h, code): self.calls.append(('terminate', h)); return 1
            def CloseHandle(self, h): self.calls.append(('close', h)); return 1
        k = K()
        job = osdeps.JobObject(k)
        job.assign(1234)
        job.terminate()
        job.close()
        job.close()   # a second close does nothing
        self.assertEqual(k.calls, [('create',), ('set', 77, 9, 144), ('open', 0x101, 1234), ('assign', 77, 5), ('close', 5), ('terminate', 77), ('close', 77)])

    def test_job_object_failures_raise_oserror(self):
        class K:
            def CreateJobObjectW(self, a, b): return 0
            def SetInformationJobObject(self, *a): return 1
            def AssignProcessToJobObject(self, *a): return 1
            def TerminateJobObject(self, *a): return 1
            def OpenProcess(self, *a): return 1
            def CloseHandle(self, h): return 1
        with self.assertRaises(OSError):
            osdeps.JobObject(K())

        class K2(K):
            def CreateJobObjectW(self, a, b): return 9
            def OpenProcess(self, *a): return 0
        job = osdeps.JobObject(K2())
        with self.assertRaises(OSError):
            job.assign(5)

    def test_adopt_release_and_kill_through_the_job(self):
        made = []

        class FakeJob:
            def __init__(self): made.append(self); self.log = []
            def assign(self, pid): self.log.append(('assign', pid))
            def terminate(self, code=1): self.log.append('terminate')
            def close(self): self.log.append('close')
        ps, _ = fake_world()
        with force_windows(), mock.patch.object(osdeps, 'JobObject', FakeJob), mock.patch.object(osdeps, '_psutil', lambda: ps), \
                mock.patch.object(osdeps, '_jobs', {}):
            self.assertTrue(osdeps.adopt(mock.Mock(pid=100)))
            osdeps.group_signal(100, 'kill')
            self.assertEqual(made[0].log, [('assign', 100), 'terminate'])
            self.assertEqual(ps.calls, [])   # the job did it, no per-process kills
            osdeps.release(100)
            self.assertEqual(made[0].log[-1], 'close')
            self.assertEqual(osdeps._jobs, {})
            # a job whose pid is gone is pruned (and closed) at the next adopt
            osdeps.adopt(mock.Mock(pid=100))
            del ps.procs[100]
            self.assertTrue(osdeps.adopt(mock.Mock(pid=200)))
            self.assertEqual(list(osdeps._jobs), [200])
            self.assertEqual(made[1].log[-1], 'close')

    def test_adopt_that_cannot_make_a_job_stops_the_child_and_says_so(self):   # was: returned False and carried on (fail open)
        proc = mock.Mock(pid=5)
        with force_windows(), mock.patch.object(osdeps, 'JobObject', side_effect=OSError('no job')), mock.patch.object(osdeps, '_jobs', {}):
            with self.assertRaises(osdeps.JobError) as ctx:
                osdeps.adopt(proc)
        proc.kill.assert_called_once()
        self.assertIn('stopped', str(ctx.exception))

    def test_group_signal_walks_the_tree_without_a_job(self):
        ps, _ = fake_world()
        with force_windows(), mock.patch.object(osdeps, '_psutil', lambda: ps), mock.patch.object(osdeps, '_jobs', {}):
            osdeps.group_signal(100, 'stop')
            self.assertEqual(ps.calls, [('suspend', 100), ('suspend', 101), ('suspend', 102)])
            ps.calls.clear()
            osdeps.group_signal(100, 'cont')
            self.assertEqual([c[0] for c in ps.calls], ['resume'] * 3)
            ps.calls.clear()
            osdeps.group_signal(100, 'kill')
            self.assertEqual(ps.calls, [('kill', 100), ('kill', 101), ('kill', 102)])
            with self.assertRaises(ProcessLookupError):
                osdeps.group_signal(999, 'term')
            ps.denied.add(200)
            with self.assertRaises(PermissionError):
                osdeps.group_signal(200, 'term')

    def test_single_process_actions_and_error_mapping(self):
        ps, _ = fake_world()
        with force_windows(), mock.patch.object(osdeps, '_psutil', lambda: ps):
            osdeps.suspend_process(101)
            osdeps.resume_process(101)
            osdeps.send_signal(101, 'term')
            osdeps.send_signal(102, 'kill')
            self.assertEqual(ps.calls, [('suspend', 101), ('resume', 101), ('terminate', 101), ('kill', 102)])
            for fn in (osdeps.suspend_process, osdeps.resume_process):
                with self.assertRaises(ProcessLookupError):
                    fn(555)
            with self.assertRaises(OSError):   # the family pace.py and redline_decode already catch
                osdeps.suspend_process(555)
            with self.assertRaises(ProcessLookupError):
                osdeps.send_signal(555, 'kill')

    def test_group_led_by_and_parent_alive_and_exec(self):
        ps, _ = fake_world()
        with force_windows(), mock.patch.object(osdeps, '_psutil', lambda: ps):
            self.assertTrue(osdeps.group_led_by(100))
            self.assertFalse(osdeps.group_led_by(999))
            self.assertTrue(osdeps.parent_alive(100))
            self.assertFalse(osdeps.parent_alive(999))
            with mock.patch.object(osdeps, '_psutil', side_effect=ImportError):
                self.assertTrue(osdeps.parent_alive(999))   # a broken check never kills the backend
            with mock.patch('subprocess.call', return_value=7) as call:
                self.assertEqual(osdeps.exec_replace(['py', '-m', 'x']), 7)
                call.assert_called_once_with(['py', '-m', 'x'], stdin=subprocess.DEVNULL)

    def test_guard_prod_returns_the_worker_exit_code_on_windows(self):
        import guard_prod
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / 'backend-run-index.json').write_text('{}')
            (d / 'control.json').write_text('{}')
            import hashlib, json
            sha = hashlib.sha256((d / 'control.json').read_bytes()).hexdigest()
            env = {'workspace': str(d), 'control': str(d / 'control.json'), 'report': str(d / 'report.json'), 'control_sha256': sha, 'identities': {}}
            (d / 'env.json').write_text(json.dumps(env))
            with force_windows(), mock.patch.object(sys, 'argv', ['guard', str(d / 'env.json')]), mock.patch('subprocess.call', return_value=3) as call:
                self.assertEqual(guard_prod.main(), 3)
            self.assertEqual(call.call_args[0][0][1:3], ['-m', 'proxymity.production_worker'])

    def test_process_table_scan_identity_with_psutil(self):
        ps, _ = fake_world()
        with force_windows(), mock.patch.object(osdeps, '_psutil', lambda: ps):
            tab = osdeps.win_table()
            self.assertEqual(tab[101], (100, '1000.0'))
            self.assertEqual(osdeps.win_scan('PROXYMITY_OWNED_TAG=abc123', tab, env=True), {101: '1000.0'})
            self.assertEqual(osdeps.win_scan('x.mov', tab, env=False), {101: '1000.0'})
            self.assertEqual(osdeps.win_scan('nothing-here', tab, env=True), {})
            ps.procs[101].status_ = 'zombie'
            self.assertEqual(osdeps.win_scan('abc123', tab, env=True), {})
            self.assertEqual(osdeps.win_identity(101), '1000.0')
            self.assertIsNone(osdeps.win_identity(999))
            ps.procs[101].status_ = 'running'
            self.assertTrue(osdeps.win_alive(101, '1000.0'))
            self.assertFalse(osdeps.win_alive(101, '1234.0'))   # the pid was reused
            self.assertFalse(osdeps.win_alive(101, None))
            self.assertFalse(osdeps.win_alive(999, '1000.0'))

    def test_proc_tree_end_to_end_on_the_fake(self):
        import proc_tree
        ps, _ = fake_world()
        with force_windows(), mock.patch.object(osdeps, '_psutil', lambda: ps):
            tab = proc_tree.table()
            self.assertEqual(proc_tree.descendants(100, tab), {101: '1000.0', 102: '1000.0'})
            self.assertEqual(proc_tree.tagged('abc123', tab), {101: '1000.0'})
            self.assertEqual(proc_tree.tagged('', tab), {})
            self.assertEqual(proc_tree.lstart_of(101), '1000.0')
            self.assertTrue(proc_tree.is_alive(101, '1000.0'))
            rep = proc_tree.stop_owned_tree(100, 'abc123', grace=0.1)
            self.assertEqual(rep['found'], [101, 102])
            self.assertEqual(rep['term_sent'], [101, 102])
            self.assertEqual(rep['survivors'], [])
            self.assertEqual(rep['denied'], [])

    def test_proc_tree_reports_denied_and_kills_what_survives_term(self):
        import proc_tree
        ps, _ = fake_world()
        ps.denied.add(102)
        survivors = []
        orig = FakeProcess.terminate

        def sticky_terminate(self):   # 101 ignores terminate once, so kill is needed
            if self.pid == 101 and not survivors:
                survivors.append(1)
                self.ps.calls.append(('terminate', 101))
                return
            orig(self)
        with force_windows(), mock.patch.object(osdeps, '_psutil', lambda: ps), mock.patch.object(FakeProcess, 'terminate', sticky_terminate):
            rep = proc_tree.terminate({101: '1000.0', 102: '1000.0'}, grace=0.1)
        self.assertEqual(rep['denied'], [102, 102])
        self.assertEqual(rep['kill_sent'], [101])

    def test_pace_on_windows(self):
        from proxymity import pace
        ps, _ = fake_world()
        ps.battery = mock.Mock(power_plugged=False, percent=55)
        with force_windows(), mock.patch.object(osdeps, '_psutil', lambda: ps), mock.patch.dict(os.environ):
            os.environ.pop('PROXYMITY_POWER', None)
            with mock.patch.dict(pace._power_cache, {'t': 0.0, 'value': ('ac', None)}):
                self.assertEqual(pace.power(), ('battery', 55))
            ps.battery = None
            with mock.patch.dict(pace._power_cache, {'t': 0.0, 'value': ('ac', None)}):
                self.assertEqual(pace.power(), ('ac', None))
            self.assertEqual(pace._resolve_pid(), 200)
            self.assertEqual(pace._cpu_seconds(100), 3.0)
            self.assertIsNone(pace._cpu_seconds(999))

    def test_governor_pauses_and_resumes_with_suspend_not_signals(self):
        from proxymity import pace
        ps, _ = fake_world()
        with tempfile.TemporaryDirectory() as d, force_windows(), mock.patch.object(osdeps, '_psutil', lambda: ps):
            class S:
                def snapshot(self): return {'cpu_pct': 1.0, 'running': True, 'rendering': False, 'api_slow': False}
            g = pace.Governor(Path(d) / 'CANCEL', sampler=S(), cores=8)
            proc = mock.Mock(pid=101)
            (Path(d) / 'PAUSE').write_text('x')
            self.assertEqual(g.apply(proc), 'paused by you')
            (Path(d) / 'PAUSE').unlink()
            self.assertIsNone(g.apply(proc))
            self.assertEqual(ps.calls, [('suspend', 101), ('resume', 101)])
            (Path(d) / 'PAUSE').write_text('x')
            g.apply(proc)
            pace.terminate(proc)   # a stopped process is resumed first, then terminated
            self.assertEqual(ps.calls[-1], ('resume', 101))
            proc.terminate.assert_called_once()
            g.release(proc)
            self.assertEqual(ps.calls[-1], ('resume', 101))

    def test_pace_apply_survives_a_vanished_process(self):
        from proxymity import pace
        ps, _ = fake_world()
        with tempfile.TemporaryDirectory() as d, force_windows(), mock.patch.object(osdeps, '_psutil', lambda: ps):
            g = pace.Governor(Path(d) / 'CANCEL', sampler=mock.Mock(snapshot=lambda: {}), cores=8)
            (Path(d) / 'PAUSE').write_text('x')
            self.assertEqual(g.apply(mock.Mock(pid=4242)), 'paused by you')   # NoSuchProcess became OSError and was swallowed

    def test_redline_group_signals_on_windows(self):
        from proxymity import redline_decode as rd
        ps, _ = fake_world()
        with force_windows(), mock.patch.object(osdeps, '_psutil', lambda: ps), mock.patch.object(osdeps, '_jobs', {}):
            proc = mock.Mock(pid=100)
            proc.wait.return_value = 0
            rd._signal_group(proc, 'stop')
            rd._signal_group(proc, 'cont')
            self.assertEqual([c[0] for c in ps.calls], ['suspend'] * 3 + ['resume'] * 3)
            ps.calls.clear()
            rd._stop(proc)
            self.assertEqual(ps.calls[0][0], 'resume')   # cont first, then term
            rd._signal_group(proc, 'term')   # the processes are gone: no error escapes
            rd._signal_group(mock.Mock(pid=31337), 'kill')

    def test_speak_command_windows_and_voice_uses_it(self):
        with force_windows():
            argv, extra = osdeps.speak_command('hello; Remove-Item *')
            self.assertEqual(argv[0], 'powershell.exe')
            self.assertNotIn('Remove-Item', ' '.join(argv))
            self.assertEqual(extra['env']['PROXYMITY_SPEAK_TEXT'], 'hello; Remove-Item *')
            self.assertEqual(extra['creationflags'], 0x08000000)
            from proxymity import voice
            with mock.patch.dict(os.environ), mock.patch('proxymity.voice.subprocess.Popen') as pop:
                os.environ.pop('SPEAK', None)
                voice.speak('done')
            self.assertEqual(pop.call_args[0][0][0], 'powershell.exe')
            with mock.patch.dict(os.environ, {'SPEAK': '0'}), mock.patch('proxymity.voice.subprocess.Popen') as pop:
                voice.speak('done')
            pop.assert_not_called()   # SPEAK=0 still wins
            with mock.patch.dict(os.environ), mock.patch('subprocess.Popen', side_effect=FileNotFoundError('no powershell')):
                os.environ.pop('SPEAK', None)
                voice.speak('done')   # silent when PowerShell is missing
                from proxymity import __main__ as cli
                cli._announce('synthetic proxy run', True)

    def test_folder_dialog_and_open_helpers_windows(self):
        with tempfile.TemporaryDirectory() as d, force_windows():
            with mock.patch('subprocess.run', return_value=mock.Mock(returncode=0, stdout=b'C:\\Chosen\\Folder\r\n')) as run:
                self.assertEqual(osdeps.choose_folder('Pick'), 'C:\\Chosen\\Folder')
            self.assertEqual(run.call_args[0][0][0], 'powershell.exe')
            self.assertEqual(run.call_args[1]['env']['PROXYMITY_PROMPT'], 'Pick')
            with mock.patch('subprocess.run', return_value=mock.Mock(returncode=1, stdout=b'')):
                self.assertEqual(osdeps.choose_folder('Pick'), '')
            with mock.patch('subprocess.run', side_effect=FileNotFoundError):
                self.assertEqual(osdeps.choose_folder('Pick'), '')
            with mock.patch.object(os, 'startfile', create=True) as sf:
                osdeps.open_path(d)
                osdeps.open_path(Path(d) / 'missing')
                osdeps.open_path(None)
            sf.assert_called_once_with(d)

    def test_overlay_pipe_defaults_to_stdin_on_windows(self):
        with force_windows(), mock.patch.dict(os.environ):
            os.environ.pop('PROXYMITY_OVERLAY_ROUTE', None)
            o = osdeps.OverlayPipe()
            self.assertEqual(o.route, 'stdin')
            self.assertEqual((o.read_fd, o.write_fd), (-1, -1))   # no descriptor is created, so nothing leaks
            self.assertEqual(o.argv(['ffmpeg', '-i', 'pipe:__T__'], '__T__')[-1], 'pipe:0')
            self.assertNotIn('pass_fds', o.popen_kwargs())
            o.close_all()   # before any process: a no-op

    def test_read_exact_poll_route_with_a_peek(self):
        import fcntl
        import termios
        import struct

        def peek(fd):
            return struct.unpack('i', fcntl.ioctl(fd, termios.FIONREAD, struct.pack('i', 0)))[0]
        code = "import sys,time\nfor _ in range(3):\n    sys.stdout.buffer.write(b'x'*10); sys.stdout.buffer.flush(); time.sleep(0.15)\n"
        with force_windows():
            p = subprocess.Popen([PY, '-c', code], stdout=subprocess.PIPE)
            try:
                self.assertEqual(osdeps.read_exact(p.stdout.fileno(), 30, 5, peek=peek), b'x' * 30)
            finally:
                p.wait()
                p.stdout.close()
            p = subprocess.Popen([PY, '-c', "import sys,time\nsys.stdout.buffer.write(b'y'*3); sys.stdout.buffer.flush(); time.sleep(3)"], stdout=subprocess.PIPE)
            try:
                t0 = time.monotonic()
                self.assertEqual(osdeps.read_exact(p.stdout.fileno(), 30, 0.4, peek=peek), b'')
                self.assertLess(time.monotonic() - t0, 1.5)
            finally:
                p.kill()
                p.wait()
                p.stdout.close()
            p = subprocess.Popen([PY, '-c', "import sys; sys.stdout.buffer.write(b'z'*3)"], stdout=subprocess.PIPE)
            try:
                p.wait()
                self.assertEqual(osdeps.read_exact(p.stdout.fileno(), 30, 2, peek=peek), b'')   # the pipe ended early
            finally:
                p.stdout.close()

    def test_utf8_environment_is_added_on_windows_only(self):
        self.assertEqual(osdeps.utf8_env(), {})
        with force_windows():
            self.assertEqual(osdeps.utf8_env(), {'PYTHONUTF8': '1', 'PYTHONIOENCODING': 'utf-8'})

    def test_children_cpu_is_zero_on_windows(self):
        with force_windows():
            self.assertEqual(osdeps.children_cpu_seconds(), 0.0)

    def test_case_insensitive_containment(self):
        from proxymity import osdeps as o
        with mock.patch('os.path.normcase', str.lower):
            self.assertTrue(o.same_or_inside('/MEDIA/Day1/x', '/media/day1'))
            self.assertFalse(o.same_or_inside('/media/day10', '/media/day1'))
        import playback_registry
        with mock.patch('os.path.normcase', str.lower):
            self.assertTrue(playback_registry._inside('/A/B/c.mov', '/a/b'))

    def test_console_scrub_shortens_windows_paths(self):
        import console_text as ct
        t = ct.scrub('wrote D:\\Media\\Day1\\A001\\clip.mov ok', home='C:\\Users\\me')
        self.assertEqual(t, 'wrote …\\A001\\clip.mov ok')
        self.assertEqual(ct.scrub('see C:\\a\\b.mov', home='C:\\Users\\me'), 'see C:\\a\\b.mov')   # two levels or fewer stay
        self.assertEqual(ct.scrub('x C:\\Users\\me\\Videos\\p.mov', home='C:\\Users\\me'), 'x ~\\Videos\\p.mov')
        self.assertEqual(ct.scrub('C:/Users/me/Videos/out/p.mov', home='C:\\Users\\me'), '~/Videos/out/p.mov'.replace('~/Videos/out/p.mov', '~/Videos/out/p.mov'))
        self.assertIn('…\\x\\y.mov', ct.scrub('\\\\nas\\share\\Proxies\\x\\y.mov', home='C:\\Users\\me'))
        self.assertIn('…\\Proxies\\clip.mov', ct.scrub('{"p": "D:\\\\Media\\\\Proxies\\\\clip.mov"}', home='C:\\Users\\me'))   # inside JSON text
        self.assertEqual(ct.scrub('frame 10/760 (65% this clip) a/b', home='/Users/me'), 'frame 10/760 (65% this clip) a/b')
        self.assertEqual(ct.scrub('a: b\\c', home='/Users/me'), 'a: b\\c')   # not a path

    def test_backend_watchdog_and_runner_python(self):
        import backend_prod
        ps, _ = fake_world()
        called = []
        with force_windows(), mock.patch.object(osdeps, '_psutil', lambda: ps):
            self.assertTrue(osdeps.parent_alive(100))
            ps.procs.pop(100)

            def stop_after_one(_):
                called.append(1)
                raise SystemExit
            backend = mock.Mock()
            with mock.patch.object(backend_prod.time, 'sleep'), mock.patch.object(backend_prod.os, '_exit', stop_after_one):
                with self.assertRaises(SystemExit):
                    backend_prod._watch_parent(backend, 100)
            backend.shutdown.assert_called_once()
            self.assertEqual(called, [1])

    def test_ui_defaults_and_runner_python_use_osdeps(self):
        from proxymity import ui_controller
        with mock.patch.object(osdeps, 'runner_python', return_value=None):
            self.assertEqual(ui_controller.get_runner_python(), sys.executable)
        with mock.patch.object(osdeps, 'runner_python', return_value='X:\\py.exe'):
            self.assertEqual(ui_controller.get_runner_python(), 'X:\\py.exe')


class SupervisorRelay(unittest.TestCase):
    """The Windows relay (two threads) is plain Python, so it runs for real here with real pipes."""

    def _relay(self, backend_code, feed=None, close=True):
        import supervisor
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / 'got.bin'
            backend = subprocess.Popen([PY, '-c', backend_code, str(out)], stdin=subprocess.PIPE, bufsize=0)
            r, w = os.pipe()
            source = os.fdopen(r, 'rb')
            def feeder():   # a pipe holds only 16-64 KB, so the data goes in from another thread while the relay drains it
                try:
                    if feed:
                        os.write(w, feed)
                except OSError:
                    pass
                if close:
                    os.close(w)
            threading.Thread(target=feeder, daemon=True).start()
            seen = []
            reason = supervisor._relay_threads(backend, lambda: seen.append(1), source=source)
            backend.stdin.close()
            backend.wait(timeout=10)
            if not close:
                os.close(w)   # first: closing the read side while the pump thread is blocked in read1 would wait for it
            time.sleep(0.2)
            source.close()
            return reason, (out.read_bytes() if out.exists() else b''), seen

    def test_eof_reason_and_every_byte_arrives(self):
        code = "import sys; open(sys.argv[1],'wb').write(sys.stdin.buffer.read())"
        payload = b'{"a":1}\n' * 20000   # 160 KB: more than one read
        reason, got, seen = self._relay(code, payload)
        self.assertEqual(reason, 'eof')
        self.assertEqual(got, payload)
        self.assertTrue(seen)

    def test_backend_exit_reason(self):
        reason, _, _ = self._relay("import time; time.sleep(0.2)", feed=None, close=False)
        self.assertEqual(reason, 'backend-exit')

    def test_backend_pipe_reason(self):
        reason, _, _ = self._relay("import sys; sys.stdin.close(); import time; time.sleep(5)", feed=b'x' * 70000, close=False)
        self.assertIn(reason, ('backend-pipe', 'backend-exit'))

    def test_the_module_imports_without_running(self):
        import supervisor
        self.assertTrue(callable(supervisor.main))


@unittest.skipIf(REAL_WINDOWS, 'uses the Mac as a stand-in for the Windows import rules')
class ImportsAsWindows(unittest.TestCase):
    def test_every_module_imports_with_is_windows_forced_and_fcntl_blocked(self):
        done = subprocess.run([PY, str(ROOT / 'tools' / 'import_all_windows.py')], capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL,
                              env={**os.environ, 'SPEAK': '0'})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('imported', done.stdout)
        self.assertNotIn('FAILED', done.stdout)


@unittest.skipUnless(__import__('importlib.util').util.find_spec('psutil'), 'psutil is not installed here (it is a Windows requirement)')
class RealPsutilThroughTheWindowsBranch(unittest.TestCase):
    """The Windows code path on real processes: psutil does the work on a Mac too."""

    def test_tree_pause_kill_and_table_with_real_psutil(self):
        import proc_tree
        tree = "import subprocess,sys,time\nc=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'])\nprint(c.pid,flush=True)\ntime.sleep(60)\n"
        tag = 'T' + os.urandom(6).hex()
        with force_windows(), mock.patch.object(osdeps, '_jobs', {}):
            p = subprocess.Popen([PY, '-c', tree], stdout=subprocess.PIPE, text=True, env={**os.environ, proc_tree.OWNER_ENV: tag})
            try:
                child = int(p.stdout.readline())
                time.sleep(0.3)
                tab = proc_tree.table()
                self.assertIn(child, proc_tree.descendants(p.pid, tab))
                self.assertIn(p.pid, proc_tree.tagged(tag, tab))
                self.assertIn(child, proc_tree.tagged(tag, tab))
                import psutil
                osdeps.group_signal(p.pid, 'stop')
                time.sleep(0.3)
                self.assertEqual(psutil.Process(child).status(), psutil.STATUS_STOPPED)
                osdeps.group_signal(p.pid, 'cont')
                time.sleep(0.2)
                self.assertNotEqual(psutil.Process(child).status(), psutil.STATUS_STOPPED)
                rep = proc_tree.stop_owned_tree(os.getpid(), tag, grace=1.0)
                self.assertEqual(rep['survivors'], [])
                p.wait(timeout=5)
                self.assertFalse(osdeps.win_alive(child, '0'))
            finally:
                p.kill()
                p.wait()
                p.stdout.close()


if __name__ == '__main__':
    unittest.main()
