from __future__ import annotations

from fractions import Fraction
from typing import Any

from .common import StageError, canonical_hash, fraction_seconds


def _maps(snapshot: Any, label: str, max_slot: int | None = None) -> dict[int, dict[str, Any]]:
    if snapshot is None:
        return {}
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("slots", []), list):
        raise StageError(f"{label} mapping snapshot must contain a slots list")
    result: dict[int, dict[str, Any]] = {}
    for row in snapshot.get("slots", []):
        slot = row.get("output_slot")
        if not isinstance(slot, int) or slot < 1 or slot in result:
            raise StageError(f"{label} has invalid or duplicate output slot {slot!r}")
        if max_slot is not None and slot > max_slot:
            raise StageError(f"{label} output slot {slot} exceeds original channel count {max_slot}")
        if not isinstance(row.get("input_id"), str) or not isinstance(row.get("channel"), int) or row["channel"] < 1:
            raise StageError(f"{label} slot {slot}: input_id and 1-based channel are required")
        linked_index = row.get("linked_input_index")
        if linked_index is not None and (not isinstance(linked_index, int) or linked_index < 1):
            raise StageError(f"{label} slot {slot}: linked_input_index must be a positive integer")
        result[slot] = {"input_id": row["input_id"], "channel": row["channel"], "linked_input_index": linked_index, "explicit": True}
    return result


def _duration(item: dict[str, Any]) -> Fraction:
    dur = item.get("duration_seconds")
    if dur is None:
        dur = item.get("video", {}).get("duration_seconds")
    if dur is None:
        raise StageError(f"{item.get('input_id', item.get('clip_id'))}: duration is required for coverage planning")
    return Fraction(str(dur))


def plan_audio(clip: dict[str, Any], inputs: list[dict[str, Any]], effective_context: str | None = None,
               known_profile: dict[str, Any] | None = None) -> dict[str, Any]:
    count = clip.get("original_embedded_audio_channel_count")
    if not isinstance(count, int) or count < 0:
        raise StageError(f"{clip.get('clip_id')}: original file has no verified embedded audio channel count")
    input_by_id = {x["input_id"]: x for x in inputs}
    if len(input_by_id) != len(inputs):
        raise StageError("input_id values must be unique")
    snapshots = clip.get("mapping_snapshots", {})
    pool = _maps(snapshots.get("source_media_pool"), "source media-pool", count)
    timeline = _maps(snapshots.get("selected_timeline_override"), "selected timeline", count)
    snapshot_conflicts = [slot for slot in sorted(set(pool) & set(timeline)) if pool[slot] != timeline[slot]]
    if effective_context not in (None, "source_media_pool", "selected_timeline_override"):
        raise StageError("effective_context must be source_media_pool or selected_timeline_override")
    variant_choice_explicit = effective_context is not None
    if effective_context is None:
        effective_context = "source_media_pool" if pool else "selected_timeline_override"
    effective = pool if effective_context == "source_media_pool" else timeline
    profile_maps: dict[int, dict[str, Any]] = {}
    profile_roles: dict[str, str] = {}
    profile_slot_roles: dict[int, str] = {}
    profile_error = None
    if known_profile is not None:
        profile_roles = known_profile.get("verified_roles", {})
        if not isinstance(profile_roles, dict) or not profile_roles or known_profile.get("preview_approved") is not True:
            profile_error = "automap profile requires verified input roles and an approved routing preview"
        else:
            try:
                profile_maps = _maps({"slots": known_profile.get("slots", [])}, "known profile")
                profile_slot_roles = {row["output_slot"]: row.get("role") for row in known_profile.get("slots", [])}
                for output_slot, candidate in profile_maps.items():
                    declared_role = profile_slot_roles.get(output_slot)
                    if not declared_role or profile_roles.get(candidate["input_id"]) != declared_role:
                        profile_error = f"known profile slot {output_slot} lacks a matching verified input role"
                        break
            except StageError as exc:
                profile_error = str(exc)
    # A timeline snapshot is not merged into the pool snapshot; conflicts stay explicit.
    out: list[dict[str, Any]] = []
    blockers: list[str] = []
    base_duration = _duration(clip)
    if count == 0 and (pool or timeline or known_profile is not None):
        blockers.append("zero-channel original cannot have an audio mapping or automap profile")
    for slot in range(1, count + 1):
        mapping = effective.get(slot)
        if mapping is None and slot in profile_maps and profile_error is None:
            candidate = profile_maps[slot]
            input_id = candidate["input_id"]
            declared_role = profile_slot_roles.get(slot)
            if declared_role and profile_roles.get(input_id) == declared_role:
                mapping = {**candidate, "explicit": False, "profile": True}
        if mapping is None:
            mapping = {"input_id": "original", "channel": slot, "explicit": False}
        input_id = mapping["input_id"]
        if input_id in {"mute", "silence"} and mapping["explicit"]:
            out.append({"output_slot": slot, "input_id": "silence", "channel": 1, "mapping_kind": "explicit_mute", "offset": {"unit": "rational_seconds", "numerator": 0, "denominator": 1}, "coverage_seconds": {"start": 0.0, "end": float(base_duration), "total": float(base_duration)}, "fallback_gaps": [], "fallback": None})
            continue
        source = input_by_id.get(input_id)
        if source is None:
            blockers.append(f"slot {slot}: mapped input {input_id!r} is unavailable")
            out.append({"output_slot": slot, "input_id": input_id, "channel": mapping["channel"], "mapping_kind": "explicit_user_remap" if mapping["explicit"] else "known_profile_automap" if mapping.get("profile") else "identity_fallback", "status": "blocked"})
            continue
        if not isinstance(source.get("path"), str) or not source.get("path"):
            blockers.append(f"slot {slot}: mapped input {input_id!r} has no verified path")
        channel_count = source.get("channel_count")
        if not isinstance(channel_count, int) or mapping["channel"] > channel_count:
            blockers.append(f"slot {slot}: channel {mapping['channel']} is unavailable on {input_id}")
        offset = source.get("offset")
        if input_id == "original" and offset is None:
            offset = {"unit": "rational_seconds", "numerator": 0, "denominator": 1}
        if offset is None:
            blockers.append(f"{input_id}: external sync offset is missing or unverified")
            offset = {"unit": "rational_seconds", "numerator": 0, "denominator": 1}
        try:
            offset_num, offset_den = fraction_seconds(offset, where=f"{input_id} offset")
        except StageError as exc:
            blockers.append(str(exc))
            offset_num, offset_den = 0, 1
        if offset.get("unit") == "samples":
            source_sample_rate = source.get("sample_rate")
            if not isinstance(source_sample_rate, int) or source_sample_rate <= 0:
                blockers.append(f"{input_id}: sample-based offset requires a sample rate verified from the input file")
            elif source_sample_rate != offset.get("sample_rate"):
                blockers.append(f"{input_id}: offset sample rate {offset.get('sample_rate')} does not match probed input rate {source_sample_rate}")
        # Resolve linked_audio.offset: the recording is read at CLIP TIME + OFFSET (checked on four real clips by correlating the camera
        # sound with the recorder files: a positive offset means the recorder started before the clip). So the recording's own time zero
        # falls at clip time -offset.
        source_start = -Fraction(offset_num, offset_den)
        source_duration = _duration(source)
        covered_start = max(Fraction(0), source_start)
        covered_end = min(base_duration, source_start + source_duration)
        covered_start = min(base_duration, covered_start)
        covered_end = max(covered_start, covered_end)
        gaps = []
        if covered_start > 0:
            gaps.append({"start_seconds": float(Fraction(0)), "end_seconds": float(covered_start), "fallback": "camera_audio"})
        if covered_end < base_duration:
            gaps.append({"start_seconds": float(covered_end), "end_seconds": float(base_duration), "fallback": "camera_audio"})
        out.append({
            "output_slot": slot,
            "input_id": input_id,
            "linked_input_index": mapping.get("linked_input_index", source.get("linked_input_index")),
            "path": source.get("path"),
            "channel": mapping["channel"],
            "mapping_kind": "explicit_user_remap" if mapping["explicit"] else "known_profile_automap" if mapping.get("profile") else "identity_fallback",
            "offset": {"unit": offset.get("unit"), "numerator": offset_num, "denominator": offset_den},
            "offset_semantics": "Resolve linked_audio.offset: the input is read at clip time + offset. Positive: the recording began before the clip, its first offset seconds are skipped. Negative: it begins after the clip start and a leading camera-audio fallback covers the gap. Verified on real recorder files.",
            "source_start_seconds": float(max(Fraction(0), -source_start)),
            "coverage_seconds": {"start": float(covered_start), "end": float(covered_end), "total": float(max(Fraction(0), covered_end - covered_start))},
            "fallback_gaps": gaps,
            "fallback": "camera_audio" if gaps else None,
        })
    if snapshot_conflicts and not variant_choice_explicit:
        blockers.append(f"source media-pool and selected timeline snapshots conflict at output slots {snapshot_conflicts}; choose an explicit context/variant")
    if profile_error:
        blockers.append(profile_error)
    plan = {
        "schema_version": 1,
        "clip_id": clip.get("clip_id"),
        "original_embedded_channel_count": count,
        "external_linked_input_count": len([i for i in inputs if i.get("input_id") != "original"]),
        "snapshot_status": {"source_media_pool_present": bool(pool), "selected_timeline_override_present": bool(timeline), "conflicting_slots": snapshot_conflicts, "effective_context": effective_context, "variant_choice_explicit": variant_choice_explicit and bool(snapshot_conflicts)},
        "mapping_snapshots": snapshots,
        "slots": out,
        "audio_notes": list(clip.get("audio_notes") or []),
        "blockers": blockers,
        "status": "blocked" if blockers else "planned",
    }
    plan["plan_hash"] = canonical_hash(plan)
    return plan
