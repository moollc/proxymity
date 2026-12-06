"""Text for the Console panel: plain text only, never a path the page could use. Pure functions so they can be tested without a window."""
from __future__ import annotations
import json
import re
from pathlib import Path

MAX_BYTES = 60_000
MAX_LINES = 300
_PATH = re.compile(r"(?<![\w.~])/(?:[^\s'\",:;()\[\]{}<>|]+/)+[^\s'\",:;()\[\]{}<>|]*")
# Windows: C:\folder\file or \\server\share\file; a doubled backslash (the same path inside JSON text) counts as one separator.
_WINPATH = re.compile(r"(?<![\w.~])((?:[A-Za-z]:|\\{2}[^\s\\'\",:;()\[\]{}<>|]+)(?:\\{1,2}[^\s\\'\",:;()\[\]{}<>|]+)+)")


def scrub(text: str, home: str | None = None) -> str:
    """The home folder becomes ~, and any long absolute path is cut to its last two parts (".../Proxies/clip.mov")."""
    home = home if home is not None else str(Path.home())
    if home and home != '/':
        text = text.replace(home, '~')
        if '\\' in home:
            text = text.replace(home.replace('\\', '/'), '~')

    def short(m):
        parts = [p for p in m.group(0).split('/') if p]
        return ('…/' + '/'.join(parts[-2:])) if len(parts) > 2 else m.group(0)

    def short_win(m):
        parts = [p for p in re.split(r'\\+', m.group(0)) if p]
        rest = parts[1:] if m.group(0)[:1] != '\\' else parts   # drop 'C:'; a UNC path has no drive part
        return ('…\\' + '\\'.join(rest[-2:])) if len(rest) > 2 else m.group(0)
    return _WINPATH.sub(short_win, _PATH.sub(short, text))


def tail_file(path, max_bytes: int = MAX_BYTES, lines: int = MAX_LINES) -> str:
    """The end of a text file (a partial first line is dropped); '' when it cannot be read."""
    try:
        p = Path(path)
        size = p.stat().st_size
        with p.open('rb') as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
            raw = fh.read()
    except (OSError, TypeError, ValueError):
        return ''
    text = raw.decode('utf-8', errors='replace')
    out = text.splitlines()
    if size > max_bytes and out:
        out = out[1:]
    return '\n'.join(out[-lines:])


def _mmss(s) -> str:
    try:
        s = int(round(float(s)))
    except (TypeError, ValueError):
        return '?'
    return f'{s // 60}:{s % 60:02d}'


def report_view(rep: dict) -> str:
    """A readable summary of a worker report first, the raw JSON after it."""
    jobs = rep.get('jobs') or []
    made = [Path(str(j.get('final_path', ''))).name for j in jobs if isinstance(j, dict) and j.get('final_path')]
    out = [f"Status: {rep.get('status', '?')}"]
    if rep.get('error'):
        out.append(f"Error: {rep['error']}")
    out.append(f"Made: {len(made)} proxy file{'s' if len(made) != 1 else ''}")
    out += ['  ' + m for m in made[:40]]
    if len(made) > 40:
        out.append(f'  … and {len(made) - 40} more')
    sk = rep.get('skipped') or []
    if sk:
        out.append(f'Skipped: {len(sk)}')
        out += [f"  {s.get('name') or s.get('clip_id', '?')}: {s.get('reason', '')}" for s in sk[:20]]
    for r in (rep.get('reels') or {}).get('reels', []) if isinstance(rep.get('reels'), dict) else []:
        v = r.get('verified') or {}
        out.append(f"Reel: {Path(str(r.get('file', ''))).name} ({len(r.get('clips', []))} clips, {_mmss(r.get('seconds'))}, {'verified' if v.get('ok') else 'NOT verified'})")
    if isinstance(rep.get('reels'), dict):
        for r in rep['reels'].get('refused', []):
            out.append(f"Reel left out: {', '.join(r.get('clips', [])[:3])}: {r.get('why', '')}")
    for n in rep.get('audio_notes') or []:
        out.append(f"Audio note, {n.get('clip')}: {n.get('audio_notes')}")
    for bn in rep.get('burn_in_notes') or []:
        out.append(f"Burn-in note, {bn.get('clip')}: {bn.get('note')}")
    if rep.get('decode_modes'):
        out.append('Decode: ' + ', '.join(f'{k} x{v}' for k, v in rep['decode_modes'].items()))
    if rep.get('encoders'):
        out.append('Encoder: ' + ', '.join(f'{k} x{v}' for k, v in rep['encoders'].items()))
    if rep.get('encoder_note'):
        out.append(rep['encoder_note'])
    if rep.get('reel_note'):
        out.append(rep['reel_note'])
    return '\n'.join(out) + '\n\n--- raw report ---\n' + json.dumps(rep, indent=2, ensure_ascii=False, sort_keys=True)


def format_event_line(e: dict) -> str:
    """One console row for the drawer (plain text)."""
    ts = str(e.get('ts', ''))
    if 'T' in ts:
        ts = ts.split('T', 1)[1] or ts
    level = str(e.get('level', 'info')).upper()
    cat = str(e.get('category', ''))
    where = str(e.get('where') or '')
    msg = str(e.get('message') or '')
    head = f"[{ts}] [{level}] {cat}"
    if where:
        head += f" · {where}"
    line = f"{head}: {msg}"
    detail = e.get('detail')
    if detail:
        line += '\n  ' + str(detail).replace('\n', '\n  ')
    return line


def summarize_report(data) -> str:
    """Summary section of a worker report without the raw JSON tail."""
    if isinstance(data, (str, Path)):
        try:
            data = json.loads(Path(data).read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError):
            return 'The report could not be read.'
    text = report_view(data if isinstance(data, dict) else {})
    if '--- raw report ---' in text:
        return text.split('--- raw report ---', 1)[0].strip()
    return text.strip()


def interface_log_view(path, lines: int = 120) -> str:
    """The interface log's JSON lines as 'time source where: message'."""
    out = []
    for ln in tail_file(path, 200_000, lines).splitlines():
        try:
            d = json.loads(ln)
            out.append(f"{d.get('ts', '')}  {d.get('source', '')}  {d.get('where', '')}: {d.get('message', '')}")
        except ValueError:
            out.append(ln)
    return '\n'.join(out)
