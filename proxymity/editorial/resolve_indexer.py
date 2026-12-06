#!/usr/bin/env python3
"""Resolve Indexer: index Resolve's native transcripts into a local SQLite cache for instant phrase search.

  resolve-tool index            update the cache (only clips whose transcript changed are redone)
  resolve-tool index --force    redo every clip
  resolve-tool index --coverage show which footage has a transcript and which does not (no indexing)

The cache is derived data in ~/.proxymity/cache (override with RESOLVE_TOOL_CACHE; one _v2 file per project). It indexes
footage only: timelines, compounds and stills are skipped. It reports coverage every time, because a clip with no
transcript can never match a search. Read-only against Resolve."""

import os
import sys
import sqlite3
import argparse
import hashlib
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from .resolve_lib import get_project, walk_folders, tc_to_frames, is_footage, media_type  # noqa: E402

CACHE_DIR = Path(os.environ.get("RESOLVE_TOOL_CACHE") or Path.home() / ".proxymity" / "cache").expanduser()


def get_db_path(project_name: str) -> Path:
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in project_name)
    return CACHE_DIR / ("resolve_dialogue_%s_v2.db" % safe)


def init_db(db_path: Path):
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS clips (
            clip_id TEXT PRIMARY KEY, clip_name TEXT NOT NULL, media_type TEXT, ext TEXT,
            start_tc TEXT, end_tc TEXT, total_frames INT, fps REAL DEFAULT 24.0,
            has_transcription INT DEFAULT 0, text_hash TEXT
        );
        CREATE TABLE IF NOT EXISTS segments (
            segment_id INTEGER PRIMARY KEY AUTOINCREMENT, clip_id TEXT NOT NULL, seg_idx INT NOT NULL,
            start_tc TEXT, end_tc TEXT, start_frame INT, end_frame INT, text TEXT
        );
        CREATE TABLE IF NOT EXISTS words (
            word_id INTEGER PRIMARY KEY AUTOINCREMENT, segment_id INT NOT NULL, clip_id TEXT NOT NULL,
            word_text TEXT NOT NULL, clean_text TEXT NOT NULL, start_tc TEXT, end_tc TEXT,
            start_frame INT, end_frame INT, rel_start_frame INT, rel_end_frame INT
        );
        CREATE INDEX IF NOT EXISTS idx_words_clean ON words(clean_text);
        CREATE INDEX IF NOT EXISTS idx_words_clip ON words(clip_id, word_id);
    """)
    conn.commit()
    return conn


def clean_word(w: str) -> str:
    return "".join(c for c in w.lower() if c.isalnum() or c == "'")


def _drop_clip_rows(cur, cid):
    """Derived cache rows only; never touches Resolve or any user file."""
    cur.execute("DELETE FROM words WHERE clip_id = ?", (cid,))
    cur.execute("DELETE FROM segments WHERE clip_id = ?", (cid,))


def coverage(conn):
    """Return (n_transcribed, n_footage, {ext: [transcribed, total]})."""
    by_ext = {}
    for ext, has in conn.execute("SELECT ext, has_transcription FROM clips"):
        row = by_ext.setdefault(ext or "?", [0, 0])
        row[1] += 1
        row[0] += 1 if has else 0
    n_t = sum(v[0] for v in by_ext.values())
    n_all = sum(v[1] for v in by_ext.values())
    return n_t, n_all, by_ext


def coverage_text(conn) -> str:
    n_t, n_all, by_ext = coverage(conn)
    parts = ["%s %d/%d" % (e, t, n) for e, (t, n) in sorted(by_ext.items())]
    return "Transcript coverage: %d of %d footage clips (%s). A take with no transcript cannot match a search." % (
        n_t, n_all, ", ".join(parts))


def index_project(force: bool = False, verbose: bool = True):
    t0 = time.time()
    proj = get_project()
    db_path = get_db_path(proj.GetName())
    conn = init_db(db_path)
    cur = conn.cursor()
    known = dict(cur.execute("SELECT clip_id, text_hash FROM clips"))

    seen = set()
    changed = 0
    words_total = 0
    for clip in walk_folders(proj.GetMediaPool().GetRootFolder()):
        props = clip.GetClipProperty()
        if not is_footage(props):
            continue
        cid = clip.GetUniqueId()
        seen.add(cid)
        name = clip.GetName()
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else "?"
        start_tc = props.get("Start TC", "00:00:00:00")
        end_tc = props.get("End TC", "00:00:00:00")
        fps = float(props.get("FPS", 24.0) or 24.0)
        clip_start_f = tc_to_frames(start_tc, fps)
        total_frames = int(props.get("Frames", 0) or 0)

        trans = clip.GetTranscription()
        segs = trans.get("segments") if isinstance(trans, dict) else None
        has_trans = 1 if segs else 0
        digest = hashlib.sha1("|".join(s.get("text", "") for s in (segs or [])).encode()).hexdigest() if has_trans else ""

        if not force and cid in known and known[cid] == digest:
            continue
        _drop_clip_rows(cur, cid)
        cur.execute("""INSERT OR REPLACE INTO clips (clip_id, clip_name, media_type, ext, start_tc, end_tc, total_frames,
                       fps, has_transcription, text_hash) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (cid, name, media_type(props), ext, start_tc, end_tc, total_frames, fps, has_trans, digest))
        if not has_trans:
            continue
        changed += 1
        for seg_idx, seg in enumerate(segs):
            s_start_tc = seg.get("start", start_tc)
            s_end_tc = seg.get("end", end_tc)
            cur.execute("""INSERT INTO segments (clip_id, seg_idx, start_tc, end_tc, start_frame, end_frame, text)
                           VALUES (?,?,?,?,?,?,?)""",
                        (cid, seg_idx, s_start_tc, s_end_tc, tc_to_frames(s_start_tc, fps), tc_to_frames(s_end_tc, fps),
                         seg.get("text", "")))
            seg_id = cur.lastrowid
            for w in seg.get("words", []):
                raw = w.get("text", "")
                cl = clean_word(raw)
                if not cl:
                    continue
                w_s = w.get("start", s_start_tc)
                w_e = w.get("end", s_end_tc)
                sf, ef = tc_to_frames(w_s, fps), tc_to_frames(w_e, fps)
                cur.execute("""INSERT INTO words (segment_id, clip_id, word_text, clean_text, start_tc, end_tc,
                               start_frame, end_frame, rel_start_frame, rel_end_frame) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                            (seg_id, cid, raw, cl, w_s, w_e, sf, ef, sf - clip_start_f, ef - clip_start_f))
                words_total += 1

    for gone in set(known) - seen:  # clips no longer in the pool: drop their cache rows
        _drop_clip_rows(cur, gone)
        cur.execute("DELETE FROM clips WHERE clip_id = ?", (gone,))
    conn.commit()
    if verbose:
        print("Indexed %d new or changed transcripts (%d words) in %.2fs. Cache: %s" % (changed, words_total, time.time() - t0, db_path))
        print(coverage_text(conn))
    conn.close()
    return db_path


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Index Resolve native transcripts for instant search")
    ap.add_argument("--force", action="store_true", help="Redo every clip")
    ap.add_argument("--coverage", action="store_true", help="Only report transcript coverage of the existing index")
    a = ap.parse_args()
    if a.coverage:
        p = get_db_path(get_project().GetName())
        if not p.exists():
            raise SystemExit("No index yet. Run: resolve-tool index")
        c = sqlite3.connect(str(p))
        print(coverage_text(c))
        c.close()
    else:
        index_project(force=a.force)
