"""The pace governor: power policy, automatic pauses with hysteresis, the user's Pause / Resume-now, and R3D waiting for Resolve."""
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from proxymity import pace, resolve_decode


class FakeSampler:
    def __init__(self, **snap):
        self.snap = {'cpu_pct': 10.0, 'running': True, 'rendering': False, 'api_slow': False, **snap}

    def snapshot(self):
        return dict(self.snap)


def gov(tmp, sampler, **kw):
    g = pace.Governor(Path(tmp) / 'CANCEL', sampler=sampler, cores=8, **kw)
    return g


class PolicyTests(unittest.TestCase):
    def test_mains_runs_flat_out_and_battery_is_gentle(self):
        with mock.patch.object(pace, 'power', return_value=('ac', 90)):
            self.assertEqual((pace.tuning()['nice'], pace.tuning()['threads']), (0, 0))
        with mock.patch.object(pace, 'power', return_value=('battery', 60)):
            self.assertEqual((pace.tuning()['nice'], pace.tuning()['threads']), (10, 2))

    def test_threads_are_set_without_touching_the_plan(self):
        argv = ['ffmpeg', '-threads', '2', '-i', 'a.mov', '-threads', '2', '-c:v', 'libx264']
        out = pace.apply_threads(argv, 0)
        self.assertEqual(out.count('0'), 2)
        self.assertEqual(argv[2], '2')

    def test_power_parse(self):
        pace._power_cache['t'] = 0
        fake = mock.Mock(stdout=b"Now drawing from 'Battery Power'\n -InternalBattery-0 (id=1)\t54%; discharging; 3:10 remaining present: true\n")
        with mock.patch.object(pace.subprocess, 'run', return_value=fake):
            self.assertEqual(pace.power(), ('battery', 54))
        pace._power_cache['t'] = 0
        fake = mock.Mock(stdout=b"Now drawing from 'AC Power'\n -InternalBattery-0 (id=1)\t95%; AC attached; not charging present: true\n")
        with mock.patch.object(pace.subprocess, 'run', return_value=fake):
            self.assertEqual(pace.power(), ('ac', 95))
        pace._power_cache['t'] = 0


class GovernorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='pace-test-')
        patcher = mock.patch.object(pace, 'power', return_value=('ac', 100))
        patcher.start()
        self.addCleanup(patcher.stop)
        pace.BUSY_AFTER_S, pace.CLEAR_AFTER_S = 0.2, 0.3
        self.addCleanup(lambda: (setattr(pace, 'BUSY_AFTER_S', 6.0), setattr(pace, 'CLEAR_AFTER_S', 8.0)))

    def test_busy_resolve_pauses_after_a_while_and_resumes_after_calm(self):
        s = FakeSampler()
        g = gov(self.tmp, s)
        self.assertIsNone(g.evaluate())
        s.snap['cpu_pct'] = 780.0            # 8 cores: >= 85% of all cores
        self.assertIsNone(g.evaluate())      # not yet: a spike is not a reason
        time.sleep(0.3)
        self.assertEqual(g.evaluate(), 'Resolve is busy')
        s.snap['cpu_pct'] = 120.0
        self.assertEqual(g.evaluate(), 'Resolve is busy')   # calm must last
        time.sleep(0.4)
        self.assertIsNone(g.evaluate())

    def test_ordinary_editing_load_never_pauses(self):
        s = FakeSampler(cpu_pct=300.0)
        g = gov(self.tmp, s)
        time.sleep(0.4)
        self.assertIsNone(g.evaluate())

    def test_resolve_rendering_or_not_responding_pauses_and_decode_mode_ignores_cpu(self):
        s = FakeSampler(rendering=True)
        g = gov(self.tmp, s)
        g.evaluate(); time.sleep(0.3)
        self.assertEqual(g.evaluate(), 'Resolve is rendering')
        s2 = FakeSampler(cpu_pct=790.0)
        g2 = pace.Governor(Path(self.tmp) / 'CANCEL', mode='decode', sampler=s2, cores=8)
        g2.evaluate(); time.sleep(0.3)
        self.assertIsNone(g2.evaluate())     # our own R3D decoding makes Resolve busy: that is not a reason to stop

    def test_manual_pause_and_resume_now_override(self):
        s = FakeSampler(cpu_pct=790.0)
        g = gov(self.tmp, s)
        (Path(self.tmp) / 'PAUSE').write_text('x')
        self.assertEqual(g.evaluate(), 'paused by you')
        (Path(self.tmp) / 'PAUSE').unlink()
        g.evaluate(); time.sleep(0.3)
        self.assertEqual(g.evaluate(), 'Resolve is busy')
        (Path(self.tmp) / 'GO').write_text('x')
        self.assertIsNone(g.evaluate())      # "Resume now" carries on although Resolve is still busy
        s.snap['cpu_pct'] = 50.0
        g.evaluate(); time.sleep(0.4)
        self.assertIsNone(g.evaluate())
        self.assertFalse((Path(self.tmp) / 'GO').exists())   # cleared once Resolve calmed down: a later busy spell pauses again

    def test_low_battery_pauses(self):
        with mock.patch.object(pace, 'power', return_value=('battery', 12)):
            g = gov(self.tmp, FakeSampler())
            g.evaluate(); time.sleep(0.3)
            self.assertEqual(g.evaluate(), 'battery is low')

    def test_a_real_process_is_stopped_and_continued_and_can_still_be_terminated(self):
        s = FakeSampler()
        g = gov(self.tmp, s)
        proc = subprocess.Popen(['sleep', '30'])
        try:
            (Path(self.tmp) / 'PAUSE').write_text('x')
            g.apply(proc); time.sleep(0.3)
            state = subprocess.run(['ps', '-o', 'stat=', '-p', str(proc.pid)], capture_output=True, text=True).stdout.strip()
            self.assertTrue(state.startswith('T'), state)
            (Path(self.tmp) / 'PAUSE').unlink()
            g.apply(proc); time.sleep(0.3)
            state = subprocess.run(['ps', '-o', 'stat=', '-p', str(proc.pid)], capture_output=True, text=True).stdout.strip()
            self.assertFalse(state.startswith('T'), state)
            (Path(self.tmp) / 'PAUSE').write_text('x')
            g.apply(proc)
            pace.terminate(proc)             # a stopped process must still end on terminate
            self.assertIsNotNone(proc.wait(timeout=5))
            self.assertGreater(g.paused_total(), 0)
        finally:
            if proc.poll() is None:
                proc.kill()


class PatientDecodeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='pace-decode-')
        self.gov = pace.Governor(Path(self.tmp) / 'CANCEL', mode='decode', sampler=FakeSampler(), cores=8)
        self.statuses = []
        patcher = mock.patch.object(resolve_decode, 'WAIT_STEP_S', 0.05)
        patcher.start(); self.addCleanup(patcher.stop)

    def run_grab(self, grab, find):
        with mock.patch.object(resolve_decode, 'grab_frame', side_effect=grab), mock.patch.object(resolve_decode, 'find_item', side_effect=find):
            return resolve_decode._grab_patiently('/x/a.R3D', 'old', {}, 5, 10, 10, self.gov, str(Path(self.tmp) / 'CANCEL'), self.statuses.append)

    def test_waits_through_a_resolve_that_is_gone_then_carries_on_with_a_fresh_item(self):
        err = resolve_decode.DecodeError('Resolve did not answer')
        calls = iter([err, err, err, 'IMG'])
        def grab(*a):
            v = next(calls)
            if isinstance(v, Exception): raise v
            return v
        finds = iter([resolve_decode.DecodeError('Resolve is not reachable'), resolve_decode.DecodeError('Resolve is not reachable'), 'newitem'])
        img, item = self.run_grab(grab, lambda p: (_ for _ in ()).throw(next(finds)) if False else self._next(finds))
        self.assertEqual((img, item), ('IMG', 'newitem'))
        self.assertEqual(self.statuses, ['waiting for Resolve', None])

    @staticmethod
    def _next(it):
        v = next(it)
        if isinstance(v, Exception): raise v
        return v

    def test_a_frame_resolve_answers_for_but_cannot_decode_fails_after_three_tries(self):
        err = resolve_decode.DecodeError('Resolve could not decode this frame')
        with self.assertRaises(resolve_decode.DecodeError):
            self.run_grab(lambda *a: (_ for _ in ()).throw(err), lambda p: 'item')

    def test_cancel_ends_the_wait(self):
        err = resolve_decode.DecodeError('Resolve did not answer')
        (Path(self.tmp) / 'CANCEL').write_text('x')
        with self.assertRaises(KeyboardInterrupt):
            self.run_grab(lambda *a: (_ for _ in ()).throw(err), lambda p: (_ for _ in ()).throw(resolve_decode.DecodeError('x')))


if __name__ == '__main__':
    unittest.main()
