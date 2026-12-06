"""Pure safety and capability helpers for the native window."""
from __future__ import annotations
from typing import Any
from .common import StageError

BUILTIN_BURN = 'Built-in filename / timecode'

def preset_names(value: Any) -> list[str]:
    if isinstance(value, dict):
        value = list(value.values())
    if not isinstance(value, (list, tuple)):
        return []
    return [v for v in value if isinstance(v, str) and v.strip()]

def validate_burn_choice(choice: str) -> None:
    if choice != BUILTIN_BURN:
        raise StageError('Resolve burn-in presets and current project settings are not supported by the external encoder. Choose built-in filename / timecode to generate.')

def filter_snapshot(shown: Any, live: Any, included: set[str]) -> dict[str, Any]:
    if not isinstance(shown, dict) or not isinstance(live, dict):
        raise StageError('Refresh the Media Pool selection before generating.')
    if not shown.get('project_id') or shown.get('project_id') != live.get('project_id'):
        raise StageError('The project changed. Refresh the Media Pool selection.')
    shown_rows = {row['clip_id']: row for row in shown.get('clips', [])}
    live_rows = {row['clip_id']: row for row in live.get('clips', [])}
    if not included:
        raise StageError('Include at least one clip in the batch.')
    if not included <= shown_rows.keys() or not included <= live_rows.keys():
        raise StageError('The selected Media Pool clips changed. Refresh before generating.')
    for clip_id in included:
        if shown_rows[clip_id].get('path') != live_rows[clip_id].get('path'):
            raise StageError('A selected source path changed. Refresh before generating.')
    return {**live, 'clips': [row for row in live.get('clips', []) if row['clip_id'] in included]}

# Preview processing is deliberately independent of Resolve and its UI thread.
import hashlib
import io
import json
import re
import subprocess
import threading
from pathlib import Path


def output_dimensions(resolution: Any, size_index: int) -> str:
    match = re.search(r'(\d+)\s*[x×]\s*(\d+)', str(resolution or ''), re.I)
    if not match:
        return 'Dimensions unavailable'
    divisor = (4, 2, 1)[size_index] if size_index in (0, 1, 2) else 4
    width, height = (int(v) for v in match.groups())
    # Match encode.py's even-dimension rounding.
    return f'{max(2, (width // divisor) // 2 * 2)} × {max(2, (height // divisor) // 2 * 2)}'


def recent_state(folder: Path) -> str:
    """Classify from the latest report; absent report with worker spec is interrupted."""
    try:
        reports = sorted(folder.glob('*report*.json'), key=lambda p: p.stat().st_mtime, reverse=True)
        if reports:
            data = json.loads(reports[0].read_text(encoding='utf-8'))
            status = str(data.get('status', '')).upper()
            if status == 'PASS': return 'complete'
            if status in ('CANCELLED', 'CANCELED', 'INTERRUPTED'): return 'interrupted'
            if status in ('FAIL', 'FAILED', 'ERROR'): return 'failed'
        if (folder / 'worker.json').is_file(): return 'interrupted'
        return 'preflight incomplete'
    except (OSError, ValueError, TypeError): return 'unknown'


class PreviewWorker:
    """Latest-only, bounded first-frame extraction, retaining cache without touching media."""
    def __init__(self, cache: Path):
        self.cache = Path(cache)
        self.lock = threading.Lock()
        self.generation = 0
        self.process = None
        self.result = None
        self.last_result = None
        self.threads = []
        self.cache_index = {}  # leak-ok: classic fallback window only: one entry per distinct preview

    def request(self, key):
        with self.lock:
            self.generation += 1
            generation = self.generation
            self.result = None
            if self.process and self.process.poll() is None:
                self.process.terminate()
            self.threads = [t for t in self.threads if t.is_alive()]
        thread = threading.Thread(target=self._extract, args=(generation, key), daemon=True)
        self.threads.append(thread)
        thread.start()

    def _extract(self, generation, key):
        path, name, tc, fps, enabled, filename, timecode, choice, *geometry = key
        result = None
        error = ''
        try:
            source = Path(path or '')
            stat = source.stat()
            if not source.is_file(): raise ValueError('source is not a file')
            fingerprint = hashlib.sha256(repr((key, stat.st_size, stat.st_mtime_ns)).encode('utf-8')).hexdigest()
            self.cache.mkdir(parents=True, exist_ok=True)
            with self.lock:
                cached = self.cache_index.get(fingerprint)
            target = cached[0] if cached and cached[0].is_file() else None
            if cached and target: error = cached[1]
            if target is None:
                proc = subprocess.Popen(['ffmpeg', '-nostdin', '-v', 'error', '-i', str(source), '-map', '0:v:0', '-frames:v', '1', '-vf', 'scale=440:248:force_original_aspect_ratio=decrease', '-f', 'image2pipe', '-vcodec', 'png', 'pipe:1'], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                with self.lock:
                    if generation != self.generation:
                        proc.terminate()
                    else:
                        self.process = proc
                try: data, stderr = proc.communicate(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill(); proc.communicate(); raise ValueError('frame extraction timed out')
                if proc.returncode or not data: raise ValueError(stderr.decode('utf-8', 'replace')[:200] or 'frame extraction cancelled')
                from PIL import Image
                im = Image.open(io.BytesIO(data)).convert('RGBA')  # leak-ok: PIL opens an in-memory buffer, not a file
                if enabled and choice == BUILTIN_BURN and (filename or timecode) and tc and fps:
                    from .burnin import make_caption_renderer
                    try:
                        from fractions import Fraction
                        rate = '24000/1001' if str(fps) in ('23.976', '23.98') else '30000/1001' if str(fps) in ('29.97', '29.970') else '60000/1001' if str(fps) in ('59.94', '59.940') else str(Fraction(str(fps)))
                        resolution, index = geometry if geometry else ('', 0)
                        dims = output_dimensions(resolution, index).split(' × ')
                        if len(dims) != 2: raise ValueError('output dimensions unavailable')
                        out_w, out_h = map(int, dims)
                        if out_w > 16384: raise ValueError('output too wide for preview caption')
                        strip = min(64, out_h)
                        renderer, _ = make_caption_renderer(width=out_w, filename=source.name, tc=tc, fps=rate, strip_height=strip, show_filename=filename, show_timecode=timecode)
                        overlay = Image.frombytes('RGBA', (out_w, strip), renderer(0))
                        preview_strip = max(1, round(strip * im.width / out_w))
                        overlay = overlay.resize((im.width, preview_strip), Image.Resampling.LANCZOS)
                        im.alpha_composite(overlay, (0, im.height-preview_strip))
                    except Exception:
                        # Frame remains honest; UI indicates caption rendering could differ.
                        error = 'Built-in caption preview unavailable'
                with self.lock:
                    if generation != self.generation: return
                # Unique per generation and create-only; no source paths are written.
                import uuid
                target = self.cache / (fingerprint + '-' + uuid.uuid4().hex + '.png')
                with target.open('xb') as stream: im.convert('RGB').save(stream, format='PNG')
                with self.lock: self.cache_index[fingerprint] = (target, error)
            result = target
        except Exception as exc:
            error = str(exc)
        with self.lock:
            if generation == self.generation:
                self.result = (key, result, error)
                self.last_result = {'path': str(result) if result else None, 'error': error}
            if self.process is locals().get('proc'): self.process = None

    def poll(self):
        with self.lock:
            result, self.result = self.result, None
            return result

    def close(self):
        with self.lock:
            self.generation += 1
            if self.process and self.process.poll() is None: self.process.terminate()
        for thread in self.threads: thread.join(timeout=9)
