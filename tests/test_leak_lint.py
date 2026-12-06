"""The static leak lint finds what it should and stays quiet about managed code."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import leak_lint


def run(code):
    d = Path(tempfile.mkdtemp(prefix='leak-'))
    f = d / 'm.py'
    f.write_text(code)
    return [(rule) for _, _, rule, _ in leak_lint.check_file(f)]


class LeakLintTests(unittest.TestCase):
    def test_unmanaged_popen_is_found(self):
        self.assertEqual(run("import subprocess\ndef f():\n    p = subprocess.Popen(['x'])\n"), ['L1'])

    def test_managed_popen_is_not(self):
        self.assertEqual(run("import subprocess\ndef f():\n    p = subprocess.Popen(['x'])\n    p.wait()\n"), [])
        self.assertEqual(run("import subprocess\ndef f():\n    with subprocess.Popen(['x']) as p:\n        pass\n"), [])
        self.assertEqual(run("import subprocess\nclass A:\n    def f(self):\n        self.p = subprocess.Popen(['x'])\n"), [])

    def test_open_without_close_is_found(self):
        self.assertEqual(run("def f():\n    fh = open('x')\n    return 1\n"), ['L2'])
        self.assertEqual(run("def f():\n    fh = open('x')\n    fh.close()\n"), [])
        self.assertEqual(run("def f():\n    with open('x') as fh:\n        pass\n"), [])

    def test_stray_thread_is_found(self):
        self.assertEqual(run("import threading\ndef f():\n    t = threading.Thread(target=print)\n    t.start()\n"), ['L3'])
        self.assertEqual(run("import threading\ndef f():\n    t = threading.Thread(target=print, daemon=True)\n    t.start()\n"), [])
        self.assertEqual(run("import threading\ndef f():\n    t = threading.Thread(target=print)\n    t.start()\n    t.join()\n"), [])

    def test_unbounded_container_is_found(self):
        code = "class A:\n    def __init__(self):\n        self.items = []\n    def add(self, x):\n        self.items.append(x)\n"
        self.assertEqual(run(code), ['L4'])

    def test_bounded_containers_are_not(self):
        self.assertEqual(run("class A:\n    def __init__(self):\n        self.items = []\n    def add(self, x):\n        self.items.append(x)\n        del self.items[:-5]\n"), [])
        self.assertEqual(run("class A:\n    def __init__(self):\n        self.d = {}\n    def add(self, k):\n        self.d[k] = 1\n        if len(self.d) > 9:\n            self.d.popitem()\n"), [])
        self.assertEqual(run("import collections\nclass A:\n    def __init__(self):\n        self.q = collections.deque(maxlen=5)\n    def add(self, x):\n        self.q.append(x)\n"), [])
        self.assertEqual(run("class A:\n    def __init__(self):\n        self.m = []\n    def add(self, x):\n        self.m.append(x)\n    def take(self):\n        out, self.m = list(self.m), []\n        return out\n"), [])

    def test_a_reasoned_annotation_silences_a_finding(self):
        code = "class A:\n    def __init__(self):\n        self.items = []  # leak-ok: one per clip, cleared with the run\n    def add(self, x):\n        self.items.append(x)\n"
        self.assertEqual(run(code), [])

    def test_the_project_itself_is_clean(self):
        root = Path(__file__).resolve().parents[1]
        self.assertEqual(leak_lint.main([str(root / 'proxymity'), str(root / 'native')]), 0)


if __name__ == '__main__':
    unittest.main()
