"""Release packaging and dispatcher checks for the unfinished audition tool."""
import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from tests.repo_layout import mac_release_root
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from proxymity.editorial import cli  # noqa: E402
from test_install_windows_host import make_real_looking_host  # noqa: E402


class AuditionReleaseTests(unittest.TestCase):
    def test_windows_release_excludes_audition_but_keeps_dispatcher(self):
        self.assertTrue((ROOT / 'proxymity/editorial/resolve_audition.py').is_file(),
                        'fixture must contain the work-in-progress module to prove exclusion')
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            host = make_real_looking_host(base / 'host')
            result = subprocess.run(
                [sys.executable, '-I', str(ROOT / 'installer-windows/build_release_windows.py'),
                 '--version', '9.9.9', '--out', str(base / 'out'), '--host', str(host)],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            with zipfile.ZipFile(base / 'out/Proxymity-9.9.9-Windows-x64.zip') as zf:
                names = zf.namelist()
                licences = zf.read('Proxymity-9.9.9/LICENSES.txt')
                self.assertNotIn(b'Apache License', licences)
                self.assertFalse(any('/THIRD_PARTY/' in n for n in names))
                self.assertFalse(any(n.endswith('/resolve_music_cut.py') for n in names))
                self.assertTrue(any(n.endswith('/bootstrap.ps1') for n in names))
                self.assertTrue(any(n.endswith('/START HERE - if Windows blocks the installer.txt') for n in names))
                self.assertFalse(any('mcp' in n.lower() for n in names))
                self.assertTrue(licences.startswith(b'No MCP server is shipped'))
                credits_md = zf.read('Proxymity-9.9.9/CREDITS.md').lower()
                self.assertNotIn(b'mcp server', credits_md)
                self.assertNotIn(b'apache license', credits_md)
                self.assertNotIn(b'mcp-servers', zf.read('Proxymity-9.9.9/app/proxymity/osdeps.py').lower())
            self.assertTrue(any(n.endswith('/app/proxymity/editorial/cli.py') for n in names), names)
            self.assertFalse(any(n.endswith('/app/proxymity/editorial/resolve_audition.py') for n in names), names)

    def test_both_builders_exclude_logs_and_backup_files_from_copied_inputs(self):
        import importlib.util
        import shutil
        def load(name, path):
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
        rel = mac_release_root()
        if rel is None:
            self.skipTest('Mac installer tree not in this checkout')
        mac = load('mac_release_filter_r2a', rel / 'installer/build_release.py')
        win = load('win_release_filter_r2a', ROOT / 'installer-windows/build_release_windows.py')
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src = base / 'input'; (src / 'nested').mkdir(parents=True)
            for name in ('keep.py', 'secret.log', 'trace.LOG', 'data.before-x'):
                (src / name).write_text('synthetic')
                (src / 'nested' / name).write_text('synthetic')
            for label, ignore in (('mac', mac.shutil_ignore), ('windows', win.ignore), ('windows-host', win.host_ignore)):
                dst = base / label
                shutil.copytree(src, dst, ignore=ignore)
                self.assertEqual(sorted(p.relative_to(dst).as_posix() for p in dst.rglob('*') if p.is_file()), ['keep.py', 'nested/keep.py'])
            with mock.patch.object(mac, 'INSTALLER_DIR', src):
                dst = base / 'installer'; dst.mkdir()
                mac.copy_installer_tree(dst)
                self.assertEqual(sorted(p.relative_to(dst).as_posix() for p in dst.rglob('*') if p.is_file()), ['keep.py', 'nested/keep.py'])

    def test_missing_audition_and_aliases_report_a_clear_error(self):
        for name in ('audition', 'psychoacoustic', 'qc', 'audio-qc'):
            for error in (ModuleNotFoundError('missing module'), ImportError('missing dependency')):
                with self.subTest(name=name, error=type(error).__name__), \
                     mock.patch.object(cli.runpy, 'run_module', side_effect=error), \
                     mock.patch.object(sys, 'argv', ['test']), contextlib.redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(cli.run_editorial_cli([name]), 2)
                    self.assertEqual(err.getvalue(), "'audition' is not part of this release (it needs scipy)\n")

    def test_music_commands_report_not_in_release(self):
        for name in ('music-cut', 'music'):
            with self.subTest(name=name), contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(cli.run_editorial_cli([name]), 2)
                self.assertIn('not part of this release', err.getvalue())

    def test_mac_zip_excludes_music_and_apache_licence(self):
        mac = mac_release_root()
        if mac is None:
            self.skipTest('Mac release builder not in this checkout')
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run([sys.executable, str(mac/'installer/build_release.py'), '--out', tmp], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
            zip_path = next(Path(tmp).glob('*-macOS.zip'))
            with zipfile.ZipFile(zip_path) as zf:
                names=zf.namelist()
                self.assertFalse(any(n.endswith('/resolve_music_cut.py') for n in names))
                self.assertFalse(any('/THIRD_PARTY/' in n for n in names))
                licence=next(n for n in names if n.endswith('/LICENSES.txt'))
                self.assertNotIn(b'Apache License', zf.read(licence))

    def test_other_commands_keep_import_errors(self):
        with mock.patch.object(cli.runpy, 'run_module', side_effect=ImportError('other failure')), \
             mock.patch.object(sys, 'argv', ['test']):
            with self.assertRaisesRegex(ImportError, 'other failure'):
                cli.run_editorial_cli(['search'])


if __name__ == '__main__':
    unittest.main()
