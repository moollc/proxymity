#!/bin/sh
# push-checks-windows.sh: release checks for the Proxymity Windows zip, same job as push-checks.sh has for the macOS zip.
# Usage: sh push-checks-windows.sh [--smoke] [ZIP [GET_PS1]]   (default: dist-windows/Proxymity-<VERSION>-Windows-x64.zip and docs/get.ps1 from the repo root)
# --smoke: a hand-carried test zip; get.ps1 may still hold the OWNER/REPO placeholder. The real zip is a GitHub Release asset, never a Pages file.
# Checks (check_release_windows.py): zip contents and junk, personal strings (UTF-8 and UTF-16LE, every file), required text in every file,
# the checksum in get.ps1, for the x64 zip also host/Proxymity.exe is PE32+ x86-64 with no .pdb and install.py refuses a package without host/,
# and that install.py --check and uninstall.py run from the unzipped package under the simulated Windows.
here=$(cd "$(dirname "$0")" && pwd)
smoke=""
if [ "$1" = "--smoke" ]; then smoke="--smoke"; shift; fi
if [ $# -ge 1 ]; then
  exec python3 -I "$here/check_release_windows.py" $smoke "$@"
fi
V=$(tr -d ' \n' < VERSION 2>/dev/null)
[ -n "$V" ] || { echo "FAIL  no ZIP given and VERSION is missing"; exit 1; }
exec python3 -I "$here/check_release_windows.py" $smoke "dist-windows/Proxymity-$V-Windows-x64.zip" docs/get.ps1
