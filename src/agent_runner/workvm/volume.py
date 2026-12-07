"""The APFS volume of the slot homes after a restart of the device (docs/platform/spec/13-work-vm.md section 6.1,
HOT-25).

`workvm install` adds the volume `accounts.VOLUME_NAME` with `-mountpoint /var/agent-workvm`. That mount point does not
persist: after a restart macOS mounts the volume under `/Volumes/<name>`, the `limactl` wrapper finds no slot home and
every work VM call fails (observed after a power cut). The fix is an `/etc/fstab` entry by volume UUID
(`UUID=<uuid> /var/agent-workvm apfs rw`), which macOS reads when it mounts the volume at the next start (fstab(5)).

`repair(run, read_file, write_file)` (root) makes both true for an existing volume: the `fstab` entry is present
(other lines naming that UUID or that mount point are replaced, everything else is kept) and the volume hangs at
`HOME_ROOT` (unmounted from wherever it hangs and mounted there with `diskutil mount -mountPoint`). It returns None
when the volume does not exist. `workvm install` runs it after the volume step, so running `install` again on an
existing device - the update step of the work VM installation (runbook `work-vms.md`) - adds the entry and mounts the
volume back. The unprivileged daemon cannot write `/etc/fstab`: it checks that the volume of that name hangs at the
mount point (`in_place`, through `diskutil list`, which needs no root), offers no work VM while it does not, and
`doctor` reports it (check `workvm_volume`: fail `missing`/`not_mounted`/`unreadable`, warn `fstab_missing` when the
entry for this volume's UUID is not the only one for the mount point).

A volume that is unmounted while the device runs (seen on 2026-12-04: `mountpoint=-` for hours until a person mounted
it by hand) is mounted back by the daemon itself (`keep_in_place`): `workvm install` lets the runner account run as
root exactly the two commands of `daemon_commands` for this volume's UUID (`accounts.sudoers`), `diskutil unmount
<uuid>` and `diskutil mount -mountPoint /var/agent-workvm <uuid>`, through `sudo -n`. What it found and did is a
`Placed`; the caller (`service.VolumeCheck`) logs it and raises the alarm while the volume stays away.

macOS facts (verified = read in the man pages of macOS 27 or run on the build device; assumed = not run):
- verified (diskutil(8), DEVICES): a device is a disk identifier, device node, mount point or UUID - not a volume
  name; so the volume is looked up by `VolumeName` in `diskutil list -plist`, whose `AllDisksAndPartitions[]`
  `.APFSVolumes[]` carry `VolumeName`, `DeviceIdentifier` (`disk3s5`, a snapshot `disk3s1s1`), `VolumeUUID` and
  `MountPoint` (absent while unmounted; run on the build device).
- verified (diskutil(8)): `diskutil mount -mountPoint PATH DEVICE` mounts at an existing directory instead of
  `/Volumes/<name>`; `diskutil unmount DEVICE`.
- verified (fstab(5)): APFS volumes are named by `UUID=` or `LABEL=` only, never by device; vfstype `apfs`.
- assumed: macOS mounts an APFS volume with an `fstab` entry at that entry's path at the next start.
- `/var` is a link to `/private/var`, so diskutil may name the mount point either way; both count.
"""

from __future__ import annotations

import os
import plistlib
import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from xml.parsers.expat import ExpatError

from agent_runner.errors import RunnerError
from agent_runner.workvm.accounts import COMMAND_TIMEOUT, DISKUTIL, HOME_ROOT, VOLUME_NAME, Run

FSTAB = "/etc/fstab"
FSTAB_MODE = 0o644
SUDO = "/usr/bin/sudo"
_DEVICE_RE = re.compile(r"^disk[0-9]+(?:s[0-9]+)+$")
_UUID_RE = re.compile(r"^[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}$")

ReadFile = Callable[[str], str]
WriteFile = Callable[[str, str, int], None]


@dataclass(frozen=True)
class Volume:
    device: str
    uuid: str
    mountpoint: str
    """Where it hangs now; empty while it is not mounted."""


@dataclass(frozen=True)
class Repair:
    fstab: str
    """`present` or `added`."""
    mount: str
    """`ok` or `remounted`."""
    uuid: str = field(default="", compare=False)
    """The volume's UUID: `workvm install` writes the daemon's mount commands for it (`accounts.sudoers`)."""


@dataclass(frozen=True)
class Placed:
    """What `keep_in_place` found: the volume hangs at its mount point (`ok`), else why not (`problem`: `missing`,
    `not_mounted` or `unreadable`) and where it hangs (`mountpoint`, empty while unmounted); `remount` names what the
    daemon did: None (nothing to do or nothing it may do), `remounted` or `remount_failed`."""

    ok: bool
    problem: str | None = None
    mountpoint: str = ""
    remount: str | None = None


def same_place(mountpoint: str, wanted: str = HOME_ROOT) -> bool:
    """True when `mountpoint` is `wanted`, also through the `/private` of `/var`."""
    return mountpoint in (wanted, f"/private{wanted}")


def identity(path: str = HOME_ROOT) -> tuple[int, int] | None:
    """What hangs at the mount point now: device and inode of the directory at `path` (stat(2)), None when there is
    none. An unmount shows the directory below on the system volume, another volume its own device, so a change between
    two calls names an unmount or a mount meanwhile (`manager.WorkVms.volume_gone`, `volume_changed`). The same volume
    unmounted and mounted back between the two calls may keep its device and inode (not verified on a device): that
    case only the runner's own looks record (`service.VolumeCheck.away_at`)."""
    try:
        found = os.stat(path)
    except OSError:
        return None
    return found.st_dev, found.st_ino


def run_command(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
    """`diskutil` for the unprivileged checks (daemon, `doctor`); a failure to run is a failed command."""
    try:
        return subprocess.run(list(argv), capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return subprocess.CompletedProcess(list(argv), 1, "", "")


def in_place(run: Run = run_command) -> bool:
    """True when the volume of the slot homes exists and hangs at `HOME_ROOT` (identified by its name)."""
    try:
        found = find(run)
    except RunnerError:
        return False
    return found is not None and same_place(found.mountpoint)


def find(run: Run, name: str = VOLUME_NAME) -> Volume | None:
    """The APFS volume named `name` (`diskutil list -plist`), None when there is none; `workvm_volume diskutil` for an
    answer it cannot read, `workvm_volume ambiguous` for two volumes of that name."""
    result = run([DISKUTIL, "list", "-plist"], COMMAND_TIMEOUT)
    if result.returncode != 0:
        raise RunnerError("workvm_volume", "diskutil")
    try:
        data = plistlib.loads(result.stdout.encode())
    except (ValueError, ExpatError):
        raise RunnerError("workvm_volume", "diskutil") from None
    disks = data.get("AllDisksAndPartitions") if isinstance(data, dict) else None
    if not isinstance(disks, list):
        raise RunnerError("workvm_volume", "diskutil")
    found = [
        _volume(entry)
        for disk in disks
        if isinstance(disk, dict)
        for entry in disk.get("APFSVolumes", [])
        if isinstance(entry, dict) and entry.get("VolumeName") == name
    ]
    if len(found) > 1:
        raise RunnerError("workvm_volume", "ambiguous")
    return found[0] if found else None


def _volume(entry: dict[str, object]) -> Volume:
    device, uuid, mountpoint = entry.get("DeviceIdentifier"), entry.get("VolumeUUID"), entry.get("MountPoint", "")
    if not isinstance(device, str) or not _DEVICE_RE.fullmatch(device):
        raise RunnerError("workvm_volume", "diskutil")
    if not isinstance(uuid, str) or not _UUID_RE.fullmatch(uuid) or not isinstance(mountpoint, str):
        raise RunnerError("workvm_volume", "diskutil")
    return Volume(device=device, uuid=uuid, mountpoint=mountpoint)


def fstab_line(uuid: str, mountpoint: str = HOME_ROOT) -> str:
    return f"UUID={uuid} {mountpoint} apfs rw"


def _names(line: str, uuid: str, mountpoint: str) -> bool:
    """True for an entry (not a comment) that names the volume's UUID or the mount point."""
    fields = line.split()
    if not fields or fields[0].startswith("#"):
        return False
    return fields[0] == f"UUID={uuid}" or (len(fields) > 1 and same_place(fields[1], mountpoint))


def with_entry(text: str, uuid: str, mountpoint: str = HOME_ROOT) -> str | None:
    """`text` with the volume's entry instead of every other line naming that UUID or mount point (other lines are
    kept); None when the entry is already the only such line."""
    wanted = fstab_line(uuid, mountpoint)
    lines = text.splitlines()
    if [line for line in lines if _names(line, uuid, mountpoint)] == [wanted]:
        return None
    return "\n".join([*(line for line in lines if not _names(line, uuid, mountpoint)), wanted]) + "\n"


def without_entry(text: str, mountpoint: str = HOME_ROOT) -> str:
    """`text` without the entries naming `mountpoint` (`workvm uninstall`); unchanged when there is none."""
    lines = text.splitlines()
    kept = [line for line in lines if not _names(line, "", mountpoint)]
    if kept == lines:
        return text
    return "".join(f"{line}\n" for line in kept)


def remount_commands(volume: Volume, mountpoint: str = HOME_ROOT) -> list[list[str]]:
    """Unmount the volume where it hangs (when it hangs anywhere) and mount it at `mountpoint`."""
    commands = [] if not volume.mountpoint else [[DISKUTIL, "unmount", volume.device]]
    return [
        *commands,
        ["/bin/mkdir", "-p", mountpoint],
        [DISKUTIL, "mount", "-mountPoint", mountpoint, volume.device],
    ]


def repair(run: Run, read_file: ReadFile, write_file: WriteFile, *, fstab: str = FSTAB) -> Repair | None:
    """The `fstab` entry and the mount point of the volume (module docstring); None without a volume."""
    volume = find(run)
    if volume is None:
        return None
    try:
        text = read_file(fstab)
    except FileNotFoundError:
        text = ""
    updated = with_entry(text, volume.uuid)
    if updated is not None:
        write_file(fstab, updated, FSTAB_MODE)
    mount = "ok"
    if not same_place(volume.mountpoint):
        for argv in remount_commands(volume):
            if run(argv, COMMAND_TIMEOUT).returncode != 0:
                raise RunnerError("workvm_volume", "mount")
        mount = "remounted"
    return Repair(fstab="present" if updated is None else "added", mount=mount, uuid=volume.uuid)


def daemon_commands(uuid: str, mountpoint: str = HOME_ROOT) -> tuple[list[str], list[str]]:
    """The two commands the runner account may run as root (`accounts.sudoers`): unmount the volume of `uuid` and mount
    it at `mountpoint` - by UUID, so the rule names this one volume and nothing else (diskutil(8): a UUID is a device).
    A UUID of another form is refused (`workvm_volume uuid`): it would widen the rule."""
    if not _UUID_RE.fullmatch(uuid):
        raise RunnerError("workvm_volume", "uuid")
    return [DISKUTIL, "unmount", uuid], [DISKUTIL, "mount", "-mountPoint", mountpoint, uuid]


def keep_in_place(run: Run = run_command) -> Placed:
    """The daemon's look at the volume (unprivileged): in place, or mounted back at `HOME_ROOT` through `sudo -n` and
    `daemon_commands` (unmounted first when it hangs elsewhere) and looked at again. A volume that is missing or a
    listing it cannot read is only reported: there is nothing to mount."""
    try:
        found = find(run)
    except RunnerError:
        return Placed(ok=False, problem="unreadable")
    if found is None:
        return Placed(ok=False, problem="missing")
    if same_place(found.mountpoint):
        return Placed(ok=True, mountpoint=found.mountpoint)
    unmount, mount = daemon_commands(found.uuid)
    for argv in [unmount, mount] if found.mountpoint else [mount]:
        if run([SUDO, "-n", *argv], COMMAND_TIMEOUT).returncode != 0:
            return Placed(ok=False, problem="not_mounted", mountpoint=found.mountpoint, remount="remount_failed")
    if in_place(run):
        return Placed(ok=True, mountpoint=HOME_ROOT, remount="remounted")
    return Placed(ok=False, problem="not_mounted", mountpoint=found.mountpoint, remount="remount_failed")
