#!/usr/bin/env python3
"""Resolve Search: instant phrase search over the indexed native transcripts.

  resolve-tool search "clean up now"            video takes only (default)
  resolve-tool search "clean up now" --all-media   include recorder WAVs and other audio
  resolve-tool search "..." --ext r3d mxf          limit to file extensions
  resolve-tool search "..." --json

Every result set starts with the transcript coverage line. A phrase that is "not found" only means it is not in the
clips that HAVE a transcript: transcribe the rest (resolve-media-management) before concluding a line was not said.
Matching is exact words in order (apostrophes kept), may cross a segment break if the words are under 1 second
apart. It is not a paraphrase search: a paraphrase needs a person reading the dialogue."""

import sys
import sqlite3
import argparse
import time
import json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from .resolve_lib import get_project  # noqa: E402
from .resolve_indexer import get_db_path, coverage_text, index_project  # noqa: E402

MAX_WORD_GAP_FRAMES = 24


def clean_token(w: str) -> str:
    return "".join(c for c in w.lower() if c.isalnum() or c == "'")


def search_phrase(query, project_name=None, max_results=100, video_only=True, exts=None):
    """Return (results, elapsed_ms, coverage_line). results is [] when nothing matched."""
    t0 = time.time()
    project_name = project_name or get_project().GetName()
    db_path = get_db_path(project_name)
    if not db_path.exists():
        index_project(verbose=True)
    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()
    cov = coverage_text(conn)

    tokens = [clean_token(t) for t in query.strip().split() if clean_token(t)]
    if not tokens:
        raise SystemExit("STOP: empty query.")
    exts = [e.lower().lstrip(".") for e in exts] if exts else None

    cur.execute("""SELECT w.word_id, w.segment_id, w.clip_id, c.clip_name, c.media_type, c.ext, w.start_tc,
                          w.rel_start_frame, w.rel_end_frame, w.end_tc, s.text
                   FROM words w JOIN clips c ON w.clip_id = c.clip_id JOIN segments s ON w.segment_id = s.segment_id
                   WHERE w.clean_text = ? ORDER BY c.clip_name, w.start_frame""", (tokens[0],))
    results = []
    for wid, seg_id, cid, cname, mtype, ext, start_tc, rel_s, rel_e0, end_tc0, seg_text in cur.fetchall():
        if video_only and not (mtype or "").startswith("Video"):
            continue
        if exts and ext not in exts:
            continue
        seq = [(wid, tokens[0], None, end_tc0, rel_e0, rel_s)]
        if len(tokens) > 1:
            rows = conn.execute("""SELECT word_id, clean_text, word_text, end_tc, rel_end_frame, rel_start_frame
                                   FROM words WHERE clip_id = ? AND word_id >= ? ORDER BY word_id LIMIT ?""",
                                (cid, wid, len(tokens))).fetchall()
            if len(rows) != len(tokens) or any(rows[k][1] != tokens[k] for k in range(len(tokens))):
                continue
            if any(rows[k][5] - rows[k - 1][4] > MAX_WORD_GAP_FRAMES for k in range(1, len(rows))):
                continue
            seq = rows
        phrase = " ".join((s[2] or s[1]).strip() for s in seq)
        end_tc, rel_e = seq[-1][3], seq[-1][4]
        results.append({"clip_name": cname, "clip_id": cid, "media_type": mtype, "phrase": phrase,
                        "start_tc": start_tc, "end_tc": end_tc, "rel_start_frame": rel_s, "rel_end_frame": rel_e,
                        "duration_frames": rel_e - rel_s, "context": (seg_text or "").strip()})
        if len(results) >= max_results:
            break
    conn.close()
    return results, (time.time() - t0) * 1000.0, cov


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Instant dialogue search across transcribed footage")
    ap.add_argument("query", help="Words in order, e.g. \"no I don't want to\"")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--all-media", action="store_true", help="Include audio-only files (recorder WAVs)")
    ap.add_argument("--ext", nargs="+", help="Only these file extensions (r3d mxf mov mp4)")
    a = ap.parse_args()
    res, ms, cov = search_phrase(a.query, video_only=not a.all_media, exts=a.ext)
    if a.json:
        print(json.dumps({"query": a.query, "count": len(res), "elapsed_ms": ms, "coverage": cov, "results": res}, indent=2))
    else:
        print(cov)
        print("Search for '%s': %d matches in %.1fms\n" % (a.query, len(res), ms))
        print("%-3s %-30s %-25s %-18s %s" % ("#", "Clip", "Source TC", "Clip frames", "Phrase"))
        print("-" * 100)
        for i, r in enumerate(res):
            print("%-3d %-30s %-25s %-18s %s" % (i + 1, r["clip_name"][:30], "%s-%s" % (r["start_tc"], r["end_tc"]),
                                                 "%d..%d (%df)" % (r["rel_start_frame"], r["rel_end_frame"], r["duration_frames"]), r["phrase"]))
