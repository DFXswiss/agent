"""Why a work start waits, as the hub names it to its caller (ML-16 of docs/platform/runner-host-inventory.md,
contracts/changes/ML-16-WORK-START-HELD-BACK.md).

A judgement of `agent_hub.capacity.starts` that gives a work or CI start no grant on its caller's device records its
reason on the ticket (`hub.work_start.reason`, `starts.REASONS`). Until ML-16 the answer said only `waiting`: the device
logged `held_back=none` from its own queue and the session read "Waiting for central VM assignment", while the ticket
waited for the disk. The answer `waiting` of a judgement now carries the added field `held_back`: the hub's reason,
the figures of disk, memory and cores the hub holds of the caller's device for this start, which of them fall short,
and one sentence for the session. The device passes it on and judges nothing (rule E-76): it writes the reason as
`held_back` into its log line and shows the sentence to the session. A work VM placed on any device (ML-18,
`agent_hub.workplace.store.dispatch`) waits with the same field: its reason was judged over every eligible device of the
workgroup (`ANYWHERE`), its figures are still the caller's.

Nothing here reads the database (ADR-1191: the work start stays within its statements): the capacity is the one the
judgement read (`room.device`), and the disk reservations are the ones the judgement read already (`disk.Reads`, read
once per device and call).

The figures of a ticket's last judgement stay on the ticket (`hub.work_start.held`, `kept`), written by the statement
that writes its reason, so a session of the workgroup can read afterwards why a start got no VM
(`agent_hub.analysis.starts`).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from psycopg.types.json import Jsonb

from agent_hub.capacity import disk
from agent_hub.crypto.encoding import format_time
from agent_hub.scheduler.core import Capacity

MESSAGE_MAX = 400
"""The longest sentence of `held_back` (as `message` of the answer `impossible`)."""

TEXTS = {
    "turn": "an older start of this device goes first",
    "busy": "the work VM starts granted on this device hold it or the memory this one needs",
    "disk": "the disk of this device does not hold the VM now",
    "refused": "this device refused the hub's grant for lack of room",
    "moving": "its task moves to a device with room",
    "ineligible": "no device of the workgroup may take it now",
}
"""What each reason of `starts.REASONS` (and `moving`) means for the session; an unknown reason is named as it is."""

ANYWHERE = {
    "busy": (
        "each device of the workgroup that may take it and holds its disk now is offline, on an old runner, unpaid,"
        " without a fresh load score, failing its starts or held back by its open grants, its CPU or its memory"
    ),
    "disk": "no device of the workgroup that may take it has reported room for its disk now",
    "refused": (
        "only a device that a short while ago refused its placement or let its placement lease expire before the VM"
        " started could take it"
    ),
    "ineligible": "no device of the workgroup takes part in placed work VMs of this size, or this device takes no part",
}
"""What a reason means for a work VM placed on any device (`agent_hub.workplace.store.admit`), true to how it judges:
`busy` - a device that may take it holds the disk (`disk.judge` FITS), but each such device is left out by the order of
a decision (`store.ranked`: offline or paused, below the minimum runner version, an unpaid platform device, no fresh
load score, repeated start failures beside a device without) or by `starts._offering`, `cpu_short` or `room.has_room`;
`disk` - no device that may take it holds the disk now by its reported figures, missing or incomplete ones included;
`refused` - only a device left out within `store.REFUSAL_HOLD` after it refused the ticket's placement or the
placement's lease expired before the VM started (`store.settle` ends it `lost` and gives the open ticket's grant back;
a running VM that is lost leaves its ticket closed, which `admit` never judges) could;
`ineligible` - no device of the workgroup that takes part (`store.eligible`: the organization, `work.placed`, the
runner version, a known class) offers the size, or the caller itself takes no part, which leaves every device out. The
sentence of the caller's device alone (`TEXTS`) would misname each of them; `turn` (an older due start of the caller)
reads the same on both paths."""

NEVER_HERE = "the VM needs more disk than this device ever gives a work VM, so it waits for a device that can hold it"
"""The reason `disk` where the caller's device can never hold the disk (`disk.NEVER`: the need above its `MAX`) and the
start waits for another device: its free figure may hold the need all the same, and no measurement ends this wait."""

AGAIN = "the disk figures of this device are being measured again before the hub judges it"
"""The reason `disk` where the free disk the hub names holds the need: `disk.judge` waited without a measured shortfall
- its figures changed between the reads of the figures and of the reservations (`Reserved.measured`, a heartbeat in
between), or an image build's promise lies beside figures that are not measured - and the next judgement reads both
again; "does not hold the VM" would contradict the figures of the same sentence."""

ELSEWHERE = " Another device had room, but this start is not placed there."
"""The end of the sentence where another device had room for a start that may take only its caller's device: the wait is
no lack of room in the fleet. The refusal after such a wait says the same (`starts.waited`)."""

DISK, MEMORY, CORES = "disk", "memory", "cores"
RESOURCES = (DISK, MEMORY, CORES)
"""The figures of `held_back`, in the order the sentence names them."""


def disk_free_mib(capacity: Capacity, reserved: disk.Reserved) -> int | None:
    """The disk a new work VM may still be promised on the device, as `disk.judge` weighs it: the binding room of its
    measured volumes less their reserve and what the hub granted there since (`reserved`), or the room an older runner
    reports (`ROOM`) with what a start takes back by itself (`RECLAIM`); None while it reports neither or incomplete
    figures (`disk.incomplete`). Never below 0."""
    figures = capacity.optional
    room = disk.binding_room_mib(
        figures, work=True, reserved_container_mib=reserved.container_mib, reserved_work_mib=reserved.work_mib
    )
    if room is None:
        if any(key in figures for key in disk.MEASURED) or disk.ROOM not in figures:
            return None
        room = figures[disk.ROOM] + figures.get(disk.RECLAIM, 0)
    return max(room, 0)


def _gib(mib: int | None) -> str:
    return "not reported" if mib is None else f"{mib / 1024:.1f} GiB"


def _why(
    reason: str, figures: Mapping[str, int], *, clone: int, disk_free: int | None, disk_need: int, anywhere: bool
) -> str:
    """The sentence of `reason` (`held_back`): `clone` is the disk of the VM on the caller, which can never hold it
    above its `MAX` (as `disk.judge` answers `NEVER`)."""
    if anywhere:
        return ANYWHERE.get(reason) or TEXTS.get(reason, f"the reason {reason}")
    if reason == "disk" and disk.MAX in figures and clone > figures[disk.MAX]:
        return NEVER_HERE
    if reason == "disk" and disk_free is not None and disk_free >= disk_need:
        return AGAIN
    return TEXTS.get(reason, f"the reason {reason}")


def held_back(
    reason: str,
    capacity: Capacity | None,
    *,
    cpus: int,
    memory_mib: int,
    disk_mib: int,
    reserved: disk.Reserved = disk.NONE,
    anywhere: bool = False,
    elsewhere: bool = False,
) -> dict[str, Any]:
    """The field `held_back` of a `waiting` answer (module docstring) for a start of `cpus` cores whose class gives it
    `memory_mib` of RAM and `disk_mib` of disk, on a caller with `capacity` and the disk `reserved` there since its
    measurement. `short` names the resources whose figure is below the need: the disk also whenever the hub's reason
    is `disk` (incomplete figures wait for the disk as well, `disk.judge_measured`). A `disk` wait whose free figure
    holds the need says that the figures are being measured again (`AGAIN`), unless the caller can never hold the disk
    (`NEVER_HERE`). `anywhere`: a work VM placed on any device (`ANYWHERE`), whose `disk` wait says nothing of the
    caller's measurement. `elsewhere`: the judgement found room for the start on another device (`starts`, "Room
    elsewhere"), so the sentence ends with `ELSEWHERE`. `capacity` None: the judgement read no figures of the caller (a
    placed start that waits its `turn`, or a caller that is no candidate of its workgroup), so every figure of the
    caller is null."""
    figures: Mapping[str, int] = {} if capacity is None else capacity.optional
    clone = disk_mib if capacity is None else disk.clone_mib(capacity, disk_mib)
    disk_need = disk.start_mib(clone) if capacity is None else disk.weighed_mib(capacity, disk_mib)
    disk_free = None if capacity is None else disk_free_mib(capacity, reserved)
    memory_free = None if capacity is None or capacity.measured_ram_mib is None else capacity.host_free_mib
    cores = figures.get("cpus")
    short = [
        name
        for name, below in (
            (DISK, reason == "disk" or (disk_free is not None and disk_free < disk_need)),
            (MEMORY, memory_free is not None and memory_free < memory_mib),
            (CORES, cores is not None and cores < cpus),
        )
        if below
    ]
    why = _why(reason, figures, clone=clone, disk_free=disk_free, disk_need=disk_need, anywhere=anywhere)
    message = f"Waiting for central VM assignment: {why}."
    if capacity is None:
        message += f" The VM needs {_gib(disk_need)} of disk, {_gib(memory_mib)} of memory and {cpus} cores."
    else:
        message += (
            f" This device has {_gib(disk_free)} of disk free for {_gib(disk_need)} needed, {_gib(memory_free)} of"
            f" memory free for {_gib(memory_mib)} needed, and {'an unreported number of' if cores is None else cores}"
            f" cores for {cpus} asked."
        )
    if elsewhere:
        message += ELSEWHERE
    return {
        "reason": reason,
        "short": short,
        DISK: {"need_mib": disk_need, "free_mib": disk_free},
        MEMORY: {"need_mib": memory_mib, "free_mib": memory_free},
        CORES: {"need": cpus, "device": cores},
        "message": message[:MESSAGE_MAX],
    }


def kept(found: Mapping[str, Any], now: datetime) -> Jsonb:
    """What the ticket keeps of `held_back`'s answer `found` of the judgement at `now` (`hub.work_start.held`): the
    reason it belongs to, the time and the figures, never the sentence. A reader shows them only while the ticket still
    has that reason: a later reason without a judgement of its own (a refusal of the device) has no figures."""
    return Jsonb({"at": format_time(now), "reason": found["reason"], **{name: found[name] for name in RESOURCES}})
