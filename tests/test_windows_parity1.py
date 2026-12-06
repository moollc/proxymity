"""Windows readiness, parity push phase 1 (WINDOWS-AUDIT 2 backend half, 3, 4, 5, 6, 7, 10, 11). Simulated on any Mac: no PC is needed,
and nothing here proves what only a real Windows PC can show (antivirus holds, Resolve's fusionscript.dll, the Windows speech voice)."""
import ast
import errno
import importlib
import importlib.util
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from proxymity import encode, hwdecode, osdeps
from proxymity.common import StageError

ROOT = Path(__file__).resolve().parents[1]           # the proxymity/ folder (the package root)
INSTALLER = ROOT / "installer-windows"


def _load_installer(name: str):
    path = INSTALLER / f"{name}.py"
    spec = importlib.util.spec_from_file_location("installer_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SharedPublisher(unittest.TestCase):
    """WINDOWS-AUDIT 3: proxies and reels now publish through osdeps.publish_exclusive, with a bounded retry for Windows locks."""

    def test_link_when_the_drive_allows_and_the_partial_stays_as_evidence(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "p").write_bytes(b"x")
            self.assertEqual(osdeps.publish_exclusive(d / "p", d / "f", move_fallback=True), "link")
            self.assertTrue((d / "p").exists() and (d / "f").exists())

    def test_exfat_style_failure_moves_the_partial_as_before(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "p").write_bytes(b"proxy")
            with mock.patch.object(os, "link", side_effect=OSError(errno.ENOTSUP, "Operation not supported")):
                self.assertEqual(osdeps.publish_exclusive(d / "p", d / "f", move_fallback=True), "rename")
            self.assertEqual((d / "f").read_bytes(), b"proxy")
            self.assertFalse((d / "p").exists())            # moved, so no second copy of a big file is written

    def test_report_publisher_default_still_copies_and_keeps_the_staged_file(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "s").write_bytes(b"report")
            with mock.patch.object(os, "link", side_effect=OSError(errno.ENOTSUP, "no links")):
                self.assertEqual(osdeps.publish_exclusive(d / "s", d / "r"), "copy")
            self.assertTrue((d / "s").exists())

    def test_move_fallback_never_replaces_an_existing_file(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "p").write_bytes(b"new")
            (d / "f").write_bytes(b"old")
            with mock.patch.object(os, "link", side_effect=OSError(errno.ENOTSUP, "no links")), \
                    self.assertRaises(FileExistsError):
                osdeps.publish_exclusive(d / "p", d / "f", move_fallback=True)
            self.assertEqual((d / "f").read_bytes(), b"old")
            self.assertTrue((d / "p").exists())

    def test_windows_retries_a_held_file_then_publishes(self):
        real_link = os.link
        calls = []

        def held_twice(src, dst, *a, **k):
            calls.append(1)
            if len(calls) <= 2:
                raise PermissionError(errno.EACCES, "The process cannot access the file", str(src))
            return real_link(src, dst, *a, **k)

        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(osdeps, "IS_WINDOWS", True), \
                mock.patch.object(osdeps.time, "sleep") as sleep, \
                mock.patch.object(os, "link", side_effect=held_twice):
            d = Path(d)
            (d / "p").write_bytes(b"v")
            self.assertEqual(osdeps.publish_exclusive(d / "p", d / "f", move_fallback=True), "link")
            self.assertEqual(len(calls), 3)
            self.assertEqual(sleep.call_count, 2)
            self.assertEqual((d / "f").read_bytes(), b"v")

    def test_windows_gives_up_after_a_bounded_number_of_attempts_and_keeps_the_partial(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(osdeps, "IS_WINDOWS", True), \
                mock.patch.object(osdeps.time, "sleep"), \
                mock.patch.object(os, "link", side_effect=PermissionError(errno.EACCES, "held")) as link:
            d = Path(d)
            (d / "p").write_bytes(b"v")
            with self.assertRaises(PermissionError):
                osdeps.publish_exclusive(d / "p", d / "f", move_fallback=True)
            self.assertEqual(link.call_count, osdeps.PUBLISH_ATTEMPTS)
            self.assertFalse((d / "f").exists())
            self.assertTrue((d / "p").exists())

    def test_other_platforms_do_not_retry(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(osdeps, "IS_WINDOWS", False), \
                mock.patch.object(os, "link", side_effect=PermissionError(errno.EACCES, "denied")) as link:
            d = Path(d)
            (d / "p").write_bytes(b"v")
            with self.assertRaises(PermissionError):
                osdeps.publish_exclusive(d / "p", d / "f", move_fallback=True)
            self.assertEqual(link.call_count, 1)

    def test_retry_never_replaces_and_does_not_retry_an_existing_name(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(osdeps, "IS_WINDOWS", True), \
                mock.patch.object(osdeps.time, "sleep"), \
                mock.patch.object(os, "link", side_effect=FileExistsError(errno.EEXIST, "exists")) as link:
            d = Path(d)
            (d / "p").write_bytes(b"new")
            (d / "f").write_bytes(b"old")
            with self.assertRaises(FileExistsError):
                osdeps.publish_exclusive(d / "p", d / "f", move_fallback=True)
            self.assertEqual(link.call_count, 1)
            self.assertEqual((d / "f").read_bytes(), b"old")


class ProxyPublisherIsTheShared(unittest.TestCase):
    def test_publish_no_replace_calls_the_shared_publisher_in_move_mode(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "p").write_bytes(b"v")
            real = osdeps.publish_exclusive
            with mock.patch.object(osdeps, "publish_exclusive", wraps=real) as shared:
                self.assertEqual(encode.publish_no_replace(d / "p", d / "f"), "link")
            shared.assert_called_once()
            self.assertIs(shared.call_args.kwargs.get("move_fallback"), True)

    def test_publish_no_replace_maps_failures_to_stage_error(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "p").write_bytes(b"v")
            (d / "f").write_bytes(b"old")
            with self.assertRaises(StageError):
                encode.publish_no_replace(d / "p", d / "f")
            (d / "g").write_bytes(b"x")
            with mock.patch.object(os, "link", side_effect=OSError(errno.EIO, "I/O error")), self.assertRaises(StageError):
                encode.publish_no_replace(d / "g", d / "h")
            self.assertFalse((d / "h").exists())
            self.assertEqual((d / "f").read_bytes(), b"old")


class HardwareDecodeSupport(unittest.TestCase):
    """WINDOWS-AUDIT 2 (backend half): the state says whether hardware decode exists on this computer, with the reason."""

    def test_mac_is_available(self):
        with mock.patch("sys.platform", "darwin"):
            self.assertEqual(hwdecode.support(), {"available": True, "why": ""})

    def test_windows_is_not_available_and_says_why(self):
        with mock.patch("sys.platform", "win32"):
            self.assertEqual(hwdecode.support(), {"available": False, "why": "Not on Windows yet"})

    def test_plan_still_refuses_on_windows(self):
        with mock.patch("sys.platform", "win32"):
            self.assertFalse(hwdecode.plan({"spec": {"clip": {}}}, runner=lambda *a: [])["use"])


class EditorialResolveFolder(unittest.TestCase):
    """WINDOWS-AUDIT 4: the editorial CLI finds Resolve's module folder through osdeps, like the app does."""

    def _run(self, env_extra: dict, code: str) -> str:
        env = {k: v for k, v in os.environ.items() if k != "PROXYMITY_RESOLVE_MODULES"}
        env.update(env_extra)
        env["PYTHONPATH"] = str(ROOT)
        out = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.strip()

    def test_the_launcher_folder_is_used(self):
        with tempfile.TemporaryDirectory() as d:
            modules = str(Path(d) / "Modules")
            got = self._run({"PROXYMITY_RESOLVE_MODULES": modules}, "from proxymity.editorial import resolve_lib as r; print(r.MODULES_PATH)")
            self.assertEqual(got, modules)

    def test_without_the_launcher_it_is_the_same_folder_the_app_uses(self):
        got = self._run({}, "from proxymity import osdeps; from proxymity.editorial import resolve_lib as r; "
                            "print(r.MODULES_PATH == osdeps.resolve_modules())")
        self.assertEqual(got, "True")


class EditorialStillsFolder(unittest.TestCase):
    """WINDOWS-AUDIT 10: the stills folder is the temp folder on Windows, /tmp on the Mac as before."""

    def _import_viewer(self, windows: bool):
        pil = types.ModuleType("PIL")
        image, draw = types.ModuleType("PIL.Image"), types.ModuleType("PIL.ImageDraw")
        pil.Image, pil.ImageDraw = image, draw
        lib = types.ModuleType("proxymity.editorial.resolve_lib")   # stands in for the real one, so no Resolve setup runs here
        lib.get_timeline = lambda name: None
        sys.modules.pop("proxymity.editorial.resolve_viewer", None)
        stubs = {"PIL": pil, "PIL.Image": image, "PIL.ImageDraw": draw, "proxymity.editorial.resolve_lib": lib}
        with mock.patch.dict(sys.modules, stubs), mock.patch.object(osdeps, "IS_WINDOWS", windows):
            return importlib.import_module("proxymity.editorial.resolve_viewer")

    def test_windows_uses_the_temp_folder(self):
        viewer = self._import_viewer(windows=True)
        self.assertEqual(viewer.DEFAULT_OUT, Path(tempfile.gettempdir()) / "resolve-stills")

    def test_mac_keeps_tmp(self):
        viewer = self._import_viewer(windows=False)
        self.assertEqual(viewer.DEFAULT_OUT, Path("/tmp/resolve-stills"))


class MusicCutFfmpegFallback(unittest.TestCase):
    """WINDOWS-AUDIT 11: the fallback looks in osdeps.tool_dirs(), not a fixed Homebrew path."""

    def _load(self):
        stubs = {"numpy": types.ModuleType("numpy"), "soundfile": types.ModuleType("soundfile")}
        sys.modules.pop("proxymity.editorial.resolve_music_cut", None)
        with mock.patch.dict(sys.modules, stubs):
            return importlib.import_module("proxymity.editorial.resolve_music_cut")

    def test_no_homebrew_path_is_left_in_the_file(self):
        text = (ROOT / "proxymity" / "editorial" / "resolve_music_cut.py").read_text(encoding="utf-8")
        self.assertNotIn("/opt/homebrew", text)

    def test_windows_has_no_fallback_folder_and_fails_clearly(self):
        cut = self._load()
        with mock.patch.object(cut, "sf") as sf, mock.patch.object(cut.shutil, "which", return_value=None), \
                mock.patch.object(osdeps, "tool_dirs", return_value=[]):
            sf.read.side_effect = RuntimeError("unreadable container")
            with self.assertRaises(RuntimeError) as ctx:
                cut._load_audio_stereo(str(ROOT / "missing.mov"))
            self.assertIn("ffmpeg is not available", str(ctx.exception))

    def test_a_tool_folder_copy_of_ffmpeg_is_used_when_the_path_has_none(self):
        cut = self._load()
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "ffmpeg").write_bytes(b"")
            sentinel = RuntimeError("stop after the choice")
            with mock.patch.object(cut, "sf") as sf, mock.patch.object(cut.shutil, "which", return_value=None), \
                    mock.patch.object(osdeps, "tool_dirs", return_value=[d]), \
                    mock.patch.object(cut.subprocess, "run", side_effect=sentinel) as run, \
                    mock.patch.object(cut.tempfile, "NamedTemporaryFile"):
                sf.read.side_effect = RuntimeError("unreadable container")
                with self.assertRaises(RuntimeError) as ctx:
                    cut._load_audio_stereo(str(ROOT / "missing.mov"))
            self.assertIs(ctx.exception, sentinel)
            self.assertEqual(run.call_args.args[0][0], str(Path(d) / "ffmpeg"))


class InstallerResolveCheck(unittest.TestCase):
    """WINDOWS-AUDIT 5: a Resolve scripting import check that never fails the install."""

    def test_a_failed_import_is_reported_in_one_line_and_is_not_fatal(self):
        install = _load_installer("install")
        failed = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="Traceback...\nImportError: DLL load failed\n")
        with mock.patch.object(install.subprocess, "run", return_value=failed), mock.patch.object(install, "_log_path", None):
            reason = install.resolve_check(Path("venv"), Path("app"), "modules")
        self.assertEqual(reason, "ImportError: DLL load failed")

    def test_a_working_import_reports_nothing(self):
        install = _load_installer("install")
        ok = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with mock.patch.object(install.subprocess, "run", return_value=ok), mock.patch.object(install, "_log_path", None):
            self.assertEqual(install.resolve_check(Path("venv"), Path("app"), "modules"), "")

    def test_python_311_or_newer_is_still_accepted(self):
        install = _load_installer("install")
        self.assertIn("py < (3, 11)", (INSTALLER / "install.py").read_text(encoding="utf-8"))
        self.assertTrue(callable(install.resolve_check))


class LauncherCachesAndReadme(unittest.TestCase):
    """WINDOWS-AUDIT 6: the evidence and hardware-decode caches live in the data folder, which an upgrade keeps."""

    def test_the_rendered_launcher_points_both_caches_into_data(self):
        install = _load_installer("install")
        values = {"@PREFIX@": "P", "@APP@": "P\\app", "@PYTHON@": "P\\venv\\python.exe", "@DATA@": "P\\data", "@MODULES@": "M", "@FFDIR@": ""}
        text = install.render_launcher(INSTALLER / "launcher.py.in", values)
        ast.parse(text)
        self.assertIn("PROXYMITY_EVIDENCE_CACHE", text)
        self.assertIn("PROXYMITY_HWCACHE", text)
        self.assertIn("os.path.join(DATA, \"cache\"", text)

    def test_the_readme_says_what_upgrades_leave_behind_and_the_voice(self):
        readme = (INSTALLER / "README.txt").read_text(encoding="utf-8")
        self.assertIn("app.old-<date>", readme)
        self.assertIn("venv.old-<date>", readme)
        self.assertIn("default Windows voice", readme)


if __name__ == "__main__":
    unittest.main()
