#!/usr/bin/env python3
"""Release string lint: forbid legacy product names and stale version text in shippable trees and zips.

Modes:
  release_strings_lint.py [repo_root]          tree scan (default cwd parent if run from tools/)
  release_strings_lint.py --package PATH       unzip or scan a release zip/folder
  release_strings_lint.py --staged [repo_root]   git diff --cached hygiene

Findings: path:line RULE text | excerpt
Exit 1 when any finding. Stdlib only.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

OLD_NAME_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"Proxy\s*\+\s*Dailies", re.I), "Proxy + Dailies"),
    (re.compile(r"Proxy\+Dailies", re.I), "Proxy+Dailies"),
    (re.compile(r"ProxyDailiesHost", re.I), "ProxyDailiesHost"),
    (re.compile(r"ProxyDailies", re.I), "ProxyDailies"),
    (re.compile(r"proxy-dailies", re.I), "proxy-dailies"),
    (re.compile(r"proxyrun", re.I), "proxyrun"),
    (re.compile(r"PROXYRUN_", re.I), "PROXYRUN_"),
]

VERSION_TOKEN_RE = re.compile(r"\b(v)?(0\.\d+\.\d+)(?:\s+beta)?\b", re.I)
PACKAGE_VERSION_RE = re.compile(r"Proxymity-(0\.\d+\.\d+)", re.I)
CSPROJ_VERSION_RE = re.compile(r"<(Version|AssemblyVersion|FileVersion)>([^<]+)</\1>")

TEXT_SUFFIXES = frozenset(
    {
        ".md",
        ".txt",
        ".html",
        ".htm",
        ".m",
        ".py",
        ".plist",
        ".csproj",
        ".json",
        ".ps1",
        ".bat",
        ".xml",
        ".props",
        ".targets",
        ".cs",
        ".js",
        ".sh",
    }
)

BINARY_GLOBS_MAC = ("**/app/native/Proxymity", "**/native/Proxymity")
BINARY_GLOBS_WIN = ("**/Proxymity.exe", "**/Proxymity.dll", "**/ProxymityHost.Core.dll")

SKIP_TREE_DIRS = frozenset(
    {
        "tests",
        "fixtures",
        "__pycache__",
        ".ruff_cache",
        "node_modules",
        "bin",
        "obj",
        "dist",
        "runs",
        "_scratch",
        "ui-native-evidence",
        ".git",
    }
)

DEV_ONLY_NAMES = frozenset(
    {
        "README-STAGE1.md",
        "RUNNER-PLAN.md",
        "SOURCES-AND-DECISIONS.md",
        "planning-cost-checkpoint.json",
        "release_strings_lint.py",
        "release_strings_allowlist.txt",
    }
)

VERSION_CHECK_NAMES = frozenset(
    {
        "README.md",
        "README.txt",
        "VERSION",
        "index.html",
        "get.ps1",
        "get.sh",
        "NOTICE",
        "CREDITS.md",
    }
)

PACKAGE_TEXT_SKIP = frozenset({".deps.json"})

STAGED_BAD_PARTS = (
    "result.txt",
    ".before-",
    "_scratch",
    "/bin/",
    "/obj/",
    "__pycache__",
    ".ruff_cache",
    "runs/",
    ".DS_Store",
)
STAGED_BAD_SUFFIX = (".log", ".zip")


class Allowlist:
    def __init__(self, path: Path):
        self.entries: list[tuple[str, str, str]] = []
        self.errors: list[str] = []
        if not path.is_file():
            return
        for lineno, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if " #" not in line:
                self.errors.append(f"{path}:{lineno} RS-ALLOWLIST missing reason after #")
                continue
            pat, reason = line.split(" #", 1)
            pat, reason = pat.strip(), reason.strip()
            if not reason:
                self.errors.append(f"{path}:{lineno} RS-ALLOWLIST empty reason")
                continue
            rule = ""
            if ":" in pat and pat.split(":", 1)[0].startswith("RS-"):
                rule, pat = pat.split(":", 1)
            self.entries.append((rule, pat, reason))

    def allows(self, rule: str, rel: str, line_no: int, line_text: str) -> bool:
        for ent_rule, pat, _ in self.entries:
            if ent_rule and ent_rule != rule:
                continue
            if ":" in pat:
                pfile, hint = pat.split(":", 1)
                if not _path_match(rel, pfile):
                    continue
                if hint.isdigit():
                    if int(hint) != line_no:
                        continue
                elif hint and hint not in line_text:
                    continue
                return True
            if _path_match(rel, pat):
                return True
        return False


def _path_match(rel: str, pattern: str) -> bool:
    rel = rel.replace("\\", "/")
    pattern = pattern.replace("\\", "/")
    if pattern == rel:
        return True
    if pattern.endswith("*") and rel.startswith(pattern[:-1]):
        return True
    if "**" in pattern:
        tail = pattern.split("**", 1)[1].lstrip("/")
        return rel.endswith(tail) or tail in rel
    return rel.endswith("/" + pattern) or rel == pattern


def repo_root_from_here(here: Path) -> Path:
    if here.name == "tools" and (here.parent / "proxymity").is_dir():
        return here.parent
    return here


def read_version(root: Path) -> str | None:
    vf = root / "VERSION"
    if not vf.is_file():
        return None
    v = vf.read_text(encoding="utf-8", errors="replace").strip()
    return v or None


def tree_path_excluded(rel: Path) -> bool:
    parts = rel.parts
    if any(p in SKIP_TREE_DIRS for p in parts):
        return True
    if any(".before-" in p for p in parts):
        return True
    if rel.suffix.lower() == ".png" and "type-probe" in parts:
        return True
    if rel.name in DEV_ONLY_NAMES:
        return True
    return False


def wants_version_check(rel: str, path: Path) -> bool:
    name = path.name
    if name in VERSION_CHECK_NAMES:
        return True
    if name.endswith(".plist"):
        return True
    if name.endswith(".csproj"):
        return True
    if rel.endswith(".m") or name.endswith(".m"):
        return True
    if rel.startswith("docs/") and name.endswith((".html", ".ps1", ".sh", ".md", ".txt")):
        return True
    if rel.startswith("installer") and name.endswith((".txt", ".md", ".html")):
        return True
    return False


def iter_tree_files(root: Path):
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        try:
            rel = path.relative_to(root)
        except ValueError:
            continue
        if tree_path_excluded(rel):
            continue
        if rel.suffix.lower() not in TEXT_SUFFIXES and rel.name not in {
            "VERSION",
            "NOTICE",
            "CREDITS.md",
            "Proxymity-page.html",
        }:
            continue
        if rel.parts[0] == "tests":
            continue
        yield path, rel.as_posix()


def scan_line_old_names(line: str) -> list[str]:
    hits = []
    for rx, label in OLD_NAME_PATTERNS:
        if rx.search(line):
            hits.append(label)
    return hits


def version_tokens_wrong(line: str, expected: str) -> list[str]:
    bad = []
    for m in VERSION_TOKEN_RE.finditer(line):
        found = m.group(2)
        if found != expected:
            bad.append(m.group(0))
    return bad


def is_history_line(line: str) -> bool:
    lower = line.lower()
    if any(k in lower for k in ("changelog", "release notes", "prior release", "older build", "was released")):
        return True
    if re.search(r"download\s+proxymity-0\.\d+\.\d+", lower) and "from" in lower:
        return True
    return False


def scan_versions_in_line(
    rel: str,
    lineno: int,
    line: str,
    allow: Allowlist,
    expected_version: str,
    findings: list[tuple[str, int, str, str]],
):
    if is_history_line(line):
        return
    for tok in version_tokens_wrong(line, expected_version):
        rule = "RS-VERSION"
        if allow.allows(rule, rel, lineno, line):
            continue
        findings.append((rel, lineno, rule, f"expected {expected_version}, saw {tok} | {line.strip()[:120]}"))


def csproj_version_findings(
    text: str,
    rel: str,
    allow: Allowlist,
    expected_version: str,
    findings: list[tuple[str, int, str, str]],
):
    for m in CSPROJ_VERSION_RE.finditer(text):
        val = m.group(2).strip()
        if val == expected_version or val.startswith(expected_version + "."):
            continue
        lineno = 1
        for i, raw in enumerate(text.splitlines(), 1):
            if m.group(0) in raw:
                lineno = i
                break
        line = m.group(0)
        rule = "RS-VERSION"
        if allow.allows(rule, rel, lineno, line):
            continue
        findings.append((rel, lineno, rule, f"expected {expected_version}, saw {val} in {m.group(1)} tag"))


def scan_text(
    path: Path,
    rel: str,
    allow: Allowlist,
    expected_version: str | None,
    findings: list[tuple[str, int, str, str]],
    *,
    version_check: bool,
):
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        findings.append((rel, 0, "RS-READ", str(exc)))
        return
    for lineno, line in enumerate(text.splitlines(), 1):
        for label in scan_line_old_names(line):
            rule = "RS-OLD-NAME"
            if allow.allows(rule, rel, lineno, line):
                continue
            findings.append((rel, lineno, rule, f"forbidden {label} | {line.strip()[:120]}"))
    if version_check and expected_version:
        if path.name.endswith(".csproj"):
            csproj_version_findings(text, rel, allow, expected_version, findings)
        else:
            for lineno, line in enumerate(text.splitlines(), 1):
                scan_versions_in_line(rel, lineno, line, allow, expected_version, findings)


def scan_strings_binary(bin_path: Path, rel: str, allow: Allowlist, findings: list):
    try:
        proc = subprocess.run(["strings", "-a", str(bin_path)], capture_output=True, check=False)
    except OSError:
        findings.append((rel, 0, "RS-BINARY", "strings command failed"))
        return
    data = proc.stdout.decode("utf-8", errors="replace")
    for lineno, line in enumerate(data.splitlines(), 1):
        for label in scan_line_old_names(line):
            rule = "RS-OLD-NAME"
            if allow.allows(rule, rel, lineno, line):
                continue
            findings.append((rel, lineno, rule, f"strings: forbidden {label} | {line.strip()[:120]}"))


def find_package_binaries(root: Path) -> list[tuple[Path, str]]:
    out: list[tuple[Path, str]] = []
    seen: set[str] = set()
    for pattern in BINARY_GLOBS_MAC + BINARY_GLOBS_WIN:
        for p in root.glob(pattern):
            if not p.is_file():
                continue
            rel = p.relative_to(root).as_posix()
            if rel in seen:
                continue
            seen.add(rel)
            out.append((p, rel))
    return out


def scan_tree(root: Path, allow_path: Path) -> int:
    allow = Allowlist(allow_path)
    findings: list[tuple[str, int, str, str]] = []
    for err in allow.errors:
        print(err)
        findings.append((str(allow_path), 0, "RS-ALLOWLIST", err.split(" ", 1)[-1]))

    version = read_version(root)
    if version is None:
        print(f"{root / 'VERSION'}:0 RS-VERSION missing VERSION file at repo root (version checks skipped)")

    for path, rel in iter_tree_files(root):
        if path.resolve() == allow_path.resolve():
            continue
        vcheck = bool(version) and wants_version_check(rel, path)
        scan_text(path, rel, allow, version, findings, version_check=vcheck)

    return emit(findings)


def emit(findings: list[tuple[str, int, str, str]]) -> int:
    for rel, lineno, rule, msg in sorted(findings):
        print(f"{rel}:{lineno} {rule} {msg}")
    return 1 if findings else 0


def scan_package(package: Path, allow_path: Path) -> int:
    allow = Allowlist(allow_path)
    findings: list[tuple[str, int, str, str]] = []
    for err in allow.errors:
        print(err)
        findings.append((str(allow_path), 0, "RS-ALLOWLIST", err))

    work: tempfile.TemporaryDirectory | None = None
    scan_root = package
    inner_prefix = ""
    if package.suffix.lower() == ".zip":
        work = tempfile.TemporaryDirectory(prefix="proxymity-lint-")
        dest = Path(work.name)
        with zipfile.ZipFile(package) as zf:
            zf.extractall(dest)
        tops = [p for p in dest.iterdir() if p.is_dir()]
        if len(tops) == 1:
            scan_root = tops[0]
            inner_prefix = tops[0].name + "/"
        else:
            scan_root = dest
        pkg_version = PACKAGE_VERSION_RE.search(package.name)
        expected = pkg_version.group(1) if pkg_version else None
    else:
        scan_root = package
        expected = None
        m = PACKAGE_VERSION_RE.search(package.name)
        if m:
            expected = m.group(1)
    vf = scan_root / "VERSION"
    if vf.is_file():
        expected = vf.read_text(encoding="utf-8", errors="replace").strip() or expected
    if expected is None:
        findings.append((package.name, 0, "RS-VERSION", "could not determine package version"))

    for path in sorted(scan_root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(scan_root).as_posix()
        if any(path.name.endswith(s) for s in PACKAGE_TEXT_SKIP):
            continue
        if path.suffix.lower() in TEXT_SUFFIXES or path.name in {"README.txt", "VERSION"}:
            full_rel = inner_prefix + rel
            at_root_readme = rel.endswith("README.txt") and rel.count("/") <= 1
            vcheck = at_root_readme or rel == "VERSION" or wants_version_check(rel, path)
            scan_text(path, full_rel, allow, expected, findings, version_check=vcheck)

    for bin_path, rel in find_package_binaries(scan_root):
        scan_strings_binary(bin_path, inner_prefix + rel, allow, findings)

    code = emit(findings)
    if work is not None:
        work.cleanup()
    return code


STAGED_MAX_FILE = 500 * 1024
STAGED_MAX_TOTAL = 20 * 1024 * 1024


def staged_path_bad(path: str) -> str | None:
    p = path.replace("\\", "/")
    if p == ".gitignore":
        return "staged .gitignore (.gitignore must not be committed from agent staging)"
    for needle in STAGED_BAD_PARTS:
        if needle in p:
            return f"forbidden staged path pattern ({needle})"
    if p.endswith(STAGED_BAD_SUFFIX):
        return "forbidden staged suffix"
    return None


def scan_staged(root: Path) -> int:
    findings: list[tuple[str, int, str, str]] = []
    proc = subprocess.run(
        ["git", "-C", str(root), "diff", "--cached", "--name-only", "-z"],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        print("RS-STAGED git diff --cached failed", file=sys.stderr)
        return 1
    names = [n.decode("utf-8", errors="replace") for n in proc.stdout.split(b"\0") if n]
    total = 0
    for name in names:
        bad = staged_path_bad(name)
        if bad:
            findings.append((name, 0, "RS-STAGED-PATH", bad))
            continue
        full = root / name
        if full.is_file():
            size = full.stat().st_size
            total += size
            if size > STAGED_MAX_FILE:
                findings.append((name, 0, "RS-STAGED-SIZE", f"staged file {size} bytes > {STAGED_MAX_FILE}"))
    if total > STAGED_MAX_TOTAL:
        findings.append(("(staged total)", 0, "RS-STAGED-SIZE", f"staged total {total} bytes > {STAGED_MAX_TOTAL}"))
    return emit(findings)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Release string and staging lint")
    parser.add_argument("--package", metavar="ZIP_OR_DIR", help="scan a built release zip or folder")
    parser.add_argument("--staged", action="store_true", help="lint git staged set")
    parser.add_argument("--allowlist", metavar="PATH", help="override allowlist file")
    parser.add_argument("root", nargs="?", help="repo root (default: parent of tools/)")
    args = parser.parse_args(argv)

    here = Path(__file__).resolve().parent
    root = Path(args.root).resolve() if args.root else repo_root_from_here(here)
    allow_path = Path(args.allowlist).resolve() if args.allowlist else here / "release_strings_allowlist.txt"

    if args.package:
        return scan_package(Path(args.package).resolve(), allow_path)
    if args.staged:
        return scan_staged(root)
    return scan_tree(root, allow_path)


if __name__ == "__main__":
    sys.exit(main())