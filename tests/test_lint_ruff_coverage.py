"""Prove tools/lint.sh runs ruff over tests/ even when git exclude hides them."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINT_SH = ROOT / "tools" / "lint.sh"
RUFF = Path(os.environ.get("PROXYMITY_LINT_RUFF", Path.home() / ".cache/proxymity-lint/venv/bin/ruff"))


def ruff_cmd(root: Path, *, respect_gitignore: bool) -> list[str]:
    cmd = [str(RUFF), "check", "--no-cache", "--extend-exclude", "*.before-*"]
    if not respect_gitignore:
        cmd.append("--no-respect-gitignore")
    cmd.append(str(root))
    return cmd


class LintRuffCoverageTests(unittest.TestCase):
    def test_lint_sh_uses_no_respect_gitignore(self):
        text = LINT_SH.read_text(encoding="utf-8")
        self.assertIn("--no-respect-gitignore", text)

    def test_planted_unused_import_in_tests_dir_fails_when_lint_flags_used(self):
        if not RUFF.is_file():
            self.skipTest(f"ruff not installed at {RUFF}")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copy(ROOT / "ruff.toml", root / "ruff.toml")
            tests = root / "tests"
            tests.mkdir()
            (tests / "planted.py").write_text("import sys\nimport json\n\nVALUE = 1\n", encoding="utf-8")
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            exclude = root / ".git" / "info" / "exclude"
            exclude.parent.mkdir(parents=True, exist_ok=True)
            exclude.write_text("tests/\n", encoding="utf-8")

            hidden = subprocess.run(
                ruff_cmd(root, respect_gitignore=True),
                cwd=root,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(hidden.returncode, 0, hidden.stdout + hidden.stderr)

            found = subprocess.run(
                ruff_cmd(root, respect_gitignore=False),
                cwd=root,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(found.returncode, 1, found.stdout)
            self.assertIn("F401", found.stdout)


if __name__ == "__main__":
    unittest.main()