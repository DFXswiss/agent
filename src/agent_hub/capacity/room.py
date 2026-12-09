"""Short and room (ADR-631 section 1) in the terms of ADR-626, from the current inputs of the hub only: every hub
process judges alike.

- A device is **short** (`is_short`) while it is over its bound (`over_bound`) and its VM start queue (VM-QUEUE,
  `hub.device_vm_queue`, `agent_hub.monitoring.vm_queue`, not stale) holds a work start (kind `work`) that had waited
  longer than the scheduler's `WORK_WAIT_SECONDS` (`agent_hub.scheduler.core`, the runner's alarm bound) when the
  device sampled it, judged per entry as the scheduler does (`agent_hub.scheduler.load.waited_long`).
- A device **has room for a task** (`has_room`) when it is one of the scheduler's candidates for the task without the
  task's device (`agent_hub.scheduler.load.elsewhere`, the candidates `failover.sweep.target` judges; each one is
  tested, in scheduler order), it is at least one headroom step (`CPU_STEP_PCT`) below its CPU bound with its starts
  in flight (`Candidate.cpu_headroom_pct`), it is not short of memory (`Capacity.memory_short`), and its free RAM
  covers the task's work VMs at their sizes
  (`need_mib`: the newest `mem_limit_bytes` sample of each live work VM of the task that its session's own device took
  within `FRESH_SAMPLE`, plus the task's starts waiting in a fresh VM start queue - or, while a move books it, at
  least the need stored at the release request, `release_need_mib`) plus everything already **booked** on it
  (`booked_mib`): the task of every open release mark whose target it is and of every main session a move created
  there that has no VM yet (`agent_hub.capacity.marks`), and every start handed to it that its capacity does not show
  yet (`unstarted_mib`): every child placed there (`agent_hub.operations.placement.booked_mib`, step 4) and, with
  step 5, every handed test run or CI check.

"Over its bound" is ADR-626's pair of keys the scheduler orders by (`agent_hub.scheduler.core`): the CPU load with the
starts in flight over the admission's bound (`Candidate.cpu_over`: the device's sessions that do not work yet,
`agent_hub.scheduler.load.starting`, each `SESSION_LOAD_PCT` of one core) or the memory half of the capacity warning
(`Capacity.memory_short`). "Free RAM" is `Capacity.host_free_mib` (`memory_free_mib` less the work VMs waiting in the
device's queue). A runner that reports no CPU load counts as on its bound (headroom 0, ADR-626), so it is never over it
and never has room. A device is judged as the scheduler's `Candidate`: a candidate of `load.elsewhere` as it is, the
task's own device with its starts in flight (`Device.candidate`).

Both writers of a mark compute the candidates and their room first (`plan`, no lock), and only then, under the global
audit lock, re-read the bookings and take the first candidate that still has room (`pick`): no round and no hub
process counts the same room twice.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import parse_time
from agent_hub.monitoring.read import SESSION_GRACE
from agent_hub.monitoring.vm_queue import queues
from agent_hub.scheduler import load
from agent_hub.scheduler.core import CPU_STEP_PCT, Candidate, Capacity, Placement, ranked

Connection = psycopg.Connection[Any]
MIB = 1024 * 1024


@dataclass(frozen=True)
class Device:
    """What the hub knows of a device for short and room: its kind, owning org, capacity, VM start queue and starts in
    flight."""

    device_id: str
    kind: str
    owner_org: str | None
    capacity: Capacity
    queue: Mapping[str, Any] | None
    """The newest queue the device reported (`agent_hub.monitoring.vm_queue.queues`), None without one."""
    starting: int = 0
    """Its starts in flight (`agent_hub.scheduler.load.starting`, ADR-626)."""

    def source(self) -> load.Source:
        return load.Source(self.device_id, self.kind, self.owner_org)

    def candidate(self) -> Candidate:
        """The device as the scheduler judges its load (`Candidate.cpu_over`): its capacity and starts in flight."""
        return Candidate(self.device_id, True, self.capacity, starting=self.starting)


def over_bound(item: Candidate) -> bool:
    """The device is over its bound (ADR-626, module docstring): `Candidate.cpu_over` or `Capacity.memory_short`."""
    return item.cpu_over or item.capacity.memory_short


def slow_work(queue: Mapping[str, Any] | None) -> list[Mapping[str, Any]]:
    """The work starts of a fresh queue that had waited longer than `WORK_WAIT_SECONDS` when the device sampled it,
    each judged as the scheduler judges it (`agent_hub.scheduler.load.waited_long`: aged at the sample's `ts`, an
    entry of another shape or with an unreadable `since` proves no wait); a stale or missing queue, or entries that
    are no list: none. Never raises."""
    if queue is None or queue["stale"] or not isinstance(queue["entries"], list):
        return []
    sampled = parse_time(queue["ts"])
    return [entry for entry in queue["entries"] if load.waited_long(sampled, entry)]


def waiting_work(queue: Mapping[str, Any] | None) -> set[str]:
    """The tasks with a work start that had waited longer than `WORK_WAIT_SECONDS` (`slow_work`)."""
    return {str(entry["task_id"]) for entry in slow_work(queue) if entry.get("task_id") is not None}


def is_short(device: Device) -> bool:
    """The device is short (module docstring)."""
    return over_bound(device.candidate()) and bool(slow_work(device.queue))


def has_room(item: Candidate, need_mib: int, booked: int) -> bool:
    """A candidate has room for a task that needs `need_mib` while `booked` MiB are booked on it (module docstring): at
    least one headroom step below its CPU bound with its starts in flight, not short of memory, and free RAM for the
    need and the bookings."""
    capacity = item.capacity
    return (
        item.cpu_headroom_pct() >= CPU_STEP_PCT
        and not capacity.memory_short
        and capacity.host_free_mib >= need_mib + booked
    )


def _devices(connection: Connection, rows: list[tuple[Any, ...]], now: datetime) -> dict[str, Device]:
    found = queues(connection, (UUID(str(row[0])) for row in rows), now)
    starts = load.starting(connection, [str(row[0]) for row in rows])
    return {
        str(row[0]): Device(
            str(row[0]),
            str(row[1]),
            None if row[2] is None else str(row[2]),
            Capacity.of(row[3]),
            found.get(UUID(str(row[0]))),
            starts.get(str(row[0]), 0),
        )
        for row in rows
    }


def devices(connection: Connection, now: datetime, online_seconds: int) -> dict[str, Device]:
    """The active online devices with their capacity and VM start queue; a presence row kept after the connection
    ended (`disconnected_at`, hub migration `0095_device_presence_kept`) is offline, as for every other reader."""
    rows = connection.execute(
        "SELECT d.id, d.kind, d.owner_org, d.capacity FROM hub.device d JOIN hub.device_presence p"
        " ON p.device_id = d.id WHERE d.state = 'active' AND p.disconnected_at IS NULL"
        " AND p.last_heartbeat_at > %s ORDER BY d.id",
        (load.online_after(now, online_seconds),),
    ).fetchall()
    return _devices(connection, rows, now)


def device(connection: Connection, device_id: UUID | str, now: datetime) -> Device:
    """One device as the hub knows it, online or not (a device a session ran on exists)."""
    rows = connection.execute(
        "SELECT id, kind, owner_org, capacity FROM hub.device WHERE id = %s", (device_id,)
    ).fetchall()
    return _devices(connection, rows, now)[str(device_id)]


LIVE_VM = ("starting", "running")
"""The states of a work VM sample that still holds its RAM (as `agent_hub.monitoring.read` lists live work VMs)."""
FRESH_SAMPLE = SESSION_GRACE
"""A work VM counts only by a sample this young (monitoring's grace, `agent_hub.monitoring.read.SESSION_GRACE`: a
work VM disappears 15 minutes after its last sample). The runner samples every work VM that is not deleted each round
(`agent_runner.metrics.workvm`), so a VM that still exists has many samples in the window, and a VM that was torn down
while running (released, stopped for idleness, a test run's VM) stops counting once its last sample is older."""


def need_mib(connection: Connection, task_id: UUID | str, now: datetime) -> int:
    """The RAM the task needs on a target (module docstring), in MiB rounded up: the larger of what it needs now and
    what a move booked for it.

    What it needs now: the work VMs of every session of the task that has not ended at their sizes (ADR-631 section 1)
    - of each work VM the newest `mem_limit_bytes` sample in the window `FRESH_SAMPLE`, counted while that sample is
    live (`LIVE_VM`), and only a sample its session's own device took (`m.device_id = s.device_id`): a CI VM of the
    task's pull request that a CI controller's device samples (`runner.workvm` scope `ci`,
    `agent_hub.outbox.handlers_metrics.session_of_workvm`) never moves with the task -, plus the `memory_mib` of every
    start of the task waiting in a fresh VM start queue (VM-QUEUE through `agent_hub.monitoring.vm_queue.queues`; a
    stale queue - an old row of a device that no longer reports - counts nothing, so it never keeps a task off a
    device with room).

    What a move booked: the need stored at the release request (`release_need_mib`, `agent_hub.capacity.marks.request`)
    of a session of the task whose mark is open, or of the released session of a next session that has no VM yet and
    has not ended (a main session a move created). So the start that caused a cut stays booked after the device
    withdrew it from its queue (section 6 step 3), and the work VMs the task held at the request stay booked however
    long the next session waits for its VM; neither VMs torn down nor the teardown samples change it. It ends when the
    mark is cleared without a move, or when the next session has a VM or has ended."""
    vms = connection.execute(
        "SELECT COALESCE(sum(w.mem_limit_bytes), 0) FROM (SELECT DISTINCT ON (m.entity_id) m.mem_limit_bytes, m.state"
        " FROM hub.metric_sample m JOIN hub.session s ON s.id = m.session_id AND m.device_id = s.device_id"
        " WHERE s.task_id = %(task)s AND s.state NOT IN ('stopped', 'failed') AND m.entity_kind = 'workvm'"
        " AND m.ts > %(now)s - %(fresh)s ORDER BY m.entity_id, m.ts DESC) w"
        " WHERE w.state IS NULL OR w.state = ANY(%(live)s)",
        {"task": task_id, "now": now, "fresh": FRESH_SAMPLE, "live": list(LIVE_VM)},
    ).fetchone()
    booked = connection.execute(
        "SELECT COALESCE(max(s.release_need_mib), 0) FROM hub.session s WHERE s.task_id = %(task)s"
        " AND ((s.release_requested_at IS NOT NULL AND s.release_closed_at IS NULL)"
        " OR s.id IN (SELECT n.moved_from FROM hub.session n WHERE n.task_id = %(task)s AND n.vm_id IS NULL"
        " AND n.state NOT IN ('stopped', 'failed')))",
        {"task": task_id},
    ).fetchone()
    holding = connection.execute(
        "SELECT DISTINCT q.device_id FROM hub.device_vm_queue q, jsonb_array_elements(q.entries) e"
        " WHERE e->>'task_id' = %s",
        (str(task_id),),
    ).fetchall()
    queued = sum(
        int(entry.get("memory_mib") or 0)
        for queue in queues(connection, (row[0] for row in holding), now).values()
        if not queue["stale"]
        for entry in queue["entries"]
        if str(entry.get("task_id")) == str(task_id)
    )
    return max(-(-int(cast(tuple[int], vms)[0]) // MIB) + queued, int(cast(tuple[int], booked)[0]))


def booked_mib(connection: Connection, device_id: str, now: datetime, *, without: UUID | str | None = None) -> int:
    """What is booked on the device (module docstring): the need of the task of every open release mark whose target
    it is and of every main session a move created there that has no VM yet (`need_mib`: at least the need stored at
    the release request, also after the device withdrew the start that caused a cut, however long ago), plus the
    starts handed to it (`unstarted_mib`: the children placed there); `without` leaves one task's move out (the task
    that is being placed). A child placement adds this whole sum to its child's size
    (`agent_hub.operations.placement.room`)."""
    tasks = connection.execute(
        "SELECT s.task_id FROM hub.session s WHERE s.release_target = %s AND s.release_requested_at IS NOT NULL"
        " AND s.release_closed_at IS NULL UNION ALL SELECT s.task_id FROM hub.session s WHERE s.device_id = %s"
        " AND s.moved_from IS NOT NULL AND s.vm_id IS NULL AND s.state NOT IN ('stopped', 'failed')",
        (device_id, device_id),
    ).fetchall()
    moves = sum(need_mib(connection, row[0], now) for row in tasks if without is None or str(row[0]) != str(without))
    return moves + unstarted_mib(connection, device_id, now)


def unstarted_mib(connection: Connection, device_id: str, now: datetime) -> int:
    """The starts the hub handed to the device that its capacity does not show yet (ADR-631 section 1): every child
    placed there (section 7, implementation step 4: `agent_hub.operations.placement.booked_mib`, one child's size each
    until the device reported the child's VM and then a capacity report newer than that, also a child kept with its
    parent there). The test runs and CI checks handed to it (section 8) are step 5's (#674) and add here with it.
    `booked_mib` adds this under the audit lock like every booking; a child placement reads the bookings of the moves
    through `booked_mib` as well, so each kind counts the other exactly once. Imported here, not at the top:
    `agent_hub.operations.placement` imports this module."""
    from agent_hub.operations import placement  # noqa: PLC0415 - placement imports this module

    del now
    return placement.booked_mib(connection, device_id)


@dataclass(frozen=True)
class Plan:
    """The candidates of a task that may leave `source`, in scheduler order with the scheduler's `Candidate` of each
    (capacity and starts in flight), and the task's need; computed without a lock (`plan`), taken under the audit lock
    (`pick`)."""

    task_id: str
    source: str
    need_mib: int
    candidates: tuple[Placement, ...]
    judged: tuple[Candidate, ...]


def plan(connection: Connection, task: Any, source: Device, now: datetime, online_seconds: int) -> Plan:
    """The candidates of the task (`TaskRow`) off `source` that have room before any booking (module docstring), each
    as the placement the scheduler would make there."""
    found = load.elsewhere(
        connection,
        task.wg_id,
        source.source(),
        now,
        task_id=task.id,
        owner=task.owner_id,
        online_seconds=online_seconds,
    )
    need = need_mib(connection, task.id, now)
    ordered = [(item, fit) for item, fit in ranked(found.candidates) if has_room(item, need, 0)]
    return Plan(
        str(task.id),
        source.device_id,
        need,
        tuple(Placement(item.device_id, item.estimate_ms(fit)) for item, fit in ordered),
        tuple(item for item, _fit in ordered),
    )


def pick(connection: Connection, chosen: Plan, now: datetime, *, prefer: str | None = None) -> Placement | None:
    """The first candidate of the plan that still has room with the bookings read now (the caller holds the audit
    lock); the device `prefer` (a stored target) is tested first."""
    pairs = list(zip(chosen.candidates, chosen.judged, strict=True))
    pairs.sort(key=lambda pair: pair[0].device_id != prefer)
    for placement, item in pairs:
        booked = booked_mib(connection, placement.device_id, now, without=chosen.task_id)
        if has_room(item, chosen.need_mib, booked):
            return placement
    return None
