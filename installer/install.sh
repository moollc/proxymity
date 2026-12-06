#!/bin/bash
# Proxymity macOS installer. Usage: bash install.sh [--check]
set -u
set -o pipefail

INSTALL_LOG=""
PRE_LOG=""
MODE="install"

say() {
  printf 'Proxymity: %s\n' "$*"
  if [[ -n "$INSTALL_LOG" ]]; then
    printf 'Proxymity: %s\n' "$*" >> "$INSTALL_LOG"
  else
    PRE_LOG="${PRE_LOG}Proxymity: $*
"
  fi
}

open_log() {
  local log="$PREFIX/install.log"
  if [[ -s "$log" ]]; then
    printf '\n' >> "$log"
  fi
  printf '%s' "$PRE_LOG" >> "$log"
  PRE_LOG=""
  INSTALL_LOG="$log"
}

have_brew() {
  local candidate dir list
  BREW_BIN=$(command -v brew 2>/dev/null || true)
  if [[ -n "$BREW_BIN" ]]; then return 0; fi
  list="${PROXYMITY_BREW_SEARCH_DIRS-/opt/homebrew/bin:/usr/local/bin}"
  local IFS=":"
  for dir in $list; do
    candidate="${dir}/brew"
    if [[ -x "$candidate" && ! -d "$candidate" ]]; then BREW_BIN="$candidate"; return 0; fi
  done
  BREW_BIN=""
  return 1
}

say_brew_install() {
  local formula="$1"
  say "In Terminal, run: brew install ${formula}"
  if ! have_brew; then
    say "If that command is not found, install Homebrew from https://brew.sh and then run it again."
  fi
}

move_aside() {
  local target="$1"
  local label="$2"
  local stamp dest n
  if [[ -e "$target" || -L "$target" ]]; then
    stamp=$(date +%Y%m%d-%H%M%S)
    dest="${target}.old-${stamp}"
    n=0
    while [[ -e "$dest" || -L "$dest" ]]; do
      n=$((n + 1))
      dest="${target}.old-${stamp}-${n}"
    done
    if ! mv -- "$target" "$dest"; then
      say "Could not move the previous ${label} aside: ${target}"
      return 1
    fi
    say "Moved the previous ${label} aside to: ${dest}"
  fi
  return 0
}

list_candidates() {
  local name="$1"
  local list="$2"
  local dir
  local IFS=":"
  for dir in $list; do
    if [[ -n "$dir" && -x "$dir/$name" && ! -d "$dir/$name" ]]; then
      printf '%s\n' "$dir/$name"
    fi
  done
}

python_status() {
  local bin="$1"
  if [[ -z "$bin" || ! -x "$bin" || -d "$bin" ]]; then
    return 2
  fi
  if "$bin" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
    return 0
  fi
  return 1
}

python_version_text() {
  "$1" -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])'
}

ffmpeg_has_libx264() {
  local out
  out=$("$1" -hide_banner -encoders 2>&1 || true)
  printf '%s\n' "$out" | grep -w -q libx264
}

choose_python() {
  local ver candidate status path_list
  CHOSEN_PYTHON=""
  path_list="${PATH-}"
  if [[ -n "${PROXYMITY_PYTHON+x}" ]]; then
    candidate="$PROXYMITY_PYTHON"
    python_status "$candidate"
    status=$?
    if [[ "$status" -eq 0 ]]; then
      CHOSEN_PYTHON="$candidate"
      return 0
    fi
    if [[ "$status" -eq 2 ]]; then
      say "Python was not found at: ${candidate}"
    else
      say "Python at ${candidate} is older than 3.11, or it could not be run."
    fi
    say "Proxymity needs Python 3.11 or newer. This release is tested on Python 3.14."
    say "Install Python 3.14 from https://www.python.org/downloads/macos/ and run this installer again."
    say_brew_install "python@3.14"
    return 12
  fi
  for ver in python3.14 python3.13 python3.12 python3.11; do
    while IFS= read -r candidate; do
      [[ -n "$candidate" ]] || continue
      python_status "$candidate"
      status=$?
      if [[ "$status" -eq 0 ]]; then
        CHOSEN_PYTHON="$candidate"
        return 0
      fi
    done < <(list_candidates "$ver" "$path_list"; list_candidates "$ver" "/opt/homebrew/bin:/usr/local/bin")
  done
  say "No suitable Python was found."
  say "Proxymity needs Python 3.11 or newer. It looks for python3.14, python3.13, python3.12, then python3.11, on your PATH and in /opt/homebrew/bin and /usr/local/bin."
  say "This release is tested on Python 3.14."
  say "Install Python 3.14 from https://www.python.org/downloads/macos/ and run this installer again."
  say_brew_install "python@3.14"
  return 12
}

choose_ffmpeg() {
  local candidate seen path_list
  local weak=""
  FFMPEG=""
  FFPROBE=""
  path_list="${PATH-}"
  seen=":"
  while IFS= read -r candidate; do
    [[ -n "$candidate" ]] || continue
    case "$seen" in
      *"|${candidate}|"*) continue ;;
    esac
    seen="${seen}|${candidate}|"
    if ffmpeg_has_libx264 "$candidate"; then
      FFMPEG="$candidate"
      break
    fi
    if [[ -z "$weak" ]]; then
      weak="$candidate"
    fi
  done < <(list_candidates ffmpeg "$path_list"; list_candidates ffmpeg "$SEARCH_DIRS")

  seen=":"
  while IFS= read -r candidate; do
    [[ -n "$candidate" ]] || continue
    case "$seen" in
      *"|${candidate}|"*) continue ;;
    esac
    seen="${seen}|${candidate}|"
    FFPROBE="$candidate"
    break
  done < <(list_candidates ffprobe "$path_list"; list_candidates ffprobe "$SEARCH_DIRS")

  if [[ -n "$FFMPEG" && -n "$FFPROBE" ]]; then
    return 0
  fi
  if [[ -n "$weak" && -z "$FFMPEG" ]]; then
    say "ffmpeg was found at ${weak}, but it does not include the libx264 encoder."
  elif [[ -z "$FFMPEG" ]]; then
    say "ffmpeg was not found."
  fi
  if [[ -z "$FFPROBE" ]]; then
    say "ffprobe was not found."
  fi
  say "Proxymity needs both ffmpeg and ffprobe, and ffmpeg must include the libx264 encoder."
  if [[ -n "$SEARCH_DIRS" ]]; then
    say "They are looked up on your PATH and in: ${SEARCH_DIRS}"
  else
    say "They are looked up on your PATH. No extra folders were set to search."
  fi
  say_brew_install "ffmpeg"
  return 13
}

ask_yes_no() {
  local prompt="$1" answer attempt
  if [[ "${PROXYMITY_ASSUME_NO:-0}" == 1 ]]; then say "$prompt no"; return 1; fi
  if [[ "${PROXYMITY_ASSUME_YES:-0}" == 1 ]]; then say "$prompt yes"; return 0; fi
  for attempt in 1 2 3; do
    say "$prompt"
    if ! { exec 3</dev/tty; } 2>/dev/null; then say "No terminal is available for an answer."; return 2; fi
    if ! read -r answer <&3; then
      exec 3<&-
      say "No answer was given."
      return 1
    fi
    exec 3<&-
    case "$answer" in
      [yY]|[yY][eE][sS]) return 0 ;;
      [nN]|[nN][oO]) return 1 ;;
      *) say "Please enter y or n." ;;
    esac
  done
  say "No valid answer was given."
  return 1
}

manual_commands() {
  if ! have_brew; then
    say 'Install Homebrew in Terminal: /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"'
    say 'Then run: eval "$(/opt/homebrew/bin/brew shellenv)" on Apple silicon, or eval "$(/usr/local/bin/brew shellenv)" on Intel.'
  fi
  [[ "$PY_MISSING" == 1 ]] && say "In Terminal, run: brew install python@3.14"
  [[ "$FF_MISSING" == 1 ]] && say "In Terminal, run: brew install ffmpeg"
  return 0
}

preflight() {
  local os_version py_ver answer formula brew_installer brew_env
  PY_MISSING=0; FF_MISSING=0
  if [[ "$(uname -s)" != "Darwin" ]]; then say "This installer only runs on macOS. Windows is not supported yet."; return 10; fi
  os_version=$(sw_vers -productVersion 2>/dev/null || true)
  say "This Mac is running macOS ${os_version:-unknown version}."
  if [[ ! -d "$RESOLVE_APP" ]]; then
    say "DaVinci Resolve was not found at: ${RESOLVE_APP}"
    say "Install DaVinci Resolve Studio 21 or higher, then run this installer again."
    return 11
  fi
  say "Found DaVinci Resolve at: ${RESOLVE_APP}"
  say "Proxymity will install its app and Python packages in ${PREFIX} and its Resolve script in ${SCRIPTS_DIR}."
  choose_python || PY_MISSING=1
  if [[ "$PY_MISSING" == 0 ]]; then py_ver=$(python_version_text "$CHOSEN_PYTHON" 2>/dev/null || true); say "Found Python ${py_ver} at: ${CHOSEN_PYTHON}"; fi
  choose_ffmpeg || FF_MISSING=1
  if [[ "$FF_MISSING" == 0 ]]; then say "Found ffmpeg with libx264 at: ${FFMPEG}"; say "Found ffprobe at: ${FFPROBE}"; fi
  if [[ "$PY_MISSING" == 0 && "$FF_MISSING" == 0 ]]; then say "Python and ffmpeg are already available; no Homebrew items need to be installed."; return 0; fi
  if [[ "$PY_MISSING" == 1 ]]; then say "Missing: Python 3.11 or newer; install Homebrew formula python@3.14."; fi
  if [[ "$FF_MISSING" == 1 ]]; then say "Missing: ffmpeg with libx264 or ffprobe; install Homebrew formula ffmpeg."; fi
  if have_brew; then
    say "Homebrew will install the missing items in its own prefix: $("$BREW_BIN" --prefix 2>/dev/null || printf 'the Homebrew folder')."
  else
    say "Homebrew is also missing. Its installer uses /opt/homebrew on Apple silicon or /usr/local on Intel."
    say "Homebrew will install the missing items in its own prefix."
  fi
  if [[ "$MODE" == check ]]; then manual_commands; [[ "$PY_MISSING" == 1 ]] && return 12; return 13; fi
  ask_yes_no "Install the missing items now? [y/n]"; answer=$?
  if [[ "$answer" != 0 ]]; then manual_commands; say "Nothing was changed."; [[ "$answer" == 2 ]] && return 16; return 17; fi
  if ! have_brew; then
    say "Homebrew may ask for your Mac password, may install Xcode Command Line Tools, and can take several minutes."
    ask_yes_no "Install Homebrew now? [y/n]"; answer=$?
    if [[ "$answer" != 0 ]]; then manual_commands; say "Nothing was changed."; [[ "$answer" == 2 ]] && return 16; return 17; fi
  fi
  if ! mkdir -p -- "$PREFIX"; then say "Could not create the install log folder: ${PREFIX}"; return 1; fi
  open_log
  if ! have_brew; then
    say "Installing Homebrew. This can take several minutes."
    if ! brew_installer=$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh); then say "Could not download the Homebrew installer."; return 1; fi
    if ! /bin/bash -c "$brew_installer" 2>&1 | tee -a "$INSTALL_LOG"; then say "Homebrew installation failed. Details are in: ${INSTALL_LOG}"; return 1; fi
    BREW_BIN="/opt/homebrew/bin/brew"
    [[ "$(uname -m)" == x86_64 ]] && BREW_BIN="/usr/local/bin/brew"
    if [[ ! -x "$BREW_BIN" ]]; then say "Homebrew could not be found at ${BREW_BIN}."; return 1; fi
  fi
  if ! brew_env=$("$BREW_BIN" shellenv); then say "Could not load Homebrew's environment."; return 1; fi
  eval "$brew_env"
  for formula in python@3.14 ffmpeg; do
    if [[ "$formula" == python@3.14 && "$PY_MISSING" != 1 ]] || [[ "$formula" == ffmpeg && "$FF_MISSING" != 1 ]]; then continue; fi
    say "Installing ${formula} with Homebrew."
    if ! "$BREW_BIN" install "$formula" 2>&1 | tee -a "$INSTALL_LOG"; then say "Could not install ${formula}. Details are in: ${INSTALL_LOG}"; return 1; fi
  done
  if [[ "$PY_MISSING" == 1 ]] && ! choose_python; then say "Python is still missing or the selected Python cannot run. Installation stopped."; return 12; fi
  if [[ "$FF_MISSING" == 1 ]] && ! choose_ffmpeg; then say "ffmpeg with libx264 or ffprobe is still missing. Installation stopped."; return 13; fi
  say "The missing items are now available."
  return 0
}

write_launcher() {
  "$CHOSEN_PYTHON" -c '
import pathlib, sys
src, dst = sys.argv[1], sys.argv[2]
values = [
    ("@PREFIX@", sys.argv[3]),
    ("@MODULES@", sys.argv[4]),
    ("@PYTHON@", sys.argv[5]),
    ("@DATA@", sys.argv[6]),
    ("@APP@", sys.argv[7]),
]
text = pathlib.Path(src).read_text(encoding="utf-8")
for key, _value in values:
    if key not in text:
        sys.stderr.write("missing placeholder %s\n" % key)
        raise SystemExit(2)
def esc(value):
    return value.replace("\\", "\\\\").replace("\"", "\\\"")
for key, value in values:
    text = text.replace(key, esc(value))
for key, _value in values:
    if key in text:
        sys.stderr.write("leftover placeholder %s\n" % key)
        raise SystemExit(2)
pathlib.Path(dst).write_text(text, encoding="utf-8")
' "$SOURCE/launcher.py.in" "$LAUNCHER" "$PREFIX" "$RESOLVE_MODULES" "$VENV_PY" "$DATA_DIR" "$APP_DIR"
}

if [[ $# -gt 1 ]]; then
  say "Usage: bash install.sh [--check]"
  exit 1
fi
if [[ $# -eq 1 ]]; then
  case "$1" in
    --check) MODE="check" ;;
    *)
      say "Usage: bash install.sh [--check]"
      exit 1
      ;;
  esac
fi

SOURCE=$(cd "$(dirname "$0")" && pwd)
PREFIX="${PROXYMITY_PREFIX:-$HOME/Library/Application Support/Proxymity}"
SCRIPTS_DIR="${PROXYMITY_SCRIPTS_DIR:-$HOME/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility}"
RESOLVE_MODULES="${PROXYMITY_RESOLVE_MODULES:-/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting/Modules}"
RESOLVE_APP="${PROXYMITY_RESOLVE_APP:-/Applications/DaVinci Resolve/DaVinci Resolve.app}"
if [[ -z "${PROXYMITY_SEARCH_DIRS+x}" ]]; then
  SEARCH_DIRS="/opt/homebrew/bin:/usr/local/bin"
else
  SEARCH_DIRS="$PROXYMITY_SEARCH_DIRS"
fi

while [[ "$PREFIX" != "/" && "$PREFIX" == */ ]]; do
  PREFIX="${PREFIX%/}"
done
while [[ "$SCRIPTS_DIR" != "/" && "$SCRIPTS_DIR" == */ ]]; do
  SCRIPTS_DIR="${SCRIPTS_DIR%/}"
done

LAUNCHER="${SCRIPTS_DIR}/Proxymity.py"
APP_DIR="${PREFIX}/app"
DATA_DIR="${PREFIX}/data"
VENV_DIR="${PREFIX}/venv"
VENV_PY="${VENV_DIR}/bin/python"

if [[ "$MODE" == "install" ]]; then
  if [[ ! -d "$SOURCE/app" || ! -f "$SOURCE/launcher.py.in" || ! -f "$SOURCE/requirements.txt" ]]; then
    say "This installer cannot see the Proxymity app files next to it."
    say "Unzip the download again, keep the files together, and open Install Proxymity from that folder."
    exit 1
  fi
  if [[ ! -f "$SOURCE/app/native/Proxymity" ]]; then
    say "The Proxymity program is missing from this download."
    say "Download Proxymity again from https://proxymity.moo.llc and run the installer again."
    exit 1
  fi
fi

preflight
preflight_status=$?
if [[ "$preflight_status" == 17 ]]; then exit 0; fi
if [[ "$preflight_status" != 0 ]]; then exit "$preflight_status"; fi

if [[ "$MODE" == "check" ]]; then
  say "Check finished. Nothing was changed."
  exit 0
fi

if [[ -e "$PREFIX" && ! -d "$PREFIX" ]]; then
  say "The install location exists and is not a folder: ${PREFIX}"
  exit 1
fi
if ! mkdir -p -- "$PREFIX" "$DATA_DIR"; then
  say "Could not create the install folder: ${PREFIX}"
  exit 1
fi
if [[ -z "$INSTALL_LOG" ]]; then open_log; fi
if xattr -p com.apple.quarantine "$SOURCE" >/dev/null 2>&1; then
  if xattr -dr com.apple.quarantine "$SOURCE" >>"$INSTALL_LOG" 2>&1; then say "Cleared the download block on the installer files."; else say "Could not clear the download block on the installer files."; fi
fi
say "Installing into: ${PREFIX}"
say "Resolve script will be written to: ${LAUNCHER}"
say "Resolve scripting modules path: ${RESOLVE_MODULES}"

if ! move_aside "$APP_DIR" "app folder"; then
  exit 1
fi
if ! ditto "$SOURCE/app" "$APP_DIR"; then
  say "Could not copy the app files into: ${APP_DIR}"
  exit 1
fi
say "Copied the app files."
if [[ -f "$APP_DIR/native/Proxymity" ]]; then
  chmod +x "$APP_DIR/native/Proxymity" || true
fi

if ! move_aside "$VENV_DIR" "Python environment"; then
  exit 1
fi
if ! "$CHOSEN_PYTHON" -m venv "$VENV_DIR" >>"$INSTALL_LOG" 2>&1; then
  say "Could not create the Python environment with: ${CHOSEN_PYTHON}"
  say "Details are in: ${INSTALL_LOG}"
  exit 14
fi
say "Created a Python environment."

if ! "$VENV_PY" -m pip install --disable-pip-version-check --no-input -r "$SOURCE/requirements.txt" >>"$INSTALL_LOG" 2>&1; then
  say "Could not install the Python packages Proxymity needs."
  say "Details are in: ${INSTALL_LOG}"
  exit 14
fi
say "Installed the Python packages Proxymity needs."

if [[ -e "$SCRIPTS_DIR" && ! -d "$SCRIPTS_DIR" ]]; then
  say "The Resolve scripts location exists and is not a folder: ${SCRIPTS_DIR}"
  exit 1
fi
if ! mkdir -p -- "$SCRIPTS_DIR"; then
  say "Could not create the Resolve scripts folder: ${SCRIPTS_DIR}"
  exit 1
fi
if ! move_aside "$LAUNCHER" "Resolve script"; then
  exit 1
fi
if ! write_launcher >>"$INSTALL_LOG" 2>&1; then
  say "Could not write the Resolve script: ${LAUNCHER}"
  say "Details are in: ${INSTALL_LOG}"
  exit 1
fi
say "Installed the Resolve script."

xattr -dr com.apple.quarantine "$PREFIX" >>"$INSTALL_LOG" 2>&1 || true
say "Cleared the download quarantine flag on the installed files, if there was one."

HOST="$APP_DIR/native/Proxymity"
if [[ ! -f "$HOST" || ! -x "$HOST" ]]; then
  say "The install check failed. The Proxymity program is missing or is not allowed to run."
  say "Expected it at: ${HOST}"
  exit 15
fi
if ! "$VENV_PY" -c '
import sys
native, app = sys.argv[1], sys.argv[2]
sys.path.insert(0, app)
sys.path.insert(0, native)
import PIL
import numpy
import av
import settings_service
import prod_selection
import proc_tree
' "$APP_DIR/native" "$APP_DIR" >>"$INSTALL_LOG" 2>&1; then
  say "The install check failed. Proxymity could not load its Python packages."
  say "Details are in: ${INSTALL_LOG}"
  exit 15
fi
say "Checked that the program, Python packages, and scripts are in place."
if command -v spctl >/dev/null 2>&1 && ! spctl --assess --type execute "$HOST" >>"$INSTALL_LOG" 2>&1; then
  say "macOS may block Proxymity when it first opens from Resolve."
  if ask_yes_no "Open Privacy & Security now? [y/n]"; then
    if ! open "x-apple.systempreferences:com.apple.preference.security?Privacy_Security"; then say "Could not open Privacy & Security automatically."; fi
  fi
fi
say "Open DaVinci Resolve, then Workspace > Scripts > Proxymity"
exit 0
