#!/usr/bin/env python3
"""Shared helpers for the resolve-tool commands: connection, timeline lookup, bin walking, timecode math.

Renamed from resolve_core.py (that name clashed with the resolve-core skill). Changes from the first version:
get_project no longer takes a name (LoadProject would switch the user's project), get_timeline never guesses
a timeline, require_open() stops when the editor has another timeline open, and footage helpers skip timelines,
compounds and stills."""

import sys
from typing import Generator, Any

from proxymity import osdeps   # the module folder, and on Windows the DLL setup: the same as the app (macOS: the same folder as before)

MODULES_PATH = osdeps.resolve_modules()
osdeps.prepare_resolve_env()   # Windows: RESOLVE_SCRIPT_API / LIB and the DLL folder before the import; macOS: nothing changes
if MODULES_PATH not in sys.path:
    sys.path.append(MODULES_PATH)

try:
    import DaVinciResolveScript as dvr
except ImportError:
    dvr = None

_resolve_instance = None
NON_FOOTAGE_TYPES = {"Timeline", "Compound", "Still"}


def get_resolve():
    """Connect to the running DaVinci Resolve instance."""
    global _resolve_instance
    if _resolve_instance is not None:
        return _resolve_instance
    if dvr is None:
        raise SystemExit("STOP: DaVinciResolveScript module not found at %s" % MODULES_PATH)
    res = dvr.scriptapp("Resolve")
    if not res:
        raise SystemExit("STOP: could not connect to DaVinci Resolve. Is Resolve Studio running with scripting enabled?")
    _resolve_instance = res
    return _resolve_instance


def get_project():
    proj = get_resolve().GetProjectManager().GetCurrentProject()
    if not proj:
        raise SystemExit("STOP: no project is open in DaVinci Resolve.")
    return proj


def get_media_pool():
    return get_project().GetMediaPool()


def get_timeline(name):
    """Fetch a timeline by exact name (reads work on timelines that are not open). Returns None if absent."""
    proj = get_project()
    for i in range(1, proj.GetTimelineCount() + 1):
        tl = proj.GetTimelineByIndex(i)
        if tl.GetName() == name:
            return tl
    return None


def require_open(name):
    """Return (resolve, project, timeline) only if `name` is the timeline the editor has open; otherwise STOP.
    Writes and loudness analysis only work on the open timeline, and this tool never switches it for you."""
    r = get_resolve()
    p = get_project()
    tl = p.GetCurrentTimeline()
    if not tl or tl.GetName() != name:
        raise SystemExit(
            "STOP: the open timeline is %r, not %r. Writes and loudness analysis only work on the open timeline, and "
            "the editor has another open. Do NOT switch timelines yourself. Tell the user and ask which timeline to "
            "use (or to open %r)." % (tl and tl.GetName(), name, name))
    return r, p, tl


def walk_folders(folder) -> Generator[Any, None, None]:
    """Recursively yield every media pool item in folder and its subfolders."""
    for clip in folder.GetClipList() or []:
        yield clip
    for sub in folder.GetSubFolderList() or []:
        yield from walk_folders(sub)


def find_folder_path(root, path: str):
    """Walk a bin path such as 'Project/Timelines' through direct children only. Returns the folder or None."""
    cur = root
    for part in [p.strip() for p in path.split("/") if p.strip()]:
        nxt = None
        for sub in cur.GetSubFolderList() or []:
            if sub.GetName() == part:
                nxt = sub
                break
        if nxt is None:
            return None
        cur = nxt
    return cur


def media_type(props: dict) -> str:
    """Resolve's own 'Type' clip property: Video, Video + Audio, Audio, Still, Timeline, Compound."""
    return props.get("Type", "") or ""


def is_footage(props: dict) -> bool:
    return media_type(props) not in NON_FOOTAGE_TYPES


def is_video(props: dict) -> bool:
    return media_type(props).startswith("Video")


def tc_to_frames(tc: str, fps: float = 24.0) -> int:
    """HH:MM:SS:FF to absolute frames (non-drop). Returns 0 for an unparsable value."""
    if not tc or not isinstance(tc, str) or ":" not in tc:
        return 0
    parts = [int(p) for p in tc.replace(";", ":").split(":")]
    if len(parts) == 4:
        h, m, s, f = parts
        return int(round(h * 3600 * fps + m * 60 * fps + s * fps + f))
    return 0


def frames_to_tc(frames: int, fps: float = 24.0) -> str:
    total_seconds = int(frames // fps)
    rem = int(frames % fps)
    return "%02d:%02d:%02d:%02d" % (total_seconds // 3600, (total_seconds % 3600) // 60, total_seconds % 60, rem)
