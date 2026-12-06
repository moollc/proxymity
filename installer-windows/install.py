#!/usr/bin/env python3
"""Proxymity Windows installer. Usage: python install.py [--check]

The PowerShell bootstrap finds or offers Python and dependencies before running this file.
--check looks at the PC and changes nothing. Exit codes (the macOS installer's, plus two):
  0 ok | 1 usage or broken download | 10 not Windows 10/11 | 11 Resolve not found | 12 Python | 13 ffmpeg/ffprobe/libx264
  14 Python environment or packages failed | 15 post-install check failed | 16 WebView2 runtime missing | 17 not enough disk space
  18 the install folder could not be made private, or the access list read back from it was not private (icacls)
The Windows window is the folder "host" of the package (Proxymity.exe and the .NET runtime files, no extraction step at run time). It is
copied into app/native so the Resolve script runs app/native/Proxymity.exe (app\\native\\Proxymity.exe on disk). A package without it is refused (exit 1); --check does not need it.
Installing is a transaction: the new app and Python environment are built and checked in <install folder>\\staging-<stamp> first; only then are
they swapped in by renames, and every rename is put back if a later step fails, so the old launcher keeps pointing at a working install.
Nothing is ever deleted: an older install is moved aside to "<name>.old-<stamp>", the staging folder is renamed "-done" or "-failed".
Tests (and push-checks-windows) run this under a SIMULATED Windows: set PROXYMITY_SIMULATE_WINDOWS (see sim_env.py). It says so loudly.
"""
from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SIM_VAR = "PROXYMITY_SIMULATE_WINDOWS"
MIN_FREE_BYTES = 1_500_000_000
HOST_DIR = "host"
HOST_REQUIRED = ("Proxymity.exe", "Proxymity.dll", "Proxymity.runtimeconfig.json")
SID_RE = re.compile(r"S-1-\d{1,3}(?:-\d{1,10}){1,15}")
SYSTEM_SID = "S-1-5-18"
ADMINISTRATORS_SID = "S-1-5-32-544"
# SDDL short names (icacls /save writes the access list as SDDL, which names these accounts by alias and everyone else by SID).
SDDL_ALIASES = {"SY": SYSTEM_SID, "BA": ADMINISTRATORS_SID, "WD": "S-1-1-0", "BU": "S-1-5-32-545", "BG": "S-1-5-32-546", "PU": "S-1-5-32-547",
                "AU": "S-1-5-11", "IU": "S-1-5-4", "NU": "S-1-5-2", "AN": "S-1-5-7", "CO": "S-1-3-0", "CG": "S-1-3-1", "LS": "S-1-5-19",
                "NS": "S-1-5-20", "SU": "S-1-5-6", "PS": "S-1-5-10", "RC": "S-1-5-12", "OW": "S-1-3-4", "AC": "S-1-15-2-1", "RU": "S-1-5-32-554"}
ALLOW_ACE_TYPES = frozenset({"A", "OA", "XA", "ZA"})                       # entries that give access; deny and audit entries never do
DENY_OR_AUDIT_ACE_TYPES = frozenset({"D", "OD", "XD", "AU", "OU", "XU", "AL", "OL", "ML", "RA", "SP"})
WEBVIEW2_GUID = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
PYTHON_URL = "https://www.python.org/downloads/windows/"
WEBVIEW2_URL = "https://developer.microsoft.com/microsoft-edge/webview2/"
SITE_URL = "https://proxymity.moo.llc"

_log_path: Path | None = None
_pre_log: list[str] = []


def say(text: str) -> None:
    line = "Proxymity: %s" % text
    print(line, flush=True)
    if _log_path is not None:
        try:
            with open(_log_path, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            pass
    else:
        _pre_log.append(line)


def open_log(prefix: Path) -> None:
    global _log_path
    path = prefix / "install.log"
    try:
        existing = path.is_file() and path.stat().st_size > 0
        with open(path, "a", encoding="utf-8") as handle:
            if existing:
                handle.write("\n")
            for line in _pre_log:
                handle.write(line + "\n")
    except OSError:
        return
    _log_path = path


# --- the environment (real Windows, or the simulated one) -------------------------------------------------------------
def simulated() -> bool:
    return bool(os.environ.get(SIM_VAR))


def is_windows() -> bool:
    return sys.platform == "win32" or simulated()


def windows_version() -> tuple[int, int, int] | None:
    if simulated():
        parts = [int(p) for p in re.findall(r"\d+", os.environ[SIM_VAR])][:3]
        return tuple(parts + [0] * (3 - len(parts)))  # type: ignore[return-value]
    if sys.platform == "win32":
        v = sys.getwindowsversion()
        return (v.major, v.minor, v.build)
    return None


LONG_PATH_NOTICE = ("Paths over 260 characters (such as deep camera card folders) can fail until Windows long paths are on. "
                    "An administrator can enable Win32 long paths in Group Policy or set "
                    r"HKLM\SYSTEM\CurrentControlSet\Control\FileSystem\LongPathsEnabled to 1.")


def long_paths_enabled() -> bool:
    """Read the Windows setting without changing it; missing or unreadable is not enabled."""
    if not is_windows():
        return False
    try:
        import winreg  # type: ignore[import-not-found]
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\FileSystem") as key:
            value, _kind = winreg.QueryValueEx(key, "LongPathsEnabled")
        return isinstance(value, int) and value != 0
    except Exception:
        return False


def python_version() -> tuple[int, int, int]:
    sim = os.environ.get("PROXYMITY_SIM_PYTHON") if simulated() else None
    if sim:
        parts = [int(p) for p in re.findall(r"\d+", sim)][:3]
        return tuple(parts + [0] * (3 - len(parts)))  # type: ignore[return-value]
    return tuple(sys.version_info[:3])  # type: ignore[return-value]


def _env_dir(name: str, fallback: Path) -> Path:
    value = os.environ.get(name)
    return Path(value) if value else fallback


class Config:
    def __init__(self) -> None:
        home = Path.home()
        local = _env_dir("LOCALAPPDATA", home / "AppData" / "Local")
        roaming = _env_dir("APPDATA", home / "AppData" / "Roaming")
        program_files = _env_dir("PROGRAMFILES", Path(r"C:\Program Files"))
        self.prefix = Path(os.environ.get("PROXYMITY_PREFIX") or local / "Proxymity")
        self.scripts_dir = Path(os.environ.get("PROXYMITY_SCRIPTS_DIR") or
                                roaming / "Blackmagic Design" / "DaVinci Resolve" / "Support" / "Fusion" / "Scripts" / "Utility")
        self.resolve_dir = Path(os.environ.get("PROXYMITY_RESOLVE_APP") or
                                program_files / "Blackmagic Design" / "DaVinci Resolve")
        self.launcher = self.scripts_dir / "Proxymity.py"
        self.app_dir = self.prefix / "app"
        self.data_dir = self.prefix / "data"
        self.venv_dir = self.prefix / "venv"
        self.venv_py = self.venv_dir / ("Scripts" if os.name == "nt" else "bin") / ("python.exe" if os.name == "nt" else "python")


def load_osdeps(app: Path):
    """W1's proxymity/osdeps.py, loaded by file (not as a package). Under the simulation its Windows branches are switched on."""
    path = app / "proxymity" / "osdeps.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("proxymity_osdeps_for_install", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    if simulated():
        module.IS_WINDOWS = True
    return module


# --- preflight ---------------------------------------------------------------------------------------------------------
def ffmpeg_encoders(ffmpeg: str) -> str | None:
    try:
        proc = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=30, errors="replace")
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout + proc.stderr


def webview2_version() -> str | None:
    if simulated():
        return os.environ.get("PROXYMITY_SIM_WEBVIEW2") or None
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return None
    tail = r"Microsoft\EdgeUpdate\Clients\%s" % WEBVIEW2_GUID
    for hive, sub in ((winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node" + "\\" + tail),
                      (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE" + "\\" + tail),
                      (winreg.HKEY_CURRENT_USER, r"Software" + "\\" + tail)):
        try:
            with winreg.OpenKey(hive, sub) as key:
                value, _kind = winreg.QueryValueEx(key, "pv")
        except OSError:
            continue
        if value and value != "0.0.0.0":
            return str(value)
    return None


def free_bytes(path: Path) -> int | None:
    if simulated() and os.environ.get("PROXYMITY_SIM_FREE_BYTES"):
        return int(os.environ["PROXYMITY_SIM_FREE_BYTES"])
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        return shutil.disk_usage(probe).free
    except OSError:
        return None


def preflight(cfg: Config) -> tuple[int, dict]:
    """Return (exit code of the first problem or 0, facts). Every check runs, so one pass lists everything that is missing."""
    facts: dict = {}
    problems: list[int] = []
    if simulated():
        say("SIMULATED Windows environment (test mode). Nothing here describes a real PC.")
    if not is_windows():
        say("This installer only runs on Windows 10 or 11. For macOS, use the macOS download from %s." % SITE_URL)
        return 10, facts
    ver = windows_version()
    if ver is None or ver[0] < 10:
        say("Proxymity needs Windows 10 or 11. This is Windows version %s." % (".".join(map(str, ver)) if ver else "unknown"))
        return 10, facts
    name = "Windows 11" if ver[2] >= 22000 else "Windows 10"
    say("This PC is running %s (build %d)." % (name, ver[2]))

    exe = cfg.resolve_dir / "Resolve.exe"
    if not exe.is_file():
        say("DaVinci Resolve was not found at: %s" % cfg.resolve_dir)
        say("Install DaVinci Resolve Studio 21 or higher, then run this installer again. (Set PROXYMITY_RESOLVE_APP if it is installed elsewhere.)")
        problems.append(11)
    else:
        say("Found DaVinci Resolve at: %s" % cfg.resolve_dir)
        say("This installer cannot tell Resolve Studio from the free version. Scripting from outside needs Studio.")

    py = python_version()
    if py < (3, 11):
        say("Python %d.%d.%d is older than 3.11." % py)
        say("Proxymity needs Python 3.11 or newer. Tick \"Add python.exe to PATH\" when you install it, then run this installer again. Download: %s" % PYTHON_URL)
        problems.append(12)
    else:
        say("Found Python %d.%d.%d." % py)

    ffmpeg = shutil.which("ffmpeg", path=os.environ.get("PATH"))
    ffprobe = shutil.which("ffprobe", path=os.environ.get("PATH"))
    facts["ffmpeg"] = ffmpeg
    ffmpeg_ok = True
    if not ffmpeg:
        say("ffmpeg was not found on your PATH.")
        ffmpeg_ok = False
    else:
        out = ffmpeg_encoders(ffmpeg)
        if out is None:
            say("ffmpeg was found at %s, but it could not be run." % ffmpeg)
            ffmpeg_ok = False
        elif not re.search(r"\blibx264\b", out):
            say("ffmpeg was found at %s, but it does not include the libx264 encoder." % ffmpeg)
            ffmpeg_ok = False
        else:
            say("Found ffmpeg at: %s" % ffmpeg)
            say("ffmpeg includes the libx264 encoder.")
    if not ffprobe:
        say("ffprobe was not found on your PATH.")
        ffmpeg_ok = False
    else:
        say("Found ffprobe at: %s" % ffprobe)
    facts["needs_ffmpeg"] = not ffmpeg_ok
    if not ffmpeg_ok:
        say("Proxymity needs both ffmpeg and ffprobe, and ffmpeg must include the libx264 encoder.")
        say("In a terminal, run: winget install Gyan.FFmpeg   (then open a new window so PATH updates)")
        problems.append(13)

    wv = webview2_version()
    facts["needs_webview2"] = not bool(wv)
    if wv:
        say("Found the Microsoft Edge WebView2 runtime %s." % wv)
    else:
        say("The Microsoft Edge WebView2 runtime was not found. Proxymity's window needs it.")
        say("Windows 11 and up-to-date Windows 10 normally have it. Get it from: %s" % WEBVIEW2_URL)
        problems.append(16)

    free = free_bytes(cfg.prefix)
    if free is not None and free < MIN_FREE_BYTES:
        say("Only %.1f GB is free where Proxymity installs (%s); it needs about %.1f GB." % (free / 1e9, cfg.prefix, MIN_FREE_BYTES / 1e9))
        problems.append(17)
    elif free is not None:
        say("Free disk space: %.1f GB." % (free / 1e9))
    facts["ffdir"] = str(Path(ffmpeg).parent) if ffmpeg else ""
    return (problems[0] if problems else 0), facts


def dependency_consent() -> bool:
    """Ask on the console; redirected input and EOF never imply consent."""
    if os.environ.get("PROXYMITY_ASSUME_NO") == "1":
        return False
    if os.environ.get("PROXYMITY_ASSUME_YES") == "1":
        return True
    try:
        if simulated():
            console = sys.stdin
            if not console.isatty():
                return False
            close = False
        else:
            console = open("CONIN$", "r", encoding="utf-8")
            close = True
        try:
            for _ in range(3):
                say("Install the missing items now? [y/n]")
                answer = console.readline()
                if not answer:
                    return False
                answer = answer.strip().lower()
                if answer in ("y", "yes"):
                    return True
                if answer in ("n", "no"):
                    return False
                say("Please enter y or n.")
        finally:
            if close:
                console.close()
    except OSError:
        return False
    return False


def refresh_windows_path() -> None:
    """Refresh this process only; do not modify the user's saved PATH."""
    parts = [os.environ.get("PATH", "")]
    if sys.platform == "win32":
        import winreg
        for hive, keyname in ((winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
                              (winreg.HKEY_CURRENT_USER, r"Environment")):
            try:
                with winreg.OpenKey(hive, keyname) as key:
                    parts.append(os.path.expandvars(winreg.QueryValueEx(key, "Path")[0]))
            except OSError:
                pass
    local = os.environ.get("LOCALAPPDATA")
    if local:
        for relative in ("Microsoft/WinGet/Links", "Programs/Python/Python312", "Programs/Python/Python312/Scripts", "Programs/Python/Launcher"):
            parts.append(str(Path(local) / relative))
    os.environ["PATH"] = os.pathsep.join(parts)


def install_missing_dependencies(facts: dict) -> bool:
    wanted = []
    if facts.get("needs_ffmpeg"):
        wanted.append(("Gyan.FFmpeg", ["install", "--id", "Gyan.FFmpeg", "-e", "--accept-package-agreements", "--accept-source-agreements"]))
    if facts.get("needs_webview2"):
        wanted.append(("Microsoft.EdgeWebView2Runtime", ["install", "--id", "Microsoft.EdgeWebView2Runtime", "-e", "--accept-package-agreements", "--accept-source-agreements"]))
    for label, args in wanted:
        say("Missing: %s. The installer can install it with winget." % label)
        say("In a terminal, run: winget " + " ".join(args))
    winget = shutil.which("winget", path=os.environ.get("PATH"))
    if not winget:
        say("Windows Package Manager (winget) was not found. Install the missing items manually.")
        say("Python 3.12: winget install --id Python.Python.3.12 -e --scope user ; " + PYTHON_URL)
        say("ffmpeg: winget install --id Gyan.FFmpeg -e ; https://www.gyan.dev/ffmpeg/builds/")
        say("WebView2: winget install --id Microsoft.EdgeWebView2Runtime -e ; " + WEBVIEW2_URL)
        say("Nothing was changed.")
        return False
    if facts.get("needs_webview2"):
        say("Installing Microsoft Edge WebView2 Runtime may show a Windows permission (UAC) prompt.")
    if not dependency_consent():
        say("No answer or declined. Nothing was changed.")
        return False
    for label, args in wanted:
        say("Installing %s with winget." % label)
        try:
            result = subprocess.run([winget] + args, check=False)
        except OSError as exc:
            say("Could not run winget for %s: %s" % (label, exc))
            return False
        code = result.returncode
        unsigned_code = code & 0xFFFFFFFF
        if unsigned_code in (0x8A15002B, 0x8A150061):
            say("%s: winget reports already installed or no applicable upgrade (exit %d, 0x%08X). Checking it again." % (label, code, unsigned_code))
        elif code:
            say("Could not install %s (winget exit %d, 0x%08X). Nothing else will be installed." % (label, code, unsigned_code))
            return False
    refresh_windows_path()
    return True


# --- the window files and the install folder's access list -----------------------------------------------------------------
def host_missing(source: Path) -> list[str]:
    """Names of the required window files that are not in <package>/host (the whole folder, when it is not there)."""
    host = source / HOST_DIR
    if not host.is_dir():
        return [HOST_DIR + "\\"]
    return [name for name in HOST_REQUIRED if not (host / name).is_file()]


def host_clashes(source: Path) -> list[str]:
    """Top-level window files that have the same name as a file the package already puts in app/native (a damaged download)."""
    host, native = source / HOST_DIR, source / "app" / "native"
    if not host.is_dir() or not native.is_dir():
        return []
    return sorted(p.name for p in host.iterdir() if (native / p.name).exists())


def current_user_sid(run=None) -> str | None:
    """The SID of the person running the installer, from `whoami /user`. None when it cannot be read or does not look like a SID."""
    if run is None and simulated():
        return os.environ.get("PROXYMITY_SIM_USER_SID", "S-1-5-21-1000-2000-3000-1001")
    try:
        proc = (run or subprocess.run)(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, timeout=30,
                                       stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    if getattr(proc, "returncode", 1) != 0:
        return None
    match = re.search(r'"(S-1-[0-9-]+)"\s*$', (proc.stdout or "").strip())
    return match.group(1) if match and SID_RE.fullmatch(match.group(1)) else None


def acl_commands(folder: Path, user_sid: str) -> list[list[str]]:
    """The icacls calls that make <folder> private: no inherited access, full control only for this user, SYSTEM and Administrators, passed
    on to everything inside. A fixed argument list (never a shell string); the folder is one argument and the SIDs are checked first."""
    if not SID_RE.fullmatch(user_sid):
        raise ValueError("not a SID: %r" % user_sid)
    command = ["icacls", str(folder), "/inheritance:r"]
    for sid in (user_sid, SYSTEM_SID, ADMINISTRATORS_SID):
        command += ["/grant:r", "*%s:(OI)(CI)F" % sid]
    return [command, ["icacls", str(folder)]]


def sddl_allowed_principals(sddl: str) -> tuple[list[str], list[str]]:
    """From one SDDL access list: (SIDs that have an allow entry, things that could not be read). Deny and audit entries are skipped.
    A null access list (everyone can do anything) counts as Everyone; anything not understood is reported, never skipped."""
    start = sddl.find("D:")
    if start < 0:
        return [], ["no access list in: %s" % sddl[:60]]
    body = sddl[start + 2:]
    if "NO_ACCESS_CONTROL" in body:
        return ["S-1-1-0"], []
    end = body.find("S:")
    if end >= 0:
        body = body[:end]
    groups: list[str] = []
    depth, begin = 0, 0
    for index, char in enumerate(body):
        if char == "(":
            if depth == 0:
                begin = index + 1
            depth += 1
        elif char == ")" and depth:
            depth -= 1
            if depth == 0:
                groups.append(body[begin:index])
    principals: list[str] = []
    unreadable: list[str] = []
    for group in groups:
        fields = group.split(";")
        if "(" in group or len(fields) < 6:
            unreadable.append("an access entry this installer cannot read: (%s)" % group[:60])
            continue
        kind = fields[0].strip()
        if kind in DENY_OR_AUDIT_ACE_TYPES:
            continue
        if kind not in ALLOW_ACE_TYPES:
            unreadable.append("an access entry of unknown kind %r" % kind)
            continue
        who = SDDL_ALIASES.get(fields[5].strip(), fields[5].strip())
        if SID_RE.fullmatch(who):
            principals.append(who)
        else:
            unreadable.append("an account this installer cannot name (%s)" % fields[5].strip()[:30])
    return principals, unreadable


def decode_acl_file(raw: bytes) -> str:
    """icacls /save writes UTF-16 with a byte-order mark; accept UTF-8 too."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    if b"\x00" in raw[:200]:
        return raw.decode("utf-16-le", errors="replace")
    return raw.decode("utf-8-sig", errors="replace")


def parse_acl_file(text: str) -> list[tuple[str, str]]:
    """(object name, SDDL) pairs from an icacls /save file: a name line, then the SDDL line ("D:..." and no backslash after the colon)."""
    pairs: list[tuple[str, str]] = []
    name = ""
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if re.match(r"^[OGDS]:(?!\\)", line):
            pairs.append((name, line))
        else:
            name = line
    return pairs


class AclReport:
    def __init__(self) -> None:
        self.objects = 0
        self.untrusted: dict[str, list[str]] = {}    # SID -> objects where it has an allow entry
        self.unreadable: list[str] = []
        self.root_has_user = False


def read_back_acl(folder: Path, user_sid: str, runner) -> AclReport | None:
    """Save the access list of <folder> and everything inside it (icacls /save ... /T /C, SDDL, so accounts come back as SIDs) and sort every
    allow entry into trusted (this user, SYSTEM, Administrators) and not. None when it could not be read at all: that must fail closed."""
    work = Path(tempfile.mkdtemp(prefix="proxymity-acl-"))
    saved = work / "acl.sddl"
    try:
        proc = runner(["icacls", str(folder), "/save", str(saved), "/T", "/C"], capture_output=True, text=True, timeout=300,
                      stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        say("Could not read the access list back with icacls: %s" % exc)
        return None
    if proc.returncode != 0:
        say("icacls could not read the access list back (exit %d): %s" % (proc.returncode, ((proc.stderr or proc.stdout or "").strip()[:200] or "no details")))
        return None
    try:
        pairs = parse_acl_file(decode_acl_file(saved.read_bytes()))
    except OSError as exc:
        say("The access list that icacls saved could not be opened: %s" % exc)
        return None
    if not pairs:
        say("icacls saved no access list for %s, so it cannot be checked." % folder)
        return None
    trusted = {user_sid, SYSTEM_SID, ADMINISTRATORS_SID}
    report = AclReport()
    report.objects = len(pairs)
    for index, (name, sddl) in enumerate(pairs):
        principals, unreadable = sddl_allowed_principals(sddl)
        report.unreadable += ["%s: %s" % (name or "?", text) for text in unreadable]
        if index == 0:
            report.root_has_user = user_sid in principals
        for sid in principals:
            if sid not in trusted:
                report.untrusted.setdefault(sid, []).append(name or "?")
    return report


def secure_install_folder(folder: Path, run=None) -> bool:
    """Only the user, Administrators and SYSTEM can change files under <folder>, and that is READ BACK before it is claimed: `/grant:r` only
    replaces the three accounts it names, so any other explicit entry (on the folder, or on something already inside, including children
    that block inheritance) is found in the saved access list and removed with `/remove:g <sid> /T /C`; whatever still is not private stops
    the install. `run` is for tests; under the simulation (and without `run`) the commands are logged, not run."""
    sid = current_user_sid(run)
    if sid is None:
        say("Could not find out which Windows account is installing, so the install folder could not be made private.")
        say("Run this installer from your normal Windows account (not a service account) and try again.")
        return False
    commands = acl_commands(folder, sid)
    if run is None and simulated():
        for command in commands:
            say("SIMULATION: would run: " + " ".join(command))
        say("SIMULATION: access list not changed.")
        return True
    runner = run or subprocess.run
    shown = ""
    for index, command in enumerate(commands):
        try:
            proc = runner(command, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as exc:
            say("Could not run icacls to make the install folder private: %s" % exc)
            return False
        if proc.returncode != 0:
            say("icacls could not make the install folder private (exit %d)." % proc.returncode)
            say("Details: %s" % ((proc.stderr or proc.stdout or "").strip()[:300] or "none"))
            return False
        if index == 1:
            shown = (proc.stdout or "").strip()
    report = read_back_acl(folder, sid, runner)
    if report is None:
        say("The install folder was not confirmed private, so nothing was installed.")
        return False
    if report.untrusted and not report.unreadable:
        say("Other accounts already have access inside %s (%s). Removing that access." % (folder, ", ".join(sorted(report.untrusted))))
        for other in sorted(report.untrusted):
            if not SID_RE.fullmatch(other):
                return False
            try:
                proc = runner(["icacls", str(folder), "/remove:g", "*" + other, "/T", "/C"], capture_output=True, text=True, timeout=300,
                              stdin=subprocess.DEVNULL)
            except (OSError, subprocess.SubprocessError) as exc:
                say("Could not run icacls to remove access for %s: %s" % (other, exc))
                return False
            if proc.returncode != 0:
                say("icacls could not remove access for %s (exit %d)." % (other, proc.returncode))
                return False
        report = read_back_acl(folder, sid, runner)
        if report is None:
            say("The install folder was not confirmed private after removing that access, so nothing was installed.")
            return False
    if report.unreadable:
        say("The install folder's access list holds entries that cannot be judged, so nothing was installed:")
        for text in report.unreadable[:5]:
            say("  " + text)
        return False
    if report.untrusted:
        say("Other accounts still have access inside %s (%s) after trying to remove it, so nothing was installed." % (
            folder, ", ".join(sorted(report.untrusted))))
        say("Move or rename that folder (or run this installer as Administrator) and try again.")
        return False
    if not report.root_has_user:
        say("Your Windows account was not found in the install folder's access list, so nothing was installed.")
        return False
    say("Install folder access (read back, %d items): only your Windows account, Administrators and SYSTEM can change files in %s. "
        "Nothing else can write there." % (report.objects, folder))
    for line in shown.splitlines():
        if line.strip():
            say("  access list: " + line.strip())
    return True


def copy_host(source: Path, native: Path) -> int | None:
    """Copy <package>/host/* into app\\native. Returns the file count, or None when it would overwrite an app file."""
    host = source / HOST_DIR
    clash = sorted(p.name for p in host.iterdir() if (native / p.name).exists())
    if clash:
        say("The Windows window files would replace app files with the same names (%s). This download is damaged." % ", ".join(clash[:5]))
        say("Download Proxymity again from %s." % SITE_URL)
        return None
    shutil.copytree(host, native, dirs_exist_ok=True)
    return sum(1 for p in host.rglob("*") if p.is_file())


# --- install steps -----------------------------------------------------------------------------------------------------
def _rename(src: Path, dest: Path) -> None:
    os.rename(src, dest)


def aside_path(target: Path) -> Path:
    """<target>.old-<stamp>, never a name that exists."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = target.with_name(target.name + ".old-" + stamp)
    n = 0
    while dest.exists() or dest.is_symlink():
        n += 1
        dest = target.with_name("%s.old-%s-%d" % (target.name, stamp, n))
    return dest


def fresh_name(parent: Path, base: str) -> Path:
    """<parent>/<base>, or <base>-1, -2 ... when that exists."""
    path, n = parent / base, 0
    while path.exists() or path.is_symlink():
        n += 1
        path = parent / ("%s-%d" % (base, n))
    return path


class Swap:
    """Renames done one after another and remembered, so a failure part-way can put every one of them back. Never deletes."""

    def __init__(self) -> None:
        self.done: list[tuple[Path, Path]] = []

    def move(self, src: Path, dest: Path, what: str) -> bool:
        try:
            _rename(src, dest)
        except OSError as exc:
            say("Could not move %s: %s to %s (%s)" % (what, src, dest, exc))
            say("Close DaVinci Resolve and Proxymity, then run this installer again.")
            return False
        self.done.append((src, dest))
        return True

    def aside(self, target: Path, label: str) -> bool:
        """Rename target to <target>.old-<stamp> (nothing to do when it is not there)."""
        if not (target.exists() or target.is_symlink()):
            return True
        dest = aside_path(target)
        if not self.move(target, dest, "the previous " + label):
            return False
        say("Moved the previous %s aside to: %s" % (label, dest))
        return True

    def rollback(self) -> None:
        for src, dest in reversed(self.done):
            try:
                _rename(dest, src)
            except OSError as exc:
                say("COULD NOT put back %s (%s). The previous copy is safe at: %s" % (src, exc, dest))
            else:
                say("Put back: %s" % src)
        self.done.clear()


def move_aside(target: Path, label: str) -> bool:
    """Rename target to <target>.old-<stamp>. Never deletes."""
    return Swap().aside(target, label)


def render_launcher(template: Path, values: dict[str, str]) -> str:
    text = template.read_text(encoding="utf-8")
    for key in values:
        if key not in text:
            raise ValueError("missing placeholder %s" % key)

    def esc(value: str) -> str:
        return value.replace("\\", "\\\\").replace('"', '\\"')

    for key, value in values.items():
        text = text.replace(key, esc(value))
    left = re.findall(r"@[A-Z]+@", text)
    if left:
        raise ValueError("leftover placeholder %s" % left[0])
    compile(text, "Proxymity.py", "exec")
    return text


def place_launcher(text: str, dest: Path) -> None:
    dest.write_text(text, encoding="utf-8")


def write_launcher(template: Path, dest: Path, values: dict[str, str]) -> None:
    place_launcher(render_launcher(template, values), dest)


def run_logged(cmd: list[str]) -> int:
    with open(_log_path, "a", encoding="utf-8") if _log_path else open(os.devnull, "w") as log:
        return subprocess.call(cmd, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)


def venv_python(venv: Path) -> Path:
    return venv / ("Scripts" if os.name == "nt" else "bin") / ("python.exe" if os.name == "nt" else "python")


IMPORT_CHECK = ("import sys\nnative, app = sys.argv[1], sys.argv[2]\nsys.path.insert(0, app)\nsys.path.insert(0, native)\n"
                "import PIL, numpy, av, settings_service, prod_selection, proc_tree\n"
                "if sys.platform == 'win32':\n    import psutil\n")


def import_check(venv: Path, app: Path) -> int:
    if simulated() and os.environ.get("PROXYMITY_SIM_SKIP_PIP"):
        return 0
    return run_logged([str(venv_python(venv)), "-c", IMPORT_CHECK, str(app / "native"), str(app)])


RESOLVE_IMPORT_CHECK = ("import sys\nnative, app, modules = sys.argv[1], sys.argv[2], sys.argv[3]\nsys.path.insert(0, app)\nsys.path.insert(0, native)\n"
                        "from proxymity import osdeps\nosdeps.prepare_resolve_env()\nsys.path.append(modules)\nimport DaVinciResolveScript\n")


def resolve_check(venv: Path, app: Path, modules: str) -> str:
    """Can this Python load DaVinci Resolve's scripting module (fusionscript) on this PC? Never fails the install. Returns '' when it can,
    the last line of the error when it cannot, and None when the check was skipped in simulation. [verify on PC: the Windows DLL load is
    not proved here]"""
    if simulated() and os.environ.get("PROXYMITY_SIM_SKIP_PIP"):
        return None   # nothing was tested: the caller says so
    env = {**os.environ, "PROXYMITY_RESOLVE_MODULES": modules}
    try:
        out = subprocess.run([str(venv_python(venv)), "-c", RESOLVE_IMPORT_CHECK, str(app / "native"), str(app), modules],
                             capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return str(exc)
    if _log_path:
        with open(_log_path, "a", encoding="utf-8") as log:
            log.write(out.stdout + out.stderr)
    if out.returncode == 0:
        return ""
    lines = (out.stderr or out.stdout or "").strip().splitlines()
    return lines[-1] if lines else "Python could not load DaVinciResolveScript"


def build_stage(cfg: Config, source: Path, facts: dict, stage: Path, modules: str) -> tuple[int, str]:
    """Everything the new version needs, built and checked inside <stage> while the installed version is not touched.
    Returns (0, launcher text) or (exit code, "")."""
    stage_app, stage_venv = stage / "app", stage / "venv"
    try:
        shutil.copytree(source / "app", stage_app)
    except (OSError, shutil.Error) as exc:
        say("Could not copy the app files into: %s (%s)" % (stage_app, exc))
        return 1, ""
    say("Copied the app files.")
    copied = copy_host(source, stage_app / "native")
    if copied is None:
        return 1, ""
    say("Copied the Windows window (%d files) to: %s" % (copied, stage_app / "native"))
    if run_logged([sys.executable, "-m", "venv", str(stage_venv)]) != 0:
        say("Could not create the Python environment with: %s" % sys.executable)
        say("Details are in: %s" % _log_path)
        return 14, ""
    say("Created a Python environment.")
    if simulated() and os.environ.get("PROXYMITY_SIM_SKIP_PIP"):
        say("SIMULATION: package install skipped.")
    elif run_logged([str(venv_python(stage_venv)), "-m", "pip", "install", "--disable-pip-version-check", "--no-input",
                     "-r", str(source / "requirements.txt")]) != 0:
        say("Could not install the Python packages Proxymity needs. Check your internet connection.")
        say("Details are in: %s" % _log_path)
        return 14, ""
    else:
        say("Installed the Python packages Proxymity needs.")
    if import_check(stage_venv, stage_app) != 0:
        say("The install check failed. Proxymity could not load its Python packages.")
        say("Details are in: %s" % _log_path)
        return 15, ""
    why = resolve_check(stage_venv, stage_app, modules)   # a warning only: Resolve may be the free version, or not started yet
    if why is None:
        say("SIMULATION: the Resolve scripting check was skipped.")
    elif why:
        say("Python could not load DaVinci Resolve's scripting module: %s" % why)
        say("Proxymity is still installed. Scripting needs DaVinci Resolve Studio, with external scripting turned on in Resolve's preferences.")
        say("Details are in: %s" % _log_path)
    else:
        say("Python can load DaVinci Resolve's scripting module.")
    try:
        text = render_launcher(source / "launcher.py.in", {
            "@PREFIX@": str(cfg.prefix), "@APP@": str(cfg.app_dir), "@PYTHON@": str(cfg.venv_py),
            "@DATA@": str(cfg.data_dir), "@MODULES@": modules, "@FFDIR@": facts.get("ffdir", "")})
    except (OSError, ValueError, SyntaxError) as exc:
        say("Could not prepare the Resolve script: %s" % exc)
        return 1, ""
    say("The new version is built and checked.")
    return 0, text


def swap_in(cfg: Config, stage: Path, launcher_text: str, stamp: str) -> int:
    """Put the staged app, environment and launcher in place by renames; any failure (or a failed check afterwards) puts every rename back."""
    swap = Swap()
    code = 1
    new_launcher = cfg.launcher.with_name("%s.new-%s" % (cfg.launcher.name, stamp))
    ok = (swap.aside(cfg.app_dir, "app folder") and swap.move(stage / "app", cfg.app_dir, "the new app folder")
          and swap.aside(cfg.venv_dir, "Python environment") and swap.move(stage / "venv", cfg.venv_dir, "the new Python environment"))
    if ok:
        try:
            place_launcher(launcher_text, new_launcher)
        except OSError as exc:
            say("Could not write the Resolve script: %s (%s)" % (new_launcher, exc))
            ok = False
    if ok:
        ok = swap.aside(cfg.launcher, "Resolve script") and swap.move(new_launcher, cfg.launcher, "the new Resolve script")
    if ok and import_check(cfg.venv_dir, cfg.app_dir) != 0:
        say("The install check failed in its final place. Proxymity could not load its Python packages.")
        say("Details are in: %s" % _log_path)
        ok, code = False, 15
    if ok:
        say("Installed the Resolve script.")
        return 0
    say("The new version was not put in place. Putting the previous version back ...")
    swap.rollback()
    if new_launcher.exists():
        say("An unused copy of the new Resolve script is at: %s" % new_launcher)
    return code


def install(cfg: Config, source: Path, facts: dict) -> int:
    osdeps = load_osdeps(source / "app")
    modules = osdeps.resolve_modules() if osdeps else ""
    if not modules:
        say("The Proxymity app files are incomplete (proxymity/osdeps.py is missing). Download Proxymity again from %s." % SITE_URL)
        return 1
    if cfg.prefix.exists() and not cfg.prefix.is_dir():
        say("The install location exists and is not a folder: %s" % cfg.prefix)
        return 1
    try:
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        say("Could not create the install folder: %s (%s)" % (cfg.prefix, exc))
        return 1
    open_log(cfg.prefix)
    say("Installing into: %s" % cfg.prefix)
    if not secure_install_folder(cfg.prefix):
        return 18
    say("Resolve script will be written to: %s" % cfg.launcher)
    say("Resolve scripting modules path: %s" % modules)
    if not (Path(modules) / "DaVinciResolveScript.py").is_file():
        say("Note: DaVinciResolveScript.py was not found in that folder. If Resolve cannot be reached later, set PROXYMITY_RESOLVE_MODULES.")
    if cfg.scripts_dir.exists() and not cfg.scripts_dir.is_dir():
        say("The Resolve scripts location exists and is not a folder: %s" % cfg.scripts_dir)
        return 1
    try:
        cfg.scripts_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        say("Could not create the Resolve scripts folder: %s (%s)" % (cfg.scripts_dir, exc))
        return 1

    stamp = time.strftime("%Y%m%d-%H%M%S")
    stage = fresh_name(cfg.prefix, "staging-" + stamp)
    try:
        stage.mkdir()
    except OSError as exc:
        say("Could not create the staging folder: %s (%s)" % (stage, exc))
        return 1
    say("Preparing the new version in: %s (what is installed now is not touched until the new version is ready)" % stage)
    code, launcher_text = build_stage(cfg, source, facts, stage, modules)
    if code == 0:
        code = swap_in(cfg, stage, launcher_text, stamp)
    final = fresh_name(cfg.prefix, stage.name + ("-done" if code == 0 else "-failed"))
    try:
        _rename(stage, final)
    except OSError as exc:
        say("Could not rename the staging folder %s (%s)." % (stage, exc))
        final = stage
    if code:
        say("Nothing that was installed before has been changed. The unfinished copy was kept for inspection at: %s" % final)
        return code
    say("Checked that the Python packages and scripts are in place.")
    if (cfg.app_dir / "native" / "Proxymity.exe").is_file():
        say("Open DaVinci Resolve, then Workspace > Scripts > Proxymity")
        say("Proxymity.exe is not code-signed either: the first time it starts, SmartScreen may say \"Windows protected your PC\". Choose More info, then Run anyway.")
    else:
        say("NOTE: the Windows window (app\\native\\Proxymity.exe) is not in place. Workspace > Scripts > Proxymity will say so and stop.")
    return 0


def main(argv: list[str]) -> int:
    if len(argv) > 1 or (argv and argv[0] != "--check"):
        say("Usage: python install.py [--check]")
        return 1
    check = bool(argv)
    source = Path(__file__).resolve().parent
    cfg = Config()
    if not check:
        if not ((source / "app").is_dir() and (source / "launcher.py.in").is_file() and (source / "requirements.txt").is_file()):
            say("This installer cannot see the Proxymity app files next to it.")
            say("Unzip the download again, keep the files together, and run Install Proxymity.bat from that folder.")
            return 1
    if not check:
        missing = host_missing(source)
        if missing:
            say("The Windows window files are missing from this download (not found in the host folder: %s)." % ", ".join(missing))
            say("Download Proxymity again from %s, unzip it completely (right-click, Extract All) and keep the folders together. Nothing was installed." % SITE_URL)
            return 1
        clash = host_clashes(source)
        if clash:
            say("The Windows window files would replace app files with the same names (%s). This download is damaged." % ", ".join(clash[:5]))
            say("Download Proxymity again from %s. Nothing was installed." % SITE_URL)
            return 1
    say("Proxymity is not code-signed. If Windows SmartScreen warns about it, choose More info, then Run anyway.")
    if is_windows() and not long_paths_enabled():
        say(LONG_PATH_NOTICE)
    code, facts = preflight(cfg)
    if code and not check and code in (13, 16) and os.environ.get("PROXYMITY_BOOTSTRAPPED") != "1":
        say("Proxymity will install into: %s; the Resolve script will be written to: %s." % (cfg.prefix, cfg.launcher))
        if install_missing_dependencies(facts):
            code, facts = preflight(cfg)
            if code:
                say("A required item is still missing. Installation stopped.")
    if code:
        return code
    if check:
        if (source / "app").is_dir():
            missing = host_missing(source)
            say("Windows window files in this package: %s." % ("MISSING (%s); installing would be refused" % ", ".join(missing) if missing else "found"))
        say("Check finished. Nothing was changed.")
        return 0
    return install(cfg, source, facts)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
