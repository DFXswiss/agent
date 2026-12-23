#!/bin/sh
# The way back of install.sh (ADR-2020, package ML-08), run as root.
#
#   uninstall.sh          ends the launcher and removes its program, its LaunchDaemon, its settings and pinned roots;
#                         its account `_agentlauncher` (UID 470) and its home stay, because the VMs, their host agents
#                         and the images in the home belong to that account: no file and no process is left to an
#                         orphaned UID. Running VMs keep running (their host agents do not belong to the launcher, L7).
#   uninstall.sh --vms    also ends every process of the account (the VMs' host agents), removes the home with the
#                         instance directories, the images and the log, and then the account and its group. Before it
#                         ends or removes anything at all - the launcher's job and program included - it checks that
#                         UID 470 is the account `_agentlauncher` alone, that this account's primary group is GID 470,
#                         that GID 470 is held by no other group and is no other account's primary group, and that a
#                         group `_agentlauncher`, where there is one, has GID 470; otherwise, or when the directory
#                         cannot be read or a listing names no ID 0 (an empty or broken answer proves nothing), it
#                         refuses and ends and removes nothing. It refuses as well, and the account stays, when the
#                         processes cannot be ended or listed or one is still alive afterwards, and when the search for
#                         files of the UID fails or finds one. A failed deletion of the account or its group ends the
#                         script with the error of dscl.
#
# LAUNCHER_TEST_ROOT (tests only, tests/platform/launcher/test_script_scenarios.py) puts every removed path below a
# scratch directory.
set -eu
[ "$(id -u)" = 0 ] || { echo "uninstall.sh: run as root" >&2; exit 2; }
uid=470
gid=470
name=_agentlauncher
root=${LAUNCHER_TEST_ROOT:-}
home=$root/var/db/dfx-agent-launcher
plist=$root/Library/LaunchDaemons/swiss.dfx.agent-launcher.plist
vms=0
[ "${1:-}" != --vms ] || vms=1

refuse() {
	echo "uninstall.sh: $*; the account stays" >&2
	exit 1
}

# the names that hold an ID, and the IDs that a name holds (one line each)
holders() { printf '%s\n' "$1" | awk -v id="$2" '$NF == id { print $1 }'; }
ids_of() { printf '%s\n' "$1" | awk -v n="$2" '$1 == n { print $NF }'; }
# a listing of the directory that names the ID 0 (root's account and primary group, the group wheel)
usable() { [ -n "$(holders "$1" 0)" ]; }

group_gid=
if [ "$vms" = 1 ]; then
	# UID and GID 470 must be this installation's account and group before anything is ended or removed: another
	# account's processes are never killed, and no group of another installation is deleted
	accounts=$(dscl . -list /Users UniqueID) || refuse "the accounts of the directory cannot be read; nothing was ended"
	primary=$(dscl . -list /Users PrimaryGroupID) ||
		refuse "the primary groups of the accounts cannot be read; nothing was ended"
	groups=$(dscl . -list /Groups PrimaryGroupID) || refuse "the groups of the directory cannot be read; nothing was ended"
	# an answer that names no ID 0 (root's account and primary group, the group wheel) is no usable listing: an empty
	# or broken one would let every check below pass without proof
	usable "$accounts" && usable "$primary" && usable "$groups" ||
		refuse "the directory answered no usable list of accounts and groups (none holds ID 0); nothing was ended"
	holder=$(holders "$accounts" "$uid")
	[ "$holder" = "$name" ] ||
		refuse "UID $uid is not the account $name (it is held by: $(echo ${holder:-nobody})); nothing was ended"
	user_gid=$(ids_of "$primary" "$name")
	[ "$user_gid" = "$gid" ] ||
		refuse "the account $name has the primary group $(echo ${user_gid:-none}), not $gid; nothing was ended"
	primary_holders=$(holders "$primary" "$gid")
	[ "$primary_holders" = "$name" ] ||
		refuse "GID $gid is also the primary group of $(echo $primary_holders); nothing was ended"
	gid_holders=$(holders "$groups" "$gid")
	[ -z "$gid_holders" ] || [ "$gid_holders" = "$name" ] ||
		refuse "GID $gid is held by the group $(echo $gid_holders); nothing was ended"
	group_gid=$(ids_of "$groups" "$name")
	[ -z "$group_gid" ] || [ "$group_gid" = "$gid" ] ||
		refuse "the group $name has GID $(echo $group_gid), not $gid; nothing was ended"
fi

launchctl bootout system "$plist" 2>/dev/null || true
rm -f "$plist"
rm -rf "$root/opt/dfx-agent-launcher" "$root/Library/Application Support/DFXAgentLauncher"
if [ "$vms" = 0 ]; then
	echo "uninstall.sh: removed the program; the account $name and $home stay with the VMs (uninstall.sh --vms removes them)"
	exit 0
fi

# the account's processes by its numeric ID: the host agents end, and with them their VMs (pkill: 1 is none matched)
pkill -KILL -U "$uid" || [ $? -eq 1 ] || refuse "the processes of UID $uid cannot be ended"
sleep 2
alive=0
pgrep -U "$uid" > /dev/null || alive=$?
case $alive in
0) refuse "processes of UID $uid are still alive" ;;
1) ;;
*) refuse "the processes of UID $uid cannot be listed (pgrep ended with $alive)" ;;
esac
rm -rf "$home"
# `/` alone never reaches the Data volume of current macOS (a firmlink to another device, which -xdev does not cross),
# where the files of an account lie: both are searched, and a search that fails proves nothing (its errors stay visible)
if ! left=$(find / /System/Volumes/Data -xdev -user "$uid" -print -quit); then
	refuse "the search for files of UID $uid failed"
fi
[ -z "$left" ] || refuse "files of UID $uid are left (first: $left)"
dscl . -delete "/Users/$name"
# the group goes only when it is this installation's (checked above: GID 470, held by no other group)
[ -z "$group_gid" ] || dscl . -delete "/Groups/$name"
echo "uninstall.sh: removed the program, the VMs, the home and the account"
