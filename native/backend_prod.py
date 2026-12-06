"""Production backend (staged, NOT installed). Reuses the hardened supervisor relay, the read-only Resolve bridge,
the capability Controller, the settings service and the production worker.

Wire protocol, one JSON object per line on stdin; one JSON reply per line on stdout:
  {"kind":"renderer","id":"<opt>","request":{"action":...,"payload":{...}}}   page request, wrapped by the host
  {"kind":"grant","id":"<opt>","payload":{"output_dir":"/abs","run_root":"/abs"}}  host only: folder grant
  {"kind":"choose_run","id":"<opt>","payload":{"run_dir":"/abs"}}                host only: saved run chosen by host
The renderer can never supply a path: path-like or grant-like fields are refused, and folder actions from the page are refused.
Selection fingerprint: state carries `selection_fingerprint`; generate must echo it and match the live read.
Media (preview_media.py): state carries per-clip `thumb` and the inspected clip's `preview` (status, reason, ver and, the first
time a version is sent, a JPEG data URI). Generation of media is asynchronous; polls only read what is ready.
There is no injection parameter for production. Tests use test_entry_synthetic.py, which is not a production entry.
"""
from __future__ import annotations
import importlib.util
import collections
import copy
import json
import os
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
COPY_ROOT = HERE.parent   # repo proxymity (holds proxymity)
# The dailies copy must win: import it before the read-only bridge (which prepends the original workflow root to sys.path).
# Resolve starts scripts with a minimal PATH; make sure ffmpeg/ffprobe are findable (inherited by the encode worker).
import shutil as _shutil
sys.path[:0] = [str(HERE), str(COPY_ROOT)]
import proxymity  # noqa: E402  (copy)
from proxymity import osdeps  # noqa: E402  (every operating-system difference)
if not (_shutil.which('ffmpeg') and _shutil.which('ffprobe')):   # Resolve starts scripts with a minimal PATH
    os.environ['PATH'] = os.pathsep.join([*osdeps.tool_dirs(), os.environ.get('PATH', osdeps.minimal_path())])
from proxymity import voice  # noqa: E402
from proxymity import reel  # noqa: E402  (dailies reel: join finished proxies into one file)
from proxymity.production import extra_tracks  # noqa: E402
from proxymity.common import StageError  # noqa: E402
_ro_spec = importlib.util.spec_from_file_location('readonly_bridge', HERE / 'readonly_backend_original_copy.py')
readonly = importlib.util.module_from_spec(_ro_spec)
_ro_spec.loader.exec_module(readonly)
ReadOnlyBridge = readonly.ReadOnlyBridge
from controller import Controller  # noqa: E402
from settings_service import SettingsService, IsolatedFileStore, FIELDS as SETTING_FIELDS  # noqa: E402
import proc_tree  # noqa: E402
import proxy_linker  # noqa: E402
from prod_driver import ProductionDriver  # noqa: E402
from prod_folders import Grants  # noqa: E402
from prod_selection import selection_fingerprint  # noqa: E402
import preview_media  # noqa: E402  (staged; real first-frame thumbnails and burn-in previews)
import playback_registry  # noqa: E402  (playback ids for the current run's published outputs; host-only resolve)
import audio_levels  # noqa: E402  (per-frame channel levels for the live meters)
import preview_frames  # noqa: E402  (scrub/play the selected source clip before any render)
from proxymity.ui_routing import parse_slot_routing  # noqa: E402
from proxymity import resolve_decode  # noqa: E402
from proxymity import duplicates as duplicates_mod  # noqa: E402
from proxymity import production as production_mod  # noqa: E402
from proxymity.saved_lists import SavedLists  # noqa: E402  (named lists of clips with their own settings)
import speed_meter  # noqa: E402  (live frames per second from the progress numbers)
import console_text  # noqa: E402  (plain text for the Console panel)
import console_events  # noqa: E402  (live console event ring)
import clip_support  # noqa: E402  (per-clip support check: unsupported clips are skipped, not batch-fatal)
from proxymity import formats as fmts  # noqa: E402  (output format table)
from proxymity import burnin_layout as bstyles  # noqa: E402  (burn-in styles: layouts drawn by Proxymity)
from proxymity.burnin_presets import PresetStore  # noqa: E402
from proxymity.ui_settings import migrate_burnin_keys, validate_burn_custom  # noqa: E402
from proxymity import luts as luts_mod  # noqa: E402  (LUT listing: ids only, never a path from the page)
from proxymity.encode import sha256 as _sha256  # noqa: E402

assert Path(proxymity.__file__).resolve().is_relative_to(COPY_ROOT.resolve()), proxymity.__file__

FOLDER_ACTIONS = {'choose_output', 'choose_run'}
JOB_ACTIONS = {'generate', 'cancel', 'finish_stop', 'resume', 'retry', 'open_output', 'open_report', 'open_log', 'job_state'}
BRIDGE_ACTIONS = {'state', 'refresh', 'inspect', 'include', 'update', 'persist', 'apply', 'save', 'reset'}
FORBIDDEN_FIELDS = {'output_dir', 'run_root', 'run_dir', 'path', 'output', 'folder', 'report_path', 'log_path', 'grant', 'kind', 'request'}
USER_CONSOLE_ACTIONS = frozenset({
    'generate', 'cancel', 'finish_stop', 'pause', 'resume', 'retry', 'list_save', 'list_load', 'list_remove',
    'reel_arm', 'reel_now', 'reel_clear', 'reel_cancel', 'routing', 'update', 'persist', 'apply', 'save', 'reset',
    'refresh', 'inspect', 'include', 'voice', 'voice_config', 'autolink', 'follow', 'open_report', 'open_log',
})
# Image data per reply, in characters. The host and supervisor cap a reply at 2 MiB; images are sent once per version.
REPLY_MEDIA_BUDGET = 1_500_000


def _has_forbidden(value) -> bool:
    if isinstance(value, dict):
        return any(k in FORBIDDEN_FIELDS or _has_forbidden(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_has_forbidden(v) for v in value)
    if isinstance(value, str):
        import re
        return ('\x00' in value or value.startswith(('/', '~', '\\')) or value.lower().startswith('file:')
                or re.match(r'^[A-Za-z]:', value) is not None or '..' in value.replace('\\', '/').split('/'))
    return False


class InterfaceLog:
    """Errors the user never sees (page script errors, and backend errors that are turned into a polite message) go to a small log file
    beside the settings: one JSON line each, repeated lines merged for a minute, the file kept under 1 MB. Never raises."""
    MAX_BYTES = 1_000_000

    def __init__(self, path, *, ring=None):
        self.path = Path(path)
        self._last: dict = {}
        self._lock = threading.Lock()
        self._ring = ring

    def write(self, source: str, message: str, where: str = '') -> None:
        try:
            msg = str(message)[:600]
            key = (source, msg, where)
            now = time.time()
            with self._lock:
                if now - self._last.get(key, 0) < 60:
                    return
                self._last[key] = now
                if len(self._last) > 200:
                    self._last.clear()
                try:
                    if self.path.exists() and self.path.stat().st_size > self.MAX_BYTES:
                        os.replace(self.path, self.path.with_name(self.path.name + '.1'))
                except OSError:
                    pass
                with self.path.open('a', encoding='utf-8') as fh:
                    fh.write(json.dumps({'ts': time.strftime('%Y-%m-%d %H:%M:%S'), 'source': source, 'where': str(where)[:160], 'message': msg}, ensure_ascii=False) + '\n')
            if self._ring:
                level = 'error' if 'error' in source else ('warn' if 'rejection' in source else 'info')
                category = 'page' if source.startswith('page') else 'backend'
                self._ring.append(level, category, msg, where=str(where)[:160])
        except Exception:
            pass



class ProductionBackend:
    def __init__(self, reader, *, settings_path, profiles_path, recent_path, reader_kind='live', host_open=None,
                 copy_root=COPY_ROOT, cache_roots=None, lut_roots=None, ids_reader=None):
        if reader_kind not in ('live', 'injected-test'):
            raise ValueError('unknown reader kind')
        self.reader_kind = reader_kind
        self.lock = threading.RLock()
        self.grants = Grants(cache_roots)
        self.driver = ProductionDriver(self.grants, settings_path=settings_path, recent_path=recent_path,
                                       copy_root=copy_root, cache_roots=cache_roots)
        self.route_overrides = {}   # clip_id -> {output slot (1..N): source channel index; 0 = silent}. Page-chosen, validated here.
        self._hold_selection = False   # True only while Generate/Resume/Retry start with 'Follow bin' off: the loaded list is used, not Resolve's current selection
        self._recall = None            # a loaded saved list: [{'clip_id','path','name'}] read from Resolve by id on every read, whatever is selected in Resolve
        self._recall_info = None       # what the window says about it (name, how many found, what was missing)
        self._raw_reader = reader
        self._ids_reader = ids_reader or self._ids_from_reader(reader)
        self._lists = SavedLists(Path(settings_path).with_name('saved-lists'))
        self.bridge = ReadOnlyBridge(self._routed(reader))
        self.bridge.settings = SettingsService(IsolatedFileStore(Path(settings_path), Path(profiles_path)))
        self.host_open = host_open or (lambda path: None)
        self.controller = Controller(self.bridge, self.driver, lambda: None, lambda: None, self._open_path)
        self.displayed_fp = None
        self.opened: collections.deque = collections.deque(maxlen=200)   # the last 200 items opened for the user (tests read it)
        self.escalation_threads: list[threading.Thread] = []
        self.pending_open = None  # host-only: validated path the host may open (never shown to the page)
        self.previews = preview_media.PreviewService()
        self.frames = preview_frames.FrameService()
        self.levels = audio_levels.LevelService()
        self.monitor = audio_levels.MonitorService()   # waveforms + sound of every output channel, camera and linked recordings
        self.console_ring = console_events.ConsoleRing()
        self._console_watch = {'progress_sig': None, 'worker_off': 0, 'ffmpeg_off': 0, 'ffmpeg_path': None, 'report_path': None}
        self._report_summary_cache = None  # one report signature and its path-free summary
        self.ilog = InterfaceLog(Path(settings_path).with_name('interface-errors.log'), ring=self.console_ring)
        self._route_note = ''           # what the last group routing change did (shown under the channel cards)
        self._links: dict = {}          # clip id -> {'status', 'reason'} of linking its proxy in Resolve
        self._link_manual: list = []    # explicit "Link proxy in Resolve" requests from the clip menu
        self._link_snap = (None, None)  # (request path, parsed run snapshot)
        threading.Thread(target=self._link_loop, daemon=True, name='proxy-linker').start()
        self._frame_ctx = {'paths': {}, 'show_name': False, 'show_tc': False, 'style': '', 'lut': None, 'lut_blocked': False}
        self.support = clip_support.SupportService()
        self.playback = playback_registry.PlaybackRegistry()
        self.luts = luts_mod.LutService(lut_roots)
        self.burnin_store = PresetStore(Path(settings_path).with_name('burnin-presets') if reader_kind == 'injected-test' else None)
        self._burnin_resolve_names = []
        self._burnin_resolve_error = None
        self._burnin_last_action = None
        self.controller.options_provider = self._job_options
        self.skipped = []
        self._reel_job = {'busy': False, 'percent': 0, 'result': None, 'cancel': False, 'name': ''}  # leak-ok: fixed keys, only ever updated in place
        self._reel_thread = None
        self._speed = speed_meter.SpeedMeter()
        self._dup_ids: dict = {}   # primary clip id -> clip ids of its duplicates in the running/last run (replaced each tick)
        self._sent_versions: set[str] = set()  # media versions whose data URI already reached the page

    @staticmethod
    def _ids_from_reader(reader):
        """Tests and fixtures: the clips of a saved list taken from whatever the injected reader returns (by clip id, else by path)."""
        def read(wanted):
            snap = copy.deepcopy(reader())
            by_id = {r.get('clip_id'): r for r in snap.get('clips', [])}
            by_path: dict = {}
            for r in snap.get('clips', []):
                by_path.setdefault(r.get('path'), []).append(r)
            rows, used, missing = [], set(), []
            for w in wanted:
                r = by_id.get(w.get('clip_id')) or next((c for c in by_path.get(w.get('path'), []) if c['clip_id'] not in used), None)
                if r is None:
                    missing.append(str(w.get('name') or w.get('clip_id')))
                    continue
                if r['clip_id'] not in used:
                    used.add(r['clip_id']); rows.append(r)
            snap['clips'] = rows
            return snap, missing
        return read

    # ---- audio routing (the user's per-channel source choice) -----------------
    def _routed(self, reader):
        """Every snapshot this backend reads (shown, live, Generate) carries the same routing, so the fingerprint stays consistent."""
        def read():
            if self._recall is not None:   # a saved list is loaded: its clips, read from Resolve by id (details stay current; the selection in Resolve does not matter)
                return self._apply_routing(self._ids_reader(self._recall)[0])
            if self._hold_selection:   # 'Follow bin' is off: what was loaded (and shown) is what is processed, however the selection in Resolve has moved since
                held = self.bridge.queue._snapshot
                if held is not None:
                    return copy.deepcopy(held)
            return self._apply_routing(reader())
        return read

    @staticmethod
    def _slot_sources(mapping, n):
        """Source channel index per output slot 1..n for a Media Pool mapping (0 = silent), exactly as the audio plan reads it."""
        out = []
        tracks = mapping.get('track_mapping') if isinstance(mapping.get('track_mapping'), dict) else {}
        for key in sorted(tracks, key=lambda x: int(x) if str(x).isdigit() else 0):
            row = tracks[key]
            if not isinstance(row, dict) or not isinstance(row.get('channel_idx'), list):
                continue
            for raw in row['channel_idx']:
                try:
                    idx = int(raw)
                except (TypeError, ValueError):
                    idx = 0
                out.append(0 if row.get('mute') or idx < 0 else idx)
        while len(out) < n:
            out.append(len(out) + 1)
        return out[:n]

    @staticmethod
    def _total_channels(mapping):
        n = mapping.get('embedded_audio_channels') if isinstance(mapping.get('embedded_audio_channels'), int) else 0
        linked = mapping.get('linked_audio') if isinstance(mapping.get('linked_audio'), dict) else {}
        for v in linked.values():
            try:
                n += max(0, int(v.get('channels') or 0)) if isinstance(v, dict) else 0
            except (TypeError, ValueError):
                pass
        return n

    def _apply_routing(self, snap):
        if not self.route_overrides or not isinstance(snap, dict) or not isinstance(snap.get('clips'), list):
            return snap
        out, rows = dict(snap), []
        for row in snap['clips']:
            ov = self.route_overrides.get(row.get('clip_id')) if isinstance(row, dict) else None
            m = row.get('audio_mapping') if ov else None
            if ov and isinstance(m, dict) and isinstance(m.get('embedded_audio_channels'), int) and m['embedded_audio_channels'] > 0:
                n = m['embedded_audio_channels']
                cur = self._slot_sources(m, n)
                new = dict(m)
                new['routing_custom'] = True
                new['track_mapping'] = {str(i): {'channel_idx': [ov.get(i, cur[i - 1])], 'mute': False} for i in range(1, n + 1)}
                row = dict(row)
                row['audio_mapping'] = new
            rows.append(row)
        out['clips'] = rows
        return out

    def _routing_options(self, row):
        m = row['audio_mapping']
        total = self._total_channels(m)
        probe = dict(row)
        probe['audio_mapping'] = dict(m, track_mapping={'1': {'channel_idx': list(range(1, total + 1)), 'mute': False}})
        slots = parse_slot_routing(probe)['slots']
        opts = [{'idx': 0, 'label': 'Silent'}]
        for s in slots[:total]:
            label = s['desc']
            opts.append({'idx': s['slot'], 'label': label, 'missing': bool(s.get('missing'))})
        return opts

    def _attach_routing(self, state):
        routing = state.get('routing')
        snap = self.bridge.queue._snapshot
        if not isinstance(routing, dict) or not isinstance(snap, dict):
            return
        row = next((r for r in snap.get('clips', []) if r.get('clip_id') == state.get('inspected')), None)
        m = row.get('audio_mapping') if row else None
        if not isinstance(m, dict) or not isinstance(m.get('embedded_audio_channels'), int):
            return
        n = m['embedded_audio_channels']
        srcs = self._slot_sources(m, n)
        for s in routing.get('slots', []):
            s['src'] = srcs[s['slot'] - 1] if 1 <= s['slot'] <= n else None
        routing['options'] = self._routing_options(row)
        routing['custom'] = bool(self.route_overrides.get(row['clip_id']))
        routing['decoded'] = resolve_decode.is_resolve_only(row.get('path'))

    # ---- linking finished proxies in Resolve (opt-in; see proxy_linker.py for the safeguards) ----------------------------------
    def _autolink_path(self):
        return Path(self.driver.settings_path).with_name('auto-link.json')

    def _auto_link_on(self):
        try:
            return bool(json.loads(self._autolink_path().read_text(encoding='utf-8')).get('on', False))
        except (OSError, ValueError, AttributeError):
            return False   # default: off

    def _autolink(self, p):
        if set(p) != {'on'} or type(p['on']) is not bool:
            raise StageError('An auto-link request carries only on: true or false')
        from proxymity.ui_settings import atomic_write_text
        with self.lock:
            try:
                atomic_write_text(self._autolink_path(), json.dumps({'on': p['on']}) + '\n')
            except OSError:
                raise StageError('The auto-link setting could not be saved.')
            return self._respond('state', {})

    def _follow_path(self):
        return Path(self.driver.settings_path).with_name('follow-bin.json')

    def _follow_on(self):
        """'Follow bin selections': True = the clip list follows Resolve's selection each time the window is used again; False (default) = the list stays as loaded."""
        try:
            return bool(json.loads(self._follow_path().read_text(encoding='utf-8')).get('on', False))
        except (OSError, ValueError, AttributeError):
            return False

    def _follow(self, p):
        if set(p) != {'on'} or type(p['on']) is not bool:
            raise StageError('A follow request carries only on: true or false')
        from proxymity.ui_settings import atomic_write_text
        with self.lock:
            try:
                atomic_write_text(self._follow_path(), json.dumps({'on': p['on']}) + '\n')
            except OSError:
                raise StageError('The follow setting could not be saved.')
            return self._respond('state', {})

    # ---- saved lists: save, load, remove (names and counts only reach the page) --------------------------------------------
    def _list_name(self, p, allowed):
        if not isinstance(p, dict) or set(p) - allowed or 'name' not in p:
            raise StageError('A list request carries only: ' + ', '.join(sorted(allowed)))
        return p['name']

    def _list_save(self, p):
        name = self._list_name(p, {'name', 'replace'})
        replace = p.get('replace', False)
        if type(replace) is not bool:
            raise StageError('replace must be true or false')
        with self.lock:
            snap = self.bridge.queue._snapshot
            if not snap or not snap.get('clips'):
                raise StageError('There are no clips listed to save. Refresh the selection first.')
            included = {r['clip_id']: bool(r['included']) for r in self.bridge.queue.state()['clips']}
            clips = [dict(c, included=included.get(c['clip_id'], False)) for c in snap['clips']]
            routing = {cid: dict(v) for cid, v in self.route_overrides.items() if any(c['clip_id'] == cid for c in clips)}
            try:
                self._lists.save(name, project_id=snap.get('project_id', ''), project_name=snap.get('project_name', ''), clips=clips,
                                 settings=self.bridge.settings.state()['settings'], routing=routing, output_name=self._output_name() or '', replace=replace)
            except OSError:
                raise StageError('The list could not be saved.')
            return self._respond('state', {})

    def _list_remove(self, p):
        name = self._list_name(p, {'name'})
        with self.lock:
            self._lists.remove(name)
            if self._recall_info and self._recall_info.get('name') == name:
                self._recall_info['removed'] = True
            return self._respond('state', {})

    def _list_load(self, p):
        name = self._list_name(p, {'name'})
        with self.lock:
            if self.controller._busy():
                raise StageError('Wait for the running job to finish before loading a list.')
            data = self._lists.load(name)
            try:
                live = self._raw_reader()
            except Exception:
                raise StageError('Resolve is not reachable, so the list cannot be loaded.')
            if data['project_id'] and live.get('project_id') and data['project_id'] != live.get('project_id'):
                raise StageError(f'This list was saved in the Resolve project "{data["project_name"]}". Open that project in Resolve first.')
            wanted = [{'clip_id': c['clip_id'], 'path': c['path'], 'name': c['name']} for c in data['clips']]
            try:
                found_snap, missing = self._ids_reader(wanted)
            except Exception:
                raise StageError('The clips of this list could not be read from Resolve.')
            found = {c['clip_id'] for c in found_snap.get('clips', [])}
            if not found:
                raise StageError('None of the clips in this list are in the open Resolve project.')
            skipped = []
            load_settings_map = dict(data['settings'])
            for mk, mv in migrate_burnin_keys(load_settings_map).items():
                load_settings_map.setdefault(mk, mv)
            for k, v in load_settings_map.items():          # the list's own settings become the current ones; anything that no longer applies (a LUT that is gone) is skipped and said
                if k not in SETTING_FIELDS:
                    continue
                try:
                    self.handle_renderer({'action': 'update', 'payload': {'changes': {k: v}}})
                except (StageError, ValueError, TypeError, RuntimeError):
                    skipped.append(k)
            self.route_overrides = {cid: {int(k): v for k, v in s.items()} for cid, s in data['routing'].items() if cid in found}
            self._recall = [w for w in wanted]
            self._respond('refresh', {})
            ids_by_saved = {c['clip_id']: c for c in data['clips']}
            for row in found_snap.get('clips', []):
                self.controller.handle({'action': 'include', 'payload': {'id': row['clip_id'], 'included': bool(ids_by_saved.get(row['clip_id'], {}).get('included', True))}})
            note = ''
            if data['output_name'] and data['output_name'] != (self._output_name() or ''):
                note = f'Saved with the output folder "{data["output_name"]}"'
            self._recall_info = {'name': data['name'], 'found': len(found), 'total': len(wanted), 'missing': missing[:8], 'settings_skipped': skipped, 'output_note': note}
            return self._respond('state', {})

    def _proxy_target(self, row):
        """Where this clip's proxy is (or would be) in the granted output folder, by the same rule that writes it."""
        from proxymity.production import replicated_folders
        out = self.grants.output
        if out is None or not row.get('path'):
            return None
        s = self.bridge.settings.state()['settings']
        levels = int(s.get('replicate_levels', 0)) if s.get('replicate') else 0
        return Path(out).joinpath(*replicated_folders(row['path'], levels), Path(row['path']).stem + '.mov')

    def _link_now(self, p):
        """Clip menu: link this clip's finished proxy in Resolve (the user asked for it, so the toggle is not needed)."""
        if set(p) != {'id'} or type(p['id']) is not str or _has_forbidden({'id': p['id']}):
            raise StageError('A link request carries exactly a clip id')
        with self.lock:
            snap = self.bridge.queue._snapshot
            row = next((r for r in (snap or {}).get('clips', []) if r.get('clip_id') == p['id']), None)
            if not row or not row.get('path'):
                raise StageError('That clip is not in the current selection')
            target = self._proxy_target(row)
            if target is None or not os.path.isfile(target):
                raise StageError('This clip has no proxy in the output folder yet.')
            self._links[p['id']] = {'status': 'pending', 'reason': 'waiting for Resolve'}
            for sid in self._siblings(p['id'], row['path']):
                self._links[sid] = {'status': 'pending', 'reason': 'waiting for Resolve'}
            self._link_manual.append((p['id'], row['path'], str(os.path.realpath(target)), (snap or {}).get('project_id')))
            return self._respond('state', {})

    def _siblings(self, cid, src):
        """Other clips of the selection that are the same file as `cid` (duplicates): they share its proxy and its link."""
        ids = set(self._dup_ids.get(cid, []))
        for r in (self.bridge.queue._snapshot or {}).get('clips', []):
            if r.get('path') == src and r.get('clip_id') != cid:
                ids.add(r['clip_id'])
        return ids

    def _run_snapshot(self, req):
        """The frozen clip list of the running/last run (what Generate was pressed on), cached per request file."""
        rp = req.get('request_path')
        if rp is None:
            return None
        if self._link_snap[0] == str(rp):
            return self._link_snap[1]
        try:
            snap = (json.loads(Path(rp).read_text(encoding='utf-8')).get('request') or {}).get('snapshot') or {}
            dups = (json.loads(Path(rp).read_text(encoding='utf-8')).get('request') or {}).get('duplicates') or {}
            parsed = {'project_id': snap.get('project_id'), 'paths': {c['clip_id']: c['path'] for c in snap.get('clips', []) if c.get('clip_id') and c.get('path')},
                      'dups': {k: [d['clip_id'] for d in v] for k, v in dups.items()}}
        except (OSError, ValueError, KeyError, TypeError):
            return None
        self._link_snap = (str(rp), parsed)
        return parsed

    def _link_loop(self):
        while True:
            time.sleep(2.5)
            try:
                self._link_tick()
            except Exception as exc:
                self.ilog.write('backend', f'link loop: {type(exc).__name__}: {exc}', 'proxy-linker')   # a convenience: it must never take the backend down

    def _link_tick(self):
        if self.reader_kind == 'injected-test' and not os.environ.get('PROXYMITY_TEST_LINK'):
            return   # tests never reach for Resolve
        with self.lock:
            jobs, self._link_manual = list(self._link_manual), []
            manual_ids = {j[0] for j in jobs}
            if self._auto_link_on():
                req = getattr(self.driver, 'req', None) or {}
                out = self.grants.output
                run_dir = req.get('run_dir')
                if run_dir is not None and out is not None:
                    self.playback.refresh(run_dir, str(out))
                    snap = self._run_snapshot(req)
                    self._dup_ids = (snap or {}).get('dups', {})
                    if snap:
                        for cid, pp in self.playback.ready_paths():
                            src = snap['paths'].get(cid)
                            if src and cid not in self._links:
                                jobs.append((cid, src, pp, snap['project_id']))
                                self._links[cid] = {'status': 'pending', 'reason': 'waiting for Resolve'}
                                for sid in self._siblings(cid, src):
                                    self._links[sid] = {'status': 'pending', 'reason': 'waiting for Resolve'}
        for i, (cid, src, pp, pid) in enumerate(jobs):
            res = proxy_linker.link_proxy(src, pp, pid)
            with self.lock:
                if res['status'] == 'retry':   # Resolve is busy or not answering: everything left is asked again on a later tick
                    for c2, s2, p2, i2 in jobs[i:]:
                        if c2 in manual_ids:
                            self._link_manual.append((c2, s2, p2, i2))
                        else:
                            self._links.pop(c2, None)
                            for sid in self._siblings(c2, s2):
                                self._links.pop(sid, None)
                    break
                self._links[cid] = res
                for sid in self._siblings(cid, src):
                    self._links[sid] = res

    def _log_client(self, p):
        """The page reports its own script errors (never anything the user typed). Short text only; the log applies the rate limit."""
        if set(p) != {'kind', 'message', 'where'} or p['kind'] not in ('error', 'rejection') or type(p['message']) is not str or type(p['where']) is not str \
                or len(p['message']) > 600 or len(p['where']) > 200:
            raise StageError('A log request carries a kind, a short message and where')
        self.ilog.write('page-' + p['kind'], p['message'].strip(), p['where'].strip())
        return {'logged': True}

    def _voice_path(self):
        return Path(self.driver.settings_path).with_name('voice-alerts.json')

    def _voice_cfg(self):
        """Spoken result at the end of a run: on/off and the editable messages (proxymity/voice.py). Its own small file, so it can change while a job runs."""
        return voice.load(self._voice_path())

    def _voice_on(self):
        return self._voice_cfg()['on']

    def _voice_write(self, cfg):
        from proxymity.ui_settings import atomic_write_text
        try:
            atomic_write_text(self._voice_path(), json.dumps(cfg, ensure_ascii=False) + '\n')
        except OSError:
            raise StageError('The voice setting could not be saved.')

    def _voice_config(self, p):
        with self.lock:
            try:
                new = voice.validate_config(p, self._voice_cfg())
            except ValueError as exc:
                raise StageError(str(exc))
            self._voice_write(new)
            return self._respond('state', {})

    # ---- Console drawer: sequence stream + optional legacy tab snapshot ----------------
    def _log_user_console(self, action: str, payload: dict) -> None:
        bits = [action]
        if action == 'update' and isinstance(payload.get('changes'), dict):
            bits.append('keys: ' + ', '.join(sorted(str(k) for k in payload['changes'].keys())[:12]))
        elif payload and not _has_forbidden(payload):
            safe = {k: payload[k] for k in sorted(payload.keys()) if k not in FORBIDDEN_FIELDS}
            if safe:
                bits.append(str(safe)[:220])
        self.console_ring.append('info', 'user', ' · '.join(bits), where='page')

    def _console_tail_new_lines(self, path: str | None, off_key: str, category: str, where: str, *, max_lines: int = 20) -> None:
        if not path or not Path(path).is_file():
            return
        p = Path(path)
        try:
            size = p.stat().st_size
        except OSError:
            return
        off = int(self._console_watch.get(off_key, 0))
        if size <= off:
            return
        try:
            with p.open('rb') as fh:
                fh.seek(off)
                chunk = fh.read(min(size - off, 12000))
        except OSError:
            return
        self._console_watch[off_key] = size
        text = chunk.decode('utf-8', errors='replace')
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()][-max_lines:]
        for ln in lines:
            level = 'warn' if 'error' in ln.lower() or 'fail' in ln.lower() else 'info'
            self.console_ring.append(level, category, ln[:600], where=where)

    def _console_progress_watch(self) -> None:
        req = getattr(self.driver, 'req', None) or {}
        wl = req.get('log_path')
        if not wl or not Path(wl).is_file():
            self._console_watch.pop('worker_off', None)
        ff_watch = self._console_watch.get('ffmpeg_path')
        if not ff_watch or not Path(ff_watch).is_file():
            self._console_watch.pop('ffmpeg_path', None)
            self._console_watch.pop('ffmpeg_off', None)
        rp_watch = self._console_watch.get('report_path')
        if not rp_watch or not Path(rp_watch).is_file():
            self._console_watch.pop('report_path', None)
        pp = req.get('progress_path')
        if not pp or not Path(pp).is_file():
            self._console_watch.pop('progress_sig', None)
        if pp and Path(pp).is_file():
            try:
                data = json.loads(Path(pp).read_text(encoding='utf-8'))
            except (OSError, ValueError):
                data = {}
            sig = (data.get('status_line'), data.get('clip'), data.get('state'), data.get('paused'), data.get('percent'), data.get('clip_percent'))
            if sig != self._console_watch.get('progress_sig'):
                self._console_watch['progress_sig'] = sig
                line = (data.get('status_line') or ' '.join(str(x) for x in (data.get('state'), data.get('clip')) if x)).strip()
                if line:
                    self.console_ring.append('info', 'job', line, where='progress')
                lg = data.get('log')
                if lg:
                    if self._console_watch.get('ffmpeg_path') != lg:
                        self._console_watch['ffmpeg_path'] = lg
                        self._console_watch['ffmpeg_off'] = 0
        self._console_tail_new_lines(req.get('log_path'), 'worker_off', 'worker', 'worker')
        ff = self._console_watch.get('ffmpeg_path')
        if ff:
            self._console_tail_new_lines(ff, 'ffmpeg_off', 'encoder', 'ffmpeg')
        rp = req.get('report_path')
        if rp and Path(rp).is_file() and self._console_watch.get('report_path') != str(rp):
            self._console_watch['report_path'] = str(rp)
            try:
                summ = console_text.summarize_report(rp)
                level = 'warn' if summ.upper().startswith('STATUS: FAIL') else 'success'
                self.console_ring.append(level, 'job', summ[:600], where='report', detail=summ[600:2400] if len(summ) > 600 else None)
            except (OSError, ValueError, TypeError):
                pass
        with self.lock:
            link_seen = self._console_watch.setdefault('link_seen', {})
            live_ids = set(self._links)
            for stale in [k for k in link_seen if k not in live_ids]:
                link_seen.pop(stale, None)
            if len(link_seen) > 64:
                for k in list(link_seen)[: len(link_seen) - 48]:
                    link_seen.pop(k, None)
            if not link_seen:
                self._console_watch.pop('link_seen', None)
            for cid, lk in list(self._links.items())[-8:]:
                key = (cid, lk.get('status'), lk.get('reason'))
                if key != link_seen.get(cid):
                    link_seen[cid] = key
                    st = lk.get('status') or '?'
                    lvl = 'warn' if st == 'failed' else 'info'
                    self.console_ring.append(lvl, 'resolve', f'Link {st}', where=cid[:24], detail=(lk.get('reason') or '')[:400] or None)

    def _console_legacy_tab(self, tab: str) -> dict:
        req = getattr(self.driver, 'req', None) or {}
        if tab == 'report':
            rp = req.get('report_path')
            if rp and Path(rp).is_file():
                try:
                    text = console_text.report_view(json.loads(Path(rp).read_text(encoding='utf-8')))
                except (OSError, ValueError):
                    text = 'The report could not be read.'
            else:
                pr = req.get('progress_path')
                text = ('A run is in progress; the report appears when it ends.\n\n' + console_text.tail_file(pr, 4000, 40)) if pr and Path(pr).is_file() else 'No run yet.'
        elif tab == 'worker':
            parts = []
            wl = console_text.tail_file(req.get('log_path'), 30000, 120) if req.get('log_path') else ''
            parts.append('== worker ==\n' + (wl or '(nothing written yet)'))
            ff, now = '', ''
            try:
                pr = json.loads(Path(req['progress_path']).read_text(encoding='utf-8')) if req.get('progress_path') else {}
                now = ' '.join(str(x) for x in (pr.get('state'), pr.get('clip')) if x)
                if pr.get('frame_count'):
                    now += f" \u00b7 frame {pr.get('frame')}/{pr.get('frame_count')}"
                lg = pr.get('log')
                if not lg and req.get('run_dir'):
                    found = sorted(Path(req['run_dir']).glob('*/*/*.ffmpeg.log'), key=lambda f: f.stat().st_mtime)
                    lg = str(found[-1]) if found else ''
                ff = console_text.tail_file(lg, 12000, 25) if lg else ''
            except (OSError, ValueError, KeyError):
                pass
            if now:
                parts.insert(0, '== now ==\n' + now)
            parts.append('== encoder (latest clip) ==\n' + (ff or '(none)'))
            text = '\n\n'.join(parts)
        else:
            with self.lock:
                reel_job = dict(self._reel_job, result=None)
                links = {k: v.get('status') for k, v in list(self._links.items())[-12:]}
            text = ('== interface log ==\n' + (console_text.interface_log_view(self.ilog.path) or '(nothing logged)')
                    + f"\n\n== backend ==\nreel job: {reel_job}\nrecent links: {links}")
        return {'console_reply': {'tab': tab, 'text': console_text.scrub(text), 'note': ''}}

    def _console(self, p):
        if type(p) is not dict:
            raise StageError('Invalid console request')
        if 'tab' in p and 'since_seq' not in p and len(p) == 1:
            if p['tab'] not in ('report', 'worker', 'backend'):
                raise StageError('The console asks for one tab: report, worker or backend')
            return self._console_legacy_tab(p['tab'])
        since = int(p.get('since_seq', 0))
        levels = {x for x in (p.get('levels') or []) if x in console_events.LEVELS} or None
        categories = {x for x in (p.get('categories') or []) if x in console_events.CATEGORIES} or None
        self._console_progress_watch()
        events, latest, truncated = self.console_ring.since(since, levels=levels, categories=categories)
        out = {'console_stream': {'events': events, 'latest_seq': latest, 'truncated': bool(truncated)}}
        snap = p.get('snapshot')
        if snap in ('report', 'worker', 'full'):
            tab = {'report': 'report', 'worker': 'worker'}.get(snap, 'backend')
            snapshot = console_text.scrub(self._console_legacy_tab(tab)['console_reply']['text'])
            out['console_snapshot'] = {'text': snapshot[:16000]}
            if len(snapshot) > 16000:
                out['console_stream']['truncated'] = True
        return out

    def _console_save(self, p):
        if type(p) is not dict or 'since_seq' not in p:
            raise StageError('console_save needs since_seq')
        since = int(p['since_seq'])
        text = self.console_ring.export_text(max(0, since - 500))
        req = getattr(self.driver, 'req', None) or {}
        run_dir = req.get('run_dir')
        if not run_dir:
            raise StageError('No run folder yet; start a run or open a saved run first.')
        dest = Path(run_dir) / 'console-export.txt'
        from proxymity.ui_settings import atomic_write_text
        try:
            atomic_write_text(dest, text + ('\n' if text and not text.endswith('\n') else ''))
        except OSError as exc:
            raise StageError('Console could not be saved: ' + str(exc)) from exc
        self.console_ring.append('success', 'user', 'Console text saved beside the run.', where='console_save')
        return {'console_saved': True, 'note': 'Saved as console-export.txt in the run folder.'}

    # ---- Make reel: join finished proxies into one file (proxymity/reel.py) -------------------------------------------------
    def _reel_arm(self, p):
        """Remember the dialog's choices for the next run (the run encodes missing proxies, then joins everything)."""
        with self.lock:
            try:
                self.driver.arm_reel(reel.validate_request(p))
            except reel.ReelError as exc:
                raise StageError(str(exc))
            return self._respond('state', {})

    def _reel_clear(self, p):
        with self.lock:
            self.driver.arm_reel(None)
            return self._respond('state', {})

    def _reel_cancel(self, p):
        with self.lock:
            self._reel_job['cancel'] = True
            return self._respond('state', {})

    def _proxy_path(self, source_path, settings):
        from proxymity.production import replicated_folders
        levels = int(settings.get('replicate_levels', 0)) if settings.get('replicate') else 0
        return Path(self.grants.output).joinpath(*replicated_folders(source_path, levels), Path(source_path).stem + '.mov')

    def _reel_now(self, p):
        """Every ticked clip already has a proxy: join them now (no rendering) in a background job whose progress shows in the window."""
        with self.lock:
            if self._reel_job['busy']:
                raise StageError('A reel is already being made.')
            if self.controller._busy():
                raise StageError('Wait for the running job to finish, or arm the reel and start it with Generate.')
            try:
                spec = reel.validate_request(p)
            except reel.ReelError as exc:
                raise StageError(str(exc))
            st = self._respond('state', {})
            paths, _n, _t = self._media_specs(st)
            settings = st['settings_state']['settings']
            files, missing = [], []
            for row in st['clips']:
                if not row.get('included'):
                    continue
                src = paths.get(str(row['id']))
                made = self._proxy_path(src, settings) if src else None
                if made is not None and made.is_file():
                    files.append(str(made))
                else:
                    missing.append(str(row.get('name')))
            if missing:
                raise StageError('These ticked clips have no proxy yet: ' + ', '.join(missing[:5]))
            if not files:
                raise StageError('Tick at least one clip.')
            spec['folder'] = str(self.grants.output)
            spec.pop('mode', None); spec.pop('use_existing', None)
            self._reel_job.update(busy=True, percent=0, result=None, cancel=False, name=spec['name'])
            self._reel_thread = threading.Thread(target=self._reel_run, args=(files, spec), name='proxymity-reel', daemon=True)
            self._reel_thread.start()
            return self._respond('state', {})

    def _reel_run(self, files, spec):
        def progress(f):
            self._reel_job['percent'] = int(f * 100)
        try:
            res = reel.make_reels(files, spec, progress=progress, cancelled=lambda: self._reel_job['cancel'])
        except Exception as exc:  # the job must always end; the reason is shown in the window
            res = {'status': 'FAIL', 'reels': [], 'refused': [], 'notes': [], 'error': f'{type(exc).__name__}: {exc}'}
        with self.lock:
            self._reel_job.update(busy=False, percent=100 if res['status'] in ('PASS', 'PARTIAL') else self._reel_job['percent'], result=res)

    def _reel_state(self):
        """Names and numbers only (no paths) for the Make reel box: whether a reel is armed, the direct job, and the result of the last reel (job or run)."""
        def brief(res):
            if not res:
                return None
            return {'status': res.get('status'), 'error': res.get('error', ''), 'notes': list(res.get('notes', []))[:5],
                    'refused': [{'clips': r['clips'][:3], 'why': r['why']} for r in res.get('refused', [])[:5]],
                    'reels': [{'name': Path(r['file']).name, 'clips': len(r['clips']), 'seconds': r['seconds'], 'tracks': r['tracks'], 'label': r['label'],
                               'padded': len(r.get('padded', [])), 'dropped': len(r.get('dropped', [])), 'verified': bool(r['verified']['ok'])} for r in res.get('reels', [])]}
        last = brief(self._reel_job['result'])
        extra = {}
        if last is None:
            try:
                rp = (getattr(self.driver, 'req', None) or {}).get('report_path')
                if rp and Path(rp).is_file():
                    rep = json.loads(Path(rp).read_text(encoding='utf-8'))
                    last = brief(rep.get('reels'))
                    extra = {'parts_cleared': rep.get('reel_parts_cleared'), 'note': rep.get('reel_note', '')}
            except (OSError, ValueError):
                last = None
        return {'armed': self.driver.reel is not None, 'job': {'busy': self._reel_job['busy'], 'percent': self._reel_job['percent'], 'name': self._reel_job['name']}, 'last': last, **extra}

    def _voice_test(self, p):
        if set(p) != {'text'} or type(p['text']) is not str or not voice.clean_text(p['text']):
            raise StageError('A voice test carries one short text')
        voice.speak(p['text'])
        return {'logged': True}

    def _voice(self, p):
        if set(p) != {'on'} or type(p['on']) is not bool:
            raise StageError('A voice request carries only on: true or false')
        with self.lock:
            cfg = self._voice_cfg()
            cfg['on'] = p['on']
            self._voice_write(cfg)
            return self._respond('state', {})

    def _pause(self, p):
        """Pause / carry on the running job (control files in the run folder, read by the worker; the page only says on or off).
        Carrying on while the run is stopped by Resolve's own load writes GO, which overrides that automatic pause until it has cleared once."""
        if set(p) != {'on'} or type(p['on']) is not bool:
            raise StageError('A pause request carries only on: true or false')
        with self.lock:
            req = getattr(self.driver, 'req', None) or {}
            cancel_path = req.get('cancel_path')
            if not self.controller._busy() or cancel_path is None:
                raise StageError('There is no running job to pause.')
            folder = Path(cancel_path).parent
            try:
                if p['on']:
                    (folder / 'PAUSE').write_text('paused by you\n', encoding='utf-8')
                else:
                    auto = None
                    try:
                        auto = (json.loads((Path(req['progress_path'])).read_text(encoding='utf-8')) or {}).get('paused')
                    except (OSError, ValueError, KeyError):
                        pass
                    if (folder / 'PAUSE').exists():
                        (folder / 'PAUSE').unlink()   # this run's own control file
                    elif auto:
                        (folder / 'GO').write_text('carry on\n', encoding='utf-8')
            except OSError:
                raise StageError('The pause request could not be written.')
            return self._respond('job_state', {})

    def _routing(self, p):
        """Choose the source of one output channel (or reset), for one clip {id,...} or a group of clips {ids,...}. Ids and numbers only.
        For a group, a clip whose channel layout cannot take the change is skipped and counted; one clip alone still gets the exact error."""
        with self.lock:
            if self.controller._busy():
                raise StageError('Controls are locked while a job runs.')
            keys = set(p)
            many = 'ids' in keys
            idkey = 'ids' if many else 'id'
            if keys == {idkey, 'reset'} and p['reset'] is True:
                action = ('reset', None, None)
            elif keys == {idkey, 'slot', 'src'} and all(type(p[k]) is int and not isinstance(p[k], bool) for k in ('slot', 'src')):
                action = ('set', p['slot'], p['src'])
            else:
                raise StageError('A routing request carries a clip id (or ids) and either reset or a slot and a source')
            ids = p['ids'] if many else [p['id']]
            if many and (type(ids) is not list or not ids or len(ids) > 1000):
                raise StageError('Invalid clip ids')
            if any(type(i) is not str or _has_forbidden({'id': i}) for i in ids):
                raise StageError('Invalid clip id')
            snap = self.bridge.queue._snapshot
            applied = skipped = 0
            for cid in ids:
                row = next((r for r in (snap or {}).get('clips', []) if r.get('clip_id') == cid), None)
                m = row.get('audio_mapping') if row else None
                if not isinstance(m, dict) or not isinstance(m.get('embedded_audio_channels'), int) or m['embedded_audio_channels'] <= 0:
                    if many:
                        skipped += 1
                        continue
                    raise StageError('That clip has no audio channels to route')
                if action[0] == 'reset':
                    self.route_overrides.pop(cid, None)
                    applied += 1
                    continue
                n, total = m['embedded_audio_channels'], self._total_channels(m)
                if not 1 <= action[1] <= n or not 0 <= action[2] <= total:
                    if many:
                        skipped += 1
                        continue
                    raise StageError('Channel or source out of range')
                ov = dict(self.route_overrides.get(cid, {}))
                ov[action[1]] = action[2]
                self.route_overrides[cid] = ov
                applied += 1
            if many:
                if applied == 0:
                    raise StageError('None of the ticked clips could take that change (different channel layout).')
                self._route_note = f"{'Reset' if action[0] == 'reset' else 'Applied'} for {applied} clip{'s' if applied != 1 else ''}" + (f'; {skipped} skipped (different channel layout)' if skipped else '')
            else:
                self._route_note = ''
            inspected = self.bridge.queue.state().get('inspected_id')
            return self._respond('inspect', {'id': inspected}) if inspected else self._respond('state', {})

    # ---- helpers -------------------------------------------------------
    def _fp_shown(self):
        snap = self.bridge.queue._snapshot
        return selection_fingerprint(snap) if snap is not None else None

    def _saved_run_summary(self):
        """Read only the selected run's latest bounded report; cache by file signature."""
        run = self.controller.run
        if run is None:
            return None
        run = Path(run)
        req = getattr(self.driver, 'req', None) or {}
        report = req.get('report_path') if req.get('run_dir') == run else None
        if report is None:
            # Saved runs can contain a later resume report. Keep no list of entries.
            try:
                report = max((p for p in run.glob('*report*.json') if p.is_file() and not p.is_symlink()),
                             key=lambda p: p.stat().st_mtime_ns, default=None)
            except OSError:
                return None
        if report is None:
            return None
        report = Path(report)
        try:
            if report.is_symlink() or report.parent != run:
                return None
            st = report.stat()
            sig = (str(report), st.st_mtime_ns, st.st_size, st.st_ino)
            if self._report_summary_cache and self._report_summary_cache[0] == sig:
                return self._report_summary_cache[1]
            if st.st_size > 8 * 1024 * 1024:
                return None
            with report.open('rb') as stream:
                data = json.loads(stream.read(8 * 1024 * 1024 + 1))
            if not isinstance(data, dict):
                return None
            status = data.get('status')
            if status not in ('PASS', 'FAIL', 'PARTIAL', 'CANCELLED', 'CANCELED'):
                return None
            jobs = data.get('jobs') if isinstance(data.get('jobs'), list) else []
            skipped = data.get('skipped') if isinstance(data.get('skipped'), list) else []
            made = sum(1 for j in jobs if isinstance(j, dict) and j.get('state') == 'published' and j.get('final_path'))
            failed = len(skipped) + sum(1 for j in jobs if not isinstance(j, dict) or j.get('state') != 'published')
            if status == 'FAIL' and failed == 0:
                failed = 1
            qa_states = [(j.get('qa') or {}).get('status') if isinstance(j, dict) and isinstance(j.get('qa'), dict) else None for j in jobs]
            verdict = 'failed' if any(q in ('FAIL', 'FAILED') for q in qa_states) else ('ok' if qa_states and all(q == 'PASS' for q in qa_states) else 'unavailable')
            summary = {'status': status, 'qa_verdict': verdict, 'made': min(made, 100000), 'failed': min(failed, 100000)}
            self._report_summary_cache = (sig, summary)
            return summary
        except (OSError, ValueError, TypeError):
            return None

    def _job_summary(self, job):
        can_resume = can_retry = False
        if self.controller.run is not None and not job['busy']:
            try:
                _, _, cls = self.driver.registry().classify(str(self.controller.run))
                can_resume, can_retry = cls == 'interrupted', cls == 'failed'
            except StageError:
                pass
        prog = job.get('progress') or {}
        summary = self._saved_run_summary() if not job['busy'] else None
        result = {'busy': job['busy'], 'cancel_requested': job['cancel_requested'], 'finish_requested': job.get('finish_requested', False), 'outcome': job['outcome'],
                'progress': {'percent': prog.get('percent', 0), 'state': prog.get('state'),
                             'status_line': prog.get('status_line', ''), 'eta_text': prog.get('eta_text', ''),
                             'clip_percent': prog.get('clip_percent', 0), 'current': prog.get('current', 0), 'total': prog.get('total', 0),
                             'paused': prog.get('paused'),
                             'speed_text': self._speed.update(str(self.controller.run), prog.get('state'), int(prog.get('frame') or 0), int(prog.get('frame_count') or 0), time.monotonic(), active=bool(job['busy']) and not prog.get('paused'))},
                'output_selected': job['output_selected'], 'run_selected': job['run_selected'],
                'can_resume': can_resume, 'can_retry': can_retry, 'auto_link': False,
                'linking': 'Automatic linking unavailable'}
        if summary is not None:
            result['summary'] = summary
        return result

    def _output_name(self):
        """Folder NAME only; the full path never leaves the backend."""
        out = self.grants.output
        if out is None:
            return None
        return Path(out).name or 'selected folder'

    def _open_flags(self):
        """Whether each Open control is valid right now. Booleans only."""
        req = getattr(self.driver, 'req', None) or {}

        def is_file(p):
            try:
                return bool(p) and Path(p).is_file()
            except OSError:
                return False
        out_ok = self.grants.output is not None and Path(self.grants.output).is_dir()
        return {'output': bool(out_ok), 'report': is_file(req.get('report_path')), 'log': is_file(req.get('log_path'))}

    def _media_specs(self, state):
        snap = self.bridge.queue._snapshot
        paths = {}
        if isinstance(snap, dict):
            for row in snap.get('clips', []):
                if isinstance(row, dict) and row.get('clip_id') and row.get('path'):
                    paths[str(row['clip_id'])] = str(row['path'])
        s = state['settings_state']['settings']
        burn = bool(s.get('burn_enabled'))
        return paths, burn and bool(s.get('burnname')), burn and bool(s.get('burntc'))

    def _view(self, slot, budget):
        """Page view of one media slot. The data URI is included once per version, within the reply budget."""
        e = self.previews.entry(slot)
        out = {'status': e.get('status', 'pending'), 'reason': e.get('reason'), 'ver': e.get('ver'),
               'width': e.get('width'), 'height': e.get('height'), 'notes': list(e.get('notes') or [])}
        if out['status'] != 'ready' or not e.get('uri') or e['ver'] in self._sent_versions:
            return out, budget
        if len(e['uri']) > budget:
            out.update(status='pending', reason='waiting for image data')
            return out, budget
        if len(self._sent_versions) > 4000:
            self._sent_versions.clear()   # at worst a picture is sent to the page once more
        self._sent_versions.add(e['ver'])
        out['uri'] = e['uri']
        return out, budget - len(e['uri'])

    def _warm_neighbours(self, state, paths, inspected):
        """Frame 0 of the clips nearest the one being looked at, in the background (not while a job runs: the drive belongs to the job)."""
        try:
            order = [str(r['id']) for r in state['clips']]
            if inspected is None or str(inspected) not in order:
                return
            i = order.index(str(inspected))
            near = sorted((j for j in range(len(order)) if j != i), key=lambda j: (abs(j - i), j))
            self.frames.prefetch([paths[order[j]] for j in near if paths.get(order[j])], enabled=lambda: not self.controller._busy())
        except Exception:
            pass

    def _burn_extra(self, state):
        s = state['settings_state']['settings']
        burn = bool(s.get('burn_enabled'))
        return {
            'show_frame': burn and bool(s.get('burn_frame', True)),
            'show_rate': burn and bool(s.get('burn_rate', True)),
            'show_res': burn and bool(s.get('burn_res', False)),
            'custom_text': str(s.get('burn_custom') or '') if burn else '',
        }

    def _attach_media(self, state):
        paths, show_name, show_tc = self._media_specs(state)
        extra = self._burn_extra(state)
        inspected = state.get('inspected')
        self._warm_neighbours(state, paths, inspected)
        pv_path = paths.get(str(inspected)) if inspected is not None else None
        specs, thumb_slots = [], {}
        pv_slot = None
        lut_id = ((state.get('settings_state') or {}).get('settings') or {}).get('lut_id') or ''
        style_id = ((state.get('settings_state') or {}).get('settings') or {}).get('burnin_style') or ''
        if not state['settings_state']['settings'].get('burn_enabled'):
            style_id = ''
        elif style_id.startswith('user:'):
            style_id = self.burnin_store.snapshot(style_id)
            preview_row = next((r for r in (self.bridge.queue._snapshot or {}).get('clips', []) if str(r.get('clip_id')) == str(inspected)), {})
            style_id['metadata'] = dict(preview_row.get('burnin_metadata') or {})
        lut_blocked = False
        if pv_path:
            lut_entry = self.luts.find(lut_id) if lut_id else None
            lut_blocked = bool(lut_id) and lut_entry is None
            if not lut_blocked:
                pv_slot = preview_media.slot_id('preview', pv_path, show_name, show_tc, lut_id, style_id, **extra)
                specs.append({'slot': pv_slot, 'kind': 'preview', 'path': pv_path, 'show_name': show_name,
                              'show_tc': show_tc, 'priority': True, 'lut': lut_entry['real'] if lut_entry else None, 'lut_key': lut_id, 'style': style_id, **extra})
        for row in state['clips']:
            path = paths.get(str(row['id']))
            if not path:
                row['thumb'] = {'status': 'unavailable', 'reason': 'no source path', 'ver': None}
                continue
            slot = preview_media.slot_id('thumb', path)
            thumb_slots[row['id']] = slot
            specs.append({'slot': slot, 'kind': 'thumb', 'path': path, 'show_name': False, 'show_tc': False, 'priority': False})
        self.previews.want(specs)
        paths_now, _n, _t = self._media_specs(state)
        self._frame_ctx = {'paths': paths_now, 'show_name': show_name, 'show_tc': show_tc, 'style': style_id, **extra,
                           'lut': (self.luts.find(lut_id)['real'] if lut_id and self.luts.find(lut_id) else None), 'lut_blocked': lut_blocked}
        budget = REPLY_MEDIA_BUDGET
        if pv_slot is not None:
            state['preview'], budget = self._view(pv_slot, budget)
        elif lut_blocked:
            state['preview'] = {'status': 'unavailable', 'reason': 'LUT not in the current list', 'ver': None}
        elif inspected is not None:
            state['preview'] = {'status': 'unavailable', 'reason': 'no source path', 'ver': None}
        else:
            state['preview'] = {'status': 'unavailable', 'reason': 'no clip inspected', 'ver': None}
        for row in state['clips']:
            if row['id'] in thumb_slots:
                row['thumb'], budget = self._view(thumb_slots[row['id']], budget)
        for row in state['clips']:
            row['support'] = self.support.get(paths.get(str(row['id'])))

    def _fail_media_safely(self, state):
        """Media must never break a poll: on any error every media field degrades to a fixed reason."""
        state['preview'] = {'status': 'unavailable', 'reason': 'preview service error', 'ver': None}
        for row in state['clips']:
            row['thumb'] = {'status': 'unavailable', 'reason': 'preview service error', 'ver': None}

    def _escalate_later(self):
        t = threading.Thread(target=self.driver.escalate, kwargs={'wait': 20.0}, daemon=True)   # a render-queue decode needs a few seconds to stop Resolve and put its timeline back
        self.escalation_threads = [x for x in self.escalation_threads if x.is_alive()]   # finished ones are not kept
        self.escalation_threads.append(t)
        t.start()

    def _respond(self, action, payload):
        state = self.controller.handle({'action': action, 'payload': payload})
        self.displayed_fp = self._fp_shown()
        state['selection_fingerprint'] = self.displayed_fp
        state['mode'] = 'production'
        state['snapshot_source'] = 'SYNTHETIC TEST SNAPSHOT' if self.reader_kind == 'injected-test' else 'live Resolve'
        state['job'] = self._job_summary(state['job'])
        state['output_name'] = self._output_name()
        state['open'] = self._open_flags()
        state['skipped'] = list(self.skipped)
        _vc = self._voice_cfg()
        state['voice_alerts'] = _vc['on']
        state['voice_config'] = _vc
        state['voice_defaults'] = {'messages': voice.defaults()['messages'], 'fail_message': voice.DEFAULT_FAIL}
        state['auto_link'] = self._auto_link_on()
        state['follow_bin'] = self._follow_on()
        state['saved_lists'] = self._lists.list()
        state['recall'] = dict(self._recall_info) if self._recall_info else None
        state['reel'] = self._reel_state()
        state['route_note'] = self._route_note
        _snaprows = {r.get('clip_id'): r for r in ((self.bridge.queue._snapshot or {}).get('clips', []))}
        for _r in state['clips']:
            _r['routing_custom'] = bool(self.route_overrides.get(_r['id']))
            _m = (_snaprows.get(_r['id']) or {}).get('audio_mapping')
            _n = _m.get('embedded_audio_channels') if isinstance(_m, dict) else None
            _x = extra_tracks(_m, _n) if isinstance(_n, int) and _n > 0 else None
            _r['audio_extra'] = ({k: _x[k] for k in ('resolve_tracks', 'not_carried', 'camera', 'recorder', 'silent')} if _x else None)
        state['links'] = {k: dict(v) for k, v in self._links.items()}
        _clips = (self.bridge.queue._snapshot or {}).get('clips', [])   # the same file listed more than once: the tags show what Generate will do
        _keep, _dups, _conf = duplicates_mod.analyze(_clips)
        _dupinfo = {d['clip_id']: (p_id, d['kind']) for p_id, v in _dups.items() for d in v}
        _names = {c.get('clip_id'): c.get('name') for c in _clips}
        for _r in state['clips']:
            _d = _dupinfo.get(_r['id'])
            _r['duplicate_of'] = _names.get(_d[0]) if _d else None
            _r['duplicate_kind'] = _d[1] if _d else None
            _r['duplicate_conflict'] = (_conf.get(_r['id']) or {}).get('with')
        state['formats'] = self._formats_state(state['settings_state']['settings'])
        style_id = state['settings_state']['settings'].get('burnin_style', bstyles.CLASSIC)
        state['burnin'] = self._burnin_state(style_id, state)
        state['luts'] = self.luts.summary(state['settings_state']['settings'].get('lut_id') or '')
        state['playable'] = self._playable()
        try:
            paths, _n, _t = self._media_specs(state)
            for row in state['clips']:
                row['duration'] = self.playback.clip_duration(paths.get(str(row['id'])))
            state['output_preview'] = self._output_preview(state, paths)
        except Exception:  # duration is optional; the bar falls back to equal segments
            for row in state['clips']:
                row.setdefault('duration', None)
        try:
            self._flag_existing(state, paths)
        except Exception:  # the marker is a convenience; never fail the poll for it
            pass
        try:
            self._attach_media(state)
        except Exception:  # fixed reason only; the poll itself still succeeds
            self._fail_media_safely(state)
        pv = state.get('preview') or {}
        state['burnin']['preview'] = {'status': pv.get('status', 'idle'), 'version': pv.get('ver'), 'reason': pv.get('reason') or ''}
        for note in pv.get('notes') or []:
            if note not in [d.get('reason') for d in state['burnin']['diagnostics']]:
                state['burnin']['diagnostics'].append({'index': None, 'type': None, 'status': 'approximate', 'field': None, 'reason': note, 'choices': []})
        try:
            self._attach_routing(state)
        except Exception:  # routing options are optional: the slots still show
            pass
        return state

    def _proxy_made(self, source_path, settings):
        """True when this clip's proxy (same file name) is already in the folder it would be written to. Nothing is ever overwritten."""
        from proxymity.production import replicated_folders
        out = self.grants.output
        if out is None or not source_path:
            return False
        levels = int(settings.get('replicate_levels', 0)) if settings.get('replicate') else 0
        return Path(out).joinpath(*replicated_folders(source_path, levels), Path(source_path).stem + '.mov').exists()

    def _flag_existing(self, state, paths):
        """row['proxy_exists'] for every clip; looked up at most every 2 s (the output drive may be slow)."""
        s = state['settings_state']['settings']
        key = (str(self.grants.output), bool(s.get('replicate')), s.get('replicate_levels'), tuple(sorted(str(v) for v in paths.values())))
        cache = getattr(self, '_exists_cache', None)
        if cache is None or cache[0] != key or time.monotonic() - cache[1] > 2.0:
            cache = (key, time.monotonic(), {cid: self._proxy_made(p, s) for cid, p in paths.items()})
            self._exists_cache = cache
        for row in state['clips']:
            row['proxy_exists'] = bool(cache[2].get(str(row['id'])))

    def _output_preview(self, state, paths):
        """One line saying where the first included clip's proxy will go, relative to the output folder (never an absolute path)."""
        from proxymity.production import replicated_folders
        s = state['settings_state']['settings']
        levels = int(s.get('replicate_levels', 0)) if s.get('replicate') else 0
        if levels <= 0:
            return 'Proxies are saved directly in the output folder.'
        first = next((paths[str(r['id'])] for r in state['clips'] if r.get('included') and paths.get(str(r['id']))), None)
        if first is None:
            return 'Proxies are saved in a copy of the source folders (' + str(levels) + ' deep).'
        folders = replicated_folders(first, levels)
        return 'e.g. ' + (' / '.join(folders) if folders else 'directly in the output folder') + ('  (' + str(len(folders)) + ' of ' + str(levels) + ' levels)' if len(folders) < levels else '')

    def _playable(self):
        """Page-safe rows for the current run (id, clip_id, name, duration, status). No path."""
        run_dir = (getattr(self.driver, 'req', None) or {}).get('run_dir')
        out = self.grants.output
        try:
            return self.playback.refresh(run_dir, str(out) if out is not None else None)
        except Exception:  # fixed behaviour: no playable rows rather than a leaked error
            self.playback.clear()
            return []

    def _resolve_burnin_app(self):
        if self.reader_kind != 'live':
            raise StageError('Resolve is unavailable')
        try:
            import DaVinciResolveScript
            app = DaVinciResolveScript.scriptapp('Resolve')
        except Exception as exc:
            raise StageError('Resolve is unavailable') from exc
        if not app:
            raise StageError('Resolve is unavailable')
        return app

    def _validate_burnin_selection(self, ident):
        ident = bstyles.validate_style_reference(ident)
        if ident.startswith('user:'):
            self.burnin_store.get(ident)
        return ident

    def _burnin_state(self, ident, state):
        builtins = [{**o, 'origin': 'built-in', 'editable': False, 'removable': False, 'status': 'ready'} for o in bstyles.options()]
        records = self.burnin_store.list()
        options = builtins + [{'id': r['id'], 'label': r['name'], 'origin': r['origin'], 'editable': not any(d.get('status') in ('unrecognised', 'unsupported') for d in r['diagnostics']), 'removable': True,
                               'status': ('needs_mapping' if any(d.get('status') in ('unrecognised', 'unsupported') for d in r['diagnostics']) else 'ready')} for r in records]
        record = next((r for r in records if r['id'] == ident), None)
        if ident.startswith('user:'):
            present = {i['field'] for i in record['layout']['items']} if record else set()
            fields = [{**f, 'applies': f['id'] in {k for k, _, _, _, field in bstyles._FIELD_SPECS if field in present}} for f in bstyles.burnin_fields('dailies')]
        else:
            fields = bstyles.burnin_fields(ident)
        return {'enabled': bool(state['settings_state']['settings']['burn_enabled']), 'selected': ident, 'options': options,
                'fields': fields, 'available_fields': [{'id': f, 'label': f.replace('_', ' ').title()} for f in bstyles.FIELDS], 'layout': copy.deepcopy(record['layout']) if record else (bstyles.layout_for(ident) if not ident.startswith('user:') else None), 'resolve_presets': list(self._burnin_resolve_names),
                'resolve_available': self._burnin_resolve_error is None and self.reader_kind == 'live',
                'diagnostics': record['diagnostics'] if record else [], 'invalid': list(self.burnin_store.invalid), 'preview': {'status': 'idle', 'version': None, 'reason': ''},
                'loading': False, 'error': self._burnin_resolve_error, 'last_action': self._burnin_last_action}

    def _export_resolve_burnin(self, resolve, name):
        """Export into temporary scratch and inspect actual XML content."""
        import tempfile
        from proxymity.burnin_resolve_parser import MAX_XML, parse_xml
        self.burnin_store._name(name)
        with tempfile.TemporaryDirectory(prefix='proxymity-burnin-') as temp:
            scratch = Path(temp)
            if not resolve.ExportBurnInPreset(name, str(scratch)):
                raise StageError('Resolve preset export failed')
            files = [f for f in scratch.iterdir() if f.is_file() and not f.is_symlink() and f.suffix.lower() == '.xml']
            if len(files) != 1:
                raise StageError('Resolve preset export did not produce one XML file')
            with files[0].open('rb') as stream:
                data = stream.read(MAX_XML + 1)
            return data, parse_xml(data)

    def _burnin_action(self, action, payload):
        with self.lock:
            if action == 'burnin_import_file':
                raise StageError('choose the file in the window')
            if self.controller._busy() and action not in ('burnin_list', 'burnin_refresh', 'burnin_preview'):
                raise StageError('Controls are locked while busy.')
            if action in ('burnin_list', 'burnin_refresh') and not payload:
                if action == 'burnin_refresh':
                    try:
                        resolve = self._resolve_burnin_app()
                        names = resolve.GetBurnInPresetList()
                        if not isinstance(names, list) or any(type(n) is not str for n in names):
                            raise StageError('Resolve preset list unavailable')
                        visible = []
                        for name in names:
                            if name.startswith('PXM-PROBE-'):
                                continue
                            _data, parsed = self._export_resolve_burnin(resolve, name)
                            if parsed['diagnostics']:
                                visible.append(name)
                        self._burnin_resolve_names, self._burnin_resolve_error = visible, None
                    except Exception as exc:
                        self._burnin_resolve_names, self._burnin_resolve_error = [], str(exc)
                return self._respond('state', {})
            if action == 'burnin_import_resolve' and set(payload) == {'name'}:
                resolve = self._resolve_burnin_app()
                name = self.burnin_store._name(payload['name'])
                names = resolve.GetBurnInPresetList()
                if not isinstance(names, list) or name not in names or name.startswith('PXM-PROBE-'):
                    raise StageError('Resolve preset is unavailable')
                data, parsed = self._export_resolve_burnin(resolve, name)
                if not parsed['diagnostics']:
                    raise StageError('this preset has no burn-in items')
                rec = self.burnin_store.import_bytes(name, data, origin='resolve')
            elif action == 'burnin_create' and set(payload) == {'name', 'layout'}:
                rec = self.burnin_store.create(payload['name'], payload['layout'])
            elif action == 'burnin_update' and set(payload) == {'id', 'name', 'layout'}:
                rec = self.burnin_store.update(payload['id'], payload['name'], payload['layout'])
            elif action == 'burnin_map' and set(payload) == {'id', 'mappings'}:
                rec = self.burnin_store.map_items(payload['id'], payload['mappings'])
            elif action == 'burnin_remove' and set(payload) == {'id'}:
                rec = self.burnin_store.remove(payload['id'])
                if self.bridge.settings.state()['settings']['burnin_style'] == rec['id']:
                    self.bridge.settings.update({'burnin_style': bstyles.CLASSIC})
            elif action == 'burnin_select' and set(payload) == {'id'}:
                ident = self._validate_burnin_selection(payload['id'])
                self.bridge.settings.update({'burnin_style': ident})
                rec = {'id': ident}
            elif action == 'burnin_preview' and set(payload) == {'id', 'clip_id'}:
                ident = self._validate_burnin_selection(payload['id'])
                self.bridge.settings.update({'burnin_style': ident})
                rec = {'id': ident}
            else:
                raise StageError('Invalid burn-in action')
            if action in ('burnin_import_resolve', 'burnin_create'):
                self.bridge.settings.update({'burnin_style': rec['id']})
            self._burnin_last_action = {'action': action, 'id': rec['id'], 'message': 'Done'}
            return self._respond('state', {})

    def _job_options(self, settings):
        """Generate only: the chosen output format and a LUT record re-verified by this backend (refuses otherwise)."""
        fmt = fmts.validate_format(settings.get('format', fmts.DEFAULT_FORMAT))
        lut_id = settings.get('lut_id') or ''
        lut = self.luts.resolve_for_job(lut_id, _sha256) if lut_id else None
        enc = fmts.validate_prores_encoder(settings.get('prores_encoder', fmts.DEFAULT_PRORES_ENCODER))
        style_id = settings.get('burnin_style', bstyles.CLASSIC)
        layout = self.burnin_store.snapshot(style_id) if settings.get('burn_enabled') and style_id.startswith('user:') else None
        return {'format': fmt, 'prores_encoder': enc, 'lut': lut, 'lut_id': lut_id, 'burnin_layout': layout}

    def _formats_state(self, settings):
        sel = settings.get('format', fmts.DEFAULT_FORMAT)
        return {'selected': sel, 'options': fmts.options(), 'bitrate_used': fmts.has_bitrate(sel), 'prores_encoder': fmts.prores_state(settings)}

    def _monitor_ctx(self, clip_id):
        """(row, mapping, n, info, per-slot source list) of the inspected clip; routing overrides are already in the snapshot."""
        snap = self.bridge.queue._snapshot
        row = next((r for r in (snap or {}).get('clips', []) if r.get('clip_id') == clip_id), None)
        m = row.get('audio_mapping') if row else None
        if not isinstance(m, dict) or not isinstance(m.get('embedded_audio_channels'), int) or not row.get('path'):
            raise StageError('That clip is not in the current selection')
        return row, m, m['embedded_audio_channels']

    def _monitor_slots(self, row, m, n):
        """Per output slot: ('silent',) | ('pending',) | ('na', reason) | ('ok', file key, int16 data, channel, shift samples)."""
        table = audio_levels.source_table(m)
        r3d = resolve_decode.is_resolve_only(row['path'])
        out = []
        for src in self._slot_sources(m, n):
            if src == 0:
                out.append(('silent',))
                continue
            t = table.get(src)
            if t is None:
                out.append(('na', 'channel not available'))
                continue
            if t['kind'] == 'camera':
                kind, path, chn = ('r3d', row['path'], n) if r3d else ('file', row['path'], 0)
            elif t['path']:
                kind, path, chn = 'file', t['path'], 0
            else:
                out.append(('na', 'recording not found'))
                continue
            res = self.monitor.get(kind, path, chn)
            if res['status'] == 'pending':
                out.append(('pending',))
            elif res['status'] != 'ready':
                out.append(('na', res.get('reason') or 'audio could not be read'))
            else:
                shift = 0 if t['kind'] == 'camera' else self.monitor.shift_samples(t['offset'], res.get('src_rate') or 48000)
                out.append(('ok', self.monitor.file_key(kind, path, chn), res['data'], t['ch'], shift))
        return out

    def _levels(self, p):
        """Per-frame peak levels (the waveform and the meter) of the inspected clip's OUTPUT channels after routing, camera and linked
        recordings alike. Never blocks: pending until every channel's audio is decoded."""
        if set(p) != {'id'} or type(p['id']) is not str or _has_forbidden({'id': p['id']}):
            raise StageError('A levels request carries exactly a clip id')
        import base64
        with self.lock:
            row, m, n = self._monitor_ctx(p['id'])
            out = {'id': p['id']}
            if n <= 0:
                return {'levels_reply': dict(out, status='unavailable', reason='this clip has no audio')}
            try:
                info = self.frames.info(row['path'])
            except preview_frames.FrameError as exc:
                return {'levels_reply': dict(out, status='unavailable', reason=str(exc))}
            plan = self._monitor_slots(row, m, n)
            if any(x[0] == 'pending' for x in plan):
                return {'levels_reply': dict(out, status='pending')}
            slots = []
            for x in plan:
                if x[0] == 'silent':
                    slots.append({'k': 'silent'})
                elif x[0] == 'na':
                    slots.append({'k': 'na', 'r': x[1]})
                else:
                    try:
                        arr = self.monitor.frame_peaks(x[1], x[2], x[3], x[4], info['frames'], info['fps'])
                    except audio_levels.LevelError as exc:
                        slots.append({'k': 'na', 'r': str(exc)})
                        continue
                    slots.append({'k': 'lv', 'd': base64.b64encode(arr.tobytes()).decode('ascii')})
            return {'levels_reply': dict(out, status='ready', frames=info['frames'], slots=slots)}

    def _audio(self, p):
        """Four seconds of the inspected clip's OUTPUT channels (16 kHz, 16-bit, one block per channel) for the page's Web Audio player."""
        if set(p) != {'id', 'k'} or type(p['id']) is not str or type(p['k']) is not int or isinstance(p['k'], bool) or not 0 <= p['k'] < 100000 or _has_forbidden({'id': p['id']}):
            raise StageError('An audio request carries exactly a clip id and a chunk number')
        import base64
        with self.lock:
            row, m, n = self._monitor_ctx(p['id'])
            out = {'id': p['id'], 'k': p['k'], 'rate': audio_levels.MON_RATE}
            if n <= 0:
                return {'audio_reply': dict(out, status='unavailable', reason='this clip has no audio')}
            try:
                info = self.frames.info(row['path'])
            except preview_frames.FrameError as exc:
                return {'audio_reply': dict(out, status='unavailable', reason=str(exc))}
            plan = self._monitor_slots(row, m, n)
            srcs = self._slot_sources(m, n)
            if any(x[0] == 'pending' for x in plan):
                return {'audio_reply': dict(out, status='pending', srcs=srcs)}
            total = audio_levels.MonitorService.out_samples(info['frames'], info['fps'])
            a = p['k'] * audio_levels.CHUNK_S * audio_levels.MON_RATE
            b = min(total, a + audio_levels.CHUNK_S * audio_levels.MON_RATE)
            if a >= total:
                return {'audio_reply': dict(out, status='end', srcs=srcs)}
            slots = []
            for x in plan:
                if x[0] != 'ok':
                    slots.append({'k': 'silent' if x[0] == 'silent' else 'na'})
                    continue
                pcm = audio_levels.MonitorService.aligned(x[2], x[3], x[4], total, a, b)
                slots.append({'k': 'pcm', 'd': base64.b64encode(pcm.astype('<i2').tobytes()).decode('ascii')})
            return {'audio_reply': dict(out, status='ready', srcs=srcs, n=b - a, slots=slots)}

    def _frame(self, p):
        """Scrub/play: one frame of the inspected source clip (output look). Read-only; the page names the clip by id and the frame by
        number, never a path. The reply is not a state: the page recognises `frame_reply`."""
        if set(p) - {'lo'} != {'id', 'n'} or ('lo' in p and p['lo'] is not True) or type(p['id']) is not str or type(p['n']) is not int or isinstance(p['n'], bool) or not 0 <= p['n'] < 10_000_000:
            raise StageError('A frame request carries exactly a clip id and a frame number')
        if _has_forbidden(p):
            raise StageError('Path or grant fields are not accepted from the page')
        with self.lock:   # only the lookup is under the backend lock; the decode (about a second on a 4K clip) must not hold up clicks, sound or waveforms
            ctx = self._frame_ctx
            path = ctx['paths'].get(p['id'])
            if not path:
                raise StageError('That clip is not in the current selection')
            if ctx['lut_blocked']:
                raise StageError('LUT not in the current list')
            fr = dict(
                name=Path(path).name,
                show_name=ctx['show_name'],
                show_tc=ctx['show_tc'],
                lut=ctx['lut'],
                style=ctx.get('style', ''),
                show_frame=ctx.get('show_frame', True),
                show_rate=ctx.get('show_rate', True),
                show_res=ctx.get('show_res', False),
                custom_text=ctx.get('custom_text', ''),
            )
        try:
            out = self.frames.frame(path, p['n'], lo=bool(p.get('lo')), **fr)
        except preview_frames.FrameError as exc:
            raise StageError(str(exc))
        out['id'] = p['id']
        return {'frame_reply': out}

    def _open_proxy(self, p):
        """Right-click on a clip: open that clip's finished proxy (default app) or its folder. Only a regular file inside the granted
        output folder, found by the same rule that decides where the proxy is written; the host checks it again before opening."""
        if set(p) != {'id', 'what'} or type(p['id']) is not str or p['what'] not in ('file', 'folder') or _has_forbidden({'id': p['id']}):
            raise StageError('An open request carries a clip id and file or folder')
        from proxymity.production import replicated_folders
        with self.lock:
            out = self.grants.output
            if out is None:
                raise StageError('Choose an output folder first.')
            snap = self.bridge.queue._snapshot
            row = next((r for r in (snap or {}).get('clips', []) if r.get('clip_id') == p['id']), None)
            if not row or not row.get('path'):
                raise StageError('That clip is not in the current selection')
            s = self.bridge.settings.state()['settings']
            levels = int(s.get('replicate_levels', 0)) if s.get('replicate') else 0
            target = Path(out).joinpath(*replicated_folders(row['path'], levels), Path(row['path']).stem + '.mov')
            real, root = os.path.realpath(str(target)), os.path.realpath(str(out))
            if not (os.path.isfile(real) and osdeps.same_or_inside(real, root)):
                raise StageError('This clip has no proxy in the output folder yet.')
            shown = real if p['what'] == 'file' else os.path.dirname(real)
            self.pending_open = shown
            self.opened.append(shown)
            return self._respond('state', {})

    def _open_path(self, path):
        """Only the granted output folder, or the report/log of the run the driver launched (already recorded and re-checked)."""
        p = Path(path)
        if self.grants.output is not None and p == self.grants.output:
            self.pending_open = str(p); self.opened.append(str(p)); return
        req = self.driver.req or {}
        if p not in (req.get('report_path'), req.get('log_path')):
            raise StageError('Nothing available to open.')
        self.driver.registry().classify(str(req['run_dir']))
        self.pending_open = str(p); self.opened.append(str(p))

    # ---- renderer (untrusted) -----------------------------------------
    def handle_renderer(self, req):
        if type(req) is not dict or set(req) != {'action', 'payload'} or type(req['action']) is not str or type(req['payload']) is not dict:
            raise StageError('Invalid request')
        a, p = req['action'], req['payload']
        checked = {k: v for k, v in p.items() if k != 'kind'} if a == 'log_client' else p
        if _has_forbidden(checked):
            raise StageError('Path or grant fields are not accepted from the page')
        if a.startswith('burnin_'):
            return self._burnin_action(a, p)
        if a in USER_CONSOLE_ACTIONS:
            self._log_user_console(a, p if type(p) is dict else {})
        if a == 'auto_refresh':   # the window coming back to the front: follows Resolve's selection only when asked to, and never drops a loaded list
            with self.lock:
                if self._recall is not None:
                    return self._respond('state', {})
            a = 'refresh'
        if a == 'refresh':        # an explicit Refresh selection goes back to Resolve's selection
            with self.lock:
                self._recall = None
                self._recall_info = None
        if a in ('list_save', 'list_load', 'list_remove'):
            return getattr(self, '_' + a)(p)
        if a == 'frame':
            return self._frame(p)
        if a == 'routing':
            return self._routing(p)
        if a == 'pause':
            return self._pause(p)
        if a == 'levels':
            return self._levels(p)
        if a == 'audio':
            return self._audio(p)
        if a == 'voice':
            return self._voice(p)
        if a == 'voice_config':
            return self._voice_config(p)
        if a == 'console':
            return self._console(p)
        if a == 'console_save':
            return self._console_save(p)
        if a == 'follow':
            return self._follow(p)
        if a == 'reel_arm':
            return self._reel_arm(p)
        if a == 'reel_clear':
            return self._reel_clear(p)
        if a == 'reel_now':
            return self._reel_now(p)
        if a == 'reel_cancel':
            return self._reel_cancel(p)
        if a == 'voice_test':
            return self._voice_test(p)
        if a == 'log_client':
            return self._log_client(p)
        if a == 'autolink':
            return self._autolink(p)
        if a == 'link_now':
            return self._link_now(p)
        if a == 'open_proxy':
            return self._open_proxy(p)
        if a in FOLDER_ACTIONS:
            raise StageError('Folders are chosen by the host only; the page cannot supply a path')
        if a not in JOB_ACTIONS | BRIDGE_ACTIONS:
            raise StageError('Action not allowed')
        if _has_forbidden(p):
            raise StageError('Path or grant fields are not accepted from the page')
        if a == 'update' and type(p.get('changes')) is dict and p['changes'].get('lut_id'):
            # Outside the backend lock: the LUT list walk and the first ffmpeg parse of a LUT must never hold up the frames of a clip
            # that is playing. (LutService has its own lock; the verdict is cached per file version.)
            try:
                entry = self.luts.lookup(p['changes']['lut_id'])  # fresh list: id must be present now
                verdict = self.luts.verdict(entry)
            except (ValueError, TypeError) as exc:
                raise StageError(str(exc)) from exc
            if not verdict['ok']:
                raise StageError('LUT refused: ' + verdict['reason'])
        with self.lock:
            self._hold_selection = a in ('generate', 'resume', 'retry') and not self._follow_on()
            try:
                if a == 'generate':
                    if set(p) != {'fingerprint'} or type(p['fingerprint']) is not str:
                        raise StageError('Generate needs only the selection fingerprint that was shown')
                    live_fp = selection_fingerprint(self.bridge.reader())
                    shown_fp = self._fp_shown()
                    if not (p['fingerprint'] == self.displayed_fp == shown_fp == live_fp):
                        raise StageError('The clips changed in Resolve since this list was loaded. Load the list again. No job was started.' if self._recall is not None else 'Selection changed since it was shown; refresh before generating. No job was started.')
                    self._skip_unsupported()
                    self._reel_job['result'] = None   # a new run starts: the last direct reel result no longer applies
                    p = {}
                if a == 'update':
                    changes = p.get('changes') if type(p.get('changes')) is dict else {}
                    if 'format' in changes:
                        fmts.validate_format(changes['format'])
                    if 'prores_encoder' in changes:
                        fmts.validate_prores_encoder(changes['prores_encoder'])
                    if 'burnin_style' in changes:
                        self._validate_burnin_selection(changes['burnin_style'])
                    if 'burn_custom' in changes:
                        changes = dict(changes, burn_custom=validate_burn_custom(changes['burn_custom']))
                if a == 'refresh':
                    self.skipped = []
                try:
                    state = self._respond(a, p)
                except (ValueError, TypeError) as exc:  # validation errors from ui_settings / bridge: state the reason
                    raise StageError(str(exc)) from exc
                if a == 'cancel' and self.controller._busy():
                    self._escalate_later()
                return state
            finally:
                self._hold_selection = False

    def _skip_unsupported(self):
        """Before a job: exclude included clips the encoder cannot take (visible reason); refuse only if none remain."""
        state = self.controller.handle({'action': 'state', 'payload': {}})
        paths, _n, _t = self._media_specs(state)
        skipped, kept = [], 0
        for row in state['clips']:
            if not row.get('included'):
                continue
            if not self.driver.reel and self._proxy_made(paths.get(str(row['id'])), state['settings_state']['settings']):   # with a reel armed the driver reuses (or re-renders into a work folder) the clips that already have a proxy
                skipped.append({'name': row['name'], 'reason': 'already in the output folder'})
                self.controller.handle({'action': 'include', 'payload': {'id': row['id'], 'included': False}})
                continue
            res = self.support.check_now(paths.get(str(row['id'])))
            if res['ok']:
                kept += 1
                continue
            skipped.append({'name': row['name'], 'reason': res['reason']})
            self.controller.handle({'action': 'include', 'payload': {'id': row['id'], 'included': False}})
        self.skipped = skipped
        if skipped and not kept:
            raise StageError('No selected clip can be made: ' + '; '.join(f"{x['name']}: {x['reason']}" for x in skipped))

    # ---- host only -----------------------------------------------------
    def handle_host(self, msg):
        kind, payload = msg['kind'], msg['payload']
        with self.lock:
            if kind == 'burnin_file':
                import base64
                if self.controller._busy() or type(payload) is not dict or set(payload) != {'name', 'xml_base64'}:
                    raise StageError('Invalid burn-in file request')
                name, encoded = payload['name'], payload['xml_base64']
                if type(name) is not str or type(encoded) is not str or len(encoded) > 699052:
                    raise StageError('Invalid burn-in file or file is too large')
                name = name.replace('\\', '/').split('/')[-1]
                try:
                    data = base64.b64decode(encoded, validate=True)
                except (ValueError, TypeError) as exc:
                    raise StageError('Invalid burn-in file encoding') from exc
                if len(data) > 524288:
                    raise StageError('Burn-in file is too large')
                rec = self.burnin_store.import_bytes(name, data)
                self.bridge.settings.update({'burnin_style': rec['id']})
                self._burnin_last_action = {'action': 'burnin_import_file', 'id': rec['id'], 'message': 'Imported'}
                return self._respond('state', {})
            if kind == 'grant':
                if set(payload) != {'output_dir', 'run_root'}:
                    raise StageError('A grant must carry exactly output_dir and run_root')
                if self.controller._busy():
                    raise StageError('Folders cannot change while a job is active')
                self.grants.grant(payload)
                self.controller.output = self.grants.output
                self.bridge.settings.set_output_from_host(str(self.grants.output))
                self.driver.registry()
                return self._respond('state', {})
            if kind == 'media_resolve':
                # Host-only: the host streams only what this returns, and re-checks the real path itself.
                if set(payload) != {'id'}:
                    raise StageError('media_resolve carries exactly id')
                try:
                    real = self.playback.resolve(payload['id'], str(self.grants.output) if self.grants.output else None)
                except playback_registry.PlaybackError as exc:
                    raise StageError(str(exc)) from exc
                return {'ok': True, 'path': real}
            if kind == 'choose_run':
                if set(payload) != {'run_dir'}:
                    raise StageError('choose_run carries exactly run_dir')
                if self.controller._busy():
                    raise StageError('Run cannot change while a job is active')
                real, _entry, _cls = self.driver.registry().classify(payload['run_dir'])
                self.controller.run = real
                return self._respond('state', {})
            raise StageError('Unknown host message')

    def shutdown(self):
        """Backend exit: cancel an active worker cooperatively, then stop only owned processes."""
        if self.controller._busy():
            self.driver.req['cancel_path'].write_text('cancel requested\n', encoding='utf-8')
            self.driver.escalate(wait=3.0, grace=1.0)
        try:
            self.frames.close()
        except Exception:
            pass
        proc_tree.stop_owned_tree(os.getpid(), os.environ.get(proc_tree.OWNER_ENV), grace=1.0)


def _watch_parent(backend: ProductionBackend, parent: int, identity: str | None = None):
    """If the supervisor disappears, the backend cannot rely on it to clean up: shut down the same way. identity (Windows: the parent's creation
    time, taken at start) makes a reused pid count as a dead parent."""
    while True:
        time.sleep(0.5)
        if osdeps.parent_alive(parent, identity):
            continue
        try:
            backend.shutdown()
        finally:
            os._exit(3)


MAX_REQUEST_CHARS = 704000   # a request longer than this is refused ('Request too large'); process() also counts its bytes


def read_request_line(stream) -> str:
    """Bound both each read and retained input; drain any oversized line."""
    chunks = []
    retained = 0
    while True:
        piece = stream.readline(min(65536, max(1, MAX_REQUEST_CHARS + 1 - retained)))
        if not piece:
            break
        if retained <= MAX_REQUEST_CHARS:
            chunks.append(piece)
            retained += len(piece)
        if piece.endswith('\n'):
            break
        if retained > MAX_REQUEST_CHARS:
            while True:
                rest = stream.readline(65536)
                if not rest or rest.endswith('\n'):
                    break
            break
    return ''.join(chunks)


def serve(backend: ProductionBackend, stdin=sys.stdin, stdout=sys.stdout) -> None:
    """One reader thread queues every request. Frame decodes run on their own worker so a click (inspect, include, routing), the
    waveform and the sound are never queued behind a decode; a frame for a clip you have clicked away from is answered "Superseded"
    instead of being decoded. Everything else is handled in arrival order, as before."""
    parent = os.getppid()
    threading.Thread(target=_watch_parent, args=(backend, parent, osdeps.win_identity(parent) if osdeps.IS_WINDOWS else None), daemon=True).start()
    pending, frames_q, cv, eof, latest = collections.deque(), collections.deque(), threading.Condition(), [False], [None]
    out_lock = threading.Lock()

    def emit(obj):
        with out_lock:
            print(json.dumps(obj, separators=(',', ':'), default=str), file=stdout, flush=True)

    def _classify(line):
        try:
            m = json.loads(line)
            rq = m.get('request') if isinstance(m, dict) else None
            if isinstance(rq, dict) and isinstance(rq.get('payload'), dict):
                return rq.get('action'), rq['payload'].get('id')
        except ValueError:
            pass
        return None, None

    def _reader():
        for ln in iter(lambda: read_request_line(stdin), ''):
            a, c = _classify(ln)
            with cv:
                (frames_q if a == 'frame' else pending).append((ln, c))
                if a in ('inspect', 'frame') and c is not None:
                    latest[0] = c   # the clip being looked at now
                cv.notify_all()
        with cv:
            eof[0] = True
            cv.notify_all()

    def process(line, allow_open):
        rid = None
        try:
            if len(line.encode('utf-8')) > MAX_REQUEST_CHARS:
                raise StageError('Request too large')
            msg = json.loads(line)
            if type(msg) is not dict:
                raise StageError('Invalid request')
            rid = msg.get('id') if type(msg.get('id')) is str and len(msg['id']) <= 64 else None
            kind = msg.get('kind')
            if kind == 'renderer':
                if len(line.encode('utf-8')) > 8192:
                    raise StageError('Request too large')
                if set(msg) - {'kind', 'id', 'request'} or 'request' not in msg:
                    raise StageError('Invalid renderer envelope')
                out = {'ok': True, 'state': backend.handle_renderer(msg['request'])}
            elif kind in ('grant', 'choose_run', 'burnin_file'):
                if set(msg) - {'kind', 'id', 'payload'} or type(msg.get('payload')) is not dict:
                    raise StageError('Invalid host message')
                out = {'ok': True, 'state': backend.handle_host(msg)}
            elif kind == 'media_resolve':
                # host-only: {'ok': True, 'path': real} for the host's stream; never forwarded to the page
                if set(msg) - {'kind', 'id', 'payload'} or type(msg.get('payload')) is not dict:
                    raise StageError('Invalid host message')
                out = dict(backend.handle_host(msg))
            else:
                raise StageError('Unknown message kind')
        except StageError as exc:
            backend.console_ring.append('error', 'backend', str(exc), where='request')
            out = {'ok': False, 'error': str(exc)}
        except Exception as exc:
            try:
                act = (json.loads(line).get('request') or {}).get('action')
            except Exception:
                act = None
            backend.ilog.write('backend', f'{type(exc).__name__}: {exc}', f'request {act}')
            out = {'ok': False, 'error': 'Request rejected or state changed; refresh'}
        if allow_open:   # frame requests never open anything and must not take an open request made by another thread
            op = backend.pending_open
            backend.pending_open = None
            if op and out.get('ok'):
                out['open_path'] = op  # host-only top-level field: the host strips it and validates it again
        if rid:
            out['id'] = rid
        emit(out)

    def frame_worker():
        while True:
            with cv:
                while not frames_q and not eof[0]:
                    cv.wait()
                if not frames_q:
                    return
                line, c = frames_q.popleft()
                stale = latest[0] is not None and c != latest[0]
            if stale:
                try:
                    srid = json.loads(line).get('id')
                except ValueError:
                    srid = None
                emit({'ok': False, 'error': 'Superseded', **({'id': srid} if isinstance(srid, str) and len(srid) <= 64 else {})})
                continue
            process(line, False)

    threading.Thread(target=_reader, daemon=True, name='stdin-reader').start()
    worker = threading.Thread(target=frame_worker, daemon=True, name='frame-worker')
    worker.start()
    try:
        while True:
            with cv:
                while not pending and not eof[0]:
                    cv.wait()
                if not pending:
                    break
                line, _c = pending.popleft()
            process(line, True)
        worker.join(timeout=30)
    finally:
        backend.shutdown()


def live_ids_reader(wanted):
    """Production: the clips of a saved list, read from the open Resolve project by clip id (file path as a fallback). Never mutates Resolve."""
    import DaVinciResolveScript
    resolve = DaVinciResolveScript.scriptapp('Resolve')
    if not resolve:
        raise RuntimeError('Resolve unavailable')
    return production_mod.resolve_snapshot_for(resolve, wanted)


def live_reader():
    """Production snapshot: the live Resolve selection through the read-only API. Never mutates Resolve."""
    return readonly.live_reader()


def main(argv=None) -> int:
    """Production entry. Paths come from the launcher's arguments, never from a page. There is no reader injection here."""
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('--settings', required=True)
    ap.add_argument('--profiles', required=True)
    ap.add_argument('--recent', required=True)
    args = ap.parse_args(argv)
    backend = ProductionBackend(live_reader, settings_path=args.settings, profiles_path=args.profiles,
                                recent_path=args.recent, reader_kind='live', ids_reader=live_ids_reader)
    serve(backend)
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
