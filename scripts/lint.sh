#!/usr/bin/env bash
# lint.sh — run every convention check; on failure print what to do instead.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 1

status=0

print_guidance() {
    cat <<'GUIDE'

HOW TO FIX (never add noqa / type: ignore without a code and a reason,
and never add new entries to the baseline in pyproject.toml):
  ANN*     add explicit parameter and return types ("-> None" if nothing returned)
  BLE001   catch the specific exception and surface it; do not swallow
  PLR2004  extract the literal to a named UPPER_CASE constant
  C901     split the function (max complexity 10); use early returns
  T201     use logging, not print
  TID251   use throttle.wait() instead of time.sleep (or fix the timing issue)
  ERA001   delete commented-out code
  F*       remove unused names, define undefined ones, delete duplicates
  E501     wrap lines at 88 characters
  mypy     fully type new code; do not use Any
GUIDE
}

ruff check projects || { status=1; print_guidance; }
mypy || { status=1; print_guidance; }
shellcheck scripts/*.sh || status=1

exit "$status"
