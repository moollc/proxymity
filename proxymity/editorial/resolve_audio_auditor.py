#!/usr/bin/env python3
"""Resolve Audio Auditor: loudness and true-peak audit of the OPEN timeline, with an optional leveler.

  resolve-tool audio --timeline "<open timeline>" [--tracks 1 3]                    audit only (read-only)
  resolve-tool audio --timeline "<open>" --tracks 3 --target-lufs -24               audit plus the gain each clip would need
  resolve-tool audio --timeline "<open>" --tracks 3 --target-lufs -24 --apply        write clip gain, read back, re-measure

Rules:
  * The timeline must already be the one open in Resolve (analysis reads -100 on any other). This tool never
    switches the editor's timeline: if it is not open it stops and says so.
  * -100 means "not measured" and is reported as NOT MEASURED, never as a quiet clip.
  * --apply needs explicit --tracks and --target-lufs. The target is an editorial choice: ask the user, do not assume.
    Levelling every take to one loudness removes natural performance dynamics; use it for selects and reviews, not as
    a mix.
  * The first written clip is re-measured to learn whether AnalyzeAudioLevels includes the clip gain; if the result
    contradicts the assumption the tool corrects that clip, or stops, and says so. Every write is read back.
  * Gain is flat per clip (AudioVolume, dB). Peak headroom limits the boost to --max-peak (default -1.0 dBFS)."""

import sys
import argparse
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from .resolve_lib import require_open, frames_to_tc  # noqa: E402


def measure(it):
    try:
        lv = it.AnalyzeAudioLevels("EBU R128") or {}
    except Exception:
        lv = {}
    peak, lufs = lv.get("TruePeak", -100.0), lv.get("Integrated", -100.0)
    return peak, lufs, (peak <= -99.9 and lufs <= -99.9)


def audit(timeline_name, tracks=None, target=None, max_peak=-1.0, apply=False):
    t0 = time.time()
    resolve, proj, tl = require_open(timeline_name)
    n_tracks = tl.GetTrackCount("audio")
    tracks = tracks or list(range(1, n_tracks + 1))
    if apply and (not target_given(target) or not sys.argv.count("--tracks")):
        raise SystemExit("STOP: --apply needs explicit --tracks and --target-lufs (ask the user for the target).")

    print("Auditing '%s', tracks %s. Not listened to: these are measurements." % (tl.GetName(), tracks))
    if target is not None:
        print("Target %.1f LUFS | peak ceiling %.1f dBFS | mode: %s" % (target, max_peak, "APPLY" if apply else "plan only"))
        if not apply:
            print("Plan assumes the measurement already includes each clip's gain; that is only verified on --apply (first clip is re-measured).")
        print()
    hdr = "%-4s %-3s %-30s %-26s %8s %8s %7s  %s" % ("Tr", "#", "Clip", "Record TC", "TruePk", "LUFS", "Gain", "Status")
    print(hdr)
    print("-" * len(hdr))

    clipping = unmeasured = changed = 0
    mode = None  # 'post': measure includes current clip gain; 'pre': it does not
    wrote = False
    for tr in tracks:
        tname = (tl.GetTrackName("audio", tr) or "A%d" % tr).lower()
        track_on = bool(tl.GetIsTrackEnabled("audio", tr))
        for idx, it in enumerate(tl.GetItemListInTrack("audio", tr) or []):
            peak, lufs, none = measure(it)
            gain = float(it.GetProperty("AudioVolume") or 0.0)
            tc = "%s-%s" % (frames_to_tc(it.GetStart()), frames_to_tc(it.GetEnd()))
            status = "OK"
            if none:
                status = "NOT MEASURED"
                unmeasured += 1
            elif peak > max_peak:
                status = "PEAK OVER CEILING"
                clipping += 1
            elif lufs < -36.0 and "scratch" not in tname:
                status = "VERY LOW"
            elif lufs > -18.0 and "music" not in tname:
                status = "VERY LOUD"

            if target is not None and not none and track_on and it.GetClipEnabled() and -50.0 < lufs < -10.0:
                delta = target - lufs
                delta = min(delta, max_peak - peak)  # never boost past the peak ceiling
                if abs(delta) >= 0.5:
                    new_gain = round(gain + delta, 1)
                    status = "NEEDS %+.1f dB (gain %+.1f -> %+.1f)" % (delta, gain, new_gain)
                    if apply:
                        it.SetProperty("AudioVolume", new_gain)
                        if abs(float(it.GetProperty("AudioVolume") or 0.0) - new_gain) > 0.05:
                            status = "FAIL: gain did not stick"
                        else:
                            changed += 1
                            wrote = True
                            p2, l2, none2 = measure(it)
                            if mode is None and not none2:
                                if abs(l2 - lufs) < 0.2:
                                    mode = "pre"  # analysis ignores clip gain: the correct gain is the absolute delta
                                    it.SetProperty("AudioVolume", round(delta, 1))
                                    status = "ADJ gain %+.1f (analysis ignores clip gain, set absolute)" % round(delta, 1)
                                elif abs(l2 - (lufs + (new_gain - gain))) < 0.5:
                                    mode = "post"
                                    status = "ADJ gain %+.1f -> LUFS now %.1f" % (new_gain, l2)
                                else:
                                    print("%-4s %-3d %-30s %s" % ("A%d" % tr, idx + 1, it.GetName()[:30],
                                                                  "STOP: re-measure %.1f matches neither model (was %.1f, gain change %+.1f)" % (l2, lufs, new_gain - gain)))
                                    it.SetProperty("AudioVolume", gain)
                                    sys.exit(1)
                            elif mode == "pre":
                                it.SetProperty("AudioVolume", round(delta, 1))
                                status = "ADJ gain %+.1f" % round(delta, 1)
                            else:
                                status = "ADJ gain %+.1f -> LUFS now %.1f" % (new_gain, l2)
            print("%-4s %-3d %-30s %-26s %8.1f %8.1f %+6.1f  %s" % ("A%d" % tr, idx + 1, it.GetName()[:30], tc, peak, lufs, gain, status))

    if wrote:
        resolve.GetProjectManager().SaveProject()
        print("\nWrote clip gain on %d clips and saved. Re-check with a plain audit; not listened to." % changed)
    print("\nDone in %.2fs. Not measured: %d. Peak over ceiling: %d." % (time.time() - t0, unmeasured, clipping))
    if apply and unmeasured and not changed:
        sys.exit(1)


def target_given(t):
    return t is not None


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Audit (and optionally level) audio on the OPEN timeline")
    ap.add_argument("--timeline", required=True, help="Exact name of the timeline that is open in Resolve")
    ap.add_argument("--tracks", nargs="+", type=int, help="Audio tracks (default: all, audit only)")
    ap.add_argument("--target-lufs", type=float, default=None, help="Plan the gain each clip needs to reach this LUFS")
    ap.add_argument("--max-peak", type=float, default=-1.0)
    ap.add_argument("--apply", action="store_true", help="Write the planned clip gains (needs --tracks and --target-lufs)")
    a = ap.parse_args()
    audit(a.timeline, a.tracks, a.target_lufs, a.max_peak, a.apply)
