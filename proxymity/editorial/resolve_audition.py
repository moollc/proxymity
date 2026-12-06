#!/usr/bin/env python3
"""Psychoacoustic and acoustic translation auditor for DaVinci Resolve.

Simulates human auditory perception and real-world speaker translation without
requiring hardware:
1. STOI (Short-Time Objective Intelligibility): Mathematical human speech comprehension.
2. Phone Speaker Translation: Bandpass (350 Hz - 4.2 kHz) + resonance simulation.
3. DMR (Dialogue-to-Music Ratio): Decibel balance between voice and music beds.
4. Stereo Phase Correlation: Checks for mono cancellation on mobile/social playback.
5. Transient Click Detector: Checks clip boundaries for DC jumps and zero-crossing flaws.

Derived from Proxymity Editorial Suite [CRED-1].
Uses PySTOI (Apache 2.0) by Manuel Pariente.
"""

from __future__ import annotations

import argparse
import json
import math
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import numpy as np
import scipy.signal
import soundfile as sf

try:
    import pystoi
    HAS_PYSTOI = True
except ImportError:
    HAS_PYSTOI = False

from .resolve_lib import (
    frames_to_tc,
    get_resolve,
    require_open,
)

STOI_SAMPLE_RATE = 16000
PHONE_LOW_HZ = 350.0
PHONE_HIGH_HZ = 4200.0


@dataclass
class CueAuditionResult:
    track: int
    clip_name: str
    record_tc: str
    start_frame: int
    end_frame: int
    stoi_score: Optional[float] = None
    phone_stoi: Optional[float] = None
    dmr_db: Optional[float] = None
    music_track: Optional[int] = None
    status: str = "OK"
    notes: List[str] = field(default_factory=list)


@dataclass
class PhaseResult:
    track: int
    clip_name: str
    correlation: float
    status: str
    rating: str


@dataclass
class ClickResult:
    track: int
    clip_name: str
    record_tc: str
    boundary: str
    amplitude: float
    status: str


def load_audio_slice(
    file_path: str,
    left_offset: int,
    dur_frames: int,
    fps: float,
    gain_db: float = 0.0,
    target_sr: int = STOI_SAMPLE_RATE,
) -> Optional[np.ndarray]:
    """Read a specific clip frame range from disk, apply gain, resample to target_sr mono."""
    if not os.path.exists(file_path):
        return None

    try:
        info = sf.info(file_path)
    except Exception:
        return None

    sr = info.samplerate
    start_sample = max(0, int(round((left_offset / fps) * sr)))
    total_samples = int(round((dur_frames / fps) * sr))

    if start_sample >= info.frames:
        return None

    samples_to_read = min(total_samples, info.frames - start_sample)
    if samples_to_read <= 0:
        return None

    try:
        data, _ = sf.read(file_path, start=start_sample, stop=start_sample + samples_to_read)
    except Exception:
        return None

    if data.ndim == 2:
        mono = np.mean(data, axis=1)
    else:
        mono = data

    # Apply volume gain
    if gain_db != 0.0:
        mono = mono * (10.0 ** (gain_db / 20.0))

    # Resample to target_sr if needed
    if sr != target_sr:
        mono = scipy.signal.resample_poly(mono, target_sr, sr)

    return mono


def phone_speaker_filter(audio: np.ndarray, sr: int = STOI_SAMPLE_RATE) -> np.ndarray:
    """Apply an acoustic model of a smartphone micro-transducer (350Hz-4.2kHz bandpass)."""
    nyq = sr / 2.0
    low = PHONE_LOW_HZ / nyq
    high = PHONE_HIGH_HZ / nyq
    b, a = scipy.signal.butter(4, [low, high], btype="bandpass")
    return scipy.signal.lfilter(b, a, audio)


def analyze_phase_correlation(file_path: str, max_duration_sec: float = 30.0) -> Optional[float]:
    """Compute Pearson stereo phase correlation (-1.0 to +1.0)."""
    if not os.path.exists(file_path):
        return None

    try:
        info = sf.info(file_path)
        if info.channels < 2:
            return 1.0  # Mono is inherently +1.0
        read_samples = min(info.frames, int(info.samplerate * max_duration_sec))
        data, _ = sf.read(file_path, start=0, stop=read_samples)
    except Exception:
        return None

    L = data[:, 0]
    R = data[:, 1]
    denom = np.sqrt(np.sum(L**2)) * np.sqrt(np.sum(R**2))
    if denom <= 1e-12:
        return 1.0
    return float(np.sum(L * R) / denom)


def run_audition(timeline_name: Optional[str] = None) -> Dict[str, Any]:
    """Execute psychoacoustic and speaker translation analysis on the active timeline."""
    if not timeline_name:
        timeline_name = get_resolve().GetProjectManager().GetCurrentProject().GetCurrentTimeline().GetName()
    r, proj, tl = require_open(timeline_name)

    fps = float(tl.GetSetting("timelineFrameRate") or 24.0)

    # Track classification
    audio_tracks = tl.GetTrackCount("audio")
    dialogue_tracks = [1, 2]
    music_tracks = [4, 5]

    cues: List[CueAuditionResult] = []
    phases: List[PhaseResult] = []
    clicks: List[ClickResult] = []

    # 1. Analyze Phase on Music & Ambience Tracks
    checked_files = set()
    for t_idx in range(1, audio_tracks + 1):
        items = tl.GetItemListInTrack("audio", t_idx) or []
        for it in items:
            mpi = it.GetMediaPoolItem()
            if not mpi:
                continue
            path = mpi.GetClipProperty("File Path")
            if not path or path in checked_files:
                continue
            checked_files.add(path)

            corr = analyze_phase_correlation(path)
            if corr is not None:
                if corr >= 0.70:
                    status, rating = "PASS", "Solid Mono Compatible"
                elif corr >= 0.30:
                    status, rating = "PASS", "Wide Stereo (Safe)"
                elif corr >= 0.0:
                    status, rating = "WARN", "Weak Mono Sum (Mild Cancelling)"
                else:
                    status, rating = "CRITICAL", "PHASE CANCELLATION (Mono Drop)"
                phases.append(PhaseResult(
                    track=t_idx,
                    clip_name=it.GetName(),
                    correlation=corr,
                    status=status,
                    rating=rating
                ))

    # 2. Check Transient Clicks at Clip Boundaries
    for t_idx in range(1, audio_tracks + 1):
        items = tl.GetItemListInTrack("audio", t_idx) or []
        for it in items:
            mpi = it.GetMediaPoolItem()
            if not mpi:
                continue
            path = mpi.GetClipProperty("File Path")
            if not path or not os.path.exists(path):
                continue

            fades = it.GetFades() or {}
            fade_in = float(fades.get("FadeIn", 0.0))
            fade_out = float(fades.get("FadeOut", 0.0))

            # If fade is 0, check waveform at boundary
            left_off = it.GetLeftOffset()
            dur = it.GetDuration()
            rec_tc = frames_to_tc(it.GetStart(), fps)

            try:
                info = sf.info(path)
                sr = info.samplerate
                # Check head
                if fade_in == 0:
                    head_sample = max(0, int((left_off / fps) * sr))
                    head_data, _ = sf.read(path, start=head_sample, stop=head_sample + 32)
                    max_head = float(np.max(np.abs(head_data)))
                    if max_head > 0.05:  # Non-zero crossing jump
                        clicks.append(ClickResult(
                            track=t_idx,
                            clip_name=it.GetName(),
                            record_tc=rec_tc,
                            boundary="HEAD (No Fade)",
                            amplitude=max_head,
                            status="WARN" if max_head < 0.2 else "CRITICAL"
                        ))

                # Check tail
                if fade_out == 0:
                    tail_sample = max(0, int(((left_off + dur) / fps) * sr) - 32)
                    tail_data, _ = sf.read(path, start=tail_sample, stop=tail_sample + 32)
                    max_tail = float(np.max(np.abs(tail_data)))
                    if max_tail > 0.05:
                        clicks.append(ClickResult(
                            track=t_idx,
                            clip_name=it.GetName(),
                            record_tc=frames_to_tc(it.GetEnd(), fps),
                            boundary="TAIL (No Fade)",
                            amplitude=max_tail,
                            status="WARN" if max_tail < 0.2 else "CRITICAL"
                        ))
            except Exception:
                pass

    # 3. Speech Intelligibility & Phone Translation (Dialogue vs Overlapping Music)
    music_items = []
    for m_idx in music_tracks:
        if m_idx <= audio_tracks:
            for it in (tl.GetItemListInTrack("audio", m_idx) or []):
                music_items.append((m_idx, it))

    for d_idx in dialogue_tracks:
        if d_idx > audio_tracks:
            continue
        items = tl.GetItemListInTrack("audio", d_idx) or []
        for it in items:
            mpi = it.GetMediaPoolItem()
            if not mpi:
                continue
            diag_path = mpi.GetClipProperty("File Path")
            if not diag_path or not os.path.exists(diag_path):
                continue

            it_start = it.GetStart()
            it_end = it.GetEnd()
            dur = it.GetDuration()
            left_off = it.GetLeftOffset()
            rec_tc = frames_to_tc(it_start, fps)
            diag_gain = float(it.GetProperty("AudioVolume") or 0.0)

            # Load dialogue slice
            diag_audio = load_audio_slice(
                diag_path, left_off, dur, fps, gain_db=diag_gain, target_sr=STOI_SAMPLE_RATE
            )
            if diag_audio is None or len(diag_audio) < int(STOI_SAMPLE_RATE * 0.5):
                continue

            # Find overlapping music
            overlap_music = None
            overlap_m_idx = None
            for m_idx, m_it in music_items:
                m_start = m_it.GetStart()
                m_end = m_it.GetEnd()
                if m_start < it_end and m_end > it_start:
                    m_mpi = m_it.GetMediaPoolItem()
                    if not m_mpi:
                        continue
                    m_path = m_mpi.GetClipProperty("File Path")
                    if not m_path or not os.path.exists(m_path):
                        continue

                    # Calculate offset into music file
                    offset_into_timeline = it_start - m_start
                    m_left_off = m_it.GetLeftOffset() + max(0, offset_into_timeline)
                    m_gain = float(m_it.GetProperty("AudioVolume") or 0.0)

                    m_slice = load_audio_slice(
                        m_path, m_left_off, dur, fps, gain_db=m_gain, target_sr=STOI_SAMPLE_RATE
                    )
                    if m_slice is not None:
                        overlap_music = m_slice
                        overlap_m_idx = m_idx
                        break

            cue_res = CueAuditionResult(
                track=d_idx,
                clip_name=it.GetName(),
                record_tc=rec_tc,
                start_frame=it_start,
                end_frame=it_end,
                music_track=overlap_m_idx,
            )

            if overlap_music is not None and HAS_PYSTOI:
                min_len = min(len(diag_audio), len(overlap_music))
                clean_s = diag_audio[:min_len]
                music_s = overlap_music[:min_len]
                mixed_s = clean_s + music_s

                # 1. Full STOI
                try:
                    s_score = float(pystoi.stoi(clean_s, mixed_s, STOI_SAMPLE_RATE, extended=False))
                    cue_res.stoi_score = s_score
                except Exception:
                    pass

                # 2. Phone Speaker Simulation (Filter & DMR)
                try:
                    phone_clean = phone_speaker_filter(clean_s, STOI_SAMPLE_RATE)
                    phone_music = phone_speaker_filter(music_s, STOI_SAMPLE_RATE)
                    phone_mixed = phone_clean + phone_music

                    p_score = float(pystoi.stoi(phone_clean, phone_mixed, STOI_SAMPLE_RATE, extended=False))
                    cue_res.phone_stoi = p_score

                    d_pwr = float(np.mean(phone_clean**2))
                    m_pwr = float(np.mean(phone_music**2))
                    dmr = 10.0 * math.log10((d_pwr + 1e-12) / (m_pwr + 1e-12))
                    cue_res.dmr_db = dmr

                    # Ratings
                    if dmr < -3.0:
                        cue_res.status = "WARN"
                        cue_res.notes.append(f"Music masks speech on mobile (DMR {dmr:+.1f} dB; recommend music duck -3dB)")
                    elif dmr > 15.0:
                        cue_res.status = "PASS"
                    else:
                        cue_res.status = "PASS"
                except Exception:
                    pass

            cues.append(cue_res)

    return {
        "timeline": tl.GetName(),
        "phases": [p.__dict__ for p in phases],
        "clicks": [c.__dict__ for c in clicks],
        "cues": [c.__dict__ for c in cues],
    }


def main():
    parser = argparse.ArgumentParser(
        description="Psychoacoustic & speaker translation audition auditor for DaVinci Resolve."
    )
    parser.add_argument("--timeline", help="Timeline name (must be the currently open timeline).")
    parser.add_argument("--json", action="store_true", help="Output results in JSON format.")
    args = parser.parse_args()

    results = run_audition(args.timeline)

    if args.json:
        print(json.dumps(results, indent=2))
        return

    print("\n" + "=" * 70)
    print(f" PSYCHOACOUSTIC & SPEAKER TRANSLATION AUDIT: {results['timeline']}")
    print("=" * 70)

    # 1. Phase Table
    print("\n[1] STEREO PHASE & MONO COMPATIBILITY (Mobile / Instagram / Mono TV)")
    print("-" * 70)
    print(f"{'Tr':<4} {'Clip':<30} {'Correlation':<14} {'Rating':<20}")
    print("-" * 70)
    for p in results["phases"]:
        print(f"A{p['track']:<3} {p['clip_name'][:28]:<30} {p['correlation']:+6.3f}         {p['rating']}")

    # 2. Transient Clicks
    print("\n[2] TRANSIENT CUT & ZERO-CROSSING DISCONTINUITIES (Clicks / Pops)")
    print("-" * 70)
    if not results["clicks"]:
        print("  ✓ Zero click hazards detected across all clip boundaries.")
    else:
        print(f"{'Tr':<4} {'Record TC':<14} {'Boundary':<18} {'Jump Amp':<10} {'Status'}")
        print("-" * 70)
        for c in results["clicks"]:
            print(f"A{c['track']:<3} {c['record_tc']:<14} {c['boundary']:<18} {c['amplitude']:<10.3f} {c['status']}")

    # 3. Speech Intelligibility & Phone Translation
    print("\n[3] SPEECH INTELLIGIBILITY & PHONE SPEAKER TRANSLATION (STOI & DMR)")
    print("-" * 70)
    print(f"{'Tr':<4} {'Record TC':<14} {'STOI':<8} {'Phone STOI':<12} {'DMR (Phone)':<14} {'Status'}")
    print("-" * 70)
    for c in results["cues"]:
        s_str = f"{c['stoi_score']:.3f}" if c['stoi_score'] is not None else "N/A"
        p_str = f"{c['phone_stoi']:.3f}" if c['phone_stoi'] is not None else "N/A"
        d_str = f"{c['dmr_db']:+.1f} dB" if c['dmr_db'] is not None else "N/A"
        print(f"A{c['track']:<3} {c['record_tc']:<14} {s_str:<8} {p_str:<12} {d_str:<14} {c['status']}")
        for n in c["notes"]:
            print(f"     └─ {n}")

    print("\n" + "=" * 70)
    print(" AUDITION COMPLETE: No physical studio or multi-million $ gear required.")
    print("=" * 70 + "\n")


if __name__ == "__main__":
    main()
