"""The checks `stopped_vms` and `disk_room` of `agent-runner doctor` (05-runner.md section 1.2): what the disk of the
device holds for stopped outdated VMs, and whether it still takes a VM start and the build of a golden.

- `stopped_vms`: the stopped VMs a cause of the golden switch holds (`runner.golden_switch_hold`, ADR-093 section 1). Ok
  `none` without one and ok `held` while no cause is older than the hub's figure (`decisions.vm_held_warn_s`); warn
  `held_too_long` otherwise; warn `after_unknown` while VMs are held and the hub sent no figure (an older hub, or no
  device state yet): the device has none of its own (rule E-76). Warn `unknown` when the store cannot be read. Value
  `vms=<n>,bytes=<n|unknown>,after_s=<n|unknown>`, then per cause `<reason>=<VMs>,<reason>_since=<oldest time>`, then
  `goldens=<n>,golden_bytes=<n>`, the goldens only these VMs keep. With `held_too_long` the value counts the causes
  older than the figure alone. `bytes` are the allocated blocks of the VMs' instance directories; a clone shares blocks
  with its golden, so a deletion gives back at most that much.
- `disk_room`: ok `room` while the measured room (`vm.diskfit.Figures.room_mib`) takes the larger of two needs, warn
  `low` when it does not. Value `free_mib=<n>,room_mib=<n>,needed_mib=<n>,build_mib=<n>`; the need above `room_mib` is
  the one that is not met:
  - `needed_mib`, one more VM start: without it neither a new VM nor the one that replaces a VM of an older golden is
    made (`vm.golden_switch_failed`, `vm.golden_replace_failed`). It is the figure of the device's last check before a
    start (`vm.diskfit.START_GIB`), which the hub places by as well.
  - `build_mib`, the build of a golden on this device: the disk `agent-runner image build` gives its VM
    (`vm.golden.BUILD_DISK_GIB`), counted whole, because a build fills its disk (as the hub counts its image builds,
    `agent_hub.capacity.disk.judge_measured`).
  Neither is a figure of this check. Warn `unreadable` when the volume cannot be measured.

Both only report. A hold ends as ADR-093 says; unsaved work (`workspace_incomplete`) is never deleted for room.
"""

from __future__ import annotations

import os
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_runner.vm import diskfit, guest_stand
from agent_runner.vm import golden as golden_module
from agent_runner.vm.capacity import allocated_bytes

AFTER_FIELD = "vm_held_warn_s"
"""The hub's decision `stopped_vms` judges by (`agent_runner.decisions.LEAVES`)."""
STOPPED_VMS = "stopped_vms"
DISK_ROOM = "disk_room"
NEEDED_MIB = diskfit.START_GIB * 1024
"""The room one VM start is charged, on the device and in the hub."""
BUILD_MIB = golden_module.BUILD_DISK_GIB * 1024
"""The room the build of a golden takes on this device."""
_HELD = (
    "SELECT v.id, v.lima_name, v.golden_version, h.reason, min(h.since) FROM runner.vm v"
    " JOIN runner.golden_switch_hold h ON h.vm_id = v.id WHERE v.state = 'stopped'"
    " GROUP BY v.id, v.lima_name, v.golden_version, h.reason ORDER BY v.id, h.reason"
)


@dataclass(frozen=True)
class HeldVm:
    """A stopped VM the golden switch may not replace: since when each cause holds it, and its blocks on disk."""

    vm_id: str
    golden_version: str
    causes: tuple[tuple[str, datetime], ...]
    bytes: int | None

    def older(self, now: datetime, after_s: int) -> HeldVm:
        """The VM with only the causes older than `after_s` seconds."""
        kept = tuple((reason, since) for reason, since in self.causes if (now - since).total_seconds() >= after_s)
        return HeldVm(self.vm_id, self.golden_version, kept, self.bytes)


def read_held(conn: Any, lima_home: Path) -> list[HeldVm]:
    """The held stopped VMs of the store (`conn`: a synchronous psycopg connection), each measured once."""
    causes: dict[tuple[str, str, str], list[tuple[str, datetime]]] = {}
    for vm_id, name, golden, reason, since in conn.execute(_HELD).fetchall():
        causes.setdefault((str(vm_id), str(name), str(golden)), []).append((str(reason), since))
    return [
        HeldVm(vm_id, golden, tuple(found), allocated_bytes(lima_home / name))
        for (vm_id, name, golden), found in causes.items()
    ]


def only_kept_by(held: Iterable[HeldVm], goldens: Iterable[guest_stand.GoldenUse]) -> list[guest_stand.GoldenUse]:
    """The goldens that would be unused without the VMs `held`: not the current one, not being built, and named by no
    other VM."""
    mine = Counter(vm.golden_version for vm in held)
    return [
        use
        for use in goldens
        if not use.current and use.state not in ("building", "unknown") and use.vms == mine[use.version] > 0
    ]


def _time(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _value(held: Sequence[HeldVm], goldens: Iterable[guest_stand.GoldenUse], after_s: int | None) -> str:
    known = [vm.bytes for vm in held if vm.bytes is not None]
    parts = [
        f"vms={len(held)}",
        f"bytes={sum(known) if known else 'unknown'}",
        f"after_s={'unknown' if after_s is None else after_s}",
    ]
    since: dict[str, list[datetime]] = {}
    for vm in held:
        for reason, moment in vm.causes:
            since.setdefault(reason, []).append(moment)
    for reason, moments in sorted(since.items(), key=lambda item: (-len(item[1]), item[0])):
        parts.append(f"{reason}={len(moments)},{reason}_since={_time(min(moments))}")
    kept = only_kept_by(held, goldens)
    parts.append(f"goldens={len(kept)},golden_bytes={sum(use.bytes or 0 for use in kept)}")
    return ",".join(parts)


def stopped_vms(
    held: Sequence[HeldVm], goldens: Sequence[guest_stand.GoldenUse], after_s: int | None, now: datetime
) -> tuple[bool, str, str | None]:
    """`stopped_vms` (module docstring): whether it is ok, the detail and the value; `after_s` is the hub's figure, None
    while it sent none."""
    if not held:
        return True, "none", None
    if after_s is None:
        return False, "after_unknown", _value(held, goldens, None)
    long = [vm for vm in (found.older(now, after_s) for found in held) if vm.causes]
    if long:
        return False, "held_too_long", _value(long, goldens, after_s)
    return True, "held", _value(held, goldens, after_s)


def disk_room(figures: diskfit.Figures | None) -> tuple[bool, str, str | None]:
    """`disk_room` (module docstring): whether it is ok, the detail and the value."""
    if figures is None:
        return False, "unreadable", None
    room = figures.room_mib()
    free = figures.container_free_mib
    if figures.work_free_mib is not None:
        free = min(free, figures.work_free_mib)
    value = f"free_mib={free},room_mib={room},needed_mib={NEEDED_MIB},build_mib={BUILD_MIB}"
    return (True, "room", value) if room >= max(NEEDED_MIB, BUILD_MIB) else (False, "low", value)


def measure(lima_home: Path, mounted: Callable[[str], bool] = os.path.ismount) -> diskfit.Figures | None:
    """The free space the daemon measures for its own check (`workvm.service.disk_measured_of`): of the container that
    holds `lima_home` (its nearest directory that exists) and of the work volume while it has a limit of its own. The
    VMs being started are the daemon's knowledge and are not in it."""
    from agent_runner.workvm import accounts, service  # noqa: PLC0415 - the daemon's area, only here

    home = next((path for path in (lima_home, *lima_home.parents) if path.exists()), lima_home)
    container = service.volume_bytes(str(home))
    work = service.volume_bytes(accounts.HOME_ROOT) if mounted(accounts.HOME_ROOT) else None
    limited = service.work_volume_limited(container, work)
    return diskfit.figures(
        None if container is None else container[1],
        work[1] if limited and work is not None else None,
        (),
        None if container is None else container[0],
    )
