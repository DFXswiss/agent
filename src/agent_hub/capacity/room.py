"""Short and room (ADR-631 section 1) in the terms ADR-819 gave them, from the current inputs of the hub only: every
hub process judges alike.

- A device is **short** (`is_short`) while its really free RAM is short (`Capacity.ram_short`) and its VM start queue
  (VM-QUEUE, `hub.device_vm_queue`; fresh: sampled within the monitoring's stale bound of the hub's clock, behind or
  ahead, judged by the database, `fresh_queues`) holds a work start (kind `work`) that
  had waited longer than `SLOW_QUEUE_SECONDS` (the runner's alarm bound) when the device sampled it, judged per entry
  (`waited_long`). "Short" is ADR-631's term for moving what a task already has; it is no key of the placement, which
  orders the devices by their occupancy, then their load score (ADR-1452, ADR-819).
- A device **has room for a task** when it is one of the scheduler's candidates for the task without the
  task's device (`agent_hub.scheduler.load.elsewhere`, the candidates `failover.sweep.target` judges; each one is
  tested, in scheduler order: the smallest occupancy first, ADR-1452), it is eligible for the task as the scheduler
  judges it
  (`eligible`, `agent_hub.scheduler.core.judge`: a fresh load score among the points), and its free RAM (`has_room`)
  covers the task's work VMs at their sizes (`need_mib`: the newest `mem_limit_bytes` sample of each live work VM of the
  task that its session's own device took within `FRESH_SAMPLE`, plus the task's starts waiting in a fresh VM start
  queue - or, while a move books it, at least the need stored at the release request, `release_need_mib`) plus
  everything already **booked** on it (`booked_mib`): the task of every open release mark whose target it is and of
  every main session a move created there that has no VM yet (`agent_hub.capacity.marks`), and every child placed there
  that is in no capacity sample of it yet (`unstarted_mib`). The child placement reads the same bookings for all its
  candidates at once (`agent_hub.operations.placement.with_room` through `booked_many`, the same sum as `booked_mib`),
  so a move and a child never count the same room twice.

"Free RAM" is `Capacity.host_free_mib` (the measured free RAM less the work VMs waiting in the device's queue) less the
session VMs the hub promised there since the measurement (`diskroom.Reserved.unbooked_memory_mib`): no count, no promise
bound and no tenth kept free beside the host's reserve (KONZEPT E-84 point 1, ADR-2928). A device without a fresh load
score is not eligible and so never has room, whatever its RAM (ADR-819 section 6); the terms of the former order of the
devices (the CPU over its bound with the starts in flight, the headroom step) are gone.

Both writers of a mark compute the candidates and their room first (`plan`, takes no lock), and only then, under the
placement lock (`agent_hub.scheduler.occupancy`; the global audit lock before it, except in the judgement of a work
start), refresh the occupancy and bookings and take the first candidate that still has room (`pick`): no round and no
hub process counts the same room twice.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.device.features import CAPACITY_MOVE, announced, outdated_devices
from agent_hub.monitoring.read import SESSION_GRACE, STALE_SECONDS
from agent_hub.monitoring.vm_queue import queues
from agent_hub.scheduler import diskroom, load, occupancy
from agent_hub.scheduler.core import Candidate, Capacity, Fit, Placement, delayed, judge

Connection = psycopg.Connection[Any]
MIB = 1024 * 1024
SLOW_QUEUE_SECONDS = 60
"""A start that had waited longer than this in a device's VM start queue is slow: the bound of the runner's own alarm
(`agent_runner.workvm.manager.SLOW_QUEUE_SECONDS`, owner 2026-12-03: an overload is a bug)."""
WORK = "work"
"""The VM-QUEUE kind of a work VM start."""
WORK_KINDS = frozenset({WORK})
"""The starts that make a device short for a task: work starts only."""
Queue = tuple[datetime, object]
"""The sample time and the entries of a device's fresh VM start queue, as stored (`fresh_queues`)."""


@dataclass(frozen=True)
class Device:
    """What the hub knows of a device for short: its kind, owning org, capacity and VM start queue."""

    device_id: str
    kind: str
    owner_org: str | None
    capacity: Capacity
    queue: Queue | None
    """Its fresh VM start queue (`fresh_queues`); None without one, also for a sample whose time is out of range."""

    def source(self) -> load.Source:
        return load.Source(self.device_id, self.kind, self.owner_org)


def _readable_time(text: object) -> datetime | None:
    """A stored contract time, or None when it cannot be read (an impossible date, another type)."""
    try:
        return parse_time(text)
    except CryptoError:
        return None


def waited_long(sampled: datetime, entry: object, kinds: frozenset[str] = WORK_KINDS) -> bool:
    """Whether one entry of a queue is a start of one of `kinds` (default a work start, `WORK_KINDS`) that had waited
    longer than `SLOW_QUEUE_SECONDS` at `sampled`; an entry of another kind, of an unexpected shape or with an
    unreadable `since` proves no wait. Never raises."""
    if not isinstance(entry, Mapping) or entry.get("kind") not in kinds:
        return False
    since = _readable_time(entry.get("since"))
    return since is not None and (sampled - since).total_seconds() > SLOW_QUEUE_SECONDS


def fresh_queues(connection: Connection, device_ids: list[Any], now: datetime) -> dict[Any, tuple[datetime, object]]:
    """The sample time and the entries of the newest VM start queue of each of `device_ids` whose `ts` lies within the
    monitoring's stale bound of the hub's clock, behind or ahead (module docstring). The database judges the stored
    `ts`, so no device-supplied time is formatted, parsed or shifted here: a row out of range is simply not returned
    and never affects the row of another device."""
    bound = timedelta(seconds=STALE_SECONDS)
    rows = connection.execute(
        "SELECT device_id, ts, entries FROM hub.device_vm_queue WHERE device_id = ANY(%s) AND ts BETWEEN %s AND %s",
        (device_ids, now - bound, now + bound),
    ).fetchall()
    return {row[0]: (row[1], row[2]) for row in rows}


def slow_work(queue: Queue | None, kinds: frozenset[str] = WORK_KINDS) -> list[Mapping[str, Any]]:
    """The starts of `kinds` (default the work starts) of a fresh queue (`fresh_queues`) that had waited longer than
    `SLOW_QUEUE_SECONDS` when the device sampled it, each judged by `waited_long` (aged at the sample's `ts`, an
    entry of another shape or with an unreadable `since` proves no wait); no fresh queue, or entries that are no
    list: none. Never raises."""
    if queue is None:
        return []
    sampled, entries = queue
    if not isinstance(entries, list):
        return []
    return [entry for entry in entries if waited_long(sampled, entry, kinds)]


def waiting_work(queue: Queue | None) -> set[str]:
    """The tasks with a work start that had waited longer than `SLOW_QUEUE_SECONDS` (`slow_work`)."""
    return {str(entry["task_id"]) for entry in slow_work(queue) if entry.get("task_id") is not None}


def is_short(device: Device, kinds: frozenset[str] = WORK_KINDS) -> bool:
    """The device is short (module docstring): its really free RAM is short and a start of `kinds` waits long."""
    return device.capacity.ram_short and bool(slow_work(device.queue, kinds))


def eligible(candidates: Iterable[Candidate], now: datetime) -> list[tuple[Candidate, Fit]]:
    """The candidates that are eligible at `now` as the scheduler judges them, in its order (the smallest occupancy
    once it takes the work, then the lowest stored load score, then the turn of the round, ADR-1452;
    `agent_hub.scheduler.core.judge`), each with its fit; the ones where the next session joins a session VM of its
    program that is there come first (`Fit.reuse`, ADR-3028)."""
    return sorted(
        ((item, fit) for _score, item, fit in judge(candidates, now).eligible), key=lambda pair: pair[1].reuse
    )


def has_room(item: Candidate, need_mib: int, booked: int) -> bool:
    """An eligible candidate (`eligible`) has room for a task that needs `need_mib` while `booked` MiB are booked on
    it (module docstring): its free RAM covers the need, the bookings and the session VMs promised there - with the
    switch `central_images` on also the RAM of the live image builds placed there that its report does not show yet
    (`diskroom.Reserved.image_memory_mib`, read with the candidate's reservations after the placement lock, or again
    under it by `with_image_memory` where the candidates were judged before it; 0 with the switch off, so the judgement
    is the one before)."""
    return covers(item.capacity, item.reserved, need_mib, booked)


def covers(capacity: Capacity, reserved: diskroom.Reserved, need_mib: int, booked: int) -> bool:
    """The RAM test of `has_room` on a device's `capacity` and its `reserved` (read after the placement lock), for an
    admission that judges a device without its candidate - a work start beside the grants open on its caller
    (`agent_hub.capacity.starts._beside`): the free RAM covering the need and every promise the measurement does not
    hold - the session VMs and the live image builds (`Reserved.unbooked_memory_mib`) and the work: the bookings, which
    hold the open grants, or the RAM of everything granted since the measurement (`Reserved.work_memory_mib`) where
    that is more, so a start whose ticket closed a moment ago still counts and none counts twice. The one formula of
    both, so they never judge the same device apart."""
    promised = max(booked, reserved.work_memory_mib) + reserved.unbooked_memory_mib
    return capacity.host_free_mib >= need_mib + promised


def with_image_memory(connection: Connection, items: list[Candidate]) -> list[Candidate]:
    """`items` with the RAM and the cores of their devices' live image builds read now
    (`diskroom.image_memory`), for an admission under the placement lock whose candidates were judged before it - a
    move's `plan`, which `pick` and `agent_hub.capacity.balance.consider` take: an image build the job placed between
    the plan and the lock counts like every booking read under it (`booked_mib`). One statement for all of them, and
    none with the switch `central_images` off, where the items are returned as they are."""
    found = diskroom.image_memory(connection, [item.device_id for item in items])
    if found is None:
        return items
    fresh = []
    for item in items:
        memory, cpus = found.get(item.device_id, (0, 0))
        fresh.append(replace(item, reserved=replace(item.reserved, image_memory_mib=memory, image_cpus=cpus)))
    return fresh


def _devices(connection: Connection, rows: list[tuple[Any, ...]], now: datetime) -> dict[str, Device]:
    found = fresh_queues(connection, [UUID(str(row[0])) for row in rows], now)
    return {
        str(row[0]): Device(
            str(row[0]),
            str(row[1]),
            None if row[2] is None else str(row[2]),
            Capacity.of(row[3]),
            found.get(UUID(str(row[0]))),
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


def find(connection: Connection, device_id: UUID | str, now: datetime) -> Device | None:
    """One device as the hub knows it, online or not; None for an unknown one."""
    rows = connection.execute(
        "SELECT id, kind, owner_org, capacity FROM hub.device WHERE id = %s", (device_id,)
    ).fetchall()
    return _devices(connection, rows, now).get(str(device_id))


def device(connection: Connection, device_id: UUID | str, now: datetime) -> Device:
    """One device as the hub knows it, online or not (a device a session ran on exists)."""
    return cast(Device, find(connection, device_id, now))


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


NEED_VMS = (
    "SELECT w.task_id::text, COALESCE(sum(w.mem_limit_bytes), 0) FROM (SELECT DISTINCT ON (s.task_id, m.entity_id)"
    " s.task_id, m.mem_limit_bytes, m.state FROM hub.metric_sample m JOIN hub.session s ON s.id = m.session_id"
    " AND m.device_id = s.device_id WHERE s.task_id = ANY(%(tasks)s::uuid[])"
    " AND s.state NOT IN ('stopped', 'failed') AND m.entity_kind = 'workvm' AND m.ts > %(now)s - %(fresh)s"
    " ORDER BY s.task_id, m.entity_id, m.ts DESC) w WHERE w.state IS NULL OR w.state = ANY(%(live)s)"
    " GROUP BY w.task_id"
)
"""The work VMs of the tasks (`need_many`): their sessions that have not ended through the partial index
`session_task_live` (hub migration `20261224093000_session_task_live`, which holds no ended session, so a task's
history adds no row to it), then `metric_sample_workvm` of each of them in `FRESH_SAMPLE`."""
NEED_BOOKED = (
    "WITH n AS MATERIALIZED (SELECT s.task_id, s.moved_from FROM hub.session s"
    " WHERE s.task_id = ANY(%(tasks)s::uuid[]) AND s.vm_id IS NULL AND s.state NOT IN ('stopped', 'failed'))"
    " SELECT b.task_id::text, COALESCE(max(b.need), 0) FROM ("
    " SELECT s.task_id, s.release_need_mib AS need FROM hub.session s WHERE s.task_id = ANY(%(tasks)s::uuid[])"
    " AND s.release_requested_at IS NOT NULL AND s.release_closed_at IS NULL"
    " UNION ALL SELECT n.task_id, p.release_need_mib FROM n JOIN hub.session p ON p.id = n.moved_from"
    " AND p.task_id = n.task_id) b GROUP BY b.task_id"
)
"""The needs the moves of the tasks booked (`need_many`), the same as `need_mib` reads (a session of the task with an
open mark, or the released session of a next session without a VM that has not ended), but read from the rows that
book: the open marks through the partial index `session_release_open_task` (hub migration
`20261224093001_session_release_open_task`, only open marks), the next sessions through `session_task_live` (above)
and their released sessions by primary key - never every session a task ever had. The next sessions are read first and
alone (`n`, `MATERIALIZED`): a join of `hub.session` with itself on `p.id = n.moved_from` lets the planner read the
next sessions through the partial index `session_moved_from` (the join's condition implies `moved_from IS NOT NULL`),
which holds every moved session of every task. A next session without `moved_from` drops out at that join (a
comparison with NULL is never true)."""
NEED_QUEUES = "SELECT DISTINCT q.device_id FROM hub.device_vm_queue q WHERE q.entries @> ANY(%s::jsonb[])"
"""The devices whose VM start queue holds a start of one of the tasks (`need_many`, one array `[{"task_id": <task>}]`
per task, `contained`): the same rows as `need_mib`'s read of `jsonb_array_elements` finds (an entry whose `task_id` is
the task's text; the contract stores it as text), but through the GIN index `device_vm_queue_task` (hub migration
`20261224093002_device_vm_queue_task`, `jsonb_path_ops`), so the queues of other devices are not expanded."""


def contained(task_ids: list[str]) -> list[Jsonb]:
    """The values `NEED_QUEUES` looks for in the entries of a queue: one array with one entry of each task."""
    return [Jsonb([{"task_id": task}]) for task in task_ids]


def need_many(connection: Connection, task_ids: Iterable[UUID | str], now: datetime) -> dict[str, int]:
    """`need_mib` of every task of `task_ids` at once, keyed by the task's text (0 for a task that needs nothing), in
    statements whose number does not depend on the number of tasks (ADR-1191; `booked_many` reads it for the tasks a
    move books) and whose rows read do not grow with a task's ended sessions or with the queues of other tasks: the
    work VMs of all of them (`NEED_VMS`), the needs their moves booked (`NEED_BOOKED`), the devices whose VM start
    queue holds a start of one of them (`NEED_QUEUES`) and, only when one does, those queues
    (`monitoring.vm_queue.queues`, by primary key). No task: no statement. Each task gets exactly what `need_mib` gives
    it, whose statements its own callers keep (those of `develop`)."""
    wanted = sorted({str(task) for task in task_ids})
    found = dict.fromkeys(wanted, 0)
    if not wanted:
        return found
    params = {"tasks": wanted, "now": now, "fresh": FRESH_SAMPLE, "live": list(LIVE_VM)}
    vms = connection.execute(NEED_VMS, params).fetchall()
    booked = connection.execute(NEED_BOOKED, {"tasks": wanted}).fetchall()
    holding = connection.execute(NEED_QUEUES, (contained(wanted),)).fetchall()
    # a start of a task stands only in the queues of the devices that hold it, so the sum over all of them is its own
    queued = dict.fromkeys(wanted, 0)
    for queue in queues(connection, (row[0] for row in holding), now).values():
        if queue["stale"]:
            continue
        for entry in queue["entries"]:
            task = str(entry.get("task_id"))
            if task in queued:
                queued[task] += int(entry.get("memory_mib") or 0)
    sizes = {str(task): -(-int(total) // MIB) for task, total in vms}
    stored = {str(task): int(need) for task, need in booked}
    for task in wanted:
        found[task] = max(sizes.get(task, 0) + queued[task], stored.get(task, 0))
    return found


def booked_mib(connection: Connection, device_id: str, now: datetime, *, without: UUID | str | None = None) -> int:
    """What is booked on the device (module docstring): the need of the task of every open release mark whose target
    it is and of every main session a move created there that has no VM yet (`need_mib`: at least the need stored at
    the release request, also after the device withdrew the start that caused a cut, however long ago), plus the
    starts handed to it (`unstarted_mib`: the children placed there); a test run placed there books its RAM through its
    ticket's grant, which names the device until the device accepts the run and holds its VM (ADR-1776,
    `runplace.ACCEPTED`), and no CI check is handed (ADR-631 addendum);
    `without` leaves one task's move out (the task that is being placed). Its one caller is the job of the balance
    (`agent_hub.capacity.balance`), which weighs its targets one at a time; `booked_many` gives the same sum for
    several devices at once (`tests/platform/hub/capacity/test_run_placement.py` keeps both equal) in a fixed number of
    statements, and every request path reads that one: the placed run, the child placement
    (`agent_hub.operations.placement.with_room` adds the sum to its child's size), a work start beside an open grant
    (`agent_hub.capacity.starts._beside`), the targets of a work start's move and its record of room elsewhere
    (`starts._weigh`) and the pick of a move's target (`pick`)."""
    tasks = connection.execute(
        "SELECT s.task_id FROM hub.session s WHERE s.release_target = %s AND s.release_requested_at IS NOT NULL"
        " AND s.release_closed_at IS NULL UNION ALL SELECT s.task_id FROM hub.session s WHERE s.device_id = %s"
        " AND s.moved_from IS NOT NULL AND s.vm_id IS NULL AND s.state NOT IN ('stopped', 'failed')",
        (device_id, device_id),
    ).fetchall()
    moves = sum(need_mib(connection, row[0], now) for row in tasks if without is None or str(row[0]) != str(without))
    granted = connection.execute(
        "SELECT COALESCE(sum(memory_mib), 0) FROM hub.work_start WHERE target=%s"
        " AND closed_at IS NULL AND expires_at>%s",
        (device_id, now),
    ).fetchone()
    assert granted is not None
    return moves + int(granted[0]) + unstarted_mib(connection, device_id, now)


def booked_many(
    connection: Connection, device_ids: Iterable[UUID | str], now: datetime, *, without: UUID | str | None = None
) -> dict[str, int]:
    """`booked_mib` of every device of `device_ids` at once (ADR-1191): one statement for the moves to all of them, the
    needs of the tasks those moves book in one batched read (`need_many`, none without such a task), one statement for
    their open grants and one for their unstarted children - never one round of statements per device or per moving
    task. A placed run judges every eligible target with it (`agent_hub.capacity.starts._admit_run`), so no target is
    left unweighed for the cost of reading its bookings."""
    wanted = sorted({str(device) for device in device_ids})
    found = dict.fromkeys(wanted, 0)
    if not wanted:
        return found
    # both go out before the first answer is read: in a pipeline (`agent_hub.operations.register`) one wait for the two
    moves = connection.execute(
        "SELECT s.release_target::text, s.task_id FROM hub.session s WHERE s.release_target = ANY(%s::uuid[])"
        " AND s.release_requested_at IS NOT NULL AND s.release_closed_at IS NULL"
        " UNION ALL SELECT s.device_id::text, s.task_id FROM hub.session s WHERE s.device_id = ANY(%s::uuid[])"
        " AND s.moved_from IS NOT NULL AND s.vm_id IS NULL AND s.state NOT IN ('stopped', 'failed')",
        (wanted, wanted),
    )
    granted = connection.execute(
        "SELECT target::text, COALESCE(sum(memory_mib), 0) FROM hub.work_start WHERE target = ANY(%s::uuid[])"
        " AND closed_at IS NULL AND expires_at > %s GROUP BY target",
        (wanted, now),
    )
    moving = [
        (str(device), str(task)) for device, task in moves.fetchall() if without is None or str(task) != str(without)
    ]
    needs = need_many(connection, (task for _device, task in moving), now)
    for device, task in moving:
        found[device] += needs[task]
    for device, mib in granted.fetchall():
        found[str(device)] += int(mib)
    for device, mib in unstarted_many(connection, wanted, now).items():
        found[device] += mib
    return found


def unstarted_mib(connection: Connection, device_id: str, now: datetime) -> int:
    """The starts the hub hands to a device that are in no capacity sample of it yet (ADR-631 section 1): every child
    placed there (section 7, `agent_hub.operations.placement.booked_mib`); `booked_mib` adds them under the placement
    lock (`agent_hub.scheduler.occupancy`) like every booking. No test run or CI check is handed to a
    device any more (ADR-631, addendum of 2026-12-12)."""
    # the children placed there are counted by `placement.booked_mib`, and `placement` imports this module:
    # imported here, not at the top
    from agent_hub.operations import placement  # noqa: PLC0415

    del now
    return placement.booked_mib(connection, device_id)


def unstarted_many(connection: Connection, device_ids: list[str], now: datetime) -> dict[str, int]:
    """`unstarted_mib` of several devices in one statement (`booked_many`)."""
    from agent_hub.operations import placement  # noqa: PLC0415 - as in `unstarted_mib`

    del now
    return placement.booked_many(connection, device_ids)


@dataclass(frozen=True)
class Plan:
    """The candidates of a task that may leave `source`, in scheduler order with the scheduler's `Candidate` of each
    (its capacity), and the task's need; computing it takes no lock (`plan`), a candidate is taken under the placement
    lock (`pick`)."""

    task_id: str
    source: str
    need_mib: int
    candidates: tuple[Placement, ...]
    judged: tuple[Candidate, ...]
    model: bool = False
    """The task's model was chosen when the candidates were judged (`load.task_model`): a plan judged for another
    value is stale, and `pick` takes none of its candidates (ADR-641 section 2 as amended)."""


def plan(
    connection: Connection,
    task: Any,
    source: Device,
    now: datetime,
    online_seconds: int,
    *,
    read: list[Candidate] | None = None,
    reads: diskroom.Reads | None = None,
) -> Plan:
    """The candidates of the task (`TaskRow`) off `source` that have room before any booking (module docstring), each
    as the placement the scheduler would make there; `read`: the workgroup's candidates the caller read already in
    this transaction (`load.inputs`); `reads`: the disk reservations the caller read already after the placement lock
    (`diskroom.Reads`, the work start's judgement), which the plan's order takes instead of reading them again."""
    model = load.task_model(connection, task.id)  # the task's next session runs there
    found = load.elsewhere(
        connection,
        task.wg_id,
        source.source(),
        now,
        task_id=task.id,
        owner=task.owner_id,
        online_seconds=online_seconds,
        model=model,
        read=read,
    )
    need = need_mib(connection, task.id, now)
    # ADR-1452: the targets in the occupancy order, read without a lock (this plan is made before the row locks)
    counted = load.refreshed(connection, found.candidates, locked=False, reads=reads)
    ordered = [(item, fit) for item, fit in eligible(counted, now) if has_room(item, need, 0)]
    return Plan(
        str(task.id),
        source.device_id,
        need,
        tuple(Placement(item.device_id, item.estimate_ms(fit)) for item, fit in ordered),
        tuple(item for item, _fit in ordered),
        model,
    )


def for_moves(connection: Connection, chosen: Plan) -> Plan:
    """The plan of a move of ADR-631 or an early move of ADR-1284 between devices that announced `capacity.move`
    (`agent_hub.device.features.CAPACITY_MOVE`, ADR-1284 decision 6): no candidate while the source has not (its
    runner would not answer the release request or claim a start elsewhere), and only candidates that have. The queue
    moves of ADR-953 after 600 s do not pass through here (unchanged)."""
    if not announced(connection, chosen.source, CAPACITY_MOVE):
        return replace(chosen, candidates=(), judged=())
    outdated = set(outdated_devices(connection, [item.device_id for item in chosen.candidates], CAPACITY_MOVE))
    if not outdated:
        return chosen
    kept = [
        (placement, item)
        for placement, item in zip(chosen.candidates, chosen.judged, strict=True)
        if placement.device_id not in outdated
    ]
    return replace(
        chosen,
        candidates=tuple(placement for placement, _item in kept),
        judged=tuple(item for _placement, item in kept),
    )


def pick(connection: Connection, chosen: Plan, now: datetime, *, prefer: str | None = None) -> Placement | None:
    """The first candidate of the plan that still has room with the bookings read now (the caller holds the audit
    lock, the judgement of a work start the placement lock alone), the RAM and the cores of the live image builds among
    them (`with_image_memory`, with the switch `central_images` on); the device `prefer` (a stored target) is tested
    first, after the others only while its runner is delayed and another one's is not (`core.delayed`).
    None for a plan judged before the task's model was chosen or cleared (`Plan.model`, read again now; a caller that
    places a session holds the task lock, so the model cannot change after this read): its candidates may not run the
    model, so `moved_to` falls back to the scheduler with the model and the release jobs
    (`agent_hub.capacity.rebalance`, `agent_hub.capacity.stuck`) ask no release."""
    if load.task_model(connection, chosen.task_id) != chosen.model:
        return None
    # Recheck the order under the placement lock. A concurrent release can reserve
    # the lightest device even when its remaining RAM covers both requests.
    targets = {entry.device_id: entry for entry in chosen.candidates}
    units = occupancy.counts(connection, list(targets))
    current = with_image_memory(connection, [replace(item, occupancy=units[item.device_id]) for item in chosen.judged])
    ranked = eligible(current, now)
    # a delayed runner stays last, also when its device is the stored target (`core.order`)
    ranked.sort(key=lambda pair: (delayed(pair[0]), pair[0].device_id != prefer))
    # the bookings of every ranked candidate in one batch (ADR-1191: a fixed number of statements, where one read per
    # candidate read each moving task's need on its own); the first with room wins, as before
    booked = booked_many(connection, [item.device_id for item, _fit in ranked], now, without=chosen.task_id)
    for item, _fit in ranked:
        if has_room(item, chosen.need_mib, booked[str(item.device_id)]):
            return targets[item.device_id]
    return None
