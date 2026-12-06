import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'native'))
import console_events as ce
import console_text


class ConsoleRingTests(unittest.TestCase):
    def test_ring_caps_at_max(self):
        ring = ce.ConsoleRing()
        for i in range(ce.MAX_EVENTS + 5):
            ring.append('info', 'job', 'line %d' % i)
        rows, latest, truncated = ring.since(0)
        self.assertEqual(len(rows), 200)
        self.assertEqual(latest, ce.MAX_EVENTS + 5)
        self.assertTrue(truncated)

    def test_since_seq_and_filters(self):
        ring = ce.ConsoleRing()
        ring.append('info', 'job', 'a')
        ring.append('error', 'page', 'b')
        ring.append('info', 'user', 'c')
        rows, latest, _ = ring.since(1, levels={'error'})
        self.assertEqual([e['message'] for e in rows], ['b'])
        rows2, _, _ = ring.since(0, categories={'user'})
        self.assertEqual([e['message'] for e in rows2], ['c'])
        self.assertEqual(latest, 3)

    def test_scrub_on_append(self):
        ring = ce.ConsoleRing(home='/Users/me')
        ring.append('info', 'backend', 'wrote /Users/me/secret/foo/bar.mov ok')
        rows, _, _ = ring.since(0)
        self.assertIn('~/secret/foo/bar.mov', rows[0]['message'])

    def test_threaded_append(self):
        ring = ce.ConsoleRing()
        def worker():
            for i in range(50):
                ring.append('info', 'worker', 't%d' % i)
        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        _, latest, _ = ring.since(0)
        self.assertEqual(latest, 200)

    def test_format_event_line(self):
        line = console_text.format_event_line({'ts': '2026-11-15T10:01:02', 'level': 'info', 'category': 'job', 'where': 'progress', 'message': 'Encoding'})
        self.assertIn('[10:01:02]', line)
        self.assertIn('job', line)


if __name__ == '__main__':
    unittest.main()