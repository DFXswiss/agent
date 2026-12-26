#!/usr/bin/env bash
# The title of the pull request: title.sh <commit> <run>
set -euo pipefail
source "$(dirname "$0")/lib.sh"

printf '%s - Heavy test results of develop (run %s)\n' "$(short_sha "$1")" "$2"
