#!/usr/bin/env python3
"""Copy the canonical editorial scripts into the proxymity.editorial package so there is ONE source of truth.

  python3 tools/sync_editorial.py [--check]

Set PROXYMITY_EDITORIAL_SCRIPTS to the folder that holds resolve_*.py (default: skills/resolve-editing/scripts
next to this checkout, or one directory above when this tree sits inside a larger workspace).

Provenance (see ../CREDITS.md): resolve_music_cut.py is a modified derivative of Apache-2.0 code
(wassermanproductions/unofficial-davinci-mcp, CRED-3). Keep proxymity/THIRD_PARTY/ with the package whenever it is
redistributed."""
import os
import re
import subprocess
import sys
from pathlib import Path

DST = Path(__file__).resolve().parents[1] / "proxymity" / "editorial"
MODS = ["resolve_lib", "resolve_indexer", "resolve_search", "resolve_stringout", "resolve_viewer",
        "resolve_audio_auditor", "resolve_linter", "resolve_diff", "resolve_music_cut", "resolve_audition"]
IMPORT_RE = re.compile(r"^(\s*)from (%s) import" % "|".join(MODS), re.M)
PLAIN_RE = re.compile(r"^(\s*)import (%s)(\s+as\s+\w+)?[ \t]*$" % "|".join(MODS), re.M)


def editorial_src() -> Path:
    raw = os.environ.get("PROXYMITY_EDITORIAL_SCRIPTS", "").strip()
    if raw:
        path = Path(raw).expanduser().resolve()
        if path.is_dir():
            return path
        raise SystemExit(f"PROXYMITY_EDITORIAL_SCRIPTS is not a directory: {path}")
    root = Path(__file__).resolve().parents[1]
    for candidate in (
        root.parent / "skills" / "resolve-editing" / "scripts",
        root / "skills" / "resolve-editing" / "scripts",
    ):
        if candidate.is_dir():
            return candidate.resolve()
    raise SystemExit(
        "Editorial script source not found. Set PROXYMITY_EDITORIAL_SCRIPTS to the resolve_*.py folder."
    )


def render(mod, src: Path):
    text = (src / (mod + ".py")).read_text()
    text = IMPORT_RE.sub(r"\1from .\2 import", text)
    text = PLAIN_RE.sub(r"\1from . import \2\3", text)
    note = ""
    lines = text.splitlines(keepends=True)
    at = 1 if lines and lines[0].startswith("#!") else 0
    return "".join(lines[:at]) + note + "".join(lines[at:])


def main():
    src = editorial_src()
    check = "--check" in sys.argv
    drift = 0
    for mod in MODS:
        want = render(mod, src)
        path = DST / (mod + ".py")
        have = path.read_text() if path.exists() else None
        if have == want:
            print("same   ", mod)
            continue
        drift += 1
        if check:
            print("DRIFT  ", mod, "(missing)" if have is None else "(differs)")
            continue
        if have is not None:
            env = dict(os.environ, MOVED_BY="sync_editorial")
            subprocess.run([os.path.expanduser("~/.local/bin/moved"), str(path)], check=True, env=env, stdout=subprocess.DEVNULL)
        path.write_text(want)
        print("written", mod)
    sys.exit(1 if (check and drift) else 0)


if __name__ == "__main__":
    main()