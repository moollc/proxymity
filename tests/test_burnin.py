from fractions import Fraction
import unittest
from PIL import Image

from proxymity.burnin import _frame_tc, make_caption_renderer


class DropFrameTimecodeTests(unittest.TestCase):
    RATE = Fraction(60_000, 1001)
    RATE_29_97 = Fraction(30_000, 1001)

    def test_nonzero_start_is_unchanged_at_frame_zero(self):
        self.assertEqual(_frame_tc("01:00:00;00", self.RATE, 0, True), "01:00:00;00")

    def test_one_minute_drop_transition(self):
        self.assertEqual(_frame_tc("00:00:59;59", self.RATE, 1, True), "00:01:00;04")

    def test_29_97_uses_two_dropped_labels(self):
        self.assertEqual(_frame_tc("00:00:59;29", self.RATE_29_97, 1, True), "00:01:00;02")

    def test_ten_minute_drop_transition(self):
        self.assertEqual(_frame_tc("00:09:59;59", self.RATE, 1, True), "00:10:00;00")

    def test_24_hour_wrap(self):
        self.assertEqual(_frame_tc("23:59:59;59", self.RATE, 1, True), "00:00:00;00")

    def test_skipped_label_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "skipped drop-frame"):
            _frame_tc("00:01:00;00", self.RATE, 0, True)

    def test_drop_frame_at_24fps_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "contradictory"):
            _frame_tc("01:00:00;00", Fraction(24), 0, True)

    def test_drop_frame_at_integer_60fps_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "contradictory"):
            _frame_tc("01:00:00;00", Fraction(60), 0, True)

    def test_field_ranges_are_validated(self):
        with self.assertRaisesRegex(ValueError, "out of range"):
            _frame_tc("00:00:00;60", self.RATE, 0, True)

    def test_unicode_caption_is_rgba_and_streamable(self):
        render, strip_height = make_caption_renderer(width=320, filename="Camera Ångström_東京.mov", tc="01:00:00:00", fps="24", strip_height=64)
        self.assertEqual(len(render(0)), 320 * strip_height * 4)
        self.assertEqual(len(render(1)), 320 * strip_height * 4)
        self.assertNotEqual(render(0), render(1))

    def test_1024_by_64_caption_glyphs_keep_safe_vertical_margins(self):
        render, height = make_caption_renderer(width=1024, filename="MOBAY SCULPTURE0161.MXF", tc="20:16:37:19", fps="24000/1001", strip_height=64)
        image=Image.frombytes("RGBA", (1024,height), render(0)).convert("RGB")
        pixels=image.load(); white=[]; yellow=[]
        for y in range(height):
            for x in range(image.width):
                r,g,b=pixels[x,y]
                if r>190 and g>190 and b>190: white.append(y)
                if r>190 and g>130 and b<170: yellow.append(y)
        self.assertTrue(white, "filename glyphs should be visible")
        self.assertTrue(yellow, "timecode glyphs should be visible")
        for glyph_y in (white,yellow):
            self.assertGreaterEqual(min(glyph_y),5)
            self.assertLessEqual(max(glyph_y),height-6)


if __name__ == "__main__":
    unittest.main()
