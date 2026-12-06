"""Uninstalled capability boundary for the read-only bridge and an injected job driver.

Host methods are trusted; handle() is the entire untrusted renderer interface.
The driver must own its worker and retain every artifact. This component alone is
not permission to connect a production driver or install the candidate UI.
"""
from __future__ import annotations
import copy
import threading
from pathlib import Path
from proxymity.common import StageError
from proxymity.ui_native import recent_state

class Controller:
    def __init__(self, bridge, driver, choose_output, choose_run, open_path):
        self.bridge, self.driver = bridge, driver
        self.choose_output, self.choose_run, self.open_path = choose_output, choose_run, open_path
        self.lock = threading.RLock()
        self.output = self.run = None
        self.options_provider = None  # host-only: adds the format and the re-verified LUT record to the job settings
        self.cancel_requested = False
        self.finish_requested = False
        self.result = None

    def _busy(self):
        proc = getattr(self.driver, 'proc', None)
        return proc is not None and proc.poll() is None

    def _idle(self):
        if self._busy(): raise StageError('A worker is already active.')

    def _snapshot(self):
        # Full equality catches selection, project, mappings, source metadata and
        # links, including changes outside the included subset. No atomicity is claimed.
        old = copy.deepcopy(self.bridge.queue._snapshot)
        live = copy.deepcopy(self.bridge.reader())
        if old is None or old != live: raise StageError('Resolve selection or source changed; refresh.')
        included = {r['clip_id'] for r in self.bridge.queue.state()['clips'] if r['included']}
        if not included: raise StageError('Include at least one clip.')
        return old, live, included

    def _start(self, mode):
        self._idle()
        old, live, included = self._snapshot()
        if mode == 'generate':
            if self.output is None: raise StageError('Choose an output folder first.')
            # Driver must accept trusted host settings and output; fixture adapter
            # does not implement this contract and cannot be installed here.
            settings = self.bridge.settings.state()['settings']
            if self.options_provider is not None:
                settings = {**settings, **self.options_provider(settings)}
            request = self.driver.prepare(old, live, included, self.output, copy.deepcopy(settings))
        else:
            if self.run is None: raise StageError('Choose a retained run first.')
            if recent_state(self.run) != ('interrupted' if mode == 'resume' else 'failed'):
                raise StageError('Selected run is not eligible.')
            settings = self.bridge.settings.state()['settings']
            if self.options_provider is not None:
                settings = {**settings, **self.options_provider(settings)}
            request = self.driver.prepare_existing(self.run, live, mode, copy.deepcopy(settings))
        # Re-read immediately before launch/adoption; driver must repeat source
        # identity checks at process entry and reject changed control files.
        _, fresh, fresh_ids = self._snapshot()
        if fresh_ids != included or fresh != live: raise StageError('Selection changed before launch.')
        self.driver.launch(fresh)
        self.run = request['run_dir']
        self.cancel_requested = False
        self.finish_requested = False
        self.result = None
        return request

    def _status(self):
        busy = self._busy()
        self.bridge.set_busy_from_host(busy)
        if not busy and getattr(self.driver, 'proc', None) is not None and self.result is None:
            self.result = self.driver.result()
        try: progress = self.driver.progress() if getattr(self.driver, 'req', None) else None
        except Exception: progress = {'state':'unknown','percent':0,'status_line':'Progress unavailable','eta_text':''}
        # Never return report contents, file names or error text from worker files.
        outcome = None
        if self.result is not None:
            report = self.result.get('report')
            status = report.get('status') if isinstance(report, dict) else None
            outcome = 'complete' if self.result.get('passed') and status == 'PASS' else ('cancelled' if status in ('CANCELLED','CANCELED') else 'failed')
        return {'busy':busy,'cancel_requested':self.cancel_requested,'finish_requested':self.finish_requested and busy,'outcome':outcome,'progress':progress,
                'output_selected':self.output is not None,'run_selected':self.run is not None,
                'auto_link':False,'native_preset_rendering':False,'native_fitting':False}

    def handle(self, request):
        with self.lock:
            if type(request) is not dict or set(request) != {'action','payload'} or type(request['action']) is not str or type(request['payload']) is not dict:
                raise ValueError('Invalid request')
            action, payload = request['action'], request['payload']
            self._status()
            if action in ('choose_output','choose_run','open_output','open_report','open_log','generate','resume','retry','cancel','finish_stop','job_state'):
                if payload: raise ValueError('Payload not allowed')
                if action == 'choose_output':
                    self._idle(); chosen = self.choose_output()
                    if chosen is not None:
                        path = Path(chosen).resolve(strict=True)
                        if not path.is_dir(): raise StageError('Invalid output folder.')
                        self.output = path
                        self.bridge.settings.set_output_from_host(str(path))
                elif action == 'choose_run':
                    self._idle(); chosen = self.choose_run()
                    if chosen is not None:
                        path = Path(chosen).resolve(strict=True)
                        if not path.is_dir(): raise StageError('Invalid run folder.')
                        self.run = path
                elif action.startswith('open_'):
                    path = self.output if action == 'open_output' else (getattr(self.driver, 'req', None) or {}).get('report_path' if action == 'open_report' else 'log_path')
                    if path is None: raise StageError('Nothing available to open.')
                    self.open_path(Path(path))
                elif action in ('generate','resume','retry'): self._start(action)
                elif action == 'finish_stop':
                    if self._busy():
                        # Cooperative and gentle: the worker finishes the file it is on, then leaves the rest of the queue unmade.
                        cp = self.driver.req['cancel_path']
                        cp.with_name(cp.name.replace('CANCEL', 'FINISH', 1)).write_text('finish then stop\n', encoding='utf-8')
                        self.finish_requested = True
                elif action == 'cancel':
                    if self._busy():
                        # Do not wait or signal unrelated processes; cancellation is cooperative.
                        self.driver.req['cancel_path'].write_text('cancel requested\n', encoding='utf-8')
                        self.cancel_requested = True
            else:
                if self._busy() and action != 'state': raise StageError('Controls are locked while busy.')
                self.bridge.handle(request)
            state = self.bridge.handle({'action':'state','payload':{}})
            # Settings contain the native output path; renderer receives only a capability flag.
            state['settings_state']['settings']['output'] = ''
            state['job'] = self._status()
            state.update({'busy':state['job']['busy'],'auto_link':False,'native_preset_rendering':False,'native_fitting':False})
            return state
