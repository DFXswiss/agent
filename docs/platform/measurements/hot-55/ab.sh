#!/bin/bash
# HOT-55 runs 3 and 4: the same load against two source trees, 14 sessions for 8 minutes, then 2 for 7 minutes.
# Usage: ab.sh <src of the base> <src of the fix>   (the fix with MALLOC_ARENA_MAX=2 like its units)
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
export REPRO_DROP_AT=480 REPRO_ACTIVE_LATER=2 REPRO_ACTIVE=14 REPRO_LIFE_MIN=120 REPRO_LIFE_MAX=600
"$HERE/run.sh" abbase 900 "$1" > /tmp/abbase.log 2>&1
MALLOC_ARENA_MAX=2 "$HERE/run.sh" abfix 900 "$2" > /tmp/abfix.log 2>&1
