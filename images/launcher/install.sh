#!/bin/sh
# The installation of the launcher on the macOS of a runner device (ADR-2020 sections 1, 5 and 6, L6; package ML-08
# runs it, this change runs it nowhere). Run as root, once per device, with a release directory that holds the
# release's agent-launcher, swiss.dfx.agent-launcher.plist, hub-roots.pem and launcher-release.json with its signature, checked before
# this script runs (docs/platform/runbooks/launcher.md section 5).
#
#   install.sh <release dir> <hub origin> <limactl path> <max VMs> <network: user|vznat>
#
# It creates exactly one account, `_agentlauncher`, with the fixed numeric IDs of launcher/internal/config/config.go
# (UID and GID), and nothing else: no sudo rule, no wrapper, no slot account. The directory service is asked here, at
# the installation, never at run time. The way back is uninstall.sh.
set -eu

release=$1 hub=$2 limactl=$3 max_vms=$4 network=$5
uid=470
gid=470
name=_agentlauncher
home=/var/db/dfx-agent-launcher
prefix=/opt/dfx-agent-launcher
settings="/Library/Application Support/DFXAgentLauncher"
plist=/Library/LaunchDaemons/swiss.dfx.agent-launcher.plist

[ "$(id -u)" = 0 ] || { echo "install.sh: run as root" >&2; exit 2; }
case "$network" in user | vznat) ;; *) echo "install.sh: network is user or vznat" >&2; exit 2 ;; esac

# the IDs must be free or already the launcher's
taken_uid=$(dscl . -search /Users UniqueID "$uid" | awk 'NR==1 {print $1}')
taken_gid=$(dscl . -search /Groups PrimaryGroupID "$gid" | awk 'NR==1 {print $1}')
if [ -n "$taken_uid" ] && [ "$taken_uid" != "$name" ]; then echo "install.sh: UID $uid is taken" >&2; exit 3; fi
if [ -n "$taken_gid" ] && [ "$taken_gid" != "$name" ]; then echo "install.sh: GID $gid is taken" >&2; exit 3; fi

# the one account and its group
if [ -z "$taken_gid" ]; then
	dscl . -create "/Groups/$name"
	dscl . -create "/Groups/$name" PrimaryGroupID "$gid"
	dscl . -create "/Groups/$name" RealName "DFX agent launcher"
fi
if [ -z "$taken_uid" ]; then
	dscl . -create "/Users/$name"
	dscl . -create "/Users/$name" UniqueID "$uid"
	dscl . -create "/Users/$name" PrimaryGroupID "$gid"
	dscl . -create "/Users/$name" UserShell /usr/bin/false
	dscl . -create "/Users/$name" NFSHomeDirectory "$home"
	dscl . -create "/Users/$name" RealName "DFX agent launcher"
	dscl . -create "/Users/$name" IsHidden 1
fi

# the program (root-owned) and the launcher's own home (its account's, 0700)
install -d -o root -g wheel -m 0755 "$prefix/bin" "$settings"
install -o root -g wheel -m 0755 "$release/agent-launcher" "$prefix/bin/agent-launcher"
# the pinned roots of the hub's certificate chain (signed in launcher-release.json): with ca_file Go verifies the hub
# itself and no system service (Security.framework, trustd) takes part in a request (L4)
install -o root -g wheel -m 0644 "$release/hub-roots.pem" "$settings/hub-roots.pem"
install -d -o "$uid" -g "$gid" -m 0700 "$home" "$home/identity" "$home/identity/keys" "$home/lima" "$home/images" "$home/run"
cat > "$settings/config.json.new" <<EOF
{"schema":"launcher-config/v1","hub_url":"$hub","home":"$home","limactl":"$limactl","max_vms":$max_vms,"network":"$network","ca_file":"$settings/hub-roots.pem"}
EOF
chown root:wheel "$settings/config.json.new"
chmod 0644 "$settings/config.json.new"
mv "$settings/config.json.new" "$settings/config.json"

# the LaunchDaemon: no UserName, so launchd resolves no account (L1)
install -o root -g wheel -m 0644 "$release/swiss.dfx.agent-launcher.plist" "$plist"
launchctl bootout system "$plist" 2>/dev/null || true
launchctl bootstrap system "$plist"
echo "install.sh: installed; the identity files go to $home/identity (device.json, keys/device.key, 0600, UID $uid)"
