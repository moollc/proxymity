import json
import os
import unittest
import uuid
from unittest.mock import patch
from proxymity.preflight import _mxf_edit_unit_count, inventory_one

from tests.repo_layout import checkout_root

ROOT = checkout_root() / 'tests' / 'fixtures' / '_scratch'

class MxfFrameCount(unittest.TestCase):
    def video(self, fps="24000/1001", clock="1001/24000"):
        return {"codec_type": "video", "field_order": "progressive", "avg_frame_rate": fps,
                "r_frame_rate": fps, "time_base": clock, "duration_ts": 2324}

    def test_exact_edit_units(self):
        for fps, clock in [("24000/1001", "1001/24000"), ("24/1", "1/24"),
                           ("60000/1001", "1001/60000"), ("60/1", "1/60")]:
            with self.subTest(fps=fps):
                self.assertEqual(_mxf_edit_unit_count({"format_name": "mxf"}, self.video(fps, clock))["count"], 2324)

    def test_reject_ambiguous_header(self):
        base = self.video()
        for changes in [{"time_base": "1001/48000"}, {"r_frame_rate": "24/1"},
                        {"duration_ts": None}, {"duration_ts": "23.0"}, {"duration_ts": -1},
                        {"duration_ts": True}, {"duration_ts": 0}, {"avg_frame_rate": "0/0"},
                        {"field_order": "tt"}, {"field_order": "unknown"}, {"field_order": None}]:
            with self.subTest(changes=changes):
                self.assertIsNone(_mxf_edit_unit_count({"format_name": "mxf"}, {**base, **changes}))
        self.assertIsNone(_mxf_edit_unit_count({"format_name": "matroska"}, base))
        missing = dict(base); missing.pop("time_base")
        self.assertIsNone(_mxf_edit_unit_count({"format_name": "mxf"}, missing))

    def test_inventory_cache_and_decode_fallback(self):
        root = ROOT / ("mxf-" + uuid.uuid4().hex); root.mkdir(parents=True)
        source = root / "source.mxf"; source.write_bytes(b"fixture")
        probe = {"streams": [self.video()], "format": {"format_name": "mxf"}}
        with patch.dict(os.environ, {"PROXYMITY_EVIDENCE_CACHE": str(root / "cache")}):
            with patch("proxymity.preflight.ffprobe", return_value=probe) as read, patch("proxymity.preflight.run_json") as decode:
                one = inventory_one({"path": str(source)}); two = inventory_one({"path": str(source)})
                self.assertEqual(one["video"]["frame_count"], 2324)
                self.assertEqual(one["video"]["frame_count_evidence"]["method"], "mxf_edit_unit_header")
                self.assertEqual(one, two); self.assertEqual(read.call_count, 1); decode.assert_not_called()
                cache = json.loads(next((root / "cache").glob("*.json")).read_text(encoding="utf-8"))
                self.assertEqual(cache["values"]["mxf_edit_unit_frame_count_v1"]["count"], 2324)
            other = root / "other.mxf"; other.write_bytes(b"other")
            probe["streams"][0]["time_base"] = "1/48000"
            with patch("proxymity.preflight.ffprobe", return_value=probe), patch("proxymity.preflight.run_json", return_value={"streams": [{"nb_read_frames": "20"}]}) as decode:
                result = inventory_one({"path": str(other)})
                self.assertEqual(result["video"]["frame_count"], 20)
                self.assertEqual(result["video"]["frame_count_evidence"]["method"], "decoded_frame_count")
                decode.assert_called_once()
