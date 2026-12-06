"""Published get.ps1 must carry the same version, zip file name and SHA-256 as the zip the builder just wrote."""
from __future__ import annotations

import hashlib
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WIN = ROOT / 'installer-windows'
sys.path.insert(0, str(ROOT / 'tests'))

from test_install_windows_host import make_real_looking_host  # noqa: E402

_VERSION = re.compile(r"\$Version = '([^']+)'")
_SHA = re.compile(r"\$ExpectedSha256 = '([0-9a-f]{64})'")
_ZIPNAME = re.compile(r"\$ZipName = '([^']+)'")


def parse_get_ps1(text: str) -> dict[str, str]:
    version = _VERSION.search(text)
    sha = _SHA.search(text)
    zipname = _ZIPNAME.search(text)
    if not version or not sha or not zipname:
        raise AssertionError('get.ps1 is missing $Version, $ExpectedSha256 or $ZipName assignments')
    return {'version': version.group(1), 'sha256': sha.group(1), 'zipname': zipname.group(1)}


def assert_get_ps1_matches_zip(get_ps1: Path, zip_path: Path) -> dict[str, str]:
    """Return parsed fields after proving they match zip_path on disk."""
    if not zip_path.is_file():
        raise AssertionError('zip missing: %s' % zip_path)
    parsed = parse_get_ps1(get_ps1.read_text(encoding='utf-8'))
    actual_sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    if parsed['sha256'] != actual_sha:
        raise AssertionError('get.ps1 SHA-256 %s does not match zip %s' % (parsed['sha256'], actual_sha))
    if zip_path.name != parsed['zipname']:
        raise AssertionError('get.ps1 $ZipName %r is not the zip file name %r' % (parsed['zipname'], zip_path.name))
    prefix = 'Proxymity-%s-' % parsed['version']
    if not zip_path.name.startswith(prefix):
        raise AssertionError('zip name %r does not start with Proxymity-%s-' % (zip_path.name, parsed['version']))
    return parsed


class GetPs1PublishConsistency(unittest.TestCase):
    def test_publish_fills_get_ps1_from_template(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            host = make_real_looking_host(base / 'host')
            out, pub = base / 'out', base / 'pub'
            version = '0.9.3'
            proc = subprocess.run(
                [sys.executable, '-I', str(WIN / 'build_release_windows.py'),
                 '--version', version, '--out', str(out), '--host', str(host),
                 '--publish', str(pub), '--release-repo', 'someone/proxymity'],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            zip_path = out / ('Proxymity-%s-Windows-x64.zip' % version)
            get_ps1 = pub / 'get.ps1'
            self.assertTrue(get_ps1.is_file(), proc.stdout)
            parsed = assert_get_ps1_matches_zip(get_ps1, zip_path)
            self.assertEqual(parsed['version'], version)
            self.assertIn('Windows-x64.zip', parsed['zipname'])

    def test_wrong_sha_or_version_in_get_ps1_is_caught(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            host = make_real_looking_host(base / 'host')
            out, pub = base / 'out', base / 'pub'
            subprocess.run(
                [sys.executable, '-I', str(WIN / 'build_release_windows.py'),
                 '--version', '9.8.8', '--out', str(out), '--host', str(host),
                 '--publish', str(pub), '--release-repo', 'someone/proxymity'],
                check=True, capture_output=True, text=True,
            )
            zip_path = out / 'Proxymity-9.8.8-Windows-x64.zip'
            get_ps1 = pub / 'get.ps1'
            good = assert_get_ps1_matches_zip(get_ps1, zip_path)
            stale = get_ps1.read_text().replace(good['sha256'], 'f' * 64)
            get_ps1.write_text(stale, encoding='utf-8')
            with self.assertRaises(AssertionError):
                assert_get_ps1_matches_zip(get_ps1, zip_path)
            stale = get_ps1.read_text().replace("9.8.8", "0.0.1")
            get_ps1.write_text(stale, encoding='utf-8')
            with self.assertRaises(AssertionError):
                assert_get_ps1_matches_zip(get_ps1, zip_path)


if __name__ == '__main__':
    unittest.main()