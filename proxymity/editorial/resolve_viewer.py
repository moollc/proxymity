#!/usr/bin/env python3
"""Resolve Viewer: stills and contact sheets via Timeline.ExportFrame. No page change, playhead move or focus theft.

  resolve-tool view --timeline "<name>" --frame 120 [--out /abs/file.png] [--maxdim 960]
  resolve-tool view --timeline "<name>" --frames 0 100 200 --contact-sheet [--out /abs/sheet.png]
  resolve-tool view --timeline "<name>" --contact-sheet          (head of every V1 clip)

Frame numbers are offsets from the timeline start (verified: a cut at 535 differs strongly from 534, not from 532).
Works on timelines that are not open. Frames are held in memory (no temp files, nothing deleted). Default output
folder /tmp/resolve-stills; each cell is labelled with its frame. A still is an instant, not motion, and ExportFrame
is the timeline composite: to judge a GRADE use the Color-page route (resolve-core stills.py --viewer) until a
pixel comparison proves they match."""

import sys
import io
import base64
import argparse
import tempfile
from pathlib import Path
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).parent))
from .resolve_lib import get_timeline  # noqa: E402
from proxymity import osdeps  # noqa: E402

DEFAULT_OUT = (Path(tempfile.gettempdir()) if osdeps.IS_WINDOWS else Path("/tmp")) / "resolve-stills"   # Windows: the temp folder (no /tmp there)


def _tl(name):
    tl = get_timeline(name)
    if not tl:
        raise SystemExit("STOP: timeline '%s' not found (exact name)." % name)
    return tl


def grab(tl, frame, maxdim=0):
    res = tl.ExportFrame(frame, {"outputType": "encodedString", "encodedImageFormat": "png", "maxDimension": maxdim})
    if not res or not res.get("success"):
        raise RuntimeError("ExportFrame(%d) failed: %s" % (frame, (res or {}).get("error", "no result")))
    return Image.open(io.BytesIO(base64.b64decode(res["data"]))).convert("RGB")


def export_frame(name, frame, out=None, maxdim=0):
    tl = _tl(name)
    out = Path(out) if out else DEFAULT_OUT / ("%s_f%d.png" % (name.replace(" ", "_").replace("/", "-"), frame))
    out.parent.mkdir(parents=True, exist_ok=True)
    grab(tl, frame, maxdim).save(out)
    print("frame %d -> %s" % (frame, out))
    return out


def contact_sheet(name, frames=None, out=None, cols=4, thumb_w=480):
    tl = _tl(name)
    S = tl.GetStartFrame()
    if not frames:
        frames = [max(0, it.GetStart() - S) for it in (tl.GetItemListInTrack("video", 1) or [])]
    if not frames:
        raise SystemExit("STOP: no frames to export (no V1 items and no --frames).")
    cells, failed = [], []
    for f in frames:
        try:
            cells.append((f, grab(tl, f, thumb_w)))
        except RuntimeError as e:
            failed.append(f)
            print("WARNING:", e)
    if not cells:
        raise SystemExit("STOP: every export failed.")
    w, h = cells[0][1].size
    n_cols = min(cols, len(cells))
    n_rows = (len(cells) + n_cols - 1) // n_cols
    sheet = Image.new("RGB", (n_cols * w, n_rows * h), (18, 18, 18))
    for i, (f, im) in enumerate(cells):
        im = im.resize((w, h))
        ImageDraw.Draw(im).text((6, 4), "f%d" % f, fill=(255, 255, 0))
        sheet.paste(im, ((i % n_cols) * w, (i // n_cols) * h))
    out = Path(out) if out else DEFAULT_OUT / ("%s_contact_sheet.png" % name.replace(" ", "_").replace("/", "-"))
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out)
    print("contact sheet: %d frames in %dx%d grid -> %s%s" % (len(cells), n_cols, n_rows, out,
                                                              ("  (failed: %s)" % failed) if failed else ""))
    if failed:
        sys.exit(1)
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Stills and contact sheets without moving the editor's viewer")
    ap.add_argument("--timeline", required=True, help="Exact timeline name (need not be open)")
    ap.add_argument("--frame", type=int, help="One frame offset from timeline start")
    ap.add_argument("--frames", type=int, nargs="+", help="Frame offsets for a contact sheet")
    ap.add_argument("--contact-sheet", action="store_true")
    ap.add_argument("--out", help="Absolute output file")
    ap.add_argument("--maxdim", type=int, default=0, help="Longer edge in pixels for single frames (0 = full)")
    ap.add_argument("--cols", type=int, default=4)
    a = ap.parse_args()
    if a.contact_sheet or a.frames:
        contact_sheet(a.timeline, a.frames, a.out, a.cols)
    elif a.frame is not None:
        export_frame(a.timeline, a.frame, a.out, a.maxdim)
    else:
        raise SystemExit("STOP: give --frame N, or --frames ... / --contact-sheet.")
