"""Dailies reel: join finished proxies ("parts") into one file, without re-encoding the picture.

Everything here is plain functions so it can be tested on small synthetic parts and run on the real ones:

  probe_part(path)            what a part contains (codec, size, rate, frames, audio streams, timecode)
  plan_reels(parts, spec)     group parts that can share one file; one reel per group; says what cannot be done and why
  make_reels(paths, spec)     probe, plan, join, verify, write the sidecars; returns a result dict (never raises for a bad set)

The picture is always stream-copied. The proxies carry one mono PCM stream per source channel, so the reel's audio is chosen
as stereo (first two channels as left and right) or as the first N mono tracks. If every part already has exactly that layout
the audio is copied too; otherwise it is rebuilt part by part (short parts padded with silence, extra channels dropped) so every
audio track stays the same length as the picture. A plain copy of mixed track counts exits cleanly but leaves the short tracks
short, which silently shifts the sound of everything after them (measured: 4 s tracks in a 6 s reel), so it is never used then.
"""
from __future__ import annotations
import csv, json, os, re, subprocess
from fractions import Fraction
from pathlib import Path

from . import osdeps

AUDIO_CHOICES = ('stereo', 'mono2', 'mono4', 'mono8', 'mono16')
CONTAINERS = ('mov', 'mp4')
ORDERS = ('listed', 'name', 'timecode')
MP4_VIDEO = ('h264', 'hevc')                       # MP4 cannot properly hold the intra/ProRes proxy codecs
SIDECARS = ('.csv', '.edl')


class ReelError(Exception):
    pass


def audio_layout(choice: str) -> tuple[bool, int]:
    """(stereo, number of source channels used): 'stereo' -> (True, 2); 'mono8' -> (False, 8)."""
    if choice == 'stereo':
        return True, 2
    m = re.fullmatch(r'mono(\d+)', str(choice))
    if not m or choice not in AUDIO_CHOICES:
        raise ReelError(f'unknown audio choice {choice!r}; use one of {", ".join(AUDIO_CHOICES)}')
    return False, int(m.group(1))


MODES = ('with_proxies', 'only')
TC_STARTS = ('00:00:00:00', '01:00:00:00')
REQUEST_KEYS = {'name', 'container', 'audio', 'tc_start', 'order', 'mode', 'use_existing'}


def validate_request(p) -> dict:
    """The reel choices from the page: only these keys, only these values. Raises ReelError (shown to the user) otherwise."""
    if not isinstance(p, dict) or set(p) - REQUEST_KEYS:
        raise ReelError('The reel request carries only: ' + ', '.join(sorted(REQUEST_KEYS)))
    name = osdeps.reserved_name_fix(re.sub(r'[\\/:*?"<>|\x00-\x1f]+', '_', str(p.get('name') or '')).strip().strip('.'))
    if not name or len(name) > 120:
        raise ReelError('Give the reel a name (up to 120 characters)')
    out = {'name': name, 'container': p.get('container', 'mov'), 'audio': p.get('audio', 'stereo'), 'tc_start': p.get('tc_start', '00:00:00:00'),
           'order': p.get('order', 'listed'), 'mode': p.get('mode', 'with_proxies'), 'use_existing': p.get('use_existing', True)}
    for key, allowed in (('container', CONTAINERS), ('audio', AUDIO_CHOICES), ('tc_start', TC_STARTS), ('order', ORDERS), ('mode', MODES)):
        if out[key] not in allowed:
            raise ReelError(f'{key} must be one of: {", ".join(allowed)}')
    if type(out['use_existing']) is not bool:
        raise ReelError('use_existing must be true or false')
    if not out['use_existing'] and out['mode'] != 'only':
        raise ReelError('Proxies are never overwritten, so fresh proxies for a reel can only be made in "Reel only" mode')
    return out


def _run(argv, **kw):
    return subprocess.run(argv, capture_output=True, text=True, **kw)


def _fps(value: str) -> Fraction:
    try:
        return Fraction(value)
    except (ValueError, ZeroDivisionError):
        return Fraction(0)


def probe_part(path) -> dict:
    """What a part contains. Raises ReelError if it cannot be read."""
    path = str(path)
    r = _run(['ffprobe', '-v', 'error', '-show_format', '-show_streams', '-of', 'json', path])
    if r.returncode != 0:
        raise ReelError(f'cannot read {Path(path).name}: {r.stderr.strip().splitlines()[-1:] or r.returncode}')
    d = json.loads(r.stdout or '{}')
    streams = d.get('streams', [])
    video = next((s for s in streams if s.get('codec_type') == 'video'), None)
    if not video:
        raise ReelError(f'{Path(path).name} has no picture')
    audio = [s for s in streams if s.get('codec_type') == 'audio']
    fps = _fps(video.get('r_frame_rate', '0/1'))
    dur = float(video.get('duration') or d.get('format', {}).get('duration') or 0)
    frames = int(video.get('nb_frames') or 0) or int(round(dur * float(fps))) if fps else 0
    tc = ''
    for s in streams:
        tc = (s.get('tags') or {}).get('timecode') or tc
    tc = tc or (d.get('format', {}).get('tags') or {}).get('timecode', '')
    return {'path': path, 'name': Path(path).stem.replace('.partial', ''), 'vcodec': video.get('codec_name'), 'profile': video.get('profile', ''),
            'width': video.get('width'), 'height': video.get('height'), 'pix_fmt': video.get('pix_fmt'), 'fps': str(fps), 'frames': frames,
            'duration': dur, 'audio': [{'codec': a.get('codec_name'), 'channels': int(a.get('channels') or 0), 'rate': int(a.get('sample_rate') or 0),
                                        'duration': float(a.get('duration') or dur)} for a in audio], 'timecode': tc}


def signature(p: dict) -> tuple:
    """Parts with the same signature can share one reel (picture must match exactly; audio rate must match)."""
    rates = tuple(sorted({a['rate'] for a in p['audio']}))
    return (p['vcodec'], p['profile'], p['width'], p['height'], p['pix_fmt'], p['fps'], rates)


def _natural(text: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r'(\d+)', text)]


def order_parts(parts: list[dict], order: str) -> list[dict]:
    if order == 'name':
        return sorted(parts, key=lambda p: _natural(p['name']))
    if order == 'timecode':
        return sorted(parts, key=lambda p: (p['timecode'] or '99:99:99:99', _natural(p['name'])))
    return list(parts)


def tc_string(frames: int, fps: Fraction, start: str = '00:00:00:00') -> str:
    """Non-drop timecode `start` + frames at the nominal rate (23.976 -> 24, 29.97 -> 30, 59.94 -> 60)."""
    nominal = max(1, int(round(float(fps)))) if fps else 25
    h, m, s, f = (int(x) for x in re.split(r'[:;]', start))
    total = ((h * 60 + m) * 60 + s) * nominal + f + frames
    f = total % nominal; total //= nominal
    return f'{total // 3600 % 24:02d}:{total // 60 % 60:02d}:{total % 60:02d}:{f:02d}'


def free_name(folder: Path, stem: str, ext: str) -> Path:
    """Never overwrite: `stem.ext`, then `stem_2.ext`, `stem_3.ext`..."""
    n, cand = 1, folder / f'{stem}.{ext}'
    while cand.exists() or cand.with_name(cand.name.replace('.' + ext, '.partial.' + ext)).exists():
        n += 1
        cand = folder / f'{stem}_{n}.{ext}'
    return cand


def plan_reels(parts: list[dict], spec: dict) -> dict:
    """spec: name, folder, container, audio, tc_start ('00:00:00:00' or '01:00:00:00'), order. Returns {'reels': [...], 'refused': [...], 'notes': [...]}."""
    container, stereo_n = spec.get('container', 'mov'), audio_layout(spec.get('audio', 'stereo'))
    if container not in CONTAINERS:
        raise ReelError(f'container must be one of {", ".join(CONTAINERS)}')
    groups: dict[tuple, list[dict]] = {}
    for p in order_parts(parts, spec.get('order', 'listed')):
        groups.setdefault(signature(p), []).append(p)
    reels, refused, notes = [], [], []
    stem = re.sub(r'[\\/:*?"<>|]+', '_', spec.get('name') or 'Dailies reel').strip() or 'Dailies reel'
    folder = Path(spec['folder'])
    for i, (sig, members) in enumerate(groups.items(), 1):
        label = f'{sig[2]}x{sig[3]} {sig[5]} fps {sig[0]}'
        if container == 'mp4' and sig[0] not in MP4_VIDEO:
            refused.append({'clips': [m['name'] for m in members], 'why': f'MP4 cannot hold {sig[0]} picture ({label}); choose MOV'})
            continue
        if not sig[6] and (stereo_n[1] > 0):
            notes.append(f'{len(members)} clip(s) at {label} have no sound; their reel gets silent tracks')
        rates = sig[6] or (48000,)
        if len(rates) > 1:
            refused.append({'clips': [m['name'] for m in members], 'why': f'mixed audio sample rates {list(rates)} cannot share a reel'})
            continue
        reel_stem = stem if len(groups) == 1 else f'{stem}_R{i:02d}'
        stereo, n = stereo_n
        need = n
        padded = [m['name'] for m in members if len(m['audio']) < (1 if stereo else need)]   # got silent tracks (stereo from one mono channel is copied to both sides, not silent)
        doubled = [m['name'] for m in members if stereo and len(m['audio']) == 1]
        dropped = [m['name'] for m in members if len(m['audio']) > need]
        same_layout = (not stereo and container == 'mov' and all(len(m['audio']) == need and all(a['codec'] == 'pcm_s16le' and a['channels'] == 1 for a in m['audio']) for m in members))
        reels.append({'index': i, 'label': label, 'stem': reel_stem, 'signature': list(sig), 'parts': members, 'rate': rates[0], 'stereo': stereo, 'tracks': 1 if stereo else n,
                      'copy_audio': same_layout, 'padded': padded, 'dropped': dropped, 'doubled': doubled, 'fps': sig[5], 'frames': sum(m['frames'] for m in members),
                      'seconds': sum(m['duration'] for m in members), 'est_bytes': sum(os.path.getsize(m['path']) for m in members if os.path.exists(m['path'])),
                      'path': str(free_name(folder, reel_stem, container))})
    if len(groups) > 1:
        notes.append(f'{len(groups)} different picture formats: one reel each')
    return {'reels': reels, 'refused': refused, 'notes': notes}


def chapters_text(reel: dict) -> str:
    out, t = [';FFMETADATA1'], 0.0
    fps = _fps(reel['fps'])
    for p in reel['parts']:
        end = t + (p['frames'] / float(fps) if fps else p['duration'])
        out += ['[CHAPTER]', 'TIMEBASE=1/1000', f'START={int(round(t * 1000))}', f'END={int(round(end * 1000))}', 'title=' + p['name'].replace('\n', ' ')]
        t = end
    return '\n'.join(out) + '\n'


def filter_script(reel: dict) -> str:
    """Audio rebuilt part by part: first N source channels (padded with silence, extras dropped), optionally joined into stereo, then concatenated per track."""
    rate, lines, k_out = reel['rate'], [], reel['tracks']
    for k, p in enumerate(reel['parts']):
        d = max(p['audio'][0]['duration'], 0) if p['audio'] else p['duration']
        want = 2 if reel['stereo'] else reel['tracks']
        for ch in range(want):
            if ch < len(p['audio']):
                lines.append(f'[{k + 1}:a:{ch}]aresample={rate},aformat=sample_fmts=s16:channel_layouts=mono[p{k}_{ch}]')
            elif reel['stereo'] and p['audio'] and ch == 1:
                lines.append(f'[{k + 1}:a:0]aresample={rate},aformat=sample_fmts=s16:channel_layouts=mono[p{k}_{ch}]')   # mono source: same on both sides
            else:
                lines.append(f'anullsrc=r={rate}:cl=mono,atrim=duration={d:.6f},aformat=sample_fmts=s16[p{k}_{ch}]')
        if reel['stereo']:
            lines.append(f'[p{k}_0][p{k}_1]join=inputs=2:channel_layout=stereo[s{k}]')
    n = len(reel['parts'])
    if reel['stereo']:
        lines.append(''.join(f'[s{k}]' for k in range(n)) + f'concat=n={n}:v=0:a=1[o0]')
    else:
        for ch in range(k_out):
            lines.append(''.join(f'[p{k}_{ch}]' for k in range(n)) + f'concat=n={n}:v=0:a=1[o{ch}]')
    return ';\n'.join(lines) + '\n'


_FILTER_OPTION: list[str] = []


def _filter_file_option() -> str:
    """ffmpeg 7+ reads a filter graph from a file with `-/filter_complex`; older builds use `-filter_complex_script`. A script file avoids the command-line length limit with many parts."""
    if not _FILTER_OPTION:
        m = re.search(r'ffmpeg version n?(\d+)', _run(['ffmpeg', '-version']).stdout)
        _FILTER_OPTION.append('-/filter_complex' if m and int(m.group(1)) >= 7 else '-filter_complex_script')
    return _FILTER_OPTION[0]


def build_argv(reel: dict, spec: dict, partial: Path, work: Path) -> list[str]:
    """The ffmpeg command for one reel. Writes the list, chapter and filter files into `work`."""
    work.mkdir(parents=True, exist_ok=True)
    (work / 'list.txt').write_text(''.join("file '" + p['path'].replace("'", "'\\''") + "'\n" for p in reel['parts']), encoding='utf-8')
    (work / 'chapters.txt').write_text(chapters_text(reel), encoding='utf-8')
    argv = ['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-nostats', '-progress', 'pipe:1', '-f', 'concat', '-safe', '0', '-i', str(work / 'list.txt')]
    if reel['copy_audio']:
        argv += ['-i', str(work / 'chapters.txt'), '-map', '0:v', '-map', '0:a', '-c', 'copy']
        meta_index = 1
    else:
        (work / 'audio.filter').write_text(filter_script(reel), encoding='utf-8')
        for p in reel['parts']:
            argv += ['-i', p['path']]
        meta_index = len(reel['parts']) + 1
        argv += ['-i', str(work / 'chapters.txt'), _filter_file_option(), str(work / 'audio.filter'), '-map', '0:v']
        argv += ['-map', '[o0]'] if reel['stereo'] else sum((['-map', f'[o{c}]'] for c in range(reel['tracks'])), [])
        argv += ['-c:v', 'copy']
        if spec.get('container', 'mov') == 'mp4':
            argv += ['-c:a', 'aac', '-b:a', '192k' if reel['stereo'] else '96k']
        else:
            argv += ['-c:a', 'pcm_s16le']
    argv += ['-map_chapters', str(meta_index), '-metadata', 'title=' + (spec.get('name') or 'Dailies reel'), '-timecode', spec.get('tc_start', '00:00:00:00')]
    if spec.get('container', 'mov') == 'mp4' and reel['copy_audio']:
        raise ReelError('internal: MP4 never copies PCM audio')
    argv += ['-movflags', '+faststart', str(partial)]
    return argv


def _probe_counts(path: str) -> dict:
    r = _run(['ffprobe', '-v', 'error', '-count_frames', '-select_streams', 'v:0', '-show_entries', 'stream=nb_read_frames,duration', '-of', 'json', path])
    v = (json.loads(r.stdout or '{}').get('streams') or [{}])[0]
    return {'frames': int(v.get('nb_read_frames') or 0), 'vdur': float(v.get('duration') or 0)}


def frame_md5(path: str, seek: float) -> str:
    r = _run(['ffmpeg', '-v', 'error', '-ss', f'{seek:.6f}', '-i', path, '-frames:v', '1', '-an', '-f', 'framemd5', '-'])
    rows = [ln for ln in r.stdout.splitlines() if ln and not ln.startswith('#')]
    return rows[0].split(',')[-1].strip() if rows else ''


def verify_reel(reel: dict, spec: dict, path: str, samples: int = 5) -> dict:
    """Frame count, durations, audio track count/length, chapters, timecode, and the picture of up to `samples` parts compared with the reel."""
    fps = _fps(reel['fps']); tol = (1 / float(fps) if fps else 0.05) + 0.002
    info = probe_part(path)
    counts = _probe_counts(path)
    problems = []
    if counts['frames'] != reel['frames']:
        problems.append(f"picture has {counts['frames']} frames, the parts add up to {reel['frames']}")
    if len(info['audio']) != reel['tracks']:
        problems.append(f"{len(info['audio'])} audio tracks, expected {reel['tracks']}")
    for i, a in enumerate(info['audio']):
        if abs(a['duration'] - info['duration']) > tol:
            problems.append(f"audio track {i + 1} is {a['duration']:.3f}s long, the picture {info['duration']:.3f}s (sound would drift)")
    ch = json.loads(_run(['ffprobe', '-v', 'error', '-show_chapters', '-of', 'json', path]).stdout or '{}').get('chapters', [])
    if len(ch) != len(reel['parts']):
        problems.append(f'{len(ch)} chapters, expected {len(reel["parts"])}')
    if spec.get('tc_start') and info['timecode'] and info['timecode'].replace(';', ':') != spec['tc_start']:
        problems.append(f"start timecode {info['timecode']}, expected {spec['tc_start']}")
    starts, t = [], 0.0
    for p in reel['parts']:
        starts.append(t); t += p['frames'] / float(fps) if fps else p['duration']
    idx = sorted({round(i * (len(starts) - 1) / max(1, samples - 1)) for i in range(samples)}) if len(starts) > 1 else [0]
    checked = 0
    for i in idx:
        a, b = frame_md5(reel['parts'][i]['path'], 0.0), frame_md5(path, starts[i])
        checked += 1
        if not a or a != b:
            problems.append(f"picture of {reel['parts'][i]['name']} differs from the reel at {starts[i]:.2f}s")
    return {'ok': not problems, 'problems': problems, 'frames': counts['frames'], 'seconds': round(info['duration'], 3), 'tracks': len(info['audio']), 'chapters': len(ch), 'pictures_compared': checked}


def write_sidecars(reel: dict, spec: dict, path: Path) -> list[str]:
    """CSV (clip, reel in/out, frames, source timecode, audio note) and CMX3600 EDL (record timecode from the reel start)."""
    fps, start, rows, frame = _fps(reel['fps']), spec.get('tc_start', '00:00:00:00'), [], 0
    for p in reel['parts']:
        a, b = tc_string(frame, fps, start), tc_string(frame + p['frames'], fps, start)
        note = 'silent tracks added' if p['name'] in reel['padded'] else ('mono copied to both sides' if p['name'] in reel['doubled'] else ('extra channels dropped' if p['name'] in reel['dropped'] else ''))
        rows.append((p['name'], a, b, p['frames'], round(p['frames'] / float(fps), 3) if fps else '', p['timecode'], len(p['audio']), note))
        frame += p['frames']
    csv_path = path.with_suffix('.csv')
    with csv_path.open('x', newline='', encoding='utf-8') as fh:
        w = csv.writer(fh)
        w.writerow(['clip', 'reel_in', 'reel_out', 'frames', 'seconds', 'source_timecode', 'source_audio_tracks', 'note'])
        w.writerows(rows)
    edl = [f'TITLE: {spec.get("name") or "Dailies reel"}', 'FCM: NON-DROP FRAME', '']
    for n, (name, a, b, fr, _s, stc, _na, _no) in enumerate(rows, 1):
        s_in = stc or '00:00:00:00'
        s_out = tc_string(fr, fps, s_in)
        edl += [f'{n:03d}  {re.sub(r"[^A-Za-z0-9]", "", name)[:8] or "AX":<8} V     C        {s_in} {s_out} {a} {b}', f'* FROM CLIP NAME: {name}']
    edl_path = path.with_suffix('.edl')
    with edl_path.open('x', encoding='utf-8') as fh:
        fh.write('\n'.join(edl) + '\n')
    return [str(csv_path), str(edl_path)]


def _join(argv, total_seconds, progress, cancelled) -> tuple[int, str]:
    """Run ffmpeg at low priority, reporting progress (0..1) and honouring a cancel callback. stderr is merged so a full pipe can never block it."""
    tail: list[str] = []
    with subprocess.Popen([*osdeps.nice_prefix(10), *argv], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, **osdeps.launch_kwargs(nice=10)) as p:
        for line in p.stdout:
            if cancelled and cancelled():
                p.terminate(); p.wait(); return -15, 'cancelled'
            if line.startswith('out_time_us='):
                if total_seconds and progress:
                    try: progress(min(0.99, int(line.split('=')[1]) / 1e6 / total_seconds))
                    except ValueError: pass
            elif '=' not in line.split(' ')[0] or line.startswith('['):
                tail = (tail + [line.strip()])[-3:]
        p.wait()
        return p.returncode, ' | '.join(t for t in tail if t)


def set_aside_stale(folder: Path, spec: dict) -> list[str]:
    """Leftovers of an earlier attempt with this reel name (an unfinished `<name>.partial.mov`, an old helper folder) must not make the new reel
    take another name or pile up: the unfinished files are moved to `.Proxymity-unfinished/` (as unfinished proxies are), our own helper files are cleared."""
    stem = re.sub(r'[\\/:*?"<>|]+', '_', spec.get('name') or 'Dailies reel').strip() or 'Dailies reel'
    moved = []
    pat = re.compile(re.escape(stem) + r'(_R\d\d)?\.partial\.(mov|mp4)')
    try:
        for f in sorted(folder.iterdir()):
            if f.is_file() and pat.fullmatch(f.name):
                aside = folder / '.Proxymity-unfinished'; aside.mkdir(exist_ok=True)
                ext = f.suffix.lstrip('.')
                dest = free_name(aside, f.name[:-len('.partial.' + ext)] + '.unfinished', ext)
                f.rename(dest); moved.append(dest.name)
        wr = folder / '.Proxymity-reel-work'
        if wr.is_dir():
            for d in wr.iterdir():
                if d.is_dir() and re.fullmatch(re.escape(stem) + r'(_R\d\d)?-\d+', d.name):
                    for h in d.iterdir():
                        if h.name in ('list.txt', 'chapters.txt', 'audio.filter'):
                            h.unlink()
                    try: d.rmdir()
                    except OSError: pass
            try: wr.rmdir()
            except OSError: pass
    except OSError:
        pass
    return moved


def _make_one(reel: dict, spec: dict, folder: Path, result: dict, progress, cancelled):
    """Join, verify and publish one reel. The temporary helper files are cleared whichever way it ends. Returns 'cancelled' or None."""
    final = Path(reel['path']); partial = final.with_name(final.stem + '.partial' + final.suffix)
    work = folder / '.Proxymity-reel-work' / (final.stem + '-' + str(os.getpid()))
    names = [p['name'] for p in reel['parts']]
    try:
        argv = build_argv(reel, spec, partial, work)
        rc, tail = _join(argv, reel['seconds'], progress, cancelled)
        if rc == -15:
            result.update(status='CANCELLED', error='reel cancelled'); return 'cancelled'
        if rc != 0 or not partial.exists():
            result['refused'].append({'clips': names, 'why': f'ffmpeg failed: {tail}'}); return None
        ver = verify_reel(reel, spec, str(partial))
        if not ver['ok']:
            aside = folder / '.Proxymity-unfinished'; aside.mkdir(exist_ok=True)
            partial.rename(free_name(aside, final.stem + '.failed', final.suffix.lstrip('.')))
            result['refused'].append({'clips': names, 'why': 'verification failed: ' + '; '.join(ver['problems'])}); return None
        try:
            from .encode import publish_no_replace   # the proxies' own publisher: hard link where the drive allows it, a rename on exFAT/FAT drives (Errno 45), never over an existing file
            if publish_no_replace(partial, final) == 'link':
                os.unlink(partial)
        except Exception as exc:  # the reel itself is fine and verified; keep it under its partial name and say so
            result['refused'].append({'clips': names, 'why': f'the finished reel could not be put in place ({exc}); it is kept as {partial.name}'})
            return None
        side = write_sidecars(reel, spec, final)
        result['reels'].append({'file': str(final), 'sidecars': side, 'label': reel['label'], 'clips': names, 'frames': ver['frames'], 'seconds': ver['seconds'], 'tracks': ver['tracks'],
                                'audio_copied': reel['copy_audio'], 'padded': reel['padded'], 'dropped': reel['dropped'], 'verified': ver})
        return None
    finally:
        for f in work.glob('*'):   # our own helper files (list, chapters, filter)
            try: f.unlink()
            except OSError: pass
        try: work.rmdir()
        except OSError: pass


def make_reels(paths: list, spec: dict, *, progress=None, cancelled=None) -> dict:
    """Join `paths` (finished proxies) into reel file(s) next to each other in spec['folder']. Result: {'status','reels':[...],'refused','notes','error'}.
    Never overwrites; a reel that fails verification is set aside in `.Proxymity-unfinished/` and reported, not published."""
    result = {'status': 'PASS', 'reels': [], 'refused': [], 'notes': [], 'error': ''}
    try:
        folder = Path(spec['folder']); folder.mkdir(parents=True, exist_ok=True)
        stale = set_aside_stale(folder, spec)
        if stale:
            result['notes'].append(f"{len(stale)} unfinished file{'s' if len(stale) != 1 else ''} from an earlier attempt set aside in .Proxymity-unfinished")
        parts = []
        for p in paths:
            try: parts.append(probe_part(p))
            except ReelError as exc: result['refused'].append({'clips': [Path(str(p)).stem], 'why': str(exc)})
        if not parts:
            raise ReelError('no readable proxies to join')
        plan = plan_reels(parts, spec)
        result['refused'] += plan['refused']; result['notes'] += plan['notes']
        for reel in plan['reels']:
            if _make_one(reel, spec, folder, result, progress, cancelled) == 'cancelled':
                break
        try: (folder / '.Proxymity-reel-work').rmdir()   # only succeeds when empty
        except OSError: pass
        if not result['reels'] and result['status'] == 'PASS':
            result.update(status='FAIL', error='; '.join(r['why'] for r in result['refused'][:3]) or 'nothing to join')
        elif result['refused'] and result['status'] == 'PASS':
            result['status'] = 'PARTIAL'
    except (ReelError, OSError, KeyError) as exc:
        result.update(status='FAIL', error=str(exc))
    return result
