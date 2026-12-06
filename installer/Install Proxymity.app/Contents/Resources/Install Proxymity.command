#!/bin/bash
# Double-click wrapper: run the installer, then wait so the Terminal window stays open.
set -u

HERE=$(cd "$(dirname "$0")/../../.." && pwd)
cd "$HERE" || exit 1

if [[ ! -f "$HERE/install.sh" ]]; then
  printf '%s\n' "Proxymity: install.sh is not in this folder."
  printf '%s\n' "Proxymity: Press Return to close this window."
  read -r _ || true
  exit 1
fi

bash "$HERE/install.sh"
status=$?
printf '\n'
printf '%s\n' "Proxymity: Press Return to close this window."
read -r _ || true
exit "$status"
