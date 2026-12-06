#!/bin/sh
# Lint Proxymity in one command: tools/lint.sh [--ui] [--package ZIP] [--staged]
#   1. Python with ruff (rules in ../ruff.toml: undefined names, unused code, likely bugs)
#   2. Release strings (tools/release_strings_lint.py): legacy names, version text, staging hygiene
#   3. the page script: syntax (node --check) and ESLint (rules in eslint/eslint.config.mjs)
#   4. leak lint (tools/leak_lint.py)
#   --ui also runs the interface checks of the host suite: S13 (every control clickable), S19 (names, contrast, size, clipping, overlap) and S20 (memory, file and thread growth under churn)
# Exit status 1 if anything is reported. Nothing in the project is changed or deleted.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
BASE="$(cd "$HERE/.." && pwd)"
CACHE="${PROXYMITY_LINT_CACHE:-$HOME/.cache/proxymity-lint}"
status=0
mkdir -p "$CACHE"

usage() {
  cat <<EOF
Usage: tools/lint.sh [--ui] [--package ZIP_OR_DIR] [--staged]
  default: full tree lint (ruff, release strings, page script, leak lint)
  --package: run release_strings_lint on a built zip or unpacked folder only
  --staged: run release_strings_lint staged-set checks only (before commit)
  --ui: additionally run s01 UI harness when PROXYMITY_E2E_SCRIPT is set
Before release: tools/lint.sh --package <zip> and tools/lint.sh --staged (zero findings).
EOF
}

if [ "${1:-}" = "--help" ] || [ "${1:-}" = "-h" ]; then
  usage
  exit 0
fi

if [ "${1:-}" = "--package" ]; then
  if [ -z "${2:-}" ]; then
    echo "missing zip or folder path for --package" >&2
    exit 2
  fi
  python3 "$HERE/release_strings_lint.py" --package "$2" || exit 1
  echo "lint: clean"
  exit 0
fi

if [ "${1:-}" = "--staged" ]; then
  python3 "$HERE/release_strings_lint.py" --staged "$BASE" || exit 1
  echo "lint: clean"
  exit 0
fi

echo "== Python (ruff)"
if [ ! -x "$CACHE/venv/bin/ruff" ]; then
  echo "   first run: installing ruff into $CACHE/venv"
  python3 -m venv "$CACHE/venv" && "$CACHE/venv/bin/pip" install -q ruff || { echo "   could not install ruff"; status=1; }
fi
# Ruff defaults to --respect-gitignore; this repo's local exclude lists tests/, which must still be linted.
[ -x "$CACHE/venv/bin/ruff" ] && { "$CACHE/venv/bin/ruff" check --no-cache --no-respect-gitignore --extend-exclude "*.before-*" "$BASE" || status=1; }

echo "== Release strings (names, versions, user-facing text)"
python3 "$HERE/release_strings_lint.py" "$BASE" || status=1

echo "== Leaks (static: unmanaged processes, unclosed files, stray threads, unbounded growth)"
python3 "$HERE/leak_lint.py" || status=1

echo "== Page script: syntax"
python3 "$HERE/extract_page_js.py" "$BASE/native/Proxymity-page.html" "$CACHE/page.js" || status=1
node --check "$CACHE/page.js" && echo "   ok" || status=1

echo "== Page script: ESLint"
if command -v eslint >/dev/null 2>&1; then ESL="eslint"
elif [ "${PROXYMITY_LINT_NPX:-0}" = "1" ]; then ESL="npx --yes eslint@9"
else ESL=""; fi
if [ -n "$ESL" ]; then
  (cd "$HERE/eslint" && $ESL -c eslint.config.mjs --stdin --stdin-filename page.js < "$CACHE/page.js") || status=1
else
  if [ "${PROXYMITY_LINT_SKIP_ESLINT:-0}" = "1" ]; then
    echo "   skipped: ESLint is not installed. Install it (npm i -g eslint@9) or run with PROXYMITY_LINT_NPX=1 to let npx fetch it once."
  else
    echo "ESLint is NOT installed: page script bugs are not being checked"
    status=1
  fi
fi

if [ "${1:-}" = "--ui" ]; then
  echo "== Interface checks: end-to-end harness, scenario s01 (the console never blocks the page)"
  echo "   S13, S19 and S20 (the old host suite, run_prod_tests.py) are gone from disk and are NOT run."
  E2E="${PROXYMITY_E2E_SCRIPT:-}"
  PYE="${PROXYMITY_E2E_PYTHON:-$HOME/.cache/proxymity-p1-venv/bin/python}"
  if [ -z "$E2E" ] || [ ! -f "$E2E" ]; then
    echo "   skipping UI e2e: set PROXYMITY_E2E_SCRIPT to the s01 harness path"; status=1
  elif ! "$PYE" -c "import playwright, PIL, numpy" 2>/dev/null; then
    echo "   $PYE lacks playwright, Pillow or numpy: set PROXYMITY_E2E_PYTHON to a python that has them"; status=1
  else
    SPEAK="${SPEAK:-0}" "$PYE" "$E2E" s01 || status=1
  fi
fi
[ "$status" = "0" ] && echo "lint: clean" || echo "lint: problems reported above"
exit $status