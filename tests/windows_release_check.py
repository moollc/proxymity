"""Run installer-windows/check_release_windows.py with a VERSION file that matches the zip."""
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path


def zip_version(zip_path: Path) -> str:
    m = re.fullmatch(r'Proxymity-(\d+\.\d+\.\d+)-Windows(?:-x64)?\.zip', zip_path.name)
    if not m:
        raise ValueError('not a Proxymity Windows zip name: %s' % zip_path.name)
    return m.group(1)


def run_release_checker(
    checker: Path,
    zip_path: Path,
    get_ps1: Path,
    *,
    smoke: bool = False,
    version: str | None = None,
) -> subprocess.CompletedProcess[str]:
    ver = version or zip_version(zip_path)
    cmd = [sys.executable, '-I', str(checker)]
    if smoke:
        cmd.append('--smoke')
    cmd += [str(zip_path.resolve()), str(get_ps1.resolve())]
    with tempfile.TemporaryDirectory() as td:
        Path(td, 'VERSION').write_text(ver + '\n')
        return subprocess.run(cmd, capture_output=True, text=True, cwd=td)