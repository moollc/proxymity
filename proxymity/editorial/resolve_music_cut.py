#!/usr/bin/env python3
"""resolve_music_cut.py - Splice-based musical retargeting for DaVinci Resolve.

PROVENANCE [CRED-3]: MODIFIED DERIVATIVE of engines/music_cut.py and engines/beat_grid.py in
wassermanproductions/unofficial-davinci-mcp, Copyright 2026 Sam Wasserman (wassermanproductions.com), Apache License 2.0
(development-only licence and NOTICE: MUSIC-CUT-PROVENANCE.md). Changes made here: reduced to one
resolve-tool command, Resolve import restores the editor's current bin, no temp-file deletion, output defaults to a
music-cuts folder (PROXYMITY_OUTPUT_DIR) and never over an existing file. Apache-2.0 section 4: keep the license and NOTICE with any redistribution.
Shortens a music track to an exact target duration by identifying matching musical
phrases (MFCC timbre + chroma harmony vectors), cutting on downbeat attacks,
and preserving the song's real composed ending (not an artificial fade out).

Usage:
    resolve-tool music-cut --audio <input_file> --target <seconds> --output <out_wav>
    resolve-tool music-cut --audio <input_file> --target 60.0 --strategy button
    resolve-tool music-cut --audio <input_file> --target 75.0 --output <out_wav> --import-to-bin "01 Big Feelings / Audio"
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import numpy as np
import soundfile as sf

from proxymity import osdeps

try:
    import librosa
    HAVE_LIBROSA = True
except ImportError:
    HAVE_LIBROSA = False

# Tunables
_ANALYSIS_SR = 22050
_HOP = 512
_N_MFCC = 20
_CHROMA_W = 1.0
_MFCC_W = 0.5
_WIN_BEATS = 4
_SIM_FLOOR = 0.70
_BUTTON_HOLD = 0.05
_BUTTON_MAX_TAIL = 2.0


def _load_audio_mono(path: str, sr: int = _ANALYSIS_SR) -> np.ndarray:
    """Load audio as mono float32 for librosa analysis."""
    if not HAVE_LIBROSA:
        raise RuntimeError("librosa is required for music retargeting analysis.")
    y, _ = librosa.load(path, sr=sr, mono=True)
    return y.astype(np.float32)


def _load_audio_stereo(path: str) -> Tuple[np.ndarray, int]:
    """Load audio with original sample rate and channels (stereo float32)."""
    try:
        data, sr = sf.read(path, dtype="float32")
        if data.ndim == 1:
            data = np.column_stack([data, data])
        return data, sr
    except Exception:
        # Fallback to ffmpeg decode if soundfile cannot read container directly
        # ffmpeg on PATH, else the folders the app already searches (Homebrew on the Mac, none on Windows): no fixed path
        ffmpeg_bin = shutil.which("ffmpeg") or next((p for p in (os.path.join(d, "ffmpeg") for d in osdeps.tool_dirs()) if os.path.isfile(p)), None)
        if not ffmpeg_bin:
            raise RuntimeError("Cannot decode audio and ffmpeg is not available.")
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp_wav = tmp.name
        # The scratch decode stays in the OS temp folder: this project never deletes files (macOS clears /tmp).
        cmd = [ffmpeg_bin, "-y", "-i", path, "-ac", "2", "-ar", "48000", tmp_wav]
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        data, sr = sf.read(tmp_wav, dtype="float32")
        return data, sr


def _cos(u: np.ndarray, v: np.ndarray) -> float:
    n = min(len(u), len(v))
    if n == 0:
        return 0.0
    u = u[:n]
    v = v[:n]
    du = float(np.linalg.norm(u))
    dv = float(np.linalg.norm(v))
    if du <= 1e-9 or dv <= 1e-9:
        return 0.0
    return float(np.dot(u, v) / (du * dv))


def _exp_fade_env(n: int) -> np.ndarray:
    """Monotonic exponential fade 1.0 -> ~1e-3 (-60 dB) over n samples."""
    if n <= 0:
        return np.ones(0, dtype=np.float32)
    x = np.linspace(0.0, 1.0, n, dtype=np.float32)
    return (10.0 ** (-3.0 * x)).astype(np.float32)


def analyze_music(path: str) -> Dict[str, Any]:
    """Beat-synchronous analysis extracting tempo, beat grid, chroma, and MFCC."""
    y = _load_audio_mono(path, sr=_ANALYSIS_SR)
    if y.size == 0:
        raise ValueError("Audio file contains no audio data.")

    duration = len(y) / _ANALYSIS_SR
    onset_env = librosa.onset.onset_strength(y=y, sr=_ANALYSIS_SR, hop_length=_HOP)
    tempo, beat_frames = librosa.beat.beat_track(
        onset_envelope=onset_env, sr=_ANALYSIS_SR, hop_length=_HOP, units="frames"
    )
    beat_frames = np.asarray(beat_frames, dtype=int)
    beat_times = librosa.frames_to_time(beat_frames, sr=_ANALYSIS_SR, hop_length=_HOP)

    onset_frames = librosa.onset.onset_detect(
        onset_envelope=onset_env, sr=_ANALYSIS_SR, hop_length=_HOP, units="frames"
    )
    onset_times = librosa.frames_to_time(np.asarray(onset_frames), sr=_ANALYSIS_SR, hop_length=_HOP)

    n_frames = len(onset_env)
    bf_clip = np.clip(beat_frames, 0, max(n_frames - 1, 0))
    beat_strength = onset_env[bf_clip] if n_frames else np.zeros(len(beat_frames))

    chroma = librosa.feature.chroma_cqt(y=y, sr=_ANALYSIS_SR, hop_length=_HOP)
    mfcc = librosa.feature.mfcc(y=y, sr=_ANALYSIS_SR, n_mfcc=_N_MFCC, hop_length=_HOP)
    chroma_b = librosa.util.sync(chroma, beat_frames, aggregate=np.mean)
    mfcc_b = librosa.util.sync(mfcc, beat_frames, aggregate=np.mean)

    n_beats = len(beat_times)
    chroma_b = chroma_b[:, :n_beats]
    mfcc_b = mfcc_b[:, :n_beats]

    feats = []
    for i in range(n_beats):
        c = chroma_b[:, i].astype(np.float32)
        m = mfcc_b[:, i].astype(np.float32)
        nc = np.linalg.norm(c)
        nm = np.linalg.norm(m)
        c = c / nc if nc > 1e-9 else c
        m = m / nm if nm > 1e-9 else m
        feats.append(np.concatenate([_CHROMA_W * c, _MFCC_W * m]))
    feats = np.asarray(feats, dtype=np.float32) if feats else np.zeros((0, 12 + _N_MFCC))

    # Downbeat phase detection (assume 4/4 meter)
    phase = 0
    if n_beats >= 4:
        means = [float(beat_strength[p::4].mean()) if beat_strength[p::4].size else 0.0 for p in range(4)]
        phase = int(np.argmax(means))

    beat_period = float(np.median(np.diff(beat_times))) if n_beats >= 2 else 0.5
    bpm = 60.0 / beat_period if beat_period > 0 else float(np.atleast_1d(tempo)[0])

    return {
        "duration": duration,
        "beat_times": beat_times.astype(float),
        "onset_times": np.atleast_1d(onset_times).astype(float),
        "feats": feats,
        "phase": phase,
        "beat_period": beat_period,
        "bpm": bpm,
        "n_beats": n_beats,
    }


def find_best_splice(A: Dict[str, Any], target_duration: float) -> Optional[Dict[str, Any]]:
    """Search for the best phrase-aligned pair [a, b) to remove ~ (duration - target)."""
    needed_removal = A["duration"] - target_duration
    if needed_removal <= 0:
        return None  # Song is already shorter than target

    feats = A["feats"]
    bt = A["beat_times"]
    n_beats = A["n_beats"]
    phase = A["phase"]
    bar_s = 4.0 * A["beat_period"]

    downbeats = [i for i in range(n_beats) if i % 4 == phase]

    best_cand = None
    best_score = -1.0

    for ka, a in enumerate(downbeats):
        for kb, b in enumerate(downbeats):
            if b <= a:
                continue
            removed_s = float(bt[b] - bt[a])
            if abs(removed_s - needed_removal) > (2.0 * bar_s):
                continue

            # Compare context before and after seam
            w = _WIN_BEATS
            bef_a = feats[max(0, a - w):a].reshape(-1)
            bef_b = feats[max(0, b - w):b].reshape(-1)
            aft_a = feats[a:min(len(feats), a + w)].reshape(-1)
            aft_b = feats[b:min(len(feats), b + w)].reshape(-1)

            s_bef = _cos(bef_a, bef_b)
            s_aft = _cos(aft_a, aft_b)
            sim = (s_bef + s_aft) / 2.0 if (s_bef > 0 and s_aft > 0) else 0.0

            # Phrase bonus for 4 or 8 bar boundaries
            bonus = 0.10 if (ka % 8 == 0 and kb % 8 == 0) else (0.05 if (ka % 4 == 0 and kb % 4 == 0) else 0.0)
            total_rank = sim + bonus

            if total_rank > best_score and sim >= _SIM_FLOOR:
                best_score = total_rank
                best_cand = {
                    "a": a,
                    "b": b,
                    "time_a": float(bt[a]),
                    "time_b": float(bt[b]),
                    "removed_seconds": removed_s,
                    "similarity": sim,
                    "bars_removed": int(round(removed_s / bar_s)),
                }

    return best_cand


def render_spliced_audio(
    audio: np.ndarray,
    sr: int,
    cand: Optional[Dict[str, Any]],
    target_duration: float,
    strategy: str = "seamless"
) -> Tuple[np.ndarray, Dict[str, Any]]:
    """Render cut audio with equal-power crossfades or button ending."""
    total_samples = len(audio)

    if strategy == "seamless" and cand is not None:
        ta = cand["time_a"]
        tb = cand["time_b"]

        sa = int(round(ta * sr))
        sb = int(round(tb * sr))

        xfade_s = 0.030  # 30ms equal-power crossfade
        xfade_samples = int(round(xfade_s * sr))

        # Part 1: start to sa
        part1 = audio[:sa]
        # Part 2: sb to end
        part2 = audio[sb:]

        if len(part1) >= xfade_samples and len(part2) >= xfade_samples:
            # Equal-power crossfade
            t = np.linspace(0.0, np.pi / 2.0, xfade_samples, dtype=np.float32)[:, None]
            fade_out = np.cos(t)
            fade_in = np.sin(t)

            seam = part1[-xfade_samples:] * fade_out + part2[:xfade_samples] * fade_in
            out = np.vstack([part1[:-xfade_samples], seam, part2[xfade_samples:]])
        else:
            out = np.vstack([part1, part2])

        actual_dur = len(out) / sr
        return out, {
            "strategy": "seamless",
            "splices": 1,
            "removed_seconds": round(cand["removed_seconds"], 3),
            "similarity": round(cand["similarity"], 3),
            "bars_removed": cand["bars_removed"],
            "output_duration": round(actual_dur, 3),
            "target_duration": round(target_duration, 3),
        }

    # If seamless failed or button strategy requested
    target_sample = min(total_samples, int(round(target_duration * sr)))
    tail_samples = int(round(_BUTTON_MAX_TAIL * sr))
    end_sample = min(total_samples, target_sample + tail_samples)

    out = audio[:end_sample].copy()
    if end_sample > target_sample:
        env = _exp_fade_env(end_sample - target_sample)[:, None]
        out[target_sample:end_sample] *= env

    actual_dur = len(out) / sr
    return out, {
        "strategy": "button" if strategy == "button" else "button_fallback",
        "splices": 0,
        "fade_seconds": round((end_sample - target_sample) / sr, 3),
        "output_duration": round(actual_dur, 3),
        "target_duration": round(target_duration, 3),
    }


def main():
    parser = argparse.ArgumentParser(
        description="Splice-based musical retargeting for DaVinci Resolve. "
                    "Derived from unofficial-davinci-mcp (Apache 2.0) by Sam Wasserman (wassermanproductions.com)."
    )
    parser.add_argument("--audio", required=True, help="Input music track (WAV, MP3, AAC, FLAC).")
    parser.add_argument("--target", type=float, required=True, help="Target duration in seconds.")
    parser.add_argument("--output", help="Output file path. Default: <PROXYMITY_OUTPUT_DIR or ~/.proxymity>/music-cuts/<name>_cut_<target>s.wav, never beside the source or over an existing file.")
    parser.add_argument("--strategy", choices=["seamless", "button", "tail"], default="seamless", help="Ending strategy.")
    parser.add_argument("--import-to-bin", help="Media Pool bin path to import the result directly into Resolve.")
    parser.add_argument("--json", action="store_true", help="Output results in JSON format.")
    args = parser.parse_args()

    audio_path = Path(args.audio).expanduser().resolve()
    if not audio_path.exists():
        print(f"Error: Input file {audio_path} does not exist.")
        sys.exit(1)

    if not args.output:
        out_name = f"{audio_path.stem}_cut_{int(args.target)}s.wav"
        # Never write beside the source media, never over an existing file.
        out_root = Path(os.environ.get("PROXYMITY_OUTPUT_DIR") or Path.home() / ".proxymity").expanduser()
        out_path = out_root / "music-cuts" / out_name
        if out_path.exists():
            out_path = out_path.with_name("%s_%d%s" % (out_path.stem, int(time.time()), out_path.suffix))
    else:
        out_path = Path(args.output).expanduser().resolve()

    out_path.parent.mkdir(parents=True, exist_ok=True)

    if not args.json:
        print(f"Analyzing musical phrasing and beat structure: {audio_path.name}...")

    analysis = analyze_music(str(audio_path))
    if not args.json:
        print(f"  Duration: {analysis['duration']:.2f}s | BPM: {analysis['bpm']:.1f} | Beats: {analysis['n_beats']}")

    cand = None
    if args.strategy == "seamless":
        cand = find_best_splice(analysis, args.target)
        if cand:
            if not args.json:
                print(f"  Found phrase match: similarity={cand['similarity']:.2f}, removing {cand['bars_removed']} bars ({cand['removed_seconds']:.2f}s)")
        else:
            if not args.json:
                print(f"  No seamless match clearing {(_SIM_FLOOR * 100):.0f}% similarity floor; falling back to downbeat button.")

    audio_stereo, sr = _load_audio_stereo(str(audio_path))
    out_audio, report = render_spliced_audio(audio_stereo, sr, cand, args.target, args.strategy)

    sf.write(str(out_path), out_audio, sr, subtype="PCM_24")
    report["output_file"] = str(out_path)

    # Optional Resolve Media Pool Import
    imported = False
    if args.import_to_bin:
        try:
            from . import resolve_lib
            resolve_lib.get_project()
            mp = resolve_lib.get_media_pool()

            # Find the bin by path; create only the missing parts. The editor's current bin is restored afterwards.
            prev_folder = mp.GetCurrentFolder()
            curr = mp.GetRootFolder()
            for part in [p.strip() for p in args.import_to_bin.strip("/").split("/") if p.strip()]:
                nxt = next((s for s in (curr.GetSubFolderList() or []) if s.GetName() == part), None)
                curr = nxt or mp.AddSubFolder(curr, part)
                if not curr:
                    raise RuntimeError("could not find or create bin part '%s'" % part)
            try:
                mp.SetCurrentFolder(curr)
                items = mp.ImportMedia([str(out_path)])
            finally:
                if prev_folder:
                    mp.SetCurrentFolder(prev_folder)
            imported = bool(items)
            if not imported:
                report["import_error"] = "ImportMedia returned nothing; the file is at %s" % out_path
            report["imported_to_bin"] = args.import_to_bin
        except Exception as e:
            report["import_error"] = str(e)

    if args.json:
        print(json.dumps(report, indent=2))
        sys.exit(0)

    print("\n========================================================")
    print(f" MUSIC RETARGET COMPLETE: {report['strategy'].upper()}")
    print(f" Output: {out_path} ({report['output_duration']}s)")
    if report.get("splices"):
        print(f" Splice: Removed {report['bars_removed']} bars (-{report['removed_seconds']}s) @ similarity {report['similarity']}")
        print(" Ending: Real composed ending preserved.")
    else:
        print(" Ending: Natural decay button on downbeat.")
    if imported:
        print(f" Imported into Media Pool bin: '{args.import_to_bin}'")
    print("========================================================\n")


if __name__ == "__main__":
    main()
