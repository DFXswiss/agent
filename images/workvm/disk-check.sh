#!/bin/bash
# The disks of 15 GiB per vCPU (owner decision of 2026-12-19, contracts/vm/packages.json) on real Lima VMs: a base of
# the work image's own template (`images/workvm.yaml`: its Ubuntu image and its `disk:` of 15 GiB) and one clone per
# size, grown to exactly 15 GiB times its vCPUs as the runner grows them (`limactl clone --set .disk=...`,
# `agent_runner.workvm.manager.WorkVms._sets`, `agent_runner.vm.pool.Provisioner`). In every guest it reads the boot
# disk's bytes (the block device of the root), the root file system's size and what a job can still write on it
# (`f_bavail`), and writes one file. The template's provisioning, probes and mounts are left out: this checks the disk
# Lima gives a clone of the 15 GiB image, not the image's software (`tests/platform/runner/workvm/real_workvm.py
# --build` checks a fully built work image on a Mac, at the same sizes).
#
# Isolated: its own `LIMA_HOME` (a new temporary directory), its own instance names, everything deleted at the end; it
# never touches another Lima home, a runner's slot or a device's VMs. Not as root (Lima refuses).
#
#   images/workvm/disk-check.sh [CORES ...]     # default 1 2 4; VMTYPE=vz on macOS (default there), qemu elsewhere
#   MEMORY_GIB=2 images/workvm/disk-check.sh 8  # each clone with 2 GiB of RAM (default: 2 GiB per core)
#
# Exit 0 when every clone's boot disk is exactly 15 GiB times its vCPUs, its root grew to the disk and a file was
# written; one JSON line per clone on stdout.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
template="$here/../workvm.yaml"
cores=("$@")
[ ${#cores[@]} -gt 0 ] || cores=(1 2 4)
gib_per_core=${GIB_PER_CORE:-15}
if [ -z "${VMTYPE:-}" ]; then
  if [ "$(uname -s)" = Darwin ]; then VMTYPE=vz; else VMTYPE=qemu; fi
fi
LIMA_HOME=$(mktemp -d "${TMPDIR:-/tmp}/workvm-disk-check.XXXXXX")
export LIMA_HOME
base=dc-base
cleanup() {
  for name in $(limactl list --quiet 2>/dev/null); do limactl delete --force "$name" >/dev/null 2>&1 || true; done
  rm -rf "$LIMA_HOME"
}
trap cleanup EXIT

# the base: the template's image and disk, nothing provisioned
limactl create --tty=false --name="$base" \
  --set ".vmType = \"$VMTYPE\" | .provision = [] | .probes = [] | .mounts = [] | .cpus = 1 | .memory = \"2GiB\"" \
  "$template" >&2
base_disk=$(limactl list --json "$base" | python3 -c 'import json, sys; print(json.loads(sys.stdin.readline())["disk"])')
[ "$base_disk" = $((gib_per_core * 1024 * 1024 * 1024)) ] || { echo "base disk $base_disk" >&2; exit 1; }

failed=0
for n in "${cores[@]}"; do
  name="dc-$n"
  want=$((n * gib_per_core * 1024 * 1024 * 1024))
  # the disk does not depend on the RAM: MEMORY_GIB keeps a large size bootable on a small test host
  limactl clone --tty=false --set ".cpus = $n" --set ".memory = \"${MEMORY_GIB:-$((2 * n))}GiB\"" \
    --set ".disk = \"$((n * gib_per_core))GiB\"" "$base" "$name" >&2
  limactl start --tty=false --timeout=60m "$name" >&2
  out=$(limactl shell "$name" -- sh -c '
    dev=$(lsblk -no PKNAME "$(findmnt -no SOURCE /)")
    echo "$(lsblk -bdno SIZE "/dev/$dev") $(stat -f -c "%b %a %S" /)"
    echo written | sudo tee /var/tmp/disk-check >/dev/null && cat /var/tmp/disk-check')
  read -r boot blocks avail size <<<"$(echo "$out" | head -1)"
  written=$(echo "$out" | tail -1)
  root=$((blocks * size))
  ok=true
  [ "$boot" = "$want" ] || ok=false
  # the root grew to the disk: the disk less the boot partitions (about 1.07 GB, `/boot` and `/boot/efi`), of which
  # ext4 keeps a few per cent for its own metadata
  [ $((root * 100)) -ge $(((want - 1181116006) * 94)) ] || ok=false
  [ "$written" = written ] || ok=false
  [ "$avail" -gt 0 ] || ok=false
  printf '{"cores":%d,"wanted_bytes":%d,"boot_disk_bytes":%s,"root_bytes":%d,"root_writable_bytes":%d,"written":%s,"ok":%s}\n' \
    "$n" "$want" "$boot" "$root" $((avail * size)) "$([ "$written" = written ] && echo true || echo false)" "$ok"
  $ok || failed=1
  limactl stop --force "$name" >&2 || true
  limactl delete --force "$name" >&2
done
exit $failed
