"""Windows installer (installer-windows/): preflight table, install, upgrade, uninstall, launcher, release builder and release checks.

Everything runs on the Mac under a SIMULATED Windows (PROXYMITY_SIMULATE_WINDOWS, fake LocalAppData/AppData/ProgramFiles, fake ffmpeg shims;
see installer-windows/sim_env.py). The package install step skips pip (PROXYMITY_SIM_SKIP_PIP). Real Windows behaviour (the .bat, PowerShell,
UAC, SmartScreen, the real Resolve folders) is not covered here; see REPORT-W3.md for the checklist for a PC.
"""
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from windows_release_check import run_release_checker
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
WIN = ROOT / 'installer-windows'
sys.path.insert(0, str(WIN))

import sim_env  # noqa: E402


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def run(script, args, env, cwd=None):
    proc = subprocess.run([sys.executable, '-I', str(script), *args], env=env, capture_output=True, text=True, cwd=cwd)
    return proc.returncode, proc.stdout + proc.stderr


def make_package(dest: Path, host: bool = True) -> Path:
    """A small stand-in for the unzipped release: the real installer files and the real osdeps.py, stub app files and (W3B) a stub host folder."""
    dest.mkdir(parents=True, exist_ok=True)
    for name in ('install.py', 'uninstall.py', 'launcher.py.in'):
        shutil.copy2(WIN / name, dest / name)
    (dest / 'requirements.txt').write_text('pillow\n')
    native, pkg = dest / 'app' / 'native', dest / 'app' / 'proxymity'
    native.mkdir(parents=True)
    pkg.mkdir(parents=True)
    (native / 'backend_prod.py').write_text('# stub\n')
    (native / 'Proxymity-page.html').write_text('<html></html>\n')
    shutil.copy2(ROOT / 'proxymity' / 'osdeps.py', pkg / 'osdeps.py')
    if host:
        make_stub_host(dest / 'host')
    return dest


def make_stub_host(host: Path) -> Path:
    """Stand-in for the published window folder (the real one is checked by the PC and by test_install_windows_host)."""
    (host / 'runtimes' / 'win-x64' / 'native').mkdir(parents=True)
    for name in ('Proxymity.exe', 'Proxymity.dll', 'Proxymity.runtimeconfig.json', 'Proxymity.deps.json', 'ProxymityHost.Core.dll'):
        (host / name).write_bytes(b'stub ' + name.encode())
    (host / 'runtimes' / 'win-x64' / 'native' / 'WebView2Loader.dll').write_bytes(b'stub loader')
    return host


class PreflightTable(unittest.TestCase):
    CASES = [
        ('all-good', 0, 'Check finished. Nothing was changed.'),
        ('no-resolve', 11, 'DaVinci Resolve was not found'),
        ('python310', 12, 'Python 3.10.11 is older than 3.11'),
        ('no-ffmpeg', 13, 'ffmpeg was not found on your PATH'),
        ('no-libx264', 13, 'does not include the libx264 encoder'),
        ('no-webview2', 16, 'WebView2 runtime was not found'),
        ('low-disk', 17, 'is free where Proxymity installs'),
        ('windows7', 10, 'needs Windows 10 or 11'),
    ]

    def test_each_case_has_its_exit_code(self):
        for case, code, text in self.CASES:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                env = sim_env.make_env(Path(tmp), case)
                rc, out = run(WIN / 'install.py', ['--check'], env)
                self.assertEqual(rc, code, out)
                self.assertIn(text, out)
                self.assertIn('SIMULATED Windows', out)
                self.assertEqual(list((Path(tmp) / 'LocalAppData').iterdir()), [], '--check must change nothing')

    def test_not_windows_exits_10(self):
        if sys.platform == 'win32':
            self.skipTest('this test needs a non-Windows OS')
        with tempfile.TemporaryDirectory() as tmp:
            rc, out = run(WIN / 'install.py', ['--check'], sim_env.make_env(Path(tmp), 'not-windows'))
        self.assertEqual(rc, 10)
        self.assertIn('only runs on Windows 10 or 11', out)

    def test_all_problems_listed_in_one_pass_first_code_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = sim_env.make_env(Path(tmp), 'no-ffmpeg')
            env['PROXYMITY_SIM_PYTHON'] = '3.9.0'
            env['PROXYMITY_SIM_WEBVIEW2'] = ''
            rc, out = run(WIN / 'install.py', ['--check'], env)
        self.assertEqual(rc, 12)
        for text in ('older than 3.11', 'ffmpeg was not found', 'WebView2 runtime was not found'):
            self.assertIn(text, out)

    def test_windows_11_and_10_named_by_build(self):
        for ver, name in (('10.0.22631', 'Windows 11'), ('10.0.19045', 'Windows 10')):
            with tempfile.TemporaryDirectory() as tmp:
                env = sim_env.make_env(Path(tmp))
                env['PROXYMITY_SIMULATE_WINDOWS'] = ver
                rc, out = run(WIN / 'install.py', ['--check'], env)
            self.assertEqual(rc, 0, out)
            self.assertIn('running ' + name, out)

    def test_usage_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = sim_env.make_env(Path(tmp))
            self.assertEqual(run(WIN / 'install.py', ['--bogus'], env)[0], 1)
            self.assertEqual(run(WIN / 'install.py', ['--check', 'x'], env)[0], 1)
            self.assertEqual(run(WIN / 'uninstall.py', ['x'], env)[0], 1)

    def test_install_without_app_files_next_to_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            lone = Path(tmp) / 'lone'
            lone.mkdir()
            shutil.copy2(WIN / 'install.py', lone / 'install.py')
            rc, out = run(lone / 'install.py', [], sim_env.make_env(Path(tmp) / 'sim'))
        self.assertEqual(rc, 1)
        self.assertIn('cannot see the Proxymity app files', out)


class InstallUpgradeUninstall(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.pkg = make_package(self.root / 'pkg')
        self.env = sim_env.make_env(self.root / 'sim')
        self.env['PROXYMITY_SIM_SKIP_PIP'] = '1'
        self.local = self.root / 'sim' / 'LocalAppData'
        self.utility = (self.root / 'sim' / 'AppData' / 'Blackmagic Design' / 'DaVinci Resolve' / 'Support' / 'Fusion' / 'Scripts' / 'Utility')

    def install(self):
        return run(self.pkg / 'install.py', [], self.env)

    def test_full_cycle(self):
        rc, out = self.install()
        self.assertEqual(rc, 0, out)
        prefix = self.local / 'Proxymity'
        self.assertTrue((prefix / 'app' / 'native' / 'backend_prod.py').is_file())
        self.assertTrue((prefix / 'venv').is_dir())
        self.assertTrue((prefix / 'data').is_dir())
        launcher = self.utility / 'Proxymity.py'
        self.assertTrue(launcher.is_file())
        text = launcher.read_text()
        self.assertNotRegex(text, r'@[A-Z]+@')
        self.assertIn(str(prefix / 'app'), text)
        self.assertIn('The Windows window is not included in this build', text)
        log = (prefix / 'install.log').read_text()
        self.assertIn('Installing into: ' + str(prefix), log)
        self.assertTrue((prefix / 'app' / 'native' / 'Proxymity.exe').is_file())
        self.assertTrue((prefix / 'app' / 'native' / 'runtimes' / 'win-x64' / 'native' / 'WebView2Loader.dll').is_file())
        self.assertIn('Copied the Windows window (6 files)', out)
        self.assertIn('Workspace > Scripts > Proxymity', out)
        self.assertIn('SIMULATION: access list not changed.', log)
        self.assertIn('SIMULATION: would run: icacls', log)

        (prefix / 'app' / 'MARKER-OLD').write_text('old app')
        (prefix / 'data' / 'settings.json').write_text('{"keep": 1}')
        launcher.write_text('# old launcher\n')
        rc, out = self.install()
        self.assertEqual(rc, 0, out)
        olds = sorted(p.name for p in prefix.iterdir() if '.old-' in p.name)
        self.assertEqual(len([n for n in olds if n.startswith('app.old-')]), 1, olds)
        self.assertEqual(len([n for n in olds if n.startswith('venv.old-')]), 1, olds)
        old_app = next(p for p in prefix.iterdir() if p.name.startswith('app.old-'))
        self.assertEqual((old_app / 'MARKER-OLD').read_text(), 'old app')
        self.assertFalse((prefix / 'app' / 'MARKER-OLD').exists())
        self.assertEqual((prefix / 'data' / 'settings.json').read_text(), '{"keep": 1}')
        old_launcher = next(p for p in self.utility.iterdir() if p.name.startswith('Proxymity.py.old-'))
        self.assertEqual(old_launcher.read_text(), '# old launcher\n')
        self.assertIn('Moved the previous app folder aside', (prefix / 'install.log').read_text())

        rc, out = run(self.pkg / 'uninstall.py', [], self.env)
        self.assertEqual(rc, 0, out)
        self.assertFalse(prefix.exists())
        self.assertFalse(launcher.exists())
        removed = [p for p in self.local.iterdir() if p.name.startswith('Proxymity-removed-')]
        self.assertEqual(len(removed), 1)
        moved = {p.name for p in removed[0].iterdir()}
        self.assertTrue({'Proxymity', 'Proxymity.py'} <= moved, moved)
        self.assertTrue(any(n.startswith('Proxymity.py.old-') for n in moved), moved)
        self.assertEqual((removed[0] / 'Proxymity' / 'data' / 'settings.json').read_text(), '{"keep": 1}')
        self.assertIn('Nothing was deleted', out)

        rc, out = run(self.pkg / 'uninstall.py', [], self.env)
        self.assertEqual(rc, 0, out)
        self.assertIn('Nothing is installed', out)

    def test_check_after_install_changes_nothing(self):
        self.assertEqual(self.install()[0], 0)
        before = sorted(str(p) for p in self.local.rglob('*'))
        self.assertEqual(run(self.pkg / 'install.py', ['--check'], self.env)[0], 0)
        self.assertEqual(sorted(str(p) for p in self.local.rglob('*')), before)

    def test_failed_preflight_installs_nothing(self):
        env = sim_env.make_env(self.root / 'sim2', 'no-ffmpeg')
        rc, _ = run(self.pkg / 'install.py', [], env)
        self.assertEqual(rc, 13)
        self.assertEqual(list((self.root / 'sim2' / 'LocalAppData').iterdir()), [])

    def test_install_location_is_a_file(self):
        (self.local / 'Proxymity').write_text('not a folder')
        rc, out = self.install()
        self.assertEqual(rc, 1)
        self.assertIn('is not a folder', out)

    def test_launcher_with_folder_in_the_way_keeps_old_one(self):
        self.utility.mkdir(parents=True)
        (self.utility / 'Proxymity.py').write_text('# precious\n')
        self.assertEqual(self.install()[0], 0)
        olds = [p for p in self.utility.iterdir() if p.name.startswith('Proxymity.py.old-')]
        self.assertEqual([p.read_text() for p in olds], ['# precious\n'])

    def test_move_aside_never_overwrites(self):
        inst = load('install_for_test', WIN / 'install.py')
        target = self.root / 'thing'
        for i in range(3):
            target.mkdir()
            (target / 'n').write_text(str(i))
            self.assertTrue(inst.move_aside(target, 'thing'))
        olds = sorted(self.root.glob('thing.old-*'))
        self.assertEqual(len(olds), 3)
        self.assertEqual(sorted((p / 'n').read_text() for p in olds), ['0', '1', '2'])

    def test_sources_contain_no_delete_calls(self):
        for name in ('install.py', 'uninstall.py', 'build_release_windows.py'):
            text = (WIN / name).read_text()
            for banned in ('rmtree', 'os.remove', 'os.unlink', '.unlink(', 'rmdir', 'send2trash'):
                self.assertNotIn(banned, text, name)


class Launcher(unittest.TestCase):
    def render(self, tmp, **over):
        inst = load('install_for_launcher', WIN / 'install.py')
        app = Path(tmp) / 'Local Apps' / 'Proxymity' / 'app'
        values = {'@PREFIX@': r'C:\Users\Jo "Q" Smith\AppData\Local\Proxymity', '@APP@': str(app),
                  '@PYTHON@': r'C:\Users\Jo\AppData\Local\Proxymity\venv\Scripts\python.exe',
                  '@DATA@': str(Path(tmp) / 'data'), '@MODULES@': r'C:\ProgramData\Blackmagic Design\x',
                  '@FFDIR@': r'C:\Tools\ffmpeg\bin'}
        values.update(over)
        dest = Path(tmp) / 'Proxymity.py'
        inst.write_launcher(WIN / 'launcher.py.in', dest, values)
        return load('launcher_under_test', dest), values, app

    def test_backslashes_quotes_and_spaces_survive(self):
        import warnings
        with tempfile.TemporaryDirectory() as tmp:
            with warnings.catch_warnings():
                warnings.simplefilter('error')      # no invalid-escape warnings in the generated script
                mod, values, _ = self.render(tmp)
        self.assertEqual(mod.PREFIX, values['@PREFIX@'])
        self.assertEqual(mod.PYTHON, values['@PYTHON@'])
        self.assertEqual(mod.MODULES, values['@MODULES@'])
        self.assertEqual(mod.FFDIR, values['@FFDIR@'])

    def test_missing_window_says_so_and_exits_nonzero(self):
        with tempfile.TemporaryDirectory() as tmp:
            mod, _, _ = self.render(tmp)
            with mock.patch.object(sys, 'stderr') as err:
                rc = mod.main()
            self.assertNotEqual(rc, 0)
            self.assertIn('The Windows window is not included in this build', ''.join(c.args[0] for c in err.write.call_args_list))
            self.assertIn('The Windows window is not included in this build', Path(mod.LOG_PATH).read_text())

    def test_window_present_is_started_with_the_host_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            mod, values, app = self.render(tmp)
            (app / 'native').mkdir(parents=True)
            (app / 'native' / 'Proxymity.exe').write_text('x')
            with mock.patch.object(mod.subprocess, 'Popen') as popen, mock.patch.dict(os.environ, {'PYTHONPATH': 'EXISTING', 'PATH': 'SYS'}):
                rc = mod.main()
            self.assertEqual(rc, 0)
            args, kwargs = popen.call_args
            self.assertEqual(args[0], [mod.HOST, mod.PYTHON, mod.BACKEND, mod.PAGE, mod.DATA])
            self.assertTrue(mod.HOST.endswith('Proxymity.exe'))
            env = kwargs['env']
            self.assertEqual(env['PYTHONPATH'], values['@MODULES@'] + os.pathsep + 'EXISTING')
            self.assertEqual(env['PYTHONUTF8'], '1')
            self.assertTrue(env['PATH'].startswith(values['@FFDIR@'] + os.pathsep))

    def test_placeholder_errors(self):
        inst = load('install_for_launcher2', WIN / 'install.py')
        with tempfile.TemporaryDirectory() as tmp:
            tpl = Path(tmp) / 't.in'
            tpl.write_text('A = "@A@"\nB = "@B@"\n')
            with self.assertRaises(ValueError):
                inst.write_launcher(tpl, Path(tmp) / 'o.py', {'@A@': 'x'})          # @B@ left over
            with self.assertRaises(ValueError):
                inst.write_launcher(tpl, Path(tmp) / 'o.py', {'@A@': 'x', '@B@': 'y', '@C@': 'z'})   # @C@ not in template
            self.assertFalse((Path(tmp) / 'o.py').exists())


class ReleaseBuild(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out, cls.pub = Path(cls.tmp.name) / 'dist', Path(cls.tmp.name) / 'pub'
        cls.proc = subprocess.run([sys.executable, '-I', str(WIN / 'build_release_windows.py'), '--version', '9.9.9', '--out', str(cls.out),
                                   '--publish', str(cls.pub)], capture_output=True, text=True)
        cls.zip = cls.out / 'Proxymity-9.9.9-Windows.zip'

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_builds_and_has_no_junk_or_window(self):
        self.assertEqual(self.proc.returncode, 0, self.proc.stdout + self.proc.stderr)
        names = zipfile.ZipFile(self.zip).namelist()
        self.assertTrue(all(n.startswith('Proxymity-9.9.9/') for n in names))
        for n in names:
            for junk in ('.DS_Store', '__MACOSX', '.before-', '__pycache__', '.pyc', '/tests/', '/tools/', '/runs/', 'winhost'):
                self.assertNotIn(junk, n)
        self.assertNotIn('Proxymity-9.9.9/app/native/Proxymity.exe', names)
        self.assertNotIn('Proxymity-9.9.9/app/native/Proxymity', names)
        for need in ('install.py', 'uninstall.py', 'Install Proxymity.bat', 'app/proxymity/osdeps.py', 'requirements.txt'):
            self.assertIn('Proxymity-9.9.9/' + need, names)

    def test_bat_files_are_crlf_ascii(self):
        zf = zipfile.ZipFile(self.zip)
        for name in ('Install Proxymity.bat', 'Uninstall Proxymity.bat', 'README.txt'):
            raw = zf.read('Proxymity-9.9.9/' + name)
            self.assertEqual(raw.count(b'\n'), raw.count(b'\r\n'), name)
            if name.endswith('.bat'):
                self.assertTrue(raw.isascii(), name)

    def test_same_tree_same_zip(self):
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            rc = subprocess.run([sys.executable, '-I', str(WIN / 'build_release_windows.py'), '--version', '9.9.9', '--out', tmp],
                                capture_output=True, text=True).returncode
            self.assertEqual(rc, 0)
            again = hashlib.sha256((Path(tmp) / 'Proxymity-9.9.9-Windows.zip').read_bytes()).hexdigest()
        self.assertEqual(again, hashlib.sha256(self.zip.read_bytes()).hexdigest())

    def test_rebuild_moves_old_aside(self):
        with tempfile.TemporaryDirectory() as tmp:
            for _ in range(2):
                subprocess.run([sys.executable, '-I', str(WIN / 'build_release_windows.py'), '--version', '9.9.9', '--out', tmp], capture_output=True)
            names = sorted(p.name for p in Path(tmp).iterdir())
        self.assertIn('Proxymity-9.9.9-Windows.zip', names)
        self.assertTrue(any(n.startswith('Proxymity-9.9.9-Windows.zip.old-') for n in names), names)
        self.assertTrue(any(n.startswith('Proxymity-9.9.9.old-') for n in names), names)

    def test_bad_version_refused(self):
        rc = subprocess.run([sys.executable, '-I', str(WIN / 'build_release_windows.py'), '--version', 'v1', '--out', self.tmp.name],
                            capture_output=True).returncode
        self.assertEqual(rc, 1)

    def test_get_ps1_baked_in(self):
        import hashlib
        text = (self.pub / 'get.ps1').read_text()
        self.assertIn("$Version = '9.9.9'", text)
        self.assertIn("$ExpectedSha256 = '%s'" % hashlib.sha256((self.pub / 'download' / self.zip.name).read_bytes()).hexdigest(), text)
        self.assertNotIn('@VERSION@', text)
        self.assertNotIn('@SHA256@', text)
        self.assertLessEqual(len(text.splitlines()), 60)
        self.assertTrue(text.isascii())

    def test_release_checks_pass_and_catch_damage(self):
        import hashlib
        checker = WIN / 'check_release_windows.py'
        ok = run_release_checker(checker, self.pub / 'download' / self.zip.name, self.pub / 'get.ps1', smoke=True)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        with tempfile.TemporaryDirectory() as tmp:
            wrong = Path(tmp) / 'get.ps1'
            good = (self.pub / 'get.ps1').read_text()
            digest = hashlib.sha256((self.pub / 'download' / self.zip.name).read_bytes()).hexdigest()
            wrong.write_text(good.replace(digest, '0' * 64))
            bad = run_release_checker(checker, self.zip, wrong, smoke=False)
            self.assertEqual(bad.returncode, 1)
            self.assertIn('checksum', bad.stdout)
            # a zip with a junk file and a personal string
            dirty = Path(tmp) / 'Proxymity-9.9.9-Windows.zip'
            with zipfile.ZipFile(self.zip) as src, zipfile.ZipFile(dirty, 'w') as dst:
                for info in src.infolist():
                    dst.writestr(info, src.read(info.filename))
                dst.writestr('Proxymity-9.9.9/.DS_Store', b'x')
                dst.writestr('Proxymity-9.9.9/app/leak.txt', b'/Us' + b'ers/someone')
            res = run_release_checker(checker, dirty, wrong, smoke=False)
            self.assertIn('.DS_Store', res.stdout)
            self.assertIn('personal string', res.stdout)


if __name__ == '__main__':
    unittest.main()
