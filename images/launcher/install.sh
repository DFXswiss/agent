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
#
# It fails closed before it changes anything: another count of arguments than five, an argument the launcher's
# configuration would refuse (a hub origin other than https://host[:port] with a port of 1 to 65535, a limactl path
# that is no clean absolute path of an executable file, a count of VMs outside 1 to 64, another network, a character
# the configuration's JSON would have to escape) or a release without one of its files ends it with exit 2; a missing /Library/LaunchDaemons, a directory that cannot be read or answers no usable
# listing (none holding ID 0), a UID or GID held by another account or group (also as an account's primary group
# without a group record), or an account or group `_agentlauncher` with other IDs refuse the installation (exit 3).
# Every holder of an ID is examined, not only the first. LAUNCHER_TEST_ROOT (tests only,
# tests/platform/launcher/test_script_scenarios.py) puts every written path below a scratch directory; the
# configuration still names the device's paths.
set -eu

uid=470
gid=470
name=_agentlauncher
root=${LAUNCHER_TEST_ROOT:-}
home=/var/db/dfx-agent-launcher
prefix=/opt/dfx-agent-launcher
settings="/Library/Application Support/DFXAgentLauncher"
plist=/Library/LaunchDaemons/swiss.dfx.agent-launcher.plist

# vms_max is MaxVMs of launcher/internal/config/config.go (tests/platform/launcher/test_order_vectors.py ties them)
vms_max=64

refuse() {
	echo "install.sh: $*; nothing was changed" >&2
	exit 3
}
# invalid: an argument the launcher's configuration would refuse (exit 70 at every start of the KeepAlive job)
invalid() {
	echo "install.sh: $*; nothing was changed" >&2
	exit 2
}

[ "$(id -u)" = 0 ] || { echo "install.sh: run as root" >&2; exit 2; }
# exactly the five arguments, before any of them is read
[ "$#" -eq 5 ] ||
	invalid "it takes exactly five arguments, not $#: <release dir> <hub origin> <limactl path> <max VMs> <network>"
release=$1 hub=$2 limactl=$3 max_vms=$4 network=$5
# the whole input against the rules launcher/internal/config/config.go enforces, before the first change; the strings
# go into the configuration's JSON unescaped, so only characters that need no escape pass
case "$network" in user | vznat) ;; *) invalid "network is user or vznat" ;; esac
case "$hub" in *[!A-Za-z0-9.:/-]*) invalid "the hub origin holds a character outside https://host[:port]" ;; esac
printf '%s\n' "$hub" | grep -Eq '^https://[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?(:[0-9]{1,5})?$' ||
	invalid "the hub origin is no https://host[:port] without a path"
# a port is a TCP port, 1 to 65535, written without a leading zero (the hub's host line names it so)
case "$hub" in
https://*:*)
	port=${hub##*:}
	case "$port" in 0* | *[!0-9]*) invalid "the port of the hub origin is a whole number from 1 to 65535" ;; esac
	[ "$port" -le 65535 ] || invalid "the port of the hub origin is a whole number from 1 to 65535"
	;;
esac
case "$limactl" in
/*) ;;
*) invalid "the limactl path is not absolute" ;;
esac
case "$limactl" in
*[!A-Za-z0-9._/+-]* | *//* | */./* | */../* | */. | */.. | */) invalid "the limactl path is no clean path of plain characters" ;;
esac
[ -f "$root$limactl" ] && [ -x "$root$limactl" ] || invalid "the limactl path names no executable file"
case "$max_vms" in "" | 0* | *[!0-9]*) invalid "max VMs is a whole number from 1 to $vms_max" ;; esac
[ "${#max_vms}" -le 2 ] && [ "$max_vms" -le "$vms_max" ] || invalid "max VMs is a whole number from 1 to $vms_max"
for file in agent-launcher swiss.dfx.agent-launcher.plist hub-roots.pem; do
	[ -f "$release/$file" ] || invalid "the release directory holds no $file"
done
# the LaunchDaemons directory belongs to macOS: it is never created here, so its owner and mode stay the system's
[ -d "$root${plist%/*}" ] || refuse "the system directory ${plist%/*} is missing"

# the names that hold an ID, and the IDs that a name holds (one line each)
holders() { printf '%s\n' "$1" | awk -v id="$2" '$NF == id { print $1 }'; }
ids_of() { printf '%s\n' "$1" | awk -v n="$2" '$1 == n { print $NF }'; }

# every account and group of the local directory with its numeric IDs; a directory that cannot be read refuses, and so
# does an answer that names no ID 0 (root's account and primary group, the group wheel): an empty or broken listing
# would let every check below pass without proof
users=$(dscl . -list /Users UniqueID) || refuse "the accounts of the directory cannot be read"
primary=$(dscl . -list /Users PrimaryGroupID) || refuse "the primary groups of the accounts cannot be read"
groups=$(dscl . -list /Groups PrimaryGroupID) || refuse "the groups of the directory cannot be read"
[ -n "$(holders "$users" 0)" ] && [ -n "$(holders "$primary" 0)" ] && [ -n "$(holders "$groups" 0)" ] ||
	refuse "the directory answered no usable list of accounts and groups (none holds ID 0)"

uid_holders=$(holders "$users" "$uid")
gid_holders=$(holders "$groups" "$gid")
# an account whose primary group ID is the GID holds it as well, also without a group record of that ID
primary_holders=$(holders "$primary" "$gid")
user_uid=$(ids_of "$users" "$name")
user_gid=$(ids_of "$primary" "$name")
group_gid=$(ids_of "$groups" "$name")
# the IDs must be free or already the launcher's, and the launcher's account and group must hold exactly its IDs
[ -z "$uid_holders" ] || [ "$uid_holders" = "$name" ] || refuse "UID $uid is taken by $(echo $uid_holders)"
[ -z "$gid_holders" ] || [ "$gid_holders" = "$name" ] || refuse "GID $gid is taken by $(echo $gid_holders)"
[ -z "$primary_holders" ] || [ "$primary_holders" = "$name" ] ||
	refuse "GID $gid is the primary group of $(echo $primary_holders)"
[ -z "$user_uid" ] || [ "$user_uid" = "$uid" ] || refuse "the account $name exists with UID $(echo $user_uid)"
[ -z "$user_uid" ] || [ "$user_gid" = "$gid" ] || refuse "the account $name exists with the group ID $(echo $user_gid)"
[ -z "$group_gid" ] || [ "$group_gid" = "$gid" ] || refuse "the group $name exists with GID $(echo $group_gid)"

# the one account and its group
if [ -z "$group_gid" ]; then
	dscl . -create "/Groups/$name"
	dscl . -create "/Groups/$name" PrimaryGroupID "$gid"
	dscl . -create "/Groups/$name" RealName "DFX agent launcher"
fi
if [ -z "$user_uid" ]; then
	dscl . -create "/Users/$name"
	dscl . -create "/Users/$name" UniqueID "$uid"
	dscl . -create "/Users/$name" PrimaryGroupID "$gid"
	dscl . -create "/Users/$name" UserShell /usr/bin/false
	dscl . -create "/Users/$name" NFSHomeDirectory "$home"
	dscl . -create "/Users/$name" RealName "DFX agent launcher"
	dscl . -create "/Users/$name" IsHidden 1
fi

# the program (root-owned) and the launcher's own home (its account's, 0700)
install -d -o root -g wheel -m 0755 "$root$prefix/bin" "$root$settings"
install -o root -g wheel -m 0755 "$release/agent-launcher" "$root$prefix/bin/agent-launcher"
# the pinned roots of the hub's certificate chain (signed in launcher-release.json): with ca_file Go verifies the hub
# itself and no system service (Security.framework, trustd) takes part in a request (L4)
install -o root -g wheel -m 0644 "$release/hub-roots.pem" "$root$settings/hub-roots.pem"
install -d -o "$uid" -g "$gid" -m 0700 "$root$home" "$root$home/identity" "$root$home/identity/keys" "$root$home/lima" \
	"$root$home/images" "$root$home/run"
cat > "$root$settings/config.json.new" <<EOF
{"schema":"launcher-config/v1","hub_url":"$hub","home":"$home","limactl":"$limactl","max_vms":$max_vms,"network":"$network","ca_file":"$settings/hub-roots.pem"}
EOF
chown root:wheel "$root$settings/config.json.new"
chmod 0644 "$root$settings/config.json.new"
mv "$root$settings/config.json.new" "$root$settings/config.json"

# the LaunchDaemon: no UserName, so launchd resolves no account (L1)
install -o root -g wheel -m 0644 "$release/swiss.dfx.agent-launcher.plist" "$root$plist"
launchctl bootout system "$root$plist" 2>/dev/null || true
launchctl bootstrap system "$root$plist"
echo "install.sh: installed; the identity files go to $home/identity (device.json, keys/device.key, 0600, UID $uid)"
