"""Hermetic tests for tools/release_strings_lint.py."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINT = ROOT / "tools" / "release_strings_lint.py"
ALLOW = ROOT / "tools" / "release_strings_allowlist.txt"


def run_lint(*args: str) -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, str(LINT), *args]
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=False)


class ReleaseStringsLintTests(unittest.TestCase):
    def test_old_name_in_tree_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "VERSION").write_text("0.9.3\n", encoding="utf-8")
            native = root / "native"
            native.mkdir()
            (native / "note.txt").write_text("usage: ProxyDailiesHost\n", encoding="utf-8")
            proc = run_lint(str(root))
            self.assertEqual(proc.returncode, 1)
            self.assertIn("ProxyDailiesHost", proc.stdout)
            self.assertIn("RS-OLD-NAME", proc.stdout)

    def test_stale_version_in_tree_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "VERSION").write_text("0.9.3\n", encoding="utf-8")
            (root / "README.md").write_text("Proxymity 0.9.2 beta\n", encoding="utf-8")
            proc = run_lint(str(root))
            self.assertEqual(proc.returncode, 1)
            self.assertIn("RS-VERSION", proc.stdout)
            self.assertIn("0.9.2", proc.stdout)

    def test_allowlisted_line_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "VERSION").write_text("0.9.3\n", encoding="utf-8")
            target = root / "docs" / "history.md"
            target.parent.mkdir(parents=True)
            target.write_text("We shipped ProxyDailies once.\n", encoding="utf-8")
            allow = Path(tmp) / "custom-allow.txt"
            allow.write_text("docs/history.md:ProxyDailies # one-time release note\n", encoding="utf-8")
            proc = run_lint("--allowlist", str(allow), str(root))
            self.assertEqual(proc.returncode, 0, proc.stdout)

    def test_allowlist_missing_reason_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            allow = Path(tmp) / "bad-allow.txt"
            allow.write_text("README.md:bad\n", encoding="utf-8")
            root = Path(tmp)
            (root / "VERSION").write_text("0.9.3\n", encoding="utf-8")
            (root / "README.md").write_text("ok\n", encoding="utf-8")
            proc = run_lint("--allowlist", str(allow), str(root))
            self.assertEqual(proc.returncode, 1)
            self.assertIn("RS-ALLOWLIST", proc.stdout)

    def test_package_zip_fails_on_readme_and_binary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inner = root / "Proxymity-0.9.3"
            inner.mkdir()
            (inner / "README.txt").write_text("Proxymity 0.9.2 beta\n", encoding="utf-8")
            app = inner / "app" / "native"
            app.mkdir(parents=True)
            bin_path = app / "Proxymity"
            bin_path.write_bytes(b"usage: ProxyDailiesHost\x00ProxyDailiesMainWindow")
            zpath = root / "Proxymity-0.9.3-macOS.zip"
            with zipfile.ZipFile(zpath, "w") as zf:
                for p in inner.rglob("*"):
                    if p.is_file():
                        zf.write(p, p.relative_to(root))
            proc = run_lint("--package", str(zpath))
            self.assertEqual(proc.returncode, 1)
            self.assertIn("0.9.2", proc.stdout)
            self.assertIn("ProxyDailiesHost", proc.stdout)

    def test_staged_hygiene(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.name", "t"], cwd=root, check=True)
            big = root / "big.bin"
            big.write_bytes(b"x" * 600_000)
            (root / "result.txt").write_text("x\n", encoding="utf-8")
            (root / ".gitignore").write_text("\n", encoding="utf-8")
            subprocess.run(["git", "add", "big.bin", "result.txt", ".gitignore"], cwd=root, check=True)
            proc = run_lint("--staged", str(root))
            self.assertEqual(proc.returncode, 1)
            self.assertIn("RS-STAGED", proc.stdout)
            self.assertIn(".gitignore", proc.stdout)
            subprocess.run(["git", "reset", "-q"], cwd=root, check=True)
            (root / "small.txt").write_text("hello\n", encoding="utf-8")
            subprocess.run(["git", "add", "small.txt"], cwd=root, check=True)
            proc2 = run_lint("--staged", str(root))
            self.assertEqual(proc2.returncode, 0)

    def test_ship_allowlist_has_reason(self):
        text = ALLOW.read_text(encoding="utf-8")
        self.assertIn("NAMING.md", text)
        self.assertTrue(any(" #" in ln for ln in text.splitlines()))


if __name__ == "__main__":
    unittest.main()