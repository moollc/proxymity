"""Burn-in styles: a layout (fields placed on the frame) drawn by Proxymity's own renderer.

A layout is plain data, so it can be stored in the run's spec, shown in a preview and drawn identically by the encoder, the QA
check and the window. It follows the same model as DaVinci Resolve's Data Burn-In presets (position as a fraction of the
frame, font size as a fraction of the frame height, foreground / background colour, background opacity, left/centre/right
alignment), so a Resolve preset can be turned into a layout later without changing the renderer.

  item = {'field', 'x', 'y', 'align', 'size', 'fg', 'bg', 'opacity', 'prefix', 'text'}
  x, y     anchor as a fraction of the frame width / height (y is the TOP of the text box)
  align    'left' | 'center' | 'right': which edge of the box x refers to
  size     font height as a fraction of the frame height
  opacity  background box opacity (0 = no box); the text itself is always fully opaque

The classic style is the original bottom strip (burnin.py) and stays the default.
"""
from __future__ import annotations

import copy
import os
from fractions import Fraction
from pathlib import Path
from typing import Any
import unicodedata

from PIL import Image, ImageDraw, ImageFont

from . import burnin as classic
from .common import StageError

CLASSIC = 'classic'
# field -> (group, changes every frame).
FIELDS: dict[str, tuple[str, bool]] = {
    'clip_name': ('name', False),
    'source_tc': ('tc', True),
    'source_frame': ('frame', True),
    'frame_rate': ('rate', False),
    'resolution': ('res', False),
    'custom': ('custom', False),
    **{field: ('metadata', False) for field in ('scene', 'take', 'shot', 'angle', 'camera', 'date_recorded', 'file_path', 'synced_audio_name')},
}
ALIGNS = ('left', 'center', 'right')
MIN_PX = 8


def _item(field: str, x: float, y: float, align: str, size: float, *, prefix: str = '', text: str = '', opacity: float = 0.55,
          fg: tuple = (1, 1, 1), bg: tuple = (0, 0, 0)) -> dict[str, Any]:
    return {'field': field, 'x': x, 'y': y, 'align': align, 'size': size, 'fg': list(fg), 'bg': list(bg), 'opacity': opacity,
            'prefix': prefix, 'text': text}


PRESETS: dict[str, dict[str, Any]] = {
    CLASSIC: {'label': 'Proxymity strip (classic)', 'items': None},
    'dailies': {'label': 'Dailies: name, timecode, frame', 'items': [
        _item('clip_name', 0.015, 0.025, 'left', 0.036),
        _item('frame_rate', 0.985, 0.025, 'right', 0.030),
        _item('custom', 0.015, 0.085, 'left', 0.028),
        _item('resolution', 0.985, 0.085, 'right', 0.028),
        _item('source_tc', 0.015, 0.905, 'left', 0.048, prefix='TC '),
        _item('source_frame', 0.985, 0.915, 'right', 0.036, prefix='FR '),
    ]},
    'minimal': {'label': 'Minimal: name and timecode, bottom row', 'items': [
        _item('custom', 0.015, 0.025, 'left', 0.028, opacity=0.45),
        _item('resolution', 0.985, 0.025, 'right', 0.028, opacity=0.45),
        _item('clip_name', 0.015, 0.925, 'left', 0.032, opacity=0.45),
        _item('source_tc', 0.985, 0.925, 'right', 0.032, opacity=0.45),
    ]},
    'resolve_like': {'label': 'Resolve look: timecode, name, frame along the bottom', 'items': [
        _item('custom', 0.021, 0.025, 'left', 0.028, opacity=0.5),
        _item('resolution', 0.977, 0.025, 'right', 0.028, opacity=0.5),
        _item('source_tc', 0.021, 0.889, 'left', 0.046, opacity=0.5),
        _item('clip_name', 0.5, 0.889, 'center', 0.046, opacity=0.5),
        _item('source_frame', 0.977, 0.889, 'right', 0.046, opacity=0.5),
    ]},
}
ORDER = (CLASSIC, 'dailies', 'minimal', 'resolve_like')

_FIELD_SPECS = (
    ('burnname', 'Source filename', 'toggle', None, 'clip_name'),
    ('burntc', 'Source TC', 'toggle', None, 'source_tc'),
    ('burn_frame', 'Frame number', 'toggle', None, 'source_frame'),
    ('burn_rate', 'Frame rate', 'toggle', None, 'frame_rate'),
    ('burn_res', 'Resolution', 'toggle', None, 'resolution'),
    ('burn_custom', 'Custom text', 'text', 60, 'custom'),
)


def options() -> list[dict[str, str]]:
    return [{'id': key, 'label': PRESETS[key]['label']} for key in ORDER]


def burnin_fields(style_id: str) -> list[dict[str, Any]]:
    layout = layout_for(validate_style(style_id))
    present = {'clip_name', 'source_tc'} if layout is None else {it['field'] for it in layout['items']}
    out = []
    for fid, label, kind, limit, field_name in _FIELD_SPECS:
        entry: dict[str, Any] = {'id': fid, 'label': label, 'kind': kind, 'applies': field_name in present}
        if limit is not None:
            entry['max'] = limit
        out.append(entry)
    return out


def validate_style(value: Any) -> str:
    if type(value) is not str or value not in PRESETS:
        raise StageError('Burn-in style must be one of the offered styles')
    return value


def validate_style_reference(value: Any) -> str:
    """Validate a built-in or opaque saved user ID; the backend checks existence."""
    if isinstance(value, str) and value.startswith('user:'):
        import uuid
        try:
            if str(uuid.UUID(value[5:])) == value[5:]:
                return value
        except ValueError:
            pass
    return validate_style(value)


def layout_for(style_id: str) -> dict[str, Any] | None:
    """The layout of a built-in style as plain data (None = the classic strip)."""
    style_id = validate_style(style_id)
    items = PRESETS[style_id]['items']
    if items is None:
        return None
    return {'id': style_id, 'name': PRESETS[style_id]['label'], 'items': copy.deepcopy(items)}


def validate_layout(layout: Any) -> dict[str, Any]:
    if not isinstance(layout, dict) or not isinstance(layout.get('items'), list):
        raise StageError('burn-in layout has no items')
    notes = layout.get('notes', [])
    if not isinstance(notes, list) or any(type(n) is not str or len(n) > 1000 for n in notes) or len(notes) > 256:
        raise StageError('burn-in layout notes are invalid')
    for item in layout['items']:
        if not isinstance(item, dict) or item.get('field') not in FIELDS:
            raise StageError('burn-in layout item has an unknown field')
        if item.get('align') not in ALIGNS:
            raise StageError('burn-in layout item has a bad alignment')
        for key, low, high in (('x', 0, 1), ('y', 0, 1), ('size', 0, 0.2), ('opacity', 0, 1)):
            value = item.get(key)
            if type(value) not in (int, float) or not low <= value <= high or (key == 'size' and value == 0):
                raise StageError(f'burn-in layout item {key} is out of range')
        for key in ('fg', 'bg'):
            value = item.get(key)
            if not (isinstance(value, list) and len(value) == 3 and all(type(c) in (int, float) and 0 <= c <= 1 for c in value)):
                raise StageError(f'burn-in layout item {key} is not a colour')
        if set(item) - {'field', 'x', 'y', 'align', 'size', 'fg', 'bg', 'opacity', 'prefix', 'text', 'font', 'frame_origin', 'literal_text'}:
            raise StageError('burn-in layout item has unknown properties')
        if item.get('frame_origin', 'index') not in ('index', 'timecode') or type(item.get('literal_text', False)) is not bool:
            raise StageError('burn-in layout item has invalid field semantics')
        if type(item.get('font', '')) is not str or len(item.get('font', '')) > 200 or any(c in item.get('font', '') for c in '/\\'):
            raise StageError('burn-in font must be a family name')
        if type(item.get('prefix', '')) is not str or type(item.get('text', '')) is not str:
            raise StageError('burn-in layout item text must be text')
        if len(item.get('prefix', '')) > 200 or len(item.get('text', '')) > 200:
            raise StageError('burn-in text and prefix must be at most 200 characters')
    return layout


class Overlay:
    """The picture to lay over the video: where it goes (x, y, w, h in output pixels) and one RGBA frame per video frame."""

    def __init__(self, x: int, y: int, w: int, h: int, frame, layout: dict[str, Any] | None,
                 notes: list[str] | None = None, boxes: list[dict[str, Any]] | None = None, font_paths: list[str] | None = None):
        self.x, self.y, self.w, self.h, self.frame, self.layout = x, y, w, h, frame, layout
        self.notes = list(notes or [])
        self.boxes = list(boxes or [])
        self.font_paths = list(font_paths or [])

    def image(self, index: int) -> Image.Image:
        return Image.frombytes('RGBA', (self.w, self.h), bytes(self.frame(index)))

    def paste_onto(self, base: Image.Image, index: int, scale: float = 1.0) -> Image.Image:
        """Composite frame `index` onto an RGBA image that is `scale` times the output size."""
        overlay = self.image(index)
        x, y = self.x, self.y
        if abs(scale - 1) > 1e-6:
            overlay = overlay.resize((max(2, round(self.w * scale)), max(2, round(self.h * scale))), Image.LANCZOS)
            x, y = round(x * scale), round(y * scale)
        if self.layout is None:                       # the classic strip always sits on the bottom edge
            y = base.height - overlay.height
        base.alpha_composite(overlay, (x, max(0, min(y, base.height - overlay.height))))
        return base


def _rate_text(rate: Fraction) -> str:
    value = float(rate)
    return f'{value:.3f}'.rstrip('0').rstrip('.') + ' fps'


def _width(font: ImageFont.FreeTypeFont, text: str, digit: float) -> float:
    return sum(digit if ch.isdigit() else font.getlength(ch) for ch in text)


def _draw_fixed(draw: ImageDraw.ImageDraw, x: float, y: float, text: str, font, fill, digit: float) -> None:
    """Digits share one advance, so a running timecode never jitters."""
    for ch in text:
        draw.text((x, y), ch, font=font, fill=fill)
        x += digit if ch.isdigit() else font.getlength(ch)


def _font_for(family: str) -> tuple[Path, str | None]:
    # Restrict lookup to OS font directories; never interpret a family as a path.
    from . import osdeps
    roots = ([Path.home() / 'AppData/Local/Microsoft/Windows/Fonts', Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Fonts']
             if osdeps.IS_WINDOWS else [Path.home() / 'Library/Fonts', Path('/Library/Fonts'), Path('/System/Library/Fonts'), Path('/System/Library/Fonts/Supplemental')])
    candidates = list(osdeps.font_candidates())
    if family:
        for root in roots:
            if root.is_dir():
                candidates.extend(p for p in root.iterdir() if p.suffix.lower() in ('.ttf', '.otf', '.ttc'))
        for path in candidates:
            if not path.is_file():
                continue
            try:
                actual = ImageFont.truetype(str(path), 16).getname()[0]
                if actual.casefold() == family.casefold():
                    return path, None
            except (OSError, ValueError):
                continue
    fallback = classic._font_path()
    return fallback, (f'Font {family!r} unavailable; substituted {fallback.name}' if family else None)


def _measure(font_path: Path, px: int, text: str, it: dict[str, Any], width: int, height: int) -> dict[str, Any]:
    font = ImageFont.truetype(str(font_path), px, index=0)
    digit = max(font.getlength(str(d)) for d in range(10))
    padx, pady = round(px * 0.24), round(px * 0.09)
    box_w = round(_width(font, text, digit)) + 2 * padx
    ascent, descent = font.getmetrics()
    box_h = ascent + descent + 2 * pady
    ax = it['x'] * width
    left = ax if it['align'] == 'left' else (ax - box_w / 2 if it['align'] == 'center' else ax - box_w)
    bx = int(max(0, min(width - box_w, round(left))))
    by = int(max(0, min(height - box_h, round(it['y'] * height))))
    return {'font': font, 'digit': digit, 'px': px, 'padx': padx, 'pady': pady, 'bx': bx, 'by': by, 'bw': box_w, 'bh': box_h}


def _clusters(text: str) -> list[str]:
    """Split text into user-perceived clusters without breaking combining marks or ZWJ emoji sequences."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        buf = [text[i]]
        i += 1
        while i < n:
            ch = text[i]
            if unicodedata.category(ch).startswith('M'):
                buf.append(ch)
                i += 1
            elif ch == '\u200d' and i + 1 < n:
                buf.append(ch)
                i += 1
                buf.append(text[i])
                i += 1
            elif buf[-1] == '\u200d':
                buf.append(ch)
                i += 1
            else:
                break
        out.append(''.join(buf))
    return out


def _shorten_name(body: str, prefix: str, font: ImageFont.FreeTypeFont, digit: float, padx: int, max_w: int) -> str | None:
    if round(_width(font, prefix + body, digit)) + 2 * padx <= max_w:
        return body
    clusters = _clusters(body)
    tail_len = min(len(clusters) - 1, max(4, min(10, len(clusters) // 4)))
    if tail_len < 1 or len(clusters) < 3:
        return None
    tail = ''.join(clusters[-tail_len:])
    lo, hi, best = 1, len(clusters) - tail_len - 1, None
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = ''.join(clusters[:mid]) + '\u2026' + tail
        if round(_width(font, prefix + cand, digit)) + 2 * padx <= max_w:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _classic_strip_height(height: int) -> int:
    return min(height, max(32, min(max(64, round(0.06 * height)), round(0.12 * height))))


def build_overlay(style, *, width: int, height: int, filename: str, tc: str, fps: str, drop: bool = False, show_name: bool = True,
                  show_tc: bool = True, show_frame: bool = True, show_rate: bool = True, show_res: bool | None = None,
                  custom_text: str | None = None, source_size: tuple[int, int] | None = None, frame_count: int | None = None,
                  metadata: dict[str, Any] | None = None) -> Overlay:
    """style: None / 'classic' (the strip), a built-in style id, or a layout dict. Raises ValueError/RuntimeError when the text
    cannot be drawn safely (the callers turn that into their usual 'burn-in text cannot be rendered safely')."""
    if isinstance(style, str):
        style = layout_for(style)
    if style is None:
        strip = _classic_strip_height(height)
        frame, strip_h = classic.make_caption_renderer(width=width, filename=filename, tc=tc, fps=fps, drop=drop, strip_height=strip,
                                                       show_filename=show_name, show_timecode=show_tc)
        return Overlay(0, height - strip_h, width, strip_h, frame, None, boxes=getattr(frame, 'boxes', []), font_paths=[str(classic._font_path().resolve())] if show_name or show_tc else [])
    try:
        layout = validate_layout(style)
    except StageError as exc:
        raise ValueError(str(exc)) from exc
    if width < 32 or height < 32:
        raise ValueError('burn-in geometry is too small')
    is_builtin = layout.get('id') in PRESETS
    res_on = (not is_builtin) if show_res is None else bool(show_res)
    rate = Fraction(fps)
    flags = {'name': bool(show_name), 'tc': bool(show_tc), 'frame': bool(show_frame), 'rate': bool(show_rate),
             'res': res_on, 'custom': True, 'metadata': True}
    visible = [it for it in layout['items'] if flags[FIELDS[it['field']][0]]]
    if any(it['field'] == 'source_tc' for it in visible):
        classic._parse_timecode(tc, rate, drop)
    elif any(it['field'] == 'source_frame' for it in visible):
        classic._nominal_rate(rate)
    notes: list[str] = list(layout.get('notes', []))
    metadata = metadata if metadata is not None else layout.get('metadata', {})
    if not isinstance(metadata, dict):
        raise ValueError('invalid burn-in metadata')
    frame_base = 0
    if any(it.get('frame_origin') == 'timecode' for it in visible if it['field'] == 'source_frame'):
        hh, mm, ss, ff = classic._parse_timecode(tc, rate, drop)
        nominal = classic._nominal_rate(rate)
        frame_base = ((hh * 3600 + mm * 60 + ss) * nominal) + ff
        if drop:
            minutes = hh * 60 + mm
            frame_base -= (4 if nominal == 60 else 2) * (minutes - minutes // 10)
    digits = max(4, len(str(max(0, frame_base + (frame_count or 100000) - 1))))
    missing_metadata = []
    sep = ';' if drop else ':'
    items_data: list[dict[str, Any]] = []
    for it in visible:
        field = it['field']
        dynamic = FIELDS[field][1]
        if field == 'clip_name':
            body = Path(filename).name if filename else ''
            if not body:
                continue
        elif field == 'frame_rate':
            body = _rate_text(rate)
        elif field == 'resolution':
            if not source_size:
                continue
            body = f'{int(source_size[0])}x{int(source_size[1])}'
        elif FIELDS[field][0] == 'metadata':
            body = str(metadata.get(field) or '')
            if not body:
                if field not in missing_metadata:
                    missing_metadata.append(field)
                continue
        elif field == 'custom':
            raw_custom = (it.get('text', '') if it.get('literal_text') or it.get('text', '') or custom_text is None else custom_text).strip()
            if not raw_custom:
                continue
            body = raw_custom
        elif field == 'source_tc':
            body = f'00:00:00{sep}00'          # widest string, for the box
        else:
            body = '0' * digits
        prefix = it.get('prefix') or ''
        text = prefix + body
        font_path, font_note = _font_for(it.get('font', ''))
        if font_note and font_note not in notes:
            notes.append(font_note)
        px = max(MIN_PX, round(it['size'] * height))
        if field != 'clip_name':
            while True:
                m = _measure(font_path, px, text, it, width, height)
                if m['bw'] <= width - 2 or px <= MIN_PX:
                    break
                px -= 1
            if m['bw'] > width:
                raise ValueError('selected burn-in text does not fit the frame without clipping')
        else:
            m = _measure(font_path, px, text, it, width, height)
        items_data.append({'it': it, 'field': field, 'dynamic': dynamic, 'body': body, 'text': text, 'prefix': prefix, 'font_path': font_path, 'initial_bx': m['bx'], 'initial_by': m['by'], **m})
    if missing_metadata:
        notes.append('Missing clip metadata: ' + ', '.join(missing_metadata))
    if not items_data:
        blank = bytes(2 * 2 * 4)
        return Overlay(0, 0, 2, 2, lambda index: blank, layout, notes=notes)

    # Group into rows (items sharing the same normalized anchor row) and lay out without overlap.
    items_data.sort(key=lambda p: (p['it']['y'], p['it']['x']))
    rows: list[list[dict[str, Any]]] = []
    for p in items_data:
        if rows and abs(p['it']['y'] - rows[-1][0]['it']['y']) <= 0.02:
            rows[-1].append(p)
        else:
            rows.append([p])

    gap = max(4, round(0.01 * width))
    final_rows: list[list[dict[str, Any]]] = []
    for row in rows:
        row.sort(key=lambda p: (p['it']['x'], {'left': 0, 'center': 1, 'right': 2}[p['it']['align']]))
        others = [p for p in row if p['field'] != 'clip_name']
        while len(others) > 1:
            total_w = sum(p['bw'] for p in others) + gap * (len(others) - 1)
            if total_w <= width:
                break
            if any(p['px'] > MIN_PX for p in others):
                for p in row:
                    if p['px'] > MIN_PX:
                        p['px'] -= 1
                        p.update(_measure(p['font_path'], p['px'], p['text'], p['it'], width, height))
            else:
                raise ValueError('selected burn-in text does not fit the frame without clipping')

        # Clamp/resolve overlaps among non-name items on the row.
        for i in range(1, len(others)):
            prev, cur = others[i - 1], others[i]
            if prev['bx'] + prev['bw'] + gap > cur['bx']:
                cur['bx'] = prev['bx'] + prev['bw'] + gap
        if others and others[-1]['bx'] + others[-1]['bw'] > width:
            overflow = others[-1]['bx'] + others[-1]['bw'] - width
            others[-1]['bx'] -= overflow
            for i in range(len(others) - 2, -1, -1):
                if others[i]['bx'] + others[i]['bw'] + gap > others[i + 1]['bx']:
                    others[i]['bx'] = others[i + 1]['bx'] - gap - others[i]['bw']
            if others[0]['bx'] < 0:
                raise ValueError('selected burn-in text does not fit the frame without clipping')

        # Place clip_name in its free horizontal slot on this row, shortening with middle ellipsis if needed.
        # If neighbours squeeze clip_name below a readable font size, promote it to its own full-width row.
        promoted_before: list[list[dict[str, Any]]] = []
        promoted_after: list[list[dict[str, Any]]] = []
        kept: list[dict[str, Any]] = []
        for idx, p in enumerate(row):
            if p['field'] != 'clip_name':
                kept.append(p)
                continue
            nominal_px = max(MIN_PX, round(p['it']['size'] * height))
            readable_px = max(MIN_PX if width < 480 else 12, round(0.6 * nominal_px))
            left_bound = (row[idx - 1]['bx'] + row[idx - 1]['bw'] + gap) if idx > 0 else 0
            right_bound = (row[idx + 1]['bx'] - gap) if idx + 1 < len(row) else width
            avail_w = right_bound - left_bound
            short = None
            if avail_w > 0:
                while True:
                    short = _shorten_name(p['body'], p['prefix'], p['font'], p['digit'], p['padx'], avail_w)
                    if short is not None:
                        break
                    if p['px'] > readable_px:
                        p['px'] -= 1
                        p.update(_measure(p['font_path'], p['px'], p['prefix'] + p['body'], p['it'], width, height))
                    else:
                        break
            if short is None and len(row) > 1:
                # Promote clip_name to its own full-width row at nominal size, then shorten only if wider than frame.
                p.update(_measure(p['font_path'], nominal_px, p['prefix'] + p['body'], p['it'], width, height))
                while True:
                    short = _shorten_name(p['body'], p['prefix'], p['font'], p['digit'], p['padx'], width)
                    if short is not None:
                        break
                    if p['px'] > MIN_PX:
                        p['px'] -= 1
                        p.update(_measure(p['font_path'], p['px'], p['prefix'] + p['body'], p['it'], width, height))
                    else:
                        raise ValueError('selected burn-in text does not fit the frame without clipping')
                if short != p['body']:
                    notes.append(f'clip_name shortened to "{short}"')
                    p['body'] = short
                    p['text'] = p['prefix'] + short
                    p.update(_measure(p['font_path'], p['px'], p['text'], p['it'], width, height))
                p['bx'] = int(max(0, min(width - p['bw'], p['bx'])))
                if p['it']['y'] >= 0.5:
                    promoted_before.append([p])
                else:
                    promoted_after.append([p])
                continue
            if short is None:
                raise ValueError('selected burn-in text does not fit the frame without clipping')
            if short != p['body']:
                notes.append(f'clip_name shortened to "{short}"')
                p['body'] = short
                p['text'] = p['prefix'] + short
                p.update(_measure(p['font_path'], p['px'], p['text'], p['it'], width, height))
            p['bx'] = int(max(left_bound, min(right_bound - p['bw'], p['bx'])))
            kept.append(p)

        if kept:
            row_bottom = min(height, max(p['by'] + p['bh'] for p in kept))
            for p in kept:
                p['by'] = max(0, row_bottom - p['bh'])
        for nr in promoted_before:
            anchor_top = min(p['by'] for p in kept) if kept else round(nr[0]['it']['y'] * height)
            nr[0]['by'] = max(0, anchor_top - 2 - nr[0]['bh'])
            final_rows.append(nr)
        if kept:
            final_rows.append(kept)
        for nr in promoted_after:
            anchor_bottom = max(p['by'] + p['bh'] for p in kept) if kept else round(nr[0]['it']['y'] * height)
            nr[0]['by'] = min(height - nr[0]['bh'], anchor_bottom + 2)
            final_rows.append(nr)
    rows = final_rows

    # Ensure rows do not overlap vertically.
    for i in range(1, len(rows)):
        prev_bottom = max(p['by'] + p['bh'] for p in rows[i - 1])
        cur_top = min(p['by'] for p in rows[i])
        if cur_top < prev_bottom + 2:
            shift = (prev_bottom + 2) - cur_top
            cur_bottom = max(p['by'] + p['bh'] for p in rows[i])
            if cur_bottom + shift <= height:
                for p in rows[i]:
                    p['by'] += shift
            else:
                up = shift
                for p in rows[i - 1]:
                    p['by'] = max(0, p['by'] - up)
                new_prev_bottom = max(p['by'] + p['bh'] for p in rows[i - 1])
                if min(p['by'] for p in rows[i]) < new_prev_bottom + 2:
                    raise ValueError('selected burn-in text does not fit the frame without clipping')

    placed = [p for row in rows for p in row]
    for p in placed:
        if p['bx'] != p['initial_bx'] or p['by'] != p['initial_by']:
            notes.append(f"{p['field']} repositioned to fit without overlap")
        classic._font_supports(p['font'], p['text'] if not p['dynamic'] else p['text'] + '0123456789:;', p['font_path'], p['px'])

    x0 = min(p['bx'] for p in placed) // 2 * 2
    y0 = min(p['by'] for p in placed) // 2 * 2
    x1 = min(width, (max(p['bx'] + p['bw'] for p in placed) + 1) // 2 * 2)
    y1 = min(height, (max(p['by'] + p['bh'] for p in placed) + 1) // 2 * 2)
    band_w, band_h = x1 - x0, y1 - y0
    base = Image.new('RGBA', (band_w, band_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(base)
    boxes: list[dict[str, Any]] = []
    def _fixed_cells(shown: str, font_obj, digit_adv: float, padx: int, bw: int, bh: int) -> list[dict[str, Any]]:
        cells: list[dict[str, Any]] = []
        cx = float(padx)
        for ch in shown:
            adv = digit_adv if ch.isdigit() else font_obj.getlength(ch)
            x0c = max(0, int(round(cx)))
            cw = max(2, int(round(adv + 0.5)))
            if x0c + cw > bw:
                cw = max(1, bw - x0c)
            cells.append({'ch': ch, 'x': x0c, 'y': 0, 'w': cw, 'h': bh})
            cx += adv
        return cells

    def _frame_number(p, index):
        if p['it'].get('frame_origin') == 'timecode':
            return str(index + frame_base)
        return f'{index:0{digits}d}'[-digits:]

    for p in placed:
        it = p['it']
        rgb_bg = tuple(round(c * 255) for c in it['bg'])
        p['fg_rgba'] = tuple(round(c * 255) for c in it['fg']) + (255,)
        p['bg_rgba'] = rgb_bg + (round(it['opacity'] * 255),)
        p['rx'], p['ry'] = p['bx'] - x0, p['by'] - y0
        box_entry: dict[str, Any] = {'id': p['field'], 'field': p['field'], 'text': p['text'], 'px': p['px'], 'x': p['rx'], 'y': p['ry'], 'w': p['bw'], 'h': p['bh']}
        if p['dynamic']:
            dw = max(2, int(round(p['digit'] + 0.5)))
            tpls: dict[str, Image.Image] = {}
            for d in '0123456789':
                tpl = Image.new('RGBA', (dw, p['bh']), p['bg_rgba'])
                ImageDraw.Draw(tpl).text((0, p['pady']), d, font=p['font'], fill=p['fg_rgba'])
                tpls[d] = tpl
            box_entry['digit_templates'] = tpls
            if p['field'] == 'source_tc':
                def _mk_tc_fn(p_ref=p):
                    return lambda index: (
                        p_ref['prefix'] + classic._frame_tc(tc, rate, index, drop),
                        _fixed_cells(p_ref['prefix'] + classic._frame_tc(tc, rate, index, drop), p_ref['font'], p_ref['digit'], p_ref['padx'], p_ref['bw'], p_ref['bh']),
                    )
                box_entry['cells_fn'] = _mk_tc_fn()
            else:
                def _mk_fr_fn(p_ref=p):
                    return lambda index: (
                        p_ref['prefix'] + _frame_number(p_ref, index),
                        _fixed_cells(p_ref['prefix'] + _frame_number(p_ref, index), p_ref['font'], p_ref['digit'], p_ref['padx'], p_ref['bw'], p_ref['bh']),
                    )
                box_entry['cells_fn'] = _mk_fr_fn()
        else:
            box_entry['cells'] = _fixed_cells(p['text'], p['font'], p['digit'], p['padx'], p['bw'], p['bh'])
        boxes.append(box_entry)
        draw.rectangle((p['rx'], p['ry'], p['rx'] + p['bw'] - 1, p['ry'] + p['bh'] - 1), fill=p['bg_rgba'])
        if not p['dynamic']:
            draw.text((p['rx'] + p['padx'], p['ry'] + p['pady']), p['text'], font=p['font'], fill=p['fg_rgba'])
    base_bytes = base.tobytes()
    dynamics = [p for p in placed if p['dynamic']]
    if not dynamics:
        return Overlay(x0, y0, band_w, band_h, lambda index: base_bytes, layout, notes=notes, boxes=boxes, font_paths=sorted({str(p['font_path'].resolve()) for p in placed}))

    def frame(index: int) -> bytes:
        buf = bytearray(base_bytes)
        for p in dynamics:
            if p['field'] == 'source_tc':
                shown = p['prefix'] + classic._frame_tc(tc, rate, index, drop)
            else:
                shown = p['prefix'] + _frame_number(p, index)
            tile = Image.new('RGBA', (p['bw'], p['bh']), p['bg_rgba'])
            _draw_fixed(ImageDraw.Draw(tile), p['padx'], p['pady'], shown, p['font'], p['fg_rgba'], p['digit'])
            raw = tile.tobytes()
            row_bytes = p['bw'] * 4
            for r in range(p['bh']):
                off = ((p['ry'] + r) * band_w + p['rx']) * 4
                buf[off:off + row_bytes] = raw[r * row_bytes:(r + 1) * row_bytes]
        return bytes(buf)

    return Overlay(x0, y0, band_w, band_h, frame, layout, notes=notes, boxes=boxes, font_paths=sorted({str(p['font_path'].resolve()) for p in placed}))
