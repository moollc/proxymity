#!/usr/bin/env python3
"""Release checks for the Proxymity Windows zip (called by push-checks-windows.sh).

    python check_release_windows.py [--smoke] ZIP [GET_PS1]      (GET_PS1 default: get.ps1 two folders up from the zip: <pub>/download/x.zip -> <pub>/get.ps1)

Checks: zip name and version, required files, no junk, no personal strings (every file, UTF-8 and UTF-16LE), every text file has the strings it
must, CRLF in .bat/.txt, get.ps1 (checksum equals the zip, version, zip name, at most 60 lines, plain ASCII, passes the installer's exit code on), requirements.txt (every package pinned with ==; hashes too unless --smoke), and install.py --check / uninstall.py
run from the UNZIPPED package under the simulated Windows (sim_env.py). A Windows-x64 zip (with the window) must also have host/Proxymity.exe as
a PE32+ x86-64 file, the other native x64 files in host/ as x86-64, no .pdb, and install.py must refuse the package once host/ is taken away.
get.ps1 must not still point at the OWNER/REPO placeholder, and requirements.txt must carry --hash lines, unless --smoke (a hand-carried test zip). Extracts into a temp folder that is removed
when the checks end."""
from __future__ import annotations

import hashlib
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from build_release_windows import PLACEHOLDER_REPO, pe_kind, personal_in_bytes  # noqa: E402

REQUIRED_FILES = ("Install Proxymity.bat", "Uninstall Proxymity.bat", "install.py", "uninstall.py", "launcher.py.in", "README.txt", "NOTICE",
                  "CREDITS.md", "LICENSES.txt", "bootstrap.ps1", "START HERE - if Windows blocks the installer.txt", "requirements.txt", "app/native/backend_prod.py", "app/native/Proxymity-page.html", "app/proxymity/osdeps.py",
                  "app/proxymity/windows_selftest.py", "app/resources/proxymity-512.png")
HOST_FILES = ("host/Proxymity.exe", "host/Proxymity.dll", "host/Proxymity.runtimeconfig.json", "host/Proxymity.deps.json", "host/ProxymityHost.Core.dll")
MUST_HAVE = {
    "Install Proxymity.bat": ("bootstrap.ps1", "powershell.exe", "PROXYMITY_NO_PAUSE"),
    "bootstrap.ps1": ("python.org/downloads/windows", "install.py", "py.exe", "Gyan.FFmpeg", "WebView2Runtime"),
    "Uninstall Proxymity.bat": ("python.org/downloads/windows", "uninstall.py"),
    "install.py": ("SmartScreen", "libx264", "WebView2", "Python 3.11", "old-", "not code-signed"),
    "uninstall.py": ("Nothing was deleted", "-removed-"),
    "launcher.py.in": ("The Windows window is not included in this build", "@PREFIX@", "@APP@", "@PYTHON@", "@DATA@", "@MODULES@", "@FFDIR@"),
    "README.txt": ("not signed", "SmartScreen", "winget install", "Windows is not supported until", "get.ps1"),
    "requirements.txt": ("psutil", "pillow", "numpy"),
}
JUNK = re.compile(r"(^|/)\.DS_Store$|__MACOSX|\.before-|(^|/)(runs|tests|tools|winhost|__pycache__)/|\.pyc$|\.pdb$|app/native/Proxymity(\.exe)?$")
GET_PS1_MAX_LINES = 60
problems: list[str] = []


def requirement_problems(text: str, smoke: bool) -> list[str]:
    """Every package line needs an exact == pin; without --smoke it also needs at least one --hash=sha256: (hash-checking mode)."""
    found = []
    logical = re.sub(r"\\\s*\n", " ", text)
    for line in logical.splitlines():
        line = line.split(" #")[0].strip()
        if not line or line.startswith("#"):
            continue
        name = re.split(r"[=<>!~;\s]", line, maxsplit=1)[0]
        if not re.match(r"^[A-Za-z0-9_.-]+==[A-Za-z0-9_.!+]+\s*(;|--hash|$)", line):
            found.append("%s is not pinned to one exact version (name==version)" % (name or line))
        elif not smoke and not re.search(r"--hash=sha256:[0-9a-f]{64}", line):
            found.append("%s has no --hash=sha256: line (add the hashes: RELEASING-WINDOWS.md, Pin the dependency hashes)" % name)
    return found


def bad(msg: str) -> None:
    problems.append(msg)
    print("FAIL  " + msg)


def main(argv: list[str]) -> int:
    smoke = "--smoke" in argv
    argv = [a for a in argv if a != "--smoke"]
    if not argv:
        print("usage: check_release_windows.py [--smoke] ZIP [GET_PS1]")
        return 2
    zip_path = Path(argv[0]).resolve()
    get_ps1 = Path(argv[1]) if len(argv) > 1 else zip_path.parent.parent / "get.ps1"
    m = re.fullmatch(r"Proxymity-(\d+\.\d+\.\d+)-Windows(-x64)?\.zip", zip_path.name)
    if not m:
        print("FAIL  zip name is not Proxymity-X.Y.Z-Windows.zip or Proxymity-X.Y.Z-Windows-x64.zip: %s" % zip_path.name)
        return 1
    version = m.group(1)
    with_host = bool(m.group(2))
    top = "Proxymity-%s/" % version
    version_file = Path.cwd() / "VERSION"
    if version_file.is_file() and version_file.read_text().strip() != version:
        bad("VERSION (%s) does not match the zip (%s)" % (version_file.read_text().strip(), version))
    try:
        zf = zipfile.ZipFile(zip_path)
        names = [i.filename for i in zf.infolist() if not i.is_dir()]
    except (OSError, zipfile.BadZipFile):
        print("FAIL  %s cannot be read" % zip_path)
        return 1
    if zf.testzip():
        bad("zip failed its own CRC test")
    if any(not n.startswith(top) for n in names):
        bad("zip has entries outside %s" % top)
    rel = [n[len(top):] for n in names if n.startswith(top)]
    for req in REQUIRED_FILES + (HOST_FILES if with_host else ()):
        if req not in rel:
            bad("zip is missing %s" % req)
    if not with_host and any(r.startswith("host/") for r in rel):
        bad("the preview zip (no -x64 in its name) holds a host/ folder")
    for r in rel:
        if JUNK.search(r):
            bad("zip contains junk or a part that must not ship: %s" % r)

    sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    if not get_ps1.is_file():
        bad("get.ps1 not found at %s" % get_ps1)
    else:
        text = get_ps1.read_text(encoding="utf-8")
        got = re.search(r"^\$ExpectedSha256 = '([0-9a-f]{64})'$", text, re.M)
        ver = re.search(r"^\$Version = '([^']*)'$", text, re.M)
        if not got or got.group(1) != sha:
            bad("get.ps1 checksum (%s) does not match the zip (%s)" % (got.group(1) if got else "none", sha))
        if not ver or ver.group(1) != version:
            bad("get.ps1 version (%s) does not match the zip (%s)" % (ver.group(1) if ver else "none", version))
        if "$ZipName = '%s'" % zip_path.name not in text:
            bad("get.ps1 does not name the zip %s" % zip_path.name)
        if PLACEHOLDER_REPO in text:
            if smoke:
                print("NOTE  get.ps1 still points at %s (allowed with --smoke; set it with --release-repo before releasing)" % PLACEHOLDER_REPO)
            else:
                bad("get.ps1 still points at the %s placeholder (build with --release-repo)" % PLACEHOLDER_REPO)
        if len(text.splitlines()) > GET_PS1_MAX_LINES:
            bad("get.ps1 is %d lines (limit: %d)" % (len(text.splitlines()), GET_PS1_MAX_LINES))
        if not text.isascii():
            bad("get.ps1 is not plain ASCII")
        for s in ("Get-FileHash", "Expand-Archive", "Install Proxymity.bat", "$ZipUrl", "-PassThru", "ExitCode", "OldNoPause", "throw"):
            if s not in text:
                bad("get.ps1 lacks %r" % s)

    reqs = zf.read(top + "requirements.txt").decode("utf-8", errors="replace") if (top + "requirements.txt") in names else ""
    for problem in requirement_problems(reqs, smoke):
        bad("requirements.txt: " + problem)
    if smoke and reqs and "--hash=" not in reqs:
        print("NOTE  requirements.txt has exact pins but no hashes (allowed with --smoke; see RELEASING-WINDOWS.md before releasing)")
    with tempfile.TemporaryDirectory(prefix="push-checks-windows.") as tmp:
        root = Path(tmp)
        zf.extractall(root / "pkg")
        pkg = root / "pkg" / ("Proxymity-%s" % version)
        for path in sorted(pkg.rglob("*")):
            if path.is_file() and personal_in_bytes(path.read_bytes()):
                bad("personal string (UTF-8 or UTF-16LE) in %s" % path.relative_to(pkg))
        if with_host:
            host = pkg / "host"
            if pe_kind(host / "Proxymity.exe") != "PE32+ x86-64":
                bad("host/Proxymity.exe is %s, expected PE32+ x86-64" % pe_kind(host / "Proxymity.exe"))
            for native in sorted(host.rglob("*.dll")):
                kind = pe_kind(native)
                if "native" in native.relative_to(host).parts and kind != "PE32+ x86-64":
                    bad("%s is %s, expected PE32+ x86-64" % (native.relative_to(host).as_posix(), kind))
            if any(p.suffix.lower() == ".pdb" for p in host.rglob("*")):
                bad("host/ holds a .pdb file")
            if list(host.rglob(".DS_Store")):
                bad("host/ holds a .DS_Store file")
        for name, needles in MUST_HAVE.items():
            f = pkg / name
            body = f.read_text(encoding="utf-8", errors="replace") if f.is_file() else ""
            for needle in needles:
                if needle not in body:
                    bad("%s lacks the required text %r" % (name, needle))
        for name in ("Install Proxymity.bat", "Uninstall Proxymity.bat", "README.txt"):
            f = pkg / name
            if f.is_file():
                raw = f.read_bytes()
                if raw.count(b"\n") != raw.count(b"\r\n"):
                    bad("%s does not use Windows (CRLF) line endings" % name)
                if name.endswith(".bat") and not raw.isascii():
                    bad("%s is not plain ASCII" % name)
        sim = [sys.executable, "-I", str(HERE / "sim_env.py")]
        for case, want, script in (("all-good", 0, "install.py"), ("no-resolve", 11, "install.py"), ("all-good", 0, "uninstall.py")):
            cmd = sim + ["--case", case, "--root", str(root / ("sim-" + case + script)), "--", sys.executable, str(pkg / script)]
            if script == "install.py":
                cmd.append("--check")
            proc = subprocess.run(cmd, capture_output=True, text=True, cwd=str(pkg))
            if proc.returncode != want:
                bad("%s (%s) exited %d from the unzipped package, expected %d\n%s" % (script, case, proc.returncode, want, proc.stdout[-400:]))
        if with_host:
            # without host/ the installer must refuse (exit 1) and change nothing
            (root / "nohost").mkdir()
            for name in ("install.py", "launcher.py.in", "requirements.txt"):
                (root / "nohost" / name).write_bytes((pkg / name).read_bytes())
            (root / "nohost" / "app").symlink_to(pkg / "app")
            cmd = sim + ["--case", "all-good", "--root", str(root / "sim-nohost"), "--", sys.executable, str(root / "nohost" / "install.py")]
            proc = subprocess.run(cmd, capture_output=True, text=True, cwd=str(root / "nohost"))
            if proc.returncode != 1 or "window files are missing" not in proc.stdout:
                bad("install.py without host/ exited %d, expected a plain refusal (1)\n%s" % (proc.returncode, proc.stdout[-300:]))
            if list((root / "sim-nohost" / "LocalAppData").rglob("*")):
                bad("install.py without host/ changed the simulated LocalAppData")
        # --check must change nothing: the simulated LocalAppData stays empty
        leftovers = [p for p in (root / "sim-all-goodinstall.py" / "LocalAppData").rglob("*")]
        if leftovers:
            bad("install.py --check created files: %s" % leftovers[:3])
    if problems:
        return 1
    print("release checks ok: Proxymity %s Windows%s, zip %d bytes, sha256 %s, %d files" % (
        version, " x64 (with window)" if with_host else " (no window)", zip_path.stat().st_size, sha, len(names)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
