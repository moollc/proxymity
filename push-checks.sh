#!/bin/zsh
# push-checks.sh: release checks for Proxymity, run by push-safe on a copy of HEAD (the folder you are in).
# Check source-only download links or validate the package and download script together.
emulate -L zsh
setopt pipefail
fail=0
bad() { echo "FAIL  $*"; fail=1; }

V=$(tr -d ' \n' < VERSION 2>/dev/null)
[ -n "$V" ] || { bad "VERSION is missing or empty"; exit 1; }
ZIP="docs/download/Proxymity-$V-macOS.zip"
if [ ! -f "$ZIP" ]; then
  if grep -Eq 'download/|proxymity\.moo\.llc/get\.(sh|ps1)|^DOWNLOAD_URL=' docs/index.html docs/get.sh docs/get.ps1; then
    bad 'the site advertises an installer that has not been packaged'
    exit 1
  fi
  echo 'source-only checks ok: no prebuilt installer advertised'
  exit 0
fi
others=("${(@f)$(ls docs/download | grep -v "^Proxymity-$V-macOS.zip$")}")
[ -n "${others[1]}" ] && bad "docs/download holds files for other versions: ${others[*]}"

sha=$(shasum -a 256 "$ZIP" | cut -d' ' -f1)
get_sha=$(sed -n 's/^EXPECTED_SHA256="\(.*\)"$/\1/p' docs/get.sh)
get_ver=$(sed -n 's/^VERSION="\(.*\)"$/\1/p' docs/get.sh)
[ "$sha" = "$get_sha" ] || bad "docs/get.sh checksum ($get_sha) does not match the zip ($sha)"
[ "$V" = "$get_ver" ] || bad "docs/get.sh version ($get_ver) does not match VERSION ($V)"
[ -x docs/get.sh ] || bad "docs/get.sh is not executable"

grep -q "download/Proxymity-$V-macOS.zip" docs/index.html || bad "docs/index.html does not link the $V zip"
grep -Eo 'download/Proxymity-[0-9.]+-macOS\.zip' docs/index.html | grep -vq "Proxymity-$V-macOS.zip" && bad "docs/index.html links a zip for another version"
[ "$(cat docs/CNAME 2>/dev/null)" = "proxymity.moo.llc" ] || bad "docs/CNAME is not proxymity.moo.llc"

# the zip itself
list=$(unzip -Z1 "$ZIP" 2>/dev/null) || { bad "$ZIP cannot be read"; exit 1; }
for f in "Proxymity-$V/install.sh" "Proxymity-$V/uninstall.sh" "Proxymity-$V/Install Proxymity.app/Contents/MacOS/Install Proxymity" "Proxymity-$V/Install Proxymity.app/Contents/Resources/Install Proxymity.command" "Proxymity-$V/Install Proxymity.app/Contents/Info.plist" "Proxymity-$V/START HERE - if macOS blocks the installer.txt" "Proxymity-$V/app/native/Proxymity" "Proxymity-$V/NOTICE" "Proxymity-$V/LICENSES.txt" "Proxymity-$V/requirements.txt"; do
  echo "$list" | grep -qxF "$f" || bad "zip is missing $f"
done
echo "$list" | grep -Eiq '(^|/)\.DS_Store$|__MACOSX|\.before-|\.log$|(^|/)runs/' && bad "zip contains junk (.DS_Store, __MACOSX, .before-*, logs, runs/)"
T=$(mktemp -d "${TMPDIR:-/tmp}/push-checks.XXXXXX")
unzip -q "$ZIP" -d "$T"
# patterns are assembled from pieces so this file does not trip the hygiene scan itself
PERS="/Use""rs/|roy""mcgregor|Roys-Mac""Book|@gma""il\\.com|moollc""\\.com|astra""-work|model-""bench"
hits=$(grep -rIl -E "$PERS" "$T" 2>/dev/null | head -3)
[ -n "$hits" ] && bad "personal strings in the zip text files: $hits"
bin_hits=$(strings -a "$T/Proxymity-$V/app/native/Proxymity" | grep -E "$PERS" | head -1)
[ -n "$bin_hits" ] && bad "personal string in the host binary: $bin_hits"
archs=$(lipo -archs "$T/Proxymity-$V/app/native/Proxymity" 2>/dev/null)
[[ "$archs" == *arm64* && "$archs" == *x86_64* ]] || bad "host binary is not universal (arm64 and x86_64): '$archs'"
for s in install.sh uninstall.sh "Install Proxymity.app/Contents/MacOS/Install Proxymity" "Install Proxymity.app/Contents/Resources/Install Proxymity.command" "app/native/Proxymity"; do
  [ -x "$T/Proxymity-$V/$s" ] || bad "$s is not executable inside the zip"
done
# the install preflight must run from the unzipped package
PROXYMITY_PREFIX="$T/prefix" PROXYMITY_SCRIPTS_DIR="$T/scripts" bash "$T/Proxymity-$V/install.sh" --check >/dev/null 2>&1
rc=$?
case $rc in
  0) ;;
  11|12|13) echo "warn  install.sh --check exited $rc on this Mac (Resolve, Python or ffmpeg missing here)";;
  *) bad "install.sh --check exited $rc from the unzipped package";;
esac
[ $fail = 0 ] && echo "release checks ok: Proxymity $V, zip sha256 ${sha[1,12]}"
exit $fail
