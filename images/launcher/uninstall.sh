#!/bin/sh
# The way back of install.sh (ADR-2020, package ML-08), run as root.
#
#   uninstall.sh          ends the launcher and removes its program, its LaunchDaemon, its settings and pinned roots;
#                         its account `_agentlauncher` (UID 470) and its home stay, because the VMs, their host agents
#                         and the images in the home belong to that account: no file and no process is left to an
#                         orphaned UID. Running VMs keep running (their host agents do not belong to the launcher, L7).
#   uninstall.sh --vms    also ends every process of the account (the VMs' host agents), removes the home with the
#                         instance directories, the images and the log, and then the account and its group. It refuses
#                         when a process of the account is still alive afterwards or a file of the UID is left.
set -eu
[ "$(id -u)" = 0 ] || { echo "uninstall.sh: run as root" >&2; exit 2; }
uid=470
name=_agentlauncher
home=/var/db/dfx-agent-launcher
plist=/Library/LaunchDaemons/swiss.dfx.agent-launcher.plist

launchctl bootout system "$plist" 2>/dev/null || true
rm -f "$plist"
rm -rf /opt/dfx-agent-launcher "/Library/Application Support/DFXAgentLauncher"
if [ "${1:-}" != --vms ]; then
	echo "uninstall.sh: removed the program; the account $name and $home stay with the VMs (uninstall.sh --vms removes them)"
	exit 0
fi

# the account's processes by its numeric ID: the host agents end, and with them their VMs
pkill -KILL -U "$uid" 2>/dev/null || true
sleep 2
if pgrep -U "$uid" > /dev/null 2>&1; then
	echo "uninstall.sh: processes of UID $uid are still alive; the account stays" >&2
	exit 1
fi
rm -rf "$home"
# `/` alone never reaches the Data volume of current macOS (a firmlink to another device, which -xdev does not cross),
# where the files of an account lie: both are searched
left=$(find / /System/Volumes/Data -xdev -user "$uid" -print -quit 2>/dev/null || true)
if [ -n "$left" ]; then
	echo "uninstall.sh: files of UID $uid are left (first: $left); the account stays" >&2
	exit 1
fi
dscl . -delete "/Users/$name" 2>/dev/null || true
dscl . -delete "/Groups/$name" 2>/dev/null || true
echo "uninstall.sh: removed the program, the VMs, the home and the account"
