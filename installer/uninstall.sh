#!/bin/bash
# Proxymity macOS uninstall. Moves the install folder and the Resolve script to the Trash.
set -u

say() {
  printf 'Proxymity: %s\n' "$*"
}

move_to_trash() {
  local src="$1"
  local base dest stamp n
  if [[ ! -e "$src" && ! -L "$src" ]]; then
    return 1
  fi
  base=$(basename -- "$src")
  dest="${TRASH}/${base}"
  if [[ -e "$dest" || -L "$dest" ]]; then
    stamp=$(date +%Y%m%d-%H%M%S)
    dest="${TRASH}/${base}-${stamp}"
    n=0
    while [[ -e "$dest" || -L "$dest" ]]; do
      n=$((n + 1))
      dest="${TRASH}/${base}-${stamp}-${n}"
    done
  fi
  if ! mv -- "$src" "$dest"; then
    say "Could not move ${src} to the Trash."
    return 2
  fi
  say "Moved ${src} to ${dest}"
  return 0
}

PREFIX="${PROXYMITY_PREFIX:-$HOME/Library/Application Support/Proxymity}"
SCRIPTS_DIR="${PROXYMITY_SCRIPTS_DIR:-$HOME/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility}"
while [[ "$PREFIX" != "/" && "$PREFIX" == */ ]]; do
  PREFIX="${PREFIX%/}"
done
while [[ "$SCRIPTS_DIR" != "/" && "$SCRIPTS_DIR" == */ ]]; do
  SCRIPTS_DIR="${SCRIPTS_DIR%/}"
done
LAUNCHER="${SCRIPTS_DIR}/Proxymity.py"
TRASH="${HOME}/.Trash"

if [[ ! -d "$TRASH" ]]; then
  if ! mkdir -p -- "$TRASH"; then
    say "Could not create the Trash folder: ${TRASH}"
    exit 1
  fi
fi

moved=0
failed=0
move_to_trash "$PREFIX"
status=$?
if [[ "$status" -eq 0 ]]; then
  moved=1
elif [[ "$status" -eq 2 ]]; then
  failed=1
fi
move_to_trash "$LAUNCHER"
status=$?
if [[ "$status" -eq 0 ]]; then
  moved=1
elif [[ "$status" -eq 2 ]]; then
  failed=1
fi

if [[ "$failed" -ne 0 ]]; then
  exit 1
fi
if [[ "$moved" -eq 0 ]]; then
  say "Nothing is installed, so nothing was moved."
fi
exit 0
