#!/usr/bin/env python3
"""Build Proxymity-<version>-macOS.zip and optional publish artifacts."""
from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALLER_DIR = REPO_ROOT / "installer"
INSTALLER_SKIP = frozenset({"build_release.py", "get.sh.in"})

def _personal_pattern() -> re.Pattern[str]:
    needles = (
        "/" + "Users/",
        "roy" + "mcgregor",
        "Roys-" + "MacBook",
        "@" + "gmail.com",
        "mool" + "lc.com",
        "astra" + "-work",
        "model" + "-bench",
    )
    return re.compile("|".join(re.escape(fragment) for fragment in needles), re.IGNORECASE)


PERSONAL = _personal_pattern()

EXECUTABLE_INSTALLER = frozenset(
    {"install.sh", "uninstall.sh", "Install Proxymity.command"}
)

EXCLUDED_FROM_PACKAGE = {"proxymity/editorial/resolve_audition.py", "proxymity/editorial/resolve_music_cut.py"}

IGNORE_DIR_NAMES = frozenset(
    {"__pycache__", ".git", "tests", "tools", "runs", "astra" + "-work"}
)


def eprint(msg: str) -> None:
    print(msg, file=sys.stderr)


def fail(msg: str) -> None:
    eprint(msg)
    raise SystemExit(1)


def read_version() -> str:
    version_path = REPO_ROOT / "VERSION"
    if not version_path.is_file():
        fail("VERSION file is missing at the repo root.")
    version = version_path.read_text().strip()
    if not version:
        fail("VERSION file is empty.")
    return version


def shutil_ignore(_dir: str, names: list[str]) -> set[str]:
    skip: set[str] = set()
    for name in names:
        try:
            rel = (Path(_dir) / name).relative_to(REPO_ROOT).as_posix()
        except ValueError:
            rel = ""
        if rel in EXCLUDED_FROM_PACKAGE:
            skip.add(name)
        elif name in IGNORE_DIR_NAMES:
            skip.add(name)
        elif name == ".DS_Store":
            skip.add(name)
        elif name.endswith(".pyc") or name.lower().endswith(".log"):
            skip.add(name)
        elif ".before-" in name:
            skip.add(name)
    return skip


def copy_executable(src: Path, dst: Path) -> None:
    shutil.copy2(src, dst)
    mode = dst.stat().st_mode
    dst.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def copy_installer_tree(pkg: Path) -> None:
    if not INSTALLER_DIR.is_dir():
        fail(f"installer folder not found: {INSTALLER_DIR}")
    for entry in sorted(INSTALLER_DIR.iterdir()):
        if entry.name in INSTALLER_SKIP or entry.name in IGNORE_DIR_NAMES or ".before-" in entry.name or entry.name.lower().endswith(".log"):
            continue
        dst = pkg / entry.name
        if entry.is_dir():
            shutil.copytree(entry, dst, ignore=shutil_ignore, dirs_exist_ok=True)
        elif entry.is_file():
            if entry.name in EXECUTABLE_INSTALLER:
                copy_executable(entry, dst)
            else:
                shutil.copy2(entry, dst)


def copy_root_metadata(pkg: Path) -> None:
    for name in ("NOTICE", "CREDITS.md"):
        src = REPO_ROOT / name
        if not src.is_file():
            fail(f"Missing repo file required for the zip: {name}")
        shutil.copy2(src, pkg / name)
    licences = REPO_ROOT / "LICENSES.txt"
    if not licences.is_file():
        fail("LICENSES.txt is missing at the repo root.")
    shutil.copy2(licences, pkg / "LICENSES.txt")


def copy_native(pkg: Path) -> None:
    native_src = REPO_ROOT / "native"
    native_dst = pkg / "app" / "native"
    native_dst.mkdir(parents=True, exist_ok=True)
    if not native_src.is_dir():
        fail("native/ folder is missing.")
    for path in sorted(native_src.iterdir()):
        if path.suffix == ".py" or path.name == "Proxymity-page.html":
            shutil.copy2(path, native_dst / path.name)


def copy_proxymity(pkg: Path) -> None:
    src = REPO_ROOT / "proxymity"
    dst = pkg / "app" / "proxymity"
    if not src.is_dir():
        fail("proxymity/ package is missing.")
    shutil.copytree(src, dst, ignore=shutil_ignore, dirs_exist_ok=True)


def copy_resources(pkg: Path) -> None:
    res_dst = pkg / "app" / "resources"
    res_dst.mkdir(parents=True, exist_ok=True)
    mapping = (
        ("Proxymity.icns", "Proxymity.icns"),
        ("proxymity-512.png", "proxymity-512.png"),
    )
    for src_name, dst_name in mapping:
        src = REPO_ROOT / "resources" / src_name
        if not src.is_file():
            fail(f"Missing resource: resources/{src_name}")
        shutil.copy2(src, res_dst / dst_name)


def compile_host(pkg: Path) -> None:
    host_src = REPO_ROOT / "native-host" / "ProxymityHost.m"
    if not host_src.is_file():
        fail("native-host/ProxymityHost.m is missing.")
    host_out = pkg / "app" / "native" / "Proxymity"
    host_out.parent.mkdir(parents=True, exist_ok=True)
    if shutil.which("clang") is None:
        fail("clang is not on PATH. Install Xcode Command Line Tools and try again.")
    cmd = [
        "clang",
        "-fobjc-arc",
        "-Wall",
        "-Wno-deprecated-declarations",
        "-DPROXY_PRODUCTION=1",
        "-DPROXY_RELEASE=1",
        "-arch",
        "arm64",
        "-arch",
        "x86_64",
        "-mmacosx-version-min=12.0",
        "-framework",
        "Cocoa",
        "-framework",
        "WebKit",
        "-o",
        str(host_out),
        str(host_src),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        detail = (result.stdout + result.stderr).strip()
        fail(f"Host compile failed (clang exit {result.returncode}).\n{detail}")
    host_out.chmod(host_out.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def strings_output(path: Path) -> str:
    try:
        proc = subprocess.run(
            ["strings", "-a", str(path)],
            capture_output=True,
            text=True,
        )
    except OSError:
        return ""
    if proc.returncode != 0:
        return ""
    return proc.stdout


def scan_personal(pkg: Path) -> list[str]:
    hits: list[str] = []
    for path in sorted(pkg.rglob("*")):
        if not path.is_file():
            continue
        size = path.stat().st_size
        blob = strings_output(path) if size < 30_000_000 else ""
        if not blob:
            try:
                raw = path.read_bytes()
            except OSError:
                continue
            if len(raw) > 2_000_000:
                raw = raw[:2_000_000]
            blob = raw.decode("utf-8", errors="replace")
        if PERSONAL.search(blob):
            hits.append(str(path.relative_to(pkg)))
    return hits


def make_zip(pkg: Path, zip_path: Path) -> None:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    if zip_path.exists():
        zip_path.unlink()
    cmd = ["ditto", "-c", "-k", "--keepParent", str(pkg), str(zip_path)]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        fail(f"ditto failed to create zip: {(result.stdout + result.stderr).strip()}")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            block = fh.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def zip_file_count(zip_path: Path) -> int:
    import zipfile

    with zipfile.ZipFile(zip_path) as zf:
        return sum(1 for info in zf.infolist() if not info.is_dir())


def publish(zip_path: Path, version: str, digest: str, publish_dir: Path) -> None:
    publish_dir = publish_dir.resolve()
    download_dir = publish_dir / "download"
    download_dir.mkdir(parents=True, exist_ok=True)
    dest_zip = download_dir / zip_path.name
    shutil.copy2(zip_path, dest_zip)

    template = (INSTALLER_DIR / "get.sh.in").read_text(encoding="utf-8")
    if "@VERSION@" not in template or "@SHA256@" not in template:
        fail("get.sh.in is missing @VERSION@ or @SHA256@ placeholders.")
    script = template.replace("@VERSION@", version).replace("@SHA256@", digest)
    get_sh = publish_dir / "get.sh"
    get_sh.write_text(script, encoding="utf-8")
    get_sh.chmod(get_sh.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def build_package(out_dir: Path, version: str) -> Path:
    pkg_name = f"Proxymity-{version}"
    stage = out_dir / pkg_name
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)

    copy_installer_tree(stage)
    copy_root_metadata(stage)
    (stage / "app").mkdir(parents=True, exist_ok=True)
    copy_native(stage)
    copy_proxymity(stage)
    copy_resources(stage)
    compile_host(stage)
    return stage


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the Proxymity macOS release zip.")
    parser.add_argument(
        "--out",
        default="dist",
        help="Output directory for the staged folder and zip (default: dist).",
    )
    parser.add_argument(
        "--publish",
        metavar="DIR",
        help="Also write DIR/get.sh and DIR/download/<zip> with checksum filled in.",
    )
    args = parser.parse_args()

    version = read_version()
    out_dir = (REPO_ROOT / args.out).resolve() if not Path(args.out).is_absolute() else Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    pkg = build_package(out_dir, version)
    personal = scan_personal(pkg)
    if personal:
        fail(
            "Build refused: personal or workspace strings found in the package:\n"
            + "\n".join(f"  {p}" for p in personal[:20])
        )

    zip_path = out_dir / f"Proxymity-{version}-macOS.zip"
    make_zip(pkg, zip_path)
    digest = sha256_file(zip_path)
    count = zip_file_count(zip_path)
    size = zip_path.stat().st_size

    print(f"Proxymity: Zip path: {zip_path}")
    print(f"Proxymity: Zip size: {size} bytes")
    print(f"Proxymity: File count: {count}")
    print(f"Proxymity: SHA-256: {digest}")

    if args.publish:
        publish_dir = (
            Path(args.publish).resolve()
            if Path(args.publish).is_absolute()
            else (REPO_ROOT / args.publish).resolve()
        )
        publish(zip_path, version, digest, publish_dir)
        print(f"Proxymity: Published get.sh and zip under: {publish_dir}")


if __name__ == "__main__":
    main()
