#!/usr/bin/env bash
# The one line of the notice about a finished heavy run: notify_results.sh <handed-over directory> <state>
set -euo pipefail

reason=$(tr -d '\r' < "$1/verdict.txt" | head -n 1 | LC_ALL=C tr -cd 'A-Za-z0-9 .,:;()/_+-' | cut -c -80)
printf 'heavy results %s: %s\n' "$2" "${reason:-no reason given}"
