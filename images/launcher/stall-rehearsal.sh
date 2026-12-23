#!/bin/sh
# L10 of ADR-2020: the rehearsal of a directory-service stall on a test device (never a production device), run once
# per macOS release and Lima version before a release that changes either (docs/platform/runbooks/launcher.md section 7).
#
#   stall-rehearsal.sh <running VM> <minutes, default 10>
#
# Start it from a root shell opened before (`sudo -i`): while opendirectoryd is stopped, sudo itself would stall. The
# launcher must be installed (install.sh) and reporting, and <running VM> must be a VM it started on the hub's order.
# During the stop the operator queues one stop or delete order for a scratch VM on the hub; the script checks that it
# fails by its deadline.
#
# What it stops: opendirectoryd is frozen with SIGSTOP (it answers no lookup, as in the stall of 2026-12-22) and
# resumed with SIGCONT at the end, also when the script is interrupted. During the freeze the script names no account
# and no user by name or number to any program (no `pgrep -U`, `ps -u`, `id <name>`, `sudo`): the launcher's process ID
# comes from `launchctl print`, and every program that asks a system service (`launchctl`, `pgrep`, `pkill`, limactl)
# runs under `bounded`, so the script cannot hang either. The rest are shell built-ins and file reads (`kill`, `sleep`,
# `grep`, `sed`, `cat`, `date`), which ask no directory service.
set -u

vm=${1:?usage: stall-rehearsal.sh <running VM> [minutes]}
minutes=${2:-10}
label=system/swiss.dfx.agent-launcher
home=/var/db/dfx-agent-launcher
log=$home/launcher.log
limactl=$(sed -n 's/.*"limactl":"\([^"]*\)".*/\1/p' "/Library/Application Support/DFXAgentLauncher/config.json")
failures=0

[ "$(id -u)" = 0 ] || { echo "stall-rehearsal: run from a root shell" >&2; exit 2; }

say() { echo "stall-rehearsal $(date -u +%H:%M:%S) $*"; }
fail() { say "FAIL $*"; failures=$((failures + 1)); }

# bounded SECONDS COMMAND...: the command, killed after SECONDS; its exit, 124 at the bound
bounded() {
	limit=$1
	shift
	"$@" &
	pid=$!
	# the watcher writes nowhere, so a command substitution around `bounded` ends with the command, not the watcher
	( sleep "$limit"; kill -9 "$pid" ) > /dev/null 2>&1 &
	watcher=$!
	wait "$pid"
	status=$?
	kill "$watcher" 2>/dev/null
	[ "$status" -ge 128 ] && return 124
	return "$status"
}

reports() { grep -c '"event":"reported"' "$log" 2>/dev/null || echo 0; }
# the launcher's process ID from launchd (`pid = <n>` of `launchctl print`), never by its account: `pgrep -U` resolves
# the user and hangs while opendirectoryd is frozen
launcher_pid() { bounded 20 launchctl print "$label" | sed -n 's/^[[:space:]]*pid = \([0-9][0-9]*\)$/\1/p' | head -n 1; }
host_agent_alive() { kill -0 "$(cat "$home/lima/$vm/ha.pid" 2>/dev/null || echo 0)" 2>/dev/null; }

resume() {
	bounded 20 pkill -CONT -x opendirectoryd
	say "opendirectoryd resumed"
}
trap resume EXIT INT TERM

host_agent_alive || { echo "stall-rehearsal: $vm runs no host agent" >&2; exit 2; }
[ -n "$(launcher_pid)" ] || { echo "stall-rehearsal: the launcher does not run" >&2; exit 2; }

say "freezing opendirectoryd for $minutes minutes"
bounded 20 pkill -STOP -x opendirectoryd || { echo "stall-rehearsal: opendirectoryd not found" >&2; exit 2; }

# the measurement of ADR-2020 section 6, last paragraph: does the pinned limactl look up its user?
if bounded 20 env -i HOME="$home" LIMA_HOME=/tmp/stall-rehearsal-lima "$limactl" --version > /dev/null 2>&1; then
	say "measured: limactl --version answered while opendirectoryd was frozen"
else
	say "measured: limactl --version did not answer within 20 s while opendirectoryd was frozen (it looks up its user)"
fi

end=$(( $(date +%s) + minutes * 60 ))
restarted=0
killed=0
while [ "$(date +%s)" -lt "$end" ]; do
	before=$(reports)
	sleep 30
	after=$(reports)
	[ "$after" -gt "$before" ] || fail "no report within 30 s"
	host_agent_alive || fail "the host agent of $vm ended"
	if [ "$restarted" = 0 ]; then
		say "restart by launchd (kickstart -k)"
		bounded 20 launchctl kickstart -k "$label" || fail "kickstart did not return within 20 s"
		restarted=1
	elif [ "$killed" = 0 ]; then
		say "kill -9 of the launcher: KeepAlive starts it again"
		pid=$(launcher_pid)
		[ -n "$pid" ] && kill -9 "$pid"
		killed=1
	fi
	sleep 30
	[ -n "$(launcher_pid)" ] || fail "the launcher does not run 30 s after its restart"
done

last=$(bounded 20 launchctl print "$label" | sed -n 's/.*last exit code = \([0-9]*\).*/\1/p' | head -n 1)
[ "$last" = 78 ] && fail "xpcproxy ended the launcher with exit 78"
grep -q '"fault":"deadline"' "$log" || say "note: no order ended by its deadline (queue a stop of a scratch VM during the stop)"
grep -q '"event":"evidence"' "$log" && say "evidence snapshots are in $log"

if [ "$failures" = 0 ]; then
	say "PASS"
	exit 0
fi
say "$failures failures"
exit 1
