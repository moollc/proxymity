"""W1FIX: one test (or more) per defect found in the Windows portability layer. Each is written so that it FAILS on the code as it was
before the fix (backups: <file>.before-w1fix). Everything here runs on a Mac: the Windows branches are forced on with fakes, and the parts that
are plain Python run for real with real pipes and processes. What only a PC can prove is in proxymity/windows_selftest.py."""
import errno
import io
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'native'))

from proxymity import osdeps  # noqa: E402
from proxymity import windows_selftest as wt  # noqa: E402
from test_osdeps import FakePsutil, fake_world, force_windows  # noqa: E402

PY = sys.executable


def win_error(code, winerror=None, cls=OSError):
    exc = cls(code, 'x')
    if winerror is not None:
        exc.winerror = winerror
    return exc


class FakeKernel32:
    """Records the Win32 calls; failures are switched on by name."""

    def __init__(self, fail=()):
        self.calls, self.fail = [], set(fail)

    def _r(self, name, ok=1):
        return 0 if name in self.fail else ok

    def CreateJobObjectW(self, a, b): self.calls.append(('create',)); return self._r('create', 77)
    def SetInformationJobObject(self, *a): self.calls.append(('set',)); return self._r('set')
    def OpenProcess(self, access, inherit, pid): self.calls.append(('open', pid)); return self._r('open', 5)
    def AssignProcessToJobObject(self, h, p): self.calls.append(('assign', h, p)); return self._r('assign')
    def TerminateJobObject(self, h, code): self.calls.append(('terminate', h)); return self._r('terminate')
    def CloseHandle(self, h): self.calls.append(('close', h)); return 1


# ---------------------------------------------------------------------------------------------------------------------
class Item1_OutputDriveCheckKeepsExistingFiles(unittest.TestCase):
    def test_links_check_never_touches_what_is_already_on_the_drive(self):
        with tempfile.TemporaryDirectory() as d:
            drive = Path(d)
            old = drive / 'proxymity-selftest-links'   # the folder name the old code reused
            old.mkdir()
            (old / 'a.bin').write_bytes(b'MY PRECIOUS FILE')
            (old / 'f.mov').write_bytes(b'MY MOVIE')
            (old / 'report.json').write_bytes(b'{"mine": 1}')
            (drive / 'keep.txt').write_bytes(b'keep')
            before = sorted(str(p.relative_to(drive)) for p in drive.rglob('*'))
            detail = wt._links({'drive': drive, 'tmp': drive})
            self.assertIn('publish', detail)
            self.assertEqual((old / 'a.bin').read_bytes(), b'MY PRECIOUS FILE')
            self.assertEqual((old / 'f.mov').read_bytes(), b'MY MOVIE')
            self.assertEqual((old / 'report.json').read_bytes(), b'{"mine": 1}')
            self.assertEqual(sorted(str(p.relative_to(drive)) for p in drive.rglob('*')), before)   # and it cleaned up after itself

    def test_two_runs_use_two_different_folders(self):
        seen = []
        real = tempfile.mkdtemp
        with tempfile.TemporaryDirectory() as d, mock.patch('tempfile.mkdtemp', lambda **kw: seen.append(real(**kw)) or seen[-1]):
            wt._links({'drive': Path(d), 'tmp': Path(d)})
            wt._links({'drive': Path(d), 'tmp': Path(d)})
        self.assertEqual(len(set(seen)), 2)

    def test_the_module_docstring_no_longer_claims_nothing_outside_temp_changes(self):
        self.assertNotIn('Nothing outside a temporary folder is changed', wt.__doc__)
        self.assertIn('--output-drive', wt.__doc__)
        self.assertIn('uniquely named', wt.__doc__)


# ---------------------------------------------------------------------------------------------------------------------
class FakePopen:
    """What subprocess.Popen returns on Windows, recording the order of events in `events`."""

    def __init__(self, events, argv, **kw):
        self.events, self.kw, self.pid = events, kw, 321
        self.stdin = self.stdout = self.stderr = None
        self.killed = self.waited = False
        events.append('popen')

    def kill(self): self.killed = True; self.events.append('kill')
    def wait(self, timeout=None): self.waited = True; return 0
    def poll(self): return None


class FakeJob:
    instances = []

    def __init__(self, events, fail_assign=False):
        self.events, self.fail_assign, self.closed = events, fail_assign, False
        FakeJob.instances.append(self)

    def assign(self, pid):
        self.events.append('assign')
        if self.fail_assign:
            raise OSError('AssignProcessToJobObject failed (Windows error 5)')

    def terminate(self, code=1): self.events.append('job-terminate')
    def close(self): self.closed = True; self.events.append('job-close')


class Item2_ChildJoinsTheJobBeforeItCanRun(unittest.TestCase):
    def setUp(self):
        self.events = []
        FakeJob.instances.clear()

    def _spawn(self, fail_assign=False, resume_error=None, **kw):
        proc_box = []

        def popen(argv, **kwargs):
            p = FakePopen(self.events, argv, **kwargs)
            proc_box.append(p)
            return p

        def resume(pid):
            self.events.append('resume')
            if resume_error:
                raise resume_error
        with force_windows(), mock.patch('subprocess.Popen', popen), mock.patch.object(osdeps, '_jobs', {}), \
                mock.patch.object(osdeps, 'JobObject', lambda: FakeJob(self.events, fail_assign)), mock.patch.object(osdeps, '_resume_new', resume), \
                mock.patch.object(osdeps, '_psutil', lambda: FakePsutil()):
            try:
                return osdeps.spawn_owned(['x.exe'], what='the test child', **kw), proc_box[0]
            except osdeps.JobError as exc:
                return exc, proc_box[0]

    def test_created_suspended_assigned_to_the_job_and_only_then_started(self):
        proc, popen = self._spawn(creationflags=osdeps.CREATE_NEW_PROCESS_GROUP | osdeps.BELOW_NORMAL_PRIORITY_CLASS)
        self.assertIs(proc, popen)
        self.assertEqual(self.events, ['popen', 'assign', 'resume'])   # the child never runs before it is in the job
        flags = popen.kw['creationflags']
        self.assertTrue(flags & osdeps.CREATE_SUSPENDED)
        self.assertTrue(flags & osdeps.CREATE_NEW_PROCESS_GROUP and flags & osdeps.BELOW_NORMAL_PRIORITY_CLASS)   # the old flags are kept

    def test_assignment_failure_kills_the_child_closes_the_job_and_fails_closed(self):
        err, popen = self._spawn(fail_assign=True)
        self.assertIsInstance(err, osdeps.JobError)
        self.assertTrue(popen.killed and popen.waited)
        self.assertTrue(FakeJob.instances[0].closed)
        self.assertNotIn('resume', self.events)   # it was never allowed to run
        self.assertIn('stopped', str(err))
        self.assertIn('the test child', str(err))

    def test_a_failed_resume_also_ends_the_child_and_closes_the_job(self):
        err, popen = self._spawn(resume_error=OSError('NtResumeProcess failed'))
        self.assertIsInstance(err, osdeps.JobError)
        self.assertTrue(popen.killed)
        self.assertTrue(FakeJob.instances[0].closed)

    def test_macos_is_plain_popen(self):
        with mock.patch('subprocess.Popen') as popen:
            osdeps.spawn_owned(['ls'], stdin=subprocess.DEVNULL, start_new_session=True)
        popen.assert_called_once_with(['ls'], stdin=subprocess.DEVNULL, start_new_session=True)

    def test_no_caller_ignores_the_result_any_more(self):
        for rel in ('native/supervisor.py', 'native/prod_driver.py', 'proxymity/redline_decode.py'):
            text = (ROOT / rel).read_text(encoding='utf-8')
            self.assertIn('spawn_owned', text, rel)
            self.assertNotIn('osdeps.adopt(', text, rel)   # the old call ran after Popen and its False was ignored

    def test_the_driver_refuses_to_launch_when_the_job_cannot_be_made(self):
        import prod_driver
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            control = d / 'control.json'
            control.write_text('{}')
            grants = mock.Mock(run_root=d)
            drv = prod_driver.ProductionDriver(grants, settings_path=d / 's.json', recent_path=d / 'r.json', copy_root=d)
            drv.req = {'control_path': control, 'report_path': d / 'report.json', 'log_path': d / 'run.log'}
            drv.fp, drv.identities, drv.expected = 'fp', {}, object()
            boom = osdeps.JobError('Could not start the proxy worker under Windows process control (x). It was stopped; nothing was left running.')
            with mock.patch.object(prod_driver, 'selection_fingerprint', return_value='fp'), mock.patch.object(osdeps, 'spawn_owned', side_effect=boom):
                with self.assertRaises(prod_driver.StageError) as ctx:
                    drv.launch(object())
            self.assertIn('nothing was left running', str(ctx.exception))
            self.assertIsNone(drv.proc)   # no worker is recorded as running


# ---------------------------------------------------------------------------------------------------------------------
class Item3_SelfTestEncodeCannotHangForever(unittest.TestCase):
    def test_a_stuck_ffmpeg_is_ended_after_the_deadline_and_the_check_fails(self):
        started = []
        real_popen = subprocess.Popen

        def stuck(argv, **kw):   # an ffmpeg that never writes and never ends
            if argv and argv[0] == 'ffmpeg':
                argv = [PY, '-c', 'import time; time.sleep(120)']
                p = real_popen(argv, **kw)
                started.append(p)
                return p
            return real_popen(argv, **kw)
        outcome = {}

        def attempt():
            with tempfile.TemporaryDirectory() as d, mock.patch('subprocess.Popen', stuck), mock.patch.object(wt, 'OVERLAY_DEADLINE', 2.0, create=True):
                try:
                    wt._encode_with_overlay({'tmp': Path(d)}, 'fd')
                    outcome['result'] = 'passed'
                except AssertionError as exc:
                    outcome['result'] = str(exc)
        t = threading.Thread(target=attempt, daemon=True)
        t.start()
        t.join(25)
        try:
            self.assertFalse(t.is_alive(), 'the self-test is still hung 25 s after its 2 s deadline')
            self.assertIn('did not finish', outcome['result'])
            self.assertTrue(started and started[0].poll() is not None, 'the stuck process was not ended and reaped')
        finally:
            for p in started:
                if p.poll() is None:
                    p.kill()
                p.wait(timeout=5)


# ---------------------------------------------------------------------------------------------------------------------
class Item4_JobHandleIsClosedOnFailure(unittest.TestCase):
    def _adopt(self, fail):
        k = FakeKernel32(fail)
        proc = mock.Mock(pid=5)
        with force_windows(), mock.patch.object(osdeps, '_jobs', {}), mock.patch.object(osdeps, '_kernel32', lambda: k), \
                mock.patch.object(osdeps, '_psutil', lambda: FakePsutil()):
            with self.assertRaises(OSError):   # (the old code answered False and carried on)
                osdeps.adopt(proc)
        return k, proc

    def test_open_process_failure_closes_the_job_handle(self):
        k, proc = self._adopt({'open'})
        self.assertIn(('close', 77), k.calls)   # 77 is the job
        proc.kill.assert_called_once()

    def test_assign_failure_closes_both_handles(self):
        k, proc = self._adopt({'assign'})
        self.assertIn(('close', 5), k.calls)    # the process handle
        self.assertIn(('close', 77), k.calls)   # the job handle
        proc.kill.assert_called_once()

    def test_the_error_is_surfaced_in_plain_words(self):
        k = FakeKernel32({'assign'})
        with force_windows(), mock.patch.object(osdeps, '_jobs', {}), mock.patch.object(osdeps, '_kernel32', lambda: k), \
                mock.patch.object(osdeps, '_psutil', lambda: FakePsutil()):
            with self.assertRaises(OSError) as ctx:
                osdeps.adopt(mock.Mock(pid=5), what='REDline')
        self.assertIsInstance(ctx.exception, osdeps.JobError)
        self.assertIn('REDline', str(ctx.exception))
        self.assertIn('AssignProcessToJobObject', str(ctx.exception))


# ---------------------------------------------------------------------------------------------------------------------
class Item5_SelfTestSelection(unittest.TestCase):
    def _main(self, *args):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / 'r.json'
            err = io.StringIO()
            with mock.patch('sys.stderr', err), mock.patch('sys.stdout', io.StringIO()):
                code = wt.main([*args, '--out', str(out)])
            return code, err.getvalue(), out.exists()

    def test_an_unknown_check_name_is_refused_with_a_non_zero_exit(self):
        code, err, wrote = self._main('--only', 'typo')
        self.assertEqual(code, 2)
        self.assertIn('typo', err)
        self.assertIn('python_version', err)   # it lists the real names
        self.assertFalse(wrote)

    def test_an_empty_selection_is_refused(self):
        for value in ('', ',', ' , '):
            code, err, wrote = self._main('--only', value)
            self.assertEqual(code, 2, value)
            self.assertFalse(wrote)

    def test_a_mix_of_good_and_bad_names_is_refused(self):
        self.assertEqual(self._main('--only', 'python_version,nope')[0], 2)

    def test_a_good_name_runs_and_exits_zero(self):
        code, _, wrote = self._main('--only', 'python_version, platform')
        self.assertEqual(code, 0)
        self.assertTrue(wrote)

    def test_paths_report_is_information_not_a_pass(self):
        with tempfile.TemporaryDirectory() as d:
            result = wt.run(only=['paths_report'], out=str(Path(d) / 'r.json'))
        self.assertEqual(result['checks'][0]['status'], 'info')
        self.assertEqual(result['summary']['pass'], 0)
        self.assertEqual(result['summary']['info'], 1)
        self.assertIn('INFO', wt.table(result))

    def test_a_run_that_verified_nothing_does_not_exit_zero(self):
        code, err, _ = self._main('--only', 'paths_report')
        self.assertEqual(code, 3)
        self.assertIn('Nothing was verified', err)

    def test_a_missing_output_drive_folder_is_refused(self):
        self.assertEqual(self._main('--output-drive', '/no/such/folder/anywhere', '--only', 'platform')[0], 2)


# ---------------------------------------------------------------------------------------------------------------------
class Item6_ReportPublicationNeverShowsAPartialFile(unittest.TestCase):
    def _no_links(self):
        return mock.patch('os.link', side_effect=win_error(errno.ENOTSUP))

    def test_a_copy_that_dies_halfway_leaves_nothing_under_the_final_name(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            staged, final = d / 'r.next', d / 'report.json'
            staged.write_bytes(b'A' * 100000)

            def dies_halfway(src, dst, *a):
                dst.write(src.read(40000))
                raise OSError(errno.ENOSPC, 'disk full')
            with self._no_links(), mock.patch('shutil.copyfileobj', dies_halfway):
                with self.assertRaises(OSError):
                    osdeps.publish_exclusive(staged, final)
            self.assertFalse(final.exists(), 'a partial report is visible under the final name')
            self.assertEqual(sorted(p.name for p in d.iterdir()), ['r.next'])   # the staged evidence stays; no stray temporary file
            with self._no_links():   # and a retry works, because nothing blocks the name
                self.assertEqual(osdeps.publish_exclusive(staged, final), 'copy')
            self.assertEqual(final.read_bytes(), b'A' * 100000)

    def test_an_existing_report_is_never_replaced(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            staged, final = d / 'r.next', d / 'report.json'
            staged.write_bytes(b'new')
            final.write_bytes(b'evidence')
            with self._no_links(), self.assertRaises(FileExistsError):
                osdeps.publish_exclusive(staged, final)
            self.assertEqual(final.read_bytes(), b'evidence')
            self.assertEqual(sorted(p.name for p in d.iterdir()), ['r.next', 'report.json'])

    def test_another_publisher_holding_the_lock_is_refused_not_overwritten(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            staged, final = d / 'r.next', d / 'report.json'
            staged.write_bytes(b'new')
            with self._no_links(), mock.patch.object(osdeps, 'try_lock', return_value=False), self.assertRaises(FileExistsError):
                osdeps.publish_exclusive(staged, final)
            self.assertFalse(final.exists())

    def test_where_links_work_the_result_is_the_same_as_before(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            staged, final = d / 'r.next', d / 'report.json'
            staged.write_bytes(b'{}')
            self.assertEqual(osdeps.publish_exclusive(staged, final), 'link')
            self.assertEqual(os.stat(staged).st_ino, os.stat(final).st_ino)   # a hard link, as before
            with self.assertRaises(FileExistsError):
                osdeps.publish_exclusive(staged, final)
            self.assertEqual(sorted(p.name for p in d.iterdir()), ['r.next', 'report.json'])

    def test_a_real_permission_error_is_not_mistaken_for_no_hard_links(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / 's').write_bytes(b'x')
            with mock.patch('os.link', side_effect=PermissionError(errno.EACCES, 'denied')), self.assertRaises(PermissionError):
                osdeps.publish_exclusive(d / 's', d / 'f')
            self.assertFalse((d / 'f').exists())


# ---------------------------------------------------------------------------------------------------------------------
class Item7_LineLimitIsEnforcedWhileTheLineIsAssembled(unittest.TestCase):
    def test_line_limit_counts_across_fragments(self):
        import supervisor
        lim = supervisor.LineLimit(100)
        self.assertFalse(lim.over(b'a' * 60))
        self.assertTrue(lim.over(b'a' * 60))   # 120 bytes, still no newline
        lim = supervisor.LineLimit(100)
        self.assertFalse(lim.over(b'a' * 60 + b'\n' + b'b' * 60))   # a newline starts a new line
        self.assertFalse(lim.over(b'b' * 30 + b'\n'))             # 90 on the second line so far
        self.assertTrue(lim.over(b'c' * 101))                       # exactly one line past the limit

    def _relay(self, total, fragment, newline_every=None):
        import supervisor
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / 'got.bin'
            backend = subprocess.Popen([PY, '-c', "import sys; open(sys.argv[1],'wb').write(sys.stdin.buffer.read())", str(out)],
                                       stdin=subprocess.PIPE, bufsize=0)
            r, w = os.pipe()
            source = os.fdopen(r, 'rb')

            def feeder():
                sent = 0
                try:
                    while sent < total:
                        piece = (b'x' * (fragment - 1) + b'\n') if newline_every and (sent // fragment) % newline_every == newline_every - 1 else b'x' * fragment
                        os.write(w, piece)
                        sent += len(piece)
                except OSError:
                    pass
                finally:
                    try:
                        os.close(w)
                    except OSError:
                        pass
            threading.Thread(target=feeder, daemon=True).start()
            reason = supervisor._relay_threads(backend, lambda: None, source=source)
            backend.stdin.close()
            backend.wait(timeout=15)
            source.close()
            return reason, len(out.read_bytes())

    def test_a_fragmented_oversized_line_is_refused_before_it_is_all_kept(self):
        import supervisor
        reason, forwarded = self._relay(total=supervisor.LIMIT * 2, fragment=1000)   # 4 MiB of 1000-byte fragments, no newline
        self.assertEqual(reason, 'overflow')
        self.assertLessEqual(forwarded, supervisor.LIMIT)   # nothing past the limit was passed on

    def test_many_normal_lines_are_not_mistaken_for_one_long_one(self):
        import supervisor
        reason, forwarded = self._relay(total=supervisor.LIMIT * 2, fragment=1000, newline_every=3)   # a newline every 3000 bytes
        self.assertEqual(reason, 'eof')
        self.assertGreaterEqual(forwarded, supervisor.LIMIT * 2)

    def test_the_posix_relay_uses_the_same_limit(self):
        text = (ROOT / 'native' / 'supervisor.py').read_text(encoding='utf-8')
        self.assertEqual(text.count('lines.over('), 2)   # posix relay and thread relay

    def test_backend_reads_a_request_line_with_a_hard_bound(self):
        import backend_prod

        class Endless:
            """A 30 MB line that never ends, served only in the pieces asked for. Iterating it (the old way) hands over everything at once."""
            def __init__(self):
                self.left, self.asked, self.biggest = 30 * 1024 * 1024, [], 0

            def readline(self, size=-1):
                self.asked.append(size)
                n = self.left if size is None or size < 0 else min(size, self.left)
                self.left -= n
                self.biggest = max(self.biggest, n)
                return 'x' * n if self.left or n == 0 else 'x' * (n - 1) + '\n'

            def __iter__(self):
                line = 'x' * self.left
                self.biggest, self.left = len(line), 0
                yield line + '\n'
        s = Endless()
        line = backend_prod.read_request_line(s)
        self.assertGreater(len(line.encode()), 8192)   # so process() answers "Request too large"
        self.assertLessEqual(s.biggest, 65536)          # no piece of the line was bigger than that
        self.assertEqual(s.left, 0)                     # the rest was thrown away
        self.assertTrue(all(isinstance(a, int) and 0 < a <= 65536 for a in s.asked))

    def test_serve_answers_an_oversized_line_and_carries_on_without_holding_it(self):
        import backend_prod as B

        class Stream:
            def __init__(self, lines):
                self.lines, self.biggest = list(lines), 0

            def readline(self, size=-1):
                if not self.lines:
                    return ''
                head = self.lines[0]
                piece = head if size is None or size < 0 else head[:size]
                self.lines[0] = head[len(piece):]
                if not self.lines[0]:
                    self.lines.pop(0)
                self.biggest = max(self.biggest, len(piece))
                return piece

            def __iter__(self):   # the old reader's way in: whole lines, whatever their size
                while self.lines:
                    line = self.lines.pop(0)
                    self.biggest = max(self.biggest, len(line))
                    yield line
        big = 'x' * (20 * 1024 * 1024) + '\n'
        stream = Stream([big, '{"id":"ok1","kind":"request","request":{"action":"nope","payload":{}}}\n'])
        out = io.StringIO()
        backend = mock.Mock()
        with mock.patch.object(B, '_watch_parent'):
            try:
                B.serve(backend, stdin=stream, stdout=out)
            except Exception:   # a mock backend may fail later; only the reading matters here
                pass
        self.assertLessEqual(stream.biggest, 65536, 'a whole oversized line was read into memory')
        self.assertIn('Request too large', out.getvalue())


# ---------------------------------------------------------------------------------------------------------------------
class Item8_OtherFindings(unittest.TestCase):
    # -- hard-link failure detection reads winerror, keeps EEXIST distinct
    def test_winerror_decides_on_windows(self):
        with force_windows():
            for win in (1, 50, 87, 120, 17):
                self.assertTrue(osdeps.hardlink_unsupported(win_error(errno.EINVAL, win)), win)
            for win in (5, 32):   # access denied, sharing violation: real problems
                self.assertFalse(osdeps.hardlink_unsupported(win_error(errno.EACCES, win)), win)
            self.assertFalse(osdeps.hardlink_unsupported(win_error(errno.EINVAL, 999)))   # an unknown Win32 code is not "no links", whatever the errno
            for win in (80, 183):
                self.assertFalse(osdeps.hardlink_unsupported(win_error(errno.EEXIST, win, FileExistsError)), win)
                self.assertFalse(osdeps.hardlink_unsupported(win_error(errno.EINVAL, win)), win)   # even mislabelled
            self.assertTrue(osdeps.hardlink_unsupported(OSError(errno.ENOTSUP, 'x')))   # no winerror: the errno set
            self.assertFalse(osdeps.hardlink_unsupported(OSError(errno.EACCES, 'x')))

    def test_macos_errno_rules_are_what_they_were(self):
        for code in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.EPERM, errno.EMLINK, errno.EXDEV):
            self.assertTrue(osdeps.hardlink_unsupported(OSError(code, 'x')), code)
        for code in (errno.EINVAL, errno.EACCES, errno.ENOENT):
            self.assertFalse(osdeps.hardlink_unsupported(OSError(code, 'x')), code)
        self.assertFalse(osdeps.hardlink_unsupported(FileExistsError(errno.EEXIST, 'x')))

    def test_publish_no_replace_follows_winerror(self):
        from proxymity import encode
        from proxymity.common import StageError
        with tempfile.TemporaryDirectory() as d, force_windows():
            d = Path(d)
            (d / 'p').write_bytes(b'v')
            with mock.patch('os.link', side_effect=win_error(errno.EINVAL, 87)):
                self.assertEqual(encode.publish_no_replace(d / 'p', d / 'f1'), 'rename')
            (d / 'p2').write_bytes(b'v')
            with mock.patch('os.link', side_effect=win_error(errno.EACCES, 5)), self.assertRaises(StageError):   # old code fell back here
                encode.publish_no_replace(d / 'p2', d / 'f2')
            self.assertFalse((d / 'f2').exists())
            self.assertTrue((d / 'p2').exists())   # and the partial stayed where it was

    # -- full-precision identity; a missing one is refused
    def _world(self, create):
        ps = FakePsutil()
        ps.add(os.getpid(), 1, create=1.0)
        ps.add(101, 1, create=create)
        return ps

    def test_identity_keeps_the_full_creation_time(self):
        ps = self._world(1000.123456789)
        with force_windows(), mock.patch.object(osdeps, '_psutil', lambda: ps):
            ident = osdeps.win_identity(101)
            self.assertEqual(ident, repr(1000.123456789))
            self.assertEqual(osdeps.win_table()[101][1], ident)
            self.assertTrue(osdeps.win_alive(101, ident))
            self.assertFalse(osdeps.win_alive(101, repr(1000.123457)))   # a pid reused within the same hundredth of a second is not the same process

    def test_a_process_without_a_creation_time_has_no_identity_and_is_not_listed(self):
        ps = self._world(None)
        with force_windows(), mock.patch.object(osdeps, '_psutil', lambda: ps):
            self.assertIsNone(osdeps.win_identity(101))
            self.assertNotIn(101, osdeps.win_table())
            self.assertFalse(osdeps.win_alive(101, '0'))
            self.assertFalse(osdeps.win_alive(101, None))

    # -- parent_alive checks who the parent is, not just the pid
    def test_parent_alive_notices_a_reused_pid(self):
        ps, _ = fake_world()
        with force_windows(), mock.patch.object(osdeps, '_psutil', lambda: ps):
            ident = osdeps.win_identity(100)
            self.assertTrue(osdeps.parent_alive(100, ident))
            ps.procs.pop(100)
            ps.add(100, 1, name='someone-else.exe', create=5000.5)   # a new process got the same pid
            self.assertFalse(osdeps.parent_alive(100, ident))
            self.assertTrue(osdeps.parent_alive(100))   # pid only, when no identity could be read at start
            ps.procs.pop(100)
            self.assertFalse(osdeps.parent_alive(100, ident))

    def test_the_backend_watchdog_passes_the_parents_identity(self):
        import backend_prod
        seen = []

        def alive(pid, identity=None):
            seen.append((pid, identity))
            return len(seen) < 2
        with mock.patch.object(osdeps, 'parent_alive', alive), mock.patch.object(backend_prod.time, 'sleep'), \
                mock.patch.object(backend_prod.os, '_exit', side_effect=SystemExit):
            with self.assertRaises(SystemExit):
                backend_prod._watch_parent(mock.Mock(), 4242, 'ident-1')
        self.assertEqual(seen, [(4242, 'ident-1'), (4242, 'ident-1')])

    # -- the Win32 result of terminate is checked
    def test_a_failed_terminate_job_object_is_an_error_and_the_tree_is_still_ended(self):
        k = FakeKernel32({'terminate'})
        ps, _ = fake_world()
        with force_windows(), mock.patch.object(osdeps, '_psutil', lambda: ps), mock.patch.object(osdeps, '_kernel32', lambda: k):
            job = osdeps.JobObject()
            with self.assertRaises(OSError):
                job.terminate()
            with mock.patch.object(osdeps, '_jobs', {100: job}):
                osdeps.group_signal(100, 'kill')   # Windows refused: fall back to ending each process
        self.assertEqual(sorted(c for c in ps.calls if c[0] == 'kill'), [('kill', 100), ('kill', 101), ('kill', 102)])

    # -- the folder dialog is UTF-8 on both sides
    def test_folder_dialog_survives_names_outside_the_ansi_code_page(self):
        name = 'C:\\Users\\Zo\u00eb\\\u0412\u0438\u0434\u0435\u043e \u30d3\u30c7\u30aa'
        seen = {}

        def fake_run(argv, **kw):
            seen['argv'] = argv
            raw = name.encode('utf-8')   # what PowerShell writes once its output encoding is UTF-8
            stdout = raw.decode('cp1252', 'replace') if kw.get('text') or kw.get('encoding') else raw   # what the old call did with it
            return mock.Mock(returncode=0, stdout=stdout)
        with force_windows(), mock.patch('subprocess.run', fake_run):
            self.assertEqual(osdeps.choose_folder('Pick'), name)
        self.assertIn('OutputEncoding', seen['argv'][-1])
        self.assertIn('UTF8Encoding', seen['argv'][-1])

    # -- the self-test: a non-ASCII burn-in name, and a real two-process lock
    def test_the_overlay_check_uses_non_ascii_names(self):
        from proxymity import burnin
        names = []
        real = burnin.make_caption_renderer

        def spy(**kw):
            names.append(kw['filename'])
            return real(**kw)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(burnin, 'make_caption_renderer', spy):
            wt._encode_with_overlay({'tmp': Path(d)}, 'fd')
            outputs = [p.name for p in Path(d).glob('overlay-*')]
        self.assertFalse(names[0].isascii(), names)
        self.assertTrue(outputs and not outputs[0].isascii(), outputs)

    def test_two_process_lock_check_passes_for_real_and_fails_on_a_broken_lock(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIn('another process held it', wt._lock_two_processes({'tmp': Path(d)}))
        with tempfile.TemporaryDirectory() as d, mock.patch.object(osdeps, 'try_lock', return_value=True):   # a lock that never refuses
            with self.assertRaises(AssertionError) as ctx:
                wt._lock_two_processes({'tmp': Path(d)})
        self.assertIn('given the lock', str(ctx.exception))


# ---------------------------------------------------------------------------------------------------------------------
class Item9_PcChecksThatFailWhenWrong(unittest.TestCase):
    def test_the_new_checks_are_registered(self):
        names = [n for n, _ in wt.CHECKS]
        for name in ('folder_link_escape', 'pipe_edge_cases', 'run_lock_two_processes'):
            self.assertIn(name, names)

    def test_link_escape_passes_when_the_folder_code_refuses_links(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIn('symlink', wt._escape({'tmp': Path(d)}))

    def test_link_escape_fails_when_the_folder_code_accepts_a_link(self):
        import prod_folders
        with tempfile.TemporaryDirectory() as d, mock.patch.object(prod_folders, 'check_output', return_value={}):
            with self.assertRaises(AssertionError) as ctx:
                wt._escape({'tmp': Path(d)})
        self.assertIn('check_output accepted', str(ctx.exception))

    def test_link_escape_fails_when_a_run_folder_alias_is_accepted(self):
        import prod_folders
        real_find = prod_folders.RunRegistry.find

        def lenient(self, path):   # the old behaviour for a junction: only symlinks were refused
            return real_find(self, str(Path(path).resolve()))
        with tempfile.TemporaryDirectory() as d, mock.patch.object(prod_folders.RunRegistry, 'find', lenient):
            with self.assertRaises(AssertionError) as ctx:
                wt._escape({'tmp': Path(d)})
        self.assertIn('RunRegistry.find accepted', str(ctx.exception))

    def test_link_escape_adds_a_junction_on_windows(self):
        made = []

        def fake_junction(link, target):   # stands in for `mklink /J` on this Mac: a symlink
            made.append(link.name)
            os.symlink(target, link, target_is_directory=True)
        with tempfile.TemporaryDirectory() as d, force_windows(), mock.patch.object(wt, '_make_junction', fake_junction):
            detail = wt._escape({'tmp': Path(d)})
        self.assertIn('junction', detail)
        self.assertEqual(made, ['escape', 'alias'])

    def test_pipe_edge_cases_pass_here_and_fail_when_a_dead_pipe_is_not_noticed(self):
        self.assertIn('blocked writer freed', wt._pipe_edges({'tmp': Path('.')}))
        with mock.patch.object(osdeps, 'read_exact', return_value=b'x' * 100):
            with self.assertRaises(AssertionError) as ctx:
                wt._pipe_edges({'tmp': Path('.')})
        self.assertIn('expected an empty answer', str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
