"""U-HUB-capacity (timing, rule E-87, ADR-1191 sections 2 and 6): `POST /v1/device/work-start` (WORK-START), the
central admission of a VM start, measured each single call at a volume like production's; every path answers within
the maximum.

The estate is the one of `tests/platform/hub/scheduler/test_runner_version_timing.py` (`DEVICES` devices of the scene's
organization, all assigned to its workgroup, online and with a fresh load score, `TASKS` tasks, `SESSIONS` ended and
`RESTING` resting main sessions spread over them), plus `CLOSED` closed tickets and `WAITING` open waiting tickets of
other devices in `hub.work_start`, and `MAINS` idle main sessions on the scene's device, the caller.

Measured, `TRIES` calls each, at the hub (ADR-1191 section 2: from the request handed to the application to the last
byte of its answer, `HubTime`; the time at the client holds the harness's contract check and is printed only). No
request judges a start (V23): it opens or keeps its ticket and leaves the judgement to the hub's worker, and the next
poll tells what that decided. A call "judged in full" below is these two requests with the worker's judgement between
them (`told.Told`); its figure is the slower one of the two, each held to the maximum, and each statement of the
judgement is in the statement budget of the test:

- `renewal`: the poll of a live grant (the fast path: it renews the lease).
- `waiting`: the poll of a ticket whose retry time has not come (the fast path of a waiting ticket).
- `due poll`: the poll of a waiting ticket whose retry time has passed: the unlocked read finds it due and hands it to
  the judgement in full at once (`starts._unjudged`, #1850); the device's one grant stays with another ticket, so it
  waits again.
- `admission, grant`: a new ticket judged in full - the candidates of the workgroup, the occupancy of every device under
  the placement lock and the plan of a move - where no device may take the move (no `capacity.move`), so every better
  device is passed and the caller's own device gets the grant.
- `admission, move`: a new ticket of another idle main session judged in full where every device announced
  `capacity.move`: the hub asks the release of the session to the least occupied device (`rebalance.consider`); once
  the caller's device asked its releases of the round, the later tries judge the same moves and get the grant. With the
  switch `central_images` on, each move reads the RAM of the live image builds again under the lock (`room.pick`,
  `diskroom.IMAGE_MEMORY_SQL`), one statement more; off, none.
- `admission, targets booked full`: as the last, but every other device books a move that leaves it no room
  (`_BOOKED_FULL`): the admission weighs at most `starts.WEIGHED` targets with their bookings and grants the start on
  the caller's device.
- `admission, refused by the cap of every work VM` (ADR-2054): a new ticket of the kind `work` above one core while the
  switch `work_vm_one_core_all` is on: the session check and the close of the caller's own ticket, with no placement
  lock and no task or session row lock, then the answer `impossible` with the reason `cap`. It first reads whether the
  session has a running `test.run` (`starts.TEST_RUNNING`), beside `OPERATIONS` ended ones.
- `admission, test VM above the cap` (#2481): the same with a running `test.run` of the session on the caller, whose
  test VM the rule does not cap: judged in full after that read.
- `admission, no grant, room elsewhere weighed` (ML-18, the record of room elsewhere, `starts._room_elsewhere`): a new
  ticket of an idle main session whose device has 8 GiB of disk now, while every other device has the disk but books a
  move that leaves it no room (`_BOOKED_FULL`) and no device announces `capacity.move`: no move is weighed, the start
  waits for the disk, and the record reads the bookings of `starts.WEIGHED` devices, all in vain.
- `admission of a subagent, no grant, room elsewhere weighed`: the same for a new ticket of a subagent on the caller
  (`pinned`): the judgement of its own device, then the workgroup's candidates read for the record alone (without a
  turn of the scheduler) and the same `starts.WEIGHED` bookings.
- `admission, grant beside an open grant` (ML-15, "Several grants per device" of `starts`): the caller reports its
  measured disk and its free RAM (`_SEVERAL`) and holds the open grant of another session; a new ticket judged in full
  is granted beside it, after one probe of the open grant and the caller's bookings (`starts._beside`). Before ML-15
  the same call waited `busy` behind the device's one grant.
- `due poll during a rollout` (PR 3021): the due poll while a release request holds the caller's device closed: the
  judgement also reads the rollout and marks the ticket (`starts._rollout`), two statements by primary key.
- `rollout marks`: these two statements alone, on tickets of the caller among every ticket of the estate.
- `new ticket, due poll, refuse, each under a held lock` (V23, ML-19): the same estate while another connection holds
  the audit and the placement lock for `HOLD_S` from before the request: it answers as with free locks, and the worker
  (`agent_hub.capacity.later`) judges the ticket over the whole estate once the lock is free.
- `disk reservations`: the disk the hub granted since each device last measured (`diskroom.reservations`, #1855) over
  every device of the estate at once, as the session placement asks it (`scheduler.load.candidates`); the work start
  asks it for its caller. Every closed ticket holds its old grant time, `RECENT_GRANTS` grants and `LIVE_VMS` new live
  VMs per device fall into the window, and `VM_HISTORY` VMs - nearly all deleted, as the hub keeps them - lie behind
  them; its plan reads both tables by their indexes (Review 1 of #1855).
"""

from __future__ import annotations

import dataclasses
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from agent_hub.capacity import later, room, starts
from agent_hub.features import WORK_VM_ONE_CORE_ALL, Switches
from agent_hub.http import maximum
from agent_hub.scheduler import diskroom, occupancy
from tests.platform.hub.capacity.told import Told
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.images.occupancy_switch import Switched
from tests.platform.hub.orgs.support import World, new_id
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import (
    _DEVICES,
    _PRESENCE,
    _SESSION_VALUES,
    _SESSIONS,
    _TASK_VALUES,
    _TASKS,
    DEVICES,
    RESTING,
    SEEDED,
    SESSIONS,
    TASKS,
    HubTime,
    _copied,
)
from tests.platform.hub.seeding import seeding
from tests.platform.hub.tasks.support import Desk

PATH = "/v1/device/work-start"
GRANT = frozenset({"grant"})
BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call within the maximum, each single one."""
TRIES = 20
HOLD_S = 1.5 * maximum.DEFAULT_SECONDS
"""How long another connection holds both locks around each request of the paths under a held lock: over the maximum, so
a request that waits for them is seen."""
MAINS = 9 * TRIES + 1
"""The idle main sessions on the caller: one for the renewal and the waiting poll (and the open grant beside which the
tenth path is granted), one per admission of the nine admission paths of main sessions (the subagents of the ninth
are children of the eighth's)."""
_DISK = (
    "UPDATE hub.device SET capacity = capacity || jsonb_build_object('workvm_disk_room_mib', 8192,"
    " 'workvm_disk_pool_mib', %s, 'workvm_disk_max_mib', CASE WHEN id = %%(caller)s THEN %s ELSE %s END)"
)
_DISK_LATER = _DISK % (0, 61440, 192512)
"""WORK-DISK: the caller gives one VM at most 60 GiB, every other device 188 GiB but has 8 GiB now."""
_DISK_NEVER = _DISK % (0, 61440, 61440)
"""Every device gives one VM at most 60 GiB: no device can ever hold 8 cores."""
_DISK_YIELD = _DISK % (184320, 192512, 192512)
"""The caller's ready agent pool adds 180 GiB: 8 cores fit with it."""
_DISK_ELSEWHERE = (
    "UPDATE hub.device SET features = array_remove(features, 'capacity.move'), capacity = capacity ||"
    " jsonb_build_object('workvm_disk_room_mib', CASE WHEN id = %(caller)s THEN 8192 ELSE 1048576 END,"
    " 'workvm_disk_pool_mib', 0, 'workvm_disk_max_mib', 192512)"
)
"""ML-18: the caller has 8 GiB of disk now (it waits for the disk), every other device 1 TiB less what the hub granted
there since it measured, and no device takes part in moves: only the record of room elsewhere weighs other devices."""
_DISK_RESTORED = (
    "UPDATE hub.device SET features = array_append(array_remove(features, 'capacity.move'), 'capacity.move'),"
    " capacity = capacity || jsonb_build_object('workvm_disk_room_mib', 8192, 'workvm_disk_pool_mib', 184320,"
    " 'workvm_disk_max_mib', 192512)"
)
"""The disk and the features of the estate before the paths of ML-18 (the pool's disk path, every device with
`capacity.move`), for the due poll after them."""
_SEVERAL = (
    "UPDATE hub.device SET features = array_remove(features, 'capacity.move'), capacity = capacity ||"
    " jsonb_build_object('disk_container_free_mib', 10485760, 'disk_container_growth_mib', 0,"
    " 'memory_free_mib', 4000000) WHERE id = %(caller)s"
)
"""ML-15: the caller reports its measured disk (10 TiB free, nothing growing) beside its free RAM, so it may hold
several grants (`starts.several`), and takes part in no move: every start of the path stays on it. Its RAM holds the
session VMs its main sessions, placed a moment ago without a VM, wait for (ADR-3028)."""
_ONE_AT_A_TIME = (
    "UPDATE hub.device SET features = array_append(array_remove(features, 'capacity.move'), 'capacity.move'),"
    " capacity = (capacity - 'disk_container_free_mib' - 'disk_container_growth_mib')"
    " || jsonb_build_object('memory_free_mib', 1000000) WHERE id = %(caller)s"
)
"""The caller as before `_SEVERAL`, for the due poll after it."""
_ROLLOUT = (
    "UPDATE hub.device SET placement_paused_at = %(now)s, placement_paused_release = repeat('a', 64),"
    " placement_pause_reason = 'Production release' WHERE id = %(caller)s"
)
"""PR 3021: a release request holds the caller closed (`agent_hub.release.rollout`)."""
_ROLLOUT_ENDED = (
    "UPDATE hub.device SET placement_paused_at = NULL, placement_paused_release = NULL, placement_pause_reason = NULL"
    " WHERE id = %(caller)s"
)
"""The caller open again, as before `_ROLLOUT`."""
CLOSED = 1_000_000
"""Closed tickets: the hub keeps every ticket (E-66); a million is months of starts of the whole fleet."""
WAITING = 200
"""Open waiting tickets of other devices, due at the measured time: the yield's query reads past them."""
_BOOKED_FULL = """
UPDATE hub.session s SET release_target = b.device_id, release_requested_at = %(now)s, release_closed_at = NULL,
  release_need_mib = 2000000, release_cut = false
FROM (SELECT DISTINCT ON (x.device_id) x.id, x.device_id FROM hub.session x
  WHERE x.state = 'stopped' AND x.device_id <> %(caller)s
    AND NOT EXISTS (SELECT 1 FROM hub.session m WHERE m.task_id = x.task_id AND m.device_id = %(caller)s)
  ORDER BY x.device_id, x.id) b
WHERE s.id = b.id
"""
"""One open release mark on every device but the caller whose booked need (2,000,000 MiB) leaves it no room: every
target of a move is weighed in vain (the path Review 1 of #1536 measured at 187 ms before `starts.WEIGHED`). The marks
leave out the tasks of the measured main sessions: a mark on such a task would book its own need, so its plan would
keep no target and nothing would be weighed."""
ROOMY = {
    "vm_memory_budget_mib": 1_048_576,
    "vm_memory_used_mib": 8192,
    "pool_ready": 2,
    "memory_free_mib": 1_000_000,
}
"""The capacity of every device of the estate (the copies take the caller's): room for the `MAINS` sessions."""
_CLOSED = """
WITH s AS (SELECT array_agg(id) AS a FROM hub.session WHERE state = 'stopped'),
  d AS (SELECT array_agg(id) AS a FROM hub.device)
INSERT INTO hub.work_start (session_id, ticket, caller, kind, cpus, memory_mib, created_at, expires_at, retry_at,
  closed_at, granted_at, disk_mib)
SELECT s.a[1 + i %% cardinality(s.a)], lpad(to_hex(i), 16, '0'), d.a[1 + i %% cardinality(d.a)], 'work', 2, 4096,
  %(now)s - interval '1 day', %(now)s - interval '1 day', %(now)s - interval '1 day', %(now)s - interval '1 day',
  %(now)s - interval '1 day', 30720
FROM s, d, generate_series(1, %(count)s) i
"""
RECENT_GRANTS = 5
"""Closed grants per device within the reservations' window (`diskroom.WINDOW`), after its last measurement."""
_RECENT_GRANTS = """
WITH s AS (SELECT array_agg(id) AS a FROM hub.session WHERE state = 'stopped'),
  d AS (SELECT array_agg(id) AS a FROM hub.device)
INSERT INTO hub.work_start (session_id, ticket, caller, kind, cpus, memory_mib, created_at, expires_at, retry_at,
  closed_at, granted_at, disk_mib)
SELECT s.a[1 + i %% cardinality(s.a)], 'e' || lpad(to_hex(i), 15, '0'), d.a[1 + i %% cardinality(d.a)], 'work', 2,
  4096, %(now)s - interval '2 minutes', %(now)s, %(now)s, %(now)s - interval '1 minute', %(now)s - interval '2 minutes',
  30720
FROM s, d, generate_series(1, %(count)s * cardinality(d.a)) i
"""
RUN_HISTORY = 200_000
"""Attempts of placed test runs the fleet ever had (`hub.run_placement`, ADR-1776): the hub keeps every ended one."""
_RUN_HISTORY = """
WITH w AS (SELECT seq, session_id, caller FROM hub.work_start WHERE closed_at IS NOT NULL AND ticket NOT LIKE 'e%%'
  ORDER BY seq LIMIT %(count)s)
INSERT INTO hub.run_placement (id, work_start, operation_id, session_id, task_id, source, target, cpus, memory_mib,
  disk_mib, state, reason, created_at, expires_at, ended_at)
SELECT gen_random_uuid(), w.seq, gen_random_uuid(), w.session_id, s.task_id, w.caller, w.caller, 2, 4096, 30720,
  'ended', 'disk', %(now)s - interval '1 day', %(now)s - interval '1 day', %(now)s - interval '1 day'
FROM w JOIN hub.session s ON s.id = w.session_id
"""
_LIVE_RUNS = """
INSERT INTO hub.run_placement (id, work_start, operation_id, session_id, task_id, source, target, cpus, memory_mib,
  disk_mib, state, created_at, expires_at)
SELECT gen_random_uuid(), w.seq, gen_random_uuid(), w.session_id, s.task_id, w.caller, w.caller, 2, 4096, 30720,
  'placed', %(now)s - interval '2 minutes', %(now)s + interval '1 minute'
FROM hub.work_start w JOIN hub.session s ON s.id = w.session_id WHERE w.ticket LIKE 'e%%'
"""
"""One live attempt of a placed run per recent grant, placed on the grant's device after its last measurement: the
reservations count both (`RECENT_GRANTS` grants and as many attempts per device)."""
OPERATIONS = 200_000
"""Ended `test.run` operations of the caller's idle sessions: the hub keeps every operation (E-66)."""
_OPERATIONS = """
WITH s AS (SELECT array_agg(id ORDER BY id) AS a FROM hub.session WHERE state = 'idle' AND device_id = %(caller)s)
INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, created_at)
SELECT gen_random_uuid(), x.org_id, x.wg_id, x.task_id, x.id, x.device_id, x.owner_id, 'test.run', 'succeeded',
  %(now)s - make_interval(secs => i)
FROM s CROSS JOIN generate_series(1, %(count)s) i JOIN hub.session x ON x.id = s.a[1 + i %% cardinality(s.a)]
"""
_TEST_RUNS = """
INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, created_at)
SELECT gen_random_uuid(), x.org_id, x.wg_id, x.task_id, x.id, x.device_id, x.owner_id, 'test.run', 'executing', %(now)s
FROM hub.session x WHERE x.id = ANY(%(sessions)s::uuid[])
"""
"""One running `test.run` per session of the path `admission, test VM above the cap`."""
VM_HISTORY = 500_000
"""Session VMs the fleet ever had (`hub.vm`): the hub keeps a deleted row, so the history only grows."""
LIVE_VMS = 3
"""New live session VMs per device within the window, after its last measurement; the rest of the history is old and
deleted."""
_VM_HISTORY = """
WITH d AS (SELECT array_agg(id ORDER BY id) AS a FROM hub.device)
INSERT INTO hub.vm (id, device_id, state, golden_version, cpus, memory_mib, disk_gib, created_at, state_at)
SELECT 'vm-' || lpad(to_hex(i), 8, '0'), d.a[1 + i %% cardinality(d.a)],
  CASE WHEN i <= %(live)s * cardinality(d.a) THEN 'running' ELSE 'deleted' END, 'timing', 2, 4096, 30,
  CASE WHEN i <= %(live)s * cardinality(d.a) THEN %(now)s - interval '1 minute'
    ELSE %(now)s - interval '1 day' - (i %% 9000) * interval '1 hour' END,
  %(now)s - interval '1 minute'
FROM d, generate_series(1, %(count)s) i
"""
_MEASURED_BEFORE = "UPDATE hub.device SET updated_at = %(now)s - interval '5 minutes'"
"""Every device measured last before the recent grants and VMs: each of them counts (`diskroom.RESERVED_SQL`)."""
_WAITING = """
WITH s AS (SELECT array_agg(id) AS a FROM hub.session WHERE state = 'idle'),
  d AS (SELECT array_agg(id) AS a FROM hub.device WHERE id <> %(caller)s)
INSERT INTO hub.work_start (session_id, ticket, caller, kind, cpus, memory_mib, created_at, expires_at, retry_at)
SELECT s.a[1 + i %% cardinality(s.a)], lpad(to_hex(i), 15, '0') || 'f', d.a[1 + i %% cardinality(d.a)], 'work', 2,
  4096, %(now)s, %(now)s + interval '1 hour', %(now)s
FROM s, d, generate_series(1, %(count)s) i
"""


def body(session: str, ticket: int, action: str = "poll") -> dict[str, Any]:
    return {"session_id": session, "ticket": f"{ticket:016x}", "cpus": 2, "kind": "work", "action": action}


def _mains(desk: Desk) -> list[str]:
    """`MAINS` idle main sessions on the scene's device (the other device away while they are placed)."""
    scene = desk.scene
    desk.online(scene.device, ROOMY)
    desk.offline(scene.other_device)
    found = []
    for _ in range(MAINS):
        _task, session = desk.started()
        desk.walk(session, "vm_assigning", "prompt_delivering", "working", "idle")
        found.append(session)
    return found


def _estate(desk: Desk, template: str) -> None:
    """The estate of `test_runner_version_timing._estate` (module docstring), copied from the scene's device and from
    `template`, an idle main session on it."""
    desk.online(desk.scene.other_device, ROOMY)
    values: dict[str, Any] = {
        "device": desk.scene.device.id,
        "task": desk.rows("SELECT task_id::text FROM hub.session WHERE id = %s", template)[0][0],
        "session": template,
        "now": desk.hub.clock(),
    }
    with seeding(desk.hub.pool) as connection:  # the test's own bulk rows, off the hub's timed pool
        connection.execute(_DEVICES, {**values, "count": DEVICES})
        connection.execute(_PRESENCE, values)
        tasks = _copied(connection, _TASKS, "task", _TASK_VALUES)
        sessions = _copied(connection, _SESSIONS, "session", _SESSION_VALUES)
        connection.execute(tasks, {**values, "count": TASKS})
        connection.execute(sessions, {**values, "count": SESSIONS, "state": "stopped"})
        connection.execute(sessions, {**values, "count": RESTING, "state": "idle"})
        connection.execute("ANALYZE hub.device, hub.session, hub.task, hub.wg_device, hub.org_member")


def _seeded(desk: Desk, migrated_db: HubDatabase) -> list[str]:
    """The whole volume of the module docstring, quieted; the idle main sessions on the caller."""
    hub = desk.hub
    mains = _mains(desk)
    _estate(desk, mains[-1])  # the newest task: the copies number on from it
    values = {"now": hub.clock(), "caller": desk.scene.device.id}
    with seeding(hub.pool) as connection:  # the test's own bulk rows, off the hub's timed pool
        connection.execute(_CLOSED, {**values, "count": CLOSED})
        connection.execute(_WAITING, {**values, "count": WAITING})
        connection.execute(_RECENT_GRANTS, {**values, "count": RECENT_GRANTS})
        connection.execute(_VM_HISTORY, {**values, "count": VM_HISTORY, "live": LIVE_VMS})
        connection.execute(_RUN_HISTORY, {**values, "count": RUN_HISTORY})
        connection.execute(_LIVE_RUNS, values)
        connection.execute(_OPERATIONS, {**values, "count": OPERATIONS})
        connection.execute(_MEASURED_BEFORE, values)
        connection.execute("UPDATE hub.device SET features = array_remove(features, 'capacity.move')")
        connection.execute("ANALYZE hub.work_start, hub.vm, hub.device, hub.run_placement, hub.operation")
    quiet(migrated_db, *SEEDED, "hub.work_start", "hub.vm", "hub.run_placement", "hub.operation")
    return mains


@pytest.mark.timing
@pytest.mark.timeout(1200)
@pytest.mark.usefixtures("work_starts_left")
def test_the_central_admission_answers_within_the_maximum_at_production_volume(  # noqa: PLR0915 - one path per block
    world: World,
    fleet: Fleet,
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    central_images: Switched,
) -> None:
    desk = Desk(org_device_scene(world))
    scene, hub = desk.scene, desk.hub
    mains = _seeded(desk, migrated_db)
    central_images.seed(migrated_db)  # ML-05: the run with the switch on counts the live image builds too
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    # one window of the write log for the whole run: its first row of a window is measured by its own tests (V23,
    # `agent_hub.audit.readwait`), so every request of the paths under a held lock repeats a row written before
    hub.app.state.hub.read_log.window = 24 * 3600.0
    once = fleet.client(scene.device)
    caller = Told(once, hub_time)
    figures: dict[str, list[float]] = {}
    client: dict[str, list[float]] = {}

    answers: dict[str, list[str]] = {}

    def at_hub(
        name: str,
        call: Callable[[int], str],
        expected: frozenset[str],
        prepare: Callable[[int], object] | None = None,
    ) -> None:
        """`TRIES` calls of one path, each one request after its unmeasured `prepare`; its figures at the hub and at
        the client, and its answers."""
        figures[name], client[name], answers[name] = [], [], []
        for index in range(TRIES):
            if prepare is not None:
                prepare(index)
            before = len(hub_time.seconds)
            started = time.perf_counter()
            state = call(index)
            client[name].append(time.perf_counter() - started)
            assert state in expected, (name, index, state)
            assert len(hub_time.seconds) == before + 1, "a measured call leaves exactly one figure"
            figures[name].append(hub_time.seconds[-1])
            answers[name].append(state)

    def post(session: str, ticket: int, action: str = "poll", cpus: int = 2, by: Any = caller) -> str:
        response = by.post(PATH, json={**body(session, ticket, action), "cpus": cpus})
        assert response.status_code == 200, response.text
        return str(response.json()["state"])

    first = mains[0]
    # the renewal of a live grant, then the waiting poll of a second ticket of the same session (the device holds the
    # one open grant, so it waits; its retry time lies ahead until the clock moves)
    assert post(first, 1) == "grant"
    at_hub("renewal", lambda _index: post(first, 1), GRANT)
    assert post(first, 2) == "waiting"
    at_hub("waiting", lambda _index: post(first, 2), frozenset({"waiting"}))
    for ticket in (1, 2):
        post(first, ticket, "close")

    def admissions(
        name: str,
        path: int,
        expected: frozenset[str],
        before: str | None = None,
        *,
        cpus: int = 2,
        sessions: list[str] | None = None,
    ) -> None:
        """`TRIES` new tickets judged in full, each of its own idle main session (or of `sessions`), after the
        unmeasured statement `before`; the previous ticket is closed unmeasured before the next one, as its boot would
        close it."""
        if before is not None:
            with seeding(hub.pool) as connection:  # the test's own unmeasured step, off the hub's timed pool
                connection.execute(before, {"now": hub.clock(), "caller": scene.device.id})
        sessions, base = sessions or mains[1 + path * TRIES :], 100 * (path + 1)
        at_hub(
            name,
            lambda index: post(sessions[index], base + index, cpus=cpus),
            expected,
            lambda index: post(sessions[index - 1], base + index - 1, "close", cpus) if index else None,
        )
        post(sessions[TRIES - 1], base + TRIES - 1, "close", cpus)

    admissions("admission, grant", 0, GRANT)
    admissions(
        "admission, move",
        1,
        frozenset({"moving", "grant"}),
        "UPDATE hub.device SET features = array_append(features, 'capacity.move')",
    )
    # every try judged the moves in full; the first ones moved, the rest met the bound of releases per source and round
    assert "moving" in answers["admission, move"], answers
    # ML-05: each move picked its target under the lock with the image RAM read again (`room.with_image_memory`): one
    # statement more with the switch on, none off (`central_images.check` below), each call still within the bound
    assert central_images.moves() > 0
    # every other device books a move that leaves it no room (one open release mark each, Review 1 of #1536); an
    # admission reads the bookings of `WEIGHED` targets, all in vain, and grants the start where it is
    reads = _counted_bookings(monkeypatch)
    admissions("admission, targets booked full", 2, GRANT, _BOOKED_FULL)
    # the unmeasured closes read no bookings, so every read belongs to a measured admission: each one weighed exactly
    # the bound, all in vain, in one batch
    assert reads == [starts.WEIGHED] * TRIES, reads
    monkeypatch.undo()
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    # WORK-DISK: every device reports its disk figures; the caller can never hold 8 cores, the others can later only
    # (their room is short now): the admission judges the disk first, weighs no target and asks `_ever_elsewhere`
    admissions("admission, disk never here, later elsewhere", 3, frozenset({"waiting"}), _DISK_LATER, cpus=8)
    # nothing anywhere can ever hold it: the start ends at once and its ticket is closed
    admissions("admission, disk impossible", 4, frozenset({"impossible"}), _DISK_NEVER, cpus=8)
    # the caller's ready agent pool VM closes the gap: a grant with the order to give its disk back
    admissions("admission, grant with the pool's disk", 5, frozenset({"grant_yield"}), _DISK_YIELD, cpus=8)
    # ADR-2054: with the switch `work_vm_one_core_all` on, a start of the kind `work` above one core ends at once with
    # `impossible` and the reason `cap` (the suite's conftest leaves the switch off for the paths above)
    context = hub.app.state.hub
    original = context.config
    switches = Switches(original.features.environment, original.features.on | {WORK_VM_ONE_CORE_ALL})
    object.__setattr__(context, "config", dataclasses.replace(original, features=switches))
    try:
        admissions("admission, refused by the cap of every work VM", 6, frozenset({"impossible"}))
        testing = mains[1 + 6 * TRIES : 1 + 7 * TRIES]
        with seeding(hub.pool) as connection:  # the test's own unmeasured step, off the hub's timed pool
            connection.execute(_TEST_RUNS, {"now": hub.clock(), "sessions": testing})
        admissions("admission, test VM above the cap", 9, frozenset({"grant_yield"}), sessions=testing)
        with seeding(hub.pool) as connection:
            connection.execute("UPDATE hub.operation SET state = 'succeeded' WHERE state = 'executing'")
    finally:
        object.__setattr__(context, "config", original)
    # ML-18: a start that waits for the disk of its device while the other devices have it records whether one of them
    # had room; every other device is booked full (`_BOOKED_FULL` still stands), so each record weighs exactly
    # `WEIGHED` devices in vain - the most it reads - for a main session and for a subagent
    reads = _counted_bookings(monkeypatch)
    admissions("admission, no grant, room elsewhere weighed", 7, frozenset({"waiting"}), _DISK_ELSEWHERE)
    subagents = _subagents(desk, mains[1 + 7 * TRIES : 1 + 8 * TRIES])
    admissions(
        "admission of a subagent, no grant, room elsewhere weighed", 8, frozenset({"waiting"}), sessions=subagents
    )
    assert reads == [starts.WEIGHED] * (2 * TRIES), reads  # one batch of the bound per judgement
    monkeypatch.undo()
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(_DISK_RESTORED)
        recorded = connection.execute(
            "SELECT count(*) FILTER (WHERE room_elsewhere = false), count(*) FROM hub.work_start"
            " WHERE session_id = ANY(%s::uuid[]) AND caller = %s",
            (mains[1 + 7 * TRIES : 1 + 8 * TRIES] + subagents, scene.device.id),
        ).fetchone()
    assert recorded == (2 * TRIES, 2 * TRIES), recorded  # every judgement recorded, false: all booked full
    # ML-15: the caller may hold several grants; each try is judged in full and granted beside the open grant of the
    # first session's ticket 5, which stays open for the whole path
    with seeding(hub.pool) as connection:  # the test's own unmeasured step, off the hub's timed pool
        connection.execute(_SEVERAL, {"caller": scene.device.id})
    assert post(first, 5) == "grant"
    admissions("admission, grant beside an open grant", 9, GRANT, sessions=mains[1 + 8 * TRIES : 1 + 9 * TRIES])
    post(first, 5, "close")
    with seeding(hub.pool) as connection:
        connection.execute(_ONE_AT_A_TIME, {"caller": scene.device.id})
    with hub.pool.connection() as connection:
        started = time.perf_counter()
        waits = starts.waiting(connection, [scene.device.id], hub.clock())
        figures_ms = (time.perf_counter() - started) * 1000
    print(f"WORK-START waiting (the fleet's work_starts): {figures_ms:.1f} ms for {waits}")
    assert figures_ms < BOUND * 1000
    _reservations(hub)

    # last, because it moves the clock: the retry time of ticket 4 passes before each try, and the live grant of
    # ticket 3 is renewed unmeasured, so it keeps the device's one grant
    def due(_index: int) -> None:
        hub.clock.advance(int(starts.RETRY.total_seconds()))
        post(first, 3)

    assert post(first, 3) in {"grant", starts.GRANT_YIELD}  # the pool's disk of the last path still stands
    assert post(first, 4) == "waiting"
    at_hub("due poll", lambda _index: post(first, 4), frozenset({"waiting"}), due)
    # PR 3021: the same judgement while a release request holds the caller closed reads and marks the rollout as well
    with seeding(hub.pool) as connection:  # the test's own unmeasured step, off the hub's timed pool
        connection.execute(_ROLLOUT, {"now": hub.clock(), "caller": scene.device.id})
    at_hub("due poll during a rollout", lambda _index: post(first, 4), frozenset({"waiting"}), due)
    _rollouts(hub, scene.device.id, first)
    with seeding(hub.pool) as connection:  # the release request ends: the paths below judge an open device again
        connection.execute(_ROLLOUT_ENDED, {"caller": scene.device.id})
    _under_a_held_lock(hub, at_hub, post, once, first)
    _report(figures, client, answers)
    assert all(max(found) < BOUND for found in figures.values()), figures
    central_images.check()  # switch on: one `IMAGE_BUILDS` per occupancy count; off: none


def _under_a_held_lock(hub: Any, at_hub: Callable[..., None], post: Callable[..., str], once: Any, first: str) -> None:
    """The paths under a held lock of the module docstring, each request sent by `once`, which asks no second time.
    Ticket 3 of `first` holds the device's one grant and ticket 4 waits, both from the due poll; no path moves the
    clock, so ticket 3 needs no renewal."""

    def held(ticket: int, action: str = "poll") -> str:
        """One request sent while another connection holds the lock `HOLD_S`; its answer never waits for the end."""
        with ThreadPoolExecutor(max_workers=1) as sender, seeding(hub.pool) as writer:
            occupancy.lock(writer)  # the audit lock and the placement lock
            sent = sender.submit(post, first, ticket, action, by=once)
            time.sleep(HOLD_S)
            assert sent.done(), (ticket, action)
            writer.commit()
            return sent.result(timeout=20)

    def is_due(ticket: int) -> None:
        with seeding(hub.pool) as connection:  # the test's own unmeasured step, off the hub's timed pool
            connection.execute(
                "UPDATE hub.work_start SET retry_at = %s, reason = 'busy' WHERE session_id = %s AND ticket = %s",
                (hub.clock(), first, f"{ticket:016x}"),
            )

    def judged(ticket: int) -> str | None:
        """The reason the worker's judgement left on the ticket."""
        later.wait()
        with seeding(hub.pool) as connection:
            row = connection.execute(
                "SELECT reason FROM hub.work_start WHERE session_id = %s AND ticket = %s", (first, f"{ticket:016x}")
            ).fetchone()
        assert row is not None
        return None if row[0] is None else str(row[0])

    waiting = frozenset({"waiting"})
    base = 5000

    def close_last(index: int) -> None:
        if index:
            assert judged(base + index - 1) == starts.BUSY
            post(first, base + index - 1, "close")

    at_hub("new ticket under a held lock", lambda index: held(base + index), waiting, close_last)
    close_last(TRIES)

    def due_again(_index: int) -> None:
        later.wait()
        is_due(4)

    at_hub("due poll under a held lock", lambda _index: held(4), waiting, due_again)
    assert judged(4) == starts.BUSY
    post(first, 4, "close")

    def granted_again(index: int) -> None:
        if index:
            assert judged(3) == starts.REFUSED
            is_due(3)
        assert post(first, 3) in {"grant", starts.GRANT_YIELD}

    at_hub("refuse under a held lock", lambda _index: held(3, "refuse"), waiting, granted_again)
    assert judged(3) == starts.REFUSED


def _reservations(hub: Any) -> None:
    """`disk reservations` of the module docstring: each single call over every device within `BOUND`, every
    device's recent grants and new live VMs counted, both tables read by their indexes (no sequential scan)."""
    with hub.pool.connection() as connection:
        ids = [str(row[0]) for row in connection.execute("SELECT id FROM hub.device").fetchall()]
        params = {
            "ids": ids,
            "floor": hub.clock() - diskroom.WINDOW,
            "pending": hub.clock() - diskroom.PENDING,
            "skew": diskroom.SKEW.total_seconds(),
        }
        plan = "\n".join(str(row[0]) for row in connection.execute("EXPLAIN " + diskroom.RESERVED_SQL, params))
        ((explained,),) = connection.execute("EXPLAIN (FORMAT JSON) " + diskroom.RESERVED_SQL, params).fetchall()
        cost = float(explained[0]["Plan"]["Total Cost"])
        ((jit_above,),) = connection.execute("SELECT current_setting('jit_above_cost')::float8").fetchall()
        seconds, found = [], {}
        for _ in range(TRIES):
            started = time.perf_counter()
            found = diskroom.reservations(connection, ids, hub.clock())
            seconds.append(time.perf_counter() - started)
    print(f"WORK-START disk reservations ({len(ids)} devices): {max(seconds) * 1000:.1f} ms; plan\n{plan}")
    assert "Seq Scan on vm" not in plan, plan
    assert "vm_device_counted" in plan, plan  # the live VMs created or taken since the measurement, by their index
    assert "vm_device_stopped" in plan, plan  # the restarts by the device's stopped VMs
    assert "session_vm_awaited" in plan, plan  # the sessions placed lately without a VM, by their index
    assert "JIT" not in plan, plan  # no compilation in the request path (ADR-1191)
    assert cost < jit_above, plan  # nor on a server built with it, where the test's server is not
    assert "Seq Scan on work_start" not in plan, plan
    assert "run_placement_target" in plan, plan  # the live attempts placed on the device, by their index (ADR-1776)
    assert "Seq Scan on run_placement" not in plan, plan
    assert len(found) == len(ids)
    # every device's recent grants and the live placed runs on it, each with what a new VM takes at its start
    start = diskroom.start_mib(30 * 1024)
    assert all(item.work_mib >= 2 * RECENT_GRANTS * start for item in found.values()), found
    assert all(item.session_mib == LIVE_VMS * start for item in found.values()), found
    assert max(seconds) < BOUND, seconds


def _rollouts(hub: Any, caller: str, session: str) -> None:
    """`rollout marks` of the module docstring: the polls before marked their ticket, and each call of
    `starts._rollout` on the closed caller's tickets of the estate (at most `TRIES`) stays within `BOUND`."""
    with hub.pool.connection() as connection, connection.transaction():
        marked = connection.execute(
            "SELECT rollout_at FROM hub.work_start WHERE session_id = %s AND ticket = %s AND caller = %s",
            (session, f"{4:016x}", caller),
        ).fetchone()
        assert marked == (hub.clock(),), marked  # by the last poll
        tickets = connection.execute(
            "SELECT seq FROM hub.work_start WHERE session_id IN (SELECT id FROM hub.session WHERE state = 'stopped'"
            " LIMIT 200) AND caller = %s LIMIT %s",
            (caller, TRIES),
        ).fetchall()
        assert tickets
        now = hub.clock()
        plan = "\n".join(
            str(row[0])
            for row in connection.execute(
                "EXPLAIN " + starts.ROLLOUT_SQL, (now - starts.ROLLOUT_MAX, tickets[0][0])
            ).fetchall()
        )
        seconds = []
        for (seq,) in tickets:
            started = time.perf_counter()
            found = starts._rollout(connection, seq, now, now)
            seconds.append(time.perf_counter() - started)
            assert found == ({"rollout": True}, now)
    print(f"WORK-START rollout marks ({len(tickets)} tickets): {max(seconds) * 1000:.1f} ms; plan\n{plan}")
    assert "Seq Scan on work_start" not in plan, plan
    assert max(seconds) < BOUND, seconds


def _subagents(desk: Desk, parents: list[str]) -> list[str]:
    """A working subagent (depth 1) on the caller for each of `parents`, in its task."""
    found = []
    for parent in parents:
        session = new_id()
        desk.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
            " created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, 1, 'working', %s"
            " FROM hub.session WHERE id = %s",
            session,
            desk.hub.clock(),
            parent,
        )
        found.append(session)
    return found


def _counted_bookings(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """From now on every batch of bookings read (`room.booked_many`) appends the number of its devices to the returned
    list; a read of one device's bookings on its own (`room.booked_mib`, one round of statements per moving task booked
    there) fails the scene (ADR-1191)."""
    reads: list[int] = []
    booked_many = room.booked_many

    def counted(*args: Any, **options: Any) -> dict[str, int]:
        found = booked_many(*args, **options)
        reads.append(len(found))
        return found

    def single(*_args: Any, **_options: Any) -> int:
        raise AssertionError("an admission reads its bookings in batches (`room.booked_many`)")

    monkeypatch.setattr(room, "booked_many", counted)
    monkeypatch.setattr(room, "booked_mib", single)
    return reads


def _report(figures: dict[str, list[float]], client: dict[str, list[float]], answers: dict[str, list[str]]) -> None:
    """The figures of every path: the slowest and the median at the hub, every call, the slowest at the client."""
    print(
        "\n".join(
            f"WORK-START {name}: {max(found) * 1000:.1f} ms at the hub, median"
            f" {sorted(found)[len(found) // 2] * 1000:.1f} ms;"
            f" every call ms {[round(value * 1000, 1) for value in found]}"
            f"; client {max(client[name]) * 1000:.1f} ms; answers {answers[name]}"
            for name, found in figures.items()
        )
    )
