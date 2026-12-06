from __future__ import annotations

import hashlib
import json
import math
import struct
import subprocess
import wave
from pathlib import Path
from typing import Any

from .audioplan import plan_audio
from .common import StageError, ffprobe
from .preflight import inventory_one

RATE = 48000
SECONDS = 10
FREQUENCIES = (311, 419, 523, 659)


def _write_wave(path: Path, frequencies: tuple[int, ...], duration: int = SECONDS, start_at: int = 0) -> None:
    frames = int(RATE * duration)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(len(frequencies)); wf.setsampwidth(2); wf.setframerate(RATE)
        buf = bytearray()
        for n in range(frames):
            t = (n + start_at * RATE) / RATE
            for channel, freq in enumerate(frequencies):
                # Separate tones plus an initial channel-unique marker envelope.
                amp = 0.36 if n > RATE // 5 else 0.72
                sample = int(32767 * amp * math.sin(2 * math.pi * freq * t))
                buf.extend(struct.pack("<h", sample))
        wf.writeframes(buf)


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _decode_audio(path: Path) -> list[list[int]]:
    probe = ffprobe(path)
    audio = [s for s in probe["streams"] if s.get("codec_type") == "audio"]
    if len(audio) != 1 or audio[0].get("channels") != 4:
        raise StageError(f"fixture proxy must expose exactly one four-channel audio stream; got {audio}")
    proc = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0", "-f", "s16le", "-acodec", "pcm_s16le", "-"], check=False, capture_output=True)
    if proc.returncode:
        raise StageError(f"fixture audio decode failed: {proc.stderr.decode(errors='replace')}")
    data = proc.stdout
    samples = len(data) // 8
    result = [[] for _ in range(4)]
    for i in range(samples):
        vals = struct.unpack_from("<hhhh", data, i * 8)
        for ch, val in enumerate(vals):
            result[ch].append(val)
    return result


def _tone_amplitude(samples: list[int], freq: int, start_sec: float = 1.0, duration: float = 2.0) -> float:
    start, end = int(start_sec * RATE), int((start_sec + duration) * RATE)
    data = samples[start:end]
    real = imag = 0.0
    for index, value in enumerate(data, start=start):
        angle = 2 * math.pi * freq * index / RATE
        real += value * math.cos(angle); imag -= value * math.sin(angle)
    return 2 * math.hypot(real, imag) / len(data)


def run_fixture(out_dir: str) -> dict[str, Any]:
    root = Path(out_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=False)
    original = root / "synthetic-original-4ch.wav"
    ext_boom = root / "synthetic-external-boom.wav"
    ext_lav = root / "synthetic-external-lav.wav"
    proxy = root / "synthetic-proxy-4ch.mov"
    _write_wave(original, FREQUENCIES)
    _write_wave(ext_boom, (997,))
    _write_wave(ext_lav, (1291,))
    before = {p.name: {"sha256": _sha(p), "size": p.stat().st_size, "mtime_ns": p.stat().st_mtime_ns} for p in (original, ext_boom, ext_lav)}
    source_item = {
        "clip_id": "synthetic-4ch-001", "path": str(original), "duration_seconds": SECONDS,
        "original_embedded_audio_channel_count": 4,
        "mapping_snapshots": {
            "source_media_pool": {"slots": [{"output_slot": 1, "input_id": "ext_boom", "channel": 1, "linked_input_index": 5}, {"output_slot": 2, "input_id": "ext_lav", "channel": 1, "linked_input_index": 6}]},
            "selected_timeline_override": None,
        },
    }
    # Synthetic inventory intentionally identifies the original WAV's four channels.
    source_item.update(inventory_one({"clip_id": source_item["clip_id"], "path": str(original)}))
    source_item["mapping_snapshots"] = {
        "source_media_pool": {"slots": [{"output_slot": 1, "input_id": "ext_boom", "channel": 1, "linked_input_index": 5}, {"output_slot": 2, "input_id": "ext_lav", "channel": 1, "linked_input_index": 6}]},
        "selected_timeline_override": None,
    }
    source_item["video"] = {"duration_seconds": SECONDS, "stored_fps": {"numerator": 24, "denominator": 1}}
    source_item["duration_seconds"] = SECONDS
    inputs = [
        {"input_id": "original", "path": str(original), "channel_count": 4, "duration_seconds": SECONDS, "sample_rate": RATE, "offset": {"unit": "samples", "numerator": 0, "sample_rate": RATE}},
        {"input_id": "ext_boom", "path": str(ext_boom), "channel_count": 1, "duration_seconds": SECONDS, "offset": {"unit": "rational_seconds", "numerator": 0, "denominator": 1}},
        {"input_id": "ext_lav", "path": str(ext_lav), "channel_count": 1, "duration_seconds": SECONDS, "offset": {"unit": "rational_seconds", "numerator": 0, "denominator": 1}},
    ]
    plan = plan_audio(source_item, inputs)
    if plan["status"] != "planned" or len(plan["slots"]) != 4 or [s["input_id"] for s in plan["slots"]] != ["ext_boom", "ext_lav", "original", "original"] or [s["channel"] for s in plan["slots"]] != [1, 1, 3, 4]:
        raise StageError(f"fixture mapping contract failed: {plan}")
    # Independent partial-coverage planner case; camera fallback covers the uncovered tail, video remains full duration.
    partial_inputs = [dict(i) for i in inputs]
    partial_inputs[1] = {**partial_inputs[1], "duration_seconds": 6}
    partial = plan_audio(source_item, partial_inputs)
    if partial["slots"][0]["fallback_gaps"] != [{"start_seconds": 6.0, "end_seconds": 10.0, "fallback": "camera_audio"}]:
        raise StageError(f"partial coverage fallback check failed: {partial['slots'][0]}")
    # Map separate external tones to outputs 1/2; preserve original embedded channels 3/4 exactly.
    cmd = ["ffmpeg", "-nostdin", "-n", "-v", "error", "-f", "lavfi", "-i", f"color=c=0x203040:s=320x180:r=24:d={SECONDS}", "-i", str(ext_boom), "-i", str(ext_lav), "-i", str(original), "-filter_complex", "[1:a]aformat=sample_fmts=s16:sample_rates=48000:channel_layouts=mono[a1];[2:a]aformat=sample_fmts=s16:sample_rates=48000:channel_layouts=mono[a2];[3:a]pan=mono|c0=c2, aformat=sample_fmts=s16:sample_rates=48000:channel_layouts=mono[a3];[3:a]pan=mono|c0=c3, aformat=sample_fmts=s16:sample_rates=48000:channel_layouts=mono[a4];[a1][a2][a3][a4]amerge=inputs=4[aout]", "-map", "0:v:0", "-map", "[aout]", "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-pix_fmt", "yuv420p", "-g", "1", "-bf", "0", "-frames:v", str(SECONDS * 24), "-c:a", "pcm_s16le", "-ar", str(RATE), "-channel_layout", "4.0", "-t", str(SECONDS), "-metadata", "comment=LAB_FIXTURE_NOT_TARGET_QUALITY_TEST", str(proxy)]
    proc = subprocess.run(cmd, check=False, capture_output=True, text=True)
    if proc.returncode:
        raise StageError(f"fixture encode failed: {proc.stderr.strip()}")
    channels = _decode_audio(proxy)
    expected = (997, 1291, FREQUENCIES[2], FREQUENCIES[3])
    measures = []
    for slot, freq in enumerate(expected):
        amps = [_tone_amplitude(channels[slot], f) for f in expected]
        peak = max(range(len(amps)), key=amps.__getitem__)
        measures.append({"output_slot": slot + 1, "expected_hz": freq, "measured_peak_hz": expected[peak], "peak_amplitude": round(amps[peak], 3), "competitor_amplitudes": [round(x, 3) for x in amps]})
        if peak != slot or amps[slot] < max(amps[:slot] + amps[slot + 1:] + [0]) * 3:
            raise StageError(f"tone order/isolation failed at slot {slot + 1}: {measures[-1]}")
    after = {p.name: {"sha256": _sha(p), "size": p.stat().st_size, "mtime_ns": p.stat().st_mtime_ns} for p in (original, ext_boom, ext_lav)}
    if before != after:
        raise StageError("source fixture changed during proxy fixture build")
    probe = ffprobe(proxy)
    video = next(s for s in probe["streams"] if s.get("codec_type") == "video")
    result = {
        "status": "PASS",
        "label": "synthetic structural/audio mapping fixture only; not actual target quality, Resolve playback, or runtime gate acceptance",
        "fixture_duration_seconds": SECONDS,
        "source_channel_frequencies_hz": list(FREQUENCIES),
        "external_input_frequencies_hz": [997, 1291],
        "proxy_output_order": ["external boom tone", "external lav tone", "original embedded channel 3", "original embedded channel 4"],
        "audio_stream_channels": 4,
        "tone_measurements": measures,
        "planner_slot_plan": plan,
        "partial_coverage_check": {"video_duration_seconds": SECONDS, "external_boom_coverage": partial["slots"][0]["coverage_seconds"], "fallback_gaps": partial["slots"][0]["fallback_gaps"], "video_not_truncated": True},
        "proxy_video": {"width": video.get("width"), "height": video.get("height"), "fps": video.get("avg_frame_rate"), "nb_frames": video.get("nb_frames"), "codec": video.get("codec_name"), "gop": 1, "b_frames": 0},
        "fixture_originals_before_after": {"unchanged": before == after, "files": before},
        "proxy_path": str(proxy),
        "ffmpeg_argv": cmd,
    }
    report = root / "fixture-qa.json"
    with report.open("x", encoding="utf-8") as f:
        json.dump(result, f, indent=2, sort_keys=True); f.write("\n")
    return result
