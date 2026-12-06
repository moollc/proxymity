"""Owned supervisor (staged, not installed). Runs the backend in its own session with a per-run owner tag in its
environment, relays NDJSON between the host and the backend, and on any shutdown stops every descendant of the
backend, not only its process group. Shutdown order: close the backend's stdin (cooperative), wait up to 2 s, then
stop the owned tree (parent-pid walk plus owner tag: TERM, 1 s grace, KILL, verify). If PROXYMITY_SUPERVISOR_REPORT is
set, the shutdown report is written there as JSON.
A SIGKILLed supervisor cannot run this. The backend has a watchdog for that case (backend.py _watch_parent).
Windows: no sessions or signals. The backend is put in a kill-on-close Job Object (proxymity/osdeps.py), so its whole tree also ends if
this process dies; the relay uses two threads because select() cannot watch a pipe there. macOS behaviour is unchanged."""
import json, os, selectors, signal, subprocess, sys, threading, time, uuid
from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parent.parent))   # the proxymity package (osdeps) sits one folder up
import proc_tree
from proxymity import osdeps

LIMIT = 2097152  # 2 MiB: state carries bounded JPEG data URIs (thumb <= 60 KB, preview <= 400 KB each)


class LineLimit:
    """Byte limit on ONE line, counted while the line is being assembled from whatever fragments arrive. over(data) is True as soon as the line
    in progress has passed `limit` bytes without its newline, so an oversized line is refused before it is in memory (the relay reads 8 KiB at a
    time and passes nothing on after True). The newline itself is not counted."""

    def __init__(self, limit: int = LIMIT):
        self.limit, self.n = limit, 0

    def over(self, data: bytes) -> bool:
        parts = data.split(b'\n')
        n = self.n
        for i, part in enumerate(parts):
            n += len(part)
            if n > self.limit:
                return True
            if i < len(parts) - 1:
                n = 0   # a newline ended the line
        self.n = n
        return False


def _own_group():
    """macOS: NSTask may already start its child as a group leader. Otherwise create a fresh session; never signal a group not led by us."""
    if os.getpgrp() != os.getpid():
        os.setsid()
    if os.getpgrp() != os.getpid():
        raise RuntimeError('cannot establish owned process group')


def _backend_defaults():
    # The backend and its children get default TERM/INT so the owned-tree stop can end them (KILL is the fallback).
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    signal.signal(signal.SIGINT, signal.SIG_DFL)


def _relay_posix(backend, remember):
    """Host stdin -> backend stdin with non-blocking descriptors. Returns the reason the relay ended."""
    infd, outfd = 0, backend.stdin.fileno()
    os.set_blocking(infd, False)
    os.set_blocking(outfd, False)
    sel = selectors.DefaultSelector()
    sel.register(infd, selectors.EVENT_READ)
    buf = bytearray()
    lines = LineLimit()
    reason = None
    next_sample = 0.0
    while reason is None:
        if time.monotonic() >= next_sample:
            remember()
            next_sample = time.monotonic() + 1.0
        if backend.poll() is not None:
            reason = 'backend-exit'
            break
        for key, _ in sel.select(.05):
            if key.fd == infd:
                try:
                    data = os.read(infd, 8192)
                except BlockingIOError:
                    continue
                except OSError:
                    data = b''
                if not data:
                    reason = 'eof'
                    break
                if len(buf) + len(data) > LIMIT or lines.over(data):   # a backlog or one line past the limit, before it is kept
                    reason = 'overflow'
                    break
                buf.extend(data)
            else:
                try:
                    n = os.write(outfd, buf)
                except BlockingIOError:
                    continue
                except OSError:
                    reason = 'backend-pipe'
                    break
                del buf[:n]
        try:
            sel.get_key(outfd)
        except KeyError:
            if buf:
                sel.register(outfd, selectors.EVENT_WRITE)
        else:
            if not buf:
                sel.unregister(outfd)
    return reason


def _relay_threads(backend, remember, source=None):
    """Windows: a thread copies host stdin to the backend's stdin (blocking reads and writes); this thread samples the process tree and watches
    the backend. Same reasons as the POSIX relay: eof, backend-exit, backend-pipe, overflow (one line longer than LIMIT, counted across fragments).
    `source` is the host-side binary stream (default: stdin); tests pass a pipe."""
    source = source or sys.stdin.buffer
    box = {'reason': None}
    lines = LineLimit()

    def pump():
        fd = backend.stdin.fileno()
        while box['reason'] is None:
            try:
                data = source.read1(8192) if hasattr(source, 'read1') else source.read(8192)
            except (OSError, ValueError):
                data = b''
            if not data:
                box['reason'] = box['reason'] or 'eof'
                return
            if lines.over(data):   # one line past LIMIT bytes, fragment by fragment: refused before it is passed on
                box['reason'] = 'overflow'
                return
            view = memoryview(data)
            try:
                while view:
                    view = view[os.write(fd, view):]
            except OSError:
                box['reason'] = box['reason'] or 'backend-pipe'
                return
    threading.Thread(target=pump, name='relay-host-to-backend', daemon=True).start()
    next_sample = 0.0
    while box['reason'] is None:
        if time.monotonic() >= next_sample:
            remember()
            next_sample = time.monotonic() + 1.0
        if backend.poll() is not None:
            box['reason'] = 'backend-exit'
            break
        time.sleep(.05)
    return box['reason']


def main():
    if not osdeps.IS_WINDOWS:
        _own_group()
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    if not osdeps.IS_WINDOWS:
        signal.signal(signal.SIGPIPE, signal.SIG_IGN)

    tag = uuid.uuid4().hex
    report_path = os.environ.get('PROXYMITY_SUPERVISOR_REPORT')
    extra = osdeps.launch_kwargs(group=True) if osdeps.IS_WINDOWS else {'preexec_fn': _backend_defaults}
    try:   # Windows: created suspended, put in the Job Object that ends its whole tree if we die, then started; macOS: plain Popen
        backend = osdeps.spawn_owned([sys.executable, *sys.argv[1:]], what='the Proxymity backend', stdin=subprocess.PIPE, bufsize=0, close_fds=True,
                                     env={**os.environ, **osdeps.utf8_env(), proc_tree.OWNER_ENV: tag}, **extra)
    except osdeps.JobError as exc:   # the child was stopped; say why and leave
        sys.stderr.write(f'{exc}\n')
        sys.exit(1)
    known = {backend.pid: proc_tree.lstart_of(backend.pid)}

    def remember():
        """Record the backend's descendants seen now. Children orphaned later are still found by owner tag."""
        try:
            tab = proc_tree.table()
            known.update(proc_tree.descendants(backend.pid, tab))
            known.update(proc_tree.tagged(tag, tab))
        except Exception:
            pass

    reason = _relay_threads(backend, remember) if osdeps.IS_WINDOWS else _relay_posix(backend, remember)

    # Snapshot before the backend can exit: children orphaned after its exit are found by owner tag only.
    remember()
    try:
        backend.stdin.close()
    except OSError:
        pass
    end = time.monotonic() + 2.0
    while backend.poll() is None and time.monotonic() < end:
        time.sleep(.05)
    exited_in_time = backend.poll() is not None
    remember()
    rep = proc_tree.terminate(known, grace=1.0)
    rep.update({'reason': reason, 'tag': tag, 'backend_pid': backend.pid, 'backend_exit_within_2s': exited_in_time,
                'backend_returncode': backend.returncode, 'known': len(known)})
    if report_path:
        Path(report_path).write_text(json.dumps(rep, indent=1, sort_keys=True), encoding='utf-8')
    osdeps.terminate_group_now()   # macOS: SIGKILL to our own group; Windows: end the Job Object(s), then this process


if __name__ == '__main__':
    main()
