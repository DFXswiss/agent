"""What a device's disk holds that nobody uses, for the platform overview (`storage_notice` of a device of
`GET /v1/platform/fleet`, 03-api.md section 4.11; contracts/changes/STORAGE-NOTICE.md).

A stopped outdated workgroup VM keeps its disk and the golden it was cloned from until its last hold ends (ADR-093
section 1). The device reports each hold with `since` (`hub.vm.upgrade`) and each VM's written blocks in its samples.
The hub alone decides from when a hold is worth a look (`HELD_SECONDS`, rule E-76) and tells the device the same figure
(`agent_hub.vmswitch.decisions`), so `agent-runner doctor` judges by it. A notice releases nothing: unsaved work is
never deleted for room (rule E-66). A VM set aside after a failed restart reports the hold `set_aside` (HOT-34; ADR-093
addendum PR-5895), so it and its golden count here as well.

Both figures are computed while the background pass builds the overview; no request computes them (KONZEPT E-101).
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any

from agent_hub import vm_size
from agent_hub.crypto.encoding import format_time
from agent_hub.images.store import DEVICE_FEATURE
from agent_hub.scheduler import diskroom, occupancy

HELD_SECONDS = 86_400
"""How long a cause may hold a stopped outdated VM before the device is named: a day, far above the time a child
session, a checkpoint or a switch of a working device takes, and early enough to act before the disk is full."""
STOPPED = "stopped"
MIB = 1024 * 1024
Held = tuple[Iterable[Mapping[str, Any]], int | None]
"""One stopped VM: its holds (`vm_upgrade_hold`) and the bytes its newest sample names, None without them."""


def held_vms(vms: Iterable[Held], now: datetime) -> dict[str, Any] | None:
    """The stopped VMs a cause has held for longer than `HELD_SECONDS`: their number, the bytes of those measured (None
    while none is), and per cause the number of VMs and the oldest `since`. A cause that is younger is not counted, so a
    VM held anew each hour is none of them. None without such a VM."""
    before = now - timedelta(seconds=HELD_SECONDS)
    count = 0
    sizes: list[int] = []
    causes: dict[str, tuple[int, datetime]] = {}
    for holds, size in vms:
        oldest: dict[str, datetime] = {}
        for hold in holds:
            since = datetime.fromisoformat(hold["since"])
            if since <= before:
                oldest[hold["reason"]] = min(since, oldest.get(hold["reason"], since))
        if not oldest:
            continue
        count += 1
        if size is not None:
            sizes.append(size)
        for reason, since in oldest.items():
            known, first = causes.get(reason, (0, since))
            causes[reason] = (known + 1, min(first, since))
    if count == 0:
        return None
    ordered = sorted(causes.items(), key=lambda item: (-item[1][0], item[0]))
    return {
        "count": count,
        "bytes": sum(sizes) if sizes else None,
        "after_seconds": HELD_SECONDS,
        "reasons": [
            {"reason": reason, "count": number, "since": format_time(since)} for reason, (number, since) in ordered
        ],
    }


def takes_builds(kind: str, features: Collection[str] | None) -> bool:
    """Whether the hub ever places the build of an image on a device of `kind` that announced `features`: a platform
    device with `agent_hub.images.store.DEVICE_FEATURE` (`agent_hub.centralbuilds.store.ANNOUNCED`), while the hub
    places builds (`agent_hub.scheduler.occupancy.counting_images`, the switch `central_images`). A golden a device
    builds by itself is not the hub's to place: `agent-runner doctor` judges its room (`disk_room`)."""
    return occupancy.counting_images() and kind == "platform" and DEVICE_FEATURE in (features or ())


def build_mib(figures: Mapping[str, Any], vm_class: str | None) -> int:
    """The disk in MiB the build of an image takes on a device of `vm_class`, by the rule that places one there
    (`agent_hub.centralbuilds.store.ranked_device` with the default size of an order, `agent_hub.images.store`): the
    whole disk of a VM of `vm_size.DEFAULT_CPUS` cores and at least the clone base the device reports, never only what a
    start is charged. 0 for a device without a class or of one that offers no such VM: no build is placed there. Which
    devices take builds at all says `takes_builds`."""
    if vm_size.default_cpus(vm_class) is None:
        return 0
    return max(vm_size.disk_gib(vm_size.DEFAULT_CPUS, str(vm_class)) * 1024, int(figures.get(diskroom.BASE, 0)))


def low_disk(figures: Mapping[str, Any], vm_class: str | None, *, builds: bool) -> dict[str, Any] | None:
    """The volume of a device's `capacity` whose free space beside its reserve no longer holds the larger of two needs:
    one more VM start (`agent_hub.scheduler.diskroom`: the rule every placement and the device's own last check use)
    and, on a device that takes `builds` (`takes_builds`), the build of the next image (`build_mib`). Its free bytes,
    the need that is not met - `start`, or `build` where a start still fits - and the free bytes that need takes. None
    while every need fits, and for a device that reports no measured figures."""
    rooms = diskroom.volume_rooms(figures, work=True)
    if rooms is None:
        return None
    volume = min(rooms, key=lambda name: rooms[name])
    room = rooms[volume]
    needs = {"start": diskroom.START_MIB, "build": build_mib(figures, vm_class) if builds else 0}
    need = next((name for name, size in needs.items() if room < size), None)
    if need is None:
        return None
    free = int(figures[diskroom.CONTAINER_FREE if volume == "container" else diskroom.WORK_FREE])
    return {"need": need, "free_bytes": free * MIB, "needed_bytes": (free - room + needs[need]) * MIB}


def notice(
    figures: Mapping[str, Any], vm_class: str | None, vms: Iterable[Held], now: datetime, *, builds: bool
) -> dict[str, Any] | None:
    """`storage_notice` of one device of `vm_class` that takes `builds` or not (`takes_builds`): `held_vms` and
    `low_disk`, None when neither is there."""
    held, low = held_vms(vms, now), low_disk(figures, vm_class, builds=builds)
    return None if held is None and low is None else {"held_vms": held, "low_disk": low}
