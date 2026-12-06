"""Link a finished proxy to its clip in Resolve (MediaPoolItem.LinkProxyMedia). Opt-in, one clip at a time.

Rules (each one is tested with a stand-in for Resolve):
 * only the project the run was made in; if another project is open nothing is touched;
 * never while Resolve is rendering (the caller tries again later);
 * never overwrites: a clip that already has a proxy linked is left alone;
 * read back after linking: the link must show the proxy we named and the clip's audio mapping must be unchanged, otherwise the link is undone;
 * a Resolve that does not answer within the time limit is "busy", not an error: try again later.
Reasons are short fixed sentences; no path leaves this module.
"""
from __future__ import annotations

import os
import threading

from proxymity import resolve_decode

TIMEOUT_S = 25.0


def _same(a: str, b: str) -> bool:
    try:
        return os.path.realpath(a) == os.path.realpath(b)
    except OSError:
        return a == b


def _link(source_path: str, proxy_path: str, project_id: str | None) -> dict:
    try:
        app = resolve_decode._resolve()
        proj = app.GetProjectManager().GetCurrentProject()
    except resolve_decode.DecodeError:
        return {'status': 'retry', 'reason': 'Resolve is not reachable'}
    if not proj:
        return {'status': 'retry', 'reason': 'no project is open in Resolve'}
    if project_id and str(proj.GetUniqueId()) != str(project_id):
        return {'status': 'skipped', 'reason': 'a different project is open in Resolve'}
    if proj.IsRenderingInProgress():
        return {'status': 'retry', 'reason': 'Resolve is rendering'}
    try:
        items = resolve_decode.find_items(source_path)
    except resolve_decode.DecodeError as exc:
        return {'status': 'retry', 'reason': str(exc)}
    if not items:
        return {'status': 'failed', 'reason': 'the clip is not in the Media Pool of the open project'}
    return _combine([_link_item(item, proxy_path) for item in items])


def _combine(results: list) -> dict:
    """One answer for the several Media Pool items that share a file: a problem anywhere is reported (retry first, then failed); otherwise linked."""
    if len(results) == 1:
        return results[0]
    n = len(results)
    for st in ('retry', 'failed'):
        for r in results:
            if r['status'] == st:
                return {'status': st, 'reason': f"{r['reason']} ({n} Media Pool items share this file)"}
    if any(r['status'] == 'linked' for r in results):
        return {'status': 'linked', 'reason': f'linked in Resolve ({n} Media Pool items share this file)'}
    return results[0]


def _link_item(item, proxy_path: str) -> dict:
    current = item.GetClipProperty('Proxy Media Path') or ''
    if current:
        return {'status': 'linked' if _same(current, proxy_path) else 'already',
                'reason': 'Resolve already has this proxy linked' if _same(current, proxy_path) else 'Resolve already has a different proxy linked; left alone'}
    before = item.GetAudioMapping()
    if not item.LinkProxyMedia(str(proxy_path)):
        return {'status': 'failed', 'reason': 'Resolve refused the link'}
    after = item.GetClipProperty('Proxy Media Path') or ''
    if not _same(after, proxy_path):
        item.UnlinkProxyMedia()
        return {'status': 'failed', 'reason': 'the link did not show in Resolve; undone'}
    if item.GetAudioMapping() != before:
        item.UnlinkProxyMedia()
        return {'status': 'failed', 'reason': 'the clip audio mapping changed; link undone'}
    return {'status': 'linked', 'reason': 'linked in Resolve'}


def link_proxy(source_path: str, proxy_path: str, project_id: str | None, timeout: float = TIMEOUT_S) -> dict:
    """Never raises and never blocks longer than `timeout`. status: linked | already | skipped | failed | retry."""
    box: dict = {}

    def work():
        try:
            box['r'] = _link(source_path, proxy_path, project_id)
        except Exception:
            box['r'] = {'status': 'failed', 'reason': 'Resolve did not answer as expected'}
    t = threading.Thread(target=work, daemon=True, name='proxy-link')
    t.start()
    t.join(timeout)
    if t.is_alive():
        return {'status': 'retry', 'reason': 'Resolve is busy'}
    return box.get('r') or {'status': 'failed', 'reason': 'Resolve did not answer'}
