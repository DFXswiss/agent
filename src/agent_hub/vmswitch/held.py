"""What a device's disk holds that nobody uses, for the platform overview (`storage_notice` of a device of
`GET /v1/platform/fleet`, 03-api.md section 4.11; contracts/changes/STORAGE-NOTICE.md).

A stopped outdated workgroup VM keeps its disk and the golden it was cloned from until its last hold ends (ADR-093
section 1). The device reports each hold with `since` (`hub.vm.upgrade`) and each VM's written blocks in its samples.
The hub alone decides from when a hold is worth a look (`HELD_SECONDS`, rule E-76) and tells the device the same figure
(`agent_hub.vmswitch.decisions`), so `agent-runner doctor` judges by it. A notice releases nothing: unsaved work is
never deleted for room (rule E-66).

Both figures are computed while the background pass builds the overview; no request computes them (KONZEPT E-101).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any

from agent_hub.crypto.encoding import format_time
from agent_hub.scheduler import diskroom

HELD_SECONDS = 86_400
"""How long a cause may hold a stopped outdated VM before the device is named: a day, far above the time a child
session, a checkpoint or a switch of a working device takes, and well below the four and seven days measured on
2026-12-31."""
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


def low_disk(figures: Mapping[str, Any]) -> dict[str, int] | None:
    """The volume of a device's `capacity` whose free space no longer holds one more VM start beside its reserve
    (`agent_hub.scheduler.diskroom`: the rule every placement and the device's own last check use, so also the VM a new
    golden needs): its free bytes and the free bytes a start needs. None while one fits, and for a device that reports
    no measured figures."""
    rooms = diskroom.volume_rooms(figures, work=True)
    if rooms is None:
        return None
    volume = min(rooms, key=lambda name: rooms[name])
    if rooms[volume] >= diskroom.START_MIB:
        return None
    free = int(figures[diskroom.CONTAINER_FREE if volume == "container" else diskroom.WORK_FREE])
    return {"free_bytes": free * MIB, "needed_bytes": (free - rooms[volume] + diskroom.START_MIB) * MIB}


def notice(figures: Mapping[str, Any], vms: Iterable[Held], now: datetime) -> dict[str, Any] | None:
    """`storage_notice` of one device: `held_vms` and `low_disk`, None when neither is there."""
    held, low = held_vms(vms, now), low_disk(figures)
    return None if held is None and low is None else {"held_vms": held, "low_disk": low}
