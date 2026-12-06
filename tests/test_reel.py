import csv, subprocess, tempfile, unittest
from pathlib import Path
from proxymity import reel


def make_part(folder, name, channels, tc, *, secs=2, fps=25, size='320x180', vcodec='libx264', ext='mov', freq0=200):
    a = ['ffmpeg', '-y', '-loglevel', 'error', '-f', 'lavfi', '-i', f'testsrc2=size={size}:rate={fps}:duration={secs}']
    for i in range(channels):
        a += ['-f', 'lavfi', '-t', str(secs), '-i', f'sine=frequency={freq0 + i * 100}:sample_rate=48000']
    a += ['-pix_fmt', 'yuv420p', '-c:v', vcodec] + (['-g', '1', '-crf', '23'] if vcodec == 'libx264' else ['-profile:v', '0']) + ['-map', '0:v']
    for i in range(channels):
        a += ['-map', f'{i + 1}:a']
    out = Path(folder) / f'{name}.{ext}'
    subprocess.run(a + ['-c:a', 'pcm_s16le', '-ar', '48000', '-timecode', tc, str(out)], check=True)
    return str(out)


def level(path, track, start, dur):
    r = subprocess.run(['ffmpeg', '-v', 'info', '-ss', str(start), '-t', str(dur), '-i', path, '-map', f'0:a:{track}', '-af', 'volumedetect', '-f', 'null', '-'], capture_output=True, text=True)
    for ln in r.stderr.splitlines():
        if 'mean_volume' in ln:
            v = ln.split('mean_volume:')[1].split()[0]
            return -99.0 if v == '-inf' else float(v)
    return -99.0


class ReelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(); d = cls.tmp.name
        cls.a8 = make_part(d, 'A001_8', 8, '10:00:00:00'); cls.b4 = make_part(d, 'A002_4', 4, '11:00:00:00'); cls.c8 = make_part(d, 'A003_8', 8, '12:00:00:00')
        cls.d8 = make_part(d, 'A004_8', 8, '13:00:00:00')
        cls.fps24 = make_part(d, 'B001_24', 8, '14:00:00:00', fps=24)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def spec(self, **kw):
        out = Path(tempfile.mkdtemp(dir=self.tmp.name))
        return {'name': 'Day 1', 'folder': str(out), 'container': 'mov', 'audio': 'mono8', 'tc_start': '01:00:00:00', 'order': 'listed', **kw}

    def test_audio_choices(self):
        self.assertEqual(reel.audio_layout('stereo'), (True, 2)); self.assertEqual(reel.audio_layout('mono16'), (False, 16))
        with self.assertRaises(reel.ReelError): reel.audio_layout('mono3')

    def test_timecode_and_chapters(self):
        from fractions import Fraction
        self.assertEqual(reel.tc_string(50, Fraction(25), '01:00:00:00'), '01:00:02:00')
        self.assertEqual(reel.tc_string(1, Fraction(24000, 1001), '00:00:00:23'), '00:00:01:00')
        txt = reel.chapters_text({'fps': '25/1', 'parts': [{'name': 'x', 'frames': 50, 'duration': 2.0}, {'name': 'y', 'frames': 25, 'duration': 1.0}]})
        self.assertIn('START=2000', txt); self.assertIn('title=y', txt)

    def test_same_layout_copies_audio_and_verifies(self):
        s = self.spec(); r = reel.make_reels([self.a8, self.c8, self.d8], s)
        self.assertEqual(r['status'], 'PASS', r); R = r['reels'][0]
        self.assertTrue(R['audio_copied']); self.assertEqual((R['frames'], R['tracks']), (150, 8)); self.assertTrue(R['verified']['ok'])
        self.assertEqual(R['verified']['chapters'], 3); self.assertTrue(Path(R['file']).name == 'Day 1.mov')

    def test_mixed_track_counts_are_padded_and_in_sync(self):
        r = reel.make_reels([self.a8, self.b4, self.c8], self.spec()); self.assertEqual(r['status'], 'PASS', r); R = r['reels'][0]
        self.assertFalse(R['audio_copied']); self.assertEqual(R['padded'], ['A002_4']); self.assertTrue(R['verified']['ok'], R['verified'])
        f = R['file']
        self.assertLess(level(f, 5, 2.2, 1.6), -80)      # track 6 is silent during the 4-track clip
        self.assertGreater(level(f, 5, 4.2, 1.6), -30)   # and the third clip's sound is back on time

    def test_plain_copy_of_mixed_counts_is_caught_by_verify(self):
        d = Path(tempfile.mkdtemp(dir=self.tmp.name)); (d / 'l.txt').write_text(''.join(f"file '{p}'\n" for p in (self.a8, self.b4, self.c8)))
        bad = d / 'bad.mov'
        subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-f', 'concat', '-safe', '0', '-i', str(d / 'l.txt'), '-map', '0:v', '-map', '0:a', '-c', 'copy', str(bad)], check=True)
        parts = [reel.probe_part(p) for p in (self.a8, self.b4, self.c8)]
        plan = reel.plan_reels(parts, self.spec())['reels'][0]
        v = reel.verify_reel(plan, self.spec(), str(bad)); self.assertFalse(v['ok']); self.assertTrue(any('drift' in p for p in v['problems']))

    def test_stereo_and_dropped_channels(self):
        r = reel.make_reels([self.a8, self.b4], self.spec(audio='stereo')); self.assertEqual(r['status'], 'PASS', r)
        self.assertEqual(r['reels'][0]['tracks'], 1)
        info = reel.probe_part(r['reels'][0]['file']); self.assertEqual(info['audio'][0]['channels'], 2)
        r2 = reel.make_reels([self.a8, self.c8], self.spec(audio='mono2')); self.assertEqual(r2['reels'][0]['tracks'], 2); self.assertEqual(len(r2['reels'][0]['dropped']), 2)

    def test_drive_without_hard_links_still_publishes(self):
        """exFAT/FAT camera drives refuse hard links (Errno 45): the reel must be moved into place instead, and the helper files cleared."""
        import errno, os
        real = os.link
        def no_links(src, dst, *a, **k): raise OSError(errno.ENOTSUP, 'Operation not supported')
        os.link = no_links
        try:
            s = self.spec(); r = reel.make_reels([self.a8, self.c8], s)
        finally:
            os.link = real
        self.assertEqual(r['status'], 'PASS', r); R = r['reels'][0]
        self.assertTrue(Path(R['file']).is_file() and not Path(R['file']).with_name(Path(R['file']).stem + '.partial.mov').exists())
        self.assertTrue(all(Path(x).is_file() for x in R['sidecars']))
        self.assertFalse((Path(s['folder']) / '.Proxymity-reel-work').exists())   # helper files cleared

    def test_failed_publication_keeps_the_verified_reel_and_clears_helpers(self):
        from unittest import mock
        s = self.spec()
        with mock.patch('proxymity.encode.publish_no_replace', side_effect=RuntimeError('disk said no')):
            r = reel.make_reels([self.a8, self.c8], s)
        self.assertEqual(r['status'], 'FAIL'); self.assertIn('kept as', r['refused'][0]['why']); self.assertIn('disk said no', r['refused'][0]['why'])
        self.assertTrue(any(p.name.endswith('.partial.mov') for p in Path(s['folder']).iterdir()))      # the verified reel is not thrown away
        self.assertFalse((Path(s['folder']) / '.Proxymity-reel-work').exists())

    def test_leftovers_of_an_earlier_attempt_are_set_aside_not_renamed_around(self):
        import shutil
        s = self.spec(name='Day'); out = Path(s['folder']); out.mkdir(parents=True, exist_ok=True)
        shutil.copy(self.a8, out / 'Day.partial.mov')                                   # an unfinished reel of this name
        shutil.copy(self.a8, out / 'Other.partial.mov')                                 # another name: not ours to touch
        w = out / '.Proxymity-reel-work' / 'Day-68803'; w.mkdir(parents=True); (w / 'list.txt').write_text('x'); (w / 'chapters.txt').write_text('x')
        r = reel.make_reels([self.a8, self.c8], s); self.assertEqual(r['status'], 'PASS', r)
        self.assertEqual(Path(r['reels'][0]['file']).name, 'Day.mov')                  # not Day_2.mov
        self.assertTrue((out / 'Other.partial.mov').exists())
        self.assertEqual([p.name for p in (out / '.Proxymity-unfinished').iterdir()], ['Day.unfinished.mov'])
        self.assertFalse((out / '.Proxymity-reel-work').exists())
        self.assertTrue(any('set aside' in n for n in r['notes']))

    def test_stereo_from_one_mono_channel_is_copied_not_silent(self):
        one = make_part(self.tmp.name, 'M001', 1, '16:00:00:00')
        r = reel.make_reels([one, self.a8], self.spec(audio='stereo')); self.assertEqual(r['status'], 'PASS', r)
        R = r['reels'][0]; self.assertEqual((R['padded'], R['verified']['ok']), ([], True))
        self.assertGreater(level(R['file'], 0, 0.2, 1.6), -30)           # the mono clip is audible (on the stereo track)
        self.assertEqual(list(csv.DictReader(Path(R['sidecars'][0]).read_text().splitlines()))[0]['note'], 'mono copied to both sides')

    def test_mp4_uses_aac_and_refuses_prores(self):
        r = reel.make_reels([self.a8, self.c8], self.spec(container='mp4', audio='stereo')); self.assertEqual(r['status'], 'PASS', r)
        self.assertEqual(reel.probe_part(r['reels'][0]['file'])['audio'][0]['codec'], 'aac')
        pr = make_part(self.tmp.name, 'P001', 2, '15:00:00:00', vcodec='prores_ks')
        r = reel.make_reels([pr], self.spec(container='mp4', audio='stereo')); self.assertEqual(r['status'], 'FAIL'); self.assertIn('MP4 cannot hold prores', r['refused'][0]['why'])

    def test_different_frame_rates_make_separate_reels(self):
        r = reel.make_reels([self.a8, self.fps24, self.c8], self.spec()); self.assertEqual(len(r['reels']), 2, r)
        self.assertEqual(sorted(Path(x['file']).name for x in r['reels']), ['Day 1_R01.mov', 'Day 1_R02.mov']); self.assertEqual(r['reels'][0]['clips'], ['A001_8', 'A003_8'])

    def test_order_and_never_overwrite(self):
        parts = [reel.probe_part(p) for p in (self.d8, self.a8, self.c8)]
        self.assertEqual([p['name'] for p in reel.order_parts(parts, 'name')], ['A001_8', 'A003_8', 'A004_8'])
        self.assertEqual([p['name'] for p in reel.order_parts(parts, 'timecode')], ['A001_8', 'A003_8', 'A004_8'])
        s = self.spec(); a = reel.make_reels([self.a8, self.c8], s); b = reel.make_reels([self.a8, self.c8], s)
        self.assertEqual((Path(a['reels'][0]['file']).name, Path(b['reels'][0]['file']).name), ('Day 1.mov', 'Day 1_2.mov'))

    def test_sidecars(self):
        r = reel.make_reels([self.a8, self.b4], self.spec()); csvp, edlp = r['reels'][0]['sidecars']
        rows = list(csv.DictReader(Path(csvp).read_text().splitlines())); self.assertEqual(len(rows), 2); self.assertEqual((rows[0]['reel_in'], rows[1]['reel_in']), ('01:00:00:00', '01:00:02:00'))
        self.assertEqual(rows[1]['note'], 'silent tracks added'); edl = Path(edlp).read_text()
        self.assertIn('FCM: NON-DROP FRAME', edl); self.assertIn('10:00:00:00 10:00:02:00 01:00:00:00 01:00:02:00', edl)

    def test_unreadable_part_is_reported_not_fatal(self):
        bad = Path(self.tmp.name) / 'broken.mov'; bad.write_bytes(b'not a movie')
        r = reel.make_reels([self.a8, str(bad), self.c8], self.spec()); self.assertEqual(r['status'], 'PARTIAL'); self.assertEqual(r['reels'][0]['clips'], ['A001_8', 'A003_8'])
        self.assertIn('broken', r['refused'][0]['clips'][0])


if __name__ == '__main__':
    unittest.main()


class ReelRequestTests(unittest.TestCase):
    def test_validate_request(self):
        ok = reel.validate_request({'name': ' Day: 1/A ', 'container': 'mp4', 'audio': 'mono4', 'tc_start': '01:00:00:00', 'order': 'name', 'mode': 'only', 'use_existing': False})
        self.assertEqual((ok['name'], ok['use_existing']), ('Day_ 1_A', False))
        for bad in ({'name': ''}, {'name': 'x', 'container': 'avi'}, {'name': 'x', 'audio': 'mono3'}, {'name': 'x', 'tc_start': '02:00:00:00'},
                    {'name': 'x', 'path': '/etc'}, {'name': 'x' * 121}, {'name': 'x', 'use_existing': 'no'}, 'text'):
            with self.assertRaises(reel.ReelError, msg=str(bad)): reel.validate_request(bad)
        with self.assertRaises(reel.ReelError) as cm: reel.validate_request({'name': 'x', 'mode': 'with_proxies', 'use_existing': False})
        self.assertIn('never overwritten', str(cm.exception))

    def test_driver_reuses_existing_proxies_and_makes_a_work_folder(self):
        import sys, types
        native = str(Path(__file__).resolve().parents[1] / 'native')
        if native not in sys.path: sys.path.insert(0, native)
        from prod_driver import ProductionDriver
        with tempfile.TemporaryDirectory() as t:
            out = Path(t) / 'out'; out.mkdir(); (out / 'A.mov').write_bytes(b'x')
            snap = {'clips': [{'clip_id': 'c1', 'path': '/media/A.mxf'}, {'clip_id': 'c2', 'path': '/media/B.mxf'}]}
            me = types.SimpleNamespace(reel={'name': 'R', 'container': 'mov', 'audio': 'stereo', 'tc_start': '00:00:00:00', 'order': 'listed', 'mode': 'only', 'use_existing': True})
            cfg = ProductionDriver._reel_for_run(me, snap, {'replicate': False}, str(out))
            self.assertIsNone(me.reel)                                           # one run only
            self.assertEqual([c['clip_id'] for c in snap['clips']], ['c2'])      # A already has a proxy
            self.assertEqual((cfg['order_ids'], list(cfg['existing'])), (['c1', 'c2'], ['c1']))
            self.assertTrue(Path(cfg['work_root']).is_dir() and '.Proxymity-reel-parts' in cfg['work_root'])
            snap2 = {'clips': [{'clip_id': 'c1', 'path': '/media/A.mxf'}, {'clip_id': 'c2', 'path': '/media/B.mxf'}]}
            me2 = types.SimpleNamespace(reel=dict(me2spec := {'name': 'R', 'container': 'mov', 'audio': 'stereo', 'tc_start': '00:00:00:00', 'order': 'listed', 'mode': 'only', 'use_existing': False}))
            cfg2 = ProductionDriver._reel_for_run(me2, snap2, {'replicate': False}, str(out))
            self.assertEqual(len(snap2['clips']), 2); self.assertEqual(cfg2['existing'], {})   # fresh renders requested: nothing reused
            me3 = types.SimpleNamespace(reel={**me2spec, 'mode': 'with_proxies', 'use_existing': True})
            snap3 = {'clips': [{'clip_id': 'c1', 'path': '/media/A.mxf'}]}
            with self.assertRaises(Exception) as cm: ProductionDriver._reel_for_run(me3, snap3, {'replicate': False}, str(out))
            self.assertIn('already has a proxy', str(cm.exception))
            self.assertIsNone(ProductionDriver._reel_for_run(types.SimpleNamespace(reel=None), snap3, {}, str(out)))
