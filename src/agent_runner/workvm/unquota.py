"""`agent-runner workvm unquota`: the work VM homes from a volume with an APFS quota to one without (#1855).

Owner order of 2026-12-19: no aggregate disk quota of the work VMs; the hub allocates by the measured free space. A
volume made before (`diskutil apfs addVolume ... -quota`) keeps its quota: diskutil has no supported command that
removes or changes the quota of an existing volume, and macOS 27 changes none in place. So its content moves:

1. `plan` (the default, read-only): the volume, its quota, what it holds (its apparent bytes, `du -skA`, so a sparse VM
   disk counts with its full size, as a copy may write it), the container's free space, the slot accounts that still
   run processes, a volume left by an earlier run. It says `none` (no quota: nothing to do), `blocked` with every
   reason, or `ready`.
2. `run` (root): only when `ready` - no slot account runs a process (every work VM is stopped: a VM that runs would
   change its disk during the copy), the container holds the copy and `MARGIN_BYTES` beside it, no leftover volume.
   It adds the volume `NEW_NAME` without a quota at `STAGE`, copies the homes with `ditto` (owners, modes, ACLs and
   extended attributes kept), and checks the copy: the same number of entries and the same apparent bytes. A copy
   that does not check out stops here: the old volume was never touched and still serves at `HOME_ROOT`; the new one
   stays at `STAGE` for a look. Then it swaps them - the old volume is renamed `OLD_NAME` and mounted at `KEPT`, the
   new one is renamed `VOLUME_NAME` and mounted at `HOME_ROOT` - and makes the `fstab` entry name the new volume
   (`volume.repair`).
3. `rollback` (root): the swap back, while `OLD_NAME` exists and no slot account runs a process: the old volume serves
   at `HOME_ROOT` again, the new one is renamed `NEW_NAME` at `STAGE`. Data a work VM wrote after the swap stays on
   the new volume.

Nothing here deletes, erases or reformats a volume. The old volume stays as `OLD_NAME` until a person removes it with
`diskutil apfs deleteVolume` after checking the new one (runbook work-vms.md); until then its blocks stay used. After
`run` and after `rollback`, `workvm install` writes the sudoers rule again, which names the serving volume's UUID
(`volume.daemon_commands`).

macOS facts (verified = read in the man pages of macOS 27; assumed = not run on a device):
- verified (diskutil(8)): `apfs list -plist`, `apfs addVolume CONTAINER APFS NAME -mountpoint PATH`, `rename DEVICE
  NAME`, `unmount DEVICE`, `mount -mountPoint PATH DEVICE`; a device may be a volume's UUID. No verb removes a quota.
- verified (ditto(1)): `ditto SRC DST` copies the contents of SRC into DST and keeps ownership (as root), modes, ACLs
  and extended attributes.
- verified (du(1)): `-A` reports the apparent size of a file, not its allocated blocks.
- assumed: the keys `ContainerReference`, `CapacityFree`, `Volumes`, `Name`, `APFSVolumeUUID`, `CapacityQuota` and
  `CapacityInUse` of `diskutil apfs list -plist` (a missing key refuses: `workvm_unquota unreadable`).
"""

from __future__ import annotations

import plistlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from xml.parsers.expat import ExpatError

from agent_runner.errors import RunnerError
from agent_runner.workvm import accounts

Run = Callable[[Sequence[str], float], object]

NEW_NAME = accounts.VOLUME_NAME + "Open"
"""The new volume before the swap (and after a rollback)."""
OLD_NAME = accounts.VOLUME_NAME + "Quota"
"""The old volume after the swap: kept, never deleted here."""
STAGE = accounts.HOME_ROOT + ".open"
KEPT = accounts.HOME_ROOT + ".quota"
MARGIN_BYTES = 2**30
"""Free space the container keeps beside the copy."""
COPY_TIMEOUT = 12 * 3600.0
"""The longest the copy may take (hundreds of GiB of VM disks)."""
DU = "/usr/bin/du"
DITTO = "/usr/bin/ditto"
FIND = "/usr/bin/find"
PGREP = "/usr/bin/pgrep"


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
    volumes: dict[str, Volume] = field(default_factory=dict)


@dataclass(frozen=True)
class Plan:
    action: str
    """`none`, `blocked` or `ready`."""
    reasons: tuple[str, ...] = ()
    volume: Volume | None = None
    apparent: int = 0
    free: int = 0


def _out(result: object) -> tuple[int, str]:
    return int(getattr(result, "returncode", 1)), str(getattr(result, "stdout", ""))


def _int(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise RunnerError("workvm_unquota", "unreadable")
    return value


def apfs(run: Run) -> Apfs:
    """The container that holds `accounts.VOLUME_NAME` and its volumes (`diskutil apfs list -plist`)."""
    code, text = _out(run([accounts.DISKUTIL, "apfs", "list", "-plist"], accounts.COMMAND_TIMEOUT))
    if code != 0:
        raise RunnerError("workvm_unquota", "diskutil")
    try:
        data = plistlib.loads(text.encode())
    except (ValueError, ExpatError):
        raise RunnerError("workvm_unquota", "unreadable") from None
    containers = data.get("Containers") if isinstance(data, dict) else None
    if not isinstance(containers, list):
        raise RunnerError("workvm_unquota", "unreadable")
    for container in containers:
        if not isinstance(container, dict) or not isinstance(container.get("Volumes"), list):
            raise RunnerError("workvm_unquota", "unreadable")
        volumes: dict[str, Volume] = {}
        for entry in container["Volumes"]:
            if not isinstance(entry, dict) or not isinstance(entry.get("Name"), str):
                raise RunnerError("workvm_unquota", "unreadable")
            if entry["Name"] not in (accounts.VOLUME_NAME, NEW_NAME, OLD_NAME):
                continue
            uuid = entry.get("APFSVolumeUUID")
            if not isinstance(uuid, str) or not uuid:
                raise RunnerError("workvm_unquota", "unreadable")
            volumes[entry["Name"]] = Volume(
                entry["Name"], uuid, _int(entry.get("CapacityQuota", 0)), _int(entry.get("CapacityInUse"))
            )
        if volumes:
            reference = container.get("ContainerReference")
            if not isinstance(reference, str) or not reference:
                raise RunnerError("workvm_unquota", "unreadable")
            return Apfs(reference, _int(container.get("CapacityFree")), volumes)
    raise RunnerError("workvm_volume", "missing")


def apparent_bytes(run: Run, path: str) -> int:
    """The apparent size of everything under `path` (`du -skA`, one volume)."""
    code, text = _out(run([DU, "-skA", "-x", path], COPY_TIMEOUT))
    first = text.split()[0] if text.split() else ""
    if code != 0 or not first.isdigit():
        raise RunnerError("workvm_unquota", "du")
    return int(first) * 1024


def entries(run: Run, path: str) -> int:
    """The number of entries under `path` on its own volume (`find -x`)."""
    code, text = _out(run([FIND, "-x", path], COPY_TIMEOUT))
    if code != 0:
        raise RunnerError("workvm_unquota", "find")
    return len(text.splitlines())


def busy(run: Run, accounts_: Sequence[str]) -> list[str]:
    """The slot accounts that run a process (`pgrep -u`: exit 0 when one runs)."""
    return [name for name in accounts_ if _out(run([PGREP, "-u", name], accounts.COMMAND_TIMEOUT))[0] == 0]


def plan(run: Run, slot_accounts: Sequence[str]) -> Plan:
    """What `run` would do (module docstring, 1), read-only."""
    found = apfs(run)
    serving = found.volumes.get(accounts.VOLUME_NAME)
    if serving is None:
        raise RunnerError("workvm_volume", "missing")
    if serving.quota == 0:
        return Plan("none", volume=serving, free=found.free)
    reasons: list[str] = []
    if NEW_NAME in found.volumes or OLD_NAME in found.volumes:
        reasons.append("leftover")
    running = busy(run, slot_accounts)
    if running:
        reasons.append("busy:" + ",".join(running))
    apparent = apparent_bytes(run, accounts.HOME_ROOT)
    if found.free < apparent + MARGIN_BYTES:
        reasons.append("space")
    return Plan("blocked" if reasons else "ready", tuple(reasons), serving, apparent, found.free)


def _all(run: Run, commands: Sequence[Sequence[str]], timeout: float = accounts.COMMAND_TIMEOUT) -> None:
    for argv in commands:
        if _out(run(argv, timeout))[0] != 0:
            raise RunnerError("workvm_unquota", argv[1] if argv[0] == accounts.DISKUTIL else argv[0].rsplit("/", 1)[-1])


def swap_commands(old_uuid: str, new_uuid: str) -> list[list[str]]:
    """The old volume to `OLD_NAME` at `KEPT`, the new one to `VOLUME_NAME` at `HOME_ROOT`."""
    d = accounts.DISKUTIL
    return [
        [d, "unmount", old_uuid],
        [d, "rename", old_uuid, OLD_NAME],
        [d, "unmount", new_uuid],
        [d, "rename", new_uuid, accounts.VOLUME_NAME],
        [d, "mount", "-mountPoint", accounts.HOME_ROOT, new_uuid],
        ["/bin/mkdir", "-p", KEPT],
        [d, "mount", "-mountPoint", KEPT, old_uuid],
    ]


def rollback_commands(old_uuid: str, new_uuid: str) -> list[list[str]]:
    """The swap back: the old volume serves at `HOME_ROOT` again, the new one stays as `NEW_NAME` at `STAGE`."""
    d = accounts.DISKUTIL
    return [
        [d, "unmount", new_uuid],
        [d, "rename", new_uuid, NEW_NAME],
        [d, "unmount", old_uuid],
        [d, "rename", old_uuid, accounts.VOLUME_NAME],
        [d, "mount", "-mountPoint", accounts.HOME_ROOT, old_uuid],
        ["/bin/mkdir", "-p", STAGE],
        [d, "mount", "-mountPoint", STAGE, new_uuid],
    ]


def migrate(run: Run, slot_accounts: Sequence[str], repair: Callable[[], object]) -> tuple[Plan, str]:
    """`run` (module docstring, 2): the plan must be `ready`; returns it and the serving volume's new UUID."""
    found = plan(run, slot_accounts)
    if found.action == "none":
        raise RunnerError("workvm_unquota", "none")
    if found.action != "ready":
        raise RunnerError("workvm_unquota", found.reasons[0].split(":", 1)[0])
    state = apfs(run)
    _all(
        run,
        [
            ["/bin/mkdir", "-p", STAGE],
            [accounts.DISKUTIL, "apfs", "addVolume", state.container, "APFS", NEW_NAME, "-mountpoint", STAGE],
            ["/usr/sbin/chown", "root:wheel", STAGE],
            ["/bin/chmod", "0755", STAGE],
        ],
    )
    _all(run, [[DITTO, accounts.HOME_ROOT, STAGE]], COPY_TIMEOUT)
    copied = (entries(run, STAGE) - 1, apparent_bytes(run, STAGE))
    if copied != (entries(run, accounts.HOME_ROOT) - 1, apparent_bytes(run, accounts.HOME_ROOT)):
        raise RunnerError("workvm_unquota", "verify")  # the old volume still serves, untouched
    new = apfs(run).volumes.get(NEW_NAME)
    if new is None or new.quota != 0:
        raise RunnerError("workvm_unquota", "verify")
    assert found.volume is not None
    _all(run, swap_commands(found.volume.uuid, new.uuid))
    repair()
    return found, new.uuid


def rollback(run: Run, slot_accounts: Sequence[str], repair: Callable[[], object]) -> str:
    """`rollback` (module docstring, 3); returns the serving volume's UUID."""
    state = apfs(run)
    old, new = state.volumes.get(OLD_NAME), state.volumes.get(accounts.VOLUME_NAME)
    if old is None or new is None:
        raise RunnerError("workvm_unquota", "nothing_to_roll_back")
    running = busy(run, slot_accounts)
    if running:
        raise RunnerError("workvm_unquota", "busy")
    _all(run, rollback_commands(old.uuid, new.uuid))
    repair()
    return old.uuid
