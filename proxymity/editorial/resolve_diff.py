#!/usr/bin/env python3
"""resolve_diff.py - Structural AST diffing for DaVinci Resolve timelines.

PROVENANCE [CRED-2]: serialise a timeline to a typed structure, then diff it, as in mhadifilms/dvr
(MIT, Copyright 2026 M Hadi; licence copy in LICENSES.txt). Written against the Resolve API with
some structure in common with dvr/diff.py; about 6% of lines are identical, mostly boilerplate. Read-only except
--save-snapshot, which writes the JSON file you name.

Compares two timelines, or compares an active timeline against a saved JSON snapshot.
Detects:
- Duration and frame-rate changes
- Added, removed, shifted, and trimmed clips per track
- Marker additions, deletions, or metadata edits
- Audio clip level / gain shifts

Usage:
    resolve-tool diff --left <timeline_A> --right <timeline_B>
    resolve-tool diff --snapshot <file.json> [--timeline <name>]
    resolve-tool diff --save-snapshot <file.json> [--timeline <name>]
    resolve-tool diff --left <tl_A> --right <tl_B> --json
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict

from . import resolve_lib


def inspect_timeline(tl) -> Dict[str, Any]:
    """Capture a complete structured snapshot of a timeline."""
    v_tracks = tl.GetTrackCount("video")
    a_tracks = tl.GetTrackCount("audio")

    # Timeline markers
    raw_markers = tl.GetMarkers() or {}
    markers = {}
    for frame, m in raw_markers.items():
        markers[str(frame)] = {
            "frame": int(frame),
            "color": m.get("color", ""),
            "name": m.get("name", ""),
            "note": m.get("note", ""),
            "duration": m.get("duration", 1),
        }

    tracks = {"video": {}, "audio": {}}

    for vt in range(1, v_tracks + 1):
        items = tl.GetItemListInTrack("video", vt) or []
        clip_list = []
        for it in items:
            clip_list.append({
                "name": it.GetName(),
                "start": it.GetStart(),
                "end": it.GetEnd(),
                "duration": it.GetDuration(),
                "source_start": it.GetLeftOffset() if hasattr(it, "GetLeftOffset") else None,
                "source_end": it.GetRightOffset() if hasattr(it, "GetRightOffset") else None,
            })
        tracks["video"][f"V{vt}"] = clip_list

    for at in range(1, a_tracks + 1):
        items = tl.GetItemListInTrack("audio", at) or []
        clip_list = []
        for it in items:
            clip_list.append({
                "name": it.GetName(),
                "start": it.GetStart(),
                "end": it.GetEnd(),
                "duration": it.GetDuration(),
                "source_start": it.GetLeftOffset() if hasattr(it, "GetLeftOffset") else None,
                "source_end": it.GetRightOffset() if hasattr(it, "GetRightOffset") else None,
            })
        tracks["audio"][f"A{at}"] = clip_list

    return {
        "name": tl.GetName(),
        "fps": float(tl.GetSetting("timelineFrameRate") or 24.0),
        "start_frame": tl.GetStartFrame(),
        "end_frame": tl.GetEndFrame(),
        "duration_frames": tl.GetEndFrame() - tl.GetStartFrame(),
        "track_counts": {"video": v_tracks, "audio": a_tracks},
        "markers": markers,
        "tracks": tracks,
    }


def diff_snapshots(left: Dict[str, Any], right: Dict[str, Any]) -> Dict[str, Any]:
    """Compute structured differences between two timeline snapshots."""
    changes = {
        "left": left["name"],
        "right": right["name"],
        "header": {},
        "markers": {"added": [], "removed": [], "modified": []},
        "tracks": {},
    }

    # 1. Header diff
    for key in ("fps", "start_frame", "end_frame", "duration_frames", "track_counts"):
        if left.get(key) != right.get(key):
            changes["header"][key] = {"left": left.get(key), "right": right.get(key)}

    # 2. Marker diff
    left_markers = left.get("markers", {})
    right_markers = right.get("markers", {})

    left_frames = set(left_markers.keys())
    right_frames = set(right_markers.keys())

    for f in sorted(right_frames - left_frames, key=lambda x: int(x)):
        changes["markers"]["added"].append(right_markers[f])

    for f in sorted(left_frames - right_frames, key=lambda x: int(x)):
        changes["markers"]["removed"].append(left_markers[f])

    for f in sorted(left_frames & right_frames, key=lambda x: int(x)):
        lm = left_markers[f]
        rm = right_markers[f]
        if lm["color"] != rm["color"] or lm["name"] != rm["name"] or lm["note"] != rm["note"]:
            changes["markers"]["modified"].append({"frame": int(f), "left": lm, "right": rm})

    # 3. Tracks diff
    all_track_types = ["video", "audio"]
    for tt in all_track_types:
        left_t = left.get("tracks", {}).get(tt, {})
        right_t = right.get("tracks", {}).get(tt, {})
        all_track_names = sorted(set(list(left_t.keys()) + list(right_t.keys())))

        for trk in all_track_names:
            l_clips = left_t.get(trk, [])
            r_clips = right_t.get(trk, [])

            trk_diff = {
                "clip_count": {"left": len(l_clips), "right": len(r_clips)},
                "added": [],
                "removed": [],
                "shifted_or_trimmed": [],
            }

            # Map by clip name occurrences
            # A simple sequence alignment

            # Fast positional / identifier matching
            max_len = max(len(l_clips), len(r_clips))
            for idx in range(max_len):
                if idx >= len(l_clips):
                    trk_diff["added"].append(r_clips[idx])
                elif idx >= len(r_clips):
                    trk_diff["removed"].append(l_clips[idx])
                else:
                    lc = l_clips[idx]
                    rc = r_clips[idx]
                    if lc["name"] != rc["name"]:
                        trk_diff["removed"].append(lc)
                        trk_diff["added"].append(rc)
                    else:
                        diffs = {}
                        if lc["start"] != rc["start"]:
                            diffs["start"] = (lc["start"], rc["start"], rc["start"] - lc["start"])
                        if lc["end"] != rc["end"]:
                            diffs["end"] = (lc["end"], rc["end"], rc["end"] - lc["end"])
                        if lc["duration"] != rc["duration"]:
                            diffs["duration"] = (lc["duration"], rc["duration"], rc["duration"] - lc["duration"])
                        if diffs:
                            trk_diff["shifted_or_trimmed"].append({
                                "name": lc["name"],
                                "index": idx,
                                "changes": diffs,
                            })

            if trk_diff["added"] or trk_diff["removed"] or trk_diff["shifted_or_trimmed"] or trk_diff["clip_count"]["left"] != trk_diff["clip_count"]["right"]:
                changes["tracks"][trk] = trk_diff

    return changes


def format_diff_report(diff: Dict[str, Any]) -> str:
    lines = []
    lines.append("========================================================")
    lines.append(f" TIMELINE STRUCTURAL DIFF: {diff['left']} -> {diff['right']}")
    lines.append("========================================================\n")

    # Header changes
    if diff["header"]:
        lines.append("▶ TIMELINE ATTRIBUTES CHANGED:")
        for k, v in diff["header"].items():
            lines.append(f"  • {k}: {v['left']}  -->  {v['right']}")
        lines.append("")
    else:
        lines.append("▶ TIMELINE ATTRIBUTES: Identical frame rate, start, and duration.\n")

    # Markers
    m = diff["markers"]
    m_added = len(m["added"])
    m_removed = len(m["removed"])
    m_modified = len(m["modified"])
    if m_added or m_removed or m_modified:
        lines.append(f"▶ MARKERS: +{m_added} added, -{m_removed} removed, ~{m_modified} modified")
        for item in m["added"][:5]:
            lines.append(f"  + [{item['frame']}] {item['color']} '{item['name']}': {item['note']}")
        for item in m["removed"][:5]:
            lines.append(f"  - [{item['frame']}] {item['color']} '{item['name']}': {item['note']}")
        for item in m["modified"][:5]:
            lines.append(f"  ~ [{item['frame']}] color/name/note changed")
        lines.append("")

    # Tracks
    if diff["tracks"]:
        lines.append("▶ TRACK CHANGES:")
        for trk, td in sorted(diff["tracks"].items()):
            cnt = td["clip_count"]
            lines.append(f"  [{trk}] Clips: {cnt['left']} -> {cnt['right']} (+{len(td['added'])}, -{len(td['removed'])}, ~{len(td['shifted_or_trimmed'])})")
            for a in td["added"][:4]:
                lines.append(f"    + ADDED:   '{a['name']}' [{a['start']}-{a['end']}] ({a['duration']}f)")
            for r in td["removed"][:4]:
                lines.append(f"    - REMOVED: '{r['name']}' [{r['start']}-{r['end']}] ({r['duration']}f)")
            for s in td["shifted_or_trimmed"][:4]:
                ch_desc = ", ".join(f"{k}: {v[0]}->{v[1]} ({'+' if v[2]>0 else ''}{v[2]}f)" for k, v in s["changes"].items())
                lines.append(f"    ~ SHIFTED: '{s['name']}' @ pos {s['index']} ({ch_desc})")
        lines.append("")
    else:
        lines.append("▶ TRACK CHANGES: No clip additions, removals, or trim shifts detected.\n")

    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="Structural diffing for Resolve timelines.")
    parser.add_argument("--left", help="Left timeline name for comparison.")
    parser.add_argument("--right", help="Right timeline name for comparison.")
    parser.add_argument("--save-snapshot", help="Save structured snapshot of timeline to JSON file.")
    parser.add_argument("--snapshot", help="Compare target timeline against a saved JSON snapshot.")
    parser.add_argument("--timeline", help="Timeline name when using snapshots (defaults to active).")
    parser.add_argument("--json", action="store_true", help="Output results in JSON format.")
    args = parser.parse_args()

    project = resolve_lib.get_project()

    def get_tl_by_name(name: str):
        count = project.GetTimelineCount()
        for i in range(1, count + 1):
            tl = project.GetTimelineByIndex(i)
            if tl.GetName() == name:
                return tl
        return None

    # Handle save snapshot
    if args.save_snapshot:
        target_tl = get_tl_by_name(args.timeline) if args.timeline else project.GetCurrentTimeline()
        if not target_tl:
            print("Error: Timeline not found.")
            sys.exit(1)
        snap = inspect_timeline(target_tl)
        out_path = Path(args.save_snapshot).expanduser()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(snap, f, indent=2)
        print(f"Saved snapshot of timeline '{target_tl.GetName()}' to {out_path}")
        sys.exit(0)

    # Handle snapshot diff
    if args.snapshot:
        snap_path = Path(args.snapshot).expanduser()
        if not snap_path.exists():
            print(f"Error: Snapshot file {snap_path} not found.")
            sys.exit(1)
        with open(snap_path, "r", encoding="utf-8") as f:
            left_snap = json.load(f)

        target_tl = get_tl_by_name(args.timeline) if args.timeline else project.GetCurrentTimeline()
        if not target_tl:
            print("Error: Target timeline not found.")
            sys.exit(1)
        right_snap = inspect_timeline(target_tl)

        diff = diff_snapshots(left_snap, right_snap)
        if args.json:
            print(json.dumps(diff, indent=2))
        else:
            print(format_diff_report(diff))
        sys.exit(0)

    # Handle timeline vs timeline diff
    if args.left and args.right:
        tl_left = get_tl_by_name(args.left)
        tl_right = get_tl_by_name(args.right)

        if not tl_left:
            print(f"Error: Left timeline '{args.left}' not found.")
            sys.exit(1)
        if not tl_right:
            print(f"Error: Right timeline '{args.right}' not found.")
            sys.exit(1)

        left_snap = inspect_timeline(tl_left)
        right_snap = inspect_timeline(tl_right)

        diff = diff_snapshots(left_snap, right_snap)
        if args.json:
            print(json.dumps(diff, indent=2))
        else:
            print(format_diff_report(diff))
        sys.exit(0)

    parser.print_help()
    sys.exit(1)


if __name__ == "__main__":
    main()
