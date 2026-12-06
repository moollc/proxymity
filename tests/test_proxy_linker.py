"""Linking a finished proxy in Resolve: every safeguard, with a stand-in for Resolve (no real Resolve is touched)."""
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

NATIVE = Path(__file__).resolve().parents[1] / 'native'
sys.path.insert(0, str(NATIVE))
sys.path.insert(0, str(NATIVE.parent))
import proxy_linker as pl
from proxymity import resolve_decode


class Item:
    def __init__(self, proxy='', mapping='M1', accept=True, shown=True, mapping_after=None):
        self.proxy, self.mapping, self.accept, self.shown, self.mapping_after = proxy, mapping, accept, shown, mapping_after
        self.linked, self.unlinked = [], 0

    def GetClipProperty(self, k):
        return self.proxy if k == 'Proxy Media Path' else ''

    def GetAudioMapping(self):
        return self.mapping

    def LinkProxyMedia(self, path):
        self.linked.append(path)
        if not self.accept:
            return False
        self.proxy = path if self.shown else ''
        if self.mapping_after is not None:
            self.mapping = self.mapping_after
        return True

    def UnlinkProxyMedia(self):
        self.unlinked += 1
        self.proxy = ''
        return True


class Proj:
    def __init__(self, uid='P1', rendering=False):
        self.uid, self.rendering = uid, rendering

    def GetUniqueId(self):
        return self.uid

    def IsRenderingInProgress(self):
        return self.rendering


class App:
    def __init__(self, proj):
        self.proj = proj

    def GetProjectManager(self):
        return self

    def GetCurrentProject(self):
        return self.proj


class LinkerTests(unittest.TestCase):
    def run_link(self, item, proj=None, project_id='P1', find=True):
        proj = proj or Proj()
        with mock.patch.object(resolve_decode, '_resolve', return_value=App(proj)), \
             mock.patch.object(resolve_decode, 'find_item', return_value=item if find else None):
            return pl.link_proxy('/src/a.mxf', '/proxies/a.mov', project_id, timeout=5)

    def test_links_and_verifies(self):
        it = Item()
        r = self.run_link(it)
        self.assertEqual(r['status'], 'linked')
        self.assertEqual(it.linked, ['/proxies/a.mov'])
        self.assertEqual(it.unlinked, 0)

    def run_link_many(self, items):
        with mock.patch.object(resolve_decode, '_resolve', return_value=App(Proj())), \
             mock.patch.object(resolve_decode, 'find_items', return_value=items):
            return pl.link_proxy('/src/a.mxf', '/proxies/a.mov', 'P1', timeout=5)

    def test_the_same_file_twice_in_the_pool_links_both_items(self):
        a, b = Item(), Item()
        r = self.run_link_many([a, b])
        self.assertEqual(r['status'], 'linked'); self.assertIn('2 Media Pool items', r['reason'])
        self.assertEqual((a.linked, b.linked), (['/proxies/a.mov'], ['/proxies/a.mov']))

    def test_one_of_two_items_refusing_is_reported_and_the_other_is_still_linked(self):
        a, b = Item(), Item(accept=False)
        r = self.run_link_many([a, b])
        self.assertEqual(r['status'], 'failed'); self.assertIn('2 Media Pool items', r['reason']); self.assertEqual(a.linked, ['/proxies/a.mov'])

    def test_a_duplicate_that_already_has_a_different_proxy_is_left_alone(self):
        a, b = Item(), Item(proxy='/other/a.mov')
        r = self.run_link_many([a, b])
        self.assertEqual(r['status'], 'linked'); self.assertEqual(b.linked, [])

    def test_never_overwrites_a_different_proxy(self):
        it = Item(proxy='/other/a.mov')
        r = self.run_link(it)
        self.assertEqual(r['status'], 'already')
        self.assertEqual(it.linked, [])

    def test_same_proxy_already_linked_is_fine_and_untouched(self):
        it = Item(proxy='/proxies/a.mov')
        r = self.run_link(it)
        self.assertEqual(r['status'], 'linked')
        self.assertEqual(it.linked, [])

    def test_other_project_open_is_skipped(self):
        it = Item()
        r = self.run_link(it, proj=Proj(uid='P2'))
        self.assertEqual(r['status'], 'skipped')
        self.assertEqual(it.linked, [])

    def test_rendering_means_try_later(self):
        it = Item()
        r = self.run_link(it, proj=Proj(rendering=True))
        self.assertEqual(r['status'], 'retry')
        self.assertEqual(it.linked, [])

    def test_clip_not_in_media_pool_fails_quietly(self):
        self.assertEqual(self.run_link(Item(), find=False)['status'], 'failed')

    def test_resolve_refusing_the_link_fails(self):
        it = Item(accept=False)
        self.assertEqual(self.run_link(it)['status'], 'failed')
        self.assertEqual(it.unlinked, 0)

    def test_link_that_does_not_show_is_undone(self):
        it = Item(shown=False)
        r = self.run_link(it)
        self.assertEqual(r['status'], 'failed')
        self.assertEqual(it.unlinked, 1)

    def test_changed_audio_mapping_is_undone(self):
        it = Item(mapping='M1', mapping_after='M2')
        r = self.run_link(it)
        self.assertEqual(r['status'], 'failed')
        self.assertIn('mapping', r['reason'])
        self.assertEqual(it.unlinked, 1)
        self.assertEqual(it.proxy, '')

    def test_unreachable_resolve_means_try_later(self):
        with mock.patch.object(resolve_decode, '_resolve', side_effect=resolve_decode.DecodeError('Resolve is not reachable')):
            self.assertEqual(pl.link_proxy('/s', '/p', 'P1', timeout=5)['status'], 'retry')

    def test_a_hung_resolve_is_busy_not_a_hang(self):
        def slow(*a, **k):
            time.sleep(1.0)
        with mock.patch.object(resolve_decode, '_resolve', side_effect=slow):
            t0 = time.monotonic()
            r = pl.link_proxy('/s', '/p', 'P1', timeout=0.2)
        self.assertEqual(r['status'], 'retry')
        self.assertLess(time.monotonic() - t0, 0.8)

    def test_unexpected_error_never_escapes(self):
        with mock.patch.object(resolve_decode, '_resolve', side_effect=RuntimeError('boom')):
            self.assertEqual(pl.link_proxy('/s', '/p', 'P1', timeout=5)['status'], 'failed')


if __name__ == '__main__':
    unittest.main()
