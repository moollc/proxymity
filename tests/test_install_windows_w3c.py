"""W3C: installer review findings (R4), each with a test that FAILS on the old code.

1 ACL read-back, 2 transactional upgrade, 3 get.ps1, 4 release gate, 5 uninstall across drives, 6 launcher message box, 7 pinned requirements.
All on the Mac under the simulated Windows, with fakes for icacls and for the Python environment steps. The real icacls, PowerShell and
Windows drives need a PC (REPORT-W3C.md lists what is not verified).
Set PROXYMITY_TEST_INSTALLER_DIR to another copy of installer-windows/ (e.g. the pre-W3C files) to see these tests fail on old code.
"""
import errno
import importlib.util
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from windows_release_check import run_release_checker
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
WIN = Path(os.environ.get('PROXYMITY_TEST_INSTALLER_DIR') or ROOT / 'installer-windows')
REQUIREMENTS = WIN.parent / 'requirements.txt' if os.environ.get('PROXYMITY_TEST_INSTALLER_DIR') else ROOT / 'requirements.txt'
sys.path.insert(0, str(WIN))
sys.path.insert(0, str(ROOT / 'tests'))

import sim_env  # noqa: E402
from test_install_windows import make_stub_host  # noqa: E402

USER = 'S-1-5-21-1111111111-2222222222-3333333333-1001'
SYSTEM, ADMINS, EVERYONE, USERS, AUTH = 'S-1-5-18', 'S-1-5-32-544', 'S-1-1-0', 'S-1-5-32-545', 'S-1-5-11'
ALIAS = {SYSTEM: 'SY', ADMINS: 'BA', EVERYONE: 'WD', USERS: 'BU', AUTH: 'AU'}


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def make_package(dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    for name in ('install.py', 'uninstall.py', 'launcher.py.in'):
        shutil.copy2(WIN / name, dest / name)
    (dest / 'requirements.txt').write_text('pillow\n')
    native, pkg = dest / 'app' / 'native', dest / 'app' / 'proxymity'
    native.mkdir(parents=True)
    pkg.mkdir(parents=True)
    (native / 'backend_prod.py').write_text('# stub\n')
    (native / 'Proxymity-page.html').write_text('<html></html>\n')
    (dest / 'app' / 'NEW-VERSION.txt').write_text('new\n')
    shutil.copy2(ROOT / 'proxymity' / 'osdeps.py', pkg / 'osdeps.py')
    make_stub_host(dest / 'host')
    return dest


def run_script(script, args, env):
    proc = subprocess.run([sys.executable, '-I', str(script), *args], env=env, capture_output=True, text=True)
    return proc.returncode, proc.stdout + proc.stderr


# --- 1. ACL read-back ----------------------------------------------------------------------------------------------------------------
class FakeAcl:
    """A tiny icacls: keeps an access list per object, answers whoami, grant (replaces only the three named accounts, like the real one),
    /save (SDDL as UTF-16, accounts by alias or SID) and /remove:g. `stubborn` SIDs are 'removed' without effect."""

    def __init__(self, tree=None, stubborn=(), save_rc=0, save_bytes=None):
        self.root = 'Proxymity'
        self.tree = {self.root: []}
        for name, aces in (tree or {}).items():
            self.tree[name] = list(aces)
        self.stubborn = set(stubborn)
        self.save_rc, self.save_bytes = save_rc, save_bytes
        self.calls = []

    def sddl(self, aces):
        return 'D:PAI' + ''.join('(%s;OICI;FA;;;%s)' % (kind, ALIAS.get(sid, sid)) for kind, sid in aces)

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        ok = SimpleNamespace(returncode=0, stdout='Successfully processed 1 files; Failed processing 0 files', stderr='')
        if cmd[0] == 'whoami':
            return SimpleNamespace(returncode=0, stdout='"PC\\someone","%s"\n' % USER, stderr='')
        if '/inheritance:r' in cmd:
            granted = {a[1:].split(':')[0] for a in cmd if a.startswith('*S-1-')}
            keep = [ace for ace in self.tree[self.root] if ace[1] not in granted]
            self.tree[self.root] = keep + [('A', s) for s in (USER, SYSTEM, ADMINS)]
            return ok
        if '/save' in cmd:
            if self.save_rc:
                return SimpleNamespace(returncode=self.save_rc, stdout='', stderr='Access is denied.')
            data = self.save_bytes if self.save_bytes is not None else ''.join(
                '%s\r\n%s\r\n' % (name, self.sddl(aces)) for name, aces in self.tree.items()).encode('utf-16')
            Path(cmd[cmd.index('/save') + 1]).write_bytes(data)
            return ok
        if '/remove:g' in cmd:
            sid = cmd[cmd.index('/remove:g') + 1].lstrip('*')
            if sid not in self.stubborn:
                for name in self.tree:
                    self.tree[name] = [ace for ace in self.tree[name] if ace[1] != sid]
            return ok
        return SimpleNamespace(returncode=0, stdout='%s PC\\someone:(OI)(CI)(F)\n' % cmd[1], stderr='')

    def removed(self):
        return [c[c.index('/remove:g') + 1].lstrip('*') for c in self.calls if '/remove:g' in c]


class NoFileAcl(FakeAcl):
    """icacls says it saved the list (exit 0) but wrote no file."""

    def __call__(self, cmd, **kwargs):
        if '/save' in cmd:
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        return super().__call__(cmd, **kwargs)


class AclReadBack(unittest.TestCase):
    def setUp(self):
        self.inst = load('install_w3c_acl', WIN / 'install.py')
        self.said = []
        self.inst.say = self.said.append

    def secure(self, fake):
        return self.inst.secure_install_folder(Path('C:/Users/x/AppData/Local/Proxymity'), run=fake)

    def text(self):
        return '\n'.join(self.said)

    def test_clean_tree_is_confirmed_and_nothing_is_removed(self):
        fake = FakeAcl({'Proxymity\\app': [('A', USER), ('A', SYSTEM)]})
        self.assertTrue(self.secure(fake))
        self.assertEqual(fake.removed(), [])
        self.assertIn('read back', self.text())

    def test_hostile_explicit_aces_on_root_children_and_a_protected_child_are_removed_and_verified(self):
        fake = FakeAcl({'Proxymity\\data': [('A', USER), ('A', USERS)],                         # explicit grant on an existing child
                        'Proxymity\\venv\\x.dll': [('A', AUTH)],                                  # protected child: own list, no inheritance
                        })
        fake.tree['Proxymity'].append(('A', EVERYONE))                                            # survives /grant:r, which names 3 accounts only
        self.assertTrue(self.secure(fake))
        self.assertEqual(sorted(fake.removed()), sorted([EVERYONE, USERS, AUTH]))
        for call in fake.calls:
            if '/remove:g' in call:
                self.assertEqual(call[0], 'icacls')
                self.assertIn('/T', call)
                self.assertTrue(call[call.index('/remove:g') + 1].startswith('*S-1-'))
        self.assertTrue(all(sid in (USER, SYSTEM, ADMINS) for aces in fake.tree.values() for _kind, sid in aces), fake.tree)
        last_save = max(i for i, c in enumerate(fake.calls) if '/save' in c)
        self.assertGreater(last_save, max(i for i, c in enumerate(fake.calls) if '/remove:g' in c), 'read back AFTER removing')

    def test_an_ace_that_cannot_be_removed_fails_closed(self):
        fake = FakeAcl({'Proxymity\\data': [('A', USERS)]}, stubborn={USERS})
        self.assertFalse(self.secure(fake))
        self.assertIn(USERS, self.text())
        self.assertNotIn('only your Windows account', self.text())

    def test_unreadable_read_back_fails_closed(self):
        for label, fake in (('icacls fails', FakeAcl(save_rc=5)), ('empty file', FakeAcl(save_bytes=b'')), ('no file written', None)):
            with self.subTest(label):
                self.said.clear()
                if fake is None:
                    fake = NoFileAcl()
                self.assertFalse(self.secure(fake))
                self.assertNotIn('only your Windows account', self.text())

    def test_unnameable_account_or_unreadable_entry_fails_closed_without_guessing(self):
        for sddl in ('D:PAI(A;OICI;FA;;;LA)', 'D:PAI(XA;OICI;FA;;;WD;(@User.x==1))', 'D:PAI(A;OICI;FA;;;BA)(ZZ;OICI;FA;;;BA)'):
            with self.subTest(sddl):
                self.said.clear()
                fake = FakeAcl(save_bytes=('Proxymity\r\n%s\r\n' % sddl).encode('utf-16'))
                self.assertFalse(self.secure(fake))
                self.assertEqual(fake.removed(), [])

    def test_sddl_reading(self):
        f = self.inst.sddl_allowed_principals
        self.assertEqual(f('D:PAI(A;OICI;FA;;;SY)(A;;0x1200a9;;;WD)'), (['S-1-5-18', 'S-1-1-0'], []))
        self.assertEqual(f('D:(D;;FA;;;WD)(A;;FA;;;BA)'), (['S-1-5-32-544'], []), 'deny entries do not grant')
        self.assertEqual(f('D:NO_ACCESS_CONTROL'), (['S-1-1-0'], []), 'a null list is Everyone')
        self.assertEqual(f('D:PAI(A;;FA;;;%s)S:AI(ML;;NW;;;LW)' % USER), ([USER], []), 'the audit part is not an access grant')
        self.assertTrue(f('O:BAG:BA')[1])
        self.assertEqual(self.inst.parse_acl_file('Proxymity\nD:PAI(A;;FA;;;BA)\nD:\\folder name\nD:AI(A;;FA;;;SY)\n'),
                         [('Proxymity', 'D:PAI(A;;FA;;;BA)'), ('D:\\folder name', 'D:AI(A;;FA;;;SY)')])
        self.assertEqual(self.inst.decode_acl_file('Proxymity\r\n'.encode('utf-16')), 'Proxymity\r\n')
        self.assertEqual(self.inst.decode_acl_file('Proxymity\n'.encode('utf-16-le')), 'Proxymity\n')
        self.assertEqual(self.inst.decode_acl_file(b'Proxymity\n'), 'Proxymity\n')


# --- 2. transactional upgrade --------------------------------------------------------------------------------------------------------
class TransactionalUpgrade(unittest.TestCase):
    OLD_LAUNCHER = '# old launcher, working\n'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.pkg = make_package(self.root / 'pkg')
        self.env = sim_env.make_env(self.root / 'sim')      # no SKIP_PIP: the (fake) venv, pip and import steps really run
        self.local = self.root / 'sim' / 'LocalAppData'
        self.prefix = self.local / 'Proxymity'
        self.launcher = (self.root / 'sim' / 'AppData' / 'Blackmagic Design' / 'DaVinci Resolve' / 'Support' / 'Fusion' / 'Scripts' / 'Utility' / 'Proxymity.py')
        self.fail = set()
        self.steps = []
        self.said = []

    def fake_run_logged(self, cmd):
        """venv: make a folder with a python file; pip and the import check succeed unless self.fail names them."""
        if '-m' in cmd and 'venv' in cmd:
            if 'venv' in self.fail:
                return 1
            python = Path(cmd[-1]) / 'bin' / 'python'
            python.parent.mkdir(parents=True)
            python.write_text('venv python')
            (Path(cmd[-1]) / 'NEW-VENV.txt').write_text('new venv')
            self.steps.append('venv')
            return 0
        if 'pip' in cmd:
            self.steps.append('pip')
            return 1 if 'pip' in self.fail else 0
        if '-c' in cmd:
            where = 'import-staged' if '/staging-' in cmd[-1] else 'import-final'
            self.steps.append(where)
            return 1 if where in self.fail else 0
        raise AssertionError(cmd)

    def install(self, patches=()):
        with mock.patch.dict(os.environ, self.env, clear=True):
            inst = load('install_w3c_upgrade', self.pkg / 'install.py')
            inst.say = self.said.append
            cfg = inst.Config()
            with mock.patch.object(inst, 'run_logged', self.fake_run_logged), mock.patch.object(inst, 'secure_install_folder', return_value=True):
                with contextlib_stack([mock.patch.object(inst, name, **kw) for name, kw in patches]):
                    with redirect_stdout(io.StringIO()):
                        rc = inst.install(cfg, self.pkg, {'ffdir': ''})
        return rc, inst

    def make_old_install(self):
        rc, _ = self.install()
        self.assertEqual(rc, 0, self.said)
        (self.prefix / 'app' / 'MARKER-OLD').write_text('old app')
        (self.prefix / 'venv' / 'MARKER-OLD').write_text('old venv')
        (self.prefix / 'data' / 'settings.json').write_text('{"keep": 1}')
        self.launcher.write_text(self.OLD_LAUNCHER)
        # the old app is "version 1": it has no NEW-VERSION.txt of this package
        os.rename(self.prefix / 'app' / 'NEW-VERSION.txt', self.prefix / 'app' / 'OLD-VERSION.txt')
        (self.prefix / 'venv' / 'NEW-VENV.txt').rename(self.prefix / 'venv' / 'OLD-VENV.txt')
        self.steps.clear()
        self.said.clear()

    def assert_old_install_intact(self):
        self.assertEqual((self.prefix / 'app' / 'MARKER-OLD').read_text(), 'old app')
        self.assertTrue((self.prefix / 'app' / 'OLD-VERSION.txt').is_file())
        self.assertFalse((self.prefix / 'app' / 'NEW-VERSION.txt').exists(), 'the new app must not be in place')
        self.assertEqual((self.prefix / 'venv' / 'MARKER-OLD').read_text(), 'old venv')
        self.assertFalse((self.prefix / 'venv' / 'NEW-VENV.txt').exists(), 'the new venv must not be in place')
        self.assertEqual(self.launcher.read_text(), self.OLD_LAUNCHER, 'the old launcher still points at the working install')
        self.assertEqual((self.prefix / 'data' / 'settings.json').read_text(), '{"keep": 1}')
        self.assertFalse([p for p in self.launcher.parent.iterdir() if '.old-' in p.name], 'nothing may be left moved aside')

    def test_success_swaps_everything_and_keeps_the_old_ones(self):
        self.make_old_install()
        rc, _ = self.install()
        self.assertEqual(rc, 0, self.said)
        self.assertTrue((self.prefix / 'app' / 'NEW-VERSION.txt').is_file())
        self.assertTrue((self.prefix / 'venv' / 'NEW-VENV.txt').is_file())
        self.assertNotEqual(self.launcher.read_text(), self.OLD_LAUNCHER)
        olds = [p.name for p in self.prefix.iterdir()]
        self.assertTrue(any(n.startswith('app.old-') for n in olds), olds)
        self.assertTrue(any(n.startswith('venv.old-') for n in olds), olds)
        self.assertTrue(any(n.startswith('staging-') and n.endswith('-done') for n in olds), olds)
        self.assertEqual(self.steps, ['venv', 'pip', 'import-staged', 'import-final'])

    def check_failure(self, code, fail=(), patches=()):
        self.make_old_install()
        self.fail = set(fail)
        rc, inst = self.install(patches)
        self.assertEqual(rc, code, self.said)
        self.assert_old_install_intact()
        names = [p.name for p in self.prefix.iterdir()]
        self.assertTrue(any(n.startswith('staging-') and n.endswith('-failed') for n in names), 'the unfinished copy is kept: %s' % names)
        return inst

    def test_venv_cannot_be_created(self):
        self.check_failure(14, fail={'venv'})

    def test_pip_offline(self):
        self.check_failure(14, fail={'pip'})
        self.assertNotIn('import-final', self.steps)

    def test_import_check_fails_in_staging(self):
        self.check_failure(15, fail={'import-staged'})

    def test_import_check_fails_after_the_swap_and_everything_is_put_back(self):
        self.check_failure(15, fail={'import-final'})
        self.assertIn('Put back', '\n'.join(self.said))

    def test_launcher_cannot_be_prepared(self):
        self.check_failure(1, patches=[('render_launcher', {'side_effect': ValueError('leftover placeholder @X@')})])

    def test_launcher_write_fails_after_app_and_venv_were_swapped(self):
        self.check_failure(1, patches=[('place_launcher', {'side_effect': OSError(errno.ENOSPC, 'No space left on device')})])

    def test_locked_venv_cannot_be_moved_aside(self):
        def locked(src, dest):
            if Path(src).name == 'venv' and '.old-' in Path(dest).name:
                raise PermissionError(errno.EACCES, 'The process cannot access the file because it is being used by another process')
            os.rename(src, dest)
        self.check_failure(1, patches=[('_rename', {'side_effect': locked})])

    def test_new_launcher_cannot_be_moved_into_place(self):
        def refuse(src, dest):
            if Path(src).name.startswith('Proxymity.py.new-'):
                raise PermissionError(errno.EACCES, 'denied')
            os.rename(src, dest)
        self.check_failure(1, patches=[('_rename', {'side_effect': refuse})])

    def test_the_new_venv_cannot_be_moved_into_place(self):
        def refuse(src, dest):
            if Path(src).name == 'venv' and Path(src).parent.name.startswith('staging-'):
                raise OSError(errno.EIO, 'I/O error')
            os.rename(src, dest)
        self.check_failure(1, patches=[('_rename', {'side_effect': refuse})])


class contextlib_stack:
    """Enter several mock patches together (no ExitStack import noise in the tests)."""

    def __init__(self, patches):
        self.patches = patches

    def __enter__(self):
        for patch in self.patches:
            patch.start()

    def __exit__(self, *exc):
        for patch in reversed(self.patches):
            patch.stop()


# --- 3. get.ps1 ----------------------------------------------------------------------------------------------------------------------
class GetScript(unittest.TestCase):
    def setUp(self):
        self.text = (WIN / 'get.ps1.in').read_text(encoding='utf-8')
        self.code = '\n'.join(line for line in self.text.splitlines() if not line.lstrip().startswith('#'))

    def test_small_readable_ascii(self):
        self.assertLessEqual(len(self.text.splitlines()), 60)
        self.assertTrue(self.text.isascii())

    def test_every_failure_throws_and_none_just_returns(self):
        self.assertNotRegex(self.code, r'\breturn\b', 'a bare return makes a failed run look like success')
        for what in ('Could not download', 'Checksum', 'Could not unpack', 'did not contain Install Proxymity.bat', 'installer stopped with exit code'):
            self.assertRegex(self.code, r'throw "[^\n]*' + what if what != 'did not contain Install Proxymity.bat' else r"throw '[^\n]*" + what)
        self.assertNotRegex(self.code, r'(?m)(^|[;{])\s*exit\b', 'exit would close the window of an `irm | iex` run')
        self.assertIn('$global:LASTEXITCODE', self.code)

    def test_installer_exit_code_is_passed_on(self):
        self.assertIn('-PassThru', self.code)
        self.assertIn('.ExitCode', self.code)
        self.assertRegex(self.code, r'\$Code -ne 0\) \{ throw')

    def test_no_pause_variable_is_restored_even_after_a_failure(self):
        self.assertRegex(self.code, r'\$OldNoPause = \$env:PROXYMITY_NO_PAUSE')
        finally_part = self.code[self.code.index('finally'):]
        self.assertRegex(finally_part, r'\$env:PROXYMITY_NO_PAUSE = \$OldNoPause')

    def test_temp_folder_is_reported_and_renamed_never_deleted(self):
        self.assertIn('-done', self.code)
        self.assertRegex(self.code, r'Say "[^"]*\$Work')
        self.assertNotRegex(self.code, r'Remove-Item|\bdel\b|rmdir|rd ', 'the script must not delete anything')


# --- 4. release gate (documented; enforced by push-checks) -------------------------------------------------------------------------
class ReleaseGate(unittest.TestCase):
    def test_builder_takes_release_repo_and_the_doc_names_the_gate(self):
        text = (WIN / 'RELEASING-WINDOWS.md').read_text(encoding='utf-8')
        self.assertIn('Release gate', text)
        for needle in ('--release-repo moollc/proxymity-releases', 'blocked', 'uploaded as an asset', 'SHA-256', 'OWNER/REPO` is a placeholder', '--hash=sha256:'):
            self.assertIn(needle, text)
        help_text = subprocess.run([sys.executable, '-I', str(WIN / 'build_release_windows.py'), '--help'], capture_output=True, text=True).stdout
        self.assertIn('--release-repo', help_text)

    def test_checker_refuses_the_placeholder_without_smoke_and_unhashed_requirements(self):
        checker = load('check_release_w3c', WIN / 'check_release_windows.py')
        self.assertEqual(checker.requirement_problems('pillow==12.3.0\n', smoke=True), [])
        self.assertTrue(checker.requirement_problems('pillow==12.3.0\n', smoke=False), 'no hash: blocked unless --smoke')
        self.assertEqual(checker.requirement_problems('pillow==12.3.0 \\\n  --hash=sha256:%s\n' % ('a' * 64), smoke=False), [])
        self.assertTrue(checker.requirement_problems('pillow>=12,<13\n', smoke=True), 'ranges are refused even with --smoke')


    def test_hashless_requirements_are_blocked_without_smoke(self):
        checker = load('check_release_w3c', WIN / 'check_release_windows.py')
        problems = checker.requirement_problems('pillow==12.3.0\n', smoke=False)
        self.assertTrue(problems and '--hash=sha256:' in problems[0], problems)
        self.assertEqual(checker.requirement_problems('pillow==12.3.0\n', smoke=True), [])

    def test_real_repo_with_pinned_hashes_passes_without_smoke(self):
        from test_install_windows_host import make_real_looking_host
        with tempfile.TemporaryDirectory() as tmp:
            host = make_real_looking_host(Path(tmp) / 'host')
            pub = Path(tmp) / 'pub'
            built = subprocess.run([sys.executable, '-I', str(WIN / 'build_release_windows.py'), '--version', '9.9.9', '--out', str(Path(tmp) / 'o'),
                                    '--host', str(host), '--publish', str(pub), '--release-repo', 'someone/proxymity'], capture_output=True, text=True)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            zip_path = Path(tmp) / 'o' / 'Proxymity-9.9.9-Windows-x64.zip'
            res = run_release_checker(WIN / 'check_release_windows.py', zip_path, pub / 'get.ps1', smoke=False)
            self.assertEqual(res.returncode, 0, res.stdout)   # the repo is real and requirements.txt now carries hashes
            self.assertNotIn('placeholder', res.stdout)
            res = run_release_checker(WIN / 'check_release_windows.py', zip_path, pub / 'get.ps1', smoke=True)
            self.assertEqual(res.returncode, 0, res.stdout)


# --- 5. uninstall across drives ---------------------------------------------------------------------------------------------------
class UninstallAcrossDrives(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.pkg = make_package(self.root / 'pkg')
        self.env = sim_env.make_env(self.root / 'sim')
        self.env['PROXYMITY_SIM_SKIP_PIP'] = '1'
        # redirected profile: roaming AppData lives on "another drive"
        self.roaming = self.root / 'redirected' / 'Roaming'
        self.roaming.mkdir(parents=True)
        self.env['APPDATA'] = str(self.roaming)
        self.local = self.root / 'sim' / 'LocalAppData'
        self.scripts = self.roaming / 'Blackmagic Design' / 'DaVinci Resolve' / 'Support' / 'Fusion' / 'Scripts' / 'Utility'
        rc, out = run_script(self.pkg / 'install.py', [], self.env)
        self.assertEqual(rc, 0, out)
        self.launcher = self.scripts / 'Proxymity.py'
        self.original_launcher = self.launcher.read_text()

    def uninstall(self, rename):
        with mock.patch.dict(os.environ, self.env, clear=True):
            mod = load('uninstall_w3c', WIN / 'uninstall.py')
            said = []
            mod.say = said.append
            mod.KEPT.clear()
            with mock.patch.object(mod.inst, '_rename', side_effect=rename):
                rc = mod.main([])
        return rc, '\n'.join(said), mod

    def drive(self, path):
        return 'R' if str(path).startswith(str(self.roaming.parent)) else 'L'

    def other_drive_rename(self, error):
        def rename(src, dest):
            if self.drive(src) != self.drive(dest):
                raise error
            os.rename(src, dest)
        return rename

    def test_launcher_on_another_drive_is_copied_verified_and_the_original_kept_beside_it(self):
        for label, error in (('EXDEV', OSError(errno.EXDEV, 'Invalid cross-device link')),
                             ('WinError 17', type('WinErr', (OSError,), {'winerror': 17})(0, 'The system cannot move the file to a different disk drive'))):
            with self.subTest(label):
                if not self.launcher.exists():
                    self.setUp()
                rc, out, _ = self.uninstall(self.other_drive_rename(error))
                self.assertEqual(rc, 0, out)
                removed = [p for p in self.local.iterdir() if p.name.startswith('Proxymity-removed-')]
                self.assertEqual(len(removed), 1)
                copy = removed[0] / 'Proxymity.py'
                self.assertEqual(copy.read_text(), self.original_launcher)
                self.assertTrue((removed[0] / 'Proxymity' / 'app').is_dir(), 'the install folder (same drive) was moved normally')
                kept = [p for p in self.scripts.iterdir() if p.name.startswith('Proxymity.py-moved-')]
                self.assertEqual(len(kept), 1, list(self.scripts.iterdir()))
                self.assertEqual(kept[0].read_text(), self.original_launcher, 'the original is preserved on its own drive')
                self.assertFalse(self.launcher.exists(), 'Resolve no longer lists it')
                self.assertIn(str(copy), out)
                self.assertIn(str(kept[0]), out, 'both paths are reported')

    def test_a_copy_that_does_not_verify_leaves_the_original_alone(self):
        def corrupt(src, dst, **kw):
            Path(dst).write_text('# corrupted\n')
        with mock.patch.object(shutil, 'copy2', corrupt):
            rc, out, _ = self.uninstall(self.other_drive_rename(OSError(errno.EXDEV, 'x')))
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.launcher.read_text(), self.original_launcher)
        self.assertIn('could not be verified', out)
        self.assertEqual([p.name for p in self.scripts.iterdir() if '-moved-' in p.name], [])
        removed = next(p for p in self.local.iterdir() if p.name.startswith('Proxymity-removed-'))
        self.assertTrue(any(p.name.startswith('Proxymity.py-incomplete') for p in removed.iterdir()), list(removed.iterdir()))

    def test_a_locked_file_is_not_mistaken_for_another_drive(self):
        def locked(src, dest):
            raise PermissionError(errno.EACCES, 'being used by another process')
        rc, out, _ = self.uninstall(locked)
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.launcher.read_text(), self.original_launcher)
        self.assertIn('Close DaVinci Resolve', out)
        self.assertFalse(any(self.local.glob('Proxymity-removed-*/Proxymity.py')), 'no copy is made for a lock')

    def test_a_folder_across_drives_is_copied_with_every_file_checked_and_links_kept(self):
        mod = load('uninstall_w3c_dir', WIN / 'uninstall.py')
        mod.say = lambda text: None
        src = self.root / 'src' / 'Proxymity'
        (src / 'a' / 'empty').mkdir(parents=True)
        self.payload = os.urandom(5000)
        (src / 'a' / 'one.bin').write_bytes(self.payload)
        (src / 'two.txt').write_text('two')
        (src / 'link').symlink_to('two.txt')
        dest_dir = self.root / 'elsewhere'
        calls = []

        def rename(a, b):
            calls.append((a, b))
            if len(calls) == 1:
                raise OSError(errno.EXDEV, 'x')
            os.rename(a, b)
        with mock.patch.object(mod.inst, '_rename', side_effect=rename):
            self.assertEqual(mod.move_into(src, dest_dir), 0)
        copy = dest_dir / 'Proxymity'
        self.assertEqual((copy / 'a' / 'one.bin').read_bytes(), self.payload)
        self.assertTrue((copy / 'a' / 'empty').is_dir())
        self.assertTrue((copy / 'link').is_symlink())
        kept = [p for p in (self.root / 'src').iterdir() if '-moved-' in p.name]
        self.assertEqual(len(kept), 1)
        self.assertEqual((kept[0] / 'two.txt').read_text(), 'two')


# --- 6. launcher message box ------------------------------------------------------------------------------------------------------
class LauncherMessageBox(unittest.TestCase):
    def render(self, tmp):
        inst = load('install_w3c_launcher', WIN / 'install.py')
        app = Path(tmp) / 'Local Apps' / 'Proxymity' / 'app'
        values = {'@PREFIX@': str(Path(tmp) / 'prefix'), '@APP@': str(app), '@PYTHON@': str(Path(tmp) / 'py'), '@DATA@': str(Path(tmp) / 'data'),
                  '@MODULES@': str(Path(tmp) / 'mods'), '@FFDIR@': ''}
        dest = Path(tmp) / 'Proxymity.py'
        inst.write_launcher(WIN / 'launcher.py.in', dest, values)
        return load('launcher_w3c', dest), app

    def fake_ctypes(self, raises=False):
        box = mock.Mock(side_effect=OSError('no desktop') if raises else None)
        return SimpleNamespace(windll=SimpleNamespace(user32=SimpleNamespace(MessageBoxW=box))), box

    def test_missing_host_shows_a_box_that_names_the_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            mod, _ = self.render(tmp)
            fake, box = self.fake_ctypes()
            with mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(mod.os, 'name', 'nt'), mock.patch.dict(sys.modules, {'ctypes': fake}), \
                    mock.patch.object(sys, 'stderr', io.StringIO()):
                os.environ.pop('PROXYMITY_NO_DIALOG', None)
                rc = mod.main()
            self.assertEqual(rc, 1)
            box.assert_called_once()
            args = box.call_args.args
            self.assertIn('not included in this build', args[1])
            self.assertIn(mod.LOG_PATH, args[1])
            self.assertEqual(args[2], 'Proxymity')
            self.assertIn('not included', Path(mod.LOG_PATH).read_text(), 'the log line is still written')

    def test_spawn_failure_shows_a_box(self):
        with tempfile.TemporaryDirectory() as tmp:
            mod, app = self.render(tmp)
            (app / 'native').mkdir(parents=True)
            (app / 'native' / 'Proxymity.exe').write_text('x')
            fake, box = self.fake_ctypes()
            with mock.patch.object(mod.os, 'name', 'nt'), mock.patch.dict(sys.modules, {'ctypes': fake}), \
                    mock.patch.object(mod.subprocess, 'Popen', side_effect=OSError(193, '%1 is not a valid Win32 application')), \
                    mock.patch.object(mod, 'DETACHED_PROCESS', 0), mock.patch.object(mod, 'CREATE_NEW_PROCESS_GROUP', 0):
                os.environ.pop('PROXYMITY_NO_DIALOG', None)
                rc = mod.main()
            self.assertEqual(rc, 1)
            box.assert_called_once()
            self.assertIn('could not start', box.call_args.args[1])
            self.assertIn(mod.LOG_PATH, box.call_args.args[1])
            self.assertIn('could not start', Path(mod.LOG_PATH).read_text())

    def test_a_failing_box_never_raises_and_the_switch_and_other_systems_never_show_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            mod, _ = self.render(tmp)
            fake, box = self.fake_ctypes(raises=True)
            with mock.patch.object(mod.os, 'name', 'nt'), mock.patch.dict(sys.modules, {'ctypes': fake}):
                os.environ.pop('PROXYMITY_NO_DIALOG', None)
                self.assertFalse(mod.show_message('x'))
                box.assert_called_once()
            fake, box = self.fake_ctypes()
            with mock.patch.object(mod.os, 'name', 'nt'), mock.patch.dict(sys.modules, {'ctypes': fake}), mock.patch.dict(os.environ, {'PROXYMITY_NO_DIALOG': '1'}):
                self.assertFalse(mod.show_message('x'))
            with mock.patch.dict(sys.modules, {'ctypes': fake}):         # this Mac: os.name is not 'nt'
                self.assertFalse(mod.show_message('x'))
            box.assert_not_called()

    def test_tests_on_this_machine_never_pop_a_dialog(self):
        with tempfile.TemporaryDirectory() as tmp:
            mod, _ = self.render(tmp)
            with mock.patch.object(sys, 'stderr', io.StringIO()):
                self.assertEqual(mod.main(), 1)      # missing host, real os.name: no box, no block


# --- 7. dependencies ---------------------------------------------------------------------------------------------------------------
class PinnedRequirements(unittest.TestCase):
    def test_every_package_is_pinned_to_one_exact_version(self):
        joined = re.sub(r'\\\s*\n', ' ', REQUIREMENTS.read_text())   # a hash line continues the package line with a backslash
        lines = [ln for ln in joined.splitlines() if ln.strip() and not ln.lstrip().startswith('#')]
        self.assertGreaterEqual(len(lines), 4)
        for line in lines:
            self.assertRegex(line, r'^[A-Za-z0-9_.-]+==\d[\w.]*\s*(;|--hash|$)', 'not an exact pin: ' + line)
            self.assertRegex(line, r'--hash=sha256:[0-9a-f]{64}', 'release requirements carry hashes: ' + line)
        names = {re.split(r'[=;\s]', ln)[0] for ln in lines}
        self.assertEqual(names, {'pillow', 'numpy', 'av', 'psutil'})
        self.assertIn('sys_platform == "win32"', next(ln for ln in lines if ln.startswith('psutil')))


if __name__ == '__main__':
    unittest.main()
