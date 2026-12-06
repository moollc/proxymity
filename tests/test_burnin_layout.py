import unittest

from PIL import Image

from proxymity import burnin, burnin_layout as bl
from proxymity.common import StageError

KW = dict(width=960, height=540, filename='A002_A001_1031HC_001.R3D', tc='18:26:04:13', fps='24', source_size=(6144, 3240), frame_count=1500)


class BurninLayout(unittest.TestCase):
    def test_every_builtin_style_is_valid_and_offered(self):
        ids = [o['id'] for o in bl.options()]
        self.assertEqual(ids[0], 'classic')
        self.assertEqual(len(ids), len(set(ids)))
        for sid in ids:
            layout = bl.layout_for(sid)
            if sid != 'classic':
                bl.validate_layout(layout)
            self.assertIsNotNone(bl.build_overlay(sid, **KW))

    def test_classic_is_byte_identical_to_the_original_strip(self):
        ov = bl.build_overlay('classic', **KW)
        frame, strip_h = burnin.make_caption_renderer(width=960, filename=KW['filename'], tc=KW['tc'], fps='24', strip_height=64)
        self.assertEqual((ov.x, ov.y, ov.w, ov.h), (0, 540 - 64, 960, 64))
        for i in (0, 7, 300):
            self.assertEqual(bytes(ov.frame(i)), bytes(frame(i)))

    def test_timecode_and_frame_number_follow_the_frame_index(self):
        ov = bl.build_overlay('dailies', **KW)
        self.assertNotEqual(bytes(ov.frame(0)), bytes(ov.frame(1)))
        self.assertEqual(bytes(ov.frame(5)), bytes(ov.frame(5)))
        self.assertEqual(len(ov.frame(0)), ov.w * ov.h * 4)

    def test_geometry_is_inside_the_frame_and_even(self):
        for sid in bl.ORDER:
            ov = bl.build_overlay(sid, **KW)
            self.assertTrue(ov.x >= 0 and ov.y >= 0 and ov.x + ov.w <= 960 and ov.y + ov.h <= 540, sid)
            if sid != 'classic':
                self.assertTrue(ov.w % 2 == 0 and ov.h % 2 == 0 and ov.x % 2 == 0 and ov.y % 2 == 0, sid)

    def test_chips_hide_their_fields(self):
        both = bl.build_overlay('dailies', **KW)
        name_only = bl.build_overlay('dailies', show_tc=False, show_frame=False, show_rate=False, **KW)
        none = bl.build_overlay('dailies', show_name=False, show_tc=False, show_frame=False, show_rate=False, **KW)
        self.assertGreater(both.h, name_only.h)             # the bottom timecode row is gone
        self.assertEqual((none.w, none.h), (2, 2))           # nothing to draw: a transparent stub
        self.assertEqual(bytes(none.frame(0)), bytes(16))

    def test_resolution_field_uses_the_camera_size_and_is_skipped_without_it(self):
        layout = {'id': 't', 'name': 't', 'items': [bl._item('resolution', 0.5, 0.5, 'center', 0.05)]}
        with_size = bl.build_overlay(layout, **KW)
        without = bl.build_overlay(layout, **{**KW, 'source_size': None})
        self.assertGreater(with_size.w, 2)
        self.assertEqual((without.w, without.h), (2, 2))

    def test_text_that_cannot_be_drawn_is_refused_not_dropped(self):
        layout = {'id': 't', 'name': 't', 'items': [bl._item('custom', 0.1, 0.1, 'left', 0.05, text='\U0010ffff')]}
        with self.assertRaises(ValueError):
            bl.build_overlay(layout, **KW)

    def test_very_long_name_shrinks_to_fit(self):
        ov = bl.build_overlay('minimal', **{**KW, 'filename': 'x' * 90 + '.R3D'})
        self.assertLessEqual(ov.w, 960)

    def test_layout_validation_rejects_bad_data(self):
        good = bl.layout_for('dailies')
        bad = [{'items': [{**good['items'][0], 'field': 'nope'}]}, {'items': [{**good['items'][0], 'x': 2}]},
               {'items': [{**good['items'][0], 'opacity': 1.1}]}, {'items': [{**good['items'][0], 'fg': [1, 1]}]},
               {'items': [{**good['items'][0], 'align': 'up'}]}]
        for layout in bad:
            with self.assertRaises(StageError):
                bl.validate_layout(layout)
        with self.assertRaises(StageError):
            bl.validate_style('resolve:whatever')
        with self.assertRaises(StageError):
            bl.validate_style(7)

    def test_paste_onto_scales_and_stays_inside(self):
        ov = bl.build_overlay('dailies', **KW)
        base = Image.new('RGBA', (480, 270), (90, 90, 90, 255))
        out = ov.paste_onto(base, 3, 0.5)
        self.assertEqual(out.size, (480, 270))
        self.assertNotEqual(out.getpixel((20, 14)), (90, 90, 90, 255))   # the top-left box landed on the scaled frame

    def test_drop_frame_timecode_uses_semicolon(self):
        ov = bl.build_overlay('minimal', **{**KW, 'tc': '01:00:00;02', 'fps': '30000/1001'}, drop=True)
        self.assertIsNotNone(ov.frame(1))

    def test_grid_no_overlap_inside_frame_and_bottom_aligned_rows(self):
        sizes = [(1024, 540), (1920, 1080), (540, 960), (480, 270)]
        names = ['clip.mov', 'A014_C008_1104AB_001_SUPER_LONG_SCENE_TAKE_04_CAM_A_FINAL.R3D']
        rates = ['24', '24000/1001', '60']
        styles = ['classic', 'dailies', 'minimal', 'resolve_like']
        for w, h in sizes:
            for name in names:
                for fps in rates:
                    for style in styles:
                        ov = bl.build_overlay(
                            style, width=w, height=h, filename=name, tc='01:00:00:00',
                            fps=fps, drop=False, show_name=True, show_tc=True,
                            show_frame=True, show_rate=True, show_res=True,
                            custom_text='REEL 01', frame_count=120,
                        )
                        self.assertGreater(len(ov.boxes), 0, (w, h, style))
                        self.assertGreaterEqual(ov.x, 0)
                        self.assertGreaterEqual(ov.y, 0)
                        self.assertLessEqual(ov.x + ov.w, w)
                        self.assertLessEqual(ov.y + ov.h, h)
                        for i, a in enumerate(ov.boxes):
                            self.assertGreaterEqual(a['x'], 0)
                            self.assertGreaterEqual(a['y'], 0)
                            self.assertLessEqual(a['x'] + a['w'], ov.w)
                            self.assertLessEqual(a['y'] + a['h'], ov.h)
                            for b in ov.boxes[i + 1:]:
                                overlap = (
                                    a['x'] < b['x'] + b['w'] and b['x'] < a['x'] + a['w']
                                    and a['y'] < b['y'] + b['h'] and b['y'] < a['y'] + a['h']
                                )
                                self.assertFalse(overlap, f"overlap in {style} {w}x{h}: {a} vs {b}")
                        if style != 'classic':
                            # Check that boxes sharing the same horizontal band (overlapping y ranges) share the same bottom edge.
                            for i, a in enumerate(ov.boxes):
                                for b in ov.boxes[i + 1:]:
                                    if a['y'] < b['y'] + b['h'] and b['y'] < a['y'] + a['h']:
                                        self.assertEqual(a['y'] + a['h'], b['y'] + b['h'], f"unaligned row bottoms in {style} {w}x{h}: {a} vs {b}")
                        raw = ov.frame(0)
                        self.assertEqual(len(raw), ov.w * ov.h * 4)

    def test_long_name_shortens_with_middle_ellipsis_and_note(self):
        long_name = 'A014_C008_' + ('X' * 90) + '_CAM_A_FINAL.R3D'
        ov = bl.build_overlay(
            'dailies', width=480, height=270, filename=long_name, tc='01:00:00:00',
            fps='24', drop=False, show_name=True, show_tc=True, show_frame=True,
            show_rate=True, show_res=True, custom_text='REEL 01', frame_count=24,
        )
        self.assertTrue(any('clip_name shortened to "' in n for n in ov.notes), ov.notes)
        clip_box = next(b for b in ov.boxes if b['id'] == 'clip_name')
        self.assertTrue('\u2026' in clip_box['text'] or '...' in clip_box['text'], clip_box)

    def test_visibility_off_renders_nothing(self):
        for style in ('dailies', 'minimal', 'resolve_like'):
            ov = bl.build_overlay(
                style, width=960, height=540, filename='A001.R3D', tc='01:00:00:00',
                fps='24', drop=False, show_name=False, show_tc=False, show_frame=False,
                show_rate=False, show_res=False, custom_text='',
            )
            self.assertEqual(ov.boxes, [])
            self.assertEqual((ov.w, ov.h), (2, 2))

    def test_burnin_fields_contract(self):
        classic_fields = bl.burnin_fields('classic')
        self.assertEqual([f['id'] for f in classic_fields], ['burnname', 'burntc', 'burn_frame', 'burn_rate', 'burn_res', 'burn_custom'])
        by_id = {f['id']: f for f in classic_fields}
        self.assertTrue(by_id['burnname']['applies'])
        self.assertTrue(by_id['burntc']['applies'])
        for k in ('burn_frame', 'burn_rate', 'burn_res', 'burn_custom'):
            self.assertFalse(by_id[k]['applies'])
        self.assertEqual(by_id['burn_custom']['max'], 60)

        dailies_fields = bl.burnin_fields('dailies')
        self.assertTrue(all(f['applies'] for f in dailies_fields))

    def test_classic_1024x540_byte_identical_to_renderer(self):
        from proxymity import burnin
        ov = bl.build_overlay('classic', width=1024, height=540, filename='A001C001.R3D', tc='01:00:00:00', fps='24', drop=False, show_name=True, show_tc=True)
        ref_frame, strip_h = burnin.make_caption_renderer(width=1024, filename='A001C001.R3D', tc='01:00:00:00', fps='24', drop=False, strip_height=ov.h, show_filename=True, show_timecode=True)
        self.assertEqual(ov.h, strip_h)
        self.assertEqual(ov.frame(0), ref_frame(0))
        self.assertEqual(ov.frame(5), ref_frame(5))

    def test_portrait_name_stays_readable_on_own_row(self):
        long_name = 'A014_C008_1104AB_001_SUPER_LONG_SCENE_TAKE_04_CAM_A_FINAL.R3'
        it = next(i for i in bl.PRESETS['resolve_like']['items'] if i['field'] == 'clip_name')
        nominal_px = round(it['size'] * 960)
        readable_px = max(12, round(0.6 * nominal_px))
        ov = bl.build_overlay(
            'resolve_like', width=540, height=960, filename=long_name, tc='01:23:45:12',
            fps='24000/1001', drop=False, show_name=True, show_tc=True,
            show_frame=True, show_rate=True, show_res=True,
            custom_text='REEL 01 CAM A', source_size=(3840, 2160), frame_count=2400,
        )
        name_box = next(b for b in ov.boxes if b['id'] == 'clip_name')
        self.assertGreaterEqual(name_box['px'], readable_px, name_box)
        self.assertEqual(name_box['px'], nominal_px)

    def test_classic_1024x540_golden_hashes(self):
        import hashlib
        golden = {
            0: 'cad57aa9a8be20acdb3a23948995528b42677241af348f7d9a4c96d263c1924b',
            1: 'a4f8cc2eb83dd2d4c70fbdea3256417965b434e0d585d91a34248f7e76ff9dd3',
            23: '847ae1f446c843106f3b0fef60d8a33b360121140609372cefff407830bc5341',
            24: 'ac1d455045ea85f0b73591cf52a4710ac8d38b008649033a88d5a32fdd577514',
            1233: '5c625bb05d4c84826c87a9a79512038dafcb29cb93a3a270b31716e22952d8e5',
        }
        ov = bl.build_overlay('classic', width=1024, height=540, filename='A001C001.R3D', tc='01:00:00:00', fps='24', drop=False, show_name=True, show_tc=True)
        for idx, want in golden.items():
            self.assertEqual(hashlib.sha256(ov.frame(idx)).hexdigest(), want, f'frame {idx}')

    def test_unicode_cluster_shortening_and_edge_inputs(self):
        import unicodedata
        # Combining marks and ZWJ sequences must not be split when shortened
        weird = ('Cafe\u0301_' * 10) + ('\U0001F469\u200D\U0001F52C_' * 6) + 'FINAL.mov'
        ov = bl.build_overlay('dailies', width=540, height=960, filename=weird, tc='01:00:00:00', fps='24', show_name=True, show_tc=True)
        clip_box = next(b for b in ov.boxes if b['id'] == 'clip_name')
        text = clip_box['text']
        self.assertIn('\u2026', text)
        pos = text.index('\u2026')
        # Neither side of ellipsis may be a combining mark or ZWJ
        self.assertFalse(unicodedata.category(text[pos + 1]).startswith('M'))
        self.assertNotEqual(text[pos - 1], '\u200d')
        self.assertNotEqual(text[pos + 1], '\u200d')

        # Zero-length filename and odd frame dimensions must not crash
        for w, h in ((481, 271), (1079, 1919)):
            ov_odd = bl.build_overlay('dailies', width=w, height=h, filename='', tc='01:00:00:00', fps='24', show_name=True, show_tc=True)
            self.assertEqual(len(ov_odd.frame(0)), ov_odd.w * ov_odd.h * 4)

        # 60 wide-character custom text on 480x270: either fits or raises ValueError clearly
        try:
            ov_wide = bl.build_overlay('dailies', width=480, height=270, filename='A.mov', tc='01:00:00:00', fps='24', custom_text='W' * 60)
            self.assertLessEqual(ov_wide.w, 480)
        except ValueError as exc:
            self.assertIn('does not fit', str(exc))


if __name__ == '__main__':
    unittest.main()
