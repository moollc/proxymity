"""W3B: the C# window in the Windows installer and zip (installer-windows/).

Covers: the icacls command construction (fixed argument list, SID check, injection refused, failure = exit 18), the refusal when the host
folder is missing or damaged, the host copied into app/native, the builder with --host (name, layout, reproducible zip, refusals), the release
checks on the x64 zip. All on the Mac under the simulated Windows; the real icacls, SmartScreen and the window itself need a PC.
"""
import contextlib
import hashlib
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
WIN = ROOT / 'installer-windows'
sys.path.insert(0, str(WIN))
sys.path.insert(0, str(ROOT / 'tests'))

import sim_env  # noqa: E402
from test_install_windows import make_package, make_stub_host, run  # noqa: E402
from windows_release_check import run_release_checker  # noqa: E402

SID = 'S-1-5-21-1111111111-2222222222-3333333333-1001'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def make_pe(machine=0x8664, magic=0x20B, tail=b'') -> bytes:
    head = b'MZ' + b'\0' * 58 + (64).to_bytes(4, 'little')
    sig = b'PE\0\0' + machine.to_bytes(2, 'little') + b'\0' * 18 + magic.to_bytes(2, 'little')
    return head + sig + b'\0' * 200 + tail


def make_real_looking_host(host: Path, machine=0x8664) -> Path:
    make_stub_host(host)
    (host / 'Proxymity.exe').write_bytes(make_pe(machine))
    (host / 'runtimes' / 'win-x64' / 'native' / 'WebView2Loader.dll').write_bytes(make_pe(0x8664))
    return host


class FakeRun:
    """Stands in for subprocess.run: records every call, answers whoami and icacls from a table."""

    def __init__(self, whoami=None, fail_icacls=False):
        self.calls = []
        self.whoami = whoami if whoami is not None else '"desktop\\someone","%s"\n' % SID
        self.fail_icacls = fail_icacls

    def __call__(self, cmd, **kwargs):
        self.calls.append((list(cmd), kwargs))
        if cmd[0] == 'whoami':
            return SimpleNamespace(returncode=0, stdout=self.whoami, stderr='')
        if '/save' in cmd:    # W3C: the read-back of the access list (SDDL, UTF-16 like the real icacls): only the three trusted accounts
            Path(cmd[cmd.index('/save') + 1]).write_bytes(('Proxymity\r\nD:PAI(A;OICI;FA;;;%s)(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)\r\n' % SID).encode('utf-16'))
            return SimpleNamespace(returncode=0, stdout='Successfully processed 1 files; Failed processing 0 files', stderr='')
        if self.fail_icacls and '/inheritance:r' in cmd:
            return SimpleNamespace(returncode=5, stdout='', stderr='Access is denied.')
        return SimpleNamespace(returncode=0, stdout='C:\\x NT AUTHORITY\\SYSTEM:(OI)(CI)(F)\nSuccessfully processed 1 files', stderr='')


class AclCommands(unittest.TestCase):
    def setUp(self):
        self.inst = load('install_w3b_acl', WIN / 'install.py')
        self.said = []
        self.inst.say = self.said.append

    def test_exact_argument_list(self):
        folder = Path(r'C:\Users\Jo Q\AppData\Local\Proxymity')
        first, second = self.inst.acl_commands(folder, SID)
        self.assertEqual(first, ['icacls', str(folder), '/inheritance:r',
                                 '/grant:r', '*%s:(OI)(CI)F' % SID, '/grant:r', '*S-1-5-18:(OI)(CI)F', '/grant:r', '*S-1-5-32-544:(OI)(CI)F'])
        self.assertEqual(second, ['icacls', str(folder)])

    def test_secure_runs_fixed_lists_without_a_shell_and_logs_it(self):
        fake = FakeRun()
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(self.inst.secure_install_folder(Path(tmp) / 'a & b (x)', run=fake))
        self.assertEqual([c[0][0] for c in fake.calls], ['whoami', 'icacls', 'icacls', 'icacls'])   # grant, list, read-back
        for cmd, kwargs in fake.calls:
            self.assertIsInstance(cmd, list)
            self.assertFalse(kwargs.get('shell'), cmd)
        self.assertEqual(fake.calls[0][0], ['whoami', '/user', '/fo', 'csv', '/nh'])
        grant = fake.calls[1][0]
        self.assertTrue(grant[1].endswith('a & b (x)'), 'the folder stays ONE argument, spaces and & included')
        text = '\n'.join(self.said)
        self.assertIn('only your Windows account, Administrators and SYSTEM can change files', text)
        self.assertIn('access list:', text)

    def test_bad_sid_text_is_refused_before_icacls(self):
        for evil in ('S-1-5-21-1; calc', 'S-1-5-21-1" /grant Everyone:F', 'Everyone', '', 'S-1-', 'S-1-5-21-1\nS-1-1-0'):
            self.assertFalse(self.inst.SID_RE.fullmatch(evil), evil)
            with self.assertRaises(ValueError):
                self.inst.acl_commands(Path('C:/x'), evil)
        fake = FakeRun(whoami='"d\\u","S-1-5-21-1; calc"\n')
        self.assertFalse(self.inst.secure_install_folder(Path('C:/x'), run=fake))
        self.assertEqual([c[0][0] for c in fake.calls], ['whoami'], 'no icacls call when the SID does not parse')
        self.assertIn('could not be made private', ' '.join(self.said))

    def test_whoami_parsing(self):
        good = FakeRun(whoami='"DESKTOP-1\\Jo Q","%s"\r\n' % SID)
        self.assertEqual(self.inst.current_user_sid(good), SID)
        for junk in ('', 'ERROR: something', '"a","b"', '"a","S-1-5-21-1" extra'):
            self.assertIsNone(self.inst.current_user_sid(FakeRun(whoami=junk)), junk)

    def test_icacls_failure_is_reported_plainly(self):
        fake = FakeRun(fail_icacls=True)
        self.assertFalse(self.inst.secure_install_folder(Path('C:/x'), run=fake))
        text = ' '.join(self.said)
        self.assertIn('icacls could not make the install folder private (exit 5)', text)
        self.assertIn('Access is denied.', text)
        self.assertEqual(len(fake.calls), 2, 'stops after the failing call')

    def test_simulation_logs_but_does_not_run(self):
        with mock.patch.dict(os.environ, {'PROXYMITY_SIMULATE_WINDOWS': '10.0.22631'}), mock.patch.object(self.inst.subprocess, 'run') as real:
            self.assertTrue(self.inst.secure_install_folder(Path('C:/x')))
        real.assert_not_called()
        self.assertTrue(any(line.startswith('SIMULATION: would run: icacls') for line in self.said), self.said)

    def test_failed_acl_stops_the_install_with_18_before_copying_anything(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = make_package(Path(tmp) / 'pkg')
            env = sim_env.make_env(Path(tmp) / 'sim')
            env['PROXYMITY_SIM_SKIP_PIP'] = '1'
            with mock.patch.dict(os.environ, env, clear=True):
                inst = load('install_w3b_acl18', pkg / 'install.py')
                cfg = inst.Config()
                with mock.patch.object(inst, 'secure_install_folder', return_value=False), contextlib.redirect_stdout(io.StringIO()):
                    rc = inst.install(cfg, pkg, {'ffdir': ''})
                self.assertEqual(rc, 18)
                self.assertFalse(cfg.app_dir.exists(), 'nothing was copied')
                self.assertFalse(cfg.launcher.exists())

    def test_acl_runs_before_files_are_copied(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = make_package(Path(tmp) / 'pkg')
            env = sim_env.make_env(Path(tmp) / 'sim')
            env['PROXYMITY_SIM_SKIP_PIP'] = '1'
            order = []
            with mock.patch.dict(os.environ, env, clear=True):
                inst = load('install_w3b_order', pkg / 'install.py')
                cfg = inst.Config()
                real_copy = inst.copy_host
                with mock.patch.object(inst, 'secure_install_folder', side_effect=lambda f: order.append('acl') or True), \
                        mock.patch.object(inst, 'copy_host', side_effect=lambda *a: order.append('host') or real_copy(*a)), \
                        contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(inst.install(cfg, pkg, {'ffdir': ''}), 0)
        self.assertEqual(order, ['acl', 'host'])


class HostFolderRefusal(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = sim_env.make_env(self.root / 'sim')
        self.env['PROXYMITY_SIM_SKIP_PIP'] = '1'
        self.local = self.root / 'sim' / 'LocalAppData'

    def test_package_without_host_folder_is_refused_and_nothing_changes(self):
        pkg = make_package(self.root / 'pkg', host=False)
        rc, out = run(pkg / 'install.py', [], self.env)
        self.assertEqual(rc, 1, out)
        self.assertIn('Windows window files are missing from this download', out)
        self.assertIn('Nothing was installed', out)
        self.assertEqual(list(self.local.iterdir()), [])

    def test_each_required_window_file_is_needed(self):
        for name in ('Proxymity.exe', 'Proxymity.dll', 'Proxymity.runtimeconfig.json'):
            with self.subTest(missing=name):
                pkg = make_package(self.root / ('pkg-' + name))
                (pkg / 'host' / name).unlink()   # test data made here, not the user's
                rc, out = run(pkg / 'install.py', [], self.env)
                self.assertEqual(rc, 1, out)
                self.assertIn(name, out)
                self.assertEqual(list(self.local.iterdir()), [])

    def test_host_file_with_an_app_file_name_is_refused_before_changes(self):
        pkg = make_package(self.root / 'pkg')
        (pkg / 'host' / 'backend_prod.py').write_text('# would overwrite the app\n')
        rc, out = run(pkg / 'install.py', [], self.env)
        self.assertEqual(rc, 1, out)
        self.assertIn('same names (backend_prod.py)', out)
        self.assertEqual(list(self.local.iterdir()), [])

    def test_check_works_without_host_and_says_so(self):
        pkg = make_package(self.root / 'pkg', host=False)
        rc, out = run(pkg / 'install.py', ['--check'], self.env)
        self.assertEqual(rc, 0, out)
        self.assertIn('Check finished. Nothing was changed.', out)
        self.assertIn('Windows window files in this package: MISSING', out)
        self.assertEqual(list(self.local.iterdir()), [])
        pkg2 = make_package(self.root / 'pkg2')
        rc, out = run(pkg2 / 'install.py', ['--check'], self.env)
        self.assertEqual(rc, 0, out)
        self.assertIn('Windows window files in this package: found', out)

    def test_host_lands_in_app_native_and_old_one_is_moved_aside(self):
        pkg = make_package(self.root / 'pkg')
        self.assertEqual(run(pkg / 'install.py', [], self.env)[0], 0)
        prefix = self.local / 'Proxymity'
        self.assertEqual((prefix / 'app' / 'native' / 'Proxymity.exe').read_bytes(), b'stub Proxymity.exe')
        self.assertTrue((prefix / 'app' / 'native' / 'backend_prod.py').is_file())
        self.assertTrue((prefix / 'app' / 'native' / 'Proxymity-page.html').is_file(), 'the page sits next to the exe, as the host requires')
        launcher = (self.root / 'sim' / 'AppData' / 'Blackmagic Design' / 'DaVinci Resolve' / 'Support' / 'Fusion' / 'Scripts' / 'Utility' / 'Proxymity.py')
        self.assertIn('Proxymity.exe', launcher.read_text())
        self.assertEqual(run(pkg / 'install.py', [], self.env)[0], 0)
        old = next(p for p in prefix.iterdir() if p.name.startswith('app.old-'))
        self.assertTrue((old / 'native' / 'Proxymity.exe').is_file())

    def test_sources_still_have_no_delete_calls(self):
        for name in ('install.py', 'build_release_windows.py', 'check_release_windows.py'):
            text = (WIN / name).read_text()
            for banned in ('rmtree', 'os.remove', 'os.unlink', '.unlink(', 'rmdir', 'send2trash'):
                self.assertNotIn(banned, text, name)


class HostBuild(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        cls.host = make_real_looking_host(base / 'host-x64')
        cls.out, cls.pub = base / 'dist', base / 'pub'
        cls.proc = cls.build(cls.out, '--publish', str(cls.pub), '--release-repo', 'someone/proxymity')
        cls.zip = cls.out / 'Proxymity-9.9.9-Windows-x64.zip'

    @classmethod
    def build(cls, out, *extra, host=None):
        return subprocess.run([sys.executable, '-I', str(WIN / 'build_release_windows.py'), '--version', '9.9.9', '--out', str(out),
                               '--host', str(host or cls.host), *extra], capture_output=True, text=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_builds_x64_zip_with_host_folder(self):
        self.assertEqual(self.proc.returncode, 0, self.proc.stdout + self.proc.stderr)
        names = zipfile.ZipFile(self.zip).namelist()
        for need in ('host/Proxymity.exe', 'host/Proxymity.dll', 'host/Proxymity.runtimeconfig.json', 'host/runtimes/win-x64/native/WebView2Loader.dll',
                     'install.py', 'app/native/Proxymity-page.html'):
            self.assertIn('Proxymity-9.9.9/' + need, names)
        self.assertNotIn('Proxymity-9.9.9/app/native/Proxymity.exe', names, 'the installer, not the zip, puts the exe in app/native')
        self.assertIn('Host folder in the package: 6 files', self.proc.stdout)
        readme = zipfile.ZipFile(self.zip).read('Proxymity-9.9.9/README.txt')
        self.assertNotIn(b'NO WINDOW YET', readme)
        self.assertIn(b'THIS IS A BETA', readme)
        self.assertEqual(readme.count(b'\n'), readme.count(b'\r\n'))

    def test_same_tree_same_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.build(tmp).returncode, 0)
            again = hashlib.sha256((Path(tmp) / self.zip.name).read_bytes()).hexdigest()
        self.assertEqual(again, hashlib.sha256(self.zip.read_bytes()).hexdigest())

    def test_publish_writes_get_ps1_only_and_points_at_the_release(self):
        self.assertFalse((self.pub / 'download').exists(), 'the zip is a Release asset, not a Pages file')
        text = (self.pub / 'get.ps1').read_text()
        self.assertIn("$ZipName = 'Proxymity-9.9.9-Windows-x64.zip'", text)
        self.assertIn("'https://github.com/someone/proxymity/releases/download/v9.9.9/' + $ZipName", text)
        self.assertIn("$ExpectedSha256 = '%s'" % hashlib.sha256(self.zip.read_bytes()).hexdigest(), text)
        self.assertLessEqual(len(text.splitlines()), 60)
        self.assertTrue(text.isascii())

    def refused(self, mutate, expect):
        with tempfile.TemporaryDirectory() as tmp:
            host = make_real_looking_host(Path(tmp) / 'h')
            mutate(host)
            proc = self.build(Path(tmp) / 'out', host=host)
            self.assertEqual(proc.returncode, 1, proc.stdout)
            self.assertIn(expect, proc.stderr)
            self.assertEqual([p for p in (Path(tmp) / 'out').glob('*.zip')], [], 'no zip is left behind')

    def test_refuses_arm64_exe(self):
        self.refused(lambda h: (h / 'Proxymity.exe').write_bytes(make_pe(0xAA64)), 'not PE32+ x86-64')

    def test_refuses_a_non_pe_exe(self):
        self.refused(lambda h: (h / 'Proxymity.exe').write_bytes(b'#!/bin/sh\n'), 'not PE')

    def test_refuses_pdb(self):
        self.refused(lambda h: (h / 'Proxymity.pdb').write_bytes(b'x'), 'must not ship')

    def test_refuses_ds_store(self):
        self.refused(lambda h: (h / '.DS_Store').write_bytes(b'x'), 'must not ship')

    def test_refuses_missing_runtime_config(self):
        self.refused(lambda h: (h / 'Proxymity.runtimeconfig.json').unlink(), 'lacks Proxymity.runtimeconfig.json')

    def test_refuses_a_link(self):
        self.refused(lambda h: (h / 'link.dll').symlink_to(h / 'Proxymity.dll'), 'holds a link')

    def test_refuses_name_clash_with_app_file(self):
        self.refused(lambda h: (h / 'backend_prod.py').write_text('x'), 'same name as an app file')

    def test_personal_strings_in_utf8_and_utf16le_are_refused(self):
        needle = 'roy' + 'mcgregor'
        for label, blob in (('utf8', needle.encode()), ('utf16le', needle.encode('utf-16-le')), ('upper utf16', needle.upper().encode('utf-16-le'))):
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                host = make_real_looking_host(Path(tmp) / 'h')
                (host / 'Proxymity.dll').write_bytes(b'\x00\x01' + blob + b'\x02')
                proc = self.build(Path(tmp) / 'out', host=host)
                self.assertEqual(proc.returncode, 1, label)
                self.assertIn('personal', proc.stderr)
                self.assertIn('Proxymity.dll', proc.stderr)

    def test_release_checks_pass_and_catch_damage(self):
        checker = WIN / 'check_release_windows.py'
        get = self.pub / 'get.ps1'
        ok = run_release_checker(checker, self.zip, get, smoke=True)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertIn('x64 (with window)', ok.stdout)
        self.assertIn(str(self.zip.stat().st_size), ok.stdout)

        def damaged(name, edit):
            dirty = Path(tmp) / self.zip.name
            with zipfile.ZipFile(self.zip) as src, zipfile.ZipFile(dirty, 'w') as dst:
                for info in src.infolist():
                    data = src.read(info.filename)
                    data = edit(info.filename, data)
                    if data is not None:
                        dst.writestr(info, data)
                dst.writestr('Proxymity-9.9.9/host/' + name, b'x') if name else None
            digest = hashlib.sha256(dirty.read_bytes()).hexdigest()
            g = Path(tmp) / 'get.ps1'
            g.write_text(get.read_text().replace(hashlib.sha256(self.zip.read_bytes()).hexdigest(), digest))
            return run_release_checker(checker, dirty, g, smoke=False)

        keep = lambda n, d: d  # noqa: E731
        with tempfile.TemporaryDirectory() as tmp:
            res = damaged('Proxymity.pdb', keep)
            self.assertEqual(res.returncode, 1)
            self.assertIn('.pdb', res.stdout)
            res = damaged('', lambda n, d: make_pe(0xAA64) if n.endswith('host/Proxymity.exe') else d)
            self.assertIn('host/Proxymity.exe is PE32+ machine 0xaa64', res.stdout)
            res = damaged('.DS_Store', keep)
            self.assertIn('.DS_Store', res.stdout)
            leak = ('/Us' + 'ers/').encode('utf-16-le')
            res = damaged('', lambda n, d: d + leak if n.endswith('host/Proxymity.dll') else d)
            self.assertIn('personal string (UTF-8 or UTF-16LE) in host/Proxymity.dll', res.stdout)
            res = damaged('', lambda n, d: None if n.endswith('host/Proxymity.runtimeconfig.json') else d)
            self.assertIn('zip is missing host/Proxymity.runtimeconfig.json', res.stdout)

    def test_placeholder_repo_fails_the_check_unless_smoke(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.build(Path(tmp) / 'o', '--publish', str(Path(tmp) / 'p')).returncode, 0)
            zip_path, get = Path(tmp) / 'o' / self.zip.name, Path(tmp) / 'p' / 'get.ps1'
            checker = WIN / 'check_release_windows.py'
            res = run_release_checker(checker, zip_path, get, smoke=False)
            self.assertEqual(res.returncode, 1)
            self.assertIn('OWNER/REPO placeholder', res.stdout)
            res = run_release_checker(checker, zip_path, get, smoke=True)
            self.assertEqual(res.returncode, 0, res.stdout)
            self.assertIn('NOTE', res.stdout)

    def test_bad_release_repo_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = self.build(tmp, '--release-repo', 'no spaces/allowed; x')
            self.assertEqual(res.returncode, 1)

    def test_push_checks_script_runs_the_checker(self):
        import tempfile
        from windows_release_check import zip_version
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / 'VERSION').write_text(zip_version(self.zip) + '\n')
            res = subprocess.run(['sh', str(WIN / 'push-checks-windows.sh'), '--smoke', str(self.zip), str(self.pub / 'get.ps1')], capture_output=True, text=True, cwd=td)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn('release checks ok', res.stdout)


if __name__ == '__main__':
    unittest.main()
