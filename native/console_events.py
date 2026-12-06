"""In-memory console event ring for the live drawer (sequence poll from the page)."""
from __future__ import annotations

import json
import threading
import time
from typing import Callable

import console_text

MAX_EVENTS = 2000
LEVELS = frozenset({'debug', 'info', 'success', 'warn', 'error'})
CATEGORIES = frozenset({'user', 'job', 'worker', 'encoder', 'backend', 'resolve', 'page', 'qa'})
_FIELD_NEEDLES = ('report_path', 'log_path', 'run_dir', 'grant', 'token')


def _clip(s: str | None, n: int) -> str | None:
    if s is None:
        return None
    s = str(s)
    return s if len(s) <= n else s[: n - 1] + '…'


class ConsoleRing:
  def __init__(self, scrub_home: str | None = None, *, home: str | None = None):
    scrub_home = scrub_home if scrub_home is not None else home
    self._lock = threading.RLock()
    self._seq = 0
    self._events: list[dict] = []
    self._scrub_home = scrub_home

  def append(
      self,
      level: str,
      category: str,
      message: str,
      *,
      where: str = '',
      detail: str | None = None,
      scrub: Callable[[str], str] | None = None,
  ) -> int:
    level = level if level in LEVELS else 'info'
    category = category if category in CATEGORIES else 'backend'
    scrub_fn = scrub or (lambda t: console_text.scrub(t, home=self._scrub_home))
    msg = _clip(scrub_fn(str(message)), 600) or ''
    det = _clip(scrub_fn(str(detail)), 2000) if detail else None
    low = (msg + (det or '')).lower()
    if any(n in low for n in _FIELD_NEEDLES):
      msg = scrub_fn(msg)
      if det:
        det = scrub_fn(det)
    where = _clip(where, 160) or ''
    with self._lock:
      self._seq += 1
      ev = {
          'seq': self._seq,
          'ts': time.strftime('%Y-%m-%dT%H:%M:%S'),
          'level': level,
          'category': category,
          'where': where,
          'message': msg,
          'detail': det,
      }
      self._events.append(ev)
      if len(self._events) > MAX_EVENTS:
        self._events = self._events[-MAX_EVENTS:]
      return self._seq

  def since(self, since_seq: int, *, levels: set[str] | None = None, categories: set[str] | None = None, limit: int = 200):
    with self._lock:
      latest = self._seq
      rows = [e for e in self._events if e['seq'] > since_seq and (not levels or e['level'] in levels) and (not categories or e['category'] in categories)]
      cap = min(max(int(limit), 0), 200)
      selected, used = [], 2
      for event in reversed(rows[-cap:] if cap else []):
        size = len(json.dumps(event, ensure_ascii=True).encode('ascii')) + 1
        if used + size > 512 * 1024:
          break
        selected.append(event)
        used += size
      selected.reverse()
      truncated = bool((self._events and since_seq > 0 and self._events[0]['seq'] > since_seq + 1) or len(selected) < len(rows))
      return selected, latest, truncated

  def export_text(self, since_seq: int = 0) -> str:
    with self._lock:
      rows = [e for e in self._events if e['seq'] > since_seq]
    return '\n'.join(console_text.format_event_line(e) for e in rows)