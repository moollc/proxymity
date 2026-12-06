"""Production process boundary. Validate the host envelope, then exec the production worker (same PID, same process group).
If validation fails, write a create-only FAIL report and exit; a prior report is never replaced."""
import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from prod_selection import stable_identity
from proxymity import osdeps


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def _fail(report, reason):
    try:
        if report is not None:
            with report.open('x', encoding='utf-8') as f:
                json.dump({'status': 'FAIL', 'error': 'guard: ' + reason, 'jobs': [], 'linking_enabled': False}, f)
    except (OSError, ValueError):
        pass
    print('guard: ' + reason, file=sys.stderr)
    return 2


def main() -> int:
    report = None
    try:
        env = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
        report = Path(env['report'])
        root = Path(env['workspace']).resolve(strict=True)
        control = Path(env['control']).resolve(strict=True)
        report_dir = report.parent.resolve(strict=True)
        if root not in control.parents or (report_dir != root and root not in report_dir.parents):
            raise ValueError('workspace boundary changed')
        if report.exists() or report.is_symlink():
            raise ValueError('report already exists')
        if not (root / 'backend-run-index.json').is_file():
            raise ValueError('run index missing')
        if _sha(control) != env['control_sha256']:
            raise ValueError('worker control changed')
        for name, expected in env['identities'].items():
            if stable_identity(name) != expected:
                raise ValueError('source identity changed')
    except Exception as exc:
        return _fail(report, str(exc))
    argv = [sys.executable, '-m', 'proxymity.production_worker', str(control)]
    if osdeps.IS_WINDOWS or 'parent_pid' not in env:
        # Windows Job Object is held by the backend and kills the complete tree on close.
        return osdeps.exec_replace(argv)
    parent = env['parent_pid']
    if os.getpgrp() != os.getpid() or not osdeps.parent_alive(parent):
        return _fail(report, 'worker group or parent unavailable')
    def stop_group(_signum, _frame):
        os.killpg(os.getpgrp(), signal.SIGKILL)
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, stop_group)
    worker = subprocess.Popen(argv, stdin=subprocess.DEVNULL)
    while True:
        if not osdeps.parent_alive(parent):
            # Guard leads its own session; kill only this owned group, including us.
            os.killpg(os.getpgrp(), signal.SIGKILL)
        result = worker.poll()
        if result is not None:
            return result
        time.sleep(0.1)


if __name__ == '__main__':
    raise SystemExit(main())
