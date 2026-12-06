"""Spoken messages: the end-of-run announcement and the list the user can edit. Kept in one small file (voice-alerts.json) beside the settings.

 * on        speak at all (default on; SPEAK=0 in the environment always wins)
 * mode      'random' = one of the ticked messages each time, 'single' = always the message at index `single`
 * messages  what to say when a run passes; {count} becomes the number of proxies made, {proxies} "3 proxies" (or "1 proxy")
 * fail_message / cancel message: always clear about what happened, never part of the random list
Text is never put into a shell command line: it is handed to the shell as an argument.
"""
from __future__ import annotations

import json
import os
import random
import re
import subprocess
import threading

from . import osdeps
from pathlib import Path

DEFAULT_MESSAGES = [
    "Your proxies are ready.",
    "All done. {proxies} made, and every one passed its checks.",
    "Proxies finished and checked. Ready to edit.",
    "That's the batch. Everything passed.",
    "Proxymity here. The proxies are finished.",
    "Dailies are done. Go cut something great.",
    "Finished. Every proxy passed.",
    "The kettle can wait. Your proxies are done.",
]
DEFAULT_FAIL = "Proxymity finished, but something failed. Please have a look."
CANCELLED = "The proxy run was cancelled."
MAX_TEXT = 140
MAX_MESSAGES = 40
_CTRL = re.compile(r'[\x00-\x1f\x7f]')


def clean_text(value) -> str:
    return _CTRL.sub(' ', str(value)).strip()[:MAX_TEXT]


def defaults() -> dict:
    return {'on': True, 'mode': 'random', 'single': 0, 'messages': [{'text': t, 'on': True} for t in DEFAULT_MESSAGES], 'fail_message': DEFAULT_FAIL}


def normalise(raw) -> dict:
    """Whatever is on disk, made safe: unknown or damaged parts fall back to the defaults. Never raises."""
    cfg = defaults()
    if not isinstance(raw, dict):
        return cfg
    cfg['on'] = bool(raw.get('on', True))
    if raw.get('mode') in ('random', 'single'):
        cfg['mode'] = raw['mode']
    msgs = raw.get('messages')
    if isinstance(msgs, list):
        out = []
        for m in msgs[:MAX_MESSAGES]:
            if isinstance(m, dict) and clean_text(m.get('text', '')):
                out.append({'text': clean_text(m['text']), 'on': bool(m.get('on', True))})
        if out:
            cfg['messages'] = out
    single = raw.get('single')
    cfg['single'] = single if isinstance(single, int) and not isinstance(single, bool) and 0 <= single < len(cfg['messages']) else 0
    fm = clean_text(raw.get('fail_message', ''))
    if fm:
        cfg['fail_message'] = fm
    return cfg


def load(path) -> dict:
    try:
        return normalise(json.loads(Path(path).read_text(encoding='utf-8')))
    except (OSError, ValueError, TypeError):
        return defaults()


def validate_config(p: dict, current: dict) -> dict:
    """The page's edit of the list, checked strictly (raises ValueError with a short reason); `on` is not changed here."""
    if set(p) != {'mode', 'single', 'messages', 'fail_message'}:
        raise ValueError('A voice list carries mode, single, messages and fail_message')
    if p['mode'] not in ('random', 'single'):
        raise ValueError('mode must be random or single')
    if type(p['messages']) is not list or not 1 <= len(p['messages']) <= MAX_MESSAGES:
        raise ValueError(f'Between 1 and {MAX_MESSAGES} messages')
    msgs = []
    for m in p['messages']:
        if type(m) is not dict or set(m) != {'text', 'on'} or type(m['text']) is not str or type(m['on']) is not bool:
            raise ValueError('Each message is text and on/off')
        text = clean_text(m['text'])
        if not text:
            raise ValueError('A message cannot be empty')
        if len(m['text'].strip()) > MAX_TEXT:
            raise ValueError(f'A message is at most {MAX_TEXT} characters')
        msgs.append({'text': text, 'on': m['on']})
    if not any(m['on'] for m in msgs):
        raise ValueError('Tick at least one message')
    if type(p['single']) is not int or isinstance(p['single'], bool) or not 0 <= p['single'] < len(msgs):
        raise ValueError('single must point at a message')
    fail = clean_text(p['fail_message'])
    if not fail:
        raise ValueError('The failure message cannot be empty')
    return {'on': current['on'], 'mode': p['mode'], 'single': p['single'], 'messages': msgs, 'fail_message': fail}


def pick(cfg: dict, status: str, count: int, rng=None) -> str:
    """What to say when a run ends. status: PASS | FAIL | CANCELLED."""
    cfg = normalise(cfg)
    if status == 'CANCELLED':
        return CANCELLED
    if status != 'PASS':
        return cfg['fail_message']
    if cfg['mode'] == 'single':
        text = cfg['messages'][cfg['single']]['text']
    else:
        ticked = [m['text'] for m in cfg['messages'] if m['on']] or [m['text'] for m in cfg['messages']]
        text = (rng or random).choice(ticked)
    return text.replace('{proxies}', f"{count} proxy" if count == 1 else f"{count} proxies").replace('{count}', str(count))


def speak(text: str) -> None:
    """In the user's own voice (announce), else plain say. The text is an argument, never part of the command line. SPEAK=0 keeps it silent
    (automated tests). Never raises."""
    if os.environ.get('SPEAK') == '0':
        return
    try:
        argv, extra = osdeps.speak_command(clean_text(text))   # macOS: announce, else say; Windows: PowerShell System.Speech
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **extra)
        threading.Thread(target=proc.wait, daemon=True, name='voice-reaper').start()   # a finished speaker is reaped, not left as a zombie in a long-running backend
    except Exception:
        pass
