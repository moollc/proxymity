#!/usr/bin/env python3
"""Build a SIMULATED Windows environment for install.py / uninstall.py (tests and push-checks-windows only; not shipped).

    python sim_env.py --case all-good --root DIR -- python install.py --check

Cases: all-good, no-resolve, python310, no-ffmpeg, no-libx264, no-webview2, low-disk, windows7, not-windows.
Makes fake LOCALAPPDATA, APPDATA, ProgramFiles, ProgramData and a shims folder holding fake ffmpeg and ffprobe, and points PATH only at
that folder (the Mac's real ffmpeg is never seen). The simulation switch makes install.py say SIMULATED on every run."""
from __future__ import annotations

import argparse
import stat
import subprocess
import sys
from pathlib import Path

CASES = ("all-good", "no-resolve", "python310", "no-ffmpeg", "no-libx264", "no-webview2", "low-disk", "windows7", "not-windows")
FFMPEG_OK = """#!/bin/sh
case "$*" in
  *-encoders*) printf ' V....D libx264              libx264 H.264 / AVC\\n V....D libx265              libx265 H.265 / HEVC\\n' ;;
  *) printf 'ffmpeg version simulated\\n' ;;
esac
"""
FFMPEG_NO_X264 = """#!/bin/sh
case "$*" in
  *-encoders*) printf ' V....D libopenh264           OpenH264 H.264\\n V....D mpeg4                 MPEG-4 part 2\\n' ;;
  *) printf 'ffmpeg version simulated\\n' ;;
esac
"""
FFPROBE = "#!/bin/sh\nprintf 'ffprobe version simulated\\n'\n"


def _shim(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def make_env(root: Path, case: str = "all-good") -> dict:
    if case not in CASES:
        raise ValueError("unknown case %r" % case)
    root = Path(root)
    local, roaming, pf = root / "LocalAppData", root / "AppData", root / "ProgramFiles"
    pdata, shims, home = root / "ProgramData", root / "shims", root / "home"
    for d in (local, roaming, shims, home, root / "ProgramFiles (x86)"):
        d.mkdir(parents=True, exist_ok=True)
    resolve = pf / "Blackmagic Design" / "DaVinci Resolve"
    if case != "no-resolve":
        resolve.mkdir(parents=True, exist_ok=True)
        (resolve / "Resolve.exe").write_text("simulated")
    modules = pdata / "Blackmagic Design" / "DaVinci Resolve" / "Support" / "Developer" / "Scripting" / "Modules"
    modules.mkdir(parents=True, exist_ok=True)
    (modules / "DaVinciResolveScript.py").write_text("# simulated\n")
    if case != "no-ffmpeg":
        _shim(shims / "ffmpeg", FFMPEG_NO_X264 if case == "no-libx264" else FFMPEG_OK)
    _shim(shims / "ffprobe", FFPROBE)
    env = {
        "PATH": str(shims), "HOME": str(home), "SPEAK": "0", "TMPDIR": str(root),
        "LOCALAPPDATA": str(local), "APPDATA": str(roaming), "PROGRAMFILES": str(pf),
        "PROGRAMFILES(X86)": str(root / "ProgramFiles (x86)"), "PROGRAMDATA": str(pdata),
        "PROXYMITY_SIMULATE_WINDOWS": "6.1.7601" if case == "windows7" else "10.0.22631",
        "PROXYMITY_SIM_WEBVIEW2": "" if case == "no-webview2" else "120.0.2210.91",
    }
    if case == "python310":
        env["PROXYMITY_SIM_PYTHON"] = "3.10.11"
    if case == "low-disk":
        env["PROXYMITY_SIM_FREE_BYTES"] = "400000000"
    if case == "not-windows":
        del env["PROXYMITY_SIMULATE_WINDOWS"]
    return env


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", default="all-good", choices=CASES)
    parser.add_argument("--root", required=True)
    parser.add_argument("cmd", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    cmd = args.cmd[1:] if args.cmd and args.cmd[0] == "--" else args.cmd
    env = make_env(Path(args.root), args.case)
    return subprocess.call(cmd, env=env)


if __name__ == "__main__":
    sys.exit(main())
