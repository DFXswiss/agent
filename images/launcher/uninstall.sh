#!/bin/sh
# The way back of install.sh (ADR-2020, package ML-08), run as root.
#
#   uninstall.sh          ends the launcher and removes its program, its LaunchDaemon, its settings and pinned roots;
#                         its account `_agentlauncher` (UID 470) and its home stay, because the VMs, their host agents
#                         and the images in the home belong to that account: no file and no process is left to an
#                         orphaned UID. Running VMs keep running (their host agents do not belong to the launcher, L7).
#   uninstall.sh --vms    also ends every process of the account (the VMs' host agents), removes the home with the
#                         instance directories, the images and the log, and then the account and its group. It refuses
#                         when UID 470 is not the account `_agentlauncher` (then it ends nothing), when the processes
#                         cannot be ended or listed or one is still alive afterwards, and when the search for files of
#                         the UID fails or finds one; the account stays then. A failed deletion of the account or its
#                         group ends the script with the error of dscl.
#
# LAUNCHER_TEST_ROOT (tests only, tests/platform/launcher/test_script_scenarios.py) puts every removed path below a
# scratch directory.
set -eu
[ "$(id -u)" = 0 ] || { echo "uninstall.sh: run as root" >&2; exit 2; }
uid=470
name=_agentlauncher
root=${LAUNCHER_TEST_ROOT:-}
home=$root/var/db/dfx-agent-launcher
plist=$root/Library/LaunchDaemons/swiss.dfx.agent-launcher.plist

refuse() {
	echo "uninstall.sh: $*; the account stays" >&2
	exit 1
}

launchctl bootout system "$plist" 2>/dev/null || true
rm -f "$plist"
rm -rf "$root/opt/dfx-agent-launcher" "$root/Library/Application Support/DFXAgentLauncher"
if [ "${1:-}" != --vms ]; then
	echo "uninstall.sh: removed the program; the account $name and $home stay with the VMs (uninstall.sh --vms removes them)"
	exit 0
fi

# UID 470 must be this installation's account before anything of it is ended: another account's processes are never
# killed
accounts=$(dscl . -list /Users UniqueID) || refuse "the accounts of the directory cannot be read"
holder=$(printf '%s\n' "$accounts" | awk -v id="$uid" '$NF == id { print $1 }')
[ "$holder" = "$name" ] || refuse "UID $uid is not the account $name (it is held by: $(echo ${holder:-nobody}))"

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
dscl . -delete "/Groups/$name"
echo "uninstall.sh: removed the program, the VMs, the home and the account"
