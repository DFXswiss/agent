#!/bin/sh
# The way back of install.sh (ADR-2020, package ML-08): ends the launcher and removes its program, its LaunchDaemon,
# its settings and its account. Running VMs keep running (their host agents do not belong to the launcher, L7); with
# --vms they and the launcher's home (instance directories, images, log) are removed as well.
set -eu
[ "$(id -u)" = 0 ] || { echo "uninstall.sh: run as root" >&2; exit 2; }
plist=/Library/LaunchDaemons/swiss.dfx.agent-launcher.plist
launchctl bootout system "$plist" 2>/dev/null || true
rm -f "$plist"
rm -rf /opt/dfx-agent-launcher "/Library/Application Support/DFXAgentLauncher"
if [ "${1:-}" = --vms ]; then
	pkill -u 470 limactl 2>/dev/null || true
	rm -rf /var/db/dfx-agent-launcher
fi
dscl . -delete /Users/_agentlauncher 2>/dev/null || true
dscl . -delete /Groups/_agentlauncher 2>/dev/null || true
echo "uninstall.sh: removed"
