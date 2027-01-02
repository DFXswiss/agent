"""U-HUB-operations (timing, rule E-87, ADR-1191 sections 2 and 6): the paths rule E-92 changes for a child's device
(ADR-1774 gap V5), each single call measured at a volume like production's.

The estate: the scene's two devices and `DEVICES` copies of the parent's device, all assigned to the workgroup, online,
with a fresh load score and room for children, so the order of a child's candidates (`placement.order`) judges every
one of them; `SESSIONS` ended main sessions spread over the devices, as the occupancy count reads them. A placement
reads the bookings of all its candidates at once (`placement.with_room`: `room.booked_many`, with the needs of the
tasks a move books there in one batched read, `room.need_many`); the estate books no move, so that batch sends no
statement here, and at most four whatever the number of moving tasks, whose rows examined grow neither with a moving
task's ended sessions nor with the queues of other tasks (`tests/platform/hub/capacity/test_moves.py`,
`test_the_batched_needs_read_no_ended_session_and_no_queue_of_another_task`); no time of them is measured here.

Measured (each of `TRIES` calls on its own, the slowest held to the bound):

- `placement.device_for`, the first placement of a child (the registration's transaction calls it);
- `child_retry.device_for`, the placement of the attempt after a refusal: every device of the estate announces
  `subagent.retry`, and the test asserts that it names a device other than the parent's before it is measured;
- `POST /v1/device/operations` registering a `subagent.request`, at the hub (`HubTime`: from the request handed to the
  application to the last byte of its answer). The route is violation V33 of `docs/platform/hub-call-inventory.md`
  (single registrations over 100 ms on other operation types, before this change): measured here for the record of
  the child's registration and held to the bound as well;
- then with every device full (`_full_phase`, rule E-92: no device is named, the child waits): `device_for`, its
  statement of whether such a child could ever start (`placement.other_mover`, `load.other_structural_sql`, measured on
  its own as well), the registration of a waiting child, the sweep's read and filter of a waiting child
  (`child_retry.waiting`, then `child_retry.waiting_candidates`), the statement the sweep adds (`child_retry.leftovers`,
  one batch of the oldest waiting first children: off for the leftovers, on for the overdue ones), the parent's
  `remote_children` (`remote.listing`, whose statement then reads the reason of a waiting child), the registration's
  count of the sessions of a task that have not ended (`placement.task_full`, `_task_counts`) with `OTHERS` waiting
  first children of other tasks on other devices beside it - for the parent's task at its bound (the worst case) and
  for a task below it (the common case) -, the registration's count of the first children that wait for the sessions
  of a device (`placement.device_full`, `_device_counts`) beside the same `OTHERS` - for the parent's device at its
  bound and for another device below it -, the parent's `GET /v1/device/state`
  and `PUT /v1/tasks/{task}/placement` while `TRIES` children wait, with the switch on and then rolled off (either way
  it queues the re-run of the workgroup on the scheduler's signal thread after its commit, ADR-2431:
  `signals.on_waiting`, `signals.on_workgroup`; that pass's read of the waiting sessions leaves the children out in its
  SQL while the switch is off, `reschedule.FIRSTS_OUT`), and after each of those requests the pass it queued: the test
  waits for the worker (`signals.wait`), so no pass overlaps the next measured request, and holds every statement of
  the pass (owner `signal scheduler`) to the bound - every one held to the bound.

The test runs with the switch `child_anywhere` as the test feature file binds it (on). It also runs on the base of the
pull request (`develop`), where `placement.order` and `child_retry.waiting` do not exist and it takes their former
calls, so a run on each can compare the same scene; such a comparison is only as good as the runs that made it.
Before the paths of a waiting child are measured, the test asserts that they run their waiting branch: on the head
every registration of `_full_phase` made a first child without a device whose request lives, for want of room
(`capacity_exhausted`), `child_retry.leftovers` finds a full batch of them and the parent's listing names them; on the
base, the expectation of `develop`, no child waits without a device and none is listed as a child elsewhere. The clock
moves 1 s per registration, so before every registration and every measured step the estate gets a heartbeat and a load
measurement at the hub's clock (`_fresh`), and the phases assert that every device of the estate, online with a fresh
score, reaches the filter (`_reaching`). The timing support (`BOUND`, `TRIES`, `DEVICES`, `_slowest`, `HubTime`) is the
one of `tests/platform/hub/scheduler/test_runner_version_timing.py`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_hub import config
from agent_hub.device.features import SUBAGENT_RETRY
from agent_hub.http import timing
from agent_hub.operations import placement, remote
from agent_hub.scheduler import core, load, reschedule
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.scheduler.core import Candidate
from agent_hub.sessions import child_retry
from agent_hub.sessions.taskstate import TaskRow, lock_task
from agent_hub.usage import binding
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import CAPACITY
from tests.platform.hub.operations.support import CHILD_NEED, Ops
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import (
    _TASK_VALUES,
    _TASKS,
    BOUND,
    DEVICES,
    TRIES,
    V7,
    HubTime,
    _copied,
    _slowest,
)

SESSIONS = 200_000
SUBAGENT = "subagent.request"
_DEVICES = f"""
WITH made AS (SELECT {V7} AS id FROM generate_series(1, %(count)s))
, principals AS (INSERT INTO hub.principal (id, kind, created_at) SELECT id, 'device', now() FROM made RETURNING id)
, devices AS (
  INSERT INTO hub.device SELECT (jsonb_populate_record(d, jsonb_build_object('id', p.id,
    'kem_pub', '\\x' || md5(random()::text) || md5(random()::text),
    'sig_pub', '\\x' || md5(random()::text) || md5(random()::text),
    'load_score', 20 + (random() * 60)::int))).*
  FROM principals p, hub.device d WHERE d.id = %(device)s RETURNING id)
, members AS (
  INSERT INTO hub.org_member SELECT (jsonb_populate_record(m, jsonb_build_object('principal_id', v.id))).*
  FROM devices v, hub.org_member m WHERE m.principal_id = %(device)s RETURNING principal_id)
, assigned AS (
  INSERT INTO hub.wg_device SELECT (jsonb_populate_record(a, jsonb_build_object('device_id', n.principal_id))).*
  FROM members n, hub.wg_device a WHERE a.device_id = %(device)s RETURNING device_id)
INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at, runner_reported)
SELECT device_id, 'test', %(now)s, %(now)s, true FROM assigned
"""
_WRAPS = """
INSERT INTO hub.key_wrap SELECT (jsonb_populate_record(k, jsonb_build_object('recipient_id', a.device_id))).*
FROM hub.wg_device a, hub.key_wrap k
WHERE k.recipient_id = %(device)s AND a.device_id NOT IN (%(device)s, %(other)s) AND a.unassigned_seq IS NULL
"""
TASKS = 20_000
_SESSIONS = """
WITH d AS (SELECT array_agg(id) AS a FROM hub.device),
  t AS (SELECT array_agg(id) AS a FROM hub.task WHERE id <> %(task)s)
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at, ended_at)
SELECT {v7}, t.a[1 + i %% cardinality(t.a)], %(org)s, %(wg)s, %(owner)s, d.a[1 + i %% cardinality(d.a)], 0,
  'stopped', %(now)s, %(now)s
FROM d, t, generate_series(1, %(count)s) i
""".replace("{v7}", V7)
"""The ended main sessions of `TASKS` other tasks spread over the devices (never the parent's task, whose own
records a production task keeps small)."""
_FRESH = """
WITH assigned AS (SELECT device_id FROM hub.wg_device WHERE wg_id = %(wg)s AND unassigned_seq IS NULL)
, beat AS (
  UPDATE hub.device_presence SET last_heartbeat_at = %(now)s, disconnected_at = NULL
  WHERE device_id IN (SELECT device_id FROM assigned))
UPDATE hub.device SET load_measured_at = %(now)s WHERE id IN (SELECT device_id FROM assigned)
"""
"""A heartbeat with a load measurement at the hub's clock for every device of the workgroup, as the hub stores one
(`last_heartbeat_at`, `load_measured_at`): the clock of a registration loop moves 1 s per call, past the online window
and the freshness of a score (30 s each) within one phase, so `_fresh` renews both before every measured call."""


def _fresh(ops: Ops, owner: psycopg.Connection[Any]) -> None:
    """Every device of the estate online with a fresh load score at the hub's clock (`_FRESH`)."""
    with owner.transaction():
        owner.execute(_FRESH, {"wg": ops.desk.wg, "now": ops.hub.clock()})


def _reaching(found: list[Candidate], now: datetime) -> None:
    """The candidates the filter of a child judges: every device of the estate online with a fresh load score (the
    scene's two and `DEVICES` copies), never an estate gone offline or stale by the clock of the registrations."""
    fresh = [item for item in found if item.online and item.load is not None and item.load.fresh(now)]
    assert len(fresh) >= DEVICES + 2, (len(fresh), len(found))


def _estate(ops: Ops, owner: psycopg.Connection[Any]) -> tuple[str, str]:
    """The volume of the module docstring; a task with its working parent on the scene's device."""
    desk = ops.desk
    capacity = {**CAPACITY, "vm_memory_budget_mib": 65536, "memory_free_mib": 8 * CHILD_NEED}
    desk.online(ops.device, capacity)
    desk.online(ops.scene.other_device, capacity)
    # both announce `subagent.retry` beside the default `capacity.move`, and so does every copy below: the attempt
    # after a refusal (`child_retry.fitting`) judges every device of the estate, never an empty list
    desk.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id IN (%s, %s)",
        SUBAGENT_RETRY,
        ops.device.id,
        ops.scene.other_device.id,
    )
    task, parent = ops.session()
    values: dict[str, Any] = {
        "device": ops.device.id,
        "other": ops.scene.other_device.id,
        "now": ops.hub.clock(),
        "task": task,
        "org": desk.org,
        "wg": desk.wg,
        "owner": ops.scene.writer.id,
    }
    with owner.transaction():
        owner.execute(_DEVICES, {**values, "count": DEVICES})
        owner.execute(_WRAPS, values)
        owner.execute(_copied(owner, _TASKS, "task", _TASK_VALUES), {**values, "count": TASKS})
        owner.execute(_SESSIONS, {**values, "count": SESSIONS})
        owner.execute("ANALYZE hub.device, hub.task, hub.session, hub.wg_device, hub.key_wrap, hub.device_presence")
    return task, parent


_FULL = """
UPDATE hub.device SET capacity = capacity || jsonb_build_object('vm_memory_budget_mib', 1048576,
  'memory_free_mib', 1024) WHERE id IN (SELECT device_id FROM hub.wg_device WHERE wg_id = %(wg)s)
"""
"""Every device of the workgroup full: its capacity warning on and no free RAM for a child (rule E-92: no device is
named, the child waits)."""


def _full_phase(
    ops: Ops,
    owner: psycopg.Connection[Any],
    task: str,
    parent: str,
    *,
    hub_time: HubTime,
    figures: dict[str, list[float]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The paths of a child that finds no device with room (module docstring), in this order: the placement, the
    registration, the sweep's read and filter of a waiting child (`child_retry.waiting`, then
    `child_retry.waiting_candidates`), `child_retry.leftovers`, the parent's `remote_children` (`remote.listing`,
    whose statement reads the reason of a waiting child), on the head the registration's count of a task's sessions
    (`_task_counts`), the parent's `GET /v1/device/state` (V1) and `PUT /v1/tasks/{task}/placement`. Each step begins
    with the estate online and its scores fresh (`_fresh`)."""
    with owner.transaction():
        owner.execute(_FULL, {"wg": ops.desk.wg})
        # no VM on its way takes the child either (ADR-3028)
        owner.execute(
            "UPDATE hub.session SET placed_at = created_at - interval '1 minute'"
            " WHERE vm_id IS NULL AND state IN ('requested', 'vm_assigning')"
        )
    _fresh(ops, owner)
    _full_placement(ops, task, figures)
    children = _full_registrations(ops, owner, parent, hub_time=hub_time, figures=figures)
    head = hasattr(child_retry, "leftovers")
    _made(ops, children, head=head)
    _fresh(ops, owner)
    _waiting_reads(ops, children, head=head, figures=figures)
    if head:
        _task_counts(ops, owner, task, figures=figures)
    _fresh(ops, owner)
    _full_requests(ops, task, hub_time=hub_time, figures=figures, monkeypatch=monkeypatch)


def _full_placement(ops: Ops, task: str, figures: dict[str, list[float]]) -> None:
    """The placement of a child with no device with room: the head names no device (`Waits`), the base keeps the
    child on its parent's device. Every device of the estate reaches the filter (`_reaching`)."""
    hub = ops.hub
    now, online = hub.clock(), hub.config.device_online_seconds
    with hub.pool.connection() as connection:
        _reaching(load.candidates(connection, ops.desk.wg, now, online), now)
        locked = cast(TaskRow, lock_task(connection, task))
        none = placement.device_for(connection, locked, UUID(ops.device.id), now, online)
        # the head names no device (`Waits`); the base keeps the child on its parent's device
        assert isinstance(none, getattr(placement, "Waits", UUID)), none
        figures["placement.device_for (none with room)"] = _slowest(
            lambda: placement.device_for(connection, locked, UUID(ops.device.id), now, online)
        )
        if hasattr(load, "other_structural"):
            # the head: whether the waiting child could ever start (`placement.other_mover`, one probe of the
            # workgroup's assignments with the conditions of a candidate that do not depend on the moment), measured on
            # its own over the estate's devices; the base has no such statement
            assert placement.other_mover(connection, locked.wg_id, UUID(ops.device.id))
            figures["placement.other_mover (a waiting child's routability)"] = _slowest(
                lambda: placement.other_mover(connection, locked.wg_id, UUID(ops.device.id))
            )
        connection.rollback()


def _full_registrations(
    ops: Ops, owner: psycopg.Connection[Any], parent: str, *, hub_time: HubTime, figures: dict[str, list[float]]
) -> list[str]:
    """The registrations of a child with no device with room, each one request with the estate fresh at its clock
    (`_fresh`); the children they made."""
    hub = ops.hub
    registered: list[float] = []
    children: list[str] = []
    for _ in range(TRIES):
        before = len(hub_time.seconds)
        hub.clock.advance(1)
        _fresh(ops, owner)
        children.append(str(ops.decide(parent, SUBAGENT)[1]["child_session_id"]))
        assert len(hub_time.seconds) == before + 1, "a measured call makes exactly one request"
        registered.append(hub_time.seconds[-1])
    figures["POST /v1/device/operations (subagent.request, none with room)"] = registered
    return children


def _made(ops: Ops, children: list[str], *, head: bool) -> None:
    """What the registrations made, before any path of a waiting child is measured: with the reason of each child's
    first transition."""
    made = ops.desk.rows(
        "SELECT s.device_id IS NULL, s.retry_of IS NULL, s.state, t.reason FROM hub.session s"
        " LEFT JOIN hub.session_transition t ON t.session_id = s.id AND t.seq = 1 WHERE s.id = ANY(%s::uuid[])",
        children,
    )
    assert len(made) == TRIES, made
    if head:
        # the head with the switch on: every registration made a first child that waits without a device because the
        # online devices with fresh scores had no room (`capacity_exhausted`), not because none was online or fresh
        # (`device_offline`, `load_unknown`), so the paths below run their waiting branch, never an empty one
        assert all(row == (True, True, "requested", "capacity_exhausted") for row in made), made
    else:
        # the base (`develop`): no child waits without a device - each is placed, with no room anywhere on its parent's
        assert not any(row[0] for row in made), made


def _waiting_reads(ops: Ops, children: list[str], *, head: bool, figures: dict[str, list[float]]) -> None:
    """The sweep's read and filter of a waiting child, `child_retry.leftovers` and the parent's listing; every device of
    the estate reaches the filter (`_reaching`)."""
    hub = ops.hub
    now, online = hub.clock(), hub.config.device_online_seconds
    with hub.pool.connection() as connection:
        found = load.candidates(connection, ops.desk.wg, now, online)
        _reaching(found, now)
        if head:
            waiting_child = child_retry.waiting(connection, children[-1])
            assert waiting_child is not None, children[-1]
            assert not waiting_child.attempt, waiting_child
            assert waiting_child.live, waiting_child

        def candidates() -> object:
            """The sweep's read and filter of one waiting child; on the base (no `waiting`) its former call."""
            if not hasattr(child_retry, "waiting"):
                return child_retry.candidates(connection, children[-1], found, now)
            child = child_retry.waiting(connection, children[-1])
            return None if child is None else child_retry.waiting_candidates(connection, child, found, now)

        figures["child_retry.waiting + candidates (waiting child)"] = _slowest(candidates)
        if head:
            # the one statement the job adds while the switch is off: one batch of the oldest waiting first children
            start, limit = child_retry.BEGINNING, reschedule.LEFTOVERS_PER_PASS
            batch = child_retry.leftovers(connection, start, limit)
            # it finds a full batch of the waiting first children above (none is measured on an empty result)
            assert {UUID(child) for child in children} >= {row[0] for row in batch}, batch
            assert len(batch) == min(TRIES, limit), batch
            figures[f"child_retry.leftovers ({len(batch)} of {TRIES} first children waiting)"] = _slowest(
                lambda: child_retry.leftovers(connection, start, limit)
            )
        listed = remote.listing(connection, UUID(ops.device.id), now)
        # the parent's device lists the waiting children on the head (children elsewhere); on the base they are on it
        assert head == ({item["session_id"] for item in listed} >= set(children)), listed
        figures["remote.listing (parent's device)"] = _slowest(
            lambda: remote.listing(connection, UUID(ops.device.id), now)
        )


OTHERS = 1_000
_OTHERS_WAITING = """
WITH d AS (SELECT array_agg(id) AS a FROM hub.device WHERE id <> %(device)s),
  t AS (SELECT array_agg(id) AS a FROM hub.task WHERE id <> %(task)s),
  parents AS (
    INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)
    SELECT {v7}, t.a[1 + i %% cardinality(t.a)], %(org)s, %(wg)s, %(owner)s, d.a[1 + i %% cardinality(d.a)], 0,
      'working', %(now)s
    FROM d, t, generate_series(1, %(count)s) i RETURNING id, task_id, device_id)
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, parent_device_id, depth, state,
  created_at)
SELECT {v7}, p.task_id, %(org)s, %(wg)s, %(owner)s, p.id, p.device_id, 1, 'requested', %(now)s FROM parents p
RETURNING id, parent_session_id, task_id, parent_device_id
""".replace("{v7}", V7)
"""`OTHERS` other tasks, each with a working main session on a device other than the parent's and one first child that
waits without a device (the rows of a registration, without their transitions, with the device of its parent as
`agent_hub.operations.children.create_child` writes it): the waiting first children of other tasks and devices beside
the parent's task and device while the registration's counts of a task's sessions and of a device's waiting first
children are measured."""


def _device_counts(ops: Ops, other: UUID, *, figures: dict[str, list[float]]) -> None:
    """The registration's count of the first children that wait for the sessions of a device (`placement.device_full`,
    Review 2 of #2046 at eb162196, finding 2) with `_OTHERS_WAITING` beside it: for the parent's device at its bound -
    the bound set to the `TRIES` children of its parent that wait - and for another device of the estate below the
    upper bound of the setting (`config.MAX_SUBAGENT_DEVICE_WAITING`) with its share of the `OTHERS`."""
    device = UUID(ops.device.id)
    [(waiting,)] = ops.desk.rows(
        "SELECT count(*) FROM hub.session WHERE parent_device_id = %s AND device_id IS NULL AND state = 'requested'",
        ops.device.id,
    )
    assert int(waiting) >= TRIES, waiting  # the `TRIES` children of the parent that wait (`_made`)
    bound = int(waiting)
    with ops.hub.pool.connection() as connection:
        assert placement.device_full(connection, device, bound)
        figures[f"placement.device_full (at its bound of {bound}, {OTHERS} other first children waiting)"] = _slowest(
            lambda: placement.device_full(connection, device, bound)
        )
        assert not placement.device_full(connection, other, config.MAX_SUBAGENT_DEVICE_WAITING)
        figures[f"placement.device_full (another device below its bound, {OTHERS} waiting)"] = _slowest(
            lambda: placement.device_full(connection, other, config.MAX_SUBAGENT_DEVICE_WAITING)
        )


def _task_counts(ops: Ops, owner: psycopg.Connection[Any], task: str, *, figures: dict[str, list[float]]) -> None:
    """The registration's count of the sessions of a task that have not ended (`placement.task_full`) with
    `_OTHERS_WAITING` beside it, ended again afterwards so the later steps measure the scene as before: for the
    parent's task at its bound - the worst case: the bound set to the sessions the task holds, its parent, the `TRIES`
    children placed with room and the `TRIES` that wait, more entries than the default of the hub setting
    `AGENT_HUB_SUBAGENT_MAX_TASK_LIVE` - and for one of the other tasks below it (the common case: its parent and its
    waiting child)."""
    values: dict[str, Any] = {
        "device": ops.device.id,
        "task": task,
        "org": ops.desk.org,
        "wg": ops.desk.wg,
        "owner": ops.scene.writer.id,
        "now": ops.hub.clock(),
        "count": OTHERS,
    }
    with owner.transaction():
        made = owner.execute(_OTHERS_WAITING, values).fetchall()
    assert len(made) == OTHERS, len(made)
    [(live,)] = ops.desk.rows(
        "SELECT count(*) FROM hub.session WHERE task_id = %s AND state NOT IN ('stopped', 'failed')", task
    )
    assert int(live) > TRIES, live  # at least the parent and the `TRIES` children that wait (`_made`)
    bound = int(live)
    below = UUID(str(made[0][2]))
    with ops.hub.pool.connection() as connection:
        assert placement.task_full(connection, UUID(task), bound)
        figures[f"placement.task_full (at its bound of {live}, {OTHERS} other tasks waiting)"] = _slowest(
            lambda: placement.task_full(connection, UUID(task), bound)
        )
        assert not placement.task_full(connection, below, bound)
        figures[f"placement.task_full (a task below its bound, {OTHERS} other tasks waiting)"] = _slowest(
            lambda: placement.task_full(connection, below, bound)
        )
    _device_counts(ops, UUID(str(made[0][3])), figures=figures)
    ended = [row[0] for row in made] + [row[1] for row in made]
    with owner.transaction():
        owner.execute(
            "UPDATE hub.session SET state = 'stopped', ended_at = %s WHERE id = ANY(%s)", (values["now"], ended)
        )


def _full_requests(
    ops: Ops, task: str, *, hub_time: HubTime, figures: dict[str, list[float]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The parent's `GET /v1/device/state` and `PUT /v1/tasks/{task}/placement` while the children wait, the latter
    with the switch on and then rolled off (either way the re-run queued on the signal thread after the request's
    commit, ADR-2431; off, that pass's read of the waiting sessions leaves the children out in its SQL,
    `reschedule.FIRSTS_OUT`)."""
    state: list[float] = []
    for _ in range(TRIES):
        before = len(hub_time.seconds)
        response = ops.fleet.client(ops.device).get("/v1/device/state")
        assert response.status_code == 200, response.text
        state.append(hub_time.seconds[-1])
        assert len(hub_time.seconds) == before + 1
    figures["GET /v1/device/state (parent's device)"] = state
    # the request that has the scheduler re-run for the workgroup while its children wait (Review 2 of #1845, defect
    # 2): releasing the task's chosen device (`device_id` null, which the writer may) queues it like any choice
    waiting = _waiting_count(ops)
    puts, passes = _puts(ops, task, hub_time, monkeypatch)
    figures[f"PUT /v1/tasks/{{task}}/placement ({waiting} sessions waiting)"] = puts
    if passes:
        figures[f"the worker's pass after it, its slowest statement ({waiting} sessions waiting)"] = passes
    monkeypatch.setitem(load._bound, "child_anywhere", False)
    waiting = _waiting_count(ops)
    puts, passes = _puts(ops, task, hub_time, monkeypatch)
    figures[f"PUT /v1/tasks/{{task}}/placement, switch off ({waiting} sessions waiting)"] = puts
    if passes:
        # finding 3 of Review 1 at 30a48f7: the pass the request queues reads the waiting sessions with the `TRIES`
        # first children left waiting from the time the switch was on; it runs on the worker, measured there
        figures[f"the worker's pass after it, switch off, its slowest statement ({waiting} sessions waiting)"] = passes


WORKER = "signal scheduler"
"""The owner of the statements of the scheduler's worker (`agent_hub.scheduler.signals`, `timing.owned`)."""


def _waiting_count(ops: Ops) -> int:
    """The sessions of the workgroup that wait without a device."""
    return int(
        ops.desk.rows(
            "SELECT count(*) FROM hub.session WHERE device_id IS NULL AND state = 'requested' AND wg_id = %s",
            ops.desk.wg,
        )[0][0]
    )


def _puts(ops: Ops, task: str, hub_time: HubTime, monkeypatch: pytest.MonkeyPatch) -> tuple[list[float], list[float]]:
    """`TRIES` requests `PUT /v1/tasks/{task}/placement`, each measured at the hub, and the pass of the scheduler's
    worker each queues (`signals.on_workgroup`, ADR-2431): after every request the test waits for the worker
    (`signals.wait`), so no pass overlaps the next measured request, and takes the slowest statement of that pass under
    `signal scheduler` from a fresh measure (`timing.TIMINGS`). The request times and the slowest statement of each
    pass."""
    chosen: list[float] = []
    passes: list[float] = []
    browser = ops.scene.writer.browser
    scheduler_signals.wait()
    for _ in range(TRIES):
        measure = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", measure)
        before = len(hub_time.seconds)
        response = browser.put(f"/v1/tasks/{task}/placement", json={"device_id": None, "vm_id": None})
        assert response.status_code == 200, response.text
        chosen.append(hub_time.seconds[-1])
        assert len(hub_time.seconds) == before + 1
        scheduler_signals.wait()
        worker = [item for item in measure.snapshot().statements if item.owner == WORKER]
        if hasattr(core, "after_answer"):
            # the head (ADR-2431): the request queued the pass; the base (`develop`) runs it inside the request
            assert worker, "the request queued a pass of the worker"
            passes.append(max(item.largest for item in worker))
    return chosen, passes


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_placement_of_a_child_answers_within_the_maximum_at_production_volume(
    ops: Ops, migrated_db: HubDatabase, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = ops.hub
    # the parent's task holds the `TRIES` children placed with room when its `TRIES` children that wait are registered:
    # its bound of sessions leaves room for all of them (the base has no bound)
    monkeypatch.setattr(binding, "task_live_max", lambda: 2 * TRIES + 1, raising=False)
    task, parent = _estate(ops, owner)
    quiet(
        migrated_db,
        "hub.principal",
        "hub.device",
        "hub.org_member",
        "hub.wg_device",
        "hub.key_wrap",
        "hub.task",
        "hub.session",
    )
    now, online = hub.clock(), hub.config.device_online_seconds
    parent_device = UUID(ops.device.id)
    figures: dict[str, list[float]] = {}
    with hub.pool.connection() as connection:
        row = lock_task(connection, task)
        assert row is not None
        locked: TaskRow = row
        found = load.inputs(connection, locked.wg_id, now, online, owner=locked.owner_id, task=locked.id).candidates
        assert len(placement.order(found, now) if hasattr(placement, "order") else found) >= DEVICES, len(found)
        # with room on every device a child gets one, on the head and on the base: the path measured is a placement
        assert isinstance(placement.device_for(connection, locked, parent_device, now, online), UUID)
        figures["placement.device_for"] = _slowest(
            lambda: placement.device_for(connection, locked, parent_device, now, online)
        )
        # the attempt's placement names a device other than the parent's (the estate announces `subagent.retry`): the
        # path measured filters and books every candidate, never an empty list
        retried = child_retry.device_for(connection, locked, parent_device, now)
        assert isinstance(retried, UUID), retried
        assert retried != parent_device, retried
        figures["child_retry.device_for"] = _slowest(
            lambda: child_retry.device_for(connection, locked, parent_device, now)
        )
        connection.rollback()
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    registered: list[float] = []
    for _ in range(TRIES):
        before = len(hub_time.seconds)
        hub.clock.advance(1)
        _fresh(ops, owner)
        ops.decide(parent, SUBAGENT)
        assert len(hub_time.seconds) == before + 1, "a measured call makes exactly one request"
        registered.append(hub_time.seconds[-1])
    figures["POST /v1/device/operations (subagent.request)"] = registered
    _full_phase(ops, owner, task, parent, hub_time=hub_time, figures=figures, monkeypatch=monkeypatch)
    print(
        "\n".join(
            f"E-92 V5 {name}: {max(found) * 1000:.1f} ms; median"
            f" {sorted(found)[len(found) // 2] * 1000:.1f} ms; every call ms {[round(v * 1000, 1) for v in found]}"
            for name, found in figures.items()
        )
    )
    assert all(max(found) < BOUND for found in figures.values()), figures
