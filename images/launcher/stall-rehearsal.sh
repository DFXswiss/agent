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
# resume that fails is a failure the script names with what to do by hand, and it is tried once more as the script
# ends. An INT or TERM during a resume is ignored, so the resume runs to its check. At the end of the observation,
# before the resume, opendirectoryd must still be stopped. The freeze lasts at least one minute; 0 only for the tests. During the freeze the script names no
# account and no user by name or number to any program (no `pgrep -U`, `ps -u`, `id <name>`, `sudo`): the launcher's
# process ID comes from `launchctl print`, and every program that asks a system service (`launchctl`, `pgrep`, `pkill`,
# limactl) runs under `bounded`, so the script cannot hang either. The rest are shell built-ins and file reads (`kill`,
# `sleep`, `grep`, `sed`, `awk`, `cat`, `date`), which ask no directory service.
#
# It passes only on evidence written during the rehearsal: a host agent with a positive process ID that lives to the
# end; after each of the two restarts (launchd's kickstart, then kill -9 and KeepAlive) a launcher with a new process ID
# whose own `start` record (with that process ID) and a report after it are observed within 30 s of the restart, the
# whole observation bounded by that deadline; no 30 s without a report over the whole freeze, the measurement and the
# restarts included; the scratch order begun as a stop or delete of a scratch VM that existed at the freeze (a stop: one
# that ran) and, when the pinned limactl answers, ended `done` with that VM stopped or gone, or, when it looks up its
# user, ended by its `deadline` with an evidence snapshot of a deadline; the host agent and the driver alive under the
# same process IDs after each restart, during the freeze and at its end; and launchd's state of the launcher read at the
# end with an exit code other than 78 or the signal of the rehearsal's own kill -9. A missing record or a failed
# inspection (one that ends with an error, whatever it printed) fails. A `pkill -STOP` that fails in any other way
# than finding no opendirectoryd keeps the resume armed, since the signal may have been sent.
#
# Before the freeze it checks what the launcher's group end after a finished limactl call (lima/run.go of launcher/)
# assumes from Lima's source and no device has shown yet: after `limactl start` returned through the launcher, the
# VM's host agent (ha.pid of Lima's instance directory) leads a process group of its own, and its driver (vz.pid, in the
# host agent under vz, or qemu.pid) lives in that group or its own, so neither is in the call's group. Each is reported;
# one that is not fails the rehearsal, and then no device is activated (runbooks/launcher.md section 5).
#
# LAUNCHER_TEST_ROOT (tests only, tests/platform/launcher/test_script_scenarios.py) puts the launcher's files below a
# scratch directory.
set -u

vm=${1:?usage: stall-rehearsal.sh <running VM> <scratch order ID> [minutes]}
order=${2:?usage: stall-rehearsal.sh <running VM> <scratch order ID> [minutes]}
minutes=${3:-10}
root=${LAUNCHER_TEST_ROOT:-}
# the freeze lasts whole minutes; only the test harness's own switch (LAUNCHER_TEST_ROOT) runs it with 0, so a
# rehearsal on a device always observes a freeze
case $minutes in "" | *[!0-9]*) echo "stall-rehearsal: the minutes are no whole number" >&2; exit 2 ;; esac
[ "$minutes" -gt 0 ] || [ -n "$root" ] || { echo "stall-rehearsal: a freeze of 0 minutes is no rehearsal" >&2; exit 2; }
# USR1 ends a watcher of `bounded` before its bound. A signal ignored on entry stays ignored in a non-interactive shell
# and in every watcher, which can neither trap nor reset it: each bound would hold its full time and a late kill -9 could
# hit a process ID that is free again. So the script sends USR1 to itself before any step; its trap runs before the next
# command unless USR1 is ignored
usr1=0
trap 'usr1=1' USR1
kill -USR1 $$
trap - USR1
if [ "$usr1" != 1 ]; then
	echo "stall-rehearsal: USR1 is ignored, so no bound of a call could end early;" \
		"start it from a shell that does not ignore USR1" >&2
	exit 2
fi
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

# bounded SECONDS COMMAND...: the command, killed after SECONDS; its own exit, and 124 with timed_out=1 only when this
# watcher killed it at the bound (the watcher's kill -9 succeeded and the command ended by that signal). A command's own
# 124, or its end by another signal, is its own exit with timed_out=0: no bound, so no measurement of a lookup
bounded() {
	limit=$1
	shift
	timed_out=0
	"$@" &
	pid=$!
	# the watcher writes nowhere, so a command substitution around `bounded` ends with the command, not the watcher;
	# it ends with 0 only after its kill -9 reached the command. Once its bound passed it ignores USR1, so the end below
	# can no longer turn a kill it sent into no bound: a watcher that has fired still ends with 0, however late it runs
	( sleep "$limit"; trap '' USR1; kill -9 "$pid" ) > /dev/null 2>&1 &
	watcher=$!
	wait "$pid"
	status=$?
	# USR1 ends a watcher that is still waiting for its bound, which would then kill an ID that is free again; not INT or
	# TERM, which the resume ignores and the watcher would inherit
	kill -USR1 "$watcher" 2>/dev/null
	wait "$watcher"
	fired=$?
	if [ "$fired" = 0 ] && [ "$status" = 137 ]; then
		timed_out=1
		return 124
	fi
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
# the user and hangs while opendirectoryd is frozen; the call is bounded by its argument, 20 s without one. Empty when
# launchctl print fails or runs into its bound, whatever it printed, or names no positive process ID
launcher_pid() {
	printed=$(bounded "${1:-20}" launchctl print "$label") || return 0
	printf '%s\n' "$printed" | sed -n 's/^[[:space:]]*pid = \([1-9][0-9]*\)$/\1/p' | head -n 1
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
# report_gap SINCE UNTIL: the longest time in whole seconds (rounded up) without a report between SINCE and UNTIL,
# counted from SINCE to the first report, between two reports and from the last report to UNTIL
report_gap() {
	grep -a -- '"event":"reported"' "$log" 2>/dev/null | sed -n 's/.*"at":"\([^"]*\)".*/\1/p' |
		awk -v since="$1" -v until="$2" '$0 >= since && $0 <= until' | sort | awk -v since="$1" -v until="$2" '
		# milliseconds since a fixed day of a time of the log (YYYY-MM-DDTHH:MM:SS, .mmmZ optional)
		function ms(t,   y, m, back, days) {
			y = substr(t, 1, 4) + 0
			m = substr(t, 6, 2) + 0
			back = (m <= 2)
			y -= back
			m += 12 * back - 3
			days = 365 * y + int(y / 4) - int(y / 100) + int(y / 400) + int((153 * m + 2) / 5) + substr(t, 9, 2)
			return ((days * 24 + substr(t, 12, 2)) * 60 + substr(t, 15, 2)) * 60000 + substr(t, 18, 2) * 1000 + substr(t, 21, 3)
		}
		BEGIN { last = ms(since); gap = 0 }
		{
			at = ms($0)
			if (at - last > gap) gap = at - last
			last = at
		}
		END {
			if (ms(until) - last > gap) gap = ms(until) - last
			print int((gap + 999) / 1000)
		}'
}
# the host agent's process ID of ha.pid of a VM (this rehearsal's by default), only a positive number: `kill -0 0`
# would test the script's own group
agent_pid() { sed -n '1{/^[1-9][0-9]*$/p;}' "$home/lima/${1:-$vm}/ha.pid" 2>/dev/null; }
host_agent_alive() { [ "$(agent_pid)" = "$agent" ] && kill -0 "$agent" 2>/dev/null; }
# the driver's process ID of the rehearsal's VM, as Lima documents its instance directory: vz.pid, which under vz names
# the host agent's own process, or qemu.pid, a process of its own; only a positive number. Empty for a contradictory or
# stale pair: both files, vz.pid naming another process than ha.pid, or qemu.pid naming the host agent
driver_pid() {
	files=$home/lima/$vm
	if [ -e "$files/vz.pid" ] && [ -e "$files/qemu.pid" ]; then
		return 0
	fi
	vz=$(sed -n '1{/^[1-9][0-9]*$/p;}' "$files/vz.pid" 2>/dev/null)
	qemu=$(sed -n '1{/^[1-9][0-9]*$/p;}' "$files/qemu.pid" 2>/dev/null)
	ha=$(agent_pid)
	if [ -n "$vz" ] && [ "$vz" = "$ha" ]; then
		echo "$vz"
	elif [ -n "$qemu" ] && [ -n "$ha" ] && [ "$qemu" != "$ha" ]; then
		echo "$qemu"
	fi
}
# the driver read before the freeze still lives under the same process ID (none to check when none was found)
driver_alive() { [ -z "$driver" ] || { [ "$(driver_pid)" = "$driver" ] && kill -0 "$driver" 2>/dev/null; }; }
# group_of PID: the process group ID of PID; empty when ps fails or runs into its bound, whatever it printed, or
# answers no positive number
group_of() {
	listed=$(bounded 20 ps -o pgid= -p "$1") || return 0
	printf '%s\n' "$listed" | tr -d ' ' | sed -n '/^[1-9][0-9]*$/p' | head -n 1
}
# scratch_begun: `<kind> <target>` of the scratch order's `order_begun` record written since the freeze, empty without
scratch_begun() {
	grep -a -- "\"event\":\"order_begun\".*\"order_id\":\"$order\"" "$log" 2>/dev/null | awk -v since="$start" '{
		if (match($0, /"at":"[^"]*"/) == 0 || substr($0, RSTART + 6, RLENGTH - 7) < since) next
		kind = $0
		sub(/.*"kind":"/, "", kind)
		sub(/".*/, "", kind)
		target = $0
		sub(/.*"target":"/, "", target)
		sub(/".*/, "", target)
		found = kind " " target
	} END { print found }'
}
# scratch_ran: the positive evidence that the scratch order made a limactl call: the launcher began a stop or delete of
# a scratch VM that existed at the freeze (a stop only of a VM that ran then), whichever way it ended; without a lookup
# the order ended `done` and the VM is gone or stopped, with a lookup it ended by its deadline and an evidence snapshot
# of a deadline (trigger `deadline`) was taken
scratch_ran() {
	begun=$(scratch_begun)
	kind=${begun%% *}
	target=${begun#* }
	case " $scratch_vms " in *" $target "*) ;; *) target= ;; esac
	if [ -z "$begun" ] || [ -z "$target" ]; then
		fail "no stop or delete of a scratch VM that existed at the freeze began for the order $order"
		return
	fi
	case $kind in
	delete) ;;
	stop)
		case " $running_vms " in
		*" $target "*) ;;
		*)
			fail "the scratch VM $target did not run at the freeze: its stop proves no limactl call"
			return
			;;
		esac
		;;
	*)
		fail "the scratch order $order is no stop or delete"
		return
		;;
	esac
	if [ "$looks_up" = 1 ]; then
		deadline="\"event\":\"order_ended\",\"fault\":\"deadline\",\"order_id\":\"$order\""
		[ "$(fresh "$start" "$deadline")" -gt 0 ] || fail "the scratch order $order did not end by its deadline"
		[ "$(fresh "$start" '"event":"evidence",.*"trigger":"deadline"')" -gt 0 ] ||
			fail "no evidence snapshot of a deadline since the freeze"
		return
	fi
	ended_done="\"event\":\"order_ended\",\"order_id\":\"$order\",\"outcome\":\"done\""
	if [ "$(fresh "$start" "$ended_done")" -eq 0 ]; then
		fail "the scratch order $order did not end done"
		return
	fi
	case $kind in
	delete) [ ! -e "$home/lima/$target" ] || fail "the scratch VM $target was not deleted" ;;
	stop)
		left_pid=$(agent_pid "$target")
		[ -z "$left_pid" ] || ! kill -0 "$left_pid" 2>/dev/null || fail "the scratch VM $target still runs"
		;;
	esac
}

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

# still_frozen: every opendirectoryd is still stopped at the end of the observation (ps state T), so the whole
# observation ran during the freeze; an inspection that fails or lists none proves nothing and is false
still_frozen() {
	daemons=$(bounded 20 pgrep -x opendirectoryd) || return 1
	[ -n "$daemons" ] || return 1
	for daemon in $daemons; do
		case $daemon in 0* | *[!0-9]*) return 1 ;; esac
		daemon_state=$(bounded 20 ps -o stat= -p "$daemon") || return 1
		case $daemon_state in T*) ;; *) return 1 ;; esac
	done
}

# resume: SIGCONT to opendirectoryd, then the check that none stays stopped and a lookup answers; false when not. The
# obligation (frozen) stays armed until both are done: a resume that failed is tried again when the script ends (the
# EXIT trap). An INT or TERM during it is ignored from its first step on, so no second resume runs inside it and the
# script cannot end between the SIGCONT and its check; the script ends right after every resume.
resume() {
	trap '' INT TERM
	[ "$frozen" = 1 ] || return 0
	ok=1
	bounded 20 pkill -CONT -x opendirectoryd || ok=0
	# every inspection must succeed: a pgrep or ps that fails or answers nothing proves nothing about a stopped daemon
	# (pgrep's 1 is none running and lists none, which launchd then starts again; the lookup below shows it answers);
	# a 0 must list process IDs, and only positive numbers
	daemons=$(bounded 20 pgrep -x opendirectoryd)
	listed=$?
	case $listed in
	0) [ -n "$daemons" ] || ok=0 ;;
	1) [ -z "$daemons" ] || ok=0 ;;
	*) ok=0 ;;
	esac
	for daemon in $daemons; do
		case $daemon in 0* | *[!0-9]*) ok=0; continue ;; esac
		daemon_state=$(bounded 20 ps -o stat= -p "$daemon") || ok=0
		case $daemon_state in "" | T*) ok=0 ;; esac
	done
	# the lookup counts only when id ends with 0 and names root's ID
	root_id=$(bounded 20 id -u root) || ok=0
	[ "$root_id" = 0 ] || ok=0
	if [ "$ok" = 1 ]; then
		frozen=0
		say "opendirectoryd resumed, lookups answer again"
		return 0
	fi
	say "FAIL opendirectoryd was not resumed or lookups do not answer: it may still be stopped (logins and every account lookup stall)"
	say "FAIL in this root shell, run 'killall -CONT opendirectoryd' by hand now"
	return 1
}
# an interrupt resumes at once; the EXIT trap stays armed, so a resume that failed here is tried again as the script ends
interrupted() {
	resume
	say "interrupted: the rehearsal ended without a result"
	exit 130
}
trap 'resume || exit 1' EXIT
trap interrupted INT TERM

agent=$(agent_pid)
[ -n "$agent" ] && kill -0 "$agent" 2>/dev/null || { echo "stall-rehearsal: $vm runs no host agent" >&2; exit 2; }
# the process group of the host agent and of the driver after the launcher's start returned: a group whose leader
# lives (its own or the host agent's) is no group of a finished call, whose leader, limactl, ended
agent_group=$(group_of "$agent")
if [ "$agent_group" = "$agent" ]; then
	say "the host agent $agent of $vm leads its own process group"
else
	fail "the host agent $agent of $vm is in the process group ${agent_group:-unknown}, not its own"
fi
driver=$(driver_pid)
if [ -z "$driver" ]; then
	fail "$vm has no living driver: vz.pid must name the host agent, qemu.pid another process, and not both"
elif ! kill -0 "$driver" 2>/dev/null; then
	fail "$vm has no living driver: the driver $driver of its instance directory does not live"
	driver=
else
	driver_group=$(group_of "$driver")
	case $driver_group in
	"$agent" | "$driver") say "the driver $driver of $vm lives in the process group $driver_group" ;;
	*) fail "the driver $driver of $vm is in the process group ${driver_group:-unknown}, not its own nor the agent's" ;;
	esac
fi
first=$(launcher_pid)
[ -n "$first" ] || {
	echo "stall-rehearsal: the launcher does not run (launchctl print failed or named no process ID)" >&2
	exit 2
}
# the scratch VMs before the freeze (every instance but the rehearsal's) and those of them whose host agent lives: the
# scratch order must stop or delete one of them, so its result shows that a limactl call ran
scratch_vms=
running_vms=
for dir in "$home"/lima/vm-*; do
	[ -d "$dir" ] || continue
	name=${dir##*/}
	[ "$name" != "$vm" ] || continue
	scratch_vms="$scratch_vms $name"
	scratch_agent=$(agent_pid "$name")
	[ -z "$scratch_agent" ] || ! kill -0 "$scratch_agent" 2>/dev/null || running_vms="$running_vms $name"
done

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
# only the bound of bounded's own watcher (timed_out) measures a lookup; an answer with an error, also limactl's own
# 124, and an end by another signal are no measurement, and the rehearsal fails on them
if [ "$timed_out" = 1 ]; then
	looks_up=1
	say "measured: limactl --version did not answer within 20 s while opendirectoryd was frozen (it looks up its user)"
elif [ "$version" = 0 ]; then
	say "measured: limactl --version answered while opendirectoryd was frozen"
else
	fail "limactl --version ended with $version while opendirectoryd was frozen: no measurement"
fi

say "restart by launchd (kickstart -k)"
since=$(now)
began=$(date +%s)
bounded 20 launchctl kickstart -k "$label" || fail "kickstart did not return within 20 s"
restarted "$first" "$since" "kickstart" "$began"
host_agent_alive || fail "the host agent of $vm ended with the restart"
driver_alive || fail "the driver $driver of $vm ended with the restart"

say "kill -9 of the launcher: KeepAlive starts it again"
second=$(launcher_pid)
since=$(now)
began=$(date +%s)
if [ -z "$second" ]; then
	fail "the launcher does not run before the kill"
elif ! kill -9 "$second"; then
	fail "the kill -9 of the launcher $second failed"
else
	restarted "$second" "$since" "kill -9" "$began"
fi
host_agent_alive || fail "the host agent of $vm ended with the kill"
driver_alive || fail "the driver $driver of $vm ended with the kill"

end=$(( $(date +%s) + minutes * 60 ))
while [ "$(date +%s)" -lt "$end" ]; do
	sleep 30
	host_agent_alive || fail "the host agent of $vm ended"
	driver_alive || fail "the driver $driver of $vm ended"
done
# a report within every 30 s of the whole freeze, the measurement and both restarts included
finish=$(now)
gap=$(report_gap "$start" "$finish")
[ "$gap" -le 30 ] || fail "the longest time without a report during the freeze was $gap s, more than 30 s"

# the scratch order ended during the freeze, and its limactl call ran: by its deadline when limactl looks up its user
ended="\"event\":\"order_ended\".*\"order_id\":\"$order\""
if [ "$(fresh "$start" "$ended")" -eq 0 ]; then
	fail "no result of the scratch order $order in the log since the freeze"
else
	scratch_ran
fi
# launchd's state of the launcher must be read: an inspection that fails proves nothing. Its last end is named either
# by an exit code (never 78, xpcproxy's) or, after the rehearsal's own kill -9, by the signal (`last terminating signal
# = Killed: 9`, strsignal's text; the wording is to be confirmed on a device, runbooks/launcher.md section 7); a state
# that names neither, or another signal, fails
printed=$(bounded 20 launchctl print "$label")
inspected=$?
last=$(printf '%s\n' "$printed" | sed -n 's/.*last exit code = \([0-9][0-9]*\).*/\1/p' | head -n 1)
signalled=$(printf '%s\n' "$printed" | sed -n 's/^[[:space:]]*last terminating signal = \(.*\)$/\1/p' | head -n 1)
if [ "$inspected" != 0 ]; then
	fail "launchd's state of the launcher could not be read (launchctl print ended with $inspected)"
elif [ -n "$last" ]; then
	[ "$last" != 78 ] || fail "xpcproxy ended the launcher with exit 78"
elif [ -n "$signalled" ]; then
	case $signalled in
	"Killed: 9") say "launchd names the rehearsal's kill -9 as the launcher's last end ($signalled)" ;;
	*) fail "launchd names another last end of the launcher than the rehearsal's kill -9: $signalled" ;;
	esac
else
	fail "launchd's state of the launcher could not be read: it names neither a last exit code nor a signal"
fi
host_agent_alive || fail "the host agent of $vm does not live to the end"
driver_alive || fail "the driver $driver of $vm does not live to the end"
# every step above ran during the freeze only when opendirectoryd is still stopped now
still_frozen || fail "opendirectoryd was not stopped at the end of the observation: no step ran during a freeze"

resume || failures=$((failures + 1))
if [ "$failures" = 0 ]; then
	say "PASS"
	exit 0
fi
say "$failures failures"
exit 1
