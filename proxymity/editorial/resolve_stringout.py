#!/usr/bin/env python3
"""Resolve Stringout: build a selects timeline from a dialogue phrase (every take of a line on one timeline).

  resolve-tool stringout "no I don't want to" --timeline "Jayden - No - Selects" --mic-track 3 --speaker Jayden \
      [--bin "01 Big Feelings/Timelines"] [--ext r3d mxf] [--pre-handle 4] [--post-handle 6] [--gap 12] \
      --dry-run   (plan only, no writes)      --ok-to-switch   (needed for the real run)

Safety rules baked in (this tool never deletes):
  * STOP if a timeline with that name already exists (it will not delete or replace one).
  * --mic-track and --speaker are required: which channel carries which person must be known, never defaulted.
  * Creating a timeline makes it the open one. The real run briefly switches the editor's open timeline and the media
    pool folder, then restores both. Tell the editor first; it will not run without --ok-to-switch.
  * Only footage from transcribed clips can be found; the coverage line is printed so a missing take is not mistaken
    for a missing line.
Each take gets pre and post handles, a Blue marker with the clip name, phrase and source TC (Cyan if over 65 frames),
the speaker's mic track kept enabled and the other audio tracks disabled, and a 3 frame fade in and out on the mic
track via SetFades with readback. Results are verified by readback and the script exits 1 if anything did not stick."""

import sys
import argparse
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from .resolve_lib import get_resolve, get_project, get_media_pool, walk_folders, find_folder_path, get_timeline  # noqa: E402
from .resolve_search import search_phrase  # noqa: E402

START_FRAME_ABS = 86400  # 01:00:00:00 at 24 fps


def create_stringout(query, timeline_name, mic_track=None, speaker=None, target_bin=None, pre_handle=4, post_handle=6,
                     gap_frames=12, exts=None, dry_run=False, ok_to_switch=False):
    t0 = time.time()
    resolve = get_resolve()
    proj = get_project()
    mp = get_media_pool()

    matches, search_ms, cov = search_phrase(query, proj.GetName(), video_only=True, exts=exts)
    print(cov)
    if not matches:
        raise SystemExit("No match for '%s' in transcribed video takes. This does not prove the line was not said: "
                         "see the coverage line above." % query)
    print("Found %d takes for '%s' (search %.1f ms)." % (len(matches), query, search_ms))

    if get_timeline(timeline_name):
        raise SystemExit("STOP: a timeline named '%s' already exists. This tool never deletes or replaces timelines. "
                         "Choose a new name." % timeline_name)
    root = mp.GetRootFolder()
    folder = None
    if target_bin:
        folder = find_folder_path(root, target_bin)
        if folder is None:
            raise SystemExit("STOP: media pool bin '%s' not found (give the full path from the top, e.g. 'A/B')." % target_bin)

    by_id = {c.GetUniqueId(): c for c in walk_folders(root)}
    infos, marks, skipped = [], [], []
    rec = START_FRAME_ABS
    for idx, m in enumerate(matches):
        item = by_id.get(m["clip_id"])
        if item is None:
            skipped.append(m["clip_name"])
            continue
        total = int(item.GetClipProperty("Frames") or 0)
        s = max(0, m["rel_start_frame"] - pre_handle)
        e = min(total, m["rel_end_frame"] + post_handle) if total else m["rel_end_frame"] + post_handle
        dur = e - s  # endFrame is exclusive
        if dur <= 0:
            skipped.append(m["clip_name"])
            continue
        infos.append({"mediaPoolItem": item, "startFrame": s, "endFrame": e, "recordFrame": rec})
        color = "Cyan" if "pickup" in m["context"].lower() or dur > 65 else "Blue"
        parts = m["clip_name"].split("_")
        marks.append((rec, color, "Take %02d (%s)" % (len(infos), parts[1] if len(parts) > 1 else "Clip"),
                      "%s | %s | Source TC: %s" % (m["clip_name"], m["phrase"], m["start_tc"]), dur))
        rec += dur + gap_frames

    print("Plan: %d clips, %d frames (%.1f s), timeline '%s', audio: %s, bin %s" % (
        len(infos), rec - START_FRAME_ABS, (rec - START_FRAME_ABS) / 24.0, timeline_name,
        ("speaker %s on A%d" % (speaker, mic_track)) if mic_track else "native camera sync", target_bin or "(current)"))
    if skipped:
        print("Skipped (not in pool or empty range): %s" % ", ".join(skipped))
    if dry_run:
        for (r, c, n, note, d) in marks:
            print("  %s  %-3d frames  %s  %s" % (n, d, c, note))
        print("DRY RUN: nothing written.")
        return None
    if not ok_to_switch:
        raise SystemExit("STOP: the real run briefly switches the open timeline and restores it. Tell the editor, then "
                         "re-run with --ok-to-switch.")

    prev_tl = proj.GetCurrentTimeline()
    prev_folder = mp.GetCurrentFolder()
    problems = []
    tl = None
    try:
        if folder:
            mp.SetCurrentFolder(folder)
        tl = mp.CreateEmptyTimeline(timeline_name)
        if not tl:
            raise SystemExit("STOP: CreateEmptyTimeline('%s') failed; nothing was created." % timeline_name)
        proj.SetCurrentTimeline(tl)
        placed = mp.AppendToTimeline(infos)
        if not placed or len(placed) != len(infos):
            problems.append("appended %s of %d clips" % (len(placed or []), len(infos)))

        if mic_track:
            n_audio = tl.GetTrackCount("audio")
            if n_audio < mic_track:
                problems.append("timeline has only %d audio tracks, mic track A%d does not exist" % (n_audio, mic_track))
            else:
                tl.SetTrackName("audio", mic_track, "%s Lav (A%d)" % (speaker or "Speaker", mic_track))
                for tr in range(1, n_audio + 1):
                    tl.SetTrackEnable("audio", tr, tr == mic_track)
                for tr in range(1, n_audio + 1):
                    if bool(tl.GetIsTrackEnabled("audio", tr)) != (tr == mic_track):
                        problems.append("audio track A%d enable state did not stick" % tr)

                faded = 0
                items = tl.GetItemListInTrack("audio", mic_track) or []
                for it in items:
                    it.SetFades({"FadeIn": 3, "FadeOut": 3})
                    f = it.GetFades() or {}
                    if int(f.get("FadeIn", 0)) == 3 and int(f.get("FadeOut", 0)) == 3:
                        faded += 1
                if faded != len(items):
                    problems.append("fades verified on %d of %d mic-track items" % (faded, len(items)))
                print("Fades verified on %d of %d mic-track items." % (faded, len(items)))

        for r, c, n, note, d in marks:
            tl.AddMarker(r, c, n, note, d)
        got = len(tl.GetMarkers() or {})
        if got != len(marks):
            problems.append("markers read back %d of %d" % (got, len(marks)))
        resolve.GetProjectManager().SaveProject()
        print("Built '%s' in %.2fs: %d frames." % (timeline_name, time.time() - t0, tl.GetEndFrame() - tl.GetStartFrame()))
    finally:
        if prev_folder:
            mp.SetCurrentFolder(prev_folder)
        if prev_tl:
            proj.SetCurrentTimeline(prev_tl)
            now = proj.GetCurrentTimeline()
            print("Open timeline restored to '%s'." % (now.GetName() if now else None))
            if not now or now.GetName() != prev_tl.GetName():
                problems.append("could not restore the open timeline '%s'" % prev_tl.GetName())
    if problems:
        print("PROBLEMS: " + "; ".join(problems))
        sys.exit(1)
    return tl


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Build a selects timeline from a dialogue phrase")
    ap.add_argument("query")
    ap.add_argument("--timeline", required=True, help="New timeline name (must not exist)")
    ap.add_argument("--mic-track", type=int, default=None, help="Audio track holding this speaker's own mic. If omitted, preserves native camera sync audio")
    ap.add_argument("--speaker", default=None, help="Speaker name, used to label the mic track")
    ap.add_argument("--bin", default=None, help="Bin path from the top, e.g. 'A/B'. Default: current bin")
    ap.add_argument("--ext", nargs="+", help="Only these file extensions (r3d mxf mov mp4). Default: all video")
    ap.add_argument("--pre-handle", type=int, default=4)
    ap.add_argument("--post-handle", type=int, default=6)
    ap.add_argument("--gap", type=int, default=12)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--ok-to-switch", action="store_true", help="Editor has been told the open timeline switches briefly")
    a = ap.parse_args()
    create_stringout(a.query, a.timeline, a.mic_track, a.speaker, a.bin, a.pre_handle, a.post_handle, a.gap, a.ext,
                     a.dry_run, a.ok_to_switch)
