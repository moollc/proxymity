"""Unit and integration QA tests for Proxymity burn-in and clean-picture verification."""
from __future__ import annotations

import subprocess
import unittest
import uuid
from pathlib import Path

from proxymity.encode import build_job, run_job
from proxymity.formats import DEFAULT_FORMAT
from proxymity.production import iter_production_specs
from proxymity.qa import verify_production_job

from tests.repo_layout import checkout_root

FIXTURES = checkout_root() / 'tests' / 'fixtures' / '_scratch'


def _make_source(dst: Path, width: int = 960, height: int = 540, frames: int = 6) -> Path:
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate=24:duration={frames / 24:.4f}",
        "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=mono:d={frames / 24:.4f}",
        "-frames:v", str(frames), "-c:v", "prores_ks", "-profile:v", "0", "-pix_fmt", "yuv422p10le",
        "-c:a", "pcm_s16le", "-timecode", "01:00:00:00",
        str(dst),
    ]
    subprocess.run(cmd, check=True)
    return dst


def _make_job(src: Path, out_dir: Path, style: str, *, show_name=True, show_tc=True, show_frame=True, show_rate=True, show_res=False, custom="") -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    run_dir = out_dir.parent / (out_dir.name + "_run")
    run_dir.mkdir(parents=True, exist_ok=True)
    clip = {
        "clip_id": "clip-1",
        "name": "A001C001_261114.mov",
        "path": str(src),
        "display_name": "A001C001_261114.mov",
        "source_index": 0,
        "video": {
            "width": 960,
            "height": 540,
            "stored_fps": {"numerator": 24, "denominator": 1},
            "frame_count": 6,
            "drop_frame": False,
        },
        "timecode": "01:00:00:00",
        "audio_streams": [{"channels": 1, "sample_rate": 48000}],
        "original_embedded_audio_channel_count": 1,
        "audio_mapping": {
            "embedded_audio_channels": 1,
            "slots": [{"slot_index": 1, "channel_index": 1}],
        },
    }
    specs = list(iter_production_specs(
        {"project_id": "test-project", "clips": [clip]},
        str(out_dir),
        str(run_dir),
        {"24p": 7777, "60p": 9999},
        fmt=DEFAULT_FORMAT,
        scale_divisor=2,
        burnin_style=style,
        burnin_filename=show_name,
        burnin_timecode=show_tc,
        burnin_frame=show_frame,
        burnin_rate=show_rate,
        burnin_res=show_res,
        burnin_custom=custom,
    ))
    return build_job(specs[0])


class BurninQATests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = FIXTURES / ("burnin-qa-" + uuid.uuid4().hex[:8])
        cls.src_dir = cls.work / "src"
        cls.src_dir.mkdir(parents=True, exist_ok=True)
        cls.src = _make_source(cls.src_dir / "source.mov")

    def test_classic_dailies_and_clean_picture_qa(self):
        # 1. Classic PASS
        classic_dir = self.work / "out_classic"
        classic_job = _make_job(self.src, classic_dir, "classic")
        res_classic = run_job(classic_job, classic_dir / "run")["qa"]
        self.assertEqual(res_classic["status"], "PASS", res_classic.get("errors"))
        self.assertEqual(res_classic["burn_in"]["style"], "classic")
        self.assertEqual(len(res_classic["burn_in"]["samples"]), 3)

        # 2. Dailies with all fields PASS
        dailies_dir = self.work / "out_dailies"
        dailies_job = _make_job(self.src, dailies_dir, "dailies", show_res=True, custom="UNIT QA")
        res_dailies = run_job(dailies_job, dailies_dir / "run")["qa"]
        self.assertEqual(res_dailies["status"], "PASS", res_dailies.get("errors"))
        self.assertEqual(res_dailies["burn_in"]["style"], "dailies")
        for fid in ("clip_name", "source_tc", "source_frame", "frame_rate", "resolution", "custom"):
            self.assertIn(fid, res_dailies["burn_in"]["fields"])
        for sample in res_dailies["burn_in"]["samples"]:
            for fid, st in sample["fields"].items():
                self.assertGreaterEqual(st["ncc"], 0.5, (sample["sample"], fid, st))
                self.assertGreaterEqual(st["contrast"], 40.0, (sample["sample"], fid, st))

        # 3. Clean picture PASS
        clean_dir = self.work / "out_clean"
        clean_job = _make_job(
            self.src, clean_dir, "dailies",
            show_name=False, show_tc=False, show_frame=False, show_rate=False, show_res=False, custom="",
        )
        res_clean = run_job(clean_job, clean_dir / "run")["qa"]
        self.assertEqual(res_clean["status"], "PASS", res_clean.get("errors"))
        self.assertEqual(res_clean["burn_in"]["fields"], [])
        self.assertTrue(all(s.get("clean") == "not detected" for s in res_clean["burn_in"]["samples"]))

        # 4. Negative: QA expects burn-in on clean picture -> FAIL naming burn-in, frame, field
        bad_missing = dict(
            clean_job, partial_path=clean_job["final_path"],
            show_burnin_filename=True, show_burnin_timecode=True, show_burnin_frame=True, show_burnin_rate=True,
        )
        res_missing = verify_production_job(bad_missing)
        self.assertEqual(res_missing["status"], "FAIL")
        joined = " | ".join(res_missing["errors"])
        self.assertIn("burn-in", joined)
        self.assertIn("head", joined)
        self.assertIn("clip_name", joined)

        # 5. Negative: QA expects clean picture on burned-in dailies -> FAIL naming burn-in, frame, field, clean="overlay detected"
        bad_unexpected = dict(
            dailies_job, partial_path=dailies_job["final_path"],
            show_burnin_filename=False, show_burnin_timecode=False, show_burnin_frame=False,
            show_burnin_rate=False, show_burnin_res=False, burnin_custom="",
        )
        res_unexpected = verify_production_job(bad_unexpected)
        self.assertEqual(res_unexpected["status"], "FAIL")
        joined_u = " | ".join(res_unexpected["errors"])
        self.assertIn("burn-in", joined_u)
        self.assertIn("head", joined_u)
        self.assertIn("unexpected overlay detected", joined_u)
        self.assertTrue(all(s.get("clean") == "overlay detected" for s in res_unexpected["burn_in"]["samples"]))

        # 6. Negative: Classic strip with missing timecode must FAIL naming source_tc
        classic_no_tc_dir = self.work / "out_classic_notc"
        classic_no_tc_job = _make_job(self.src, classic_no_tc_dir, "classic", show_name=True, show_tc=False)
        run_job(classic_no_tc_job, classic_no_tc_dir / "run")
        bad_tc = dict(classic_no_tc_job, partial_path=classic_no_tc_job["final_path"], show_burnin_timecode=True)
        res_bad_tc = verify_production_job(bad_tc)
        self.assertEqual(res_bad_tc["status"], "FAIL")
        self.assertIn("source_tc", " | ".join(res_bad_tc["errors"]))

        # 7. Negative: White frame under missing text must FAIL QA (zero variance/contrast)
        white_src = _make_source(self.src_dir / "white.mov")
        subprocess.run([
            "ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=white:s=480x270:r=24:d=0.25",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=0.25",
            "-frames:v", "6", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "1", "-c:a", "pcm_s16le",
            "-timecode", "01:00:00:00", str(white_src),
        ], check=True)
        bad_white = dict(classic_no_tc_job, partial_path=str(white_src), output_size=[480, 270], show_burnin_timecode=True)
        res_white = verify_production_job(bad_white)
        self.assertEqual(res_white["status"], "FAIL")
        self.assertIn("source_tc", " | ".join(res_white["errors"]))

        # 8. Cancel skips burn-in QA cleanly
        from proxymity.qa import _verify_burnin_production
        from fractions import Fraction
        cancel_flag = self.work / "cancel.flag"
        cancel_flag.write_text("1", encoding="utf-8")
        cancel_errs: list[str] = []
        cancel_out = _verify_burnin_production(
            dict(classic_job, partial_path=classic_job["final_path"], cancel_file=str(cancel_flag)),
            Path(classic_job["final_path"]), (480, 270), Fraction(24, 1), 6, cancel_errs,
        )
        self.assertTrue(cancel_out.get("cancelled"))
        self.assertEqual(cancel_out.get("status"), "cancelled")
        self.assertEqual(cancel_errs, [])

    def test_wrong_timecode_fails_in_all_styles_and_reports_read(self) -> None:
        for style in ("classic", "dailies", "resolve_like"):
            out_dir = self.work / f"wtc_{style}"
            job = _make_job(
                self.src, out_dir, style,
                show_name=False, show_tc=True, show_frame=False, show_rate=False,
            )
            run_job(job, out_dir / "run")

            good = verify_production_job(dict(job, partial_path=job["final_path"]))
            self.assertEqual(good["status"], "PASS", (style, good))
            expected_tc = "TC 01:00:00:00" if style in ("classic", "dailies") else "01:00:00:00"
            self.assertEqual(good["burn_in"]["samples"][0]["fields"]["source_tc"]["read"], expected_tc)

            for label, wrong_tc in (
                ("hour", "02:00:00:00"),
                ("1_sec", "01:00:01:00"),
                ("1_frame", "01:00:00:01"),
            ):
                bad_job = dict(job, partial_path=job["final_path"], timecode=wrong_tc)
                bad = verify_production_job(bad_job)
                self.assertEqual(bad["status"], "FAIL", (style, label, bad))
                joined = " | ".join(bad["errors"])
                self.assertIn("source_tc", joined)
                self.assertIn("mismatch", joined)
                self.assertEqual(
                    bad["burn_in"]["samples"][0]["fields"]["source_tc"]["read"],
                    expected_tc,
                )

    def test_drop_frame_semicolon_passes_and_reports_read(self) -> None:
        df_src = self.src_dir / "df.mov"
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc2=size=960x540:rate=30000/1001:duration=0.2002",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=0.2002",
            "-frames:v", "6", "-c:v", "prores_ks", "-profile:v", "0", "-pix_fmt", "yuv422p10le",
            "-c:a", "pcm_s16le", "-timecode", "01:00:00;00",
            str(df_src),
        ], check=True)
        out_dir = self.work / "df_dailies"
        out_dir.mkdir(parents=True, exist_ok=True)
        run_dir = out_dir.parent / (out_dir.name + "_run")
        run_dir.mkdir(parents=True, exist_ok=True)
        clip = {
            "clip_id": "clip-df",
            "name": "DF_2997.mov",
            "path": str(df_src),
            "display_name": "DF_2997.mov",
            "source_index": 0,
            "video": {
                "width": 960,
                "height": 540,
                "stored_fps": {"numerator": 30000, "denominator": 1001},
                "frame_count": 6,
                "drop_frame": True,
            },
            "timecode": "01:00:00;00",
            "audio_streams": [{"channels": 1, "sample_rate": 48000}],
            "original_embedded_audio_channel_count": 1,
            "audio_mapping": {
                "embedded_audio_channels": 1,
                "slots": [{"slot_index": 1, "channel_index": 1}],
            },
        }
        specs = list(iter_production_specs(
            {"project_id": "test-project", "clips": [clip]},
            str(out_dir), str(run_dir), {"24p": 7777, "60p": 9999},
            fmt=DEFAULT_FORMAT, scale_divisor=2, burnin_style="dailies",
            burnin_filename=True, burnin_timecode=True, burnin_frame=True, burnin_rate=True,
        ))
        job = build_job(specs[0])
        run_job(job, out_dir / "run")
        res = verify_production_job(dict(job, partial_path=job["final_path"]))
        self.assertEqual(res["status"], "PASS", res)
        self.assertEqual(res["burn_in"]["samples"][0]["fields"]["source_tc"]["read"], "TC 01:00:00;00")

    def test_checkerboard_noise_robustness_and_one_frame_wrong(self) -> None:
        import numpy as np
        from fractions import Fraction
        from PIL import Image
        from proxymity.burnin_layout import build_overlay
        from proxymity.qa import _verify_burnin_production

        rng = np.random.default_rng(123)
        n_frames = 6
        for width, height in ((480, 270), (1024, 540)):
            for period in (8, 16, 24):
                ov = build_overlay(
                    "resolve_like", width=width, height=height, filename="MOBAY INTERVIEW0159.MXF",
                    tc="01:00:00:00", fps="24", drop=False, show_name=True, show_tc=True,
                    show_frame=True, show_rate=True, show_res=False, custom_text="",
                    source_size=(width * 4, height * 4), frame_count=n_frames,
                )
                mov_path = self.work / f"cb_{width}_{period}.mov"
                ff = subprocess.Popen(
                    [
                        "ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgba",
                        "-s", f"{width}x{height}", "-r", "24", "-i", "-",
                        "-c:v", "prores_ks", "-profile:v", "0", "-pix_fmt", "yuv422p10le", str(mov_path),
                    ],
                    stdin=subprocess.PIPE,
                )
                assert ff.stdin is not None
                yy, xx = np.mgrid[0:height, 0:width]
                for i in range(n_frames):
                    v = (((xx // period + yy // period + i) % 2) * 160 + 40).astype(np.int16)
                    noise = rng.integers(-12, 13, size=(height, width), dtype=np.int16)
                    arr = np.stack(
                        [
                            np.clip(v + noise, 0, 255).astype(np.uint8),
                            np.clip(255 - v + noise, 0, 255).astype(np.uint8),
                            np.clip((v * 3) % 256 + noise, 0, 255).astype(np.uint8),
                            np.full((height, width), 255, dtype=np.uint8),
                        ],
                        axis=-1,
                    )
                    im = Image.fromarray(arr, "RGBA")
                    ov.paste_onto(im, i)
                    ff.stdin.write(im.tobytes())
                ff.stdin.close()
                self.assertEqual(ff.wait(), 0)

                base_job = {
                    "spec": {
                        "burn_in": {
                            "layout": "resolve_like", "style": "resolve_like",
                            "filename": True, "timecode": True, "frame": True, "rate": True,
                        },
                        "clip": {"display_name": "MOBAY INTERVIEW0159.MXF"},
                    },
                    "fps": "24",
                    "drop_frame": False,
                    "source_size": (width * 4, height * 4),
                }
                good_errs: list[str] = []
                _verify_burnin_production(
                    dict(base_job, timecode="01:00:00:00"),
                    mov_path, (width, height), Fraction(24, 1), n_frames, good_errs,
                )
                self.assertEqual(good_errs, [], (width, period, good_errs))

                bad_errs: list[str] = []
                _verify_burnin_production(
                    dict(base_job, timecode="01:00:00:01"),
                    mov_path, (width, height), Fraction(24, 1), n_frames, bad_errs,
                )
                self.assertTrue(bad_errs, (width, period))
                joined = " | ".join(bad_errs)
                self.assertIn("source_tc", joined)
                self.assertIn("mismatch", joined)

        # Also verify confusable 1-frame-wrong pair ('2' vs '3', score > floor but < 0.85*best) fails
        ov2 = build_overlay(
            "resolve_like", width=480, height=270, filename="MOBAY INTERVIEW0159.MXF",
            tc="01:00:00:02", fps="24", drop=False, show_name=True, show_tc=True,
            show_frame=True, show_rate=True, show_res=False, custom_text="",
            source_size=(1920, 1080), frame_count=n_frames,
        )
        mov2 = self.work / "cb_480_16_tc2.mov"
        ff2 = subprocess.Popen(
            [
                "ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgba",
                "-s", "480x270", "-r", "24", "-i", "-",
                "-c:v", "prores_ks", "-profile:v", "0", "-pix_fmt", "yuv422p10le", str(mov2),
            ],
            stdin=subprocess.PIPE,
        )
        assert ff2.stdin is not None
        yy, xx = np.mgrid[0:270, 0:480]
        for i in range(n_frames):
            v = (((xx // 16 + yy // 16 + i) % 2) * 160 + 40).astype(np.int16)
            noise = rng.integers(-12, 13, size=(270, 480), dtype=np.int16)
            arr = np.stack(
                [
                    np.clip(v + noise, 0, 255).astype(np.uint8),
                    np.clip(255 - v + noise, 0, 255).astype(np.uint8),
                    np.clip((v * 3) % 256 + noise, 0, 255).astype(np.uint8),
                    np.full((270, 480), 255, dtype=np.uint8),
                ],
                axis=-1,
            )
            im = Image.fromarray(arr, "RGBA")
            ov2.paste_onto(im, i)
            ff2.stdin.write(im.tobytes())
        ff2.stdin.close()
        self.assertEqual(ff2.wait(), 0)
        bad2_errs: list[str] = []
        _verify_burnin_production(
            {
                "spec": {
                    "burn_in": {"layout": "resolve_like", "style": "resolve_like", "filename": True, "timecode": True, "frame": True, "rate": True},
                    "clip": {"display_name": "MOBAY INTERVIEW0159.MXF"},
                },
                "fps": "24", "drop_frame": False, "source_size": (1920, 1080), "timecode": "01:00:00:03",
            },
            mov2, (480, 270), Fraction(24, 1), n_frames, bad2_errs,
        )
        self.assertIn("head", " | ".join(bad2_errs))
        self.assertIn("mismatch", " | ".join(bad2_errs))

    def test_burnin_off_emoji_name_and_reference_error_are_not_failed(self) -> None:
        from unittest.mock import patch
        out_dir = self.work / "clean_emoji"
        job = _make_job(
            self.src, out_dir, "classic",
            show_name=False, show_tc=False, show_frame=False, show_rate=False,
        )
        run_job(job, out_dir / "run")
        emoji_job = dict(job, partial_path=job["final_path"])
        emoji_job["spec"] = dict(job["spec"], clip=dict(job["spec"]["clip"], display_name="CLIP_🎬_🔥.mov"))
        res = verify_production_job(emoji_job)
        self.assertEqual(res["status"], "PASS", res)
        self.assertEqual(res["burn_in"]["status"], "passed")
        self.assertTrue(all(s.get("clean") == "not detected" for s in res["burn_in"]["samples"]))

        # If a reference overlay raises, clean becomes "inconclusive" and proxy still passes
        with patch("proxymity.burnin_layout.build_overlay") as mock_bo:
            from proxymity.burnin_layout import build_overlay as real_bo
            def flaky_bo(layout_arg, **kwargs):
                if layout_arg == "minimal":
                    raise RuntimeError("font lacks glyph")
                return real_bo(layout_arg, **kwargs)
            mock_bo.side_effect = flaky_bo
            res_inc = verify_production_job(emoji_job)
        self.assertEqual(res_inc["status"], "PASS", res_inc)
        self.assertEqual(res_inc["burn_in"]["status"], "inconclusive")
        self.assertTrue(all(s.get("clean") == "inconclusive" for s in res_inc["burn_in"]["samples"]))

    def test_burnin_qa_exception_is_inconclusive_and_cancel_is_interrupted(self) -> None:
        from unittest.mock import patch
        from proxymity.qa import _verify_burnin_production

        out_dir = self.work / "exc_inc"
        job = _make_job(self.src, out_dir, "classic")
        run_job(job, out_dir / "run")
        with patch("proxymity.qa._decode_burnin_samples", side_effect=MemoryError("simulated OOM")):
            res = verify_production_job(dict(job, partial_path=job["final_path"]))
        self.assertEqual(res["status"], "PASS", res)
        self.assertEqual(res["burn_in"]["status"], "inconclusive")
        self.assertIn("simulated OOM", res["burn_in"]["reason"])
        self.assertTrue(res.get("burn_in_note", "").startswith("burn-in not checked:"))

        # Real run_job with cancel_file created right as burn-in QA starts -> KeyboardInterrupt & state="interrupted"
        out_cancel = self.work / "cancel_run"
        cancel_flag = self.work / "run_cancel.flag"
        job_c = _make_job(self.src, out_cancel, "classic")
        job_c["cancel_file"] = str(cancel_flag)
        real_verify_bi = _verify_burnin_production

        def cancel_on_qa(j, p, s, fps, fc, errs, user_errors=None):
            cancel_flag.write_text("stop\n", encoding="utf-8")
            return real_verify_bi(j, p, s, fps, fc, errs, user_errors=user_errors)

        with patch("proxymity.qa._verify_burnin_production", side_effect=cancel_on_qa):
            with self.assertRaises(KeyboardInterrupt):
                run_job(job_c, out_cancel / "run")
        import json
        manifest = json.loads((out_cancel / "run" / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["jobs"]["clip-1"]["state"], "interrupted")

    def test_plain_english_qa_error_reaches_run_report_and_console(self) -> None:
        from unittest.mock import patch
        from proxymity.common import StageError
        from proxymity.qa import verify_production_job as real_vpj
        from native.console_text import report_view, scrub

        out_dir = self.work / "plain_err"
        job = _make_job(
            self.src, out_dir, "resolve_like",
            show_name=False, show_tc=True, show_frame=False, show_rate=False,
        )
        # Simulate encoded proxy whose burned TC differs from expected job TC (01:00:00:00 vs 01:00:01:00)
        def wrong_tc_qa(j):
            return real_vpj(dict(j, timecode="01:00:01:00"))

        with patch("proxymity.qa.verify_production_job", side_effect=wrong_tc_qa):
            with self.assertRaises(StageError) as ctx:
                run_job(job, out_dir / "run")
        msg = str(ctx.exception)
        self.assertIn("Burn-in check failed: the source timecode in the picture at", msg)
        self.assertNotIn("ncc=", msg)
        self.assertNotIn("contrast=", msg)
        self.assertNotIn("source_tc", msg)
        view = report_view({"status": "FAIL", "error": scrub(msg), "jobs": []})
        self.assertIn("Burn-in check failed: the source timecode in the picture at", view)

    def test_seek_matches_select_and_long_clip_guard(self) -> None:
        from fractions import Fraction
        from proxymity.qa import _decode_burnin_samples, _run, _verify_burnin_production

        out_dir = self.work / "seek_check"
        job = _make_job(self.src, out_dir, "classic")
        run_job(job, out_dir / "run")
        final_p = Path(job["final_path"])
        decoded_seek, method = _decode_burnin_samples(final_p, 480, 270, Fraction(24, 1), [0, 3, 5], None)
        self.assertEqual(method, "seek")
        raw_sel = _run(["ffmpeg", "-v", "error", "-i", str(final_p), "-vf", "select='eq(n\\,0)+eq(n\\,3)+eq(n\\,5)',format=rgba", "-fps_mode", "passthrough", "-f", "rawvideo", "-"])
        fb = 480 * 270 * 4
        for pos, idx in enumerate((0, 3, 5)):
            self.assertEqual(decoded_seek[idx].tobytes(), raw_sel[pos * fb:(pos + 1) * fb])

        long_errs: list[str] = []
        long_res = _verify_burnin_production(
            dict(job, partial_path=job["final_path"]),
            final_p, (480, 270), Fraction(24, 1), 300_001, long_errs,
        )
        self.assertEqual(long_errs, [])
        self.assertEqual(long_res["status"], "inconclusive")
        self.assertEqual(long_res["reason"], "long clip, burn-in not sampled")

    def test_qa_evidence_written_to_run_folder_not_output_folder(self) -> None:
        out_dir = self.work / "clean_out"
        run_dir = self.work / "clean_run"
        job = _make_job(self.src, out_dir, "classic")
        rec = run_job(job, run_dir)
        out_entries = sorted(p.relative_to(out_dir).as_posix() for p in out_dir.rglob("*"))
        self.assertIn(Path(job["final_path"]).name, out_entries)
        self.assertFalse(any("burnin-qa" in e for e in out_entries))
        self.assertFalse(any((out_dir / e).is_dir() for e in out_entries))
        ev_dir = run_dir / "qa-evidence" / job["clip_id"]
        for name in ("head.png", "middle.png", "tail.png"):
            self.assertTrue((ev_dir / name).is_file(), ev_dir / name)
        for sample in rec["qa"]["burn_in"]["samples"]:
            self.assertTrue(Path(sample["actual_png"]).is_relative_to(ev_dir))


if __name__ == "__main__":
    unittest.main()
