"""Audio routing preview formatter and Media Pool clip inspector for Resolve Proxymity."""
from __future__ import annotations
import json
from pathlib import Path
from typing import Any

def format_offset_samples(offset: int, sample_rate: int = 48000) -> str:
    if offset == 0:
        return "0 smp"
    sign = "+" if offset > 0 else ""
    if sample_rate > 0:
        ms = (offset / sample_rate) * 1000.0
        return f"{sign}{offset} smp ({sign}{ms:.1f}ms)"
    return f"{sign}{offset} smp"

def parse_slot_routing(clip_row: dict[str, Any]) -> dict[str, Any]:
    raw_mapping = clip_row.get('audio_mapping')
    if isinstance(raw_mapping, str):
        try:
            mapping = json.loads(raw_mapping)
        except Exception:
            mapping = {}
    elif isinstance(raw_mapping, dict):
        mapping = raw_mapping
    else:
        mapping = {}

    original = int(mapping.get('embedded_audio_channels') or clip_row.get('original_embedded_audio_channel_count') or 0)
    # An unavailable count is unknown, never silently guessed.
    if original < 0: original = 0

    linked = mapping.get('linked_audio') or {}
    tracks = mapping.get('track_mapping') or {}

    global_channels: dict[int, dict[str, Any]] = {}
    for n in range(1, original + 1):
        global_channels[n] = {
            'type': 'camera',
            'channel': n,
            'label': f"Camera Ch {n}",
        }

    next_global = original + 1
    linked_files: list[dict[str, Any]] = []

    if isinstance(linked, dict):
        for key in sorted(linked.keys(), key=lambda x: int(x) if str(x).isdigit() else str(x)):
            val = linked[key]
            if not isinstance(val, dict):
                continue
            path_str = val.get('path') or ''
            path_obj = Path(path_str) if path_str else None
            exists = path_obj.is_file() if path_obj else False
            basename = path_obj.name if path_obj else f"linked_{key}"

            try:
                declared_chs = int(val.get('channels') or 0)
            except (ValueError, TypeError):
                declared_chs = 0

            try:
                offset = int(val.get('offset') or 0)
            except (ValueError, TypeError):
                offset = 0

            linked_files.append({
                'key': key,
                'path': path_str,
                'basename': basename,
                'exists': exists,
                'channels': declared_chs,
                'offset': offset,
            })

            for local_ch in range(1, declared_chs + 1):
                global_channels[next_global] = {
                    'type': 'linked',
                    'basename': basename,
                    'path': path_str,
                    'exists': exists,
                    'local_channel': local_ch,
                    'offset': offset,
                    'label': f"Linked WAV '{basename}' Ch {local_ch} (Offset: {format_offset_samples(offset)})",
                }
                next_global += 1

    slots: list[dict[str, Any]] = []
    output_slot = 1
    warnings: list[str] = []

    if isinstance(tracks, dict) and tracks:
        for track_key in sorted(tracks.keys(), key=lambda x: int(x) if str(x).isdigit() else str(x)):
            row = tracks[track_key]
            if not isinstance(row, dict):
                continue
            indices = row.get('channel_idx') or []
            if not isinstance(indices, list):
                continue

            is_muted = bool(row.get('mute'))
            for raw_idx in indices:
                try:
                    idx = int(raw_idx)
                except (ValueError, TypeError):
                    warnings.append(f"Track {track_key}: Invalid channel index {raw_idx}")
                    slots.append({'slot': output_slot, 'desc': 'Invalid channel index', 'warning': True})
                    output_slot += 1
                    continue

                if is_muted or idx == 0:
                    slots.append({'slot': output_slot, 'desc': 'Muted (Silence)' if is_muted else 'Unconnected 0 (Silence)', 'warning': False})
                elif idx in global_channels:
                    target = global_channels[idx]
                    if target['type'] == 'linked' and not target['exists']:
                        desc = f"[MISSING MEDIA: {target['basename']}] Linked WAV Ch {target['local_channel']} (Offset: {format_offset_samples(target['offset'])})"
                        slots.append({'slot': output_slot, 'desc': desc, 'warning': True, 'missing': True})
                    else:
                        slots.append({'slot': output_slot, 'desc': target['label'], 'warning': False})
                else:
                    desc = f"[UNAVAILABLE INPUT: Global Ch {idx}]"
                    slots.append({'slot': output_slot, 'desc': desc, 'warning': True})
                output_slot += 1
    else:
        # Default identity mapping if no track mapping provided
        for ch in range(1, original + 1):
            slots.append({'slot': output_slot, 'desc': f"Camera Ch {ch}", 'warning': False})
            output_slot += 1

    # Trailing slot fallback to identity up to original embedded channels
    while output_slot <= original:
        slots.append({'slot': output_slot, 'desc': f"Identity Fallback (Camera Ch {output_slot})", 'warning': False})
        output_slot += 1

    if len(slots) > original:
        warnings.append(f"Track mapping defines {len(slots)} channels, which exceeds original embedded count ({original}).")

    return {
        'clip_name': clip_row.get('name') or Path(clip_row.get('path', 'unknown')).name,
        'original_channels': original,
        'slots': slots,
        'warnings': warnings,
        'linked_files': linked_files,
    }

def format_routing_preview(clip_rows: list[dict[str, Any]]) -> str:
    if not clip_rows:
        return "No clips selected. Select video clips in the Media Pool and click Refresh to view audio routing."

    lines: list[str] = []
    lines.append("AUDIO OUTPUT ROUTING PREVIEW (Physical MOV Track Layout)")
    lines.append("Source: Media Pool audio mapping (Default)")
    lines.append("Selected timeline items are inspected when available; other timeline occurrences are not checked. Automatic linking is disabled.")
    lines.append("Contract: Output MOV retains exact original embedded channel count. No hidden automatic mic choice.")
    lines.append("-" * 74)

    for idx, clip in enumerate(clip_rows):
        parsed = parse_slot_routing(clip)
        lines.append(f"[{idx + 1}/{len(clip_rows)}] Clip: {parsed['clip_name']} (Original embedded: {parsed['original_channels']} chs)")

        contexts = clip.get('selected_timeline_contexts', [])
        if clip.get('timeline_inspection') == 'unavailable': lines.append('  Timeline mapping inspection unavailable.')
        for context in contexts:
            lines.append(f"  Selected timeline {context.get('timeline_name')}: {context.get('comparison')} (item {context.get('timeline_item_id')}); dailies use Media Pool default; timeline variants unavailable.")
        for linked in parsed['linked_files']:
            lines.append(f"  Linked file: {linked['path'] or '(missing path)'} • {'available' if linked['exists'] else 'MISSING'} • {linked['channels']} ch • offset {format_offset_samples(linked['offset'])}")
        for slot_info in parsed['slots']:
            mark = "! " if slot_info.get('warning') else "  "
            lines.append(f"{mark}Slot {slot_info['slot']:02d}: {slot_info['desc']}")

        if parsed['warnings']:
            for w in parsed['warnings']:
                lines.append(f"  ** WARNING: {w}")

        if idx < len(clip_rows) - 1:
            lines.append("." * 60)

    return "\n".join(lines)

def format_clips_summary(clip_rows: list[dict[str, Any]]) -> str:
    if not clip_rows:
        return "No video clips selected in the Media Pool.\nSelect one or more video items in Resolve, then click 'Refresh selected Media Pool clips'."

    lines: list[str] = []
    lines.append(f"Selected Media Pool Video Clips ({len(clip_rows)} total):")
    lines.append(f"{'#':<3} | {'Clip Name':<32} | {'Existing Proxy':<18} | {'Audio Map'}")
    lines.append("-" * 74)

    for i, clip in enumerate(clip_rows, 1):
        name = clip.get('name') or Path(clip.get('path', 'clip')).name
        if len(name) > 32:
            name = name[:29] + "..."
        proxy = clip.get('existing_proxy') or ""
        proxy_desc = "Linked (" + Path(proxy).name + ")" if proxy else "None"
        if len(proxy_desc) > 18:
            proxy_desc = proxy_desc[:15] + "..."

        mapping = clip.get('audio_mapping')
        if isinstance(mapping, dict):
            chs = mapping.get('embedded_audio_channels', '?')
            linked_count = len(mapping.get('linked_audio') or {})
            map_desc = f"{chs} chs embedded" + (f", {linked_count} linked WAV" if linked_count else "")
        else:
            map_desc = "Default camera map"

        lines.append(f"{i:<3} | {name:<32} | {proxy_desc:<18} | {map_desc}")

    return "\n".join(lines)
