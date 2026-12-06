"""Production job driver (trust rules 1-4, 6, 7). Folders come from host grants; the worker runs through guard_prod.py
in its own process group, tagged with the supervisor's owner tag. Cancel is cooperative first; then only owned pids are stopped."""
from __future__ import annotations
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any
import proc_tree
from proxymity import osdeps
from proxymity import ui_controller as ctl
from proxymity.common import StageError, canonical_hash
from proxymity.duplicates import dedupe_clips
from proxymity.ui_native import filter_snapshot
from proxymity.ui_settings import atomic_write_text, save_settings, validate_bitrate, validate_levels, validate_scale
from proxymity.formats import DEFAULT_FORMAT, DEFAULT_PRORES_ENCODER, validate_format, validate_prores_encoder
from proxymity.burnin_layout import CLASSIC, validate_style_reference as validate_style, layout_for, validate_layout
from proxymity.luts import validate_lut_id
from prod_folders import CACHE_ROOTS, RunRegistry, check_output, _sha
from prod_selection import selection_fingerprint, source_paths, stable_identity

HERE = Path(__file__).resolve().parent
COPY_ROOT = HERE.parent   # repo proxymity (holds proxymity)


def _resume_settings(settings):
    """Effective job settings, including the immutable burn-in layout snapshot."""
    burn = bool(settings['burn_enabled'])
    style = validate_style(settings.get('burnin_style', CLASSIC))
    layout = ({'items': []} if not burn else
              validate_layout(settings.get('burnin_layout')) if style.startswith('user:') else layout_for(style))
    scale, _ = validate_scale(settings['size'])
    return {
        'format': validate_format(settings.get('format', DEFAULT_FORMAT)),
        'prores_encoder': validate_prores_encoder(settings.get('prores_encoder', DEFAULT_PRORES_ENCODER)),
        'lut': settings.get('lut'), 'bitrates': {'24p': validate_bitrate(settings['b24'], '24p'), '60p': validate_bitrate(settings['b60'], '60p')},
        'scale_divisor': scale, 'burnin_enabled': burn, 'burnin_style': style, 'burnin_layout': layout,
        'burnin_filename': bool(burn and settings['burnname']), 'burnin_timecode': bool(burn and settings['burntc']),
        'burnin_frame': bool(burn and settings.get('burn_frame', True)), 'burnin_rate': bool(burn and settings.get('burn_rate', True)),
        'burnin_res': bool(burn and settings.get('burn_res', False)), 'burnin_custom': str(settings.get('burn_custom', '')) if burn else '',
        'decode_method': 'frames' if settings.get('decode_quiet', True) else 'render',
        'verify_full_hash': bool(settings['verify_full_hash']), 'hw_decode': bool(settings.get('hw_decode', False)),
        'replicate_levels': validate_levels(settings.get('replicate_levels', 1)) if settings.get('replicate') else 0,
    }


class ProductionDriver:
    def __init__(self, grants, *, settings_path, recent_path, copy_root=COPY_ROOT, cache_roots=None):
        self.grants = grants
        self.settings_path = Path(settings_path)
        self.recent_path = Path(recent_path)
        self.copy_root = Path(copy_root)
        self.cache_roots = list(cache_roots or CACHE_ROOTS)
        self.proc = None
        self.req: dict[str, Any] | None = None
        self.started = None
        self.fp = None
        self.identities: dict[str, Any] = {}
        self.expected = None
        self._registry: RunRegistry | None = None
        self.escalations: list[dict[str, Any]] = []
        self.reel: dict[str, Any] | None = None   # armed by the Make reel box; consumed (once) by the next prepare()

    def registry(self) -> RunRegistry:
        self.grants.check_current()
        if self._registry is None or self._registry.root != self.grants.run_root:
            self._registry = RunRegistry(self.grants.run_root)
        return self._registry

    def _idle(self) -> None:
        if self.proc and self.proc.poll() is None:
            raise StageError('A worker is already active.')

    def _check_sources(self, identities: dict) -> None:
        for path, ident in identities.items():
            if stable_identity(path) != ident:
                raise StageError('A source file changed; blocked before launch.')

    def prepare(self, shown, live, included, output, settings):
        """Generate: write the request in a new run folder under the granted run root. Nothing is launched here."""
        self._idle()
        self.grants.check_current()
        if Path(output).resolve(strict=True) != self.grants.output:
            raise StageError('Output folder is not the host grant')
        if selection_fingerprint(shown) != selection_fingerprint(live):
            raise StageError('Selection changed since it was shown; refresh before generating. No job was started.')
        snap = filter_snapshot(shown, live, set(included))
        if not snap['clips']:
            raise StageError('Include at least one clip.')
        snap['clips'], duplicates = dedupe_clips(snap['clips'])   # the same file listed twice: one proxy (or a clear refusal if the two items differ)
        reel_cfg = self._reel_for_run(snap, settings, output)
        sources = source_paths(snap)
        proxies = [str(r['existing_proxy']) for r in snap['clips'] if r.get('existing_proxy')]
        check_output(self.grants.output, sources, proxies, self.cache_roots)
        b24 = validate_bitrate(settings['b24'], '24p')
        b60 = validate_bitrate(settings['b60'], '60p')
        scale_divisor, size = validate_scale(settings['size'])
        fmt = validate_format(settings.get('format', DEFAULT_FORMAT))
        prores_encoder = validate_prores_encoder(settings.get('prores_encoder', DEFAULT_PRORES_ENCODER))
        style_id = validate_style(settings.get('burnin_style', CLASSIC))
        burn = bool(settings['burn_enabled'])
        if not burn:
            burn_layout = {'items': []}
        elif style_id.startswith('user:'):
            burn_layout = validate_layout(settings.get('burnin_layout'))
        else:
            burn_layout = layout_for(style_id)
        lut = settings.get('lut')
        if lut is not None and type(lut) is not dict:
            raise StageError('LUT record is malformed')
        lut_id = validate_lut_id(settings.get('lut_id') or '')
        reg = self.registry()
        run_dir = reg.create_run()
        save_settings({'output': str(self.grants.output), 'b24': b24, 'b60': b60, 'size': size,
                       'burn_enabled': bool(settings['burn_enabled']), 'burnname': bool(settings['burnname']),
                       'burntc': bool(settings['burntc']), 'burn_frame': bool(settings.get('burn_frame', True)),
                       'burn_rate': bool(settings.get('burn_rate', True)), 'burn_res': bool(settings.get('burn_res', False)),
                       'burn_custom': str(settings.get('burn_custom', '')), 'active_profile': settings.get('active_profile', ''),
                       'verify_full_hash': bool(settings['verify_full_hash']), 'format': fmt, 'prores_encoder': prores_encoder, 'lut_id': lut_id, 'burnin_style': style_id, 'decode_quiet': bool(settings.get('decode_quiet', True)), 'hw_decode': bool(settings.get('hw_decode', False)), 'replicate': bool(settings.get('replicate', False)),
                       'replicate_levels': validate_levels(settings.get('replicate_levels', 1))}, self.settings_path)
        burn = bool(settings['burn_enabled'])
        reel_levels_off = bool(reel_cfg and reel_cfg['work_root'])   # parts of a 'reel only' run live in one flat hidden folder
        levels = validate_levels(settings.get('replicate_levels', 1)) if settings.get('replicate') else 0
        cfg = {
            'request': {'snapshot': snap, 'duplicates': duplicates, 'output_root': (reel_cfg['work_root'] if reel_cfg and reel_cfg['work_root'] else str(self.grants.output)), 'reel': reel_cfg, 'run_root': str(run_dir),
                        'format': fmt, 'prores_encoder': prores_encoder, 'lut': lut, 'bitrates': {'24p': b24, '60p': b60}, 'scale_divisor': scale_divisor,
                        'burnin_filename': bool(burn and settings['burnname']), 'burnin_timecode': bool(burn and settings['burntc']),
                        'burnin_frame': bool(burn and settings.get('burn_frame', True)), 'burnin_rate': bool(burn and settings.get('burn_rate', True)),
                        'burnin_res': bool(burn and settings.get('burn_res', False)), 'burnin_custom': str(settings.get('burn_custom', '')) if burn else '',
                        'burnin_enabled': burn, 'burnin_style': style_id, 'burnin_layout': burn_layout, 'decode_method': 'frames' if settings.get('decode_quiet', True) else 'render',
                        'verify_full_hash': bool(settings['verify_full_hash']), 'hw_decode': bool(settings.get('hw_decode', False)), 'replicate_levels': 0 if reel_levels_off else levels},
            'report': str(run_dir / 'report.json'), 'progress': str(run_dir / 'progress.json'),
            'cancel': str(run_dir / 'CANCEL'), 'worker_spec': str(run_dir / 'worker.json'),
            'voice_pref': str(Path(self.settings_path).with_name('voice-alerts.json')),   # read when the run ends, so the toggle works during a run
        }
        request_path = run_dir / 'request.json'
        atomic_write_text(request_path, json.dumps(cfg, ensure_ascii=False, indent=2) + '\n')
        ctl.add_recent_job(run_dir, snap.get('project_name', 'Untitled'), len(snap['clips']), path=self.recent_path)
        identities = {p: stable_identity(p) for p in sources}
        reg.record(run_dir, parent=None, fingerprint=selection_fingerprint(live), sources=identities,
                   clip_ids=[r['clip_id'] for r in snap['clips']], project_id=snap.get('project_id'))
        self.req = {'run_dir': run_dir, 'request_path': request_path, 'report_path': run_dir / 'report.json',
                    'progress_path': run_dir / 'progress.json', 'cancel_path': run_dir / 'CANCEL',
                    'worker_spec_path': run_dir / 'worker.json', 'log_path': run_dir / 'worker.log'}
        self.fp, self.identities, self.expected = selection_fingerprint(live), identities, live
        return self.req

    def arm_reel(self, spec):
        """Remember the Make reel choices for the next run only (nothing is written or started here)."""
        self.reel = dict(spec) if spec else None

    def _reel_for_run(self, snap, settings, output):
        """If a reel is armed: take it (once), keep clips whose proxy already exists out of the encode queue, and for 'reel only' send the new proxies to a hidden
        work folder instead of the output folder. Returns the worker's reel block, or None."""
        if not self.reel:
            return None
        from proxymity.production import replicated_folders
        spec, self.reel = dict(self.reel), None
        levels = validate_levels(settings.get('replicate_levels', 1)) if settings.get('replicate') else 0
        order_ids = [r['clip_id'] for r in snap['clips']]
        existing = {}
        for r in snap['clips']:
            made = Path(output).joinpath(*replicated_folders(r['path'], levels), Path(r['path']).stem + '.mov')
            if spec.get('use_existing', True) and made.is_file():   # unticked 'Use existing proxies' (reel only): render fresh ones into the work folder instead
                existing[r['clip_id']] = str(made)
        snap['clips'] = [r for r in snap['clips'] if r['clip_id'] not in existing]
        if not snap['clips']:
            raise StageError('Every ticked clip already has a proxy: use Make reel to join them without rendering again.')
        work = ''
        if spec['mode'] == 'only':
            work = str(Path(output) / '.Proxymity-reel-parts' / (spec['name'] + '-' + os.urandom(3).hex()))
            Path(work).mkdir(parents=True)   # the worker needs an existing folder; removed again when the reel verifies
        return {**spec, 'folder': str(output), 'order_ids': order_ids, 'existing': existing, 'work_root': work}

    def prepare_existing(self, folder, live, action, settings=None):
        """Resume or retry: only a run this backend recorded, whose manifest, selection and sources still match."""
        self._idle()
        real, entry, classification = self.registry().classify(folder)
        want = {'resume': 'interrupted', 'retry': 'failed'}[action]
        if classification != want:
            raise StageError(f'Run is not eligible for {action}')
        if selection_fingerprint(live) != entry['fingerprint']:
            raise StageError('Selection differs from this saved run; blocked to preserve partials.')
        self._check_sources(entry['sources'])
        if action == 'resume':
            saved = json.loads((real / 'request.json').read_text(encoding='utf-8'))['request']
            try:
                self.grants.check_current()
                grant = Path(self.grants.output).resolve(strict=True)
                saved_output = Path(saved['output_root']).resolve(strict=True)
                reel = saved.get('reel') or {}
                owner = Path(reel.get('folder') or saved['output_root']).resolve(strict=True)
                if not grant.is_dir() or owner != grant or not saved_output.is_dir() or not (saved_output == grant or (reel.get('work_root') and grant in saved_output.parents)):
                    raise ValueError('output grant changed')
                worker = json.loads((real / 'worker.json').read_text(encoding='utf-8'))
                for spec in worker.get('specs') or []:
                    output = Path(spec['output_root']).resolve(strict=True)
                    if not output.is_dir() or not (output == saved_output or saved_output in output.parents):
                        raise ValueError('saved output is outside grant')
            except (OSError, ValueError, TypeError, KeyError, StageError):
                raise StageError('This run belongs to a different output folder. Choose that folder first.') from None
            current = _resume_settings(settings) if settings is not None else None
            # Reel-only jobs deliberately store zero levels for their temporary parts.
            if current is not None and saved.get('reel') and saved['reel'].get('work_root'):
                current['replicate_levels'] = 0
            if current is None or canonical_hash(current) != canonical_hash({k: saved.get(k) for k in current}):
                raise StageError('Settings changed since this run started. Press Generate for a new run, or put the settings back.')
        req = (ctl.prepare_resume_request if action == 'resume' else ctl.prepare_retry_request)(real, live)
        if action == 'retry':
            spec_clips = [s['native']['clip_id'] for s in req['specs']]
            self.registry().record(req['run_dir'], parent=entry['rel'], fingerprint=entry['fingerprint'],
                                   sources=entry['sources'], clip_ids=spec_clips, project_id=entry['project_id'])
        self.req = req
        self.fp, self.identities, self.expected = entry['fingerprint'], entry['sources'], live
        return req

    def launch(self, live):
        """Final check at launch, then start guard_prod.py in its own session (process group led by the new pid)."""
        self._idle()
        self.grants.check_current()
        if selection_fingerprint(live) != self.fp:
            raise StageError('Selection changed before launch; no worker started.')
        self._check_sources(self.identities)
        req = self.req
        control = Path(req.get('request_path') or req['control_path'])
        envelope = {'control': str(control), 'control_sha256': _sha(control), 'identities': self.identities,
                    'workspace': str(self.grants.run_root), 'report': str(req['report_path']), 'parent_pid': os.getpid()}
        env_path = req['log_path'].with_suffix('.guard.json')
        with env_path.open('x', encoding='utf-8') as f:
            json.dump(envelope, f)
        log = req['log_path'].open('x', encoding='utf-8')
        env = {**os.environ, 'PYTHONPATH': str(self.copy_root), 'PYTHONDONTWRITEBYTECODE': '1', **osdeps.utf8_env()}
        try:
            # Same runner interpreter the classic utility uses (it has PIL, needed by the burn-in path).
            # Windows: created suspended, put in a Job Object (whole tree ends together), then started; macOS: Popen, the new session does that
            self.proc = osdeps.spawn_owned([ctl.get_runner_python(), str(HERE / 'guard_prod.py'), str(env_path)], what='the proxy worker',
                                           cwd=str(self.copy_root), env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                           close_fds=True, **osdeps.launch_kwargs(group=True))
        except osdeps.JobError as exc:
            raise StageError(str(exc)) from exc   # the worker was stopped; no run started
        finally:
            log.close()
        self.started = time.monotonic()
        return self.proc

    def progress(self):
        return ctl.parse_progress(self.req['progress_path'], self.started)

    def result(self):
        if not self.proc or self.proc.poll() is None:
            return None
        try:
            report = json.loads(self.req['report_path'].read_text(encoding='utf-8'))
        except (OSError, ValueError):
            report = None
        return {'exit': self.proc.returncode, 'report': report,
                'passed': self.proc.returncode == 0 and isinstance(report, dict) and report.get('status') == 'PASS'}

    def escalate(self, wait: float = 4.0, grace: float = 1.0) -> dict[str, Any] | None:
        """Cooperative cancel was requested. If the worker is still alive after `wait` seconds, stop its owned tree
        (descendants plus owner tag) and then its own process group. Only pids this driver started are signalled."""
        end = time.monotonic() + wait
        while self.proc and self.proc.poll() is None and time.monotonic() < end:
            time.sleep(0.1)
        if not self.proc or self.proc.poll() is not None:
            return None
        pid = self.proc.pid
        led = osdeps.group_led_by(pid)
        rep: dict[str, Any] = {'pid': pid, 'group_led_by_us': led,
                               'tree': proc_tree.stop_owned_tree(pid, os.environ.get(proc_tree.OWNER_ENV), grace=grace)}
        if self.proc.poll() is None and led:
            try:
                osdeps.group_signal(pid, 'term')
            except ProcessLookupError:
                pass
            time.sleep(grace)
            if self.proc.poll() is None:
                try:
                    osdeps.group_signal(pid, 'kill')
                except ProcessLookupError:
                    pass
        try:
            self.proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        rep['worker_alive'] = self.proc.poll() is None
        self.escalations.append(rep)
        del self.escalations[:-50]   # the last 50 reports are enough
        return rep
