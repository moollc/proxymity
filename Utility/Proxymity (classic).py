"""DaVinci Resolve Utility launcher. Opens Proxymity (classic window) for the selected Media Pool clips."""
from __future__ import annotations
import json
import os
import subprocess
import sys
import time
import threading
from pathlib import Path

def locate_workflow_root() -> Path:
    override = os.environ.get('PROXYMITY_ROOT')
    candidates = [Path(override).expanduser()] if override else []
    candidates.extend(Path(__file__).resolve().parents)
    for candidate in candidates:
        if (candidate / 'proxymity' / 'production.py').is_file():
            return candidate.resolve()
    raise RuntimeError('Proxymity backend not found; set PROXYMITY_ROOT to proxymity.')

ROOT = locate_workflow_root()
REPO_ROOT = ROOT.parent
FIXTURE_DIR = Path(os.environ.get('PROXYMITY_FIXTURE_DIR') or ROOT / 'runs' / 'fixture').expanduser()
sys.path.insert(0, str(ROOT))

from proxymity.production import resolve_snapshot
from proxymity import osdeps
from proxymity.ui_settings import (
    load_settings,
    save_settings,
    load_profiles,
    save_profile,
    reset_settings,
    validate_bitrate,
    validate_scale,
)
from proxymity.ui_routing import format_routing_preview, parse_slot_routing
from proxymity.ui_native import filter_snapshot, preset_names, validate_burn_choice, PreviewWorker, output_dimensions, recent_state
from proxymity.ui_controller import (
    get_runner_python,
    prepare_generation_request,
    prepare_resume_request,
    prepare_retry_request,
    parse_progress,
    safe_cancel_worker,
    load_recent_jobs,
)
import DaVinciResolveScript as dvr

resolve = dvr.scriptapp('Resolve')
if resolve is None:
    raise RuntimeError('Could not connect to DaVinci Resolve')
fusion = resolve.Fusion()
ui = fusion.UIManager
disp = dvr.UIDispatcher(ui)

WINDOW_ID = 'Proxymity'
REVIEW_FIXTURE = '--review-fixture' in sys.argv
FIXTURE = '--smoke-fixture' in sys.argv or REVIEW_FIXTURE
SMOKE = '--smoke-ui' in sys.argv or '--smoke-fixture' in sys.argv
SMOKE_REPORT = next(
    (arg.split('=', 1)[1] for arg in sys.argv if arg.startswith('--smoke-report=')),
    str(ROOT / 'runs' / 'ui-smoke-report.json')
)

# ---------------------------------------------------------------------------
# Single-instance guard
# Iterate .values() because UIManager.FindWindows returns a dict of remote
# window objects (keys are integer handles, values are the window objects).
# ---------------------------------------------------------------------------
def _find_existing_window() -> object | None:
    try:
        windows = ui.FindWindows({'ID': WINDOW_ID})
        if isinstance(windows, dict):
            for w in windows.values():
                try:
                    # cancelEnabled True means a job is active; do not steal focus
                    if w.Find('cancel') and w.Find('cancel').Enabled:
                        return w  # busy window – do not raise
                    return w
                except Exception:
                    return w
        elif hasattr(windows, '__iter__'):
            for w in windows:
                return w
    except Exception:
        pass
    return None

if not SMOKE and not REVIEW_FIXTURE:
    existing = _find_existing_window()
    if existing is not None:
        # Raise existing idle window only; never interrupt an active job.
        try:
            if not (existing.Find('cancel') and existing.Find('cancel').Enabled):
                existing.Show()
                existing.Raise()
        except Exception:
            pass
        sys.exit(0)

# ---------------------------------------------------------------------------
# Gate (hard-disabled; never unlock without verified video+PCM proxy proof)
# ---------------------------------------------------------------------------
def gate_passes(path=None) -> tuple[bool, str]:
    """Native proxy autolinking MUST remain hard-disabled until verified with video+PCM proof."""
    return False, 'Automatic proxy linking is disabled pending compatibility verification.'

def choose_folder(prompt: str) -> str:
    return osdeps.choose_folder(prompt)   # osascript on macOS, a PowerShell folder dialog on Windows

def open_path(path: str | Path | None) -> None:
    osdeps.open_path(path)   # `open` on macOS, os.startfile on Windows

settings = load_settings()
profiles = load_profiles()
state = {
    'snapshot': None,
    'worker': None,
    'run_dir': None,
    'report': None,
    'progress': None,
    'cancel': None,
    'log': None,
    'started_at': None,
    'close_when_stopped': False,
    'closed': False,
    'included': set(),
    'refreshing': False,
    'inspected': 0, 'preview_key': None, 'lock_busy': None, 'preview_worker': PreviewWorker(ROOT / 'runs' / 'preview-cache' if not FIXTURE else FIXTURE_DIR / 'preview-cache'), 'recent': [],
}
SMOKE_TICKS = 0

# ---------------------------------------------------------------------------
# Layout — compact ~760x540 logical to fit 988x640 logical display
# Primary actions row + secondary actions row; no clipped buttons.
# ---------------------------------------------------------------------------
def compact_button(**opts):
    return ui.Button({**{'Weight': 0, 'MinimumSize': [0, 24], 'MaximumSize': [16777215, 28]}, **opts})

def channel_card(number):
    return ui.Label({'ID': 'ch' + str(number), 'Text': 'CH ' + str(number), 'WordWrap': True, 'Weight': 1, 'MinimumSize': [0, 34], 'MaximumSize': [16777215, 40]})

def row(items, **opts):
    return ui.HGroup({'Weight': 0, **opts}, items)

layout = ui.VGroup([
    row([ui.Label({'Text': 'PROXYMITY (CLASSIC)', 'Weight': 0}), ui.Label({'ID': 'project', 'Text': 'Project: checking…', 'Weight': 1}), ui.Label({'ID': 'notice', 'Text': 'Automatic linking unavailable', 'Weight': 0})]),
    ui.HGroup({'Weight': 1}, [
        ui.VGroup({'Weight': 2, 'MinimumSize': [170, 0]}, [
            row([ui.Label({'Text': 'SELECT CLIPS', 'Weight': 1}), compact_button(ID='refresh', Text='Refresh')]),
            ui.Tree({'ID': 'clips', 'ColumnCount': 1, 'HeaderHidden': True, 'RootIsDecorated': False, 'MinimumSize': [170, 100], 'Weight': 1}),
            compact_button(ID='generate', Text='Generate Files', Enabled=False),
        ]),
        ui.VGroup({'Weight': 4, 'MinimumSize': [250, 0]}, [
            ui.Label({'ID': 'preview_header', 'Text': 'OUTPUT PREVIEW', 'Weight': 0}),
            ui.Button({'ID': 'preview', 'Text': 'Select a clip', 'IconSize': [240, 135], 'MinimumSize': [200, 100], 'Weight': 1, 'Flat': True}),
            ui.Label({'ID': 'preview_caption', 'Text': 'First frame • no playback', 'Weight': 0}),
            row([ui.Label({'Text': 'AUDIO ROUTING • PCM 16-bit / 48 kHz', 'Weight': 1}), compact_button(ID='details', Text='Details…')]),
            row([channel_card(1), channel_card(2), channel_card(3), channel_card(4)]),
            row([channel_card(5), channel_card(6), channel_card(7), channel_card(8)]),
            ui.Label({'Text': 'Timeline variants: see details', 'ToolTip': 'Timeline variants unavailable; details include offsets and fallback.', 'Weight': 0}),
        ]),
        ui.VGroup({'Weight': 4, 'MinimumSize': [330, 0]}, [
            ui.Label({'Text': 'OUTPUT SETTINGS', 'Weight': 0}),
            row([ui.ComboBox({'ID': 'profile_select', 'Weight': 1, 'MinimumSize': [120, 0]}), compact_button(ID='apply_profile', Text='Apply'), compact_button(ID='reset_defaults', Text='Reset')]),
            row([ui.LineEdit({'ID': 'profile_name', 'PlaceholderText': 'Profile name', 'Weight': 1}), compact_button(ID='save_profile', Text='Save')]),
            row([ui.Label({'Text': 'Size', 'Weight': 0}), ui.ComboBox({'ID': 'size', 'Weight': 1}), ui.Label({'Text': 'MOV / H.264 All-I', 'Weight': 0})]),
            row([ui.Label({'Text': '24p kbps', 'Weight': 0}), ui.LineEdit({'ID': 'b24', 'Text': str(settings.get('b24', 7777)), 'Weight': 1, 'MinimumSize': [50, 0]}), ui.Label({'Text': '60p', 'Weight': 0}), ui.LineEdit({'ID': 'b60', 'Text': str(settings.get('b60', 9999)), 'Weight': 1, 'MinimumSize': [50, 0]})]),
            ui.CheckBox({'ID': 'burn_enabled', 'Text': 'DATA BURN-IN', 'Checked': settings.get('burn_enabled', True), 'Weight': 0}),
            row([ui.ComboBox({'ID': 'native_preset', 'Weight': 1, 'MinimumSize': [120, 0]}), compact_button(ID='refresh_presets', Text='↻'), compact_button(ID='edit_preset', Text='Edit…', ToolTip='Open Workspace > Data Burn-In in Resolve')]),
            row([ui.Label({'Text': 'Native preset rendering unsupported', 'Weight': 1}), ui.CheckBox({'ID': 'fit_native', 'Text': 'Fit', 'Enabled': False, 'Weight': 0, 'ToolTip': 'Native preset fitting requires a Resolve rendering bridge.'})]),
            row([ui.CheckBox({'ID': 'burnname', 'Text': 'Filename', 'Checked': settings.get('burnname', True), 'Weight': 1}), ui.CheckBox({'ID': 'burntc', 'Text': 'Source TC', 'Checked': settings.get('burntc', True), 'Weight': 1}), compact_button(ID='restore_fields', Text='Restore')]),
            ui.Label({'Text': 'OUTPUT FOLDER', 'Weight': 0}),
            ui.LineEdit({'ID': 'output', 'Text': settings.get('output', ''), 'Weight': 0}),
            row([compact_button(ID='browse', Text='Browse…'), compact_button(ID='openout', Text='Open folder')]),
            ui.Label({'ID': 'output_summary', 'Text': 'MOV • H.264 All-I • PCM 16 / 48 kHz', 'WordWrap': True, 'Weight': 0, 'MinimumSize': [0, 36]}),
            ui.CheckBox({'ID': 'verify_full_hash', 'Text': 'Advanced: full source rehash', 'Checked': settings.get('verify_full_hash', False), 'Weight': 0}),
        ]),
    ]),
    row([ui.Label({'ID': 'percent', 'Text': '0%', 'Weight': 0}), ui.Label({'ID': 'eta', 'Text': '', 'Weight': 1}), compact_button(ID='cancel', Text='Cancel', Enabled=False), compact_button(ID='openreport', Text='QA'), compact_button(ID='openlog', Text='Log'), ui.ComboBox({'ID': 'recent', 'Weight': 1, 'MinimumSize': [130, 0]}), compact_button(ID='resume', Text='Resume…'), compact_button(ID='retry', Text='Retry…')]),
    ui.Label({'ID': 'status', 'Text': 'Ready', 'WordWrap': True, 'Weight': 0, 'MaximumSize': [16777215, 36]}),
])

win = disp.AddWindow(
    {'ID': WINDOW_ID, 'WindowTitle': 'Proxymity (classic)', 'Geometry': [10, 25, 960, 590]},
    layout
)

# Populate Size combo box
size_combo = win.Find('size')
size_combo.Clear()
size_combo.AddItem('Quarter (1/4)')
size_combo.AddItem('Half (1/2)')
size_combo.AddItem('Full (1/1)')
initial_size = settings.get('size', 'Quarter').lower()
if 'half' in initial_size:
    size_combo.CurrentIndex = 1
elif 'full' in initial_size:
    size_combo.CurrentIndex = 2
else:
    size_combo.CurrentIndex = 0

def refresh_profiles_list():
    prof_combo = win.Find('profile_select')
    prof_combo.Clear()
    all_profs = load_profiles()
    active = settings.get('active_profile', 'Default (Quarter 7777/9999)')
    names = list(all_profs.keys())
    active_idx = 0
    for i, name in enumerate(names):
        prof_combo.AddItem(name)
        if name == active:
            active_idx = i
    prof_combo.CurrentIndex = active_idx

refresh_profiles_list()

def apply_selected_profile(ev=None):
    if FIXTURE: return
    prof_combo = win.Find('profile_select')
    selected_name = prof_combo.CurrentText
    all_profs = load_profiles()
    prof = all_profs.get(selected_name)
    if not prof:
        win.Find('status').Text = f"Profile '{selected_name}' not found."
        return
    win.Find('b24').Text = str(prof.get('b24', 7777))
    win.Find('b60').Text = str(prof.get('b60', 9999))
    sz = str(prof.get('size', 'Quarter')).lower()
    if 'half' in sz:
        win.Find('size').CurrentIndex = 1
    elif 'full' in sz:
        win.Find('size').CurrentIndex = 2
    else:
        win.Find('size').CurrentIndex = 0
    win.Find('burn_enabled').Checked = bool(prof.get('burn_enabled', True))
    win.Find('burnname').Checked = bool(prof.get('burnname', True))
    win.Find('burntc').Checked = bool(prof.get('burntc', True))
    win.Find('verify_full_hash').Checked = bool(prof.get('verify_full_hash', False))
    settings['active_profile'] = selected_name
    save_settings({'active_profile': selected_name})
    win.Find('status').Text = f"Applied profile: {selected_name}"

def save_current_profile(ev=None):
    if FIXTURE: return
    name_field = win.Find('profile_name')
    name = name_field.Text.strip()
    if not name:
        win.Find('status').Text = "Enter a profile name to save."
        return
    try:
        b24 = validate_bitrate(win.Find('b24').Text, '24p')
        b60 = validate_bitrate(win.Find('b60').Text, '60p')
        _, canonical_size = validate_scale(win.Find('size').CurrentText)
        prof_data = {
            'b24': b24,
            'b60': b60,
            'size': canonical_size,
            'burn_enabled': bool(win.Find('burn_enabled').Checked),
            'burnname': bool(win.Find('burnname').Checked),
            'burntc': bool(win.Find('burntc').Checked),
            'verify_full_hash': bool(win.Find('verify_full_hash').Checked),
        }
        save_profile(name, prof_data)
        settings['active_profile'] = name
        save_settings({'active_profile': name})
        refresh_profiles_list()
        name_field.Text = ""
        win.Find('status').Text = f"Saved user profile: '{name}'"
    except Exception as exc:
        win.Find('status').Text = f"Failed to save profile: {exc}"

def reset_to_defaults(ev=None):
    if FIXTURE: return
    d = reset_settings()
    win.Find('b24').Text = str(d['b24'])
    win.Find('b60').Text = str(d['b60'])
    win.Find('size').CurrentIndex = 0
    win.Find('burn_enabled').Checked = d['burn_enabled']
    win.Find('burnname').Checked = d['burnname']
    win.Find('burntc').Checked = d['burntc']
    win.Find('verify_full_hash').Checked = d.get('verify_full_hash', False)
    win.Find('output').Text = d['output']
    refresh_profiles_list()
    win.Find('status').Text = "Reset all settings to factory defaults."

def refresh_presets(ev=None):
    combo = win.Find('native_preset')
    old = combo.CurrentText
    try:
        names = preset_names(resolve.GetBurnInPresetList())
    except Exception:
        names = []
    combo.Clear()
    combo.AddItem('Built-in filename / timecode')
    combo.AddItem('Same as project (unsupported)')
    for name in names:
        combo.AddItem('Resolve: ' + name)
    choices = ['Built-in filename / timecode', 'Same as project (unsupported)'] + ['Resolve: ' + n for n in names]
    combo.CurrentIndex = choices.index(old) if old in choices else 0
    if old.startswith('Resolve: ') and old not in choices:
        # Never silently replace a selected preset when it disappears.
        combo.AddItem(old + ' (unavailable)')
        combo.CurrentIndex = len(choices)


def render_queue():
    rows = (state.get('snapshot') or {}).get('clips', [])
    tree = win.Find('clips')
    state['refreshing'] = True
    tree.Clear()
    for row in rows:
        item = tree.NewItem()
        props = row.get('source_properties') or {}
        mapping = row.get('audio_mapping') or {}
        detail = ' · '.join(str(x) for x in (props.get('Resolution'), props.get('FPS'), str(mapping.get('embedded_audio_channels', '?')) + ' ch') if x)
        item.Text[0] = (row.get('name') or 'Unnamed') + '\n' + detail
        item.ToolTip[0] = (row.get('name') or '') + '\n' + row.get('path', '') + '\n' + detail
        item.CheckState[0] = 'Checked' if row['clip_id'] in state['included'] else 'Unchecked'
        tree.AddTopLevelItem(item)
    state['refreshing'] = False
    busy = bool(state.get('worker') and state['worker'].poll() is None)
    win.Find('generate').Enabled = bool(state['included'] and not busy and not FIXTURE)
    win.Find('generate').Text = f"Generate {len(state['included'])} File(s)"


def inspect_clip(ev=None):
    if state['refreshing']:
        return
    rows = (state.get('snapshot') or {}).get('clips', [])
    tree = win.Find('clips')
    try:
        item = (ev or {}).get('item') or (ev or {}).get('Item') or tree.CurrentItem()
        if item is not None:
            index = tree.IndexOfTopLevelItem(item)
            if index >= 0: state['inspected'] = index
    except Exception:
        pass
    idx = state['inspected']
    if not (0 <= idx < len(rows)):
        win.Find('preview').Icon = ui.Icon({'File': ''})
        win.Find('preview_caption').Text = 'First frame • no clip selected'
        win.Find('preview').Text = 'Select clips in the Media Pool, then Refresh.'
        return
    row = rows[idx]
    props = row.get('source_properties') or {}
    dims = output_dimensions(props.get('Resolution'), win.Find('size').CurrentIndex)
    desc = f"{dims} • {props.get('FPS') or 'FPS unavailable'} fps • source TC {props.get('Start TC') or 'unavailable'}"
    win.Find('preview_header').Text = 'OUTPUT PREVIEW • ' + dims
    win.Find('preview_header').ToolTip = desc
    win.Find('output_summary').Text = desc + '\nMOV H.264 All-I • PCM 16 / 48 kHz'
    caption = 'First frame • ' + (row.get('name') or '')
    win.Find('preview_caption').Text = caption if len(caption) <= 34 else caption[:31] + '…'
    win.Find('preview_caption').ToolTip = caption
    parsed = parse_slot_routing(row)
    for n in range(1, 9):
        slot = next((x for x in parsed['slots'] if x['slot'] == n), None)
        label = win.Find('ch' + str(n))
        text = slot['desc'] if slot else ('Not present' if parsed['original_channels'] else 'Mapping unavailable')
        label.Text = f"CH {n}\n" + (text if len(text) <= 24 else text[:21] + '…')
        label.ToolTip = text
    state['routing_detail'] = format_routing_preview([row])
    key = (row.get('path'), row.get('name'), props.get('Start TC'), props.get('FPS'), bool(win.Find('burn_enabled').Checked), bool(win.Find('burnname').Checked), bool(win.Find('burntc').Checked), win.Find('native_preset').CurrentText, props.get('Resolution'), win.Find('size').CurrentIndex)
    if key != state.get('preview_key'):
        state['preview_key'] = key
        win.Find('preview').Icon = ui.Icon({'File': ''})
        win.Find('preview').Text = 'Extracting first frame…'
        state['preview_worker'].request(key)


def queue_changed(ev=None):
    if state['refreshing']: return
    tree = win.Find('clips')
    if state.get('worker') and state['worker'].poll() is None:
        state['refreshing'] = True
        for n, row in enumerate((state.get('snapshot') or {}).get('clips', [])):
            tree.TopLevelItem(n).CheckState[0] = 'Checked' if row['clip_id'] in state['included'] else 'Unchecked'
        state['refreshing'] = False
        return
    rows = (state.get('snapshot') or {}).get('clips', [])
    for n, row in enumerate(rows):
        if tree.TopLevelItem(n).CheckState[0] == 'Checked': state['included'].add(row['clip_id'])
        else: state['included'].discard(row['clip_id'])
    win.Find('generate').Text = f"Generate {len(state['included'])} File(s)"
    win.Find('generate').Enabled = bool(state['included'] and not FIXTURE)


def snapshot(ev=None):
    try:
        if FIXTURE:
            source = str(FIXTURE_DIR / 'identity8.mov')
            data = {'project_id': 'fixture-only', 'project_name': 'FIXTURE — GENERATION DISABLED', 'clips': [
                {'clip_id': str(i), 'name': name, 'path': source, 'existing_proxy': '',
                 'source_properties': {'Resolution': '4096 x 2160', 'FPS': '23.976', 'Start TC': '20:16:37:19'},
                 'audio_mapping': {'embedded_audio_channels': 8, 'track_mapping': {}, 'linked_audio': {}}, 'selected_timeline_contexts': []}
                for i, name in enumerate(['MOBAY SCULPTURE — exceptionally long filename 测试 Ω 0161.MXF', 'Interview — long filename with missing external audio 0162.MXF', 'Camera channels 3–8 and another long filename 0163.MXF'])]}
        else: data = resolve_snapshot(resolve)
        state['snapshot'] = data
        rows = data.get('clips', [])
        state['included'] = {row['clip_id'] for row in rows}
        state['inspected'] = 0
        state['preview_key'] = None
        win.Find('project').Text = f"Project: {data.get('project_name', 'Untitled')} • {len(rows)} selected"
        render_queue()
        inspect_clip()
    except Exception as exc:
        state['refreshing'] = False
        win.Find('status').Text = f"Snapshot error: {exc}"


def show_details(ev=None):
    detail = disp.AddWindow({'ID': 'ProxymityRoutingDetails', 'WindowTitle': 'Audio routing details', 'Geometry': [80, 80, 620, 400]}, ui.VGroup([ui.TextEdit({'ID': 'detail_text', 'ReadOnly': True, 'Text': state.get('routing_detail', 'No clip selected.')})]))
    detail.On.ProxymityRoutingDetails.Close = lambda ev: detail.Hide()
    detail.Show()
    state['detail_window'] = detail


def refresh_recent():
    state['recent'] = [] if FIXTURE else load_recent_jobs()
    combo = win.Find('recent'); combo.Clear(); combo.AddItem('Browse saved run…')
    for job in state['recent']:
        combo.AddItem(job.get('folder_name', 'Run') + ' • ' + recent_state(Path(job['run_dir'])))
    combo.CurrentIndex = 0
    update_recent_actions()


def update_recent_actions(ev=None):
    selected = selected_run()
    busy = bool(state.get('worker') and state['worker'].poll() is None)
    classification = recent_state(selected) if selected else None
    win.Find('resume').Enabled = bool(not busy and not FIXTURE and (selected is None or classification == 'interrupted'))
    win.Find('retry').Enabled = bool(not busy and not FIXTURE and (selected is None or classification == 'failed'))

def selected_run():
    idx = win.Find('recent').CurrentIndex - 1
    return Path(state['recent'][idx]['run_dir']) if 0 <= idx < len(state['recent']) else None


refresh_presets()
refresh_recent()

def edit_native_preset(ev=None):
    if FIXTURE: return
    # This is only invoked by an explicit user click; it neither selects nor edits a preset.
    def launch():
        if osdeps.IS_WINDOWS:
            state['edit_result'] = 'Use Resolve Workspace > Data Burn-In.'   # no menu click from a script on Windows
            return
        try:
            result = subprocess.run(['osascript', '-e', 'tell application \"System Events\" to tell process \"DaVinci Resolve\" to click menu item \"Data Burn-In\" of menu \"Workspace\" of menu bar 1'], capture_output=True, text=True, timeout=8)
            state['edit_result'] = 'Resolve Data Burn-In opened.' if result.returncode == 0 else 'Could not open Data Burn-In; use Resolve Workspace > Data Burn-In. ' + result.stderr.strip()[:180]
        except Exception as exc: state['edit_result'] = 'Could not open Data Burn-In: ' + str(exc)
    threading.Thread(target=launch, daemon=True).start()

def choose_output(ev=None):
    path = choose_folder('Choose folder for Proxymity output')
    if path:
        win.Find('output').Text = path.rstrip('/')

def open_output(ev=None):
    open_path(win.Find('output').Text.strip())

def open_report(ev=None):
    open_path(state.get('report'))

def open_log(ev=None):
    open_path(state.get('log'))

def generate(ev=None):
    if FIXTURE:
        win.Find('status').Text = 'Fixture mode: generation disabled.'
        return
    if state.get('worker') and state['worker'].poll() is None:
        win.Find('status').Text = "A worker process is already running."
        return

    try:
        if win.Find('burn_enabled').Checked:
            validate_burn_choice(win.Find('native_preset').CurrentText)
        snap = filter_snapshot(state.get('snapshot'), resolve_snapshot(resolve), state['included'])
        out_dir = win.Find('output').Text.strip()
        prof_combo = win.Find('profile_select')
        active_prof = prof_combo.CurrentText

        req = prepare_generation_request(
            snapshot=snap,
            output_dir_str=out_dir,
            b24_val=win.Find('b24').Text,
            b60_val=win.Find('b60').Text,
            size_val=win.Find('size').CurrentText,
            burn_enabled=bool(win.Find('burn_enabled').Checked),
            burnname=bool(win.Find('burnname').Checked),
            burntc=bool(win.Find('burntc').Checked),
            active_profile=active_prof,
            verify_full_hash=bool(win.Find('verify_full_hash').Checked),
        )

        state.update({
            'run_dir': req['run_dir'],
            'report': req['report_path'],
            'progress': req['progress_path'],
            'cancel': req['cancel_path'],
            'log': req['log_path'],
            'started_at': time.monotonic(),
        })

        cmd = [
            get_runner_python(),
            '-m',
            'proxymity.production_worker',
            str(req['request_path']),
        ]
        log_file = req['log_path'].open('w', encoding='utf-8')
        state['worker'] = subprocess.Popen(
            cmd,
            cwd=str(ROOT),
            env={**os.environ},
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )

        win.Find('generate').Enabled = False
        win.Find('cancel').Enabled = True
        win.Find('status').Text = f"Started generation for {len(snap['clips'])} clip(s). Resolve UI remains fully responsive."
    except Exception as exc:
        win.Find('status').Text = f"Generate blocked: {exc}"

def resume_job(ev=None):
    if state.get('worker') and state['worker'].poll() is None:
        win.Find('status').Text = "A worker process is already active. Cancel or wait before resuming."
        return

    if FIXTURE: return
    selected = selected_run()
    chosen_folder = str(selected) if selected else choose_folder('Choose run folder to resume')
    if selected and recent_state(selected) != 'interrupted':
        win.Find('status').Text = 'Resume is available for interrupted runs.'; return

    if not chosen_folder:
        return

    try:
        snap = resolve_snapshot(resolve)
        state['snapshot'] = snap
        req = prepare_resume_request(chosen_folder, snap)

        state.update({
            'run_dir': req['run_dir'],
            'report': req['report_path'],
            'progress': req['progress_path'],
            'cancel': req['cancel_path'],
            'log': req['log_path'],
            'started_at': time.monotonic(),
        })

        cmd = [
            get_runner_python(),
            '-m',
            'proxymity.production_worker',
            str(req['control_path']),
        ]
        log_file = req['log_path'].open('w', encoding='utf-8')
        state['worker'] = subprocess.Popen(
            cmd,
            cwd=str(ROOT),
            env={**os.environ},
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )

        win.Find('generate').Enabled = False
        win.Find('cancel').Enabled = True
        win.Find('status').Text = f"Resumed saved run from {req['run_dir'].name}. Preserving existing partials."
    except Exception as exc:
        win.Find('status').Text = f"Resume blocked: {exc}"

def retry_failed(ev=None):
    if state.get('worker') and state['worker'].poll() is None:
        win.Find('status').Text = "A worker process is already active."
        return

    if FIXTURE: return
    folder = selected_run()
    if folder and recent_state(folder) != 'failed':
        win.Find('status').Text = 'Retry is available for failed runs.'; return
    if not folder:
        chosen = choose_folder('Choose run folder to retry')
        if not chosen: return
        folder = Path(chosen)

    try:
        snap = resolve_snapshot(resolve)
        state['snapshot'] = snap
        req = prepare_retry_request(folder, snap)

        state.update({
            'run_dir': req['run_dir'],
            'report': req['report_path'],
            'progress': req['progress_path'],
            'cancel': req['cancel_path'],
            'log': req['log_path'],
            'started_at': time.monotonic(),
        })

        cmd = [
            get_runner_python(),
            '-m',
            'proxymity.production_worker',
            str(req['control_path']),
        ]
        log_file = req['log_path'].open('w', encoding='utf-8')
        state['worker'] = subprocess.Popen(
            cmd,
            cwd=str(ROOT),
            env={**os.environ},
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )

        win.Find('generate').Enabled = False
        win.Find('cancel').Enabled = True
        win.Find('status').Text = f"Retrying {len(req['specs'])} failed/pending clip(s) from {folder.name}."
    except Exception as exc:
        win.Find('status').Text = f"Retry blocked: {exc}"

def cancel_job(ev=None):
    worker = state.get('worker')
    if worker and worker.poll() is None:
        cancel_p = state.get('cancel')
        if cancel_p:
            try:
                cancel_p.write_text('cancel requested\n', encoding='utf-8')
            except Exception:
                pass
        win.Find('status').Text = "Cancellation requested. Waiting for worker to stop cleanly..."

def tick(ev=None):
    worker = state.get('worker')
    busy = bool(worker and worker.poll() is None)
    if state.get('lock_busy') != busy:
      for name in ('refresh', 'profile_select', 'apply_profile', 'save_profile', 'profile_name', 'reset_defaults', 'size', 'b24', 'b60', 'native_preset', 'refresh_presets', 'edit_preset', 'restore_fields', 'burn_enabled', 'burnname', 'burntc', 'output', 'browse', 'verify_full_hash', 'resume', 'retry'):
        win.Find(name).Enabled = not busy and not (FIXTURE and name in ('save_profile', 'reset_defaults', 'apply_profile', 'edit_preset', 'resume', 'retry'))
      state['lock_busy'] = busy
      update_recent_actions()
    edit_result = state.pop('edit_result', None)
    if edit_result: win.Find('status').Text = edit_result
    result = state['preview_worker'].poll()
    if result and result[0] == state.get('preview_key'):
        if result[1]:
            try:
                from PIL import Image
                with Image.open(result[1]) as im: state['preview_aspect'] = im.size
                win.Find('preview').Icon = ui.Icon({'File': str(result[1])})
                resize_window()
                win.Find('preview').Text = ''
                if result[2]: win.Find('preview_caption').Text += ' • ' + result[2]
                elif win.Find('burn_enabled').Checked and win.Find('native_preset').CurrentText != 'Built-in filename / timecode': win.Find('preview_caption').Text += ' • native preset not rendered'
            except Exception as exc: win.Find('preview').Text = 'Preview display unavailable: ' + str(exc)
        else: win.Find('preview').Text = 'Preview unavailable: ' + result[2]
    if not worker:
        return

    progress_p = state.get('progress')
    prog_info = parse_progress(progress_p, state.get('started_at'))
    win.Find('percent').Text = prog_info['percent_text']
    elapsed = int(time.monotonic() - state['started_at']) if state.get('started_at') else 0
    win.Find('eta').Text = f'Elapsed {elapsed // 60:02d}:{elapsed % 60:02d} ' + prog_info['eta_text']
    if prog_info['status_line']:
        win.Find('status').Text = prog_info['status_line']

    if worker.poll() is not None:
        rc = worker.returncode
        report_p = state.get('report')
        passed = False
        if report_p and report_p.is_file():
            try:
                rep_data = json.loads(report_p.read_text(encoding='utf-8'))
                passed = rep_data.get('status') == 'PASS'
            except Exception:
                pass

        win.Find('generate').Enabled = bool(state['included'])
        win.Find('cancel').Enabled = False

        if passed:
            win.Find('status').Text = f"Generation complete (Passed QA). Review files ready. (Code: {rc})"
            win.Find('notice').Text = "Automatic proxy linking is disabled pending compatibility verification."
        elif rc == 0:
            win.Find('status').Text = "Worker finished with code 0. See QA report for details."
        else:
            win.Find('status').Text = f"Worker finished with code {rc}. Click 'Open Log' or 'Retry Failed'."

        state['worker'] = None
        render_queue()
        refresh_recent()
        if state.get('close_when_stopped'):
            state['closed'] = True

def restore_fields(ev=None):
    win.Find('burnname').Checked = True
    win.Find('burntc').Checked = True

win.On.restore_fields.Clicked = restore_fields
win.On.refresh.Clicked = snapshot
win.On.refresh_presets.Clicked = refresh_presets
win.On.clips.CurrentItemChanged = inspect_clip
win.On.clips.ItemChanged = queue_changed
win.On.details.Clicked = show_details
win.On.edit_preset.Clicked = edit_native_preset
win.On.recent.CurrentIndexChanged = update_recent_actions
win.On.burn_enabled.Toggled = inspect_clip
win.On.burnname.Toggled = inspect_clip
win.On.burntc.Toggled = inspect_clip
win.On.native_preset.CurrentIndexChanged = inspect_clip
win.On.size.CurrentIndexChanged = inspect_clip
win.On.browse.Clicked = choose_output
win.On.openout.Clicked = open_output
win.On.apply_profile.Clicked = apply_selected_profile
win.On.save_profile.Clicked = save_current_profile
win.On.reset_defaults.Clicked = reset_to_defaults
win.On.generate.Clicked = generate
win.On.cancel.Clicked = cancel_job
win.On.resume.Clicked = resume_job
win.On.retry.Clicked = retry_failed
win.On.openreport.Clicked = open_report
win.On.openlog.Clicked = open_log

def timer_event():
    global SMOKE_TICKS
    tick()
    if state.get('fit_due') and time.monotonic() >= state['fit_due']:
        state['fit_due'] = None
        fit_preview()
    if SMOKE:
        SMOKE_TICKS += 1
        if SMOKE_TICKS >= 20:
            target = Path(SMOKE_REPORT)
            target.parent.mkdir(parents=True, exist_ok=True)
            snap = state.get('snapshot') or {}
            preview_widget_before_check = win.Find('preview').Text
            fixture_check = None
            if FIXTURE and win.Find('clips').TopLevelItemCount() == 3:
                item = win.Find('clips').TopLevelItem(1)
                item.CheckState[0] = 'Unchecked'; queue_changed()
                fixture_check = {'unchecked_excluded': '1' not in state['included']}
                inspect_clip({'item': item})
                fixture_check['inspection_separate'] = state['inspected'] == 1 and '0' in state['included']
                item.CheckState[0] = 'Checked'; queue_changed()
                fixture_check['restored'] = len(state['included']) == 3
            target.write_text(
                json.dumps({
                    'status': 'constructed',
                    'project_id': snap.get('project_id'),
                    'project_name': snap.get('project_name'),
                    'selected_clip_count': len(snap.get('clips', [])),
                    'window': WINDOW_ID,
                    'fixture': FIXTURE,
                    'fixture_generate_enabled': bool(win.Find('generate').Enabled),
                    'included_count': len(state['included']),
                    'native_preset': win.Find('native_preset').CurrentText,
                    'geometry_note': 'Hidden widgets may report default geometry before native layout; not proof of visible fit.',
                    'gate_passes': gate_passes()[0],
                    'gate_reason': gate_passes()[1],
                    'fixture_tree_check': fixture_check, 'tree_rows': win.Find('clips').TopLevelItemCount(), 'preview_widget_text_before_queue_check': preview_widget_before_check, 'preview_result': state['preview_worker'].last_result, 'geometry': {key: win.Find(key).Geometry for key in ('clips', 'generate', 'preview', 'profile_select', 'native_preset', 'output', 'cancel', 'status')},
                }, indent=2) + '\n',
                encoding='utf-8'
            )
            state['closed'] = True

def close_window(ev=None):
    worker = state.get('worker')
    if worker and worker.poll() is None:
        win.Find('status').Text = "Cancelling active run before exit to prevent orphan processes..."
        safe_cancel_worker(worker, state.get('cancel'), timeout=0.0)
        state['close_when_stopped'] = True
    else:
        state['closed'] = True

def resize_window(ev=None):
    # Child geometry is not final during the native resize event.
    state['fit_due'] = time.monotonic() + 0.15

def fit_preview():
    try:
        rect = win.Find('preview').Geometry
        width, height = max(1, int(rect[3]) - 12), max(1, int(rect[4]) - 12)
        iw, ih = state.get('preview_aspect', (440, 248))
        scale = min(width / iw, height / ih)
        size = [max(1, int(iw * scale)), max(1, int(ih * scale))]
        if state.get('fitted_icon_size') != size:
            state['fitted_icon_size'] = size
            win.Find('preview').IconSize = size
    except Exception:
        pass

win.On.Proxymity.Resize = resize_window
win.On.Proxymity.Close = close_window

if not SMOKE:
    snapshot()
    win.Show()
    while not state['closed']:
        try:
            disp.StepLoop(wait=False)
        except KeyError:
            pass
        timer_event()
        time.sleep(0.03)
    win.Hide()
else:
    # Headless smoke mode: construct and verify without opening visible window
    snapshot()
    while not state['closed']:
        try:
            disp.StepLoop(wait=False)
        except KeyError:
            pass
        timer_event()
        time.sleep(0.03)

state['preview_worker'].close()
