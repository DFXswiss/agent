#!/bin/bash
# Check of a built image (HOT-60): no automatic package update may run inside a work VM or a session VM - it installs
# packages and, through needrestart, restarts services and the units of running jobs in the middle of a test run.
# Runs as root at the smoke step of both image builds
# (`agent_runner.workvm.image.SMOKE_SCRIPT`, `agent_runner.vm.golden` step `updates`); exit 1 names what is still on.
set -euo pipefail

UNITS=(apt-daily.timer apt-daily-upgrade.timer apt-daily.service apt-daily-upgrade.service unattended-upgrades.service)
failed=0
for unit in "${UNITS[@]}"; do
  state=$(systemctl is-enabled "$unit" 2>/dev/null || true)
  case $state in
    masked | masked-runtime | not-found | "") ;;
    *)
      echo "no-auto-updates: $unit is $state" >&2
      failed=1
      ;;
  esac
  if systemctl is-active --quiet "$unit"; then
    echo "no-auto-updates: $unit is active" >&2
    failed=1
  fi
done
# needrestart restarts services and the units of running jobs after a package install (it killed jobs and ran
# finished ones again)
for package in unattended-upgrades needrestart; do
  if dpkg-query -W -f='${Status}' "$package" 2>/dev/null | grep -q '^install ok installed$'; then
    echo "no-auto-updates: the package $package is installed" >&2
    failed=1
  fi
done
periodic=$(apt-config dump 2>/dev/null |
  grep -E '^APT::Periodic::(Update-Package-Lists|Unattended-Upgrade|Download-Upgradeable-Packages) ' || true)
if [ -n "$periodic" ] && grep -qv '"0";$' <<<"$periodic"; then
  echo "no-auto-updates: APT::Periodic still asks for updates: $periodic" >&2
  failed=1
fi
[ "$failed" -eq 0 ] || exit 1
echo "no-auto-updates: ok"
