"""Isolated tests for the direct Python dependency prompts; no real installs."""
import importlib.util
import io
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest import mock

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('win_installer_deps',ROOT/'installer-windows/install.py')
installer=importlib.util.module_from_spec(spec);sys.modules[spec.name]=installer;spec.loader.exec_module(installer)

class Console(io.StringIO):
    def isatty(self): return True

class Dependencies(unittest.TestCase):
    def test_yes_no_junk_eof_and_no_tty(self):
        for raw,want in [('Y\n',True),('yes\n',True),('No\n',False),('bad\n?\nnope\n',False),('',False)]:
            with self.subTest(raw=raw), mock.patch.dict(os.environ,{'PROXYMITY_SIMULATE_WINDOWS':'10.0.22631'},clear=True),mock.patch.object(sys,'stdin',Console(raw)):
                self.assertEqual(installer.dependency_consent(),want)
        with mock.patch.dict(os.environ,{'PROXYMITY_SIMULATE_WINDOWS':'10.0.22631'},clear=True),mock.patch.object(sys,'stdin',io.StringIO('yes\n')):
            self.assertFalse(installer.dependency_consent())
    def test_overrides(self):
        for env,want in [({'PROXYMITY_ASSUME_YES':'1'},True),({'PROXYMITY_ASSUME_NO':'1'},False),({'PROXYMITY_ASSUME_YES':'1','PROXYMITY_ASSUME_NO':'1'},False)]:
            with mock.patch.dict(os.environ,env,clear=True): self.assertEqual(installer.dependency_consent(),want)
    def test_fake_winget_only_after_consent(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);mark=root/'called';winget=root/'winget';winget.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$FAKE_MARK"\n');winget.chmod(0o755)
            env={'PATH':str(root),'FAKE_MARK':str(mark),'LOCALAPPDATA':str(root),'PROXYMITY_ASSUME_NO':'1'}
            with mock.patch.dict(os.environ,env,clear=True): self.assertFalse(installer.install_missing_dependencies({'needs_ffmpeg':True,'needs_webview2':True}))
            self.assertFalse(mark.exists())
            env['PROXYMITY_ASSUME_NO']='0';env['PROXYMITY_ASSUME_YES']='1'
            with mock.patch.dict(os.environ,env,clear=True): self.assertTrue(installer.install_missing_dependencies({'needs_ffmpeg':True,'needs_webview2':True}))
            flags=' --accept-package-agreements --accept-source-agreements'
            self.assertEqual(mark.read_text().splitlines(),['install --id Gyan.FFmpeg -e'+flags,'install --id Microsoft.EdgeWebView2Runtime -e'+flags])
    def test_no_winget_no_change(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ,{'PATH':d,'PROXYMITY_ASSUME_YES':'1'},clear=True):
            with mock.patch.object(installer,'dependency_consent',side_effect=AssertionError('must not ask')):
                out=io.StringIO()
                with mock.patch('sys.stdout',out): self.assertFalse(installer.install_missing_dependencies({'needs_ffmpeg':True,'needs_webview2':True}))
            for term in ('Python.Python.3.12','Gyan.FFmpeg','Microsoft.EdgeWebView2Runtime','python.org','gyan.dev','developer.microsoft.com'):
                self.assertIn(term,out.getvalue())
            self.assertEqual(list(Path(d).iterdir()),[])
    def test_winget_already_installed_codes_refresh_then_redetect(self):
        for code in (-1978335189,-1978335135,0x8A15002B,0x8A150061):
            with self.subTest(code=code), mock.patch.object(installer.shutil,'which',return_value='winget.exe'), mock.patch.object(installer,'dependency_consent',return_value=True), mock.patch.object(installer,'refresh_windows_path') as refresh, mock.patch.object(installer.subprocess,'run',return_value=mock.Mock(returncode=code)) as run:
                self.assertTrue(installer.install_missing_dependencies({'needs_ffmpeg':True,'needs_webview2':True}))
                self.assertEqual(run.call_count,2)
                refresh.assert_called_once_with()
                for call in run.call_args_list:
                    argv=call.args[0]
                    self.assertIn('--accept-package-agreements',argv)
                    self.assertIn('--accept-source-agreements',argv)
        source=Path(installer.__file__).read_text()
        self.assertIn('code, facts = preflight(cfg)',source.split('if install_missing_dependencies(facts):',1)[1])
    def test_other_winget_error_stops_with_package_and_code(self):
        with mock.patch.object(installer.shutil,'which',return_value='winget.exe'), mock.patch.object(installer,'dependency_consent',return_value=True), mock.patch.object(installer.subprocess,'run',return_value=mock.Mock(returncode=42)) as run:
            out=io.StringIO()
            with mock.patch('sys.stdout',out): self.assertFalse(installer.install_missing_dependencies({'needs_ffmpeg':True,'needs_webview2':True}))
            self.assertEqual(run.call_count,1)
            self.assertIn('Gyan.FFmpeg',out.getvalue())
            self.assertIn('exit 42',out.getvalue())
    def test_uac_warning_before_consent(self):
        events=[]
        with mock.patch.object(installer.shutil,'which',return_value='winget.exe'), mock.patch.object(installer,'say',side_effect=lambda line: events.append(line)), mock.patch.object(installer,'dependency_consent',side_effect=lambda: events.append('CONSENT') or False):
            self.assertFalse(installer.install_missing_dependencies({'needs_webview2':True}))
        self.assertTrue(any('permission (UAC) prompt' in line for line in events[:events.index('CONSENT')]))
    def test_bootstrap_winget_and_check_guards(self):
        script=(ROOT/'installer-windows/bootstrap.ps1').read_text()
        installs=re.findall(r'& \$winget\.Source install [^\n]+',script)
        self.assertEqual(len(installs),3)
        for line in installs:
            self.assertIn('--accept-package-agreements',line)
            self.assertIn('--accept-source-agreements',line)
            self.assertIn('Winget-Result',line)
        self.assertIn('0x8A15002B',script)
        self.assertIn('0x8A150061',script)
        self.assertLess(script.index('$winget = Get-Command winget.exe'),script.index('if (-not (Ask))'))
        self.assertLess(script.index('permission (UAC) prompt'),script.index('if (-not (Ask))'))
        self.assertIn("if ($Check) { Manual",script)
        self.assertIn("$ErrorActionPreference = 'SilentlyContinue'",script)
