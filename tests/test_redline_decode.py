import os
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from proxymity import redline_decode as rl

FAKE = r'''#!/bin/sh
# fake REDline: parses --outDir/--o, prints RED-style progress lines, writes a small ProRes file. MODE from $FAKE_MODE
out=""; name=""; echo "$@" > "$FAKE_ARGS" 2>/dev/null
while [ $# -gt 0 ]; do
  case "$1" in --outDir) out="$2"; shift;; --o) name="$2"; shift;; esac
  shift
done
case "$FAKE_MODE" in
  fail) echo "boom"; exit 3;;
  nooutput) echo "Export Job frame complete. 0 0.0"; exit 0;;
  hang) echo "Export Job frame complete. 0 0.0"; sleep 30; exit 0;;
  slow) i=0; while [ $i -lt 40 ]; do echo "Export Job frame complete. $i 0.0"; i=$((i+1)); sleep 0.1; done;;
  *) i=0; while [ $i -lt 5 ]; do echo "Export Job frame complete. $i 0.0"; i=$((i+1)); done;;
esac
ffmpeg -nostdin -v error -y -f lavfi -i testsrc2=size=320x180:rate=24:duration=0.2084 -frames:v 5 -c:v prores_ks -profile:v 0 "$out/$name.mov"
'''


@unittest.skipUnless(shutil.which('ffmpeg'), 'needs ffmpeg')
class RedlineDecode(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.exe = self.root / 'REDline'
        self.exe.write_text(FAKE, encoding='utf-8')
        self.exe.chmod(self.exe.stat().st_mode | stat.S_IXUSR)
        self.env = mock.patch.dict(os.environ, {rl.ENV: str(self.exe), 'FAKE_MODE': 'ok', 'PATH': os.environ.get('PATH', '') + ':/opt/homebrew/bin:/usr/local/bin'})
        self.env.start()
        self.run_dir = self.root / 'run'
        self.run_dir.mkdir()
        self.cancel = str(self.run_dir / 'CANCEL')

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def render(self, **kw):
        return rl.render_clip('/x/clip_001.R3D', 5, 4, self.root / 'work', 'clip_001', cancel_file=self.cancel, **kw)

    def test_executable_switches(self):
        self.assertEqual(rl.executable(), self.exe)
        for off in ('', 'off', 'OFF', 'none', '0'):
            with mock.patch.dict(os.environ, {rl.ENV: off}):
                self.assertIsNone(rl.executable())
        with mock.patch.dict(os.environ, {rl.ENV: str(self.root / 'missing')}):
            self.assertIsNone(rl.executable())

    def test_supported_sizes(self):
        self.assertTrue(all(rl.supports(d) for d in (1, 2, 4, 8)))
        self.assertFalse(rl.supports(3))
        with mock.patch.dict(os.environ, {rl.ENV: 'off'}):
            self.assertFalse(rl.supports(4))

    def test_success_returns_file_and_reports_progress(self):
        seen = []
        out = self.render(progress=lambda d, n: seen.append((d, n)))
        self.assertTrue(out.is_file() and out.suffix == '.mov')
        self.assertEqual(seen[-1], (5, 5))
        self.assertTrue(all(d <= n for d, n in seen))

    def test_failed_run_is_an_error_not_a_file(self):
        with mock.patch.dict(os.environ, {'FAKE_MODE': 'fail'}):
            with self.assertRaises(rl.RedlineError):
                self.render()

    def test_missing_output_is_an_error(self):
        with mock.patch.dict(os.environ, {'FAKE_MODE': 'nooutput'}):
            with self.assertRaises(rl.RedlineError):
                self.render()

    def test_not_installed_is_an_error(self):
        with mock.patch.dict(os.environ, {rl.ENV: 'off'}):
            with self.assertRaises(rl.RedlineError):
                self.render()

    def test_unsupported_size_is_an_error(self):
        with self.assertRaises(rl.RedlineError):
            rl.render_clip('/x/c.R3D', 5, 3, self.root / 'w', 'c', cancel_file=self.cancel)

    def test_cancel_stops_the_process(self):
        with mock.patch.dict(os.environ, {'FAKE_MODE': 'hang'}):
            Path(self.cancel).write_text('x')
            t = time.time()
            with self.assertRaises(KeyboardInterrupt):
                self.render()
            self.assertLess(time.time() - t, 15)
        out = subprocess.run(['pgrep', '-f', str(self.exe)], capture_output=True, text=True).stdout.split()
        self.assertEqual(out, [])

    def test_stall_is_an_error(self):
        with mock.patch.dict(os.environ, {'FAKE_MODE': 'hang'}), mock.patch.object(rl, 'STALL_S', 1.0):
            with self.assertRaises(rl.RedlineError):
                self.render()

    def test_pause_stands_still_then_carries_on(self):
        states = []
        pause = self.run_dir / 'PAUSE'
        import threading

        def toggle():
            time.sleep(0.8)
            pause.write_text('x')
            time.sleep(1.5)
            pause.unlink()
        with mock.patch.dict(os.environ, {'FAKE_MODE': 'slow'}):
            th = threading.Thread(target=toggle)
            th.start()
            out = self.render(status=states.append)
            th.join()
        self.assertTrue(out.is_file())
        self.assertIn('paused by you', states)
        self.assertEqual(states[-1], None)

    def args_of(self, **kw):
        argsfile = self.root / 'args.txt'
        with mock.patch.dict(os.environ, {'FAKE_ARGS': str(argsfile)}):
            self.render(**kw)
        return argsfile.read_text()

    def test_resize_only_when_the_natural_size_differs(self):
        self.assertNotIn('--resizeX', self.args_of(size=(1536, 810), natural=(1536, 810)))
        self.assertNotIn('--resizeX', self.args_of())
        text = self.args_of(size=(768, 404), natural=(768, 405))
        self.assertIn('--resizeX 768 --resizeY 404', text)

    def test_the_measured_colour_flags_are_always_passed(self):
        text = self.args_of()
        for flag in ('--useMeta', '--metaIgnoreFrameGuide', '--format 201', '--PRcodec 3', '--res 4'):
            self.assertIn(flag, text)

    def test_old_files_in_work_dir_are_not_mistaken_for_the_result(self):
        work = self.root / 'work'
        work.mkdir()
        (work / 'old.mov').write_bytes(b'stale')
        out = self.render()
        self.assertEqual(out.name, 'clip_001.mov')
        self.assertFalse((work / 'old.mov').exists())


if __name__ == '__main__':
    unittest.main()
