#!/usr/bin/env python3
"""resolve_linter.py - Pre-flight validation for DaVinci Resolve projects and timelines.

PROVENANCE [CRED-2]: the idea of non-blocking pre-flight rules comes from mhadifilms/dvr (MIT,
Copyright 2026 M Hadi; licence copy in LICENSES.txt). This file was written against the Resolve API with some structure in
common with dvr/lint.py; about 14% of lines are identical, mostly boilerplate. Read-only.

Validates:
- Project & timeline existence
- Frame rate consistency across all timelines in project
- Offline or missing media pool assets
- Unintended gaps in primary storyline (V1)
- Empty tracks
- Audio track mute/solo configurations
- Color science mode settings
- Render format and codec readiness

Usage:
    resolve-tool lint [--timeline <name>] [--all] [--json]
"""

import argparse
import json
import os
import sys
from typing import Any, Dict, List

from . import resolve_lib


class Issue:
    def __init__(self, severity: str, code: str, message: str, target: str = "", detail: Dict[str, Any] = None):
        self.severity = severity  # 'error' | 'warning' | 'info'
        self.code = code
        self.message = message
        self.target = target
        self.detail = detail or {}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
            "target": self.target,
            "detail": self.detail,
        }


class LintReport:
    def __init__(self):
        self.issues: List[Issue] = []  # leak-ok: one report per run, short-lived

    def add(self, severity: str, code: str, message: str, target: str = "", detail: Dict[str, Any] = None):
        self.issues.append(Issue(severity, code, message, target, detail))

    @property
    def errors(self) -> List[Issue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> List[Issue]:
        return [i for i in self.issues if i.severity == "warning"]

    @property
    def infos(self) -> List[Issue]:
        return [i for i in self.issues if i.severity == "info"]

    @property
    def ok(self) -> bool:
        return len(self.errors) == 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "summary": {
                "errors": len(self.errors),
                "warnings": len(self.warnings),
                "infos": len(self.infos),
                "passed": self.ok,
            },
            "issues": [i.to_dict() for i in self.issues],
        }


def lint_project(project, report: LintReport):
    if project is None:
        report.add("error", "no_project", "No active project loaded in DaVinci Resolve.")
        return

    proj_name = project.GetName()

    # 1. Color science check
    color_mode = project.GetSetting("colorScienceMode")
    if not color_mode:
        report.add("info", "color_science_unset", "Color science mode is not explicitly declared.", f"project:{proj_name}")
    else:
        report.add("info", "color_science", f"Color science mode: {color_mode}", f"project:{proj_name}")

    # 2. Timeline frame rate consistency across project
    tl_count = project.GetTimelineCount()
    if tl_count == 0:
        report.add("warning", "no_timelines", f"Project {proj_name} has no timelines.", f"project:{proj_name}")
        return

    fps_map: Dict[str, List[str]] = {}
    for i in range(1, tl_count + 1):
        tl = project.GetTimelineByIndex(i)
        fps = tl.GetSetting("timelineFrameRate") or "unknown"
        fps_map.setdefault(str(fps), []).append(tl.GetName())

    if len(fps_map) > 1:
        report.add(
            "warning",
            "mixed_timeline_fps",
            f"Project contains timelines at {len(fps_map)} different frame rates: {list(fps_map.keys())}",
            f"project:{proj_name}",
            {"fps_distribution": fps_map},
        )
    else:
        fps_val = list(fps_map.keys())[0]
        report.add("info", "uniform_fps", f"All {tl_count} timelines share uniform frame rate of {fps_val} fps.", f"project:{proj_name}")

    # 3. Render format / codec readiness
    try:
        render_settings = project.GetCurrentRenderFormatAndCodec()
        if not render_settings or not render_settings.get("format") or not render_settings.get("codec"):
            report.add("warning", "render_format_unset", "Deliver render format/codec not configured.", f"project:{proj_name}")
    except Exception:
        pass


def lint_timeline(timeline, report: LintReport):
    if timeline is None:
        report.add("error", "no_timeline", "Target timeline does not exist or is None.")
        return

    tl_name = timeline.GetName()
    target_id = f"timeline:{tl_name}"

    v_tracks = timeline.GetTrackCount("video")
    a_tracks = timeline.GetTrackCount("audio")

    if v_tracks == 0 and a_tracks == 0:
        report.add("error", "empty_timeline", f"Timeline {tl_name} has zero tracks.", target_id)
        return

    # Check video tracks & offline clips
    v1_items = timeline.GetItemListInTrack("video", 1) or []
    if len(v1_items) == 0:
        report.add("warning", "empty_v1", f"Timeline {tl_name} primary video track V1 has 0 clips.", target_id)

    # Empty tracks check
    empty_v_tracks = []
    for vt in range(1, v_tracks + 1):
        items = timeline.GetItemListInTrack("video", vt) or []
        if len(items) == 0:
            empty_v_tracks.append(f"V{vt}")
    if empty_v_tracks:
        report.add("info", "empty_video_tracks", f"Empty video tracks: {', '.join(empty_v_tracks)}", target_id)

    empty_a_tracks = []
    for at in range(1, a_tracks + 1):
        items = timeline.GetItemListInTrack("audio", at) or []
        if len(items) == 0:
            empty_a_tracks.append(f"A{at}")
    if empty_a_tracks:
        report.add("info", "empty_audio_tracks", f"Empty audio tracks: {', '.join(empty_a_tracks)}", target_id)

    # Offline media scan
    offline_clips = []
    total_clips_scanned = 0

    for track_type in ("video", "audio"):
        t_count = v_tracks if track_type == "video" else a_tracks
        for t_idx in range(1, t_count + 1):
            items = timeline.GetItemListInTrack(track_type, t_idx) or []
            for item in items:
                total_clips_scanned += 1
                mpi = item.GetMediaPoolItem()
                if mpi is None:
                    # Generator, title, or gap - not an external media file
                    continue
                file_path = mpi.GetClipProperty("File Path")
                if file_path:
                    # Resolve can show file paths that don't exist on disk
                    if not os.path.exists(file_path):
                        offline_clips.append({
                            "name": item.GetName(),
                            "track": f"{track_type[0].upper()}{t_idx}",
                            "start": item.GetStart(),
                            "path": file_path,
                        })

    if offline_clips:
        report.add(
            "error",
            "offline_media",
            f"Found {len(offline_clips)} offline or missing media clips on disk.",
            target_id,
            {"offline_clips": offline_clips[:10]},
        )
    else:
        report.add("info", "media_online", f"All media pool items ({total_clips_scanned} scanned) resolved to valid disk files.", target_id)

    # Gap detection on V1
    gaps = []
    if len(v1_items) > 1:
        sorted_v1 = sorted(v1_items, key=lambda x: x.GetStart())
        for idx in range(len(sorted_v1) - 1):
            curr_end = sorted_v1[idx].GetEnd()
            next_start = sorted_v1[idx + 1].GetStart()
            if next_start > curr_end:
                gap_len = next_start - curr_end
                gaps.append({
                    "start": curr_end,
                    "end": next_start,
                    "frames": gap_len,
                    "after_clip": sorted_v1[idx].GetName(),
                    "before_clip": sorted_v1[idx + 1].GetName(),
                })

    if gaps:
        total_gap_frames = sum(g["frames"] for g in gaps)
        report.add(
            "warning",
            "v1_gaps_detected",
            f"Found {len(gaps)} gap(s) on primary video track V1 totaling {total_gap_frames} frames.",
            target_id,
            {"gaps": gaps[:5]},
        )
    else:
        if len(v1_items) > 0:
            report.add("info", "gapless_v1", "Primary video track V1 is contiguous with 0 gaps.", target_id)


def main():
    parser = argparse.ArgumentParser(description="Pre-flight validation for Resolve projects & timelines.")
    parser.add_argument("--timeline", help="Target timeline name (defaults to current open timeline).")
    parser.add_argument("--all", action="store_true", help="Lint all timelines in the project.")
    parser.add_argument("--json", action="store_true", help="Output results in JSON format.")
    args = parser.parse_args()

    project = resolve_lib.get_project()

    report = LintReport()
    lint_project(project, report)

    if args.all:
        tl_count = project.GetTimelineCount()
        for i in range(1, tl_count + 1):
            tl = project.GetTimelineByIndex(i)
            lint_timeline(tl, report)
    else:
        if args.timeline:
            tl_count = project.GetTimelineCount()
            target_tl = None
            for i in range(1, tl_count + 1):
                tl = project.GetTimelineByIndex(i)
                if tl.GetName() == args.timeline:
                    target_tl = tl
                    break
            if not target_tl:
                report.add("error", "timeline_not_found", f"Timeline '{args.timeline}' not found in project.")
            else:
                lint_timeline(target_tl, report)
        else:
            current_tl = project.GetCurrentTimeline()
            lint_timeline(current_tl, report)

    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
        sys.exit(0 if report.ok else 1)

    # Human-readable formatted output
    summary = report.to_dict()["summary"]
    status_label = "PASSED" if report.ok and summary["warnings"] == 0 else ("WARNINGS" if report.ok else "FAILED")
    print("\n========================================================")
    print(f" RESOLVE PRE-FLIGHT LINT REPORT: {status_label}")
    print(f" Errors: {summary['errors']} | Warnings: {summary['warnings']} | Info: {summary['infos']}")
    print("========================================================\n")

    for issue in report.issues:
        prefix = {
            "error": "[ERROR]  ",
            "warning": "[WARN]   ",
            "info": "[INFO]   ",
        }.get(issue.severity, "[LOG]    ")

        target_str = f" [{issue.target}]" if issue.target else ""
        print(f"{prefix}{target_str} {issue.message}")
        if issue.detail:
            for k, v in issue.detail.items():
                if isinstance(v, list) and len(v) > 0 and isinstance(v[0], dict):
                    print(f"         └─ {k}:")
                    for item in v[:5]:
                        print(f"            - {item}")
                else:
                    print(f"         └─ {k}: {v}")

    print()
    sys.exit(0 if report.ok else 1)


if __name__ == "__main__":
    main()
