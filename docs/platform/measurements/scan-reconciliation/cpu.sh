#!/bin/bash
# CPU of the real control process with many sessions over real checkouts (scan-reconciliation.md).
# Usage (as root in a Linux work VM): bash cpu.sh <label> <src dir> <checkout dir>
# The harness is ../hot-55/control_proc.py: the real ControlService and capture, REPRO_ACTIVE sessions, each a copy of
# <checkout dir> as its workspace, all working (transcript, edits) for the whole run. After all sessions started and
# WARM seconds passed, utime and stime of the process are read from /proc/<pid>/stat over MEASURE seconds, together
# with the context switches of all its threads; then py-spy records PROFILE seconds when it is installed.
set -u
LABEL=$1; SRC=$2; CHECKOUT=$3
HERE=$(cd "$(dirname "$0")" && pwd)
W=/tmp/s-$LABEL
rm -rf "$W"; mkdir -p "$W/state"
echo "control-token-for-repro-only-0123456789" > "$W/token"
cat /proc/sys/kernel/random/boot_id > "$W/boot"
echo '{"landlock_abi": 6}' > "$W/build.json"
echo '{"version": "2.1.330"}' > "$W/install.json"
export AGENT_GUEST_CONTROL_SOCKET=$W/c.sock AGENT_GUEST_API_SOCKET=$W/a.sock
export AGENT_GUEST_CONTROL_GROUP=root AGENT_GUEST_API_GROUP=root AGENT_GUEST_ORCH_GROUP=root
export AGENT_GUEST_CONTROL_TOKEN_FILE=$W/token AGENT_GUEST_JOURNAL=$W/state/journal.db
export AGENT_GUEST_API_PORT=0 AGENT_GUEST_BUILD_FILE=$W/build.json
export AGENT_GUEST_CLAUDE_INSTALL_FILE=$W/install.json AGENT_GUEST_BOOT_ID_FILE=$W/boot
export AGENT_GUEST_CONTRACTS=$(dirname "$SRC")/contracts AGENT_GUEST_ORCH_SOCKET=$W/o.sock
export AGENT_GUEST_ORCH_MCP_SOCKET=$W/om.sock
ACTIVE=${REPRO_ACTIVE:-16}
export REPRO_CHECKOUT=$CHECKOUT REPRO_ACTIVE=$ACTIVE REPRO_LIFE_MIN=100000 REPRO_LIFE_MAX=100000
export REPRO_WORKING=${REPRO_WORKING:-$ACTIVE}
python3 -s "$HERE/../hot-55/control_proc.py" "$SRC" "$W" 2>"$W/control.err" &
CPID=$!
started() {
  python3 - "$W/sessions.json" "$ACTIVE" <<'EOF'
import json, sys
try:
    active = json.load(open(sys.argv[1]))["active"]
except (OSError, ValueError):
    sys.exit(1)
sys.exit(0 if len(active) >= int(sys.argv[2]) else 1)
EOF
}
until started; do sleep 1; kill -0 $CPID || { tail "$W/control.err"; exit 1; }; done
sleep "${WARM:-30}"
switches() { cat /proc/$CPID/task/*/status | awk '/ctxt_switches/ {n += $2} END {print n}'; }
read -r U0 S0 < <(awk '{print $14, $15}' /proc/$CPID/stat)
X0=$(switches); T0=$(date +%s.%N)
sleep "${MEASURE:-60}"
read -r U1 S1 < <(awk '{print $14, $15}' /proc/$CPID/stat)
X1=$(switches); T1=$(date +%s.%N)
TCK=$(getconf CLK_TCK)
python3 - "$LABEL" "$U0" "$S0" "$U1" "$S1" "$X0" "$X1" "$T0" "$T1" "$TCK" "$ACTIVE" <<'EOF'
import sys
label, u0, s0, u1, s1, x0, x1, t0, t1, tck, active = sys.argv[1:]
wall = float(t1) - float(t0)
user, system = (int(u1) - int(u0)) / int(tck), (int(s1) - int(s0)) / int(tck)
print(f"{label}: sessions={active} wall={wall:.1f}s user={user:.2f}s sys={system:.2f}s "
      f"cores={(user + system) / wall:.3f} switches/s={(int(x1) - int(x0)) / wall:.0f}")
EOF
echo "threads: $(ls /proc/$CPID/task | wc -l)"
if command -v py-spy >/dev/null; then
  py-spy record -d "${PROFILE:-30}" -r 100 -p $CPID -f raw -o "$W/profile.txt" >/dev/null 2>&1
  echo "profile: $W/profile.txt"
fi
kill $CPID; wait
echo "--- control.err (tail)"; tail -3 "$W/control.err"
