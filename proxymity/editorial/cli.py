#!/usr/bin/env python3
"""Proxymity Editorial Suite dispatcher.

  python -m proxymity editorial <command> [options]

Commands (provenance of each module: see ../../CREDITS.md):
  search     Phrase search in Resolve's native transcripts (coverage line first). Read-only
  index      Update the transcript cache; --coverage shows which footage has no transcript
  stringout  Selects timeline from a phrase. Needs --mic-track and --speaker; --dry-run first; never deletes
  view       Stills and contact sheets via Timeline.ExportFrame (no viewer jump)
  audio      Loudness audit of the OPEN timeline; --apply writes clip gain with readback
  lint       Pre-flight checks (offline media, V1 gaps, frame rate, tracks)
  diff       Structural diff of two timelines or a timeline against a JSON snapshot
  audition   Psychoacoustic audition (STOI intelligibility, phone speaker simulation, mono phase, click check)

Run with an interpreter that has Pillow (view), for example
~/.resolve_env/bin/python. Resolve Studio must be running with external scripting enabled."""

import runpy
import sys

COMMANDS = {
    "search": "resolve_search",
    "index": "resolve_indexer",
    "stringout": "resolve_stringout",
    "view": "resolve_viewer",
    "audio": "resolve_audio_auditor",
    "lint": "resolve_linter",
    "diff": "resolve_diff",
    "audition": "resolve_audition",
}
ALIASES = {
    "viewer": "view",
    "level": "audio",
    "linter": "lint",
    "psychoacoustic": "audition",
    "qc": "audition",
    "audio-qc": "audition",
}


def run_editorial_cli(args=None):
    args = list(sys.argv[1:] if args is None else args)
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    if args[0] in ("music-cut", "music"):
        print("'music-cut' is not part of this release", file=sys.stderr)
        return 2
    cmd = ALIASES.get(args[0], args[0])
    if cmd not in COMMANDS:
        print("Unknown editorial command '%s'. Available: %s" % (args[0], ", ".join(COMMANDS)))
        return 1
    sys.argv = ["proxymity editorial " + cmd] + args[1:]
    try:
        runpy.run_module("proxymity.editorial." + COMMANDS[cmd], run_name="__main__", alter_sys=True)
    except ImportError:
        if cmd != "audition":
            raise
        print("'audition' is not part of this release (it needs scipy)", file=sys.stderr)
        return 2
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    return 0


if __name__ == "__main__":
    sys.exit(run_editorial_cli())
