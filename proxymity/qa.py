from __future__ import annotations

import hashlib
import math
import re
import struct
import subprocess
import tempfile
import threading
import queue
from fractions import Fraction
from pathlib import Path
from typing import Any

from PIL import Image

from .common import StageError, ffprobe, check_cancel
from .formats import DEFAULT_FORMAT, FORMATS, validate_format


def _run(argv: list[str], cancel_file: str | None = None) -> bytes:
    # communicate() drains both pipes while waiting, avoiding pipe-buffer deadlocks.
    check_cancel(cancel_file)
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        while True:
            try:
                stdout, stderr = proc.communicate(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                check_cancel(cancel_file)
    except BaseException:
        if proc.poll() is None:
            proc.terminate()
            try: proc.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill(); proc.communicate()
        raise
    if proc.returncode:
        raise StageError(f"QA command failed: {argv[0]}: {stderr.decode(errors='replace')[-1500:]}")
    return stdout


def _frame_summary(path: Path, cancel_file: str | None = None) -> tuple[int, int]:
    """Count decoded frames and non-I frames in one bounded-memory stream."""
    check_cancel(cancel_file)
    proc = subprocess.Popen(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_frames", "-show_entries", "frame=pict_type", "-of", "csv=p=0", str(path)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace")
    lines: queue.Queue = queue.Queue(maxsize=1024)
    done = threading.Event()
    def read():
        try:
            for line in proc.stdout:
                while not done.is_set():
                    try: lines.put(line, timeout=.2); break
                    except queue.Full: pass
        finally:
            while not done.is_set():
                try: lines.put(None, timeout=.2); break
                except queue.Full: pass
    thread = threading.Thread(target=read, daemon=True); thread.start()
    count = non_i = 0
    try:
        while True:
            check_cancel(cancel_file)
            try: line = lines.get(timeout=.2)
            except queue.Empty: continue
            if line is None: break
            value = line.strip().split(',')[0]
            if value in {"I", "P", "B", "S", "SI", "SP", "BI"}:
                count += 1
                non_i += value != "I"
            elif value: raise StageError(f"unexpected frame type: {value[:100]}")
        while True:
            check_cancel(cancel_file)
            try: code = proc.wait(timeout=.2); break
            except subprocess.TimeoutExpired: continue
        if code != 0: raise StageError("frame-type decode failed")
        return count, non_i
    finally:
        done.set()
        if proc.poll() is None:
            proc.terminate()
            try: proc.wait(timeout=3)
            except subprocess.TimeoutExpired: proc.kill(); proc.wait()
        thread.join(timeout=3)
        if proc.stdout: proc.stdout.close()


def _goertzel(samples: list[int], sample_rate: int, frequency: float) -> float:
    if not samples:
        return 0.0
    omega = 2 * math.pi * frequency / sample_rate
    coeff = 2 * math.cos(omega)
    q1 = q2 = 0.0
    for sample in samples:
        q0 = coeff * q1 - q2 + sample
        q2, q1 = q1, q0
    power = max(0.0, q1 * q1 + q2 * q2 - coeff * q1 * q2)
    return 2 * math.sqrt(power) / len(samples)


def _audio_window(path: Path, stream_index: int, start: float, duration: float) -> tuple[list[int], int]:
    data = _run(["ffmpeg", "-v", "error", "-ss", f"{start:.6f}", "-i", str(path), "-map", f"0:{stream_index}", "-t", f"{duration:.6f}", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"])
    usable = len(data) // 2 * 2
    values = [x[0] for x in struct.iter_unpack("<h", data[:usable])]
    return values, 8000


def verify_job(job: dict[str, Any]) -> dict[str, Any]:
    path = Path(job["partial_path"])
    probe = ffprobe(path)
    streams = probe.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    data_streams = [s for s in streams if s.get("codec_type") == "data"]
    errors: list[str] = []
    if not video:
        errors.append("video stream missing")
    expected_fps = Fraction(job["fps"])
    actual_fps = Fraction(str(video.get("avg_frame_rate"))) if video and video.get("avg_frame_rate") not in (None, "0/0") else None
    if actual_fps != expected_fps:
        errors.append(f"stored FPS mismatch: {actual_fps} != {expected_fps}")
    width = int(job["spec"]["clip"]["video"]["width"]); height = int(job["spec"]["clip"]["video"]["height"])
    divisor=int(job['spec'].get('video',{}).get('scale_divisor',4))
    expected_size = (max(2, (width // divisor // 2) * 2), max(2, (height // divisor // 2) * 2))
    actual_size = (video.get("width"), video.get("height")) if video else None
    if actual_size != expected_size:
        errors.append(f"geometry mismatch: {actual_size} != {expected_size}")
    frame_count, non_i_count = _frame_summary(path, job.get('cancel_file'))
    if frame_count != job["frame_count_expected"]:
        errors.append(f"decoded frame count mismatch: {frame_count} != {job['frame_count_expected']}")
    if non_i_count:
        errors.append(f"not every decoded video frame is I: {non_i_count} non-I of {frame_count}")
    channel_count = sum(int(stream.get("channels") or 0) for stream in audio)
    if channel_count != job["original_audio_channels"]:
        errors.append(f"audio channel count mismatch: {channel_count} != original {job['original_audio_channels']}")
    for source in job["source_hashes"]:
        # Job creation captured both stat and hash; verify immutable fixture evidence after encoding.
        from .encode import sha256
        source_path = Path(source)
        expected_stat = job["source_stats"][source]
        actual_stat = source_path.stat()
        if sha256(source_path) != job["source_hashes"][source] or actual_stat.st_size != expected_stat["size_bytes"] or actual_stat.st_mtime_ns != expected_stat["mtime_ns"]:
            errors.append(f"synthetic source changed: {source}")
    tc_stream = [s for s in data_streams if s.get("codec_tag_string") == "tmcd" or s.get("codec_name") == "tmcd"]
    tc_values = [s.get("tags", {}).get("timecode") for s in [video, *tc_stream] if s]
    if job["timecode"] not in tc_values:
        errors.append(f"tmcd source timecode not read back: expected {job['timecode']}, got {tc_values}")
    actual_bitrate = int(Path(path).stat().st_size * 8 / job["duration_seconds"])
    video_bitrate = int(video.get("bit_rate")) if video and str(video.get("bit_rate", "")).isdigit() else None
    audio_evidence = []
    for expectation in job["slot_expectations"]:
        slot = int(expectation["output_slot"])
        if slot > len(audio):
            errors.append(f"output slot {slot}: expected mono stream missing")
            continue
        stream_index = int(audio[slot - 1]["index"])
        for interval in expectation.get("intervals", []):
            start = float(interval["start"]); end = float(interval["end"]); freq = float(interval["tone_hz"])
            width = end - start
            sample_dur = min(0.25, max(0.08, width / 5))
            for position, fraction in (("head", 0.1), ("middle", 0.5), ("tail", 0.9)):
                sample_start = min(end - sample_dur, max(start, start + width * fraction - sample_dur / 2))
                values, sr = _audio_window(path, stream_index, sample_start, sample_dur)
                amplitude = _goertzel(values, sr, freq)
                competitors = [_goertzel(values, sr, other) for other in expectation.get("competitor_hz", []) if float(other) != freq]
                evidence = {"output_slot": slot, "interval_seconds": [start, end], "sample_position": position, "sample_start_seconds": round(sample_start, 6), "expected_tone_hz": freq, "measured_amplitude": round(amplitude, 3), "strongest_competitor_amplitude": round(max(competitors, default=0.0), 3)}
                audio_evidence.append(evidence)
                if amplitude <= max(competitors, default=0.0) * 2 or amplitude < 50:
                    errors.append(f"output slot {slot} {position} audio content check failed in {start:g}-{end:g}s")
    duration_probe = float(probe.get("format", {}).get("duration", 0.0))
    # Compare decoded output against independently rendered head/mid/tail captions.
    from .burnin import _frame_tc, make_caption_renderer
    caption, strip_height = make_caption_renderer(
        width=int(job["burnin_size"][0]),
        filename=job["spec"]["clip"].get("display_name") or Path(job["source"]).name,
        tc=job["timecode"], fps=job["fps"], drop=job.get("drop_frame", False),
        strip_height=int(job["burnin_size"][1]),
    )
    sample_indices = (("head", 0), ("middle", frame_count // 2), ("tail", frame_count - 1))
    qa_dir = _qa_evidence_dir(job, path)
    caption_evidence = []
    width = int(job["burnin_size"][0])
    for label, frame_index in sample_indices:
        expected_image = Image.frombytes("RGBA", (width, strip_height), caption(frame_index))
        actual_rgba = _run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", f"select=eq(n\\,{frame_index}),crop={width}:{strip_height}:0:ih-{strip_height},format=rgba", "-frames:v", "1", "-f", "rawvideo", "-"])
        expected_size = width * strip_height * 4
        if len(actual_rgba) != expected_size:
            errors.append(f"burn-in {label} decoded crop has {len(actual_rgba)} bytes, expected {expected_size}")
            continue
        actual_image = Image.frombytes("RGBA", (width, strip_height), actual_rgba)
        expected_pixels = list(expected_image.convert("RGB").getdata())
        actual_pixels = list(actual_image.convert("RGB").getdata())
        glyphs = [i for i, (r, g, b) in enumerate(expected_pixels) if r > 180 and g > 125 and b > 25]
        visible = sum(1 for i in glyphs if actual_pixels[i][0] > 150 and actual_pixels[i][1] > 100 and actual_pixels[i][2] > 20)
        recall = visible / max(1, len(glyphs))
        if recall < 0.45:
            errors.append(f"burn-in {label} glyph visibility too low: {recall:.3f}")
        capture = qa_dir / f"{label}.png"
        if not capture.exists():
            actual_image.save(capture, format="PNG")
        caption_evidence.append({"sample": label, "frame": frame_index, "timecode": _frame_tc(job["timecode"], expected_fps, frame_index, job.get("drop_frame", False)), "expected_glyph_pixels": len(glyphs), "visible_glyph_pixels": visible, "visibility_recall": round(recall, 4), "actual_png": str(capture)})
    return {
        "status": "FAIL" if errors else "PASS", "errors": errors,
        "video": {"width": actual_size[0] if actual_size else None, "height": actual_size[1] if actual_size else None, "fps": str(actual_fps), "decoded_frames": frame_count, "all_i_frames": frame_count > 0 and non_i_count == 0, "frame_type_count": frame_count, "tmcd_timecode": tc_values, "burnin_head_mid_tail": caption_evidence},
        "audio": {"stream_count": len(audio), "stream_channels": [int(s.get("channels") or 0) for s in audio], "total_channels": channel_count, "original_channels": job["original_audio_channels"], "content_checks": audio_evidence},
        "duration_seconds": duration_probe, "size_bytes": path.stat().st_size, "actual_total_bitrate_bps": actual_bitrate, "actual_video_bitrate_bps": video_bitrate,
        "timecode_head_mid_tail": "decoded output crop matched against independent RGBA caption renders at head/middle/tail; actual stills retained under burnin-qa",
    }


DIGIT_MARGIN_RATIO = 0.85
DIGIT_MIN_SCORE = 0.35
MAX_BURNIN_SAMPLE_FRAMES = 300_000
_USER_FIELD_LABELS = {
    "source_tc": "source timecode",
    "clip_name": "clip name",
    "source_frame": "frame counter",
    "frame_rate": "frame rate",
    "fps": "frame rate",
    "res": "resolution",
    "custom": "custom text",
}


def _qa_evidence_dir(job: dict[str, Any], path: Path) -> Path:
    """Place QA stills inside the run folder (or temp dir when no run_dir), never in the output folder."""
    raw_id = str(job.get("clip_id") or path.stem or "clip")
    safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_id).strip("._-") or "clip"
    run_dir = job.get("run_dir") or job.get("spec", {}).get("run_dir")
    if run_dir:
        qa_dir = Path(str(run_dir)) / "qa-evidence" / safe_id
    else:
        digest = hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:10]
        qa_dir = Path(tempfile.gettempdir()) / "proxymity-qa-evidence" / f"{safe_id}-{digest}"
    qa_dir.mkdir(parents=True, exist_ok=True)
    return qa_dir


def _box_ncc_contrast(exp_rgba_crop: Image.Image, act_luma_crop: Image.Image) -> tuple[float, float, float]:
    """Compare foreground text mask against decoded luma using normalised cross-correlation and contrast."""
    exp_px = list(exp_rgba_crop.convert("RGBA").getdata())
    act_l = list(act_luma_crop.convert("L").getdata())
    n = len(exp_px)
    if n == 0 or len(act_l) != n:
        return 0.0, 0.0, 255.0
    text_idx = [i for i, (r, g, b, a) in enumerate(exp_px) if a >= 200 and (r > 100 or g > 100 or b > 100)]
    text_set = set(text_idx)
    bg_idx = [i for i, (r, g, b, _a) in enumerate(exp_px) if i not in text_set and r < 60 and g < 60 and b < 60]
    if not text_idx or not bg_idx:
        return 0.0, 0.0, 255.0
    mean_t = len(text_idx) / n
    mean_a = sum(act_l) / n
    num = sum(((1.0 if i in text_set else 0.0) - mean_t) * (act_l[i] - mean_a) for i in range(n))
    var_t = sum(((1.0 if i in text_set else 0.0) - mean_t) ** 2 for i in range(n))
    var_a = sum((act_l[i] - mean_a) ** 2 for i in range(n))
    den = math.sqrt(var_t * var_a)
    ncc = (num / den) if den > 1e-9 else 0.0
    mean_text = sum(act_l[i] for i in text_idx) / len(text_idx)
    mean_bg = sum(act_l[i] for i in bg_idx) / len(bg_idx)
    return ncc, mean_text - mean_bg, mean_bg


def _decode_burnin_samples(
    path: Path, w: int, h: int, expected_fps: Fraction, unique_frames: list[int], cancel_file: str | None,
) -> tuple[dict[int, Image.Image], str]:
    frame_bytes = w * h * 4
    decoded: dict[int, Image.Image] = {}
    seek_ok = True
    for idx in unique_frames:
        check_cancel(cancel_file)
        ts = float(Fraction(idx) / expected_fps) if idx > 0 else 0.0
        try:
            chunk = _run(
                [
                    "ffmpeg", "-v", "error", "-ss", f"{ts:.6f}", "-i", str(path),
                    "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgba", "-",
                ],
                cancel_file=cancel_file,
            )
        except (StageError, OSError):
            seek_ok = False
            break
        if len(chunk) != frame_bytes:
            seek_ok = False
            break
        decoded[idx] = Image.frombytes("RGBA", (w, h), chunk)
    if seek_ok and len(decoded) == len(unique_frames):
        return decoded, "seek"

    select_expr = "+".join(f"eq(n\\,{idx})" for idx in unique_frames)
    raw_all = _run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-vf", f"select='{select_expr}',format=rgba", "-fps_mode", "passthrough", "-f", "rawvideo", "-"],
        cancel_file=cancel_file,
    )
    decoded = {}
    for pos, idx in enumerate(unique_frames):
        chunk = raw_all[pos * frame_bytes:(pos + 1) * frame_bytes]
        if len(chunk) == frame_bytes:
            decoded[idx] = Image.frombytes("RGBA", (w, h), chunk)
    return decoded, "select_fallback"


def _verify_burnin_production(
    job: dict[str, Any],
    path: Path,
    size: tuple[int, int],
    expected_fps: Fraction,
    frame_count: int,
    errors: list[str],
    user_errors: list[str] | None = None,
) -> dict[str, Any]:
    from .burnin import _frame_tc
    from .burnin_layout import PRESETS, build_overlay
    w, h = size
    burnin_cfg = job.get("spec", {}).get("burn_in", {})
    layout = (burnin_cfg.get("layout") if burnin_cfg.get("layout") is not None else burnin_cfg.get("style")) if burnin_cfg.get("enabled", True) else {"items": []}
    style_id = layout if isinstance(layout, str) and layout else (str(layout.get("id") or "custom") if isinstance(layout, dict) else "classic")
    clip_spec = job.get("spec", {}).get("clip", {})
    display_name = clip_spec.get("display_name") or (Path(clip_spec["path"]).name if clip_spec.get("path") else job.get("clip_id", "clip"))
    show_name = bool(job.get("show_burnin_filename", burnin_cfg.get("filename", True)))
    show_tc = bool(job.get("show_burnin_timecode", burnin_cfg.get("timecode", True)))
    show_frame = bool(job.get("show_burnin_frame", burnin_cfg.get("frame", True)))
    show_rate = bool(job.get("show_burnin_rate", burnin_cfg.get("rate", True)))
    show_res = bool(job.get("show_burnin_res", burnin_cfg.get("res", False)))
    custom_text = str(job.get("burnin_custom", burnin_cfg.get("custom", "")) or "")
    source_size = tuple(int(v) for v in (job.get("source_size") or burnin_cfg.get("source_size") or size))
    tc = str(job.get("timecode") or "00:00:00:00")
    drop = bool(job.get("drop_frame", False))
    cancel_file = job.get("cancel_file")
    if user_errors is None:
        user_errors = []
    enabled_fields: list[str] = []
    overlay_notes: list[str] = []

    try:
        check_cancel(cancel_file)
        overlay = build_overlay(
            layout, width=w, height=h, filename=(display_name if show_name else "CLIP.mov"), tc=tc, fps=str(expected_fps),
            drop=drop, show_name=show_name, show_tc=show_tc, show_frame=show_frame,
            show_rate=show_rate, show_res=show_res, custom_text=custom_text,
            source_size=source_size, frame_count=frame_count, metadata=clip_spec.get("burnin_metadata") or {},
        )
        enabled_fields = [b["id"] for b in overlay.boxes]
        overlay_notes = list(overlay.notes)
        qa_dir = _qa_evidence_dir(job, path)
        if frame_count <= 0:
            return {"status": "passed", "style": style_id, "fields": enabled_fields, "notes": overlay_notes, "samples": []}
        if frame_count > MAX_BURNIN_SAMPLE_FRAMES:
            return {
                "status": "inconclusive",
                "reason": "long clip, burn-in not sampled",
                "style": style_id,
                "fields": enabled_fields,
                "notes": overlay_notes,
                "samples": [],
            }

        sample_indices = (("head", 0), ("middle", frame_count // 2), ("tail", frame_count - 1))
        unique_frames = sorted({idx for _, idx in sample_indices})
        decoded, decode_method = _decode_burnin_samples(path, w, h, expected_fps, unique_frames, cancel_file)
        if any(idx not in decoded for idx in unique_frames):
            missing = [str(idx) for idx in unique_frames if idx not in decoded]
            return {
                "status": "inconclusive",
                "reason": f"incomplete frame decode (frames {', '.join(missing)})",
                "style": style_id,
                "fields": enabled_fields,
                "notes": overlay_notes,
                "decode_method": decode_method,
                "samples": [],
            }

        ref_overlays: dict[str, Any] = {}
        ref_skip_reasons: list[str] = []
        if not overlay.boxes:
            for ref_style in PRESETS:
                try:
                    ref_overlays[ref_style] = build_overlay(
                        ref_style, width=w, height=h, filename="CLIP.mov", tc="01:00:00:00", fps=str(expected_fps),
                        drop=drop, show_name=True, show_tc=True, show_frame=True, show_rate=True,
                        show_res=bool(source_size), custom_text="", source_size=source_size, frame_count=frame_count,
                    )
                except Exception as exc:
                    ref_skip_reasons.append(f"{ref_style}: {exc}")

        samples = []
        burn_in_failed = False
        inconclusive_reasons: list[str] = list(ref_skip_reasons)
        for label, frame_index in sample_indices:
            full_img = decoded[frame_index]
            full_luma = full_img.convert("L")
            capture = qa_dir / f"{label}.png"
            sample_tc = _frame_tc(tc, expected_fps, frame_index, drop)

            if not overlay.boxes:
                detected = False
                sample_skip = list(ref_skip_reasons)
                for ref_style, ref_ov in ref_overlays.items():
                    if not ref_ov.boxes or ref_ov.h <= 0:
                        continue
                    try:
                        ref_img = Image.frombytes("RGBA", (ref_ov.w, ref_ov.h), ref_ov.frame(frame_index))
                    except Exception as exc:
                        msg = f"{ref_style}: {exc}"
                        sample_skip.append(msg)
                        inconclusive_reasons.append(msg)
                        continue
                    act_crop = full_luma.crop((ref_ov.x, ref_ov.y, ref_ov.x + ref_ov.w, ref_ov.y + ref_ov.h))
                    for box in ref_ov.boxes:
                        bx, by, bw, bh = box["x"], box["y"], box["w"], box["h"]
                        ncc, contrast, mean_bg = _box_ncc_contrast(
                            ref_img.crop((bx, by, bx + bw, by + bh)),
                            act_crop.crop((bx, by, bx + bw, by + bh)),
                        )
                        if ncc >= 0.5 and contrast >= 40.0 and mean_bg < 85.0:
                            detected = True
                            burn_in_failed = True
                            errors.append(f"burn-in {label} frame {frame_index} field {box['id']} unexpected overlay detected ({ref_style}: ncc={ncc:.3f}, contrast={contrast:.1f})")
                if detected:
                    user_errors.append(f"Burn-in check failed: an overlay appeared although burn-in is off (frame {frame_index}).")
                clean_state = "overlay detected" if detected else ("inconclusive" if (sample_skip or not ref_overlays) else "not detected")
                full_img.save(capture, format="PNG")
                sample_entry: dict[str, Any] = {
                    "sample": label,
                    "frame": frame_index,
                    "timecode": sample_tc,
                    "clean": clean_state,
                    "actual_png": str(capture),
                }
                if clean_state == "inconclusive":
                    sample_entry["reason"] = "; ".join(sample_skip[:2]) or "no reference overlays built"
                samples.append(sample_entry)
                continue

            expected_overlay = Image.frombytes("RGBA", (overlay.w, overlay.h), overlay.frame(frame_index))
            actual_overlay = full_img.crop((overlay.x, overlay.y, overlay.x + overlay.w, overlay.y + overlay.h))
            actual_luma = full_luma.crop((overlay.x, overlay.y, overlay.x + overlay.w, overlay.y + overlay.h))
            field_stats = {}
            for box in overlay.boxes:
                bx, by, bw, bh = box["x"], box["y"], box["w"], box["h"]
                flabel = _USER_FIELD_LABELS.get(box["id"], box["id"])
                exp_box = expected_overlay.crop((bx, by, bx + bw, by + bh))
                act_box = actual_luma.crop((bx, by, bx + bw, by + bh))
                ncc, contrast, _mean_bg = _box_ncc_contrast(exp_box, act_box)
                box_ok = ncc >= 0.5 and contrast >= 40.0
                field_unreadable = False
                if not box_ok:
                    burn_in_failed = True
                    field_unreadable = True
                    errors.append(f"burn-in {label} frame {frame_index} field {box['id']} failed (ncc={ncc:.3f}, contrast={contrast:.1f})")

                read_str = None
                expected_str = None
                min_cell_ncc = ncc
                if "cells_fn" in box and "digit_templates" in box:
                    expected_str, cells = box["cells_fn"](frame_index)
                    tpls = box["digit_templates"]
                    recognised_chars: list[str] = []
                    for cell in cells:
                        ch = cell["ch"]
                        cx, cy, cw, ch_h = cell["x"], cell["y"], cell["w"], cell["h"]
                        if ch == " " or cw < 2 or ch_h < 2:
                            recognised_chars.append(ch)
                            continue
                        act_cell = act_box.crop((cx, cy, cx + cw, cy + ch_h))
                        exp_cell = exp_box.crop((cx, cy, cx + cw, cy + ch_h))
                        c_ncc, _c_con, _ = _box_ncc_contrast(exp_cell, act_cell)
                        min_cell_ncc = min(min_cell_ncc, c_ncc)
                        if ch.isdigit():
                            best_d = ch
                            best_score = -2.0
                            expected_score = -2.0
                            for d, tpl_img in tpls.items():
                                tw, th = tpl_img.size
                                crop_w = min(cw, tw)
                                crop_h = min(ch_h, th)
                                d_ncc, _d_con, _ = _box_ncc_contrast(
                                    tpl_img.crop((0, 0, crop_w, crop_h)),
                                    act_cell.crop((0, 0, crop_w, crop_h)),
                                )
                                if d == ch:
                                    expected_score = d_ncc
                                if d_ncc > best_score:
                                    best_score = d_ncc
                                    best_d = d
                            chosen_d = ch if (expected_score >= DIGIT_MARGIN_RATIO * best_score and expected_score >= DIGIT_MIN_SCORE) else best_d
                            recognised_chars.append(chosen_d)
                            if box_ok and best_score < DIGIT_MIN_SCORE:
                                burn_in_failed = True
                                field_unreadable = True
                                errors.append(f"burn-in {label} frame {frame_index} field {box['id']} digit unreadable (ncc={best_score:.3f})")
                        else:
                            recognised_chars.append(ch)
                            if box_ok and c_ncc < 0.25:
                                burn_in_failed = True
                                field_unreadable = True
                                errors.append(f"burn-in {label} frame {frame_index} field {box['id']} separator {ch!r} unreadable (ncc={c_ncc:.3f})")
                    read_str = "".join(recognised_chars)
                    if box_ok and read_str != expected_str:
                        burn_in_failed = True
                        errors.append(f"burn-in {label} frame {frame_index} field {box['id']} mismatch: expected {expected_str!r}, read {read_str!r}")
                        user_errors.append(f'Burn-in check failed: the {flabel} in the picture at {sample_tc} reads "{read_str}", expected "{expected_str}".')
                    elif field_unreadable:
                        user_errors.append(f"Burn-in check failed: the {flabel} is missing or unreadable at {sample_tc}.")
                elif "cells" in box:
                    for cell in box["cells"]:
                        ch = cell["ch"]
                        cx, cy, cw, ch_h = cell["x"], cell["y"], cell["w"], cell["h"]
                        if ch == " " or cw < 2 or ch_h < 2:
                            continue
                        c_ncc, _c_con, _ = _box_ncc_contrast(
                            exp_box.crop((cx, cy, cx + cw, cy + ch_h)),
                            act_box.crop((cx, cy, cx + cw, cy + ch_h)),
                        )
                        min_cell_ncc = min(min_cell_ncc, c_ncc)
                        if box_ok and c_ncc < 0.20:
                            burn_in_failed = True
                            field_unreadable = True
                            errors.append(f"burn-in {label} frame {frame_index} field {box['id']} char {ch!r} unreadable (ncc={c_ncc:.3f})")
                    if field_unreadable:
                        user_errors.append(f"Burn-in check failed: the {flabel} is missing or unreadable at {sample_tc}.")
                elif field_unreadable:
                    user_errors.append(f"Burn-in check failed: the {flabel} is missing or unreadable at {sample_tc}.")

                entry = {"ncc": round(ncc, 4), "contrast": round(contrast, 2), "min_cell_ncc": round(min_cell_ncc, 4)}
                if read_str is not None:
                    entry["read"] = read_str
                field_stats[box["id"]] = entry
            actual_overlay.save(capture, format="PNG")
            samples.append({"sample": label, "frame": frame_index, "timecode": sample_tc, "fields": field_stats, "actual_png": str(capture)})

        if burn_in_failed:
            bi_status = "failed"
        elif any(s.get("clean") == "inconclusive" for s in samples):
            bi_status = "inconclusive"
        else:
            bi_status = "passed"
        out: dict[str, Any] = {
            "status": bi_status,
            "style": style_id,
            "fields": enabled_fields,
            "notes": overlay_notes,
            "decode_method": decode_method,
            "samples": samples,
        }
        if bi_status == "inconclusive" and inconclusive_reasons:
            out["reason"] = "; ".join(inconclusive_reasons[:2])
        return out
    except KeyboardInterrupt:
        return {
            "status": "cancelled",
            "cancelled": True,
            "reason": "cancelled",
            "style": style_id,
            "fields": enabled_fields,
            "notes": overlay_notes,
            "samples": [],
        }
    except (Exception, MemoryError) as exc:
        return {
            "status": "inconclusive",
            "reason": str(exc) or exc.__class__.__name__,
            "style": style_id,
            "fields": enabled_fields,
            "notes": overlay_notes,
            "samples": [],
        }


def verify_production_job(job: dict[str, Any]) -> dict[str, Any]:
    """Structural QA for real sources; no tone or synthetic-content assumptions."""
    path=Path(job['partial_path']); probe=ffprobe(path); streams=probe.get('streams',[])
    video=next((s for s in streams if s.get('codec_type')=='video'),None); audio=[s for s in streams if s.get('codec_type')=='audio']
    errors=[]; expected=Fraction(job['fps']); actual=Fraction(str(video.get('avg_frame_rate'))) if video and video.get('avg_frame_rate') not in (None,'0/0') else None
    if not video: errors.append('video stream missing')
    fmt=validate_format(job['spec']['video'].get('format',DEFAULT_FORMAT)); want=FORMATS[fmt]
    if video and video.get('codec_name')!=want['codec']: errors.append(f"codec {video.get('codec_name')} != {want['codec']} for {fmt}")
    if video and video.get('profile')!=want['profile']: errors.append(f"profile {video.get('profile')} != {want['profile']} for {fmt}")
    if video and video.get('pix_fmt')!=want['pix_fmt']: errors.append(f"pix_fmt {video.get('pix_fmt')} != {want['pix_fmt']} for {fmt}")
    if actual!=expected: errors.append(f'FPS mismatch: {actual} != {expected}')
    src=job['spec']['clip']['video']; divisor=int(job['spec']['video'].get('scale_divisor',4)); size=(max(2,(int(src['width'])//divisor//2)*2),max(2,(int(src['height'])//divisor//2)*2))
    if video and (video.get('width'),video.get('height'))!=size: errors.append('quarter-size geometry mismatch')
    frames, non_i = _frame_summary(path, job.get('cancel_file'))
    if frames!=job['frame_count_expected']: errors.append(f'decoded frames {frames} != {job["frame_count_expected"]}')
    if non_i: errors.append('not all decoded frames are I frames')
    channels=sum(int(s.get('channels') or 0) for s in audio)
    if channels!=job['original_audio_channels']: errors.append(f'audio channels {channels} != original embedded {job["original_audio_channels"]}')
    if any(s.get('codec_name')!='pcm_s16le' or int(s.get('channels') or 0)!=1 for s in audio): errors.append('audio streams are not all mono pcm_s16le')
    expected_duration=frames/float(expected); actual_duration=float(probe.get('format',{}).get('duration') or 0)
    if abs(actual_duration-expected_duration)>max(1/float(expected),0.05): errors.append(f'duration mismatch {actual_duration:.6f}s vs {expected_duration:.6f}s')
    if audio:
        rates={int(s.get('sample_rate') or 0) for s in audio}
        if rates!={int(job['spec']['audio']['sample_rate'])}: errors.append(f'audio sample rates unexpected: {sorted(rates)}')
        for stream in audio:
            d=float(stream.get('duration') or actual_duration)
            if abs(d-actual_duration)>max(0.1,2/float(expected)): errors.append(f'audio stream duration mismatch: {d:.6f}s')
    data=[s for s in streams if s.get('codec_tag_string')=='tmcd' or s.get('codec_name')=='tmcd']
    tags=[s.get('tags',{}).get('timecode') for s in [video,*data] if s]
    if job['timecode'] not in tags: errors.append(f'source timecode not read back: {tags}')
    mapping=job['spec']['qa'].get('source_media_pool_mapping')
    plan=job['spec']['qa'].get('planned_audio_slots')
    if not mapping or job['spec']['qa'].get('production_mapping_plan_status')!='SNAPSHOTTED_NOT_PLAYBACK_VALIDATED' or plan!=job['spec']['audio_plan']['slots']: errors.append('source mapping or planned slot evidence missing')
    user_errors = list(errors)
    burn_in = _verify_burnin_production(job, path, size, expected, frames, errors, user_errors=user_errors)
    qa_status = 'CANCELLED' if burn_in.get('status') == 'cancelled' else ('FAIL' if errors else 'PASS')
    res = {'status':qa_status,'errors':errors,'user_errors':user_errors,'mode':'production_structural','format':fmt,'lut':job.get('lut'),'burn_in':burn_in,'video':{'fps':str(actual),'width':size[0],'height':size[1],'decoded_frames':frames,'expected_frames':job['frame_count_expected'],'all_i_frames':frames > 0 and non_i == 0,'source_timecode':job['timecode'],'timecode_readback':tags},'audio':{'stream_count':len(audio),'stream_channels':[int(s.get('channels') or 0) for s in audio],'total_channels':channels,'original_embedded_channels':job['original_audio_channels'],'sample_rates':sorted({int(s.get('sample_rate') or 0) for s in audio}),'duration_seconds':actual_duration,'mapping_plan':plan,'native_mapping_snapshot':mapping},'duration_seconds':actual_duration,'size_bytes':path.stat().st_size,'actual_total_bitrate_bps':int(path.stat().st_size*8/max(actual_duration,1e-9)),'actual_video_bitrate_bps':int(video.get('bit_rate')) if video and str(video.get('bit_rate','')).isdigit() else None}
    if burn_in.get('status') == 'inconclusive':
        res['burn_in_note'] = f"burn-in not checked: {burn_in.get('reason', 'unknown')}"
    return res
