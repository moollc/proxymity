from __future__ import annotations

from typing import Any

from .common import StageError, canonical_hash


def build_dry_run_job(clip: dict[str, Any], audio_plan: dict[str, Any], config: dict[str, Any], run_id: str = "PREVIEW") -> dict[str, Any]:
    blockers = list(audio_plan.get("blockers", []))
    if config.get("execution_enabled") is not False:
        blockers.append("stage-one dry-run requires execution_enabled:false")
    video = config.get("video", {})
    fps = clip.get("video", {}).get("stored_fps")
    matching = None
    if fps:
        value = f"{fps['numerator']}/{fps['denominator']}"
        for tier in video.get("fps", {}).get("buckets", []):
            if value in tier.get("exact_rationals", []):
                matching = tier
                break
    if not matching:
        blockers.append(f"stored FPS {fps} has no explicitly configured bucket")
    elif matching.get("bitrate_status") != "CONFIRMED":
        blockers.append(f"{matching.get('name')} video bitrate remains unconfirmed ({matching.get('video_bitrate')} kbps draft)")
    audio = config.get("audio", {})
    if not audio.get("encoding") or not audio.get("channel_layout"):
        blockers.append("audio encoding and channel grouping are unresolved")
    if audio.get("unverified_sync_action") != "block_encode":
        blockers.append("draft config does not safely block unverified sync")
    if any(slot.get("fallback_gaps") for slot in audio_plan.get("slots", [])):
        blockers.append("partial coverage needs a tested audio filter implementation; no encoder is implemented")
    return {
        "schema_version": 1,
        "stage": "configuration_parameterized_dry_run_only",
        "clip_id": clip.get("clip_id"),
        "run_id": run_id,
        "input_path": clip.get("path"),
        "fps": fps,
        "audio_notes": list(audio_plan.get("audio_notes") or []),
        "audio_slot_preview": [{k: slot.get(k) for k in ("output_slot", "path", "channel", "offset", "coverage_seconds", "fallback_gaps", "mapping_kind")} for slot in audio_plan.get("slots", [])],
        "requested_video_profile": {"container": video.get("container"), "codec": video.get("codec"), "profile": video.get("profile"), "gop": video.get("gop"), "b_frames": video.get("b_frames"), "scale": video.get("scale"), "fps_bucket": matching.get("name") if matching else None, "draft_video_bitrate_kbps": matching.get("video_bitrate") if matching else None, "bitrate_status": matching.get("bitrate_status") if matching else "unsupported"},
        "argv": None,
        "argv_status": "not_built_stage_one_no_audio_grouping_or_mapping_encoder",
        "blockers": blockers,
        "encode_available": False,
        "plan_fingerprint": canonical_hash({"clip": clip, "audio_plan_hash": audio_plan.get("plan_hash"), "video": video, "audio": audio}),
    }


def refuse_unimplemented(stage: str) -> None:
    raise StageError(f"{stage} is not implemented in stage one; no files or Resolve state were changed")
