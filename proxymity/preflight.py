from __future__ import annotations

import platform
from fractions import Fraction
from pathlib import Path
from typing import Any

from .common import StageError, ffprobe, rational, tool_version, identity, evidence, run_json


def _stream_counts(probe: dict[str, Any]) -> tuple[int, list[dict[str, Any]]]:
    audios = []
    for stream in probe.get("streams", []):
        if stream.get("codec_type") == "audio":
            audios.append({
                "stream_index": stream.get("index"),
                "channels": stream.get("channels"),
                "channel_layout": stream.get("channel_layout"),
                "sample_rate": int(stream["sample_rate"]) if str(stream.get("sample_rate", "")).isdigit() else None,
                "codec_name": stream.get("codec_name"),
            })
    return sum(int(s.get("channels") or 0) for s in audios), audios


def _mxf_edit_unit_count(fmt: dict[str, Any], video: dict[str, Any]) -> dict[str, Any] | None:
    """Trust an MXF duration only when its progressive edit unit is one frame.

    Like MOV sample-table counts this is header evidence, not a guarantee that
    a damaged file contains every declared frame; output decode QA remains required.
    """
    if "mxf" not in str(fmt.get("format_name", "")).split(",") or video.get("field_order") != "progressive":
        return None
    ticks = video.get("duration_ts")
    if isinstance(ticks, bool) or not (isinstance(ticks, int) or isinstance(ticks, str) and ticks.isascii() and ticks.isdigit()):
        return None
    try:
        count = int(ticks)
        avg = Fraction(video["avg_frame_rate"])
        nominal = Fraction(video["r_frame_rate"])
        clock = Fraction(video["time_base"])
        if count <= 0 or avg <= 0 or nominal != avg or clock <= 0 or clock * avg != 1:
            return None
    except (KeyError, TypeError, ValueError, ZeroDivisionError, OverflowError):
        return None
    return {"method": "mxf_edit_unit_header", "count": count, "duration_ts": count,
            "avg_frame_rate": str(avg), "r_frame_rate": str(nominal),
            "time_base": str(clock), "field_order": "progressive",
            "trust": "declared_header_count_output_decode_qa_required", "schema_version": 1}


def inventory_one(item: dict[str, Any], *, cancel_file: str | None = None, progress_file: str | None = None, progress_context: dict[str,Any] | None = None) -> dict[str, Any]:
    path = Path(item["path"]).expanduser().resolve(strict=True)
    initial_identity = identity(path)
    stat = path.stat()
    probe = evidence(path, "probe", lambda: ffprobe(path, cancel_file))
    streams = probe.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    embedded_channels, audio_evidence = _stream_counts(probe)
    fps_text = None
    if video:
        fps_text = video.get("avg_frame_rate") or video.get("r_frame_rate")
    fps = rational(fps_text)
    fmt = probe.get("format", {})
    tags: dict[str, Any] = {}
    for source in (fmt.get("tags", {}), *(s.get("tags", {}) for s in streams)):
        for k, v in source.items():
            if k.lower() in {"timecode", "time_code", "dropframe"}:
                tags[k.lower()] = v
    tc = tags.get("timecode") or tags.get("time_code")
    tc_generated = False
    if not tc and video:   # no timecode in the file: count from 00:00:00:00, as Resolve does for such a clip
        from .common import GENERATED_TC
        tc, tc_generated = GENERATED_TC, True
    duration = fmt.get("duration")
    try:
        duration_seconds = float(duration) if duration is not None else None
    except (TypeError, ValueError):
        duration_seconds = None
    external_evidence = []
    for external in item.get("external_audio", []):
        ext_evidence = dict(external)
        if external.get("path"):
            ext_path = Path(external["path"]).expanduser().resolve(strict=True)
            ext_stat = ext_path.stat()
            ext_probe = evidence(ext_path, "probe", lambda: ffprobe(ext_path, cancel_file))  # noqa: B023 (called in the same iteration)
            ext_channels, ext_streams = _stream_counts(ext_probe)
            try:
                ext_duration = float(ext_probe.get("format", {}).get("duration"))
            except (TypeError, ValueError):
                ext_duration = None
            ext_evidence.update({
                "path": str(ext_path),
                "stat": {"size_bytes": ext_stat.st_size, "mtime_ns": ext_stat.st_mtime_ns, "inode": getattr(ext_stat, "st_ino", None)},
                "probed_channel_count": ext_channels,
                "audio_streams": ext_streams,
                "duration_seconds": ext_duration,
            })
        external_evidence.append(ext_evidence)
    frame_count = None
    frame_count_evidence = None
    if video:
        # MOV/MP4 sample-table frame count is exact. Other container hints are
        # not accepted as exact without decoding.
        formats = set(str(fmt.get("format_name", "")).split(","))
        header_count = video.get("nb_frames")
        frame_count = int(header_count) if "mov" in formats and str(header_count or "").isdigit() and int(header_count) > 0 else None
        if frame_count is not None:
            frame_count_evidence = {"method": "mov_sample_table_header", "count": frame_count,
                                    "trust": "declared_header_count_output_decode_qa_required"}
        else:
            header_evidence = _mxf_edit_unit_count(fmt, video)
            if header_evidence is not None:
                frame_count_evidence = evidence(path, "mxf_edit_unit_frame_count_v1", lambda: header_evidence)
                frame_count = frame_count_evidence["count"]
        if frame_count is None:
            def count_exact():
                data = run_json(["ffprobe", "-threads", "2", "-v", "error", "-select_streams", "v:0", "-count_frames", "-show_entries", "stream=nb_read_frames", "-of", "json", str(path)], cancel_file)
                rows = data.get("streams", [])
                raw = rows[0].get("nb_read_frames") if rows else None
                if not str(raw or "").isdigit() or int(raw) <= 0: raise StageError(f"exact source frame count unavailable: {path}")
                return int(raw)
            frame_count = evidence(path, "decoded_frame_count", count_exact)
            frame_count_evidence = {"method": "decoded_frame_count", "count": frame_count}
    if identity(path) != initial_identity: raise StageError(f"source changed during preflight: {path}")
    return {
        "source_identity": initial_identity,
        "clip_id": item.get("clip_id", path.stem),
        "path": str(path),
        "display_name": item.get("display_name"),
        "stat": {"size_bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns, "inode": getattr(stat, "st_ino", None)},
        "streams": streams,
        "video": {
            "present": video is not None,
            "stored_fps": {"text": fps_text, "numerator": fps[0], "denominator": fps[1]} if fps else None,
            "fps_status": "exact_rational" if fps else "unsupported_or_missing",
            "width": video.get("width") if video else None,
            "height": video.get("height") if video else None,
            "frame_count": frame_count,
            "frame_count_evidence": frame_count_evidence,
            "duration_seconds": duration_seconds,
            "timecode": tc,
            "timecode_generated": tc_generated,
            "drop_frame": bool(tc and ";" in str(tc)),
        },
        "original_embedded_audio_channel_count": embedded_channels,
        "embedded_audio_streams": audio_evidence,
        "external_audio_evidence": external_evidence,
        "mapping_snapshots": {
            "source_media_pool": item.get("source_media_pool_mapping"),
            "selected_timeline_override": item.get("selected_timeline_override"),
        },
        "probe_format_name": fmt.get("format_name"),
        "probe_format_duration": duration,
    }


def inventory(items: list[dict[str, Any]], output_root: str | None = None) -> dict[str, Any]:
    if not items:
        raise StageError("inventory needs at least one source item")
    sources = [inventory_one(item) for item in items]
    root = Path(output_root).expanduser().resolve() if output_root else None
    if root:
        if not root.exists() or not root.is_dir():
            raise StageError("output_root must already exist and be a directory")
        for src in sources:
            source = Path(src["path"])
            if root == source or source in root.parents or root in source.parents:
                raise StageError(f"output_root must be outside source tree: {root}")
    return {
        "schema_version": 1,
        "stage": "read_only_preflight_inventory",
        "host": {"platform": platform.platform(), "python": platform.python_version()},
        "tools": {"ffmpeg": tool_version("ffmpeg"), "ffprobe": tool_version("ffprobe")},
        "output_root": str(root) if root else None,
        "clips": sources,
    }
