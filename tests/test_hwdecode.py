"""Hardware decoding: what is tried, the proof before use, the exact command rewrite, and every way it must fall back to the CPU."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from proxymity import hwdecode as hw

ARGV = ['ffmpeg', '-nostdin', '-n', '-hide_banner', '-v', 'warning', '-stats', '-threads', '2', '-i', '/src/clip.mxf',
        '-f', 'rawvideo', '-pixel_format', 'rgba', '-video_size', '1024x64', '-framerate', '24000/1001', '-i', 'pipe:TOKEN',
        '-filter_complex_threads', '1', '-filter_complex', '[0:v:0]scale=1024:540,setsar=1,setpts=PTS-STARTPTS[vbase];[1:v:0]format=rgba[burnin];[vbase][burnin]overlay=0:476[vout]',
        '-map', '[vout]', '-map', '0:a:0', '-threads', '2', '-c:v', 'libx264', '-f', 'mov', '/out/x.partial.mov']


def job(codec='h264', pix='yuv422p10le', profile='High 4:2:2 Intra', w=4096, h=2160, dur=200.0, path='/src/clip.mxf'):
    return {'spec': {'clip': {'path': path, 'video': {'duration_seconds': dur},
                              'streams': [{'codec_type': 'audio'}, {'codec_type': 'video', 'codec_name': codec, 'pix_fmt': pix, 'profile': profile, 'width': w, 'height': h}]}}}


class Fresh(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(prefix='hw-'))
        p = mock.patch.dict(os.environ, {'PROXYMITY_HWCACHE': str(self.d / 'cache.json'), 'PROXYMITY_HWDECODE': '1'})
        p.start()
        self.addCleanup(p.stop)
        hw._mem.clear()
        self.addCleanup(hw._mem.clear)
        pv = mock.patch.object(hw, '_ffmpeg_version', return_value='ffmpeg test')
        pv.start()
        self.addCleanup(pv.stop)
        ps = mock.patch.object(hw.sys, 'platform', 'darwin')
        ps.start()
        self.addCleanup(ps.stop)

    @staticmethod
    def runner(soft, hard):
        calls = []

        def run(args, timeout):
            calls.append(args)
            return hard if '-hwaccel' in args else soft
        run.calls = calls
        return run


class PlanTests(Fresh):
    def test_identical_frames_mean_hardware_is_used(self):
        r = self.runner(['a', 'b', 'c'], ['a', 'b', 'c'])
        p = hw.plan(job(), runner=r)
        self.assertTrue(p['use'])
        self.assertEqual((p['mode'], p['vt'], p['sw']), ('videotoolbox', 'p210le', 'yuv422p10le'))
        self.assertEqual(len(r.calls), 2)   # one CPU decode, one hardware decode

    def test_any_difference_means_cpu_and_the_reason_is_kept(self):
        p = hw.plan(job(), runner=self.runner(['a', 'b'], ['a', 'X']))
        self.assertFalse(p['use'])
        self.assertIn('differ', p['why'])

    def test_a_hardware_decoder_that_refuses_the_footage_means_cpu(self):
        p = hw.plan(job(), runner=self.runner(['a'], []))
        self.assertFalse(p['use'])
        self.assertIn('did not accept', p['why'])

    def test_a_failing_cpu_decode_never_enables_hardware(self):
        self.assertFalse(hw.plan(job(), runner=self.runner([], ['a']))['use'])

    def test_the_verdict_is_remembered_in_memory_and_on_disk(self):
        r = self.runner(['a'], ['a'])
        hw.plan(job(), runner=r)
        hw.plan(job(), runner=r)
        self.assertEqual(len(r.calls), 2)       # the proof ran once, not twice
        hw._mem.clear()
        hw.plan(job(), runner=r)
        self.assertEqual(len(r.calls), 2)       # a new process reads it from the file
        saved = json.loads((self.d / 'cache.json').read_text())
        self.assertEqual(len(saved), 1)
        self.assertTrue(list(saved.values())[0]['ok'])

    def test_a_bad_verdict_is_remembered_too(self):
        r = self.runner(['a'], ['b'])
        hw.plan(job(), runner=r)
        hw._mem.clear()
        self.assertFalse(hw.plan(job(), runner=r)['use'])
        self.assertEqual(len(r.calls), 2)

    def test_each_codec_and_size_is_proven_separately(self):
        r = self.runner(['a'], ['a'])
        hw.plan(job(), runner=r)
        hw.plan(job(w=1920, h=1080), runner=r)
        hw.plan(job(codec='hevc', pix='yuv420p10le', profile='Main 10'), runner=r)
        self.assertEqual(len(r.calls), 6)

    def test_unsupported_things_never_reach_the_hardware(self):
        r = self.runner(['a'], ['a'])
        for j in (job(codec='mpeg2video'), job(pix='yuv444p'), job(codec='dnxhd')):
            self.assertFalse(hw.plan(j, runner=r)['use'])
        self.assertEqual(r.calls, [])

    def test_switched_off_by_setting_or_environment(self):
        r = self.runner(['a'], ['a'])
        with mock.patch.dict(os.environ, {'PROXYMITY_HWDECODE': '0'}):
            p = hw.plan(job(), runner=r)
        self.assertFalse(p['use'])
        self.assertEqual(r.calls, [])

    def test_not_a_mac(self):
        with mock.patch.object(hw.sys, 'platform', 'linux'):
            self.assertFalse(hw.plan(job(), runner=self.runner(['a'], ['a']))['use'])

    def test_anything_unexpected_falls_back_and_never_raises(self):
        self.assertFalse(hw.plan({}, runner=self.runner(['a'], ['a']))['use'])
        self.assertFalse(hw.plan({'spec': {'clip': {'streams': []}}})['use'])

        def boom(args, timeout):
            raise RuntimeError('boom')
        self.assertFalse(hw.plan(job(), runner=boom)['use'])

    def test_check_frames_come_from_a_seek_inside_the_clip(self):
        r = self.runner(['a'], ['a'])
        hw.plan(job(dur=200.0), runner=r)
        self.assertIn('20.000', r.calls[0])          # 10 % into a 200 s clip
        r2 = self.runner(['a'], ['a'])
        hw.plan(job(dur=1000.0, w=3840), runner=r2)
        self.assertIn('30.000', r2.calls[0])         # never further than 30 s


class ApplyTests(unittest.TestCase):
    P = {'use': True, 'mode': 'videotoolbox', 'vt': 'p210le', 'sw': 'yuv422p10le', 'why': 'ok'}

    def test_hardware_options_go_before_the_source_input_only(self):
        out = hw.apply(ARGV, self.P)
        i = out.index('-hwaccel')
        self.assertEqual(out[i:i + 4], ['-hwaccel', 'videotoolbox', '-hwaccel_output_format', 'videotoolbox_vld'])
        self.assertEqual(out[i + 4:i + 6], ['-i', '/src/clip.mxf'])            # directly in front of the source
        self.assertEqual(out.count('-hwaccel'), 1)                            # the burn-in pipe input is untouched

    def test_the_real_graph_has_audio_chains_first_and_still_works(self):
        real = list(ARGV)
        gi = real.index('-filter_complex') + 1
        real[gi] = '[0:a:0]pan=mono|c0=c0,aresample=48000[a0];[0:a:1]pan=mono|c0=c0,aresample=48000[a1];' + real[gi]
        out = hw.apply(real, self.P)
        g = out[out.index('-filter_complex') + 1]
        self.assertIn('[0:v:0]hwdownload,format=p210le,format=yuv422p10le,scale=1024:540', g)
        self.assertTrue(g.startswith('[0:a:0]pan=mono'))                      # the audio chains are untouched and still first
        self.assertEqual(g.count('hwdownload'), 1)
        self.assertEqual(g.replace('hwdownload,format=p210le,format=yuv422p10le,', ''), real[gi])

    def test_two_video_chains_on_the_source_are_not_guessed_at(self):
        odd = list(ARGV)
        gi = odd.index('-filter_complex') + 1
        odd[gi] = odd[gi] + ';[0:v:0]scale=320:180[thumb]'
        self.assertEqual(hw.apply(odd, self.P), odd)

    def test_graph_converts_back_to_the_cpu_format_so_the_rest_is_unchanged(self):
        out = hw.apply(ARGV, self.P)
        g = out[out.index('-filter_complex') + 1]
        self.assertTrue(g.startswith('[0:v:0]hwdownload,format=p210le,format=yuv422p10le,scale=1024:540,setsar=1'))
        self.assertEqual(g.split('scale=', 1)[1], ARGV[ARGV.index('-filter_complex') + 1].split('scale=', 1)[1])

    def test_everything_else_is_identical(self):
        out = hw.apply(ARGV, self.P)
        stripped = [a for a in out if a not in ('-hwaccel', 'videotoolbox', '-hwaccel_output_format', 'videotoolbox_vld')]
        self.assertEqual([a for a in stripped if not a.startswith('[0:v:0]')], [a for a in ARGV if not a.startswith('[0:v:0]')])

    def test_a_command_of_another_shape_is_left_alone(self):
        odd = list(ARGV)
        odd[odd.index('-filter_complex') + 1] = '[0:v:0]fps=24,scale=1024:540[vout]'
        self.assertEqual(hw.apply(odd, self.P), odd)
        self.assertEqual(hw.apply(['ffmpeg', '-i', 'x'], self.P), ['ffmpeg', '-i', 'x'])

    def test_already_hardware_is_not_wrapped_twice(self):
        once = hw.apply(ARGV, self.P)
        self.assertEqual(hw.apply(once, self.P), once)

    def test_no_plan_means_no_change(self):
        self.assertEqual(hw.apply(ARGV, {'use': False}), ARGV)
        self.assertIsNot(hw.apply(ARGV, {'use': False}), ARGV)   # a copy


@unittest.skipUnless(sys.platform == 'darwin', 'VideoToolbox is a Mac feature')
class RealHardware(Fresh):
    """The real thing on a small synthetic H.264 clip (skipped when this Mac or this ffmpeg has no VideoToolbox)."""

    def test_real_self_check_on_a_synthetic_clip(self):
        clip = self.d / 'c.mov'
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=size=1280x720:rate=24:duration=3', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(clip)], check=True)
        v = hw.self_check(str(clip), 'yuv420p', 0.5)
        if not v['ok'] and 'did not accept' in v['why']:
            self.skipTest('no VideoToolbox decoder here')
        self.assertTrue(v['ok'], v)


if __name__ == '__main__':
    unittest.main()
