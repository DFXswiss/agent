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
[ "$(id -u)" -eq 0 ] || die "must run as root"
[[ "$WORK" =~ ^/[A-Za-z0-9._/-]+$ && "$WORK" != *..* && "$WORK" != / ]] || die "--work must be an absolute directory"
ROOT=$WORK/root
STATE=$WORK/loop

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
  [[ "$USER_NAME" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || die "--user must be a user name"
  if ! [[ "$USER_ID" =~ ^[1-9][0-9]{0,4}$ ]] || [ "$USER_ID" -gt 65533 ]; then die "--uid must be a user ID"; fi
  [ ! -e "$WORK" ] || die "$WORK exists: abort the build before"
  tools
  local url sha disk loop
  url=$(version ubuntu_image_url)
  sha=$(version ubuntu_image_digest)
  sha=${sha#sha256:}
  disk=$(sed -n 's/^disk: *\([1-9][0-9]*\)GiB$/\1/p' "$IMAGES/golden.yaml")
  [ -n "$disk" ] || die "images/golden.yaml names no disk in GiB"
  install -d -m 0700 "$WORK" "$ROOT"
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
  [ -d "$WORK" ] || return 0
  stop_inside
  if mountpoint -q "$ROOT"; then umount -R "$ROOT" 2>/dev/null || umount -R -l "$ROOT"; fi
  if [ -f "$STATE" ]; then losetup -d "$(cat "$STATE")" 2>/dev/null || true; fi
  rm -rf "${WORK:?}"
}

case $PHASE in
open) open_disk ;;
put)
  [ $# -eq 2 ] || die "put needs a file and its place"
  mounted
  [[ "$2" =~ ^/tmp/[A-Za-z0-9._-]+$ ]] || die "put places a file in /tmp of the root"
  install -m 0600 -o root -g root "$1" "$ROOT$2"
  ;;
run)
  [ $# -ge 1 ] || die "run needs a command"
  mounted
  exec chroot "$ROOT" /usr/bin/env -i PATH="$CHROOT_PATH" HOME=/root LANG=C.UTF-8 "$@"
  ;;
close) close_disk ;;
abort) abort_disk ;;
*) die "unknown phase $PHASE" ;;
esac
