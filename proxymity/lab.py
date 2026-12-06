from __future__ import annotations

import json
import math
import struct
import subprocess
import wave
from pathlib import Path
from typing import Any

from .audioplan import plan_audio
from .common import StageError, ffprobe
from .encode import build_job, run_job
from .preflight import inventory_one

RATE = 48000
FREQS = (311, 419, 523, 659)


def _wave(path: Path, freqs: tuple[int, ...], duration: float) -> None:
    frames = round(RATE * duration)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(len(freqs)); out.setsampwidth(2); out.setframerate(RATE)
        data = bytearray()
        for n in range(frames):
            for freq in freqs:
                data.extend(struct.pack("<h", int(32767 * .35 * math.sin(2 * math.pi * freq * n / RATE))))
        out.writeframes(data)


def _probe_input(input_id: str, path: Path, channel_count: int, *, synthetic: bool = True, offset: dict[str, Any] | None = None) -> dict[str, Any]:
    probe = ffprobe(path)
    streams = [{"stream_index": s["index"], "channels": s.get("channels"), "sample_rate": int(s["sample_rate"]) if str(s.get("sample_rate", "")).isdigit() else None} for s in probe.get("streams", []) if s.get("codec_type") == "audio"]
    return {"input_id": input_id, "path": str(path), "channel_count": channel_count, "duration_seconds": float(probe["format"]["duration"]), "sample_rate": RATE, "offset": offset, "audio_streams": streams, "synthetic": synthetic}


def _make_video(path: Path, wav_path: Path | None, *, duration: float, fps: int, tc: str) -> None:
    argv = ["ffmpeg", "-nostdin", "-n", "-v", "error", "-f", "lavfi", "-i", f"color=c=0x203040:s=640x360:r={fps}:d={duration}"]
    if wav_path:
        argv += ["-i", str(wav_path)]
    argv += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", str(fps), "-bf", "0", "-frames:v", str(round(duration * fps))]
    if wav_path:
        argv += ["-map", "0:v:0", "-map", "1:a:0", "-c:a", "pcm_s16le", "-ar", str(RATE)]
    else:
        argv += ["-an"]
    argv += ["-timecode", tc, "-f", "mov", str(path)]
    proc = subprocess.run(argv, capture_output=True, text=True, check=False)
    if proc.returncode:
        raise StageError(f"synthetic source creation failed: {proc.stderr.strip()}")


def _job_spec(clip_path: Path, ext_paths: list[tuple[str, Path, dict[str, Any]]], slots: list[dict[str, Any]], output_root: Path, allowed_root: Path, run_id: str, expectations: list[dict[str, Any]]) -> dict[str, Any]:
    clip = inventory_one({"clip_id": clip_path.stem, "path": str(clip_path), "display_name": clip_path.name})
    inputs = []
    original_channels = clip["original_embedded_audio_channel_count"]
    inputs.append({"input_id": "original", "path": str(clip_path), "channel_count": original_channels, "duration_seconds": clip["video"]["duration_seconds"], "sample_rate": RATE, "audio_streams": clip["embedded_audio_streams"], "synthetic": True, "offset": {"unit": "rational_seconds", "numerator": 0, "denominator": 1}})
    for input_id, path, offset in ext_paths:
        evidence = _probe_input(input_id, path, 1, offset=offset)
        inputs.append(evidence)
    clip["mapping_snapshots"] = {"source_media_pool": {"slots": slots}, "selected_timeline_override": None}
    mapping = plan_audio(clip, inputs)
    if mapping["status"] != "planned":
        raise StageError(f"synthetic plan failed: {mapping['blockers']}")
    return {
        "execution_enabled": True, "lab_synthetic_only": True, "synthetic_sources_only": True,
        "allowed_lab_root": str(allowed_root), "output_root": str(output_root), "run_id": run_id,
        "clip": clip, "audio_plan": mapping, "inputs": inputs,
        "video": {"container": "mov", "codec": "libx264", "profile": "high", "bit_depth": 8, "pix_fmt": "yuv420p", "gop": 1, "b_frames": 0, "video_bitrate_kbps": 1000, "bitrate_status": "SYNTHETIC_STRUCTURAL_TARGET"},
        "audio": {"encoding": "pcm_s16le", "grouping": "one explicit mono MOV stream per original output slot; synthetic lab only", "sample_rate": RATE},
        "qa": {"slot_expectations": expectations},
    }


def create_pilot(run_dir: Path) -> list[dict[str, Any]]:
    if run_dir.exists():
        raise StageError(f"pilot run directory already exists: {run_dir}")
    sources = run_dir / "sources"; outputs = run_dir / "outputs"
    sources.mkdir(parents=True); outputs.mkdir()
    camera = sources / "synthetic-camera-4ch.wav"; _wave(camera, FREQS, 4)
    ext_boom = sources / "synthetic-full-boom.wav"; _wave(ext_boom, (997,), 4)
    ext_lav = sources / "synthetic-full-lav.wav"; _wave(ext_lav, (1291,), 4)
    ext_partial = sources / "synthetic-partial-boom.wav"; _wave(ext_partial, (997,), 1.5)
    video_full = sources / "synthetic-full-4ch.mov"; _make_video(video_full, camera, duration=4, fps=24, tc="01:00:00:00")
    video_partial = sources / "synthetic-partial-4ch.mov"; _make_video(video_partial, camera, duration=4, fps=24, tc="01:00:10:00")
    video_only = sources / "synthetic-video-only-60p.mov"; _make_video(video_only, None, duration=3, fps=60, tc="01:00:20:00")
    full_slots = [{"output_slot": 1, "input_id": "boom", "channel": 1, "linked_input_index": 5}, {"output_slot": 2, "input_id": "lav", "channel": 1, "linked_input_index": 6}]
    partial_slots = [{"output_slot": 1, "input_id": "boom_partial", "channel": 1, "linked_input_index": 5}, {"output_slot": 2, "input_id": "lav", "channel": 1, "linked_input_index": 6}]
    full_exp = [{"output_slot": 1, "intervals": [{"start": 0, "end": 4, "tone_hz": 997}], "competitor_hz": [311, 419, 523, 659, 997, 1291]}, {"output_slot": 2, "intervals": [{"start": 0, "end": 4, "tone_hz": 1291}], "competitor_hz": [311, 419, 523, 659, 997, 1291]}, {"output_slot": 3, "intervals": [{"start": 0, "end": 4, "tone_hz": 523}], "competitor_hz": [311, 419, 523, 659, 997, 1291]}, {"output_slot": 4, "intervals": [{"start": 0, "end": 4, "tone_hz": 659}], "competitor_hz": [311, 419, 523, 659, 997, 1291]}]
    partial_exp = [{"output_slot": 1, "intervals": [{"start": 0.05, "end": 0.45, "tone_hz": 311}, {"start": 0.7, "end": 1.8, "tone_hz": 997}, {"start": 2.3, "end": 3.8, "tone_hz": 311}], "competitor_hz": [311, 419, 523, 659, 997, 1291]}, *full_exp[1:]]
    full_root=outputs/video_full.stem; partial_root=outputs/video_partial.stem; only_root=outputs/video_only.stem
    full = _job_spec(video_full, [("boom", ext_boom, {"unit": "rational_seconds", "numerator": 0, "denominator": 1}), ("lav", ext_lav, {"unit": "rational_seconds", "numerator": 0, "denominator": 1})], full_slots, full_root, outputs, "pilot", full_exp)
    partial = _job_spec(video_partial, [("boom_partial", ext_partial, {"unit": "rational_seconds", "numerator": 1, "denominator": 2}), ("lav", ext_lav, {"unit": "rational_seconds", "numerator": 0, "denominator": 1})], partial_slots, partial_root, outputs, "pilot", partial_exp)
    only = _job_spec(video_only, [], [], only_root, outputs, "pilot", [])
    specs = [full, partial, only]
    jobs = [build_job(spec) for spec in specs]
    with (run_dir / "jobs.json").open("x", encoding="utf-8") as stream:
        json.dump(jobs, stream, indent=2, sort_keys=True); stream.write("\n")
    return jobs


def load_jobs(run_dir: Path) -> list[dict[str, Any]]:
    jobs_path = run_dir / "jobs.json"
    if not jobs_path.exists():
        raise StageError(f"resume requires saved jobs.json: {run_dir}")
    return json.loads(jobs_path.read_text(encoding="utf-8"))


def run_pilot(run_dir: Path, *, resume: bool = False) -> dict[str, Any]:
    jobs = load_jobs(run_dir) if resume else create_pilot(run_dir)
    results = []
    for job in jobs:
        results.append(run_job(job, run_dir, resume=resume))
    status = "PASS" if all(row.get("state") == "published" and row.get("qa", {}).get("status") == "PASS" for row in results) else "FAIL"
    return {"status": status, "label": "three synthetic encode/QA/publication jobs; structural lab settings only; no Resolve playback/quality/runtime-gate acceptance", "jobs": results, "source_files_preserved": True}
