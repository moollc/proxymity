"""UI Controller managing proxy generation jobs, resume/retry workflows, progress parsing, and worker lifecycle."""
from __future__ import annotations
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any
from .common import StageError
from . import osdeps
from .ui_settings import validate_bitrate, validate_scale, save_settings, atomic_write_text

def get_workflow_root() -> Path:
    override = os.environ.get('PROXYMITY_ROOT')
    candidates = [Path(override).expanduser()] if override else []
    candidates.extend(Path(__file__).resolve().parents[1:])
    for c in candidates:
        if (c / 'proxymity' / 'production.py').is_file():
            return c.resolve()
    return Path(__file__).resolve().parents[1]

WORKFLOW_ROOT = get_workflow_root()

def get_recent_jobs_path() -> Path:
    """Returns the recent_jobs.json path; injectable via PROXYMITY_RECENT_JOBS_PATH env var for tests."""
    override = os.environ.get('PROXYMITY_RECENT_JOBS_PATH')
    if override:
        return Path(override)
    return WORKFLOW_ROOT / 'runs' / 'production' / 'recent_jobs.json'

def get_production_settings_path() -> Path | None:
    """Returns the settings.json path; injectable via PROXYMITY_SETTINGS_PATH env var for tests."""
    override = os.environ.get('PROXYMITY_SETTINGS_PATH')
    if override:
        return Path(override)
    return None  # None means use the module default (default_settings_path())

# Legacy alias kept for any direct import; internally always use get_recent_jobs_path()
RECENT_JOBS_FILE = get_recent_jobs_path()

def get_runner_python() -> str:
    return osdeps.runner_python() or sys.executable   # PROXYMITY_PYTHON, else this interpreter

def load_recent_jobs(path: Path | None = None) -> list[dict[str, Any]]:
    target = path if path is not None else get_recent_jobs_path()
    try:
        content = target.read_text(encoding='utf-8')
        data = json.loads(content)
        if isinstance(data, list):
            # verify existing directories
            valid = []
            for item in data:
                if isinstance(item, dict) and 'run_dir' in item:
                    p = Path(item['run_dir'])
                    if p.is_dir():
                        valid.append(item)
            return valid[:15]
    except Exception:
        pass
    return []

def add_recent_job(run_dir: str | Path, project_name: str, clip_count: int,
                   path: Path | None = None) -> None:
    target = path if path is not None else get_recent_jobs_path()
    path_str = str(Path(run_dir).resolve())
    stamp = time.strftime('%Y-%m-%d %H:%M:%S')
    current = load_recent_jobs(target)
    current = [j for j in current if j.get('run_dir') != path_str]
    entry = {
        'run_dir': path_str,
        'folder_name': Path(path_str).name,
        'project_name': project_name,
        'clip_count': clip_count,
        'timestamp': stamp,
    }
    current.insert(0, entry)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(target, json.dumps(current[:15], ensure_ascii=False, indent=2) + '\n')
    except Exception:
        pass

def gate_passes(gate_report_path: str | Path) -> tuple[bool, str]:
    """Native proxy autolinking MUST remain hard-disabled until linked playback is proven."""
    return False, 'Review file generation ready; automatic proxy linking needs compatibility verification.'

def prepare_generation_request(
    snapshot: dict[str, Any],
    output_dir_str: str,
    b24_val: Any,
    b60_val: Any,
    size_val: Any,
    burnname: bool,
    burntc: bool,
    active_profile: str = '',
    verify_full_hash: bool = False,
    settings_path: Path | None = None,
    recent_jobs_path: Path | None = None,
    burn_enabled: bool = True,
    run_root: Path | None = None,   # where the run folder is made; tests pass a temporary folder so they never add runs to the real run history
) -> dict[str, Any]:
    clips = snapshot.get('clips', [])
    if not clips:
        raise StageError("Select one or more video clips in the Media Pool and click Refresh.")

    out_path = Path(output_dir_str).expanduser().resolve()
    if not out_path.is_dir():
        raise StageError(f"Output folder does not exist: {output_dir_str}")

    b24 = validate_bitrate(b24_val, '24p')
    b60 = validate_bitrate(b60_val, '60p')
    scale_divisor, canonical_size = validate_scale(size_val)

    # Save to last used settings (injectable path isolates tests from production prefs)
    _settings_path = settings_path if settings_path is not None else get_production_settings_path()
    save_settings({
        'output': str(out_path),
        'b24': b24,
        'b60': b60,
        'size': canonical_size,
        'burn_enabled': bool(burn_enabled),
        'burnname': bool(burnname),
        'burntc': bool(burntc),
        'active_profile': active_profile,
        'verify_full_hash': bool(verify_full_hash),
    }, _settings_path)

    stamp = time.strftime('%Y%m%d-%H%M%S')
    uid = uuid.uuid4().hex[:8]
    run_dir = (Path(run_root) if run_root is not None else WORKFLOW_ROOT / 'runs' / 'production') / f"{stamp}-{uid}"
    run_dir.mkdir(parents=True, exist_ok=False)

    cfg = {
        'request': {
            'snapshot': snapshot,
            'output_root': str(out_path),
            'run_root': str(run_dir),
            'bitrates': {'24p': b24, '60p': b60},
            'scale_divisor': scale_divisor,
            'burnin_filename': bool(burn_enabled and burnname),
            'burnin_timecode': bool(burn_enabled and burntc),
            'verify_full_hash': bool(verify_full_hash),
        },
        'report': str(run_dir / 'report.json'),
        'progress': str(run_dir / 'progress.json'),
        'cancel': str(run_dir / 'CANCEL'),
        'worker_spec': str(run_dir / 'worker.json'),
    }

    req_path = run_dir / 'request.json'
    atomic_write_text(req_path, json.dumps(cfg, ensure_ascii=False, indent=2) + '\n')
    add_recent_job(run_dir, snapshot.get('project_name', 'Untitled'), len(clips),
                   path=recent_jobs_path)

    return {
        'run_dir': run_dir,
        'request_path': req_path,
        'report_path': Path(cfg['report']),
        'progress_path': Path(cfg['progress']),
        'cancel_path': Path(cfg['cancel']),
        'worker_spec_path': Path(cfg['worker_spec']),
        'log_path': run_dir / 'worker.log',
    }

def prepare_resume_request(
    chosen_folder: str | Path,
    live_snapshot: dict[str, Any],
) -> dict[str, Any]:
    folder = Path(chosen_folder).resolve()
    worker_spec = folder / 'worker.json'
    if not worker_spec.is_file():
        # Check if request.json exists and worker.json is missing because preflight had not finished
        req_file = folder / 'request.json'
        if req_file.is_file():
            raise StageError("Selected run had not completed preflight (no worker.json). Re-run Generate for this folder.")
        raise StageError("Selected folder contains no resumable worker.json.")

    prior_spec = json.loads(worker_spec.read_text(encoding='utf-8'))
    specs = prior_spec.get('specs') or []
    if not specs:
        raise StageError("No job specifications found in worker.json.")

    live_proj_id = live_snapshot.get('project_id')
    expected_proj_id = specs[0]['native'].get('project_id')
    if live_proj_id and expected_proj_id and live_proj_id != expected_proj_id:
        raise StageError("Active Resolve project differs from the saved run; resume blocked to preserve partials.")

    live_clips = {r['clip_id']: r for r in live_snapshot.get('clips', [])}
    for spec in specs:
        native = spec.get('native', {})
        cid = native.get('clip_id')
        row = live_clips.get(cid)
        if not row:
            raise StageError(f"Clip '{cid}' is no longer selected in the Media Pool; resume blocked.")
        if row.get('path') != native.get('source_path'):
            raise StageError(f"Clip '{cid}' source path changed since initial run; resume blocked.")
        if row.get('audio_mapping') != spec.get('qa', {}).get('source_media_pool_mapping'):
            raise StageError(f"Clip '{cid}' audio mapping changed since initial run; resume blocked.")
        if row.get('existing_proxy'):
            raise StageError(f"Clip '{cid}' already has an active proxy link; resume blocked.")
        if spec.get('mapping_context', {}).get('selected_timeline_contexts', []) != row.get('selected_timeline_contexts', []):
            raise StageError(f"Clip '{cid}' selected timeline context changed; resume blocked.")

    stamp = time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:8]
    resume_cfg = {
        'specs': specs,
        'request': prior_spec.get('request'),                       # clips not yet prepared when the run stopped are prepared on resume
        'pending_clip_ids': prior_spec.get('pending_clip_ids') or [],
        'skipped': prior_spec.get('skipped') or [],
        'resume': True,
        'report': str(folder / f'resume-report-{stamp}.json'),
        'progress': str(folder / f'resume-progress-{stamp}.json'),
        'cancel': str(folder / f'CANCEL-{stamp}'),
    }
    control_path = folder / f'resume-worker-{stamp}.json'
    atomic_write_text(control_path, json.dumps(resume_cfg, ensure_ascii=False, indent=2) + '\n')

    return {
        'run_dir': folder,
        'specs': specs,
        'control_path': control_path,
        'report_path': Path(resume_cfg['report']),
        'progress_path': Path(resume_cfg['progress']),
        'cancel_path': Path(resume_cfg['cancel']),
        'worker_spec_path': worker_spec,
        'log_path': folder / f'resume-worker-{stamp}.log',
    }

def prepare_retry_request(
    chosen_folder: str | Path,
    live_snapshot: dict[str, Any],
) -> dict[str, Any]:
    folder = Path(chosen_folder).resolve()
    worker_spec = folder / 'worker.json'
    if not worker_spec.is_file():
        raise StageError("Selected folder contains no worker.json to retry.")

    prior_spec = json.loads(worker_spec.read_text(encoding='utf-8'))
    all_specs = prior_spec.get('specs') or []
    if not all_specs:
        raise StageError("No job specifications found in worker.json.")

    # Validate selected project, paths, mappings and active links as for Resume.
    live = {r['clip_id']: r for r in live_snapshot.get('clips', [])}
    for spec in all_specs:
        native = spec.get('native', {}); row = live.get(native.get('clip_id'))
        if live_snapshot.get('project_id') != native.get('project_id') or not row:
            raise StageError("Project or selected clip differs from saved run; retry blocked.")
        if row.get('path') != native.get('source_path') or row.get('audio_mapping') != spec.get('qa', {}).get('source_media_pool_mapping') or row.get('existing_proxy') or spec.get('mapping_context', {}).get('selected_timeline_contexts', []) != row.get('selected_timeline_contexts', []):
            raise StageError("Source path, mapping or proxy link changed; retry blocked.")
    reports = sorted(folder.glob('*report*.json'), key=lambda p: p.stat().st_mtime, reverse=True)
    # Reports may stop on first failure, so missing jobs are pending, not successful.
    passed = set()
    if reports:
        try:
            report = json.loads(reports[0].read_text(encoding='utf-8'))
            passed = {j.get('clip_id') for j in report.get('jobs', []) if j.get('state') == 'published' and j.get('qa', {}).get('status') == 'PASS'}
        except (OSError, ValueError, TypeError): pass
    selected = [s for s in all_specs if s['native']['clip_id'] not in passed]
    if not selected: raise StageError("All jobs in the selected run have already passed QA. Nothing to retry.")
    import copy
    stamp = time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:8]
    retry_dir = folder / ('retry-' + stamp); retry_dir.mkdir(parents=True, exist_ok=False)
    specs = copy.deepcopy(selected)
    for spec in specs:
        spec['run_id'] = str(spec['run_id']) + '-retry-' + stamp
        if not spec.get('output_layout'):   # older runs nested each attempt in its own folder; the new layouts keep proxies where the user asked
            spec['output_root'] = str(Path(spec['output_root']) / ('retry-' + stamp))
        spec['run_dir'] = str(retry_dir / str(spec['native']['clip_id']))
        spec.pop('resume_requested', None); spec.pop('cancel_file', None); spec.pop('progress_file', None)
    cfg = {'specs': specs, 'request': prior_spec.get('request'), 'pending_clip_ids': prior_spec.get('pending_clip_ids') or [], 'worker_spec': str(retry_dir / 'worker.json'), 'resume': False, 'report': str(retry_dir / 'report.json'), 'progress': str(retry_dir / 'progress.json'), 'cancel': str(retry_dir / 'CANCEL')}
    control_path = retry_dir / 'worker.json'
    atomic_write_text(control_path, json.dumps(cfg, ensure_ascii=False, indent=2) + '\n')
    return {'run_dir': retry_dir, 'specs': specs, 'control_path': control_path,
            'report_path': Path(cfg['report']), 'progress_path': Path(cfg['progress']),
            'cancel_path': Path(cfg['cancel']), 'worker_spec_path': control_path, 'log_path': retry_dir / 'worker.log'}

def parse_progress(
    progress_path: Path | None,
    started_at: float | None = None,
) -> dict[str, Any]:
    if not progress_path or not progress_path.is_file():
        return {
            'percent': 0,
            'percent_text': '0%',
            'status_line': 'Initializing preflight and source analysis...',
            'eta_text': '',
            'state': 'starting',
        }

    try:
        data = json.loads(progress_path.read_text(encoding='utf-8'))
    except Exception:
        return {
            'percent': 0,
            'percent_text': '0%',
            'status_line': 'Reading progress...',
            'eta_text': '',
            'state': 'running',
        }

    state = str(data.get('state', 'running')).lower()
    total_clips = max(1, int(data.get('total', 1)))
    current_clip = max(1, int(data.get('current', 1)))
    frame = int(data.get('frame', 0))
    frame_count = max(1, int(data.get('frame_count', 1)))
    clip_name = data.get('clip', '')

    clip_fraction = min(1.0, frame / frame_count)
    overall_fraction = ((current_clip - 1) + clip_fraction) / total_clips
    pct = max(0, min(100, int(overall_fraction * 100)))

    if state == 'complete' or state == 'pass':
        pct = 100

    eta_str = ''
    if state == 'encoding' and 0 < pct < 100 and started_at:
        elapsed = max(1.0, time.monotonic() - started_at - float(data.get('paused_s') or 0))   # time stood still does not count
        remaining_sec = max(0, int(elapsed * (100 - pct) / pct))
        eta_str = f"ETA: {remaining_sec // 60}m {remaining_sec % 60:02d}s"

    clip_info = f"[{current_clip}/{total_clips}] {clip_name}" if clip_name else f"Clip {current_clip}/{total_clips}"
    frame_info = f" (frame {frame}/{frame_count})" if frame > 0 else ""
    status_line = f"{state.upper()}: {clip_info}{frame_info}"

    paused = data.get('paused')
    if paused:
        status_line = f"PAUSED ({paused}): {clip_info}{frame_info}"
        eta_str = ''
    if data.get('error'):
        status_line = f"ERROR: {data['error']}"

    clip_pct = 100 if state in ('complete', 'pass') else max(0, min(100, int(clip_fraction * 100)))
    return {
        'percent': pct,
        'percent_text': f"{pct}%",
        'status_line': status_line,
        'eta_text': eta_str,
        'state': state,
        'paused': str(paused) if paused else None,
        'clip_percent': clip_pct,
        'current': current_clip,
        'total': total_clips,
        'frame': frame,
        'frame_count': frame_count,
    }

def safe_cancel_worker(
    worker_proc: subprocess.Popen | None,
    cancel_file: Path | None,
    timeout: float = 4.0,
) -> bool:
    if not worker_proc or worker_proc.poll() is not None:
        return True

    if cancel_file:
        try:
            cancel_file.write_text('cancel requested\n', encoding='utf-8')
        except Exception:
            pass

    # Wait gracefully for worker to complete child cleanup and exit
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        if worker_proc.poll() is not None:
            return True
        time.sleep(0.1)

    # Never kill the worker while it owns children: leave it alive to finish cleanup.
    return False
