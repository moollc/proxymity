"""The same source file listed more than once in a selection (several Media Pool items pointing at one file; RED clips are often imported twice).

One proxy is made per file and linked to every item. Which item it is made from:
  * all items have the same audio mapping         -> the first listed
  * the mappings differ and one item has the STANDARD mapping (every channel, in camera order, nothing muted, no linked recordings)
        -> that item. A proxy in camera order is a faithful stand-in for the file whichever item uses it; each item keeps its own mapping in Resolve.
  * the mappings differ and none is standard      -> cannot be decided: refuse, naming the clip, before anything starts."""
from __future__ import annotations
from typing import Any
from .common import StageError


def is_standard(row: dict[str, Any]) -> bool:
    """True when the item's mapping is the plain one: track k <- source channel k for every embedded channel, none muted, no linked recordings."""
    am = row.get('audio_mapping') or {}
    n = am.get('embedded_audio_channels')
    tracks = am.get('track_mapping')
    if not isinstance(n, int) or n <= 0 or not isinstance(tracks, dict) or (am.get('linked_audio') or {}):
        return False
    try:
        ordered = sorted(tracks.items(), key=lambda kv: int(kv[0]))
    except (TypeError, ValueError):
        return False
    if len(ordered) != n:
        return False
    for i, (_, t) in enumerate(ordered, 1):
        if not isinstance(t, dict) or t.get('mute') is True or t.get('channel_idx') != [i]:
            return False
    return True


def analyze(clips: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    """Never raises. Returns (rows to make in list order, {made clip_id: [{'clip_id','name','kind'}...]}, {conflicting clip_id: {'with': name}}).
    kind is 'same' (same audio mapping) or 'standard' (different mapping; the proxy follows the standard one)."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in clips:
        if row.get('path'):
            groups.setdefault(row['path'], []).append(row)
    primary_of: dict[str, dict[str, Any]] = {}
    dups: dict[str, list[dict[str, Any]]] = {}
    conflicts: dict[str, dict[str, Any]] = {}
    for rows in groups.values():
        if len(rows) < 2:
            continue
        first = rows[0]
        if all(r.get('audio_mapping') == first.get('audio_mapping') for r in rows):
            primary = first
        else:
            std = next((r for r in rows if is_standard(r)), None)
            if std is None:
                for r in rows[1:]:
                    if r.get('audio_mapping') != first.get('audio_mapping'):
                        conflicts[r['clip_id']] = {'with': str(first.get('name'))}
                continue
            primary = std
        for r in rows:
            if r is primary:
                continue
            primary_of[r['clip_id']] = primary
            dups.setdefault(primary['clip_id'], []).append({'clip_id': r['clip_id'], 'name': str(r.get('name')),
                                                            'kind': 'same' if r.get('audio_mapping') == primary.get('audio_mapping') else 'standard'})
    keep = [r for r in clips if r['clip_id'] not in primary_of]
    return keep, dups, conflicts


def dedupe_clips(clips: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """For Generate: (rows to make, {made clip_id: [duplicates]}). Raises StageError when copies of one file have different custom mappings and none is the standard one."""
    keep, dups, conflicts = analyze(clips)
    if conflicts:
        bad = next(iter(conflicts))
        name = next((str(r.get('name')) for r in clips if r['clip_id'] == bad), '?')
        raise StageError(f"{name} is in the selection more than once (several Media Pool items for the same file), each with its own custom audio mapping, "
                         f"so Proxymity cannot tell which one the proxy should follow. Untick all but one of them.")
    return keep, dups
