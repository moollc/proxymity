from __future__ import annotations

import errno
import hashlib
import shutil
import json
import os
import subprocess
import time
import uuid
from fractions import Fraction
from pathlib import Path
from typing import Any

from .common import StageError, canonical_hash, tool_version, identity, evidence, check_cancel
from .formats import DEFAULT_FORMAT, DEFAULT_PRORES_ENCODER, validate_format, validate_prores_encoder, has_bitrate, is_prores, encoder_name, video_args
from .luts import check_spec_lut, ffmpeg_filter
from . import osdeps
from . import pace as _pace


def sha256(path: Path, cancel_file: str | None = None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            check_cancel(cancel_file)
            digest.update(block)
    return digest.hexdigest()


def _audio_stream_channel(streams: list[dict[str, Any]], channel: int) -> tuple[int, int]:
    """Resolve flattened 1-based input channel to ffmpeg stream index and local channel."""
    remaining = channel
    for stream in streams:
        channels = int(stream.get("channels") or 0)
        if remaining <= channels:
            return int(stream["stream_index"]), remaining - 1
        remaining -= channels
    raise StageError(f"mapped audio channel {channel} is unavailable in probed audio streams")


def _sec(value: Any) -> Fraction:
    return Fraction(str(value))


def _time(value: Fraction) -> str:
    return f"{float(value):.9f}"


UNFINISHED_DIR = ".Proxymity-unfinished"


def prepare_output_paths(final_path: Path, partial_path: Path, *, resume: bool) -> Path | None:
    """A finished proxy is never overwritten. An unfinished file left by a cancelled or interrupted run (same job name) must not fail the
    whole batch: unless this run is a Resume of it, the old file is set aside (never deleted) in a hidden folder beside it and the clip
    starts afresh. Returns where the old file went, or None."""
    if resume:
        return None
    if final_path.exists():
        raise StageError(f"output path already exists; refusing overwrite: {final_path}. For clips with the same name, enable Replicate source folders")
    if not partial_path.exists():
        return None
    import time as _time
    parked_dir = partial_path.parent / UNFINISHED_DIR
    parked_dir.mkdir(exist_ok=True)
    dest = parked_dir / f"{partial_path.name}.{_time.strftime('%Y%m%d-%H%M%S')}"
    n = 1
    while dest.exists():
        n += 1
        dest = parked_dir / f"{partial_path.name}.{_time.strftime('%Y%m%d-%H%M%S')}-{n}"
    os.replace(partial_path, dest)
    return dest


def build_job(spec: dict[str, Any]) -> dict[str, Any]:
    """Build argv for an explicitly synthetic lab or protected production job."""
    mode = spec.get("mode", "lab")
    if spec.get("execution_enabled") is not True or mode not in {"lab", "production"}:
        raise StageError("encoding requires execution_enabled:true and mode lab/production")
    if mode == "lab" and spec.get("lab_synthetic_only") is not True:
        raise StageError("lab encoding requires lab_synthetic_only:true")
    if mode == "production" and (spec.get("production_enabled") is not True or spec.get("protected_sources") is not True):
        raise StageError("production encoding requires production_enabled and protected_sources attestations")
    clip = spec["clip"]
    plan = spec["audio_plan"]
    if plan.get("status") != "planned" or plan.get("blockers"):
        raise StageError(f"{clip.get('clip_id')}: audio plan is blocked")
    output_root = Path(spec["output_root"]).resolve()
    allowed_root = Path(spec.get("allowed_lab_root", spec["output_root"])).resolve()
    if mode == "lab" and output_root != allowed_root and allowed_root not in output_root.parents:
        raise StageError("lab output must stay inside the configured synthetic lab root")
    source_path = Path(clip["path"]).resolve(strict=True)
    if mode == "lab" and not spec.get("synthetic_sources_only"):
        raise StageError("source not marked synthetic")
    inputs_by_id = {entry["input_id"]: entry for entry in spec["inputs"]}
    for item in spec["inputs"]:
        path = item.get("path")
        if path:
            p = Path(path).resolve(strict=True)
            if mode == "lab" and not item.get("synthetic"):
                raise StageError(f"non-synthetic input blocked: {p}")
            item["path"] = str(p)
    if mode == "production":
        for item in spec["inputs"]:
            raw = item.get("path")
            if not raw: continue
            protected = Path(raw).resolve(strict=True)
            if output_root == protected.parent or output_root in protected.parents or protected.parent in output_root.parents:
                raise StageError(f"production output must stay outside protected source tree: {protected}")
    if mode == "production" and spec.get("resume_requested"):
        if not output_root.is_dir():
            raise StageError("This run belongs to a different output folder. Choose that folder first.")
    else:
        output_root.mkdir(parents=True, exist_ok=True)
    original_input = inputs_by_id.get("original")
    if not original_input or Path(original_input.get("path", "")).resolve(strict=True) != source_path:
        raise StageError("original embedded fallback path must resolve to the probed source clip")
    if int(original_input.get("channel_count", -1)) != int(clip.get("original_embedded_audio_channel_count", -2)):
        raise StageError("original embedded fallback channel count does not match the probed source")
    fps = clip.get("video", {}).get("stored_fps")
    if not fps or not int(fps.get("numerator", 0)) or not int(fps.get("denominator", 0)):
        raise StageError("missing exact stored rational FPS")
    rate = Fraction(int(fps["numerator"]), int(fps["denominator"]))
    from .common import SUPPORTED_RATES
    if rate not in SUPPORTED_RATES:
        raise StageError(f"unsupported stored FPS {rate}")
    video_cfg = spec["video"]
    fmt = validate_format(video_cfg.get("format", DEFAULT_FORMAT))
    prores_encoder = validate_prores_encoder(video_cfg.get("prores_encoder", DEFAULT_PRORES_ENCODER))
    if prores_encoder != DEFAULT_PRORES_ENCODER and not is_prores(fmt):
        raise StageError("the ProRes encoder choice applies only to the ProRes formats")
    if fmt != DEFAULT_FORMAT and mode != "production":
        raise StageError("only production jobs may use a non-H.264 format")
    if not has_bitrate(fmt) and video_cfg.get("bitrate_status") != "NOT_APPLICABLE_INTRA_FORMAT":
        raise StageError("intra format must declare bitrate_status NOT_APPLICABLE_INTRA_FORMAT")
    if mode == "lab" and video_cfg.get("bitrate_status") != "SYNTHETIC_STRUCTURAL_TARGET":
        raise StageError("lab bitrate must be explicitly marked synthetic structural target")
    qa_contract = spec.get("qa", {})
    if mode == "production" and (video_cfg.get("bitrate_status") != ("USER_EDITABLE_PRODUCTION_TARGET" if has_bitrate(fmt) else "NOT_APPLICABLE_INTRA_FORMAT")
            or qa_contract.get("production_mapping_plan_status") != "SNAPSHOTTED_NOT_PLAYBACK_VALIDATED"
            or not isinstance(qa_contract.get("source_media_pool_mapping"), dict)
            or not isinstance(qa_contract.get("planned_audio_slots"), list)):
        raise StageError("production bitrate or honest native mapping-plan evidence is missing")
    if has_bitrate(fmt) and int(video_cfg.get("video_bitrate_kbps", 0)) <= 0:
        raise StageError("video bitrate must be positive")
    width = int(clip["video"]["width"]); height = int(clip["video"]["height"])
    duration = _sec(clip.get("duration_seconds", clip["video"]["duration_seconds"]))
    frame_count = clip["video"].get("frame_count")
    if not isinstance(frame_count, int) or frame_count <= 0:
        raise StageError("source frame_count must be verified by ffprobe")
    tc = clip["video"].get("timecode")
    if not tc:
        raise StageError("source timecode is required or needs an explicit verified override")
    display_name = str(clip.get("display_name") or source_path.name)
    paths: list[str] = [str(source_path)]
    input_index = {"original": 0}
    for slot in plan["slots"]:
        input_id = slot["input_id"]
        if input_id == "silence" or input_id == "original" or input_id in input_index:
            continue
        if input_id not in inputs_by_id or not inputs_by_id[input_id].get("path"):
            raise StageError(f"slot {slot['output_slot']}: mapped input path is unavailable")
        input_index[input_id] = len(paths)
        paths.append(inputs_by_id[input_id]["path"])

    graph: list[str] = []
    audio_labels: list[str] = []
    sample_rate = int(spec.get("audio", {}).get("sample_rate", 48000))
    for slot in plan["slots"]:
        n = int(slot["output_slot"])
        start_coverage = _sec(slot.get("coverage_seconds", {}).get("start", 0))
        end_coverage = _sec(slot.get("coverage_seconds", {}).get("end", float(duration)))
        # Build ordered intervals from the planner's coverage and camera fallback gaps.
        boundaries = {Fraction(0), duration, start_coverage, end_coverage}
        for gap in slot.get("fallback_gaps", []):
            boundaries.add(_sec(gap["start_seconds"])); boundaries.add(_sec(gap["end_seconds"]))
        points = sorted(max(Fraction(0), min(duration, x)) for x in boundaries)
        pieces: list[str] = []
        for a, b in zip(points, points[1:]):
            if b <= a:
                continue
            external = slot["input_id"] not in {"original", "silence"} and a >= start_coverage and b <= end_coverage
            if slot["input_id"] == "silence":
                label = f"s{n}p{len(pieces)}"
                graph.append(f"anullsrc=r={sample_rate}:cl=mono,atrim=duration={_time(b-a)},asetpts=PTS-STARTPTS[{label}]")
            else:
                source_id = slot["input_id"] if external else "original"
                source = inputs_by_id[source_id]
                # The camera file honours the planned source channel (default plan: identity, so slot n reads channel n); a linked-audio gap falls back to camera channel n.
                stream_index, local_channel = _audio_stream_channel(source.get("audio_streams", []), int(slot["channel"]) if (external or slot["input_id"] == "original") else n)
                source_input = input_index.get(source_id, 0)
                source_offset = Fraction(int(slot.get("offset", {}).get("numerator", 0)), int(slot.get("offset", {}).get("denominator", 1))) if external else Fraction(0)
                src_a, src_b = (a + source_offset, b + source_offset) if external else (a, b)   # recording time = clip time + Resolve's offset
                src_a = max(Fraction(0), src_a); src_b = max(src_a, src_b)
                label = f"s{n}p{len(pieces)}"
                graph.append(f"[{source_input}:{stream_index}]pan=mono|c0=c{local_channel},aresample={sample_rate},atrim=start={_time(src_a)}:end={_time(src_b)},asetpts=PTS-STARTPTS,apad=whole_dur={_time(b-a)},atrim=duration={_time(b-a)}[{label}]")
            pieces.append(label)
        if not pieces:
            raise StageError(f"output slot {n} has no audio segments")
        joined = f"aout{n}"
        if len(pieces) == 1:
            graph.append(f"[{pieces[0]}]anull[{joined}]")
        else:
            graph.append("".join(f"[{x}]" for x in pieces) + f"concat=n={len(pieces)}:v=0:a=1[{joined}]")
        audio_labels.append(f"[{joined}]")
    stem = source_path.stem
    run_id = str(spec.get("run_id") or uuid.uuid4().hex[:10])
    final_path = output_root / f"{stem}.mov"
    partial_path = output_root / f".{stem}.{run_id}.partial.mov"   # hidden: the evidence copy kept beside a published proxy must not show in the user's folder
    prepare_output_paths(final_path, partial_path, resume=(mode == "production" and spec.get("resume_requested") is True))
    scale_divisor = int(video_cfg.get('scale_divisor', 4))
    if scale_divisor not in {1,2,4}: raise StageError('scale_divisor must be 1, 2, or 4')
    scaled_w = max(2, (width // scale_divisor // 2) * 2); scaled_h = max(2, (height // scale_divisor // 2) * 2)
    burnin_cfg = spec.get('burn_in', {})
    burnin_enabled = bool(burnin_cfg.get('enabled', True))
    from .burnin_layout import build_overlay
    burnin_source_size = tuple(int(v) for v in (burnin_cfg.get('source_size') or (width, height)))
    try:
        overlay_plan = build_overlay(
            (burnin_cfg.get('layout') if burnin_cfg.get('layout') is not None else burnin_cfg.get('style')) if burnin_enabled else {'items': []},
            width=scaled_w,
            height=scaled_h,
            filename=display_name,
            tc=tc,
            fps=str(rate),
            drop=bool(clip["video"].get("drop_frame")),
            show_name=bool(burnin_cfg.get('filename', True)),
            show_tc=bool(burnin_cfg.get('timecode', True)),
            show_frame=bool(burnin_cfg.get('frame', True)),
            show_rate=bool(burnin_cfg.get('rate', True)),
            show_res=bool(burnin_cfg.get('res', False)),
            custom_text=str(burnin_cfg.get('custom') or ''),
            source_size=burnin_source_size,
            frame_count=frame_count,
            metadata=clip.get('burnin_metadata') or {},
        )
    except (RuntimeError, ValueError) as exc:
        raise StageError(f"burn-in text cannot be rendered safely: {exc}") from exc
    strip_h = overlay_plan.h   # the overlay band: the classic strip, or the box around the style's fields
    lut = spec.get("lut")
    if lut is not None and mode != "production":
        raise StageError("a LUT is only offered for production jobs")
    lut_path = check_spec_lut(lut) if lut is not None else None
    lut_filter = ("," + ffmpeg_filter(lut_path)) if lut_path is not None else ""
    burnin_fd_token = "__PROXYMITY_BURNIN_FD__"
    burnin_input = len(paths)
    source_video = next((x for x in clip.get("streams", []) if x.get("codec_type") == "video"), {})
    source_range = source_video.get("color_range")
    # Colour fix: the output range is always tv, but the INPUT range is left to the decoded frames. Some cameras (Sony MXF) tag the
    # container tv while the frames are full range; forcing in_range=tv left proxies tagged tv with unconverted values (crushed blacks).
    range_filter = ":out_range=tv" if source_range in {"pc", "tv"} else ""
    if burnin_enabled:
        graph.extend([f"[0:v:0]scale={scaled_w}:{scaled_h}{range_filter},setsar=1,setpts=PTS-STARTPTS{lut_filter}[vbase]", f"[{burnin_input}:v:0]format=rgba,setpts=PTS-STARTPTS[burnin]", f"[vbase][burnin]overlay={overlay_plan.x}:{overlay_plan.y}:shortest=1[vout]"])
    else:
        graph.append(f"[0:v:0]scale={scaled_w}:{scaled_h}{range_filter},setsar=1,setpts=PTS-STARTPTS{lut_filter}[vout]")
    argv = ["ffmpeg", "-nostdin", "-n", "-hide_banner", "-v", "warning", "-stats", "-stats_period", "0.5"]
    for index, path in enumerate(paths):
        argv += ["-threads", "2", "-i", path]
    if burnin_enabled:
        argv += ["-f", "rawvideo", "-pixel_format", "rgba", "-video_size", f"{overlay_plan.w}x{overlay_plan.h}", "-framerate", f"{rate.numerator}/{rate.denominator}", "-i", f"pipe:{burnin_fd_token}"]
    if graph:
        argv += ["-filter_complex_threads", "1", "-filter_complex", ";".join(graph)]
    argv += ["-map", "[vout]"]
    for label in audio_labels:
        argv += ["-map", label]
    argv += ["-threads", "2", *video_args(fmt, video_cfg.get("video_bitrate_kbps"), prores_encoder), "-fps_mode", "passthrough", "-frames:v", str(frame_count), "-timecode", tc]
    if source_range in {"tv", "pc"}: argv += ["-color_range", "tv"]
    for field, option in (("color_space", "-colorspace"), ("color_transfer", "-color_trc"), ("color_primaries", "-color_primaries")):
        value = source_video.get(field)
        if value and value not in {"unknown", "unspecified", "reserved"}: argv += [option, str(value)]
    if mode == "lab": argv += ["-metadata", "comment=SYNTHETIC_STRUCTURAL_TARGET_NOT_PRODUCTION_APPROVAL"]
    if audio_labels:
        argv += ["-c:a", "pcm_s16le", "-ar", str(sample_rate)]
    argv += ["-f", "mov", str(partial_path)]
    source_files = list(dict.fromkeys([source_path, *(Path(x).resolve(strict=True) for x in paths[1:]), *([lut_path] if lut_path is not None else []), *(Path(x).resolve(strict=True) for x in overlay_plan.font_paths)]))
    stats = {str(p): identity(p) for p in source_files}
    if clip.get("source_identity") and stats[str(source_path)] != clip["source_identity"]: raise StageError("source changed since preflight")
    for item in spec["inputs"]:
        if item.get("source_identity") and str(Path(item["path"]).resolve()) in stats and stats[str(Path(item["path"]).resolve())] != item["source_identity"]: raise StageError("linked audio changed since preflight")
    fingerprints = {str(p): evidence(p, "sha256", lambda p=p: sha256(p, spec.get("cancel_file")), verify_full=bool(spec.get("verify_full_hash"))) for p in source_files}
    if lut_path is not None and fingerprints[str(lut_path)] != lut.get("sha256"):
        raise StageError("LUT changed since it was selected; refusing")
    fingerprint = canonical_hash({"spec": {k: v for k, v in spec.items() if k not in {"run_id", "resume_requested", "cancel_file", "progress_file"}}, "source_stats": stats, "source_hashes": fingerprints, "ffmpeg": tool_version("ffmpeg"), "ffprobe": tool_version("ffprobe")})
    return {"clip_id": clip["clip_id"], "source": str(source_path), "source_stats": stats, "source_hashes": fingerprints, "fingerprint": fingerprint, "format": fmt, "encoder": encoder_name(fmt, prores_encoder), "prores_encoder": prores_encoder if is_prores(fmt) else None, "lut": ({"id": lut["id"], "name": lut.get("name"), "sha256": lut["sha256"]} if lut is not None else None), "argv": argv, "partial_path": str(partial_path), "final_path": str(final_path), "burnin_enabled": burnin_enabled, "burnin_font_paths": list(overlay_plan.font_paths), "burnin_fd_token": burnin_fd_token, "burnin_size": [overlay_plan.w, strip_h], "burnin_geom": [overlay_plan.x, overlay_plan.y, overlay_plan.w, overlay_plan.h], "output_size": [scaled_w, scaled_h], "source_size": list(burnin_source_size), "show_burnin_filename": bool(burnin_cfg.get('filename', True)), "show_burnin_timecode": bool(burnin_cfg.get('timecode', True)), "show_burnin_frame": bool(burnin_cfg.get('frame', True)), "show_burnin_rate": bool(burnin_cfg.get('rate', True)), "show_burnin_res": bool(burnin_cfg.get('res', False)), "burnin_custom": str(burnin_cfg.get('custom') or ''), "burnin_notes": list(overlay_plan.notes), "frame_count_expected": frame_count, "fps": str(rate), "duration_seconds": float(duration), "timecode": tc, "drop_frame": bool(clip["video"].get("drop_frame")), "original_audio_channels": int(plan["original_embedded_channel_count"]), "slot_expectations": spec.get("qa", {}).get("slot_expectations", []), "lab_label": "SYNTHETIC_STRUCTURAL_TARGET_NOT_PRODUCTION_APPROVAL" if mode == "lab" else None, "mode": mode, "spec": spec}


def atomic_state(path: Path, data: dict[str, Any]) -> None:
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".next")
    with temp.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, sort_keys=True); stream.write("\n"); stream.flush(); os.fsync(stream.fileno())
    os.replace(temp, path)


def append_event(run_dir: Path, event: dict[str, Any]) -> None:
    with (run_dir / "events.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(event, sort_keys=True) + "\n"); stream.flush(); os.fsync(stream.fileno())


def _validate_job_fingerprint(job: dict[str, Any]) -> None:
    current_stats: dict[str, Any] = {}
    current_hashes: dict[str, str] = {}
    for raw_path in job["source_stats"]:
        path = Path(raw_path).resolve(strict=True); stat = path.stat()
        old = job["source_stats"][raw_path]
        current_stats[str(path)] = identity(path) if "device" in old else {"size_bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns, "inode": stat.st_ino}
        if current_stats[str(path)] != old: raise StageError(f"stale job: source identity changed: {path}")
        current_hashes[str(path)] = (evidence(path, "sha256", lambda: sha256(path, job.get("cancel_file")), verify_full=bool(job["spec"].get("verify_full_hash"))) if "device" in old else sha256(path, job.get("cancel_file")))  # noqa: B023 (called in the same iteration)
    if current_stats != job["source_stats"] or current_hashes != job["source_hashes"]:
        raise StageError(f"stale job: source stat/hash changed for {job['clip_id']}")
    expected = canonical_hash({"spec": {k: v for k, v in job["spec"].items() if k not in {"run_id", "resume_requested", "cancel_file", "progress_file"}}, "source_stats": current_stats, "source_hashes": current_hashes, "ffmpeg": tool_version("ffmpeg"), "ffprobe": tool_version("ffprobe")})
    if expected != job["fingerprint"]:
        raise StageError(f"stale job: config/audio plan/tool fingerprint changed for {job['clip_id']}")


def publish_no_replace(partial: Path, final: Path) -> str:
    """Publish the finished file without ever replacing one. Returns 'link' (hard link: the partial stays as evidence) or 'rename' (a drive
    without hard links, exFAT/FAT, which every proxy used to be lost on at the last step (Errno 45): the partial is moved into place, on the
    same drive and never over an existing file). One publisher for proxies, reels and the self-test: osdeps.publish_exclusive."""
    if final.exists():
        raise StageError(f"final output exists; refusing to overwrite: {final}")
    try:
        return osdeps.publish_exclusive(partial, final, move_fallback=True)
    except FileExistsError as exc:
        raise StageError(f"final output appeared during publication; preserved: {final}") from exc
    except OSError as exc:
        raise StageError(f"atomic create-only publication failed: {exc}") from exc


def _same_content(a: dict, b: dict) -> bool:
    """Published file == the proof taken of the partial. Size and SHA-256 decide: a moved file may get a new inode on exFAT."""
    return a.get("size") == b.get("size") and a.get("sha256") == b.get("sha256")


def _artifact_proof(path: Path, cancel_file: str | None) -> dict[str, Any]:
    before = path.stat()
    digest = sha256(path, cancel_file)
    after = path.stat()
    fields = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)
    if fields(before) != fields(after):
        raise StageError("partial changed while computing publication proof")
    return {"device": after.st_dev, "inode": after.st_ino, "size": after.st_size, "mtime_ns": after.st_mtime_ns, "sha256": digest}


def run_job(job: dict[str, Any], run_dir: Path, *, resume: bool = False) -> dict[str, Any]:
    # Persistent lock file is never removed: unlinking a lock file permits split locks.
    run_dir.mkdir(parents=True, exist_ok=True)
    lock_path = run_dir / ".proxymity.lock"
    with lock_path.open("a") as lock:
        if not osdeps.try_lock(lock):
            raise StageError("run is already locked by another worker")
        return _run_job_locked(job, run_dir, resume=resume)


def _run_job_locked(job: dict[str, Any], run_dir: Path, *, resume: bool = False) -> dict[str, Any]:
    _validate_job_fingerprint(job)
    run_dir.mkdir(parents=True, exist_ok=True)
    manifest = run_dir / "manifest.json"
    history: list = []
    old = json.loads(manifest.read_text()) if manifest.exists() else None
    if old:
        prior = old.get("jobs", {}).get(job["clip_id"])
        if prior and not resume:
            raise StageError(f"job already exists in manifest; use resume after fingerprint checks: {job['clip_id']}")
        if prior and prior.get("fingerprint") != job["fingerprint"]:
            raise StageError(f"resume refused: changed input/config fingerprint for {job['clip_id']}; prior output preserved")
        if prior and prior.get("state") == "published" and "publication_proof" not in prior:
            # Legacy published records have no inode proof; retain their original
            # hash and PASS decision, and independently check the final itself.
            final = Path(prior["final_path"])
            saved_hash = prior.get("output_sha256")
            if (not isinstance(saved_hash, str) or len(saved_hash) != 64
                    or any(c not in "0123456789abcdef" for c in saved_hash)
                    or prior.get("qa", {}).get("status") != "PASS" or not final.is_file()):
                raise StageError("resume refused: invalid legacy publication evidence")
            before = _artifact_proof(final, job.get("cancel_file"))
            if before["sha256"] != saved_hash:
                raise StageError("resume refused: legacy output hash differs")
            from .qa import verify_job, verify_production_job
            final_job = dict(job, partial_path=str(final))
            qa = verify_job(final_job) if job.get("mode", "lab") == "lab" else verify_production_job(final_job)
            if qa.get("status") != "PASS":
                raise StageError("resume refused: legacy output failed independent QA")
            _validate_job_fingerprint(job)
            if _artifact_proof(final, job.get("cancel_file")) != before:
                raise StageError("resume refused: legacy output changed during QA")
            return prior
        if prior and prior.get("state") in {"published", "qa_passed"} and prior.get("publication_proof"):
            partial, final = Path(prior["partial_path"]), Path(prior["final_path"])
            if final.is_file() and not partial.exists():
                # A no-hardlink publish moved the verified partial to the final name.
                proof = prior["publication_proof"]
                before = _artifact_proof(final, job.get("cancel_file"))
                if prior.get("qa", {}).get("status") != "PASS" or not _same_content(before, proof):
                    raise StageError("resume refused: moved final differs from saved publication proof")
                from .qa import verify_job, verify_production_job
                final_job = dict(job, partial_path=str(final))
                qa = verify_job(final_job) if job.get("mode", "lab") == "lab" else verify_production_job(final_job)
                if qa.get("status") != "PASS":
                    raise StageError("resume refused: moved final failed independent QA")
                _validate_job_fingerprint(job)
                if _artifact_proof(final, job.get("cancel_file")) != before:
                    raise StageError("resume refused: moved final changed during QA")
                if prior.get("state") != "published":
                    prior.update({"state": "published", "qa": qa, "output_sha256": before["sha256"], "size_bytes": before["size"], "events": [*prior.get("events", []), "published"]})
                    atomic_state(manifest, old)
                return prior
        if prior and prior.get("state") == "published":
            # Reuse follows the same proof and independent QA path as crash recovery.
            prior = dict(prior, state="qa_passed")
            old["jobs"][job["clip_id"]] = prior
        if prior and prior.get("state") in {"planned", "encoding", "interrupted", "qa", "qa_passed"}:
            partial = Path(prior["partial_path"]); final = Path(prior["final_path"])
            proof = prior.get("publication_proof")
            if final.exists():
                # Only a previously saved QA-passing partial can own a final.
                if not proof or not partial.exists():
                    raise StageError(f"resume refused: final exists without saved publication proof: {final}")
                if _artifact_proof(partial, job.get("cancel_file")) != proof or _artifact_proof(final, job.get("cancel_file")) != proof:
                    raise StageError(f"resume refused: final identity or content differs from saved partial: {final}")
            if partial.exists() and prior.get("state") == "qa_passed" and proof:
                from .qa import verify_job, verify_production_job
                prior_job = dict(job, partial_path=str(partial))
                proof_before_qa = _artifact_proof(partial, job.get("cancel_file"))
                try:
                    qa = verify_job(prior_job) if job.get("mode", "lab") == "lab" else verify_production_job(prior_job)
                except StageError as exc:
                    qa = {"status": "UNVERIFIED", "error": str(exc)}
                if qa.get("status") == "PASS":
                    _validate_job_fingerprint(job)
                    fresh_proof = _artifact_proof(partial, job.get("cancel_file"))
                    if fresh_proof != proof_before_qa:
                        raise StageError("partial changed during QA")
                    if final.exists():
                        if fresh_proof != proof or _artifact_proof(final, job.get("cancel_file")) != proof:
                            raise StageError("resume refused: recovered output changed during QA")
                    else:
                        prior.update({"state": "qa_passed", "qa": qa, "publication_proof": fresh_proof, "events": [*prior.get("events", []), "qa_passed"]})
                        atomic_state(manifest, old)
                        publish_no_replace(partial, final)
                        if not _same_content(_artifact_proof(final, job.get("cancel_file")), fresh_proof):
                            raise StageError("published output changed during publication")
                    prior.update({"state": "published", "qa": qa, "publication_proof": fresh_proof, "output_sha256": fresh_proof["sha256"], "size_bytes": fresh_proof["size"], "actual_total_bitrate_bps": qa.get("actual_total_bitrate_bps"), "actual_video_bitrate_bps": qa.get("actual_video_bitrate_bps"), "events": [*prior.get("events", []), "published"]})
                    atomic_state(manifest, old); append_event(run_dir, {"clip_id": job["clip_id"], "state": "published_on_resume", "time_ns": time.time_ns(), "output_sha256": prior["output_sha256"]})
                    return prior
                if final.exists():
                    raise StageError("resume refused: existing final failed independent QA")
            attempt = uuid.uuid4().hex
            retained = None
            if partial.exists():
                retained_dir = run_dir / "interrupted-partials"
                retained_dir.mkdir(exist_ok=True)
                retained = retained_dir / (partial.name + "." + attempt)
                try:
                    os.rename(partial, retained)
                except OSError as exc:
                    if exc.errno != errno.EXDEV:
                        raise StageError(f"Could not preserve interrupted partial in run folder: {exc}") from exc
                    # Cross-volume: keep the source too; never delete a user's file.
                    try:
                        with partial.open('rb') as source, retained.open('xb') as dest:
                            shutil.copyfileobj(source, dest)
                            dest.flush()
                            os.fsync(dest.fileno())
                        if sha256(partial) != sha256(retained):
                            raise StageError("Interrupted partial changed while being preserved")
                    except OSError as copy_exc:
                        raise StageError(f"Could not preserve interrupted partial in run folder: {copy_exc}") from copy_exc
            new_partial = partial.with_name(partial.stem + ".attempt-" + attempt + partial.suffix)
            job = dict(job, partial_path=str(new_partial), argv=[*job["argv"][:-1], str(new_partial)], attempt_id=attempt)
            history = [*prior.get("attempt_history", []), {k: v for k, v in prior.items() if k != "attempt_history"}]
            append_event(run_dir, {"clip_id": job["clip_id"], "state": "retry_interrupted", "time_ns": time.time_ns(), "retained_partial": str(retained) if retained else None, "new_partial": str(new_partial)})
        if prior and prior.get("state") in {"failed", "qa_failed"}:
            raise StageError(f"resume stopped at prior {prior.get('state')} state; preserved artifacts require a new run directory")
    jobs = old.get("jobs", {}) if old else {}
    started = time.monotonic(); before_cpu = osdeps.children_cpu_seconds()
    record = {k: job[k] for k in ("clip_id", "fingerprint", "partial_path", "final_path", "source_stats", "source_hashes", "lab_label", "mode", "format", "encoder") if k in job}
    record.update({"state": "planned", "events": ["planned"]})
    if job.get("attempt_id"):
        record.update({"attempt_id": job["attempt_id"], "attempt_history": history})
    jobs[job["clip_id"]] = record
    state = dict(old or {}, schema_version=1, run_dir=str(run_dir.resolve()), jobs=jobs, tool_versions={"ffmpeg": tool_version("ffmpeg"), "ffprobe": tool_version("ffprobe")})
    atomic_state(manifest, state); append_event(run_dir, {"clip_id": job["clip_id"], "state": "planned", "time_ns": time.time_ns(), "fingerprint": job["fingerprint"]})
    for note in job.get("burnin_notes", []):
        if note.startswith("Missing clip metadata:"):
            print(f"{job['clip_id']}: {note}", flush=True)
    record["state"] = "encoding"; record["events"].append("encoding"); atomic_state(manifest, state)
    append_event(run_dir, {"clip_id": job["clip_id"], "state": "encoding", "time_ns": time.time_ns(), "fingerprint": job["fingerprint"]})
    log_path = run_dir / (f"{job['clip_id']}.{job['attempt_id']}.ffmpeg.log" if job.get("attempt_id") else f"{job['clip_id']}.ffmpeg.log")
    clip = job["spec"]["clip"]
    from .burnin_layout import build_overlay
    render_overlay = build_overlay(
        (job["spec"].get("burn_in", {}).get("layout") if job["spec"].get("burn_in", {}).get("layout") is not None else job["spec"].get("burn_in", {}).get("style")) if job.get("burnin_enabled", True) else {"items": []},
        width=job["output_size"][0],
        height=job["output_size"][1],
        filename=clip.get("display_name") or Path(clip["path"]).name,
        tc=job["timecode"],
        fps=job["fps"],
        drop=job.get("drop_frame", False),
        show_name=job.get('show_burnin_filename', True),
        show_tc=job.get('show_burnin_timecode', True),
        show_frame=job.get('show_burnin_frame', True),
        show_rate=job.get('show_burnin_rate', True),
        show_res=job.get('show_burnin_res', False),
        custom_text=str(job.get('burnin_custom') or ''),
        source_size=tuple(job["source_size"]),
        frame_count=job["frame_count_expected"],
        metadata=clip.get("burnin_metadata") or {},
    )
    if sorted(render_overlay.font_paths) != sorted(job.get("burnin_font_paths", render_overlay.font_paths)):
        raise StageError("burn-in fonts changed since the job was planned")
    renderer = render_overlay.frame
    tune = _pace.tuning()   # flat out on mains power, gentle on battery (the plan and its fingerprint are untouched)
    from . import hwdecode as _hw
    hw = _hw.plan(job)      # decode on the Mac's media engine when it has been PROVEN identical to the CPU decoder for this footage
    planned = _hw.apply(job["argv"], hw)
    if hw.get("use") and planned == job["argv"]:
        hw = {"use": False, "mode": "software", "why": "command shape not recognised"}
    record["decode"] = {"mode": hw["mode"], "why": hw["why"]}
    command = [*osdeps.nice_prefix(tune["nice"]), *_pace.apply_threads(planned, tune["threads"])]
    governor = _pace.Governor(job.get("cancel_file"), mode="encode")
    overlay = osdeps.OverlayPipe() if job.get("burnin_enabled", True) else None
    if overlay is not None:
        command = overlay.argv(command, job["burnin_fd_token"])
    producer_errors: list[BaseException] = []

    def produce_frames() -> None:
        try:
            for frame_index in range(job["frame_count_expected"]):
                payload = memoryview(renderer(frame_index))
                while payload:
                    written = overlay.write(payload)
                    if written <= 0:
                        raise BrokenPipeError("burn-in pipe closed before all frames were delivered")
                    payload = payload[written:]
        except BaseException as exc:
            producer_errors.append(exc)
        finally:
            overlay.close_writer()

    proc = None
    producer = None
    try:
        with log_path.open("x", encoding="utf-8") as log:
            proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **(overlay.popen_kwargs() if overlay else {}),
                                    **osdeps.launch_kwargs(nice=tune["nice"]))
            if overlay:
                overlay.started(proc)
            import threading, codecs
            def drain_log():
                # Drain continuously even after the retained UTF-8 log reaches its cap.
                decoder = codecs.getincrementaldecoder('utf-8')('replace')
                written = 0; cap = 2 * 1024 * 1024; truncated = False
                while True:
                    block = proc.stdout.read1(8192)
                    if not block: break
                    text = decoder.decode(block)
                    remaining = max(0, cap - written)
                    if remaining:
                        chunk = text[:remaining]; log.write(chunk); log.flush(); written += len(chunk)
                    if len(text) > remaining and not truncated:
                        log.write("\n[Further ffmpeg log output omitted; bounded log.]\n"); log.flush(); truncated = True
                tail = decoder.decode(b'', final=True)
                if tail and written < cap: log.write(tail[:cap-written]); log.flush()
                proc.stdout.close()
            log_reader = threading.Thread(target=drain_log, name=f"log-{job['clip_id']}", daemon=True)
            log_reader.start()
            if overlay:
                producer = threading.Thread(target=produce_frames, name=f"burnin-{job['clip_id']}", daemon=True)
                producer.start()
            try:
                cancel_file = job.get("cancel_file")
                while True:
                    try:
                        return_code = proc.wait(timeout=0.5)
                        break
                    except subprocess.TimeoutExpired:
                        if cancel_file and Path(cancel_file).exists():
                            _pace.terminate(proc)
                            try: proc.wait(timeout=5)
                            except subprocess.TimeoutExpired: proc.kill(); proc.wait()
                            raise KeyboardInterrupt("cancel requested")
                        governor.apply(proc)   # stands the encode still (and carries on) as Pause / a busy Resolve / low battery ask
                        progress_file = job.get("progress_file")
                        if progress_file:
                            try:
                                import re
                                with log_path.open("rb") as stream:
                                    stream.seek(max(0, stream.seek(0, os.SEEK_END) - 4096))
                                    tail = stream.read().decode(errors="replace")
                                matches = re.findall(r"frame=\s*(\d+)", tail)
                                progress = json.loads(Path(progress_file).read_text())
                                base = int(progress.get("frame_base", 0))   # Resolve-decoded clips: the decode already filled the first half
                                progress["frame"] = int(matches[-1]) + base if matches else progress.get("frame", base)
                                progress["paused"] = governor.reason
                                progress["paused_s"] = int(governor.paused_total())
                                progress["power"] = tune["power"]
                                from .ui_settings import atomic_write_text
                                atomic_write_text(Path(progress_file), json.dumps(progress, ensure_ascii=False))
                            except (OSError, ValueError, json.JSONDecodeError):
                                pass
            except BaseException:
                _pace.terminate(proc)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill(); proc.wait()
                log_reader.join(timeout=5)
                raise
            log_reader.join(timeout=5)
            if log_reader.is_alive(): raise StageError("ffmpeg log reader did not stop")
            if producer:
                producer.join(timeout=10)
            if producer and producer.is_alive():
                _pace.terminate(proc)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill(); proc.wait()
                producer.join(timeout=5)
                raise StageError("burn-in producer did not stop after ffmpeg exit")
        if return_code:
            raise StageError(f"ffmpeg failed ({return_code}); partial and log preserved: {log_path}")
        if producer_errors:
            raise StageError(f"burn-in producer failed: {producer_errors[0]}; partial and log preserved: {log_path}")
        record["state"] = "qa"; record["events"].append("qa"); atomic_state(manifest, state)
        append_event(run_dir, {"clip_id": job["clip_id"], "state": "qa", "time_ns": time.time_ns()})
        from .qa import verify_job, verify_production_job
        proof_before_qa = _artifact_proof(Path(job["partial_path"]), job.get("cancel_file"))
        qa_job = job if job.get("run_dir") else dict(job, run_dir=str(run_dir))
        qa = verify_job(qa_job) if job.get("mode", "lab") == "lab" else verify_production_job(qa_job)
        record["qa"] = qa
        if qa.get("burn_in_note"):
            record["burn_in_note"] = qa["burn_in_note"]
        if qa.get("status") == "CANCELLED":
            raise KeyboardInterrupt("cancelled during QA")
        if qa.get("status") != "PASS":
            record["state"] = "qa_failed"; record["events"].append("qa_failed")
            state["jobs"] = jobs; atomic_state(manifest, state)
            append_event(run_dir, {"clip_id": job["clip_id"], "state": "qa_failed", "time_ns": time.time_ns(), "errors": qa.get("errors", [])})
            msgs = (qa.get("user_errors") or qa.get("errors") or [])[:3]
            detail = " ".join(msgs) if msgs else f"QA failed for {job['clip_id']}"
            raise StageError(f"{detail} (partial retained)")
        record["state"] = "qa_passed"; record["events"].append("qa_passed"); state["jobs"] = jobs; atomic_state(manifest, state)
        append_event(run_dir, {"clip_id": job["clip_id"], "state": "qa_passed", "time_ns": time.time_ns()})
        # Recheck every protected input immediately before publication.
        _validate_job_fingerprint(job)
        partial = Path(job["partial_path"]); final = Path(job["final_path"])
        record["publication_proof"] = _artifact_proof(partial, job.get("cancel_file"))
        if record["publication_proof"] != proof_before_qa:
            raise StageError("partial changed during QA")
        atomic_state(manifest, state)
        publish_no_replace(partial, final)
        if not _same_content(_artifact_proof(final, job.get("cancel_file")), record["publication_proof"]):
            raise StageError("published output changed during publication")
        record.update({"state": "published", "events": [*record["events"], "published"], "output_sha256": sha256(final, job.get("cancel_file")), "size_bytes": final.stat().st_size, "actual_total_bitrate_bps": int(final.stat().st_size * 8 / job["duration_seconds"]), "actual_video_bitrate_bps": qa.get("actual_video_bitrate_bps"), "wall_seconds": round(time.monotonic() - started, 3), "cpu_seconds": round(osdeps.children_cpu_seconds() - before_cpu, 3), "disk_bytes": "unknown"})
        state["jobs"] = jobs; atomic_state(manifest, state)
        append_event(run_dir, {"clip_id": job["clip_id"], "state": "published", "time_ns": time.time_ns(), "output_sha256": record["output_sha256"]})
        return record
    except BaseException as exc:
        if proc is not None and proc.poll() is None:
            _pace.terminate(proc)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill(); proc.wait()
        if overlay:
            overlay.close_all()
        if producer is not None and producer.is_alive():
            producer.join(timeout=5)
            if producer.is_alive():
                exc = StageError(f"burn-in producer thread did not stop after ffmpeg termination: {exc}")
        if record.get("state") not in {"qa_failed", "qa_passed", "published"}:
            terminal = "interrupted" if isinstance(exc, KeyboardInterrupt) else "failed"
            record["state"] = terminal; record["failure"] = str(exc); record["events"].append(terminal)
            state["jobs"] = jobs; atomic_state(manifest, state)
            append_event(run_dir, {"clip_id": job["clip_id"], "state": terminal, "time_ns": time.time_ns(), "reason": str(exc)})
        raise
