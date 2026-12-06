"""Read Resolve 21 burn-in XML without mutating Resolve or guessing field types."""
from __future__ import annotations

import math
import re
import struct
import xml.etree.ElementTree as ET
from typing import Any

from .burnin_layout import FIELDS, validate_layout
from .common import StageError

MAX_XML = 1024 * 1024
MAX_ITEMS = 128
CHOICES = [*FIELDS, 'omit']
LEGACY_CHOICES = ['clip_name', 'source_tc', 'source_frame', 'frame_rate', 'resolution', 'custom', 'omit']
# Verified with the controlled Resolve 21.2 one-field exports in the parity evidence folder.
TYPE_TABLE = {
    1: ('Record Timecode', None, 'type-probe/bit-00.png'),
    2: ('Record Frame Number', None, 'type-probe/bit-01.png'),
    4: ('Source Timecode', 'source_tc', 'type-probe/bit-02.png'),
    8: ('Source Frame Number', 'source_frame', 'type-probe/bit-03.png'),
    32: ('Source File Path', 'file_path', 'type-probe/bit-05.png'),
    128: ('Custom Text', 'custom', 'type-probe/custom-text-grid.png'),
    256: ('Source Clip Name', 'clip_name', 'type-probe/bit-08.png'),
    2048: ('Scene', 'scene', 'type-probe/bit-11.png'),
    4096: ('Take', 'take', 'type-probe/bit-12.png'),
    8192: ('Shot', 'shot', 'type-probe/bit-13.png'),
    16384: ('Angle', 'angle', 'type-probe/bit-14.png'),
    65536: ('Date Recorded', 'date_recorded', 'type-probe/bit-16.png'),
    262144: ('Audio Timecode', None, 'type-probe/bit-18.png'),
    524288: ('Camera #', 'camera', 'type-probe/bit-19.png'),
    33554432: ('Synced Audio File Name', 'synced_audio_name', 'type-probe/bit-25.png'),
    67108864: ('Synced Audio Timecode', None, 'type-probe/bit-26.png'),
}


def parse_xml(data: bytes, mappings: dict[str, str] | None = None, *, auto_types: bool = True) -> dict[str, Any]:
    if not isinstance(data, bytes) or len(data) > MAX_XML:
        raise StageError('Resolve preset is too large or is not bytes')
    if re.search(br'<!\s*(?:DOCTYPE|ENTITY)', data, re.I) or b'\x00' in data:
        raise StageError('Resolve preset contains unsupported XML declarations or encoding')
    try:
        root = ET.fromstring(data)
    except (ET.ParseError, ValueError) as exc:
        raise StageError('Invalid Resolve preset XML') from exc
    if root.tag != 'FontRenderItemVec':
        raise StageError('Not a Resolve burn-in preset')
    containers = root.findall('InheritedCollection')
    if len(containers) != 1:
        raise StageError('Resolve preset has an invalid collection')
    nodes = containers[0].findall('./Element/FontRenderItem')
    if len(nodes) > MAX_ITEMS or len(nodes) != len(containers[0]):
        raise StageError('Resolve preset has unsupported collection items')
    maps = mappings or {}
    if not isinstance(maps, dict) or any(not isinstance(k, str) or not k.isdecimal() or str(int(k)) != k or int(k) >= len(nodes) or v not in CHOICES for k, v in maps.items()):
        raise StageError('Invalid Resolve field mapping')
    items, diagnostics = [], []
    for index, node in enumerate(nodes):
        def one(tag, default=None, *, _node=node):
            found = _node.findall(tag)
            if len(found) > 1:
                raise StageError(f'Duplicate {tag} in Resolve preset')
            return (found[0].text or '') if found else default
        def number(tag, low, high, default=None):
            value = one(tag, default)
            try:
                value = float(value)
            except (ValueError, TypeError):
                raise StageError(f'Invalid {tag} in Resolve preset') from None
            if not math.isfinite(value) or not low <= value <= high:
                raise StageError(f'Invalid {tag} in Resolve preset')
            return value
        if len(one('Text', '')) > 200:
            raise StageError('burn-in text and prefix must be at most 200 characters')
        try:
            kind = int(one('Type'))
        except (TypeError, ValueError):
            raise StageError('Invalid Resolve field type') from None
        mapping = maps.get(str(index))
        base = {'index': index, 'type': kind, 'field': None, 'choices': (CHOICES if auto_types else LEGACY_CHOICES).copy()}
        known = TYPE_TABLE.get(kind) if auto_types else None
        if mapping == 'omit':
            diagnostics.append({**base, 'status': 'omitted', 'reason': 'Explicitly omitted'})
            continue
        if known and known[1] is None:
            diagnostics.append({**base, 'field': known[0], 'choices': ['omit'], 'status': 'unsupported',
                                'reason': known[0] + ': no timeline position or audio timecode on a source proxy'})
            continue
        automatic = mapping is None and known is not None
        if automatic:
            mapping = known[1]
        if mapping is None:
            diagnostics.append({**base, 'status': 'unrecognised', 'reason': 'Resolve field type is not verified'})
            continue
        if (one('IsFadeUp', 'false').lower() != 'false' or one('IsFadeDown', 'false').lower() != 'false' or one('Logo', '') or one('IsRenderTextPrefixed', 'false').lower() != 'false'):
            diagnostics.append({**base, 'status': 'unsupported', 'reason': 'Fade, logo or prefixed text is unsupported; omit this item'})
            continue
        colors = []
        for tag in ('ForegroundColor', 'BackgroundColor'):
            parents = node.findall(tag)
            if len(parents) != 1 or len(parents[0]) != 3 or any(c.tag != 'Element' for c in parents[0]):
                raise StageError(f'Invalid {tag} in Resolve preset')
            try:
                color = [float(c.text) for c in parents[0]]
            except (TypeError, ValueError):
                raise StageError(f'Invalid {tag} in Resolve preset') from None
            if any(not math.isfinite(c) or c < 0 or c > 1 for c in color):
                raise StageError(f'Invalid {tag} in Resolve preset')
            colors.append(color)
        align_raw = one('HorzAlign')
        if align_raw not in ('0', '1', '2'):
            diagnostics.append({**base, 'status': 'unsupported', 'reason': 'Unknown alignment; omit this item'})
            continue
        blob = one('FieldsBlob', '')
        size = 0.04
        match = re.fullmatch(r'0000000100000001000000100046006[fF]006[eE]007400530069007a00650000008700([0-9a-fA-F]{16})', blob)
        if match:
            candidate = struct.unpack('>d', bytes.fromhex(match.group(1)))[0]
            if math.isfinite(candidate) and 0.01 <= candidate <= 0.2:
                size = candidate
        desc = one('FontDesc', '')
        family = desc.split(',', 1)[0]
        item = {'field': mapping, 'x': number('X', 0, 1), 'y': number('Y', 0, 1),
                'align': {'0': 'left', '1': 'center', '2': 'right'}[align_raw], 'size': size,
                'fg': colors[0], 'bg': colors[1], 'opacity': number('Opacity', 0, 1),
                'prefix': '', 'text': one('Text', ''), 'font': family}
        if automatic and kind == 8:
            item['frame_origin'] = 'timecode'
        if automatic and kind == 128:
            item['literal_text'] = True
        validate_layout({'items': [item]})
        items.append(item)
        reason = (('Recognised ' + known[0]) if automatic else 'User mapped field') + '; size and positioning are approximate'
        if not auto_types:
            reason = 'User mapped field; size, alignment and positioning are approximate'
        elif align_raw == '2':
            reason += '; right alignment is approximate'
        if automatic and kind == 33554432:
            reason += '; requires exactly one linked recorder file'
        diagnostics.append({**base, 'field': mapping, 'status': 'recognised' if automatic else 'mapped', 'reason': reason})
    return {'layout': {'items': items}, 'diagnostics': diagnostics}
