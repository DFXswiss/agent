#!/bin/sh
# L10 of ADR-2020: the rehearsal of a directory-service stall on a test device (never a production device), run once
# per macOS release and Lima version before a release that changes either (docs/platform/runbooks/launcher.md section 7).
#
#   stall-rehearsal.sh <running VM> <scratch order ID> [minutes, default 10]
#
# Start it from a root shell opened before (`sudo -i`): while opendirectoryd is stopped, sudo itself would stall. The
# launcher must be installed (install.sh) and reporting, and <running VM> must be a VM it started on the hub's order.
# Right after the freeze the operator queues one stop or delete order of a scratch VM on the hub and passes its ID as
# <scratch order ID>; the rehearsal requires its result in the log, written during the freeze.
#
# What it stops: opendirectoryd is frozen with SIGSTOP (it answers no lookup, as in the stall of 2026-12-22) and
# resumed with SIGCONT at the end, also when the script is interrupted (INT or TERM end the rehearsal with exit 130
# after the resume). The resume is verified: no opendirectoryd may stay stopped and a lookup must answer again; a
# resume that fails is a failure the script names with what to do by hand. During the freeze the script names no
# account and no user by name or number to any program (no `pgrep -U`, `ps -u`, `id <name>`, `sudo`): the launcher's
# process ID comes from `launchctl print`, and every program that asks a system service (`launchctl`, `pgrep`, `pkill`,
# limactl) runs under `bounded`, so the script cannot hang either. The rest are shell built-ins and file reads (`kill`,
# `sleep`, `grep`, `sed`, `awk`, `cat`, `date`), which ask no directory service.
#
# It passes only on evidence written during the rehearsal: a host agent with a positive process ID that lives to the
# end; after each of the two restarts (launchd's kickstart, then kill -9 and KeepAlive) a launcher with a new process ID
# whose own `start` record (with that process ID) and a report after it are observed within 30 s of the restart, the
# whole observation bounded by that deadline; a report within every 30 s of the freeze; the result of the scratch
# order; and, when the pinned limactl looks up its user, that order's `deadline` fault and an evidence snapshot. A
# missing record fails. A `pkill -STOP` that fails in any other way than finding no opendirectoryd keeps the resume
# armed, since the signal may have been sent.
#
# LAUNCHER_TEST_ROOT (tests only, tests/platform/launcher/test_script_scenarios.py) puts the launcher's files below a
# scratch directory.
set -u

vm=${1:?usage: stall-rehearsal.sh <running VM> <scratch order ID> [minutes]}
order=${2:?usage: stall-rehearsal.sh <running VM> <scratch order ID> [minutes]}
minutes=${3:-10}
root=${LAUNCHER_TEST_ROOT:-}
label=system/swiss.dfx.agent-launcher
home=$root/var/db/dfx-agent-launcher
log=$home/launcher.log
limactl=$(sed -n 's/.*"limactl":"\([^"]*\)".*/\1/p' "$root/Library/Application Support/DFXAgentLauncher/config.json")
failures=0
frozen=0

[ "$(id -u)" = 0 ] || { echo "stall-rehearsal: run from a root shell" >&2; exit 2; }
case $order in *[!0-9a-f-]* | "") echo "stall-rehearsal: the scratch order ID is no order ID" >&2; exit 2 ;; esac
# a configuration without an executable limactl would make the measurement below a false "looks up its user"
[ -n "$limactl" ] && [ -x "$limactl" ] || { echo "stall-rehearsal: the configuration names no executable limactl" >&2; exit 2; }

say() { echo "stall-rehearsal $(date -u +%H:%M:%S) $*"; }
fail() { say "FAIL $*"; failures=$((failures + 1)); }
# now is the time of the launcher's records to the second; a record at or after it is lexically not smaller
now() { date -u +%Y-%m-%dT%H:%M:%S; }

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

# fresh SINCE PATTERN: how many records of the log match PATTERN with a time (`at`, or `taken_at` of a snapshot) at or
# after SINCE; the log is a ring of fixed size with a binary header, so it is read as text with -a
fresh() {
	grep -a -- "$2" "$log" 2>/dev/null | awk -v since="$1" '{
		line = $0
		if (match(line, /"(taken_)?at":"[^"]*"/) == 0) next
		stamp = substr(line, RSTART, RLENGTH)
		sub(/^"(taken_)?at":"/, "", stamp)
		sub(/"$/, "", stamp)
		if (stamp >= since) count++
	} END { print count + 0 }'
}
# the launcher's process ID from launchd (`pid = <n>` of `launchctl print`), never by its account: `pgrep -U` resolves
# the user and hangs while opendirectoryd is frozen; the call is bounded by its argument, 20 s without one
launcher_pid() {
	bounded "${1:-20}" launchctl print "$label" | sed -n 's/^[[:space:]]*pid = \([1-9][0-9]*\)$/\1/p' | head -n 1
}
# reports_of PID SINCE: how many reports the launcher of process ID PID wrote after its own `start` record (written at
# or after SINCE, with that `pid`); a report of the process before it, also one of the same second, never counts
reports_of() {
	grep -a -E -- '"event":"(start|reported)"' "$log" 2>/dev/null | awk -v pid="$1" -v since="$2" '{
		line = $0
		if (match(line, /"at":"[^"]*"/) == 0) next
		stamp = substr(line, RSTART + 6, RLENGTH - 7)
		if (index(line, "\"event\":\"start\"") && index(line, "\"pid\":" pid ",") && stamp >= since) {
			began = stamp
			next
		}
		if (began != "" && index(line, "\"event\":\"reported\"") && stamp >= began) count++
	} END { print count + 0 }'
}
# the host agent's process ID of ha.pid, only a positive number: `kill -0 0` would test the script's own group
agent_pid() { sed -n '1{/^[1-9][0-9]*$/p;}' "$home/lima/$vm/ha.pid" 2>/dev/null; }
host_agent_alive() { [ "$(agent_pid)" = "$agent" ] && kill -0 "$agent" 2>/dev/null; }

# restarted OLD SINCE NAME BEGAN: a new launcher after the restart NAME that began at the epoch second BEGAN - another
# process ID than OLD, its own `start` record since SINCE and a report after it - observed within 30 s of BEGAN; the
# whole observation is bounded by that deadline, each call of launchctl by the time left of it
restarted() {
	old=$1
	since=$2
	# not `limit`: bounded sets that name
	due=$(($4 + 30))
	while :; do
		left=$((due - $(date +%s)))
		[ "$left" -gt 0 ] || break
		[ "$left" -le 20 ] || left=20
		new=$(launcher_pid "$left")
		if [ -n "$new" ] && [ "$new" != "$old" ] && [ "$(reports_of "$new" "$since")" -gt 0 ] &&
			[ "$(date +%s)" -le "$due" ]; then
			say "the launcher runs again as $new and reported"
			return 0
		fi
		sleep 1
	done
	fail "$3: no new launcher with a new report within 30 s"
	return 1
}

# resume: SIGCONT to opendirectoryd, then the check that none stays stopped and a lookup answers; false when not
resume() {
	[ "$frozen" = 1 ] || return 0
	frozen=0
	ok=1
	bounded 20 pkill -CONT -x opendirectoryd || ok=0
	for daemon in $(bounded 20 pgrep -x opendirectoryd); do
		case $(bounded 20 ps -o stat= -p "$daemon") in T*) ok=0 ;; esac
	done
	[ "$(bounded 20 id -u root)" = 0 ] || ok=0
	if [ "$ok" = 1 ]; then
		say "opendirectoryd resumed, lookups answer again"
		return 0
	fi
	say "FAIL opendirectoryd was not resumed or lookups do not answer: run 'killall -CONT opendirectoryd' by hand now"
	return 1
}
interrupted() {
	trap - EXIT INT TERM
	resume
	say "interrupted: the rehearsal ended without a result"
	exit 130
}
trap 'resume || exit 1' EXIT
trap interrupted INT TERM

agent=$(agent_pid)
[ -n "$agent" ] && kill -0 "$agent" 2>/dev/null || { echo "stall-rehearsal: $vm runs no host agent" >&2; exit 2; }
first=$(launcher_pid)
[ -n "$first" ] || { echo "stall-rehearsal: the launcher does not run" >&2; exit 2; }

say "freezing opendirectoryd for $minutes minutes; queue the scratch order $order on the hub now"
start=$(now)
frozen=1
bounded 20 pkill -STOP -x opendirectoryd
stopped=$?
# only pkill's 1 (no process matched) proves that nothing was stopped; after any other failure, the bound included,
# the signal may have been sent, so the resume stays armed and runs when the script ends
case $stopped in
0) ;;
1)
	frozen=0
	echo "stall-rehearsal: opendirectoryd not found" >&2
	exit 2
	;;
*)
	echo "stall-rehearsal: pkill -STOP ended with $stopped; opendirectoryd may be stopped and is resumed now" >&2
	exit 2
	;;
esac

# the measurement of ADR-2020 section 6, last paragraph: does the pinned limactl look up its user?
looks_up=0
bounded 20 env -i HOME="$home" LIMA_HOME=/tmp/stall-rehearsal-lima "$limactl" --version > /dev/null 2>&1
version=$?
# only the bound (124) measures a lookup; an answer with an error is no measurement, and the rehearsal fails on it
case $version in
0) say "measured: limactl --version answered while opendirectoryd was frozen" ;;
124)
	looks_up=1
	say "measured: limactl --version did not answer within 20 s while opendirectoryd was frozen (it looks up its user)"
	;;
*) fail "limactl --version ended with $version while opendirectoryd was frozen: no measurement" ;;
esac

say "restart by launchd (kickstart -k)"
since=$(now)
began=$(date +%s)
bounded 20 launchctl kickstart -k "$label" || fail "kickstart did not return within 20 s"
restarted "$first" "$since" "kickstart" "$began"
host_agent_alive || fail "the host agent of $vm ended with the restart"

say "kill -9 of the launcher: KeepAlive starts it again"
second=$(launcher_pid)
since=$(now)
began=$(date +%s)
if [ -n "$second" ]; then
	kill -9 "$second"
	restarted "$second" "$since" "kill -9" "$began"
else
	fail "the launcher does not run before the kill"
fi
host_agent_alive || fail "the host agent of $vm ended with the kill"

end=$(( $(date +%s) + minutes * 60 ))
while [ "$(date +%s)" -lt "$end" ]; do
	since=$(now)
	sleep 30
	[ "$(fresh "$since" '"event":"reported"')" -gt 0 ] || fail "no report within 30 s"
	host_agent_alive || fail "the host agent of $vm ended"
done

# the scratch order ended during the freeze; by its deadline when limactl looks up its user
ended="\"event\":\"order_ended\".*\"order_id\":\"$order\""
if [ "$(fresh "$start" "$ended")" -eq 0 ]; then
	fail "no result of the scratch order $order in the log since the freeze"
elif [ "$looks_up" = 1 ]; then
	deadline="\"event\":\"order_ended\",\"fault\":\"deadline\",\"order_id\":\"$order\""
	[ "$(fresh "$start" "$deadline")" -gt 0 ] || fail "the scratch order $order did not end by its deadline"
	[ "$(fresh "$start" '"event":"evidence",')" -gt 0 ] || fail "no evidence snapshot since the freeze"
fi
last=$(bounded 20 launchctl print "$label" | sed -n 's/.*last exit code = \([0-9]*\).*/\1/p' | head -n 1)
[ "$last" = 78 ] && fail "xpcproxy ended the launcher with exit 78"
host_agent_alive || fail "the host agent of $vm does not live to the end"

resume || failures=$((failures + 1))
if [ "$failures" = 0 ]; then
	say "PASS"
	exit 0
fi
say "$failures failures"
exit 1
