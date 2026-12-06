"""REAL encode check for the "ProRes encoder" setting (not a unit test: it needs a real clip and the real ffmpeg, so it is not named test_*).

    python tests/real_prores_encoders.py CLIP OUT_DIR [--cut-seconds 15] [--start 10]

Takes a real clip (stream-copied excerpt, so the original is only read), then runs the real worker (`python -m proxymity.production_worker`,
the same process the window starts) for ProRes Proxy and LT with both encoders, plus one run with the Apple probe forced to fail
(PROXYMITY_APPLE_PRORES=off) and a saved 'apple' choice. For every proxy it prints: encoder recorded in the manifest, ffprobe codec,
profile, tag, pix_fmt, frame count, audio stream and channel counts, an md5 of each audio stream, size, and worker wall time.
Exit status 1 if any check fails. Silent (SPEAK=0). Writes only under OUT_DIR.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def sh(argv, **kw):
    return subprocess.run(argv, capture_output=True, text=True, **kw)


def probe(path):
    out = sh(['ffprobe', '-v', 'error', '-count_frames', '-show_streams', '-show_format', '-of', 'json', str(path)]).stdout
    return json.loads(out)


def audio_md5(path, index):
    done = subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-i', str(path), '-map', f'0:a:{index}', '-c:a', 'pcm_s16le', '-ar', '48000', '-f', 's16le', '-'],
                          capture_output=True)
    return hashlib.md5(done.stdout).hexdigest()


def make_excerpt(clip: Path, out_dir: Path, start: float, seconds: float) -> Path:
    src_dir = out_dir / 'source'
    src_dir.mkdir(parents=True, exist_ok=True)
    dst = src_dir / (clip.stem.replace(' ', '_') + '-excerpt.mov')
    if not dst.exists():
        r = sh(['ffmpeg', '-nostdin', '-n', '-v', 'error', '-ss', str(start), '-i', str(clip), '-t', str(seconds), '-map', '0', '-c', 'copy', str(dst)])
        if r.returncode != 0:
            raise SystemExit('excerpt failed: ' + r.stderr[-400:])
    return dst


def channels_of(path):
    streams = probe(path)['streams']
    return [int(s.get('channels') or 0) for s in streams if s.get('codec_type') == 'audio']


def run_case(name, clip, fmt, encoder, out_dir, env_extra=None):
    case = out_dir / name
    (case / 'out').mkdir(parents=True, exist_ok=True)
    (case / 'run').mkdir(parents=True, exist_ok=True)
    chans = channels_of(clip)
    n = sum(chans)
    snap = {'project_id': 'real-test', 'project_name': 'REAL ENCODER TEST', 'clips': [{
        'clip_id': 'real-0001', 'name': clip.name, 'path': str(clip),
        'source_properties': {'FPS': '24'}, 'existing_proxy': '',
        'audio_mapping': {'embedded_audio_channels': n, 'track_mapping': {str(i): {'channel_idx': [i], 'mute': False} for i in range(1, n + 1)}, 'linked_audio': {}},
        'selected_timeline_contexts': [], 'timeline_inspection': 'fixture'}]}
    cfg = {'report': str(case / 'report.json'), 'progress': str(case / 'progress.json'), 'cancel': str(case / 'CANCEL'), 'worker_spec': str(case / 'worker.json'),
           'request': {'snapshot': snap, 'output_root': str(case / 'out'), 'run_root': str(case / 'run'), 'bitrates': {'24p': 7777, '60p': 9999},
                       'scale_divisor': 4, 'burnin_filename': True, 'burnin_timecode': True, 'burnin_style': 'classic', 'decode_method': 'frames',
                       'format': fmt, 'prores_encoder': encoder, 'lut': None, 'replicate_levels': 0}}
    (case / 'request.json').write_text(json.dumps(cfg), encoding='utf-8')
    env = dict(os.environ, SPEAK='0', **(env_extra or {}))
    t0 = time.monotonic()
    done = subprocess.run([sys.executable, '-m', 'proxymity.production_worker', str(case / 'request.json')], cwd=str(ROOT), env=env, capture_output=True, text=True)
    wall = time.monotonic() - t0
    rep = json.loads((case / 'report.json').read_text(encoding='utf-8')) if (case / 'report.json').exists() else {}
    made = sorted((case / 'out').rglob('*.mov'))
    manifests = sorted((case / 'run').rglob('manifest.json'))
    manifest = json.loads(manifests[0].read_text(encoding='utf-8')) if manifests else {}
    rec = next(iter((manifest.get('jobs') or {}).values()), {})
    row = {'case': name, 'format': fmt, 'asked': encoder, 'status': rep.get('status'), 'rc': done.returncode, 'wall_s': round(wall, 2),
           'report_prores_encoder': rep.get('prores_encoder'), 'report_encoders': rep.get('encoders'), 'manifest_encoder': rec.get('encoder'),
           'manifest_state': rec.get('state'), 'qa': (rec.get('qa') or {}).get('status'), 'errors': (rec.get('qa') or {}).get('errors'),
           'ffmpeg_argv_video': None, 'stderr': done.stderr[-300:] if done.returncode else ''}
    log = next((case / 'run').rglob('*.ffmpeg.log'), None)
    spec = next((case / 'run').rglob('spec.json'), None)
    if spec:
        row['spec_video'] = json.loads(spec.read_text(encoding='utf-8')).get('video')
    if made:
        p = probe(made[0])
        v = next(s for s in p['streams'] if s['codec_type'] == 'video')
        a = [s for s in p['streams'] if s['codec_type'] == 'audio']
        row.update({'file': str(made[0]), 'codec': v.get('codec_name'), 'profile': v.get('profile'), 'tag': v.get('codec_tag_string'), 'pix_fmt': v.get('pix_fmt'),
                    'frames': int(v.get('nb_read_frames') or 0), 'size': f"{v['width']}x{v['height']}", 'fps': v.get('r_frame_rate'),
                    'audio_streams': len(a), 'audio_channels': [int(s.get('channels') or 0) for s in a], 'audio_fmt': sorted({(s.get('codec_name'), s.get('sample_rate')) for s in a}),
                    'timecode': (p['format'].get('tags') or {}).get('timecode') or next((s.get('tags', {}).get('timecode') for s in p['streams'] if s.get('tags', {}).get('timecode')), None),
                    'bytes': made[0].stat().st_size, 'audio_md5': [audio_md5(made[0], i) for i in range(len(a))]})
    if log:
        row['log'] = str(log)
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('clip')
    ap.add_argument('out_dir')
    ap.add_argument('--start', type=float, default=10.0)
    ap.add_argument('--cut-seconds', type=float, default=15.0)
    a = ap.parse_args()
    out_dir = Path(a.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    src = Path(a.clip).resolve()
    clip = make_excerpt(src, out_dir, a.start, a.cut_seconds)
    sp = probe(clip)
    sv = next(s for s in sp['streams'] if s['codec_type'] == 'video')
    src_frames = int(sv.get('nb_read_frames') or 0)
    src_chan = channels_of(clip)
    print(f"source excerpt: {clip.name}  {sv['codec_name']} {sv['width']}x{sv['height']} {sv['r_frame_rate']}  frames={src_frames}  audio channels per stream={src_chan}")
    rows = []
    for fmt in ('prores_422_proxy', 'prores_422_lt'):
        for enc in ('ffmpeg', 'apple'):
            rows.append(run_case(f'{fmt}-{enc}', clip, fmt, enc, out_dir))
    rows.append(run_case('prores_422_proxy-apple-forced-fail', clip, 'prores_422_proxy', 'apple', out_dir, {'PROXYMITY_APPLE_PRORES': 'off'}))
    bad = []
    want = {'prores_422_proxy': ('Proxy', 'apco'), 'prores_422_lt': ('LT', 'apcs')}
    for r in rows:
        prof, tag = want[r['format']]
        expect_enc = {'ffmpeg': 'prores_ks', 'apple': 'prores_videotoolbox'}[r['asked']]
        if r['case'].endswith('forced-fail'):
            expect_enc = 'prores_ks'
        checks = {'worker status PASS': r['status'] == 'PASS', 'QA PASS': r['qa'] == 'PASS', 'manifest encoder': r['manifest_encoder'] == expect_enc,
                  'codec prores': r.get('codec') == 'prores', 'profile': r.get('profile') == prof, 'tag': r.get('tag') == tag, 'pix_fmt': r.get('pix_fmt') == 'yuv422p10le',
                  'frame count': r.get('frames') == src_frames, 'audio channels': r.get('audio_channels') == [1] * sum(src_chan),
                  'audio 48k pcm_s16le': r.get('audio_fmt') == [('pcm_s16le', '48000')], 'timecode kept': bool(r.get('timecode'))}
        if r['case'].endswith('forced-fail'):
            note = (r.get('report_prores_encoder') or {}).get('note') or ''
            checks['says it fell back'] = 'ffmpeg encoder was used instead' in note and (r.get('report_prores_encoder') or {}).get('used') == 'ffmpeg'
        r['checks'] = checks
        bad += [f"{r['case']}: {k}" for k, ok in checks.items() if not ok]
    for fmt in ('prores_422_proxy', 'prores_422_lt'):
        f = next(r for r in rows if r['case'] == f'{fmt}-ffmpeg')
        p = next(r for r in rows if r['case'] == f'{fmt}-apple')
        same = f.get('audio_md5') == p.get('audio_md5') and bool(f.get('audio_md5'))
        print(f'{fmt}: audio md5 identical between ffmpeg and apple: {same}')
        if not same:
            bad.append(f'{fmt}: audio md5 differs')
    hdr = ['case', 'manifest_encoder', 'codec', 'profile', 'tag', 'pix_fmt', 'frames', 'audio_streams', 'audio_channels', 'bytes', 'wall_s', 'qa']
    print(' | '.join(hdr))
    for r in rows:
        print(' | '.join(str(r.get(k)) for k in hdr))
    for r in rows:
        print(r['case'], 'audio md5', r.get('audio_md5'))
    (out_dir / 'real-results.json').write_text(json.dumps(rows, indent=2, default=str), encoding='utf-8')
    print('FAILED CHECKS:' if bad else 'ALL CHECKS PASSED', *bad, sep='\n  ' if bad else ' ')
    return 1 if bad else 0


if __name__ == '__main__':
    raise SystemExit(main())
