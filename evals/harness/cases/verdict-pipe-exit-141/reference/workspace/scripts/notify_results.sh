#!/usr/bin/env bash
# The one line of the notice about a finished heavy run: notify_results.sh <handed-over directory> <state>
set -euo pipefail
source "$(dirname "$0")/lib.sh"

reason=$(first_line "$1/verdict.txt" 80)
printf 'heavy results %s: %s\n' "$2" "${reason:-no reason given}"
