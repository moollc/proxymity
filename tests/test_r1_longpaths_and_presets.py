import contextlib
import importlib.util
import io
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from tests.repo_layout import checkout_root

ROOT = checkout_root()
sys.path.insert(0, str(ROOT / 'native'))
import backend_prod as backend
from proxymity.burnin_presets import PresetStore
from proxymity.common import StageError

spec = importlib.util.spec_from_file_location('windows_installer_r1', ROOT / 'installer-windows' / 'install.py')
installer = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = installer
spec.loader.exec_module(installer)
from tests.repo_layout import burnin_sample_dir

SAMPLES = burnin_sample_dir()


class LongPathTests(unittest.TestCase):
    def winreg(self, value=None, error=None):
        module = types.ModuleType('winreg')
        module.HKEY_LOCAL_MACHINE = object()
        module.OpenKey = MagicMock()
        module.QueryValueEx = MagicMock(side_effect=error) if error else MagicMock(return_value=(value, 4))
        return module

    def test_enabled_disabled_missing_and_import_absent(self):
        with patch.object(installer, 'is_windows', return_value=True):
            for value, expected in ((1, True), (0, False)):
                fake = self.winreg(value)
                with self.subTest(value=value), patch.dict(sys.modules, {'winreg': fake}):
                    self.assertEqual(installer.long_paths_enabled(), expected)
                    fake.OpenKey.assert_called_once_with(fake.HKEY_LOCAL_MACHINE, r'SYSTEM\CurrentControlSet\Control\FileSystem')
                    fake.QueryValueEx.assert_called_once()
                    self.assertFalse(hasattr(fake, 'SetValueEx'))
            with patch.dict(sys.modules, {'winreg': self.winreg(error=FileNotFoundError())}):
                self.assertFalse(installer.long_paths_enabled())
            with patch.dict(sys.modules, {'winreg': None}):
                self.assertFalse(installer.long_paths_enabled())
        with patch.object(installer, 'is_windows', return_value=False):
            self.assertFalse(installer.long_paths_enabled())

    def test_notice_once_and_nonfatal(self):
        for enabled in (True, False):
            output = io.StringIO()
            with self.subTest(enabled=enabled), patch.object(installer, 'is_windows', return_value=True), \
                    patch.object(installer, 'long_paths_enabled', return_value=enabled), \
                    patch.object(installer, 'preflight', return_value=(0, {})), contextlib.redirect_stdout(output):
                self.assertEqual(installer.main(['--check']), 0)
            self.assertEqual(output.getvalue().count(installer.LONG_PATH_NOTICE), 0 if enabled else 1)


class ResolvePresetFilterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.backend = backend.ProductionBackend(lambda: {'project_id':'p', 'project_name':'test', 'clips':[]},
            settings_path=str(root/'s.json'), profiles_path=str(root/'p.json'), recent_path=str(root/'r.json'), reader_kind='injected-test')
        self.backend.burnin_store = PresetStore(root/'presets')
        full = (SAMPLES/'4kProxy Burn In.xml').read_bytes()
        empty = (SAMPLES/'Proxy-h264-iFrame Render.xml').read_bytes()
        class Resolve:
            def __init__(self): self.exports = []
            def GetBurnInPresetList(self): return ['Named burn empty', 'Proxy-h264-iFrame Render', 'PXM-PROBE-7']
            def ExportBurnInPreset(self, name, directory):
                if not Path(directory).is_absolute(): raise ValueError('export path must be absolute')
                self.exports.append(name)
                (Path(directory)/'result.xml').write_bytes(empty if name == 'Named burn empty' else full)
                return True
        self.resolve = Resolve()
        self.backend._resolve_burnin_app = lambda: self.resolve

    def tearDown(self):
        self.temp.cleanup()

    def test_filter_by_content_and_cache_per_refresh(self):
        state = self.backend.handle_renderer({'action':'burnin_refresh', 'payload':{}})
        self.assertEqual(state['burnin']['resolve_presets'], ['Proxy-h264-iFrame Render'])
        self.assertEqual(self.resolve.exports, ['Named burn empty', 'Proxy-h264-iFrame Render'])
        self.backend.handle_renderer({'action':'burnin_list', 'payload':{}})
        self.assertEqual(len(self.resolve.exports), 2)
        self.backend.handle_renderer({'action':'burnin_refresh', 'payload':{}})
        self.assertEqual(len(self.resolve.exports), 4)

    def test_direct_import_rejects_empty_by_content(self):
        with self.assertRaisesRegex(StageError, '^this preset has no burn-in items$'):
            self.backend.handle_renderer({'action':'burnin_import_resolve', 'payload':{'name':'Named burn empty'}})
        self.assertEqual(self.backend.burnin_store.list(), [])
        state = self.backend.handle_renderer({'action':'burnin_import_resolve', 'payload':{'name':'Proxy-h264-iFrame Render'}})
        self.assertEqual(len(state['burnin']['layout']['items']), 5)
        with self.assertRaises(StageError):
            self.backend.handle_renderer({'action':'burnin_import_resolve', 'payload':{'name':'PXM-PROBE-7'}})
