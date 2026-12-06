from __future__ import annotations

import binascii
import struct
from fractions import Fraction
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from . import osdeps

FONT_CANDIDATES = osdeps.font_candidates()   # macOS: Arial Unicode, Menlo, Helvetica Neue. Windows: Arial, Consolas, Segoe UI (the glyph check below still decides)
STRIP_HEIGHT = 64
BACKGROUND = (8, 12, 18, 218)
FILENAME_COLOR = (246, 249, 252, 255)
TIMECODE_COLOR = (255, 218, 74, 255)


def _nominal_rate(rate: Fraction) -> int:
    from .common import SUPPORTED_RATES
    if rate not in SUPPORTED_RATES:
        raise ValueError(f"unsupported burn-in frame rate: {rate}")
    return round(float(rate))


def _parse_timecode(tc: str, rate: Fraction, drop: bool) -> tuple[int, int, int, int]:
    nominal = _nominal_rate(rate)
    if drop and rate not in {Fraction(30_000, 1001), Fraction(60_000, 1001)}:
        raise ValueError(f"drop-frame timecode is contradictory for {rate} fps")
    if not drop and ";" in tc:
        raise ValueError("semicolon timecode requires drop_frame=true")
    if drop and ";" not in tc:
        raise ValueError("drop_frame=true requires semicolon timecode")
    parts = tc.replace(";", ":").split(":")
    if len(parts) != 4 or any(not p.isdigit() for p in parts):
        raise ValueError(f"invalid timecode: {tc!r}")
    hh, mm, ss, ff = map(int, parts)
    if not (0 <= hh < 24 and 0 <= mm < 60 and 0 <= ss < 60 and 0 <= ff < nominal):
        raise ValueError(f"timecode field out of range: {tc!r}")
    if drop:
        dropped = 4 if nominal == 60 else 2
        if mm % 10 != 0 and ss == 0 and ff < dropped:
            raise ValueError(f"timecode names a skipped drop-frame label: {tc!r}")
    return hh, mm, ss, ff


def _frame_tc(tc: str, rate: Fraction, frame: int, drop: bool) -> str:
    """Add a continuous frame offset to a validated SMPTE timecode, wrapping at 24h."""
    if frame < 0:
        raise ValueError("frame offset must be non-negative")
    nominal = _nominal_rate(rate)
    hh, mm, ss, ff = _parse_timecode(tc, rate, drop)
    label_frames = ((hh * 3600 + mm * 60 + ss) * nominal) + ff
    if drop:
        dropped = 4 if nominal == 60 else 2
        total_minutes = hh * 60 + mm
        continuous_start = label_frames - dropped * (total_minutes - total_minutes // 10)
        frames_per_day = nominal * 86400 - dropped * (1440 - 144)
        continuous = (continuous_start + frame) % frames_per_day
        per_ten_minutes = nominal * 600 - dropped * 9
        per_minute = nominal * 60 - dropped
        ten_minute_blocks, remainder = divmod(continuous, per_ten_minutes)
        label_frames = continuous + dropped * 9 * ten_minute_blocks
        if remainder >= dropped:
            label_frames += dropped * ((remainder - dropped) // per_minute)
        label_frames %= nominal * 86400
    else:
        label_frames = (label_frames + frame) % (nominal * 86400)
    frames = label_frames % nominal
    total_seconds = label_frames // nominal
    seconds = total_seconds % 60
    minutes = total_seconds // 60 % 60
    hours = total_seconds // 3600
    sep = ";" if drop else ":"
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}{sep}{frames:02d}"


def _font_path() -> Path:
    for candidate in FONT_CANDIDATES:
        if candidate.is_file():
            return candidate
    raise RuntimeError("no supported system TrueType font found for burn-in")


def _font_supports(font: ImageFont.FreeTypeFont, text: str, font_path: Path, size: int) -> None:
    missing = ImageFont.truetype(str(font_path), size=size, index=0).getmask("\U0010ffff")
    for char in text:
        if char.isspace():
            continue
        if bytes(font.getmask(char)) == bytes(missing):
            raise ValueError(f"font cannot render filename character U+{ord(char):04X}; refusing lossy burn-in")


def _wrap_text(text: str, draw: ImageDraw.ImageDraw, font: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    lines: list[str] = []
    current = ""
    for char in text:
        if current and draw.textlength(current + char, font=font) > max_width:
            lines.append(current)
            current = ""
        current += char
    if current or not lines:
        lines.append(current)
    return lines


def make_caption_renderer(*, width: int, filename: str, tc: str, fps: str, drop: bool = False, strip_height: int = STRIP_HEIGHT, show_filename: bool = True, show_timecode: bool = True):
    """Prepare a reusable RGBA strip with measured glyph bounds inside safe padding."""
    if width < 32 or strip_height < 32:
        raise ValueError("burn-in strip geometry is too small")
    rate = Fraction(fps)
    if show_timecode:
        _parse_timecode(tc, rate, drop)
    if not show_filename and not show_timecode:
        def empty_frame(index: int) -> bytes:
            return Image.new("RGBA", (width, strip_height), (0, 0, 0, 0)).tobytes()
        return empty_frame, strip_height

    font_path = _font_path()
    base = Image.new("RGBA", (width, strip_height), BACKGROUND)
    draw = ImageDraw.Draw(base)
    side_margin = max(6, width // 50)
    max_width = width - 2 * side_margin
    name = Path(filename).name if show_filename else ""
    preferred = max(10, min(40, width // 28))
    top_margin = 5
    bottom_margin = 5
    gap = 5 if show_filename and show_timecode else 0
    font = None
    lines: list[str] = []
    line_boxes: list[tuple[int, int, int, int]] = []
    tc_font = None
    tc_box = (0, 0, 0, 0)

    for size in range(preferred, 7, -1):
        candidate = ImageFont.truetype(str(font_path), size=size, index=0)
        if show_filename:
            _font_supports(candidate, name, font_path, size)
            candidate_lines = _wrap_text(name, draw, candidate, max_width)
            candidate_boxes = [draw.textbbox((0, 0), line, font=candidate, stroke_width=0) for line in candidate_lines]
            name_height = sum(max(0, box[3] - box[1]) for box in candidate_boxes) + max(0, len(candidate_boxes) - 1) * 2
        else:
            candidate_lines, candidate_boxes, name_height = [], [], 0
        if show_timecode:
            candidate_tc = ImageFont.truetype(str(font_path), max(10, min(size, strip_height // 4)), index=0)
            candidate_tc_box = draw.textbbox((0, 0), "TC 00:00:00;00", font=candidate_tc, stroke_width=0)
            tc_height = max(0, candidate_tc_box[3] - candidate_tc_box[1])
        else:
            candidate_tc, candidate_tc_box, tc_height = None, (0, 0, 0, 0), 0
        if top_margin + name_height + gap + tc_height + bottom_margin <= strip_height:
            font, lines, line_boxes = candidate, candidate_lines, candidate_boxes
            tc_font, tc_box = candidate_tc, candidate_tc_box
            break
    if font is None:
        raise ValueError("selected burn-in text does not fit the strip without clipping")

    cursor = top_margin
    name_max_w = 0
    for line_index, (line, box) in enumerate(zip(lines, line_boxes)):
        height = max(0, box[3] - box[1])
        name_max_w = max(name_max_w, max(0, box[2] - box[0]))
        draw.text((side_margin - box[0], cursor - box[1]), line, font=font, fill=FILENAME_COLOR, stroke_width=0)
        cursor += height + (2 if line_index + 1 < len(lines) else 0)
    name_end = cursor
    if show_filename and show_timecode:
        cursor += gap
    static = base
    if show_timecode:
        tc_height = tc_box[3] - tc_box[1]
        tc_top = strip_height - bottom_margin - tc_height
        tc_x = side_margin - tc_box[0]
        tc_y = tc_top - tc_box[1]
    else:
        tc_x = tc_y = 0
        tc_top = 0
        tc_height = 0

    measured_boxes = []
    if show_filename and lines and name_max_w > 0:
        nx0 = max(0, side_margin - 2)
        ny0 = max(0, top_margin - 2)
        nx1 = min(width, side_margin + name_max_w + 2)
        ny1 = min(strip_height, name_end + 2)
        nw, nh = nx1 - nx0, ny1 - ny0
        name_cells = []
        cy_line = top_margin
        for line_index, (line, box) in enumerate(zip(lines, line_boxes)):
            lh = max(1, box[3] - box[1])
            lx_base = side_margin - box[0]
            for ci, ch in enumerate(line):
                cx0 = max(0, int(round(lx_base + font.getlength(line[:ci]) - nx0)))
                cw = max(2, int(round(font.getlength(ch) + 0.5)))
                if cx0 + cw > nw:
                    cw = max(1, nw - cx0)
                cy0 = max(0, cy_line - ny0)
                ch_h = min(nh - cy0, lh + 2)
                name_cells.append({"ch": ch, "x": cx0, "y": cy0, "w": cw, "h": max(1, ch_h)})
            cy_line += max(0, box[3] - box[1]) + (2 if line_index + 1 < len(lines) else 0)
        measured_boxes.append({"id": "clip_name", "field": "clip_name", "text": name, "x": nx0, "y": ny0, "w": nw, "h": nh, "cells": name_cells})
    if show_timecode:
        tc_w = max(1, tc_box[2] - tc_box[0])
        tx0 = max(0, side_margin - 2)
        ty0 = max(0, tc_top - 2)
        tx1 = min(width, side_margin + tc_w + 2)
        ty1 = min(strip_height, tc_top + max(1, tc_height) + 2)
        tw, th = tx1 - tx0, ty1 - ty0
        digit_w = max(2, int(round(max(tc_font.getlength(d) for d in "0123456789") + 0.5)))
        digit_templates = {}
        for d in "0123456789":
            tpl = Image.new("RGBA", (digit_w, th), BACKGROUND)
            ImageDraw.Draw(tpl).text((0, tc_y - ty0), d, font=tc_font, fill=TIMECODE_COLOR, stroke_width=0)
            digit_templates[d] = tpl

        def tc_cells_fn(index: int) -> tuple[str, list[dict]]:
            full_s = "TC " + _frame_tc(tc, rate, index, drop)
            cells = []
            for ci, ch in enumerate(full_s):
                cx0 = max(0, int(round(tc_x + tc_font.getlength(full_s[:ci]) - tx0)))
                cw = digit_w if ch.isdigit() else max(2, int(round(tc_font.getlength(ch) + 0.5)))
                if cx0 + cw > tw:
                    cw = max(1, tw - cx0)
                cells.append({"ch": ch, "x": cx0, "y": 0, "w": cw, "h": th})
            return full_s, cells

        measured_boxes.append({
            "id": "source_tc", "field": "source_tc", "text": "TC " + tc,
            "x": tx0, "y": ty0, "w": tw, "h": th,
            "cells_fn": tc_cells_fn, "digit_templates": digit_templates,
        })

    def frame(index: int) -> bytes:
        image = static.copy()
        if show_timecode:
            ImageDraw.Draw(image).text((tc_x, tc_y), "TC " + _frame_tc(tc, rate, index, drop), font=tc_font, fill=TIMECODE_COLOR, stroke_width=0)
        return image.tobytes()

    frame.boxes = measured_boxes
    return frame, strip_height


def _chunk(tag: bytes, payload: bytes) -> bytes:
    body = tag + payload
    return struct.pack(">I", len(payload)) + body + struct.pack(">I", binascii.crc32(body) & 0xffffffff)


def _png(path: Path, pixels: bytes, width: int, height: int) -> None:
    image = Image.frombytes("RGBA", (width, height), pixels)
    with path.open("xb") as out:
        image.save(out, format="PNG", compress_level=1)


def write_burnin_sequence(directory: Path, *, width: int, height: int, filename: str, tc: str, fps: str, frame_count: int, drop: bool = False) -> None:
    """Explicit small lab fallback; the encode runner uses the streaming renderer."""
    if frame_count > 3000:
        raise ValueError("PNG fallback is limited to 3000 frames")
    directory.mkdir(parents=True, exist_ok=False)
    renderer, strip_height = make_caption_renderer(width=width, filename=filename, tc=tc, fps=fps, drop=drop, strip_height=min(height, STRIP_HEIGHT))
    for frame in range(frame_count):
        _png(directory / f"burnin_{frame:06d}.png", renderer(frame), width, strip_height)
