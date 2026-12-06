import unittest

from proxymity.audioplan import plan_audio
from proxymity.common import StageError


class MappingPlanTests(unittest.TestCase):
    def setUp(self):
        self.clip = {
            "clip_id": "test", "original_embedded_audio_channel_count": 4,
            "video": {"duration_seconds": 10},
            "mapping_snapshots": {"source_media_pool": {"slots": [
                {"output_slot": 1, "input_id": "boom", "channel": 1, "linked_input_index": 5},
                {"output_slot": 2, "input_id": "lav", "channel": 1, "linked_input_index": 6},
            ]}, "selected_timeline_override": None},
        }
        self.inputs = [
            {"input_id": "original", "path": "/original.mxf", "channel_count": 4, "duration_seconds": 10, "linked_input_index": 1, "sample_rate": 48000, "offset": {"unit": "samples", "numerator": 0, "sample_rate": 48000}},
            {"input_id": "boom", "path": "/external1.wav", "channel_count": 1, "duration_seconds": 10, "linked_input_index": 5, "offset": {"unit": "rational_seconds", "numerator": 0, "denominator": 1}},
            {"input_id": "lav", "path": "/external2.wav", "channel_count": 1, "duration_seconds": 10, "linked_input_index": 6, "offset": {"unit": "rational_seconds", "numerator": 0, "denominator": 1}},
        ]

    def test_four_original_outputs_keep_unchanged_slots_and_external_indexes(self):
        plan = plan_audio(self.clip, self.inputs)
        self.assertEqual(plan["status"], "planned")
        self.assertEqual(plan["original_embedded_channel_count"], 4)
        self.assertEqual(plan["external_linked_input_count"], 2)
        self.assertEqual([(s["input_id"], s["channel"]) for s in plan["slots"]], [("boom", 1), ("lav", 1), ("original", 3), ("original", 4)])
        self.assertEqual([plan["slots"][0]["linked_input_index"], plan["slots"][1]["linked_input_index"]], [5, 6])
        self.assertEqual([s["mapping_kind"] for s in plan["slots"]], ["explicit_user_remap", "explicit_user_remap", "identity_fallback", "identity_fallback"])
        self.assertEqual(len(plan["slots"]), 4)

    def test_explicit_user_mapping_beats_profile_and_snapshots_stay_separate(self):
        profile = {"preview_approved": True, "verified_roles": {"boom": "boom", "lav": "lav"}, "slots": [
            {"output_slot": 1, "input_id": "lav", "channel": 1, "role": "lav"},
            {"output_slot": 2, "input_id": "boom", "channel": 1, "role": "boom"},
        ]}
        plan = plan_audio(self.clip, self.inputs, known_profile=profile)
        self.assertEqual([s["input_id"] for s in plan["slots"][:2]], ["boom", "lav"])
        self.assertEqual(plan["mapping_snapshots"]["selected_timeline_override"], None)

    def test_unverified_profile_role_blocks_instead_of_guessing(self):
        profile = {"preview_approved": True, "verified_roles": {"boom": "boom"}, "slots": [
            {"output_slot": 1, "input_id": "boom", "channel": 1, "role": "lav"}
        ]}
        plan = plan_audio(self.clip, self.inputs, known_profile=profile)
        self.assertEqual(plan["status"], "blocked")
        self.assertTrue(any("matching verified input role" in x for x in plan["blockers"]))

    def test_mapping_conflict_is_separately_reported_and_blocks(self):
        self.clip["mapping_snapshots"]["selected_timeline_override"] = {"slots": [
            {"output_slot": 1, "input_id": "lav", "channel": 1, "linked_input_index": 6}
        ]}
        plan = plan_audio(self.clip, self.inputs)
        self.assertEqual(plan["snapshot_status"]["conflicting_slots"], [1])
        self.assertEqual(plan["status"], "blocked")
        self.assertTrue(any("snapshots conflict" in x for x in plan["blockers"]))

    def test_explicit_context_resolves_conflict_but_both_snapshots_are_kept(self):
        self.clip["mapping_snapshots"]["selected_timeline_override"] = {"slots": [
            {"output_slot": 1, "input_id": "lav", "channel": 1, "linked_input_index": 6}
        ]}
        plan = plan_audio(self.clip, self.inputs, effective_context="selected_timeline_override")
        self.assertEqual(plan["status"], "planned")
        self.assertEqual(plan["slots"][0]["input_id"], "lav")
        self.assertTrue(plan["snapshot_status"]["variant_choice_explicit"])
        self.assertEqual(plan["snapshot_status"]["conflicting_slots"], [1])
        self.assertEqual(plan["mapping_snapshots"]["source_media_pool"]["slots"][0]["input_id"], "boom")

    def test_external_missing_offset_blocks(self):
        inputs = [dict(x) for x in self.inputs]
        inputs[1].pop("offset")
        plan = plan_audio(self.clip, inputs)
        self.assertEqual(plan["status"], "blocked")
        self.assertTrue(any("offset is missing" in x for x in plan["blockers"]))

    def test_out_of_range_mapping_blocks_in_every_snapshot(self):
        for context in (None, "source_media_pool", "selected_timeline_override"):
            clip = {**self.clip, "mapping_snapshots": {"source_media_pool": {"slots": [{"output_slot": 5, "input_id": "boom", "channel": 1}]}, "selected_timeline_override": None}}
            with self.assertRaisesRegex(StageError, "exceeds original channel count"):
                plan_audio(clip, self.inputs, effective_context=context)

    def test_positive_resolve_offset_skips_into_the_recording(self):
        # Real data (4 Monument clips, checked by correlating camera sound with the recorder files): the recording is read at clip time + offset,
        # so a positive offset means it began BEFORE the clip and its first offset seconds are skipped, with full coverage from clip start.
        inputs = [dict(x) for x in self.inputs]
        inputs[1] = {**inputs[1], "offset": {"unit": "rational_seconds", "numerator": 3, "denominator": 1}, "duration_seconds": 20}
        slot = plan_audio(self.clip, inputs)["slots"][0]
        self.assertEqual(slot["coverage_seconds"], {"start": 0.0, "end": 10.0, "total": 10.0})
        self.assertEqual(slot["fallback_gaps"], [])
        self.assertEqual(slot["source_start_seconds"], 3.0)

    def test_positive_offset_recording_that_ends_early_falls_back_at_the_end(self):
        inputs = [dict(x) for x in self.inputs]
        inputs[1] = {**inputs[1], "offset": {"unit": "rational_seconds", "numerator": 3, "denominator": 1}, "duration_seconds": 8}
        slot = plan_audio(self.clip, inputs)["slots"][0]
        self.assertEqual(slot["coverage_seconds"]["end"], 5.0)   # recording time 8 s is clip time 5 s
        self.assertEqual(slot["fallback_gaps"], [{"start_seconds": 5.0, "end_seconds": 10.0, "fallback": "camera_audio"}])

    def test_negative_resolve_offset_starts_after_the_clip_start(self):
        inputs = [dict(x) for x in self.inputs]
        inputs[1] = {**inputs[1], "offset": {"unit": "rational_seconds", "numerator": -2, "denominator": 1}, "duration_seconds": 20}
        slot = plan_audio(self.clip, inputs)["slots"][0]
        self.assertEqual(slot["coverage_seconds"]["start"], 2.0)
        self.assertEqual(slot["fallback_gaps"], [{"start_seconds": 0.0, "end_seconds": 2.0, "fallback": "camera_audio"}])
        self.assertEqual(slot["source_start_seconds"], 0.0)

    def test_clamps_coverage_for_external_wholly_after_video(self):
        inputs = [dict(x) for x in self.inputs]
        inputs[1] = {**inputs[1], "offset": {"unit": "rational_seconds", "numerator": -20, "denominator": 1}, "duration_seconds": 2}
        plan = plan_audio(self.clip, inputs)
        self.assertEqual(plan["slots"][0]["coverage_seconds"], {"start": 10.0, "end": 10.0, "total": 0.0})
        self.assertEqual(plan["slots"][0]["fallback_gaps"], [{"start_seconds": 0.0, "end_seconds": 10.0, "fallback": "camera_audio"}])

    def test_video_only_zero_audio_plan_is_valid(self):
        clip = {"clip_id": "silent", "original_embedded_audio_channel_count": 0, "video": {"duration_seconds": 2}, "mapping_snapshots": {"source_media_pool": None, "selected_timeline_override": None}}
        plan = plan_audio(clip, [])
        self.assertEqual(plan["status"], "planned")
        self.assertEqual(plan["slots"], [])

    def test_partial_external_coverage_falls_back_without_truncating_duration(self):
        inputs = [dict(x) for x in self.inputs]
        inputs[1]["duration_seconds"] = 6
        plan = plan_audio(self.clip, inputs)
        self.assertEqual(plan["slots"][0]["coverage_seconds"]["end"], 6.0)
        self.assertEqual(plan["slots"][0]["fallback_gaps"], [{"start_seconds": 6.0, "end_seconds": 10.0, "fallback": "camera_audio"}])
        self.assertEqual(self.clip["video"]["duration_seconds"], 10)

    def test_missing_mapped_input_blocks_clip_and_unknown_offset_units_block(self):
        missing = plan_audio(self.clip, [x for x in self.inputs if x["input_id"] != "boom"])
        self.assertEqual(missing["status"], "blocked")
        unknown = [dict(x) for x in self.inputs]
        unknown[1]["offset"] = {"unit": "frames", "numerator": 2, "denominator": 24}
        blocked = plan_audio(self.clip, unknown)
        self.assertEqual(blocked["status"], "blocked")
        self.assertTrue(any("offset unit" in x for x in blocked["blockers"]))

    def test_unknown_input_names_do_not_trigger_automapping_and_plan_is_deterministic(self):
        clip = {**self.clip, "mapping_snapshots": {"source_media_pool": None, "selected_timeline_override": None}}
        first = plan_audio(clip, self.inputs)
        second = plan_audio(clip, self.inputs)
        self.assertEqual(first["plan_hash"], second["plan_hash"])
        self.assertEqual([s["input_id"] for s in first["slots"]], ["original"] * 4)


if __name__ == "__main__":
    unittest.main()
