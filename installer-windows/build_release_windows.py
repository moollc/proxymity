#!/usr/bin/env python3
"""Build Proxymity-<version>-Windows.zip from the dev tree (mirrors installer/build_release.py of the macOS release).

    python build_release_windows.py [--version X.Y.Z] [--out DIR] [--publish DIR] [--host DIR] [--release-repo OWNER/REPO]

--host DIR is the published self-contained folder of the Windows window (`dotnet publish -r win-x64`, PublishSingleFile=false): it goes into the
package as host/ and the zip is named Proxymity-<ver>-Windows-x64.zip. Without --host the zip has no window (preview build, name ...-Windows.zip).
The host folder is refused unless Proxymity.exe is a PE32+ x86-64 file, the .NET runtime files are there, and there is no .pdb, .DS_Store or
link. With --host, --publish writes only get.ps1 (the zip is a GitHub Release asset, not a GitHub Pages file; see RELEASING-WINDOWS.md).
Nothing is deleted: an older stage folder or zip with the same name is renamed to "<name>.old-<stamp>".
Same junk and personal-string rules as the macOS builder (.DS_Store, __pycache__, .pyc, .before-*, tests, tools, runs, personal strings),
and the personal-string scan reads every file as UTF-8 and as UTF-16LE (the .NET files keep their strings in both)."""
from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import sys
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
# Files of this folder that go to the package root. Everything else here (builder, checks, simulator, templates) stays in the dev tree.
INSTALLER_FILES = ("Install Proxymity.bat", "Uninstall Proxymity.bat", "install.py", "uninstall.py", "launcher.py.in", "README.txt", "bootstrap.ps1", "START HERE - if Windows blocks the installer.txt")
CRLF_SUFFIXES = (".bat", ".txt")
ZIP_TIME = (2026, 11, 13, 0, 0, 0)   # fixed, so the same tree gives the same zip bytes
IGNORE_DIR_NAMES = frozenset({"__pycache__", ".git", "tests", "tools", "runs", "astra" + "-work"})
EXCLUDED_FROM_PACKAGE = {"proxymity/editorial/resolve_audition.py", "proxymity/editorial/resolve_music_cut.py"}
HOST_REQUIRED = ("Proxymity.exe", "Proxymity.dll", "Proxymity.runtimeconfig.json", "Proxymity.deps.json", "ProxymityHost.Core.dll")
PLACEHOLDER_REPO = "OWNER/REPO"
PE_MACHINE_X64 = 0x8664
PE_MAGIC_PE32_PLUS = 0x20B
WINDOW_STATUS_NONE = """THIS BUILD HAS NO WINDOW YET. The installer, the Resolve menu entry and the
Python program are here, but the Windows window (app\\native\\Proxymity.exe)
is not included, so Workspace > Scripts > Proxymity says so and stops.
Windows is not supported until a build with the window has been tested on a
real PC with Resolve Studio."""
WINDOW_STATUS_HOST = """THIS IS A TEST BUILD (Windows, 64-bit Intel/AMD only). It includes the Windows
window (Proxymity.exe, in the folder "host"), but it has never run on a real PC
yet. Windows is not supported until it has been tested on a real PC with
Resolve Studio. It is not signed: see below for what SmartScreen shows."""


def _personal_pattern() -> re.Pattern[str]:
    needles = ("/" + "Users/", "roy" + "mcgregor", "Roys-" + "MacBook", "@" + "gmail.com", "mool" + "lc.com", "astra" + "-work", "model" + "-bench")
    return re.compile("|".join(re.escape(n) for n in needles), re.IGNORECASE)


PERSONAL = _personal_pattern()


def fail(msg: str) -> None:
    print(msg, file=sys.stderr)
    raise SystemExit(1)


def stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def move_aside(path: Path) -> None:
    if not (path.exists() or path.is_symlink()):
        return
    dest = path.with_name("%s.old-%s" % (path.name, stamp()))
    n = 0
    while dest.exists():
        n += 1
        dest = path.with_name("%s.old-%s-%d" % (path.name, stamp(), n))
    path.rename(dest)
    print("Proxymity: Moved the previous %s aside to: %s" % (path.name, dest))


def read_version(arg: str | None) -> str:
    version = arg
    if not version:
        path = REPO_ROOT / "VERSION"
        if not path.is_file():
            fail("No VERSION file at %s. Pass --version X.Y.Z." % REPO_ROOT)
        version = path.read_text().strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        fail("Version must look like 0.9.1, got %r." % version)
    return version


def ignore(_dir: str, names: list[str]) -> set[str]:
    skipped = {n for n in names if n in IGNORE_DIR_NAMES or n == ".DS_Store" or n.endswith(".pyc") or n.lower().endswith(".log") or ".before-" in n}
    for name in names:
        try:
            rel = (Path(_dir) / name).relative_to(REPO_ROOT).as_posix()
        except ValueError:
            continue
        if rel in EXCLUDED_FROM_PACKAGE:
            skipped.add(name)
    return skipped


def host_ignore(_dir: str, names: list[str]) -> set[str]:
    return {n for n in names if n == ".DS_Store" or ".before-" in n or n.lower().endswith(".log")}


def write_text_crlf(src: Path, dst: Path) -> None:
    data = src.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    if src.suffix == ".bat":
        try:
            data.decode("ascii")
        except UnicodeDecodeError:
            fail("%s must be plain ASCII (cmd reads it in the old code page)." % src.name)
    dst.write_bytes(data)


def build_package(out_dir: Path, version: str, host: Path | None = None) -> Path:
    stage = out_dir / ("Proxymity-%s" % version)
    move_aside(stage)
    (stage / "app" / "native").mkdir(parents=True)
    for name in INSTALLER_FILES:
        src = HERE / name
        if not src.is_file():
            fail("Missing installer file: %s" % name)
        if src.suffix in CRLF_SUFFIXES:
            write_text_crlf(src, stage / name)
        else:
            shutil.copy2(src, stage / name)
    for name in ("NOTICE", "CREDITS.md", "requirements.txt", "LICENSES.txt"):
        if not (REPO_ROOT / name).is_file():
            fail("Missing repo file required for the zip: %s" % name)
        shutil.copy2(REPO_ROOT / name, stage / name)
    native = REPO_ROOT / "native"
    for path in sorted(native.iterdir()):
        if path.suffix == ".py" or path.name == "Proxymity-page.html":
            shutil.copy2(path, stage / "app" / "native" / path.name)
    status = WINDOW_STATUS_HOST if host else WINDOW_STATUS_NONE
    readme = (stage / "README.txt").read_bytes().decode("utf-8")
    if "@WINDOW_STATUS@" not in readme:
        fail("README.txt has no @WINDOW_STATUS@ line.")
    (stage / "README.txt").write_bytes(readme.replace("@WINDOW_STATUS@", status.replace("\n", "\r\n")).encode("utf-8"))
    if host:
        validate_host(host, {p.name for p in (stage / "app" / "native").iterdir()})
        shutil.copytree(host, stage / "host", ignore=host_ignore)
    shutil.copytree(REPO_ROOT / "proxymity", stage / "app" / "proxymity", ignore=ignore)
    (stage / "app" / "resources").mkdir()
    icon = REPO_ROOT / "resources" / "proxymity-512.png"
    if not icon.is_file():
        fail("Missing resource: resources/proxymity-512.png")
    shutil.copy2(icon, stage / "app" / "resources" / icon.name)
    if not (stage / "app" / "proxymity" / "osdeps.py").is_file():
        fail("proxymity/osdeps.py is missing from the package (W1 layer).")
    return stage


def _needles() -> list[str]:
    return [p.replace("\\", "") for p in PERSONAL.pattern.split("|")]


def personal_in_bytes(data: bytes) -> bool:
    """True when any personal needle is in `data` as UTF-8 or as UTF-16LE (ASCII case ignored, which is what bytes.lower() does)."""
    low = data.lower()
    for needle in _needles():
        n = needle.lower()
        if n.encode("utf-8") in low or n.encode("utf-16-le") in low:
            return True
    return False


def scan_personal(pkg: Path) -> list[str]:
    hits = []
    for path in sorted(pkg.rglob("*")):
        if path.is_file() and personal_in_bytes(path.read_bytes()):
            hits.append(str(path.relative_to(pkg)))
    return hits


def pe_kind(path: Path) -> str:
    """'PE32+ x86-64', 'PE32+ other', 'PE32 ...' or 'not PE', read from the file's own headers."""
    with path.open("rb") as fh:
        head = fh.read(64)
        if len(head) < 64 or head[:2] != b"MZ":
            return "not PE"
        fh.seek(int.from_bytes(head[60:64], "little"))
        sig = fh.read(26)
    if len(sig) < 26 or sig[:4] != b"PE\0\0":
        return "not PE"
    machine = int.from_bytes(sig[4:6], "little")
    magic = int.from_bytes(sig[24:26], "little")
    if magic == PE_MAGIC_PE32_PLUS:
        return "PE32+ x86-64" if machine == PE_MACHINE_X64 else "PE32+ machine 0x%x" % machine
    return "PE32 machine 0x%x" % machine


def validate_host(host: Path, native_names: set[str]) -> None:
    if not host.is_dir():
        fail("--host %s is not a folder." % host)
    for name in HOST_REQUIRED:
        if not (host / name).is_file():
            fail("Host folder lacks %s (publish with -r win-x64 --self-contained, PublishSingleFile=false)." % name)
    if pe_kind(host / "Proxymity.exe") != "PE32+ x86-64":
        fail("Proxymity.exe is %s, not PE32+ x86-64. Only the x64 build is packaged." % pe_kind(host / "Proxymity.exe"))
    for path in sorted(host.rglob("*")):
        rel = path.relative_to(host).as_posix()
        if path.is_symlink():
            fail("Host folder holds a link: %s" % rel)
        if path.is_file() and (path.suffix.lower() in (".pdb", ".log") or path.name == ".DS_Store" or ".before-" in path.name):
            fail("Host folder holds a file that must not ship: %s" % rel)
        if path.is_file() and "/" not in rel and path.name in native_names:
            fail("Host file %s has the same name as an app file." % rel)


def make_zip(pkg: Path, zip_path: Path) -> None:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    move_aside(zip_path)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path in sorted(pkg.rglob("*"), key=lambda p: p.relative_to(pkg).as_posix()):
            if path.is_file():
                info = zipfile.ZipInfo("%s/%s" % (pkg.name, path.relative_to(pkg).as_posix()), ZIP_TIME)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                zf.writestr(info, path.read_bytes(), compresslevel=9)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def zip_url_base(version: str, with_host: bool, repo: str) -> str:
    """Where get.ps1 downloads the zip from: the site for the preview zip, a GitHub Release asset for the real one."""
    if with_host:
        return "https://github.com/%s/releases/download/v%s/" % (repo, version)
    return "https://proxymity.moo.llc/download/"


def publish(zip_path: Path, version: str, digest: str, publish_dir: Path, with_host: bool = False, repo: str = PLACEHOLDER_REPO) -> None:
    publish_dir.mkdir(parents=True, exist_ok=True)
    if not with_host:
        (publish_dir / "download").mkdir(parents=True, exist_ok=True)
        shutil.copy2(zip_path, publish_dir / "download" / zip_path.name)
    template = (HERE / "get.ps1.in").read_text(encoding="utf-8")
    for token in ("@VERSION@", "@SHA256@", "@ZIPNAME@", "@ZIPURLBASE@"):
        if token not in template:
            fail("get.ps1.in is missing %s." % token)
    script = (template.replace("@VERSION@", version).replace("@SHA256@", digest).replace("@ZIPNAME@", zip_path.name)
              .replace("@ZIPURLBASE@", zip_url_base(version, with_host, repo)))
    try:
        script.encode("ascii")
    except UnicodeEncodeError:
        fail("get.ps1 must be plain ASCII (Windows PowerShell 5.1 reads BOM-less files in the old code page).")
    (publish_dir / "get.ps1").write_text(script, encoding="utf-8", newline="\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the Proxymity Windows release zip.")
    parser.add_argument("--version", help="X.Y.Z (default: VERSION file at the dev tree root)")
    parser.add_argument("--out", default="dist-windows", help="output folder for the staged folder and zip")
    parser.add_argument("--publish", metavar="DIR", help="also write DIR/get.ps1 (and, without --host, DIR/download/<zip>) with the checksum filled in")
    parser.add_argument("--host", metavar="DIR", help="published self-contained win-x64 folder of the Windows window; makes Proxymity-<ver>-Windows-x64.zip")
    parser.add_argument("--release-repo", default=PLACEHOLDER_REPO, metavar="OWNER/REPO",
                        help="GitHub repository that holds the release asset (get.ps1 downloads from it; push-checks refuse the %s placeholder)" % PLACEHOLDER_REPO)
    args = parser.parse_args()
    version = read_version(args.version)
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.release_repo):
        fail("--release-repo must look like OWNER/REPO.")
    host = (Path(args.host) if Path(args.host).is_absolute() else Path.cwd() / args.host).resolve() if args.host else None
    out_dir = Path(args.out) if Path(args.out).is_absolute() else Path.cwd() / args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    pkg = build_package(out_dir, version, host)
    hits = scan_personal(pkg)
    if hits:
        fail("Build refused: personal or workspace strings found in the package:\n" + "\n".join("  " + h for h in hits[:20]))
    zip_path = out_dir / ("Proxymity-%s-Windows%s.zip" % (version, "-x64" if host else ""))
    make_zip(pkg, zip_path)
    digest = sha256_file(zip_path)
    with zipfile.ZipFile(zip_path) as zf:
        count = sum(1 for i in zf.infolist() if not i.is_dir())
    print("Proxymity: Zip path: %s" % zip_path)
    print("Proxymity: Zip size: %d bytes" % zip_path.stat().st_size)
    print("Proxymity: File count: %d" % count)
    if host:
        print("Proxymity: Host folder in the package: %d files, %d bytes" % (
            sum(1 for p in (pkg / "host").rglob("*") if p.is_file()), sum(p.stat().st_size for p in (pkg / "host").rglob("*") if p.is_file())))
    print("Proxymity: SHA-256: %s" % digest)
    if args.publish:
        pub = Path(args.publish) if Path(args.publish).is_absolute() else Path.cwd() / args.publish
        publish(zip_path, version, digest, pub, bool(host), args.release_repo)
        print("Proxymity: Published get.ps1%s under: %s" % ("" if host else " and the zip", pub))
        if host:
            print("Proxymity: The zip is NOT copied there: upload it as a GitHub Release asset (RELEASING-WINDOWS.md).")


if __name__ == "__main__":
    main()
