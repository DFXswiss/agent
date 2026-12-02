#!/bin/bash
# HOT-55 reproduction: the real guest processes under simulated sessions (hot-55-guest-memory.md).
# Usage (as root in a Linux work VM): run.sh <label> <seconds> [src dir]
# Knobs: REPRO_ACTIVE, REPRO_LIFE_MIN, REPRO_LIFE_MAX, REPRO_FILES, REPRO_DROP_AT, REPRO_ACTIVE_LATER (control_proc.py),
# REPRO_BODY_MAX, REPRO_PAUSE (driver.py), REPRO_TRACE=1 and REPRO_MID_DUMP=<seconds> (tracemalloc dumps),
# MALLOC_ARENA_MAX like the units. Samples: /tmp/r-<label>/rss.csv.
set -u
LABEL=$1; SECONDS_RUN=$2
HERE=$(cd "$(dirname "$0")" && pwd)
SRC=${3:-$(cd "$HERE/../../../../src" && pwd)}
W=/tmp/r-$LABEL
rm -rf "$W"; mkdir -p "$W/state"
echo "control-token-for-repro-only-0123456789" > "$W/token"
cat /proc/sys/kernel/random/boot_id > "$W/boot"
echo '{"landlock_abi": 6}' > "$W/build.json"
echo '{"version": "2.1.330"}' > "$W/install.json"
export AGENT_GUEST_CONTROL_SOCKET=$W/c.sock AGENT_GUEST_API_SOCKET=$W/a.sock
export AGENT_GUEST_CONTROL_GROUP=root AGENT_GUEST_API_GROUP=root AGENT_GUEST_ORCH_GROUP=root
export AGENT_GUEST_CONTROL_TOKEN_FILE=$W/token AGENT_GUEST_JOURNAL=$W/state/journal.db
export AGENT_GUEST_API_PORT=${API_PORT:-17700} AGENT_GUEST_BUILD_FILE=$W/build.json
export AGENT_GUEST_CLAUDE_INSTALL_FILE=$W/install.json AGENT_GUEST_BOOT_ID_FILE=$W/boot
CONTRACTS=$(dirname "$SRC")/contracts
export AGENT_GUEST_CONTRACTS=$CONTRACTS AGENT_GUEST_ORCH_SOCKET=$W/o.sock
export AGENT_GUEST_ORCH_MCP_SOCKET=$W/om.sock
python3 -s "$HERE/control_proc.py" "$SRC" "$W" 2>"$W/control.err" &
CPID=$!
for _ in $(seq 100); do [ -S "$W/a.sock" ] && break; sleep 0.1; done
python3 -s "$HERE/api_proc.py" "$SRC" "$W" 2>"$W/api.err" &
APID=$!
for _ in $(seq 100); do [ -f "$W/api.pid" ] && [ -f "$W/sessions.json" ] && break; sleep 0.2; done
sleep 1
[ -n "${REPRO_MID_DUMP:-}" ] && (sleep "$REPRO_MID_DUMP"; kill -USR1 $CPID $APID) &
env -u MALLOC_ARENA_MAX -u MALLOC_MMAP_THRESHOLD_ -u MALLOC_TRIM_THRESHOLD_ \
  python3 "$HERE/driver.py" "$W" "$AGENT_GUEST_API_PORT" "$W/c.sock" "$(cat "$W/token")" "$SECONDS_RUN" "$W/rss.csv"
if [ "${REPRO_TRACE:-0}" = 1 ]; then kill -USR1 $CPID $APID; sleep 20; fi
kill $APID; kill $CPID; wait
echo "--- control.err (tail)"; tail -5 "$W/control.err"; echo "--- api.err (tail)"; tail -5 "$W/api.err"
