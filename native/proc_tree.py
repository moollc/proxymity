"""Owned-process-tree helpers (staged; used by supervisor.py, backend.py, audit fixtures and tests).

Two routes find this run's processes, and both are needed:
  1. a parent-pid walk from a root (the backend and its children, grandchildren, ...);
  2. an owner tag: the supervisor puts PROXYMITY_OWNED_TAG=<random> in the backend's environment. Every descendant
     inherits it, so a child that started its own session or was reparented to launchd is still found through `ps -E`,
     which lists each process's environment for the same user (Windows: psutil reads each process's environment).
Only pids found by one of these routes are signalled, and each is checked by (pid, start time) first, so a reused
pid is never signalled. Process groups are never signalled."""
import os, subprocess, sys, time
from pathlib import Path
try:
    from proxymity import osdeps
except ImportError:   # run from native/ alone: the package sits one folder up
    sys.path.append(str(Path(__file__).resolve().parent.parent))
    from proxymity import osdeps

OWNER_ENV = 'PROXYMITY_OWNED_TAG'


def _ps(args):
    try:
        return subprocess.run(['ps', *args], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return ''


def table():
    """pid -> (ppid, lstart) for every process on the system. (Windows: psutil; the second item is the creation time.)"""
    if osdeps.IS_WINDOWS:
        return osdeps.win_table()
    rows = {}
    for line in _ps(['-A', '-o', 'pid=,ppid=,lstart=']).splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            rows[int(parts[0])] = (int(parts[1]), parts[2].strip())
    return rows


def descendants(root, tab=None):
    """pid -> lstart for every process whose parent chain reaches root. Root itself is excluded."""
    tab = table() if tab is None else tab
    kids = {}
    for pid, (ppid, _) in tab.items():
        kids.setdefault(ppid, []).append(pid)
    found, seen, stack = {}, {root}, [root]
    while stack:
        for child in kids.get(stack.pop(), []):
            if child not in seen:
                seen.add(child)
                found[child] = tab[child][1]
                stack.append(child)
    return found


def _scan(needle, tab, env):
    """Live (non-zombie) processes whose command line, or with env=True whose environment listing, contains needle."""
    if osdeps.IS_WINDOWS:
        return osdeps.win_scan(needle, tab, env)
    flags = ['-A', '-E', '-ww', '-o', 'pid=,stat=,command='] if env else ['-A', '-ww', '-o', 'pid=,stat=,command=']
    found = {}
    for line in _ps(flags).splitlines():
        if needle not in line:
            continue
        parts = line.split(None, 2)
        if len(parts) < 2 or not parts[0].isdigit():
            continue
        pid = int(parts[0])
        if pid in tab and not parts[1].startswith('Z'):
            found[pid] = tab[pid][1]
    return found


def tagged(tag, tab=None):
    """Live processes whose environment carries this run's owner tag."""
    if not tag:
        return {}
    tab = table() if tab is None else tab
    return _scan(OWNER_ENV + '=' + tag, tab, env=True)


def env_pids(needle):
    """Live processes whose environment contains needle (tests use a unique PROXYMITY_TEST_MARK=<hex>)."""
    return _scan(needle, table(), env=True)


def cmd_pids(needle):
    """Live processes whose command line contains needle (for example a retained run folder path)."""
    return _scan(needle, table(), env=False)


def lstart_of(pid):
    if osdeps.IS_WINDOWS:
        return osdeps.win_identity(pid)
    out = _ps(['-o', 'lstart=', '-p', str(pid)]).strip()
    return out or None


def _alive(pid, lstart):
    """True only if pid still exists, is not a zombie, and started at the recorded time (guards against pid reuse)."""
    if lstart is None:
        return False
    if osdeps.IS_WINDOWS:
        return osdeps.win_alive(pid, lstart)
    out = _ps(['-o', 'lstart=,stat=', '-p', str(pid)]).strip()
    if not out:
        return False
    text, stat = out.rsplit(None, 1)
    return text.strip() == lstart and not stat.startswith('Z')


def is_alive(pid, lstart):
    return _alive(pid, lstart)


def terminate(targets, grace=1.0):
    """targets: {pid: lstart}. TERM each live target, wait up to grace, KILL any still live, then verify.
    Returns a report. Nothing outside targets is signalled."""
    rep = {'targets': len(targets), 'term_sent': [], 'kill_sent': [], 'survivors': [], 'denied': []}

    def send(pid, how, key):
        try:
            osdeps.send_signal(pid, how)
            rep[key].append(pid)
        except ProcessLookupError:
            pass
        except PermissionError:
            rep['denied'].append(pid)

    pending = {p: l for p, l in targets.items() if _alive(p, l)}
    for pid in sorted(pending):
        send(pid, 'term', 'term_sent')
    end = time.monotonic() + grace
    while pending and time.monotonic() < end:
        time.sleep(0.05)
        pending = {p: l for p, l in pending.items() if _alive(p, l)}
    for pid in sorted(pending):
        if _alive(pid, pending[pid]):
            send(pid, 'kill', 'kill_sent')
    end = time.monotonic() + 1.5
    while True:
        rep['survivors'] = sorted(p for p, l in targets.items() if _alive(p, l))
        if not rep['survivors'] or time.monotonic() >= end:
            break
        time.sleep(0.05)
    return rep


def stop_owned_tree(root, tag, grace=1.0):
    """Stop every descendant of root plus every process carrying tag. Excludes root and the calling process."""
    me = os.getpid()
    tab = table()
    found = {**descendants(root, tab), **tagged(tag, tab)}
    targets = {p: l for p, l in found.items() if p not in (root, me)}
    rep = terminate(targets, grace)
    rep.update({'root': root, 'tag_scan': bool(tag), 'found': sorted(targets)})
    return rep
