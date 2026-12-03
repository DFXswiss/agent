#!/bin/bash
# agent-guest-harden.service (docs/platform/spec/05-runner.md sections 3.1 and 3.2). Runs as root on every boot after
# cloud-init. Lima re-runs cloud-init on every clone, which writes the default user's sudo rule and the Lima
# parameters; this script replaces the first with the image's own rule and consumes the second before the guest
# services start.
#  1. The Lima default user is the only member of `agent-ctl`. Its sudo rule is the image's, not cloud-init's or a
#     group's, chosen at every boot from the parameter AGENT_GUEST_OPERATOR_ROOT the runner hands over (golden.yaml
#     stages it; ADR-465 addendum): exactly `on` writes sudoers-operator-root.in (root: the operator's root, on by
#     default only on platform devices); anything else - `off`, an unknown value, no parameter at all (a runner that
#     does not know the setting) - writes sudoers.in (only restarting the guest services plus the two exact reads
#     Lima's host agent runs at every start, HOT-34). Fail closed: a full grant of an earlier boot is removed before
#     anything can fail on a boot that is not `on`. The rule is written again at every boot, so a sudoers state lost
#     in between is restored before the guest services start.
#     A TEST_MODE golden (install.json "test_mode": true) still writes its own grant for the test hooks of the E2E
#     suite (ADR-036), unchanged and independent of the parameter. Session users get no sudo rule either way.
#  2. The control token handed over by the Lima provisioning step (golden.yaml) is written to
#     /etc/agent-guest/control-token (root 0600); the staged copy is removed.
set -euo pipefail
umask 077

CIDATA=/mnt/lima-cidata
STAGED=/run/agent-guest-param/control-token
STAGED_OPERATOR_ROOT=/run/agent-guest-param/operator-root
TOKEN_FILE=/etc/agent-guest/control-token
SUDOERS_TEMPLATE=/usr/local/lib/agent-guest/sudoers.in
OPERATOR_ROOT_TEMPLATE=/usr/local/lib/agent-guest/sudoers-operator-root.in
SUDOERS_FILE=/etc/sudoers.d/90-agent-guest
TEST_SUDOERS_FILE=/etc/sudoers.d/91-agent-guest-test
INSTALL_RECORD=/var/lib/agent-golden/install.json
# Exit 0 only for an install record that says "test_mode": true (a missing or unreadable record fails).
TEST_MODE_CHECK='import json, sys; sys.exit(json.load(open(sys.argv[1])).get("test_mode") is not True)'
# Exit 0 only for a staged parameter that is exactly "on" (a missing, unreadable or other value fails).
OPERATOR_ROOT_CHECK='import sys; sys.exit(open(sys.argv[1], "rb").read() != b"on")'

log() { echo "agent-guest-harden: $*"; }

operator_root=off
if python3 -I -c "$OPERATOR_ROOT_CHECK" "$STAGED_OPERATOR_ROOT" 2>/dev/null; then
  operator_root=on
fi

# cloud-init's grant goes first; the image's rule (step 1) takes its place. A boot that fails before step 1 keeps the
# image's rule of the previous boot (/etc/sudoers.d/90-agent-guest stays on the disk) - unless that was the operator's
# root and this boot is not `on`: then it goes as well, so a failure never leaves a grant the device switched off.
CLOUD_INIT_SUDOERS=/etc/sudoers.d/90-cloud-init-users
if [ -e "$CLOUD_INIT_SUDOERS" ]; then
  rm -f "$CLOUD_INIT_SUDOERS"
  log "removed $CLOUD_INIT_SUDOERS"
fi
if [ "$operator_root" != on ] && [ -e "$SUDOERS_FILE" ] && grep -Eq 'NOPASSWD:[[:space:]]*ALL[[:space:]]*$' "$SUDOERS_FILE"; then
  rm -f "$SUDOERS_FILE"
  log "removed the operator's root of an earlier boot"
fi
# The TEST_MODE grant of the previous boot goes as well; it is written again below only for a TEST_MODE golden.
rm -f "$TEST_SUDOERS_FILE"

lima_user=$(sed -n 's/^LIMA_CIDATA_USER=//p' "$CIDATA/lima.env" 2>/dev/null | tr -d "\"'" || true)
if ! [[ "$lima_user" =~ ^[a-z_][a-z0-9_.-]{0,31}$ ]] || ! id -u "$lima_user" >/dev/null 2>&1; then
  log "Lima default user not found in $CIDATA/lima.env"
  exit 1
fi

# 1. Group membership and sudo of the Lima default user.
gpasswd -M "$lima_user" agent-ctl >/dev/null
for group in sudo admin wheel; do
  if id -nG "$lima_user" | tr ' ' '\n' | grep -qx "$group"; then
    gpasswd -d "$lima_user" "$group" >/dev/null
  fi
done
for file in /etc/sudoers.d/*; do
  if [ ! -f "$file" ] || [ "$file" = "$SUDOERS_FILE" ]; then
    continue
  fi
  if grep -Eq "^[[:space:]]*${lima_user}[[:space:]]" "$file"; then
    rm -f "$file"
    log "removed $file"
  fi
done
template=$SUDOERS_TEMPLATE
if [ "$operator_root" = on ]; then
  template=$OPERATOR_ROOT_TEMPLATE
fi
rendered=$(mktemp /etc/sudoers.d/.agent-guest.XXXXXX)
sed "s/@LIMA_USER@/$lima_user/g" "$template" >"$rendered"
chmod 0440 "$rendered"
if ! visudo -cqf "$rendered"; then
  rm -f "$rendered"
  log "the rendered sudoers rule is invalid"
  exit 1
fi
mv -f "$rendered" "$SUDOERS_FILE"
log "operator root: $operator_root"
if python3 -I -c "$TEST_MODE_CHECK" "$INSTALL_RECORD" 2>/dev/null; then
  rendered=$(mktemp /etc/sudoers.d/.agent-guest-test.XXXXXX)
  printf '%s ALL=(root) NOPASSWD: ALL\n' "$lima_user" >"$rendered"
  chmod 0440 "$rendered"
  if ! visudo -cqf "$rendered"; then
    rm -f "$rendered"
    log "the rendered TEST_MODE sudoers rule is invalid"
    exit 1
  fi
  mv -f "$rendered" "$TEST_SUDOERS_FILE"
  log "TEST_MODE: the Lima default user keeps sudo for the E2E test hooks"
fi

# 2. Control token: 32 random bytes, base64url without padding (05-runner.md section 3.2).
if [ -s "$STAGED" ]; then
  token=$(cat "$STAGED")
  rm -f "$STAGED"
  if ! [[ "$token" =~ ^[A-Za-z0-9_-]{43}$ ]]; then
    log "control token parameter has the wrong format"
    exit 1
  fi
  install -d -m 0700 -o root -g root /etc/agent-guest
  tmp=$(mktemp /etc/agent-guest/.control-token.XXXXXX)
  printf '%s' "$token" >"$tmp"
  chmod 0600 "$tmp"
  mv -f "$tmp" "$TOKEN_FILE"
  log "control token installed"
elif [ -f "$TOKEN_FILE" ]; then
  log "no control token parameter; keeping the installed token"
else
  log "no control token parameter and no installed token; the control socket refuses every request"
fi
rm -rf "$(dirname "$STAGED")"
# Lima keeps its parameters also on the read-only configuration disk (/mnt/lima-cidata/param.env); Lima mounts it
# for root only (dmode=700, fmode=700), and the runner removes the parameter from the instance configuration on the
# host after the first start (05-runner.md section 3.2).
