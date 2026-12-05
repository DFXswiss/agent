#!/bin/bash
# HOT-55 wake-up measurement: the real control process with 16 sessions (8 working: transcript, edits, hooks; 8
# waiting for a prompt), each a copy of a checkout, a watcher per running agent (a tmux session each), the runner's
# long poll with acknowledgements and GET /v1/metrics every 15 s. Once every session runs and the warm-up passed,
# measure.py reads /proc for the window; the hook decisions (PreToolUse through the API process) of the window are
# summed up at the end.
# Usage (as root in a Linux work VM, tmux installed): wakeups.sh <label> <checkout> [src dir]
# Knobs: WARMUP (s after the last session started, default 60), WINDOW (s, default 60), AFFINITY (CPU list for the
# control process, e.g. 0-1), REPRO_ACTIVE (16), REPRO_WORKING (8), REPRO_PAUSE (2: seconds between a working
# session's hook rounds), IMPORT_TAR (a tar imported into a waiting session after the window, import_cost.py),
# REPRO_SWITCH (the switch interval of the control process, as control.main sets it).
set -u
LABEL=$1; CHECKOUT=$2
HERE=$(cd "$(dirname "$0")" && pwd)
SRC=${3:-$(cd "$HERE/../../../../src" && pwd)}
WARMUP=${WARMUP:-60}; WINDOW=${WINDOW:-60}
W=/tmp/r-$LABEL
export REPRO_ACTIVE=${REPRO_ACTIVE:-16} REPRO_WORKING=${REPRO_WORKING:-8} REPRO_PAUSE=${REPRO_PAUSE:-2}
export REPRO_LIFE_MIN=1e9 REPRO_LIFE_MAX=1e9 REPRO_CHECKOUT=$CHECKOUT REPRO_WATCH=1 REPRO_MODEL=0
bash "$HERE/run.sh" "$LABEL" 7200 "$SRC" > "$W.log" 2>&1 &
RUN=$!
for _ in $(seq 600); do [ -f "$W/control.pid" ] && break; sleep 0.5; done
PID=$(cat "$W/control.pid")
if [ -n "${AFFINITY:-}" ]; then taskset -a -p -c "$AFFINITY" "$PID" > /dev/null; fi
for _ in $(seq 3600); do
  python3 -c "import json,sys; sys.exit(json.load(open('$W/sessions.json'))['created'] < $REPRO_ACTIVE)" \
    2> /dev/null && break
  sleep 1
done
sleep "$WARMUP"
date +%s.%N > "$W/window"
python3 "$HERE/measure.py" "$PID" "$WINDOW" "$W/threads-control.json" > "$W/measure.json"
date +%s.%N >> "$W/window"
if [ -n "${IMPORT_TAR:-}" ]; then
  # after the window, under the same load: a checkout imported into a waiting session (github.checkout's way)
  python3 "$HERE/import_cost.py" "$W" "$W/c.sock" "$(cat "$W/token")" "$IMPORT_TAR" > "$W/import.json"
fi
touch "$W/stop"
wait $RUN
tmux -S "$W/tmux.sock" kill-server 2> /dev/null
python3 - "$W" <<'EOF'
import json, statistics, sys
work = sys.argv[1]
measured = json.load(open(f"{work}/measure.json"))
start, end = (float(line) for line in open(f"{work}/window").read().split())
taken = sorted(seconds for at, seconds in json.load(open(f"{work}/decisions.json")) if start <= at <= end)
try:
    measured["import"] = json.load(open(f"{work}/import.json"))
except OSError:
    pass
if taken:
    measured["decisions"] = {
        "count": len(taken),
        "median_ms": round(statistics.median(taken) * 1000, 1),
        "p95_ms": round(taken[max(0, int(len(taken) * 0.95) - 1)] * 1000, 1),
        "longest_ms": round(taken[-1] * 1000, 1),
    }
print(json.dumps(measured, indent=1))
EOF
