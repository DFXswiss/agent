"""Where a handed test run or CI check runs (ADR-631 sections 1 and 8).

The terms short and room are those of ADR-626, as ADR-631 section 1 requires; this module reuses the scheduler's
functions for them and repeats none of their bounds:

- The source device is **short** (`short`) while it is over its bound in ADR-626's terms - its CPU load with its starts
  in flight over the admission's bound (`agent_hub.scheduler.core.Candidate.cpu_over`, the starts from
  `agent_hub.scheduler.load.starting`) or short of memory (`Capacity.memory_short`) - and its VM start queue (VM-QUEUE,
  fresh by `agent_hub.scheduler.load.fresh_queues`) holds a start of the run's kinds that had waited longer than
  `agent_hub.scheduler.core.WORK_WAIT_SECONDS` when the device sampled it (`agent_hub.scheduler.load.work_waits`; a test
  run waits behind work starts, `load.WORK_KINDS`, a CI check behind work and CI starts, `CI_KINDS`).
- A device **has room** for a run that needs `need_mib` (the RAM of the run's VM the runner named) when it is one of the
  scheduler's candidates for the task without the source device (`agent_hub.scheduler.load.elsewhere`: the pin, the
  keys of the task's workgroup scope, the owner's credential key, the credit, an organization's own devices only for a
  task of such a device; each candidate is tested, in scheduler order), it is not short of memory, its CPU headroom with
  its starts in flight (`Candidate.cpu_headroom_pct`) is at least one headroom step of ADR-626
  (`agent_hub.scheduler.core.CPU_STEP_PCT`) - a runner that reports no load counts as on its bound and has none - and
  its free RAM (`Capacity.host_free_mib`, which already subtracts the work VMs waiting in its queue) covers `need_mib`
  plus everything **booked** on it (`agent_hub.capacity.room.booked_mib`: the moves and the children booked there, and
  `booked_mib` of this module): every test run handed to it that has not started
  (`hub.operation.handed_to`, state `accepted`) and every CI check handed to it that has not started
  (`hub.ci_handover`, state `booked`) - and one that started (`executing`, `running`) until a heartbeat or connect of
  the device came at least `SAMPLE` after its start (`hub.device_presence.last_heartbeat_at`, which both write):
  before, its VM is in no capacity sample the hub has.
- A CI check is handed only to a device that announced a CI area (feature `ci.checks` of `hub.device.features`,
  `agent_hub.device.features.CI_CHECKS`): a device without one would bounce it at once.

`plan` computes the candidates with room before any booking and needs no lock; `pick` re-reads the bookings and takes
the first candidate that still has room. The caller of `pick` holds the global audit lock (`AUDIT_LOCK`) and writes the
booking in the same transaction, so no hub process books the same room twice (ADR-631 section 1).

The bookings are one sum for every writer (ADR-631 section 1): `pick` reads `agent_hub.capacity.room.booked_mib`, which
adds the open release marks and moved sessions without a VM there (implementation step 3), the children placed there
(`agent_hub.operations.placement.booked_mib`, step 4) and this module's `booked_mib`; a move and a child placement
read the same sum, so none of them counts a room another one booked.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.capacity import room as capacity_room
from agent_hub.device.access import DeviceView
from agent_hub.device.features import CI_CHECKS
from agent_hub.placement import service as placement
from agent_hub.scheduler import load
from agent_hub.scheduler.core import CPU_STEP_PCT, Candidate, Capacity, ranked
from agent_hub.sessions.taskstate import TaskRow

Connection = psycopg.Connection[Any]
CI_KINDS = frozenset({load.WORK, "ci"})
"""The VM starts a CI check waits behind (VM-QUEUE kinds; a test run waits behind `work` only)."""
HINT_MIB = 32768
"""The RAM of the largest CI size (`xlarge`, `agent_runner.workvm.manager.SIZES`): a device with room for the hint
`handover_room` takes a check of every size."""
SAMPLE = timedelta(seconds=15)
"""The heartbeat interval of a runner, which carries its capacity sample (03-api.md section 6.2): a handed run or
check that started stays booked until a sample came this long after its start (module docstring)."""


@dataclass(frozen=True)
class Plan:
    """The candidates with room for a run before any booking, in scheduler order, with their capacity."""

    need_mib: int
    candidates: tuple[tuple[UUID, Capacity], ...]


def short(
    connection: Connection, device_id: UUID | str, now: datetime, *, kinds: frozenset[str] = load.WORK_KINDS
) -> bool:
    """The device is short (module docstring); a device without a fresh queue is not. `kinds` are the starts that
    count: a test run waits behind work starts only; a CI check waits behind work and CI starts, since the admission
    admits both kinds from one budget (`CI_KINDS`)."""
    key = UUID(str(device_id))
    queue = load.fresh_queues(connection, [key], now).get(key)
    if queue is None or not load.work_waits(*queue, kinds=kinds):
        return False
    row = cast(tuple[Any], connection.execute("SELECT capacity FROM hub.device WHERE id = %s", (key,)).fetchone())
    capacity = Capacity.of(row[0])
    if capacity.memory_short:
        return True
    starts = load.starting(connection, [str(key)]).get(str(key), 0)
    return Candidate(str(key), online=True, capacity=capacity, starting=starts).cpu_over


def _source(connection: Connection, device_id: UUID | str) -> load.Source:
    row = cast(
        tuple[str, UUID | None],
        connection.execute("SELECT kind, owner_org FROM hub.device WHERE id = %s", (device_id,)).fetchone(),
    )
    return load.Source(str(device_id), row[0], None if row[1] is None else str(row[1]))


def _with_room(
    connection: Connection, found: load.Inputs, need_mib: int, feature: str | None
) -> list[tuple[UUID, Capacity]]:
    """The usable candidates in scheduler order that are not short of memory, have at least one headroom step of CPU
    (`CPU_STEP_PCT`) and whose free RAM covers `need_mib` (before the bookings, which `pick` reads); with `feature` only
    those that announced it (module docstring)."""
    rooms = [
        (UUID(item.device_id), item.capacity)
        for item, _fit in ranked(found.candidates)
        if not item.capacity.memory_short
        and item.cpu_headroom_pct() >= CPU_STEP_PCT
        and item.capacity.host_free_mib >= need_mib
    ]
    if feature is None or not rooms:
        return rooms
    able = {
        row[0]
        for row in connection.execute(
            "SELECT id FROM hub.device WHERE id = ANY(%s::uuid[]) AND %s = ANY(features)",
            ([device for device, _capacity in rooms], feature),
        )
    }
    return [room for room in rooms if room[0] in able]


def _hint_inputs(
    connection: Connection, wg_id: str, source: load.Source, now: datetime, online_seconds: int
) -> load.Inputs:
    """The candidates `load.elsewhere` gives a task of the workgroup without a task of its own: the workgroup's
    default placement as the pin (a new task takes it, `agent_hub.placement.service.for_new_task`), the source and
    every device of another organization for an organization's own source left out, and a device assigned only
    through the organization left out too - it needs the wrap of the task owner's credential key, which only a task
    names (`load.with_owner`)."""
    found = load.inputs(connection, wg_id, now, online_seconds, pin=placement.default(connection, UUID(wg_id)))
    rest = [item for item in found.candidates if item.device_id != source.device_id and not item.org_only]
    if source.kind == "org" and rest:
        own = {
            str(row[0])
            for row in connection.execute(
                "SELECT id FROM hub.device WHERE id = ANY(%s::uuid[]) AND kind = 'org' AND owner_org = %s",
                ([item.device_id for item in rest], source.owner_org),
            )
        }
        rest = [item for item in rest if item.device_id in own]
    return load.Inputs(rest, found.pinned)


def room_hint(connection: Connection, view: DeviceView, now: datetime, online_seconds: int) -> bool:
    """`handover_room` of the device state, from the inputs of `checks.hand`: the device is short for a CI check
    (`CI_KINDS`), and for one of the workgroups it is assigned to (`view`, in order) a candidate of `_hint_inputs`
    that announced a CI area (`CI_CHECKS`) still has room for the largest CI size (`HINT_MIB`) with the bookings read
    now (`pick`).

    It differs from the decision of `checks.hand` only where a single task decides: a task placed on a device other
    than its workgroup's default, and a device assigned through the organization that holds the owner's credential
    key (left out here). There the runner's back-off bounds the repeats (`agent_runner.ci.area.DEFER_S`)."""
    device_id = UUID(view.device_id)
    if not short(connection, device_id, now, kinds=CI_KINDS):
        return False
    source = _source(connection, device_id)
    for _org_id, wg_id in view.assigned():
        inputs = _hint_inputs(connection, wg_id, source, now, online_seconds)
        found = _with_room(connection, inputs, HINT_MIB, CI_CHECKS)
        if pick(connection, Plan(HINT_MIB, tuple(found)), now) is not None:
            return True
    return False


def booked_mib(connection: Connection, device_id: UUID | str) -> int:
    """The RAM of the runs and checks handed to the device that are in no capacity sample of it yet: not started, or
    started less than `SAMPLE` before its last heartbeat or connect (module docstring; none started without a
    presence row)."""
    row = connection.execute(
        "WITH sampled AS (SELECT MAX(last_heartbeat_at) - %(sample)s AS at FROM hub.device_presence"
        " WHERE device_id = %(device)s)"
        " SELECT (SELECT COALESCE(SUM(handed_mib), 0) FROM hub.operation WHERE handed_to = %(device)s"
        " AND (state = 'accepted' OR (state = 'executing' AND started_at > (SELECT at FROM sampled))))"
        " + (SELECT COALESCE(SUM(memory_mib), 0) FROM hub.ci_handover WHERE target_id = %(device)s"
        " AND (state = 'booked' OR (state = 'running' AND started_at > (SELECT at FROM sampled))))",
        {"device": device_id, "sample": SAMPLE},
    ).fetchone()
    return int(cast(tuple[int], row)[0])


def plan(
    connection: Connection,
    task: TaskRow,
    source: UUID,
    *,
    need_mib: int,
    now: datetime,
    online_seconds: int,
    kinds: frozenset[str] = load.WORK_KINDS,
    feature: str | None = None,
) -> Plan | None:
    """The candidates with room for the run before any booking (no lock); None when the source is not short. With
    `feature` only candidates that announced it (`CI_CHECKS` for a CI check)."""
    if not short(connection, source, now, kinds=kinds):
        return None
    found = load.elsewhere(
        connection,
        task.wg_id,
        _source(connection, source),
        now,
        task_id=task.id,
        owner=task.owner_id,
        online_seconds=online_seconds,
    )
    return Plan(need_mib, tuple(_with_room(connection, found, need_mib, feature)))


def pick(connection: Connection, chosen: Plan | None, now: datetime) -> UUID | None:
    """The first candidate that still has room with everything booked on it read now (the caller holds `AUDIT_LOCK`;
    `agent_hub.capacity.room.booked_mib`, which adds `booked_mib`)."""
    if chosen is None:
        return None
    for device_id, capacity in chosen.candidates:
        if capacity.host_free_mib >= chosen.need_mib + capacity_room.booked_mib(connection, str(device_id), now):
            return device_id
    return None
