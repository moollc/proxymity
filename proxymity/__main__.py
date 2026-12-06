from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .audioplan import plan_audio
from .common import StageError
from .fixture import run_fixture
from .jobs import build_dry_run_job, refuse_unimplemented
from .preflight import inventory
from .encode import build_job, run_job
from .lab import run_pilot


def read_json(path: str) -> Any:
    with Path(path).open(encoding="utf-8") as f:
        return json.load(f)


def emit(value: Any, path: str | None = None) -> None:
    payload = json.dumps(value, indent=2, sort_keys=True) + "\n"
    if path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("x", encoding="utf-8") as f:
            f.write(payload)
    else:
        sys.stdout.write(payload)


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m proxymity", description="Proxy/dailies preflight, lab encode, QA, publish and resume tools")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("inventory", help="read-only ffprobe inventory")
    p.add_argument("--inputs", required=True, help="JSON object with items[] and optional output_root")
    p.add_argument("--out")
    p = sub.add_parser("plan", help="deterministic mapping plan for one inventory clip")
    p.add_argument("--inventory", required=True); p.add_argument("--clip-id", required=True); p.add_argument("--inputs", required=True); p.add_argument("--context", choices=["source_media_pool", "selected_timeline_override"]); p.add_argument("--out")
    p = sub.add_parser("dry-run", help="show config-derived job preview; never encodes")
    p.add_argument("--inventory", required=True); p.add_argument("--audio-plan", required=True); p.add_argument("--config", required=True); p.add_argument("--clip-id", required=True); p.add_argument("--out")
    p = sub.add_parser("fixture", help="build a small labelled synthetic mapping fixture in a new directory")
    p.add_argument("--out-dir", required=True)
    p = sub.add_parser("pilot", help="run exactly three synthetic encode/QA/publish jobs")
    p.add_argument("--out-dir", required=True)
    p = sub.add_parser("resume", help="resume a saved synthetic pilot after fingerprint and output-hash checks")
    p.add_argument("--run-dir", required=True)
    p = sub.add_parser("encode", help="encode and QA one lab job spec")
    p.add_argument("--spec", required=True)
    p.add_argument("--run-dir", required=True)
    p = sub.add_parser("link", help="Resolve linking remains parent-only and unimplemented here")
    p.add_argument("--project-id"); p.add_argument("--clip-ids", nargs="*"); p.add_argument("--manifest"); p.add_argument("--rollback", action="store_true")
    p = sub.add_parser("editorial", help="Proxymity Editorial Suite: lint, diff, search, index, stringout, view, audio")
    p.add_argument("editorial_args", nargs=argparse.REMAINDER, help="Subcommand and arguments for editorial tools")
    args = parser.parse_args()
    try:
        if args.command == "inventory":
            data = read_json(args.inputs)
            emit(inventory(data["items"], data.get("output_root")), args.out)
        elif args.command == "plan":
            inv = read_json(args.inventory)
            clip = next(x for x in inv["clips"] if x["clip_id"] == args.clip_id)
            value = plan_audio(clip, read_json(args.inputs)["inputs"], args.context)
            emit(value, args.out)
        elif args.command == "dry-run":
            inv = read_json(args.inventory)
            clip = next(x for x in inv["clips"] if x["clip_id"] == args.clip_id)
            emit(build_dry_run_job(clip, read_json(args.audio_plan), read_json(args.config)), args.out)
        elif args.command == "fixture":
            emit(run_fixture(args.out_dir))
        elif args.command == "pilot":
            result = run_pilot(Path(args.out_dir).expanduser().resolve())
            emit(result)
            _announce("synthetic proxy pilot", result["status"] == "PASS")
            if result["status"] != "PASS":
                return 1
        elif args.command == "resume":
            result = run_pilot(Path(args.run_dir).expanduser().resolve(), resume=True)
            emit(result)
            _announce("synthetic proxy resume", result["status"] == "PASS")
            if result["status"] != "PASS":
                return 1
        elif args.command == "encode":
            spec = read_json(args.spec)
            job = build_job(spec)
            emit(run_job(job, Path(args.run_dir).expanduser().resolve()))
            _announce("synthetic proxy encode", True)
        elif args.command == "editorial":
            from .editorial.cli import run_editorial_cli
            return run_editorial_cli(args.editorial_args)
        else:
            if args.command == "link":
                refuse_unimplemented("Resolve link (parent-only runtime gate remains untested)")
            refuse_unimplemented(args.command)
    except (StageError, KeyError, StopIteration, OSError, json.JSONDecodeError) as exc:
        print(f"proxymity: {exc}", file=sys.stderr)
        if args.command in {"pilot", "resume", "encode"}:
            _announce("synthetic proxy run", False)
        return 2
    return 0


def _announce(what: str, passed: bool) -> None:
    if os.environ.get("SPEAK") == "0":
        return
    result = "passed" if passed else "failed"
    try:
        import subprocess
        from . import osdeps
        argv, extra = osdeps.speak_command(f"{what} finished, {result}")
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **extra)  # leak-ok: speaks once as the command ends
    except Exception:
        pass


if __name__ == "__main__":
    raise SystemExit(main())
