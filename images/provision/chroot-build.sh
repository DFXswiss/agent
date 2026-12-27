#!/bin/bash
# The builder of the golden image inside a Linux build VM without KVM (ADR-2020 D-2020-8, ML-05 part 2 step 3):
# nothing is booted, the root file system of the pinned Ubuntu cloud image is provisioned in a chroot by the golden's
# own steps, run unchanged from the bundle (`agent_runner.vm.golden_chroot` drives the phases in their order).
#
# Runs as root in the build VM from a checkout of this repository (it reads `images/versions.json` and
# `images/golden.yaml` beside it), one phase per call:
#   chroot-build.sh open --work DIR --user NAME --uid UID   the base image checked, as a raw disk of the template's
#                                                           `disk`, its root partition grown, mounted with its boot
#                                                           partitions, /dev, /proc, /sys and a fresh /run; the Lima
#                                                           default user made, as cloud-init makes it in a build VM
#   chroot-build.sh put --work DIR FILE /tmp/NAME           a file of the build VM into the root (the bundle)
#   chroot-build.sh run --work DIR -- COMMAND...            a command as root in the root, with a clean environment
#   chroot-build.sh close --work DIR                        trimmed, unmounted, a compressed qcow2 DIR/golden.qcow2;
#                                                           its SHA-256 and size as the last line, JSON
#   chroot-build.sh abort --work DIR                        everything of the build removed, DIR too
# DIR is a directory of its own below /var/tmp or /tmp whose name begins with `agent-golden`; `open` makes it and marks
# it, and `abort` removes only a directory so marked, never one with a mount left below it.
set -euo pipefail
umask 022

TREE=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
IMAGES=$TREE/images
# The Lima configuration the stage-2 installer reads its default user from (`AGENT_GOLDEN_CIDATA` of install.sh).
CIDATA=/tmp/agent-golden-cidata
CHROOT_PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

log() { echo "agent-golden-chroot: $*" >&2; }
die() {
  log "$*"
  exit 1
}

[ $# -ge 1 ] || die "usage: chroot-build.sh open|put|run|close|abort --work DIR ..."
PHASE=$1
shift
WORK=
USER_NAME=
USER_ID=
while [ $# -gt 0 ]; do
  case $1 in
  --work | --user | --uid)
    [ $# -ge 2 ] || die "$1 needs a value"
    case $1 in
    --work) WORK=$2 ;;
    --user) USER_NAME=$2 ;;
    --uid) USER_ID=$2 ;;
    esac
    shift 2
    ;;
  --)
    shift
    break
    ;;
  *) break ;;
  esac
done
[[ "$WORK" =~ ^/(var/)?tmp/agent-golden[A-Za-z0-9_-]*$ ]] || die "--work must be /var/tmp/agent-golden* or /tmp/agent-golden*"
# every argument is checked before anything runs as root
case $PHASE in
open)
  [[ "$USER_NAME" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || die "--user must be a user name"
  if ! [[ "$USER_ID" =~ ^[1-9][0-9]{0,4}$ ]] || [ "$USER_ID" -gt 65533 ]; then die "--uid must be a user ID"; fi
  [ $# -eq 0 ] || die "open takes no further argument"
  ;;
put)
  [ $# -eq 2 ] || die "put needs a file and its place"
  [[ "$2" =~ ^/tmp/[A-Za-z0-9_-][A-Za-z0-9._-]*$ ]] || die "put places a file in /tmp of the root"
  ;;
run) [ $# -ge 1 ] || die "run needs a command" ;;
close | abort) [ $# -eq 0 ] || die "$PHASE takes no further argument" ;;
*) die "unknown phase $PHASE" ;;
esac
[ "$(id -u)" -eq 0 ] || die "must run as root"
ROOT=$WORK/root
STATE=$WORK/loop
MARK=$WORK/agent-golden-chroot

version() { python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$IMAGES/versions.json" "$1"; }

# The tools of the disk, from the distribution where the build VM lacks them.
tools() {
  local missing=()
  command -v qemu-img >/dev/null || missing+=(qemu-utils)
  command -v growpart >/dev/null || missing+=(cloud-guest-utils)
  if [ ${#missing[@]} -gt 0 ]; then
    apt-get -o DPkg::Lock::Timeout=300 update -q
    apt-get -o DPkg::Lock::Timeout=300 install -y -q --no-install-recommends "${missing[@]}"
  fi
}

# The boot partitions the image's own fstab mounts by label (/boot, /boot/efi), found among the loop's partitions only:
# the build VM may carry partitions of the same labels.
mount_boot() {
  local loop=$1 spec target _rest label device part
  while read -r spec target _rest; do
    case $target in /boot | /boot/efi) ;; *) continue ;; esac
    label=${spec#LABEL=}
    [ "$label" != "$spec" ] || die "the image mounts $target by $spec, not by a label"
    device=
    for part in "$loop"p*; do
      if [ "$(blkid -o value -s LABEL "$part" || true)" = "$label" ]; then device=$part; fi
    done
    [ -n "$device" ] || die "no partition of the image is labelled $label"
    mount "$device" "$ROOT$target"
  done < <(grep -v '^[[:space:]]*#' "$ROOT/etc/fstab")
}

open_disk() {
  if [ -e "$WORK" ] || [ -L "$WORK" ]; then die "$WORK exists: abort the build before"; fi
  tools
  local url sha disk loop
  url=$(version ubuntu_image_url)
  sha=$(version ubuntu_image_digest)
  sha=${sha#sha256:}
  disk=$(sed -n 's/^disk: *\([1-9][0-9]*\)GiB$/\1/p' "$IMAGES/golden.yaml")
  [ -n "$disk" ] || die "images/golden.yaml names no disk in GiB"
  install -d -m 0700 "$WORK" "$ROOT"
  : >"$MARK"
  log "base image"
  curl -fsSL --retry 3 -o "$WORK/base.img" "$url"
  echo "$sha  $WORK/base.img" | sha256sum -c --status || die "sha256 mismatch for $url"
  log "raw disk of ${disk} GiB"
  qemu-img convert -f qcow2 -O raw "$WORK/base.img" "$WORK/disk.raw"
  rm -f "$WORK/base.img"
  truncate -s "${disk}G" "$WORK/disk.raw"
  loop=$(losetup --find --show --partscan "$WORK/disk.raw")
  echo "$loop" >"$STATE"
  growpart "$loop" 1 >/dev/null
  if command -v udevadm >/dev/null; then udevadm settle; fi
  e2fsck -fy "${loop}p1" >/dev/null || [ $? -le 1 ] || die "the root file system does not check"
  resize2fs "${loop}p1" >/dev/null 2>&1
  mount "${loop}p1" "$ROOT"
  mount_boot "$loop"
  mount --bind /dev "$ROOT/dev"
  mount --bind /dev/pts "$ROOT/dev/pts"
  mount -t proc proc "$ROOT/proc"
  mount -t sysfs sysfs "$ROOT/sys"
  mount -t tmpfs -o mode=0755 tmpfs "$ROOT/run"
  # the image's resolv.conf points into /run (systemd-resolved), which no service fills in the chroot
  install -d -m 0755 "$ROOT/run/systemd/resolve"
  cp -L /etc/resolv.conf "$ROOT/run/systemd/resolve/stub-resolv.conf"
  log "default user $USER_NAME ($USER_ID)"
  if ! chroot "$ROOT" id -u "$USER_NAME" >/dev/null 2>&1; then
    chroot "$ROOT" useradd --uid "$USER_ID" --user-group --create-home --shell /bin/bash "$USER_NAME"
  fi
  install -d -m 0700 "$ROOT$CIDATA"
  printf 'LIMA_CIDATA_USER=%s\n' "$USER_NAME" >"$ROOT$CIDATA/lima.env"
}

mounted() { mountpoint -q "$ROOT" || die "the root is not mounted: open first"; }

# Every process whose root is the build's root (a helper an installer left running) ends before the unmount.
stop_inside() {
  local proc
  for proc in /proc/[0-9]*; do
    if [ "$(readlink "$proc/root" 2>/dev/null || true)" = "$ROOT" ]; then kill -KILL "${proc#/proc/}" 2>/dev/null || true; fi
  done
}

close_disk() {
  mounted
  local mount_point loop sha size
  rm -rf "${ROOT:?}$CIDATA"
  stop_inside
  # the blocks of deleted files (caches, the build of whisper.cpp) go back to the sparse raw disk before the copy
  for mount_point in "$ROOT" "$ROOT/boot" "$ROOT/boot/efi"; do
    if mountpoint -q "$mount_point"; then fstrim "$mount_point" >/dev/null 2>&1 || log "no trim of $mount_point"; fi
  done
  umount -R "$ROOT"
  loop=$(cat "$STATE")
  losetup -d "$loop"
  rm -f "$STATE"
  log "compressed qcow2"
  qemu-img convert -c -f raw -O qcow2 "$WORK/disk.raw" "$WORK/golden.qcow2.part"
  mv -f "$WORK/golden.qcow2.part" "$WORK/golden.qcow2"
  rm -f "$WORK/disk.raw"
  sha=$(sha256sum "$WORK/golden.qcow2" | cut -d' ' -f1)
  size=$(stat -c %s "$WORK/golden.qcow2")
  printf '{"sha256": "%s", "size_bytes": %s}\n' "$sha" "$size"
}

abort_disk() {
  if [ ! -e "$WORK" ] && [ ! -L "$WORK" ]; then return 0; fi
  if [ -L "$WORK" ] || [ ! -d "$WORK" ] || [ ! -f "$MARK" ]; then die "$WORK is no work directory of a build"; fi
  stop_inside
  if mountpoint -q "$ROOT"; then umount -R "$ROOT" 2>/dev/null || umount -R -l "$ROOT"; fi
  if [ -f "$STATE" ]; then losetup -d "$(cat "$STATE")" 2>/dev/null || true; fi
  if awk -v below="$WORK/" 'index($2, below) == 1 { found = 1 } END { exit !found }' /proc/self/mounts; then
    die "a mount below $WORK remains"
  fi
  rm -rf --one-file-system "${WORK:?}"
}

case $PHASE in
open) open_disk ;;
put)
  mounted
  if [ ! -f "$1" ] || [ -L "$1" ]; then die "put copies a regular file"; fi
  if [ -L "$ROOT/tmp" ] || [ -L "$ROOT$2" ]; then die "put writes through no link"; fi
  install -m 0600 -o root -g root -T -- "$1" "$ROOT$2"
  ;;
run)
  mounted
  exec chroot "$ROOT" /usr/bin/env -i PATH="$CHROOT_PATH" HOME=/root LANG=C.UTF-8 "$@"
  ;;
close) close_disk ;;
abort) abort_disk ;;
*) die "unknown phase $PHASE" ;;
esac
