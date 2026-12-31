"""U-HUB-capacity (timing, rule E-87, ADR-1191 sections 2 and 6): the paths of a placed work VM (ML-18 of
docs/platform/runner-host-inventory.md, second part; `agent_hub.workplace`), each single call at a volume like
production's; every call answers within the maximum, and every path that takes no placement lock answers within the
maximum also while another writer holds the global audit lock.

The estate is the one of `test_work_start_timing.py` (`_seeded`: 300 devices online with a fresh load score, the tasks
and sessions of `test_runner_version_timing.py`, a million closed tickets and the waiting ones), every device a
certified platform device of the class sold that announced `work.placed`, the caller with 8 GiB of disk now and every
other device with 1 TiB; plus `PLACEMENTS` ended placements in `hub.work_placement` (the hub keeps every row, E-66).
The hub runs with the switch `work_vm_anywhere` on.

Measured, `TRIES` calls each, at the hub (`HubTime`), every figure asserted below `BOUND`:

- `admission, placed over the estate`: a new ticket of an idle main session judged in full - the workgroup's
  candidates, the eligible targets of `work.placed` in one statement, their occupancy under the placement lock and the
  bookings of every ranked device in three statements plus the batched needs of the tasks a move books there
  (`room.booked_many` with `room.need_many`) - placed on the first device with room;
- `admission, withdrawn from an outdated target and placed again` (`FALLEN`): the next due poll of each of these tickets
  after the runner of its target fell below `KEPT_DISK_VERSION`: the start is withdrawn (`store.settle`), the ticket is
  judged in full again and placed on another device of the estate;
- `admission, placed on the scene's other device`: a new ticket judged like the first where only the scene's other
  device may take it (the one device of the estate whose requests the harness can sign), so the following paths are its
  own;
- the paths that take no placement lock, each without a held lock and again under `, audit lock held` while another
  connection holds the audit lock and the placement lock (`agent_hub.scheduler.occupancy.lock`) all along: `report
  accepted`, `poll of a placed ticket`, `report started`, `report alive`, `report alive, repeat in its window`, `poll of
  a closed ticket` (the source's polls without the placement lock), `poll of a closed ticket, session suspended` (the
  same while the session that requested the VM is suspended), `cancel` (the source's end of a running VM), `cancel,
  repeat in its window` (the same cancel again, which answers the ended state) and `close` (the source's close of a
  ticket that waits behind the placement's grant);
- `orders` (`store.orders`, the section `work_placements` of `GET /v1/device/state`), the statement alone over every
  live placement of the target; the whole device state is printed beside it (violation V1 of the hub call inventory);
- `calls stream end opened (admitted)` (`ADMITTED`): the check the device socket runs when the source's end of a running
  placement's calls stream opens (`agent_hub.workplace.stream.admitted`, one statement over the primary key), called
  directly after `report started` of each unlocked sequence.
- `poll of an unoffered size, once placed` (`UNOFFERED`, a test of its own with the switch off again): an open ticket of
  `UNOFFERED_CPUS` cores, which the caller's class does not offer and whose placement ended, ended by the request itself
  without a judgement (`later.left`), alone and again under `, placement lock held`; `starts._unoffered_placed` settles
  both.
  The statement that finds the placement among the ended ones (`starts.PLACED_SQL`) is timed by itself in each request.

No request makes the admission that places a work VM: the hub's worker does after the answer, and the next poll tells
the placement (`agent_hub.capacity.later`, V23). The figure of an admission is the slower one of these two requests
(`told.Told`), without a held lock; under one it is measured in `test_work_start_lock_wait_timing.py`.

The write log (`agent_hub.http.readlog`, a window of 300 s per key) writes one row for the first request of a key and
counts the repeats in its window. The test keeps the windows open for its whole run, except under the held lock: there,
before each of `report accepted`, `report started`, `report alive` and `cancel`, it ends the open windows of the two
routes of `agent_hub.audit.readwait.WORK_PLACEMENT_ROUTES` (`_first_rows`), so each of these four calls writes the first
row of its key while the lock is held - which takes the way of `readwait` (stored to wait for its place, committed
before the answer leaves) instead of waiting for the lock -, and the two `repeat in its window` calls are counted in the
window the call before opened. Each held sequence asserts exactly four such rows stored in `hub.audit_read_wait`. The
polls and the close of `POST /v1/device/work-start` stay repeats of the unlocked sequence's rows (its first row is not
of this change and is the open violation V23).
"""

from __future__ import annotations

import functools
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.audit import readwait
from agent_hub.capacity import starts
from agent_hub.device.runner_version import KEPT_DISK_VERSION
from agent_hub.features import WORK_VM_ANYWHERE, WORK_VM_ONE_CORE_ALL, Switches
from agent_hub.http import timing
from agent_hub.runplace.stream import CALLS
from agent_hub.scheduler import occupancy
from agent_hub.vm_size import memory_mib
from agent_hub.workplace import store
from agent_hub.workplace import stream as workstream
from tests.platform import feature_switches
from tests.platform.hub.capacity.test_work_start import waits
from tests.platform.hub.capacity.test_work_start_timing import BOUND, PATH, TRIES, _report, _seeded
from tests.platform.hub.capacity.test_work_start_timing import body as unscoped
from tests.platform.hub.capacity.told import Told
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.images.occupancy_switch import Switched
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime
from tests.platform.hub.seeding import seeding
from tests.platform.hub.tasks.support import Desk

REPORT = "/v1/device/work-placements/report"
CANCEL = "/v1/device/work-placements/cancel"
PLACEMENTS = 200_000
"""Ended placements: months of work VMs of the whole fleet."""
ADMITTED = "calls stream end opened (admitted)"
"""The check of an end of a placement's calls stream (`_admitted`), once per placement while it runs."""
HELD = ", audit lock held"
"""The suffix of a path measured while another connection holds the global audit lock."""
FALLEN = "admission, withdrawn from an outdated target and placed again"
"""The due poll of a placed ticket whose target's runner fell below `KEPT_DISK_VERSION` before the start."""
_RUNNER = "UPDATE hub.device SET runner_version = %(version)s WHERE id = %(device)s"
_DUE = "UPDATE hub.work_start SET retry_at = %(now)s WHERE session_id = %(session)s AND closed_at IS NULL"
"""The ticket's retry time has come, without moving the clock past the load scores of the estate."""
_ENDS = "SELECT state, reason FROM hub.work_placement WHERE session_id = %s ORDER BY created_at, id"


def body(session: str, ticket: int, action: str = "poll") -> dict[str, Any]:
    """A work start that names its scope: only such a start is placed (contracts/changes/ML-18-PLACED-VM-SCOPE.md)."""
    return {**unscoped(session, ticket, action), "scope": "task"}


UNOFFERED = "poll of an unoffered size, once placed"
"""An open ticket the hub placed while the switch was on, in a size the caller's class does not offer."""
PLACEMENT_HELD = ", placement lock held"
"""The suffix of that poll while another connection holds the audit lock and the placement lock."""
UNOFFERED_CPUS = 16
"""A size the class `M5` offers and the caller's `M6` does not."""
_ANNOUNCED = (
    f"UPDATE hub.device SET kind = 'platform', owner_org = NULL, vm_class = 'M6', runner_version = {KEPT_DISK_VERSION},"
    " features = array_append(array_remove(features, 'work.placed'), 'work.placed'),"
    " capacity = capacity || jsonb_build_object('workvm_disk_room_mib',"
    " CASE WHEN id = %(caller)s THEN 8192 ELSE 1048576 END, 'workvm_disk_pool_mib', 0, 'workvm_disk_max_mib', 192512)"
)
"""Every device takes part in placements; the caller cannot hold a work VM's disk now, every other device can."""
_ONLY_OTHER = (
    "UPDATE hub.device SET features = array_remove(features, 'work.placed') WHERE id <> %(caller)s AND id <> %(other)s"
)
"""Only the caller and the scene's other device announce `work.placed`: the placements go to the other device."""
_HISTORY = """
WITH t AS (SELECT array_agg(s.id) AS s, array_agg(s.task_id) AS t FROM hub.session s WHERE s.state = 'stopped'),
  d AS (SELECT array_agg(id) AS a FROM hub.device),
  w AS (SELECT array_agg(seq) AS a FROM hub.work_start WHERE closed_at IS NOT NULL AND kind = 'work')
INSERT INTO hub.work_placement (id, work_start, session_id, task_id, source, target, cpus, memory_mib, disk_mib, state,
  created_at, expires_at, accepted_at, started_at, ended_at)
SELECT gen_random_uuid(), w.a[1 + i %% cardinality(w.a)], t.s[1 + i %% cardinality(t.s)],
  t.t[1 + i %% cardinality(t.t)], d.a[1 + i %% cardinality(d.a)], d.a[1 + (i * 7) %% cardinality(d.a)], 2, 4096,
  30720, 'ended', %(now)s - interval '2 days', %(now)s - interval '2 days', %(now)s - interval '2 days',
  %(now)s - interval '2 days', %(now)s - interval '1 day'
FROM t, d, w, generate_series(1, %(count)s) i
"""
_ONCE_PLACED = """
WITH m AS (SELECT s.id, s.task_id, i FROM unnest(%(sessions)s::uuid[]) WITH ORDINALITY u(id, i)
    JOIN hub.session s ON s.id = u.id),
  w AS (INSERT INTO hub.work_start (session_id, ticket, caller, kind, cpus, memory_mib, disk_mib, created_at,
      expires_at, retry_at)
    SELECT m.id, lpad(to_hex(m.i), 16, '0'), %(caller)s::uuid, 'work', %(cpus)s, %(memory)s, %(disk)s,
      %(now)s, %(now)s + interval '1 hour', %(now)s FROM m
    RETURNING seq, session_id)
INSERT INTO hub.work_placement (id, work_start, session_id, task_id, source, target, cpus, memory_mib, disk_mib, state,
  reason, created_at, expires_at, ended_at)
SELECT gen_random_uuid(), w.seq, m.id, m.task_id, %(caller)s::uuid, %(other)s::uuid, %(cpus)s, %(memory)s, %(disk)s,
  'cancelled', 'switched_off', %(now)s, %(now)s, %(now)s
FROM w JOIN m ON m.id = w.session_id
"""
"""One open, due ticket per session without a grant, whose only placement `workplace.switched_off` ended."""
SUSPENDED = "poll of a closed ticket, session suspended"
"""The poll of a running placement's ticket whose session is suspended; another session of the task may use the VM."""
LOCK_FREE = (
    "report accepted",
    "poll of a placed ticket",
    "report started",
    "report alive",
    "report alive, repeat in its window",
    "poll of a closed ticket",
    SUSPENDED,
    "cancel",
    "cancel, repeat in its window",
    "close",
)
"""The paths that take no placement lock, measured with and without a held audit lock."""
FIRST_ROWS = frozenset({"report accepted", "report started", "report alive", "cancel"})
"""The paths that write the write log's first row of their key under the held lock (module docstring)."""
_WAITING = (
    "SELECT count(*) FROM hub.audit_read_wait WHERE action = 'request.write' AND detail->>'method' = 'POST'"
    " AND detail->>'route' = ANY(%s)"
)


def _first_rows(read_log: Any) -> None:
    """End the read log's open windows of the routes of placed work VMs, so the next call of each writes the first row
    of its key (module docstring); the window's repeats are written by the read log as at any end."""
    routes = set(readwait.WORK_PLACEMENT_ROUTES)
    with read_log._lock:
        for key, window in list(read_log._open.items()):
            if (window.first.detail.get("method"), window.first.detail.get("route")) in routes:
                read_log._end(key, window)


def _suspend(hub: Any, session: str) -> None:
    """The session is suspended: the test's own unmeasured step, off the hub's timed pool."""
    with seeding(hub.pool) as connection:
        connection.execute("UPDATE hub.session SET state = 'suspended' WHERE id = %s", (session,))


def _waiting(hub: Any) -> int:
    """The write log rows of the routes of placed work VMs ever stored to wait for their place (never deleted)."""
    with hub.pool.connection() as connection:
        found = connection.execute(_WAITING, ([route for _method, route in readwait.WORK_PLACEMENT_ROUTES],)).fetchone()
    assert found is not None
    return int(found[0])


@pytest.fixture
def switches() -> Switches | None:
    """Every feature on but the one-core rule of every work VM: `work_vm_anywhere` on."""
    return feature_switches.without(WORK_VM_ONE_CORE_ALL)


@pytest.mark.timing
@pytest.mark.timeout(1200)
@pytest.mark.usefixtures("work_starts_left")
def test_the_paths_of_a_placed_work_vm_answer_within_the_maximum_at_production_volume(  # noqa: PLR0915 - one path per block
    world: World,
    fleet: Fleet,
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    central_images: Switched,
) -> None:
    desk = Desk(org_device_scene(world))
    scene, hub = desk.scene, desk.hub
    mains = _seeded(desk, migrated_db)
    values = {"now": hub.clock(), "caller": scene.device.id, "other": scene.other_device.id}
    with seeding(hub.pool) as connection:  # the test's own bulk rows, off the hub's timed pool
        connection.execute(_ANNOUNCED, values)
        connection.execute(_HISTORY, {**values, "count": PLACEMENTS})
        connection.execute("ANALYZE hub.work_placement, hub.device")
    quiet(migrated_db, "hub.work_placement", "hub.device")
    central_images.seed(migrated_db)  # ML-05: the run with the switch on counts the live image builds too
    # the write log's windows stay open for the whole run (module docstring): every call under the held lock repeats a
    # row the unlocked sequence stored
    monkeypatch.setattr(hub.app.state.hub.read_log, "window", 24 * 3600.0)
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    source, target = Told(fleet.client(scene.device), hub_time), fleet.client(scene.other_device)
    figures: dict[str, list[float]] = {}
    client: dict[str, list[float]] = {}
    answers: dict[str, list[str]] = {}

    def measured(name: str, call: Callable[[], tuple[int, dict[str, Any]]], expected: frozenset[str]) -> dict[str, Any]:
        """One measured request of a path: its status 200, its state among `expected`, its figure at the hub."""
        before = len(hub_time.seconds)
        started = time.perf_counter()
        status, answer = call()
        client.setdefault(name, []).append(time.perf_counter() - started)
        assert status == 200, (name, answer)
        assert answer["state"] in expected, (name, answer)
        assert len(hub_time.seconds) == before + 1, "a measured call leaves exactly one figure"
        figures.setdefault(name, []).append(hub_time.seconds[-1])
        answers.setdefault(name, []).append(str(answer.get("placement_state") or answer["state"]))
        return answer

    def post(who: Any, path: str, json: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        response = who.post(path, json=json)
        return response.status_code, response.json()

    placed, closed = frozenset({"placed"}), frozenset({"closed"})
    # over the whole estate: each placement holds its target's one grant until its close (unmeasured), so every try
    # goes to another device of the 300
    for index in range(TRIES):
        first = functools.partial(post, source, PATH, body(mains[1 + index], 100 + index))
        answer = measured("admission, placed over the estate", first, placed)
        fallen = {"device": answer["device_id"], "session": mains[1 + index], "now": hub.clock()}
        with seeding(hub.pool) as connection:  # the test's own unmeasured step, off the hub's timed pool
            connection.execute(_RUNNER, {**fallen, "version": KEPT_DISK_VERSION - 1})
            connection.execute(_DUE, fallen)
        assert measured(FALLEN, first, placed)["device_id"] != answer["device_id"]
        assert desk.rows(_ENDS, mains[1 + index]) == [("cancelled", store.WITHDRAWN), ("placed", None)]
        with seeding(hub.pool) as connection:
            connection.execute(_RUNNER, {**fallen, "version": KEPT_DISK_VERSION})
    for index in range(TRIES):
        post(source, PATH, body(mains[1 + index], 100 + index, "close"))
    with seeding(hub.pool) as connection:  # the test's own unmeasured step, off the hub's timed pool
        connection.execute(_ONLY_OTHER, values)

    def sequence(index: int, offset: int, suffix: str) -> None:
        """A placement on the other device and a ticket that waits behind its grant (both placed without a held lock),
        then every path of `LOCK_FREE` once, each named with `suffix`; with `suffix` `HELD` another connection holds the
        global audit lock from the first of them to the last."""
        main, waiting = mains[1 + TRIES + 2 * index + offset], mains[1 + 3 * TRIES + 2 * index + offset]
        ticket = 200 + 2 * index + offset
        poll = functools.partial(post, source, PATH, body(main, ticket))
        answer = measured("admission, placed on the scene's other device", poll, placed)
        assert answer["device_id"] == scene.other_device.id
        placement = str(answer["placement_id"])
        # the other device holds one grant at a time: this ticket waits behind the placement until it is accepted, and
        # its judged `waiting` names why (ML-16 `held_back`)
        assert waits(post(source, PATH, body(waiting, ticket + 1000))[1]) == ("waiting", starts.BUSY)

        def report(event: str) -> tuple[int, dict[str, Any]]:
            return post(target, REPORT, {"placement_id": placement, "event": event, "reason": None})

        release = {"placement_id": placement, "reason": "released"}
        cancel = functools.partial(post, source, CANCEL, release)
        steps: list[tuple[str, Callable[[], tuple[int, dict[str, Any]]], frozenset[str]]] = [
            ("report accepted", functools.partial(report, "accepted"), frozenset({"accepted"})),
            ("poll of a placed ticket", poll, placed),
            ("report started", functools.partial(report, "started"), frozenset({"running"})),
            ("report alive", functools.partial(report, "alive"), frozenset({"running"})),
            ("report alive, repeat in its window", functools.partial(report, "alive"), frozenset({"running"})),
            ("poll of a closed ticket", poll, placed),
            (SUSPENDED, poll, placed),
            ("cancel", cancel, frozenset({"cancelled"})),
            ("cancel, repeat in its window", cancel, frozenset({"cancelled"})),
            ("close", functools.partial(post, source, PATH, body(waiting, ticket + 1000, "close")), closed),
        ]
        assert tuple(name for name, _call, _expected in steps) == LOCK_FREE
        if suffix != HELD:
            for name, call, expected in steps:
                if name == SUSPENDED:
                    _suspend(hub, main)
                measured(name, call, expected)
                if name == "report started":  # the placement runs: its calls stream may open
                    _admitted(hub, figures, client, answers, placement=placement, source=scene.device.id)
            return
        before = _waiting(hub)
        with hub.pool.connection() as holder, holder.transaction():
            occupancy.lock(holder)  # another writer holds the audit and the placement lock for the whole sequence
            for name, call, expected in steps:
                if name in FIRST_ROWS:
                    _first_rows(hub.app.state.hub.read_log)
                if name == SUSPENDED:
                    _suspend(hub, main)
                measured(name + suffix, call, expected)
        # each of the four wrote its first row while the lock was held: stored to wait, none appended, none waited
        assert _waiting(hub) - before == len(FIRST_ROWS)

    for index in range(TRIES):
        sequence(index, 0, "")
        sequence(index, 1, HELD)
        if index == TRIES - 1:
            _orders(hub, scene.other_device.id, target)
    _report(figures, client, answers)
    assert {name for name in figures if name.endswith(HELD)} == {name + HELD for name in LOCK_FREE}
    counts = {name: len(found) for name, found in figures.items()}
    assert all(counts[name] == counts[name + HELD] == TRIES for name in LOCK_FREE), counts
    assert counts[ADMITTED] == counts[FALLEN] == TRIES
    assert set(answers[ADMITTED]) == {scene.other_device.id}
    assert all(max(found) < BOUND for found in figures.values()), figures
    central_images.check()  # switch on: one `IMAGE_BUILDS` per occupancy count; off: none


def _admitted(
    hub: Any,
    figures: dict[str, list[float]],
    client: dict[str, list[float]],
    answers: dict[str, list[str]],
    *,
    placement: str,
    source: str,
) -> None:
    """`ADMITTED`: the check the device socket runs when the source's end of the placement's calls stream opens
    (`agent_hub.workplace.stream.admitted`, its one statement `ADMIT_SQL` over the primary key of `hub.work_placement`
    with the `PLACEMENTS` ended rows), in a transaction of its own, timed from its start to its end (as `stream end
    opened (admitted)` of `test_run_placement_timing.py`); there is no request, so the figure at the hub and at the
    client is the same."""
    started = time.perf_counter()
    with hub.pool.connection() as connection, connection.transaction():
        _, target = workstream.admitted(
            connection, UUID(source), UUID(placement), phase=CALLS, role="source", now=hub.clock()
        )
    seconds = time.perf_counter() - started
    figures.setdefault(ADMITTED, []).append(seconds)
    client.setdefault(ADMITTED, []).append(seconds)
    answers.setdefault(ADMITTED, []).append(str(target))


def _orders(hub: Any, device: str, target: Any) -> None:
    """`orders` of the module docstring: the statement over every live placement of the target within `BOUND`, by the
    index of the live placements of a target; the whole device state printed beside it (V1)."""
    read = store.orders_read(UUID(device))
    with hub.pool.connection() as connection:
        plan = "\n".join(str(row[0]) for row in connection.execute("EXPLAIN " + read.query, read.params))
        seconds = []
        for _ in range(TRIES):
            started = time.perf_counter()
            found = store.orders(connection, UUID(device))
            seconds.append(time.perf_counter() - started)
    started = time.perf_counter()
    state = target.get("/v1/device/state")
    whole = time.perf_counter() - started
    assert state.status_code == 200
    print(
        f"ML-18 orders: {max(seconds) * 1000:.1f} ms for {len(found or [])} live placements;"
        f" GET /v1/device/state at the client {whole * 1000:.1f} ms; plan\n{plan}"
    )
    assert "Seq Scan on work_placement" not in plan, plan
    assert max(seconds) < BOUND, seconds


def _probes(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The seconds of every `starts.PLACED_SQL` from now on, as the hub's own measurement takes them."""
    placed, kept = timing.shape_of(starts.PLACED_SQL), timing.TIMINGS.statement
    found: list[float] = []

    def statement(owner: str, shape: timing.Shape, seconds: float, *limit: float) -> None:
        if shape == placed:
            found.append(seconds)
        kept(owner, shape, seconds, *limit)

    monkeypatch.setattr(timing.TIMINGS, "statement", statement)
    return found


@pytest.mark.timing
@pytest.mark.timeout(1200)
@pytest.mark.usefixtures("work_starts_left")
def test_the_poll_of_an_unoffered_size_the_hub_once_placed_answers_within_the_maximum_at_production_volume(
    world: World, fleet: Fleet, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`UNOFFERED` of the module docstring: each poll ends its ticket `impossible`, so each try has a ticket of its own.
    The whole request at the hub and `starts.PLACED_SQL`, run exactly once in each, stay below `BOUND`."""
    desk = Desk(org_device_scene(world))
    scene, hub = desk.scene, desk.hub
    sessions = _seeded(desk, migrated_db)[: 2 * TRIES]
    memory, disk = memory_mib(UNOFFERED_CPUS, "M5"), store.sizes(UNOFFERED_CPUS)[1]
    values = {"now": hub.clock(), "caller": scene.device.id, "other": scene.other_device.id}
    tickets = {"sessions": sessions, "cpus": UNOFFERED_CPUS, "memory": memory, "disk": disk}
    with seeding(hub.pool) as connection:  # the test's own bulk rows, off the hub's timed pool
        connection.execute(_ANNOUNCED, values)
        connection.execute(_HISTORY, {**values, "count": PLACEMENTS})
        connection.execute(_ONCE_PLACED, {**values, **tickets})
        connection.execute("ANALYZE hub.work_placement, hub.work_start, hub.device")
    quiet(migrated_db, "hub.work_placement", "hub.work_start", "hub.device")
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    state, off = hub.app.state.hub, feature_switches.without(WORK_VM_ONE_CORE_ALL, WORK_VM_ANYWHERE)
    monkeypatch.setattr(hub.app.state, "hub", replace(state, config=replace(state.config, features=off)))
    probes = _probes(monkeypatch)
    source = fleet.client(scene.device)
    figures: dict[str, list[float]] = {}
    client: dict[str, list[float]] = {}
    answers: dict[str, list[str]] = {}

    def poll(index: int, name: str) -> None:
        requests, found = len(hub_time.seconds), len(probes)
        started = time.perf_counter()
        response = source.post(PATH, json={**body(sessions[index], index + 1), "cpus": UNOFFERED_CPUS})
        client.setdefault(name, []).append(time.perf_counter() - started)
        assert response.status_code == 200, (name, response.text)
        answer = response.json()
        assert (answer["state"], answer["reason"]) == (starts.IMPOSSIBLE, starts.DISK), (name, answer)
        assert (len(hub_time.seconds), len(probes)) == (requests + 1, found + 1), name
        figures.setdefault(name, []).append(hub_time.seconds[-1])
        figures.setdefault(f"PLACED_SQL of the {name}", []).append(probes[-1])
        client.setdefault(f"PLACED_SQL of the {name}", []).append(probes[-1])
        answers.setdefault(name, []).append(answer["state"])
        answers.setdefault(f"PLACED_SQL of the {name}", []).append("found")

    for index in range(TRIES):
        poll(2 * index, UNOFFERED)
        with hub.pool.connection() as holder, holder.transaction():
            occupancy.lock(holder)
            poll(2 * index + 1, UNOFFERED + PLACEMENT_HELD)
    _report(figures, client, answers)
    assert {len(found) for found in figures.values()} == {TRIES}
    assert len(figures) == 4
    assert all(max(found) < BOUND for found in figures.values()), figures
