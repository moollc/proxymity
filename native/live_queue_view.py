"""
proxymity/live_queue_service.py

Staged component: decouples Resolve queue state from UI.
No Resolve calls at import time. No filesystem, network, or process operations.
No JSON-RPC dispatcher, no test code, no app integration.
"""
from __future__ import annotations

import copy
import threading
from typing import Any, Callable, Optional

from proxymity.ui_native import filter_snapshot
from proxymity.ui_routing import parse_slot_routing, format_routing_preview


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _validate_snapshot(snapshot: Any) -> None:
    """Raise ValueError if snapshot structure is not minimally valid."""
    if not isinstance(snapshot, dict):
        raise ValueError("Snapshot must be a dict.")
    project_id = snapshot.get("project_id")
    if not project_id or not isinstance(project_id, str) or not project_id.strip():
        raise ValueError("Snapshot must contain a non-empty string 'project_id'.")
    clips = snapshot.get("clips")
    if not isinstance(clips, list):
        raise ValueError("Snapshot must contain a 'clips' list.")
    seen_ids: set[str] = set()
    for i, clip in enumerate(clips):
        if not isinstance(clip, dict):
            raise ValueError(f"Clip at index {i} must be a dict.")
        clip_id = clip.get("clip_id")
        if not isinstance(clip_id, str) or not clip_id.strip():
            raise ValueError(
                f"Clip at index {i} has missing or non-string 'clip_id'."
            )
        if clip_id in seen_ids:
            raise ValueError(
                f"Duplicate clip_id '{clip_id}' found at index {i}."
            )
        seen_ids.add(clip_id)


def _safe_deep_copy(obj: Any) -> Any:
    """Deep-copy without leaking internal references."""
    return copy.deepcopy(obj)


# ---------------------------------------------------------------------------
# LiveQueueService
# ---------------------------------------------------------------------------

class LiveQueueService:
    """
    Decouples Resolve queue state from the UI layer.

    Parameters
    ----------
    snapshot_reader : Callable[[], dict]
        Zero-argument callable that returns a fresh
        ``proxymity.production.resolve_snapshot`` structure.
        Called only inside :meth:`refresh` and
        :meth:`checked_generation_snapshot`; never at import or init time.
    """

    def __init__(self, snapshot_reader: Callable[[], Any]) -> None:
        if not callable(snapshot_reader):
            raise TypeError("snapshot_reader must be callable.")
        self._reader: Callable[[], Any] = snapshot_reader
        self._lock: threading.RLock = threading.RLock()

        # Internal state – never exposed by reference
        self._snapshot: Optional[dict] = None          # last valid deep-copied snapshot
        self._included: set[str] = set()               # clip_ids currently included
        self._inspected: Optional[str] = None          # currently inspected clip_id
        self._clip_order: list[str] = []               # stable insertion order
        self._busy: bool = False

    # ------------------------------------------------------------------
    # Public control
    # ------------------------------------------------------------------

    def set_busy(self, busy: bool) -> None:
        """Mark the service as busy (generation in progress) or idle."""
        if not isinstance(busy, bool):
            raise TypeError("busy must be a bool.")
        with self._lock:
            self._busy = busy

    # ------------------------------------------------------------------
    # Core operations
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """
        Read a fresh snapshot, validate it, and reset inclusion / inspection
        to match the native default (all included, first clip inspected).

        Raises ``ValueError`` on invalid snapshot without altering existing state.
        Raises ``RuntimeError`` if the service is busy.
        Reader exceptions propagate unchanged and do not alter state.
        """
        with self._lock:
            if self._busy:
                raise RuntimeError(
                    "Cannot refresh while a generation is in progress."
                )

            # Call reader *outside* any partial mutation so failures are safe.
            # Reader may raise; that is intentional and safe here.
            raw = self._reader()

            # Deep-copy immediately so we own the data.
            candidate = _safe_deep_copy(raw)

            # Validate before touching internal state.
            _validate_snapshot(candidate)

            clips: list[dict] = candidate["clips"]
            order = [clip["clip_id"] for clip in clips]
            included = set(order)
            inspected: Optional[str] = order[0] if order else None

            # Commit atomically.
            self._snapshot = candidate
            self._clip_order = order
            self._included = included
            self._inspected = inspected

    def set_included(self, clip_id: str, included: bool) -> None:
        """
        Include or exclude a clip by its stable clip_id.

        Raises ``TypeError`` if ``included`` is not an exact bool.
        Raises ``KeyError`` if ``clip_id`` is unknown.
        Raises ``RuntimeError`` if the service is busy.
        """
        if type(included) is not bool:  # exact type check, not isinstance
            raise TypeError("included must be an exact bool.")
        if not isinstance(clip_id, str):
            raise TypeError("clip_id must be a str.")
        with self._lock:
            if self._busy:
                raise RuntimeError(
                    "Cannot mutate inclusion while a generation is in progress."
                )
            if self._snapshot is None:
                raise RuntimeError("No snapshot loaded; call refresh() first.")
            if clip_id not in self._included and clip_id not in set(self._clip_order):
                raise KeyError(f"Unknown clip_id: {clip_id!r}")
            if clip_id not in self._clip_order:
                raise KeyError(f"Unknown clip_id: {clip_id!r}")
            if included:
                self._included.add(clip_id)
            else:
                self._included.discard(clip_id)

    def inspect(self, clip_id: str) -> None:
        """
        Set the inspected clip without changing inclusion.

        Raises ``KeyError`` if ``clip_id`` is unknown.
        May be called while busy.
        """
        if not isinstance(clip_id, str):
            raise TypeError("clip_id must be a str.")
        with self._lock:
            if self._snapshot is None:
                raise RuntimeError("No snapshot loaded; call refresh() first.")
            if clip_id not in self._clip_order:
                raise KeyError(f"Unknown clip_id: {clip_id!r}")
            self._inspected = clip_id

    def state(self) -> dict[str, Any]:
        """
        Return a safe, serialisable snapshot of current UI state.

        May be called while busy.
        Never leaks internal references.
        """
        with self._lock:
            if self._snapshot is None:
                return {
                    "project_name": None,
                    "project_id": None,
                    "clips": [],
                    "selected_count": 0,
                    "inspected_id": None,
                    "routing": None,
                    "routing_preview": "",
                    "capabilities": {
                        "automatic_linking": False,
                        "native_preset_rendering": False,
                        "native_fit": False,
                        "playback": False,
                    },
                }

            snap = self._snapshot
            project_id: str = snap.get("project_id", "")
            project_name: str = snap.get("project_name", "") or project_id

            # Build clips list preserving source order.
            clip_map: dict[str, dict] = {
                c["clip_id"]: c for c in snap.get("clips", [])
            }
            clips_out: list[dict[str, Any]] = []
            for cid in self._clip_order:
                row = clip_map.get(cid, {})
                props = row.get("source_properties")
                props = props if isinstance(props, dict) else {}
                mapping = row.get("audio_mapping")
                mapping = mapping if isinstance(mapping, dict) else {}
                channels = mapping.get("embedded_audio_channels")
                channels = channels if type(channels) is int and channels >= 0 else None
                clips_out.append(
                    {
                        "clip_id": cid,
                        "name": row.get("name") or cid,
                        "included": cid in self._included,
                        "resolution": str(props.get("Resolution") or ""),
                        "fps": str(props.get("FPS") or ""),
                        "source_timecode": str(props.get("Start TC") or ""),
                        "embedded_audio_channels": channels,
                    }
                )

            selected_count = sum(1 for c in clips_out if c["included"])

            # Routing for inspected clip.
            routing: Optional[dict] = None
            routing_preview: str = ""
            inspected_id = self._inspected
            if inspected_id and inspected_id in clip_map:
                inspected_row = _safe_deep_copy(clip_map[inspected_id])
                routing = parse_slot_routing(inspected_row)
                routing_preview = format_routing_preview([inspected_row])

            return {
                "project_name": project_name,
                "project_id": project_id,
                "clips": clips_out,                    # already value-safe
                "selected_count": selected_count,
                "inspected_id": inspected_id,
                "routing": routing,
                "routing_preview": routing_preview,
                "capabilities": {
                    "automatic_linking": False,
                    "native_preset_rendering": False,
                    "native_fit": False,
                    "playback": False,
                },
            }

    def checked_generation_snapshot(self) -> dict[str, Any]:
        """
        Re-read the snapshot via the reader and pass it through
        ``filter_snapshot`` together with the stored snapshot and current
        inclusion set.

        Returns the filtered snapshot dict (deep-copied) ready for generation
        handoff.  Does **not** persist state, does **not** invoke generation.

        Raises ``StageError`` (from ``filter_snapshot``) or ``ValueError`` /
        ``RuntimeError`` on any consistency failure.
        """
        with self._lock:
            if self._busy:
                raise RuntimeError("Cannot prepare generation while a worker is active.")
            if self._snapshot is None:
                raise RuntimeError("No snapshot loaded; call refresh() first.")
            if not self._included:
                from proxymity.common import StageError
                raise StageError("Include at least one clip in the batch.")
            live = _safe_deep_copy(self._reader())
            _validate_snapshot(live)
            # Validate while locked so inclusion cannot change during this check.
            # A caller must still make final validation and worker launch atomic;
            # this method alone does not close the later handoff race.
            filtered = filter_snapshot(self._snapshot, live, set(self._included))
            return _safe_deep_copy(filtered)
