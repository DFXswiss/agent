"""`agent-runner workvm unquota`: the work VM homes from a volume with an APFS quota to one without (#1855).

Owner order of 2026-12-19: no aggregate disk quota of the work VMs; the hub allocates by the measured free space. A
volume made before (`diskutil apfs addVolume ... -quota`) keeps its quota: diskutil has no supported command that
removes or changes the quota of an existing volume. So its content moves, and the original data is never deleted:

1. `plan` (the default, read-only): the source must be exactly one volume named `accounts.VOLUME_NAME` with a quota,
   mounted at `accounts.HOME_ROOT` by its own UUID (`diskutil info -plist UUID`: a source that is missing, named twice
   or mounted elsewhere - after a reboot `HOME_ROOT` may be the empty directory beneath it - refuses, so an empty
   directory is never copied and taken for the data). It names what the homes hold (allocated bytes, `du -sk -x`: per
   file, so a block a clone shares with another file counts for each, as a copy writes it; never the apparent size,
   which counts the holes of a sparse VM disk), the container's free space, the slot accounts that run a process
   (`pgrep -u`: exit 0 runs, 1 idle, anything else an error, never idle), a volume or journal left by an earlier run,
   and says `none` (no quota: nothing to do), `blocked` with every reason, or `ready`.
2. `run` (root, only when `ready`): it adds the volume `NEW_NAME` without a quota at `STAGE` and checks that exactly
   that new volume hangs there without a quota, copies the homes with `ditto` (owners, modes, ACLs and extended
   attributes kept), keeps every file as sparse as its source (`allocated`: a copied file that holds more blocks than
   its source plus `SLACK_BYTES` - a hole written as zeros - is written again in place with only its source's data
   ranges, `resparse`; one that stays larger stops with `sparse_lost`), compares a manifest of both trees entry by
   entry - each path with its kind, size, mode, owner, group, link target and, for a regular file, its SHA-256
   (`manifest`) -, and checks again that no slot account runs a process. A difference stops before the swap: the source
   still serves, untouched, and the copy stays at `STAGE`.
   Then it writes the journal `JOURNAL` (both UUIDs) and swaps by UUID: the source is renamed `OLD_NAME` and mounted at
   `KEPT`, the copy is renamed `accounts.VOLUME_NAME` and mounted at `HOME_ROOT`, and the `fstab` entry names it
   (`volume.repair`). Any failure from the journal on - a command, a check of a step or the `fstab` repair - restores
   the source (`restore`) and reports `restored` or, when that fails too, `restore_failed` with the journal kept.
3. `rollback` (root): `restore` from the journal - each step only where the state differs (by UUID, so also from any
   step in between): the copy unmounted and renamed `NEW_NAME`, mounted at `STAGE`; the source renamed
   `accounts.VOLUME_NAME` and mounted at `HOME_ROOT`; the `fstab` entry names it again. It refuses while a slot account
   runs a process. Data a work VM wrote after the swap stays on the copy.

Nothing here deletes, erases or reformats a volume. The source stays as `OLD_NAME` until a person removes it with
`diskutil apfs deleteVolume` after checking the copy (runbook work-vms.md). After `run` and `rollback`, `workvm install`
writes the sudoers rule again, which names the serving volume's UUID (`volume.daemon_commands`).

macOS facts (verified = read in the man pages of macOS 27; assumed = not run on a device):
- verified (diskutil(8)): `apfs list -plist`, `info -plist DEVICE`, `apfs addVolume CONTAINER APFS NAME -mountpoint
  PATH`, `rename DEVICE NAME`, `unmount DEVICE`, `mount -mountPoint PATH DEVICE`; a device may be a volume's UUID. No
  verb removes a quota.
- verified (ditto(1)): `ditto SRC DST` copies the contents of SRC into DST and keeps ownership (as root), modes, ACLs
  and extended attributes.
- verified (du(1)): without `-A` du reports the allocated blocks, `-x` stays on one volume; verified (pgrep(1)): exit
  0 when a process matched, 1 when none, 2 and 3 for an error; verified (lseek(2)): `SEEK_DATA` and `SEEK_HOLE` find
  the data ranges of a file. Assumed: whether `ditto` keeps holes on APFS (not documented): `resparse` makes it
  irrelevant, and the check by allocated blocks refuses a copy that lost them.
- verified read-only on macOS 27.3 (2026-12-19, 12 of 12 volumes): the keys `ContainerReference`, `CapacityFree`,
  `Volumes`, `Name`, `APFSVolumeUUID`, `CapacityQuota` and `CapacityInUse` of `diskutil apfs list -plist`, and
  `VolumeName` and `MountPoint` of `diskutil info -plist` by a volume's UUID (a missing key still refuses:
  `workvm_unquota unreadable`). Not run on a device: the migration itself (`addVolume`, `rename`, `mount`, the copy).
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import plistlib
import stat
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from xml.parsers.expat import ExpatError

from agent_runner.errors import RunnerError
from agent_runner.workvm import accounts, volume

Run = Callable[[Sequence[str], float], object]
Manifest = Mapping[str, tuple[object, ...]]

NEW_NAME = accounts.VOLUME_NAME + "Open"
"""The copy before the swap (and after a rollback)."""
OLD_NAME = accounts.VOLUME_NAME + "Quota"
"""The source after the swap: kept, never deleted here."""
STAGE = accounts.HOME_ROOT + ".open"
KEPT = accounts.HOME_ROOT + ".quota"
JOURNAL = "/var/db/agent-workvm-unquota.json"
"""Both UUIDs, written before the first rename; `rollback` reads it."""
MARGIN_BYTES = 2**30
"""Free space the container keeps beside the copy."""
COPY_TIMEOUT = 12 * 3600.0
"""The longest the copy may take (hundreds of GiB of VM disks)."""
DU = "/usr/bin/du"
DITTO = "/usr/bin/ditto"
PGREP = "/usr/bin/pgrep"
CHUNK = 1 << 20
SLACK_BYTES = CHUNK
"""How many more allocated bytes a copied file may hold than its source (block size, metadata): far below a hole of a
VM disk written as zeros."""


@dataclass(frozen=True)
class Volume:
    name: str
    uuid: str
    quota: int
    """`CapacityQuota` in bytes; 0: none."""
    in_use: int


@dataclass(frozen=True)
class Apfs:
    container: str
    free: int
    volumes: tuple[Volume, ...] = ()

    def named(self, name: str) -> list[Volume]:
        return [found for found in self.volumes if found.name == name]


@dataclass(frozen=True)
class Plan:
    action: str
    """`none`, `blocked` or `ready`."""
    reasons: tuple[str, ...] = ()
    volume: Volume | None = None
    allocated: int = 0
    """The allocated bytes the homes hold (`allocated_bytes`): what the copy needs."""
    free: int = 0


@dataclass
class Host:
    """What the migration touches (`agent_runner.workvm.cli.Machine` on a device, a fake in the tests)."""

    run: Run
    read_file: Callable[[str], str | None]
    write_file: Callable[[str, str, int], None]
    manifest: Callable[[str], Manifest] = field(default=lambda path: manifest(path))  # noqa: PLW0108 - defined below
    repair: Callable[[], object] = field(default=lambda: None)
    allocated: Callable[[str], Mapping[str, int]] = field(default=lambda path: allocated(path))  # noqa: PLW0108
    resparse: Callable[[str, str, Sequence[str]], object] = field(
        default=lambda source, copy, paths: resparse(source, copy, paths)  # noqa: PLW0108 - defined below
    )


def _out(result: object) -> tuple[int, str]:
    return int(getattr(result, "returncode", 1)), str(getattr(result, "stdout", ""))


def _int(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise RunnerError("workvm_unquota", "unreadable")
    return value


def _plist(host: Host, argv: Sequence[str]) -> dict[str, object]:
    code, text = _out(host.run(argv, accounts.COMMAND_TIMEOUT))
    if code != 0:
        raise RunnerError("workvm_unquota", "diskutil")
    try:
        data = plistlib.loads(text.encode())
    except (ValueError, ExpatError):
        raise RunnerError("workvm_unquota", "unreadable") from None
    if not isinstance(data, dict):
        raise RunnerError("workvm_unquota", "unreadable")
    return data


def apfs(host: Host) -> Apfs:
    """The container that holds the volumes of the migration and those volumes (`diskutil apfs list -plist`)."""
    data = _plist(host, [accounts.DISKUTIL, "apfs", "list", "-plist"])
    containers = data.get("Containers")
    if not isinstance(containers, list):
        raise RunnerError("workvm_unquota", "unreadable")
    found: Apfs | None = None
    for container in containers:
        if not isinstance(container, dict) or not isinstance(container.get("Volumes"), list):
            raise RunnerError("workvm_unquota", "unreadable")
        volumes: list[Volume] = []
        for entry in container["Volumes"]:
            if not isinstance(entry, dict) or not isinstance(entry.get("Name"), str):
                raise RunnerError("workvm_unquota", "unreadable")
            if entry["Name"] not in (accounts.VOLUME_NAME, NEW_NAME, OLD_NAME):
                continue
            uuid = entry.get("APFSVolumeUUID")
            if not isinstance(uuid, str) or not uuid:
                raise RunnerError("workvm_unquota", "unreadable")
            volumes.append(
                Volume(entry["Name"], uuid, _int(entry.get("CapacityQuota", 0)), _int(entry.get("CapacityInUse")))
            )
        if volumes:
            if found is not None:
                raise RunnerError("workvm_unquota", "ambiguous")  # the volumes in two containers
            reference = container.get("ContainerReference")
            if not isinstance(reference, str) or not reference:
                raise RunnerError("workvm_unquota", "unreadable")
            found = Apfs(reference, _int(container.get("CapacityFree")), tuple(volumes))
    if found is None:
        raise RunnerError("workvm_volume", "missing")
    return found


def info(host: Host, uuid: str) -> tuple[str, str | None]:
    """The name and the mount point (None: not mounted) of the volume `uuid` (`diskutil info -plist`)."""
    data = _plist(host, [accounts.DISKUTIL, "info", "-plist", uuid])
    name, mount = data.get("VolumeName"), data.get("MountPoint")
    if not isinstance(name, str) or not (mount is None or isinstance(mount, str)):
        raise RunnerError("workvm_unquota", "unreadable")
    return name, (mount or None)


def at(host: Host, uuid: str, path: str) -> bool:
    """The volume `uuid` is mounted at `path` (`/var` and `/private/var` count alike, `volume.same_place`)."""
    mount = info(host, uuid)[1]
    return mount is not None and volume.same_place(mount, path)


def source(host: Host, state: Apfs) -> Volume:
    """The one volume `accounts.VOLUME_NAME`, mounted at `HOME_ROOT` by its UUID; else refused."""
    named = state.named(accounts.VOLUME_NAME)
    if not named:
        raise RunnerError("workvm_volume", "missing")
    if len(named) > 1:
        raise RunnerError("workvm_unquota", "ambiguous")
    if not at(host, named[0].uuid, accounts.HOME_ROOT):
        raise RunnerError("workvm_unquota", "not_mounted")
    return named[0]


def allocated_bytes(host: Host, path: str) -> int:
    """The allocated blocks of everything under `path` (`du -sk -x`, one volume; module docstring, 1)."""
    code, text = _out(host.run([DU, "-sk", "-x", path], COPY_TIMEOUT))
    first = text.split()[0] if text.split() else ""
    if code != 0 or not first.isdigit():
        raise RunnerError("workvm_unquota", "du")
    return int(first) * 1024


def busy(host: Host, slot_accounts: Sequence[str]) -> list[str]:
    """The slot accounts that run a process (`pgrep -u`: 0 runs, 1 none; any other answer is an error)."""
    found: list[str] = []
    for name in slot_accounts:
        code = _out(host.run([PGREP, "-u", name], accounts.COMMAND_TIMEOUT))[0]
        if code == 0:
            found.append(name)
        elif code != 1:
            raise RunnerError("workvm_unquota", "pgrep")
    return found


def manifest(root: str) -> dict[str, tuple[object, ...]]:
    """Every entry below `root` on its own volume: kind, size, mode, owner, group, link target and, for a regular file,
    its SHA-256 - what a copy must reproduce exactly."""
    found: dict[str, tuple[object, ...]] = {}
    device = os.lstat(root).st_dev
    for top, dirs, files in os.walk(root):
        dirs[:] = [name for name in dirs if os.lstat(os.path.join(top, name)).st_dev == device]
        for name in [*dirs, *files]:
            path = os.path.join(top, name)
            info_ = os.lstat(path)
            relative = os.path.relpath(path, root)
            mode = stat.S_IMODE(info_.st_mode)
            if stat.S_ISLNK(info_.st_mode):
                found[relative] = ("link", os.readlink(path), info_.st_uid, info_.st_gid)
            elif stat.S_ISDIR(info_.st_mode):
                found[relative] = ("dir", mode, info_.st_uid, info_.st_gid)
            elif stat.S_ISREG(info_.st_mode):
                digest = hashlib.sha256()
                with open(path, "rb") as handle:
                    while chunk := handle.read(CHUNK):
                        digest.update(chunk)
                found[relative] = ("file", info_.st_size, mode, info_.st_uid, info_.st_gid, digest.hexdigest())
            else:
                found[relative] = ("other", stat.S_IFMT(info_.st_mode), mode, info_.st_uid, info_.st_gid)
    return found


def _files(root: str) -> list[tuple[str, os.stat_result]]:
    """Every regular file below `root` on its own volume, with its `lstat`."""
    found: list[tuple[str, os.stat_result]] = []
    device = os.lstat(root).st_dev
    for top, dirs, files in os.walk(root):
        dirs[:] = [name for name in dirs if os.lstat(os.path.join(top, name)).st_dev == device]
        for name in files:
            path = os.path.join(top, name)
            info_ = os.lstat(path)
            if stat.S_ISREG(info_.st_mode):
                found.append((os.path.relpath(path, root), info_))
    return found


def allocated(root: str) -> dict[str, int]:
    """The allocated bytes of every regular file below `root` (`st_blocks`), by its path relative to `root`."""
    return {relative: info_.st_blocks * 512 for relative, info_ in _files(root)}


def inflated(source: Mapping[str, int], copy: Mapping[str, int]) -> list[str]:
    """The copied files that hold more blocks than their source plus `SLACK_BYTES`: a hole written as zeros."""
    return sorted(path for path, size in copy.items() if size > source.get(path, 0) + SLACK_BYTES)


def resparse(source_root: str, copy_root: str, paths: Sequence[str]) -> None:
    """Write each copied file of `paths` again in place with only the data ranges of its source (`SEEK_DATA`,
    `SEEK_HOLE`): its holes stay holes. The copy keeps its inode - owner, mode, ACLs and extended attributes - and gets
    its source's times back; the source is only read."""
    for relative in paths:
        source_path, copy_path = os.path.join(source_root, relative), os.path.join(copy_root, relative)
        info_ = os.lstat(source_path)
        with open(source_path, "rb") as source, open(copy_path, "r+b") as copy:
            copy.truncate(0)
            offset = 0
            while offset < info_.st_size:
                try:
                    start = os.lseek(source.fileno(), offset, os.SEEK_DATA)
                except OSError as error:
                    if error.errno == errno.ENXIO:  # no data after `offset`: the rest is a hole
                        break
                    raise
                end = os.lseek(source.fileno(), start, os.SEEK_HOLE)
                source.seek(start)
                copy.seek(start)
                left = end - start
                while left > 0 and (chunk := source.read(min(CHUNK, left))):
                    copy.write(chunk)
                    left -= len(chunk)
                offset = end
            copy.truncate(info_.st_size)
        os.utime(copy_path, ns=(info_.st_atime_ns, info_.st_mtime_ns), follow_symlinks=False)


def sparse(host: Host) -> None:
    """The copy at `STAGE` as sparse as the homes (module docstring, 2); `sparse_lost` when it cannot be."""
    source = host.allocated(accounts.HOME_ROOT)
    lost = inflated(source, host.allocated(STAGE))
    if lost:
        host.resparse(accounts.HOME_ROOT, STAGE, lost)
        if inflated(source, host.allocated(STAGE)):
            raise RunnerError("workvm_unquota", "sparse_lost")  # the source still serves, untouched


def plan(host: Host, slot_accounts: Sequence[str]) -> Plan:
    """What `migrate` would do (module docstring, 1), read-only."""
    state = apfs(host)
    serving = source(host, state)
    if serving.quota == 0:
        return Plan("none", volume=serving, free=state.free)
    reasons: list[str] = []
    if state.named(NEW_NAME) or state.named(OLD_NAME) or host.read_file(JOURNAL) is not None:
        reasons.append("leftover")
    running = busy(host, slot_accounts)
    if running:
        reasons.append("busy:" + ",".join(running))
    needed = allocated_bytes(host, accounts.HOME_ROOT)
    if state.free < needed + MARGIN_BYTES:
        reasons.append("space")
    return Plan("blocked" if reasons else "ready", tuple(reasons), serving, needed, state.free)


def _must(host: Host, argv: Sequence[str], timeout: float = accounts.COMMAND_TIMEOUT) -> None:
    if _out(host.run(argv, timeout))[0] != 0:
        raise RunnerError("workvm_unquota", argv[1] if argv[0] == accounts.DISKUTIL else argv[0].rsplit("/", 1)[-1])


def _place(host: Host, uuid: str, name: str, path: str) -> None:
    """The volume `uuid` named `name` and mounted at `path`, each step only where the state differs (idempotent)."""
    current, mount = info(host, uuid)
    if current != name:
        if mount is not None:
            _must(host, [accounts.DISKUTIL, "unmount", uuid])
            mount = None
        _must(host, [accounts.DISKUTIL, "rename", uuid, name])
    if mount is not None and not volume.same_place(mount, path):
        _must(host, [accounts.DISKUTIL, "unmount", uuid])
        mount = None
    if mount is None:
        _must(host, ["/bin/mkdir", "-p", path])
        _must(host, [accounts.DISKUTIL, "mount", "-mountPoint", path, uuid])
    now, where = info(host, uuid)  # each step is checked, never assumed
    if now != name or where is None or not volume.same_place(where, path):
        raise RunnerError("workvm_unquota", "place")


def _away(host: Host, uuid: str) -> None:
    """The volume `uuid` out of `HOME_ROOT` (unmounted when it hangs there), so the other can be mounted."""
    mount = info(host, uuid)[1]
    if mount is not None and volume.same_place(mount, accounts.HOME_ROOT):
        _must(host, [accounts.DISKUTIL, "unmount", uuid])


def _swap(host: Host, old_uuid: str, new_uuid: str) -> None:
    _away(host, old_uuid)
    _place(host, old_uuid, OLD_NAME, KEPT)
    _away(host, new_uuid)
    _place(host, new_uuid, accounts.VOLUME_NAME, accounts.HOME_ROOT)
    host.repair()


def restore(host: Host, old_uuid: str, new_uuid: str) -> None:
    """The source serves again (module docstring, 3), from whatever step the swap reached."""
    _away(host, new_uuid)
    _place(host, new_uuid, NEW_NAME, STAGE)
    _away(host, old_uuid)
    _place(host, old_uuid, accounts.VOLUME_NAME, accounts.HOME_ROOT)
    host.repair()


def migrate(host: Host, slot_accounts: Sequence[str]) -> tuple[Plan, str]:
    """`run` (module docstring, 2): the plan must be `ready`; returns it and the serving volume's new UUID."""
    found = plan(host, slot_accounts)
    if found.action == "none":
        raise RunnerError("workvm_unquota", "none")
    if found.action != "ready":
        raise RunnerError("workvm_unquota", found.reasons[0].split(":", 1)[0])
    assert found.volume is not None
    old_uuid = found.volume.uuid
    state = apfs(host)
    for argv in (
        ["/bin/mkdir", "-p", STAGE],
        [accounts.DISKUTIL, "apfs", "addVolume", state.container, "APFS", NEW_NAME, "-mountpoint", STAGE],
        ["/usr/sbin/chown", "root:wheel", STAGE],
        ["/bin/chmod", "0755", STAGE],
    ):
        _must(host, argv)
    created = apfs(host).named(NEW_NAME)
    if len(created) != 1 or created[0].quota != 0 or not at(host, created[0].uuid, STAGE):
        raise RunnerError("workvm_unquota", "stage")
    new_uuid = created[0].uuid
    _must(host, [DITTO, accounts.HOME_ROOT, STAGE], COPY_TIMEOUT)
    sparse(host)
    if host.manifest(STAGE) != host.manifest(accounts.HOME_ROOT):
        raise RunnerError("workvm_unquota", "verify")  # the source still serves, untouched
    if busy(host, slot_accounts) or not at(host, old_uuid, accounts.HOME_ROOT):
        raise RunnerError("workvm_unquota", "busy")  # something changed during the copy: no swap
    host.write_file(JOURNAL, json.dumps({"old": old_uuid, "new": new_uuid}) + "\n", 0o600)
    try:
        _swap(host, old_uuid, new_uuid)
    except Exception as error:
        try:
            restore(host, old_uuid, new_uuid)
        except Exception:
            raise RunnerError("workvm_unquota", "restore_failed") from error
        raise RunnerError("workvm_unquota", "restored") from error
    return found, new_uuid


def journal(host: Host) -> tuple[str, str]:
    """The UUIDs of the last swap (`JOURNAL`)."""
    text = host.read_file(JOURNAL)
    if text is None:
        raise RunnerError("workvm_unquota", "nothing_to_roll_back")
    try:
        data = json.loads(text)
    except ValueError:
        raise RunnerError("workvm_unquota", "unreadable") from None
    if not isinstance(data, dict) or not all(isinstance(data.get(key), str) for key in ("old", "new")):
        raise RunnerError("workvm_unquota", "unreadable")
    return str(data["old"]), str(data["new"])


def rollback(host: Host, slot_accounts: Sequence[str]) -> str:
    """`rollback` (module docstring, 3); returns the serving volume's UUID."""
    old_uuid, new_uuid = journal(host)
    if busy(host, slot_accounts):
        raise RunnerError("workvm_unquota", "busy")
    restore(host, old_uuid, new_uuid)
    return old_uuid
