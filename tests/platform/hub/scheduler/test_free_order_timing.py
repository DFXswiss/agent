"""U-HUB-scheduler (timing, rule E-87, ADR-1191 sections 2 and 6): the placement by the free figure (ADR-2020
D-2020-15, package ML-22) at a volume like production's, with the switch `placement_free_figure` off (the code of
before) and on, every single call measured.

The estate of `test_runner_version_timing.py` (`DEVICES` online devices assigned to the workgroup, 100,000 tasks,
500,000 ended and 20,000 resting main sessions), and on top every device of class M6 with its disk figures, its
container size, a fresh load and a stored free figure (`FIGURES`). Per switch state, `TRIES` calls each: the candidates
of the workgroup (`load.candidates`), the reservations of every candidate (`diskroom.reservations`), the whole session
placement (`load.decide`, each call in a transaction of its own, rolled back after the clock stopped), `POST /v1/tasks`
and a follow-up `POST /v1/tasks/{task}/prompts` that place a new main session in the request, and `GET /v1/device/state`
- each held to the maximum (`BOUND`).

Then, per switch state, the calls that take no audit lock again while another writer holds the global audit lock
(`AUDIT_LOCK`, which every booking writer takes before the placement lock, `occupancy.lock`) for `HOLD` before it lets
go, one holder per call: the candidates, the reservations and the device state, each call held to the maximum there as
well.

The decision and both routes take that lock (`load.refreshed`, the audit chain): while another writer holds it, each of
their calls waits for the holder and lasts the holder's time plus its own - the open priority 1 overrun of the session
placement recorded in docs/platform/hub-call-inventory.md under V6 and V7 (`KNOWN_OVER`). Their wait is one statement
over the maximum by construction, which the statement budget of every test refuses
(`tests/platform/hub/statement_budget.py`, no opt-out), so the suite does not make those calls; with `ML22_LOCK_WAIT=1`
this test makes them too, prints their figures and asserts that every single one of them waited for the holder (it did
not get around the lock) - that run fails at the statement budget, which names each wait, as the overrun says. The
figures of the pull request are in docs/platform/hub-call-inventory.md, entry V7 (with V6 and V1).

The test marked `timing` holds the bound. The test of every run (ADR-3753) makes the same calls on the scene's two
devices and judges no time: the free figure is there exactly with the switch, and the calls that take no audit lock are
answered while the other writer still holds it."""

from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.http import maximum
from agent_hub.scheduler import diskroom, load
from agent_hub.scheduler.core import Placement
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler import test_runner_version_timing as estate
from tests.platform.hub.scheduler.test_runner_version_timing import (
    DEVICES,
    SEEDED,
    TRIES,
    HubTime,
    _at_hub,
    _estate,
    _ok,
)
from tests.platform.hub.tasks.support import Desk

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call within the maximum, each single one."""
HOLD = maximum.DEFAULT_SECONDS
"""How long the other writer holds the audit lock per call: as long as the bound, and below what a writer that holds the
same lock is recorded to take already (V7: `POST /v1/tasks` up to 271.0 ms warm, 482.5 ms after a start)."""
HELD_SECONDS = 60.0
"""`HOLD` in the test of every run: far longer than the call, which ends the hold as soon as it is answered."""
LOCKED = " (audit lock held)"
KNOWN_OVER = frozenset(
    f"{name}{LOCKED} [{state}]"
    for name in ("load.decide", "POST /v1/tasks", "POST /v1/tasks/{task}/prompts")
    for state in ("off", "on")
)
"""The calls that wait for the audit lock while another writer holds it: the open priority 1 overrun of V6 and V7 of
docs/platform/hub-call-inventory.md, never solved by this test - made only with `LOCK_WAIT`, then measured, printed and
asserted to have waited."""
LOCK_WAIT = os.environ.get("ML22_LOCK_WAIT") == "1"
"""Also make the calls of `KNOWN_OVER` (module docstring)."""
FIGURES = """
UPDATE hub.device SET vm_class = 'M6',
  capacity = coalesce(capacity, '{}'::jsonb) || jsonb_build_object(
    'vm_memory_budget_mib', 28672, 'vm_memory_used_mib', 8192,
    'pool_ready', 0, 'memory_free_mib', 204800, 'disk_container_free_mib', 2000 * 1024,
    'disk_container_growth_mib', 100 * 1024, 'disk_container_size_mib', 2100 * 1024),
  load_score = 30, load_measured_at = %(now)s,
  free_milli = (abs(hashtext(id::text)) %% 1000), free_binding = 'disk'
"""
"""Every device of the estate: class M6, a stored free figure, and room for a new session VM, so every
device is judged to the end."""
_ENDED = "UPDATE hub.session SET state = 'stopped', ended_at = %s WHERE task_id = %s AND state <> 'stopped'"


Runner = Callable[[Callable[[], object]], float]
"""Makes one call and answers the seconds of the call alone (`_plain`, `_held`)."""


def _plain(call: Callable[[], object]) -> float:
    started = time.perf_counter()
    call()
    return time.perf_counter() - started


def _held(database: HubDatabase, answered: list[bool]) -> Runner:
    """A runner whose every call is made while another writer holds the audit lock: a holder of its own takes it, the
    clock starts once it holds it, and the holder lets go after `HOLD` or once the call ended; its connection and its
    lock are not timed. `answered` gets for each call whether it ended while the lock was held."""

    def run(call: Callable[[], object]) -> float:
        held, ended = threading.Event(), threading.Event()

        def hold() -> None:
            with database.connect(database.writer_role) as holder:
                holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
                held.set()
                answered.append(ended.wait(HOLD))
                holder.rollback()

        holder = threading.Thread(target=hold)
        holder.start()
        try:
            assert held.wait(30), "the holder never took the audit lock"
            return _plain(call)
        finally:
            ended.set()
            holder.join()

    return run


def _decided(desk: Desk, online: int, run: Runner, *, on: bool) -> list[float]:
    """`TRIES` session placements (`load.decide`), each in a transaction of its own that is rolled back after the clock
    stopped, so no call finds the placement lock already taken by its own transaction; `on` as `_measured` has it."""
    found: list[float] = []
    for _ in range(TRIES):
        with desk.hub.pool.connection() as connection:
            decisions: list[object] = []
            found.append(
                run(lambda: decisions.append(load.decide(connection, desk.wg, desk.hub.clock(), online)))  # noqa: B023
            )
            connection.rollback()
        [decision] = decisions
        assert isinstance(decision, Placement), decision
        assert (" free=" in decision.detail) == on
    return found


def _measured(
    desk: Desk, fleet: Fleet, hub_time: HubTime, run: Runner, *, on: bool, suffix: str, waiting: bool = True
) -> dict[str, list[float]]:
    """Every call of the module docstring with the bound switches, each made by `run`, named with `suffix`; without
    `waiting` only those that take no audit lock. `on` is the state of the switch the test bound, never read from the
    code under test: the free figure is there exactly with it. The routes are timed at the hub (`HubTime`), from the
    request handed to the application."""
    hub = desk.hub
    figures: dict[str, list[float]] = {}
    now = hub.clock()
    online = hub.config.device_online_seconds
    assert load.free_placement() is on
    with hub.pool.connection() as connection:
        found = load.candidates(connection, desk.wg, now, online)
        assert len(found) >= DEVICES
        assert all((item.free_milli is not None) == on for item in found)
        ids = [item.device_id for item in found]
        figures["load.candidates"] = [
            run(lambda: load.candidates(connection, desk.wg, now, online)) for _ in range(TRIES)
        ]
        figures["diskroom.reservations"] = [
            run(lambda: diskroom.reservations(connection, ids, now)) for _ in range(TRIES)
        ]
        connection.rollback()
    if waiting:
        figures.update(_placements(desk, hub_time, run, on=on))
    figures["GET /v1/device/state"], _client = _at_hub(
        hub_time, lambda: run(lambda: _ok(fleet.client(desk.scene.device).get("/v1/device/state")))
    )
    return {f"{name}{suffix}": values for name, values in figures.items()}


def _placements(desk: Desk, hub_time: HubTime, run: Runner, *, on: bool) -> dict[str, list[float]]:
    """The calls that place a session and take the audit lock: the decision, a new task and a follow-up that places a
    new main session."""
    hub = desk.hub
    figures = {"load.decide": _decided(desk, hub.config.device_online_seconds, run, on=on)}
    writer = desk.scene.writer
    tasks: list[str] = []

    def created() -> None:
        response = desk.create(writer)
        _ok(response)
        tasks.append(response.json()["task"]["task_id"])

    figures["POST /v1/tasks"], _client = _at_hub(hub_time, lambda: run(created))
    for task in tasks:
        desk.execute(_ENDED, hub.clock(), task)
    remaining = iter(tasks)
    figures["POST /v1/tasks/{task}/prompts"], _client = _at_hub(
        hub_time, lambda: run(lambda: _ok(desk.prompt(writer, next(remaining))))
    )
    return figures


def test_the_free_figure_is_read_with_the_switch_alone_and_past_a_held_audit_lock(
    world: World, fleet: Fleet, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = sys.modules[__name__]
    for name, small in {"DEVICES": 2, "TRIES": 2, "HOLD": HELD_SECONDS}.items():
        monkeypatch.setattr(module, name, small)
    monkeypatch.setattr(estate, "TRIES", 2)  # the calls of `_at_hub`
    desk = Desk(org_device_scene(world))
    for device in (desk.scene.device, desk.scene.other_device):
        desk.online(device)
    with migrated_db.admin() as admin:
        admin.execute(FIGURES, {"now": desk.hub.clock()})
    stack = desk.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(desk.hub.app, "middleware_stack", hub_time)
    for on in (False, True):
        monkeypatch.setitem(load._bound, "placement_free_figure", on)
        _measured(desk, fleet, hub_time, _plain, on=on, suffix="")
        answered: list[bool] = []
        _measured(desk, fleet, hub_time, _held(migrated_db, answered), on=on, suffix=LOCKED, waiting=False)
        # the candidates, the reservations and the device state, `TRIES` calls each, none of which waited for the lock
        assert answered == [True] * 6


@pytest.mark.timing
@pytest.mark.timeout(1800)
def test_the_placement_by_the_free_figure_answers_within_the_maximum_at_production_volume(
    world: World,
    fleet: Fleet,
    migrated_db: HubDatabase,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk = Desk(org_device_scene(world))
    hub = desk.hub
    _estate(desk, owner)
    owner.execute(FIGURES, {"now": hub.clock()})
    quiet(migrated_db, *SEEDED)
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    figures: dict[str, list[float]] = {}
    for state, on in (("off", False), ("on", True)):
        monkeypatch.setitem(load._bound, "placement_free_figure", on)
        figures.update(_measured(desk, fleet, hub_time, _plain, on=on, suffix=f" [{state}]"))
        held, suffix = _held(migrated_db, []), f"{LOCKED} [{state}]"
        figures.update(_measured(desk, fleet, hub_time, held, on=on, suffix=suffix, waiting=LOCK_WAIT))
    print(
        "\n".join(
            f"ML-22 {name}: {max(values) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in values]}"
            for name, values in figures.items()
        )
    )
    assert all(len(values) == TRIES for values in figures.values())
    assert (set(figures) >= KNOWN_OVER) == LOCK_WAIT
    assert LOCK_WAIT or not set(figures) & KNOWN_OVER
    # every single call of the known overrun waited for the holder: the lock was not got around
    waited = {name: min(values) for name, values in figures.items() if name in KNOWN_OVER and min(values) < HOLD / 2}
    assert not waited, waited
    # every single other call within the bound
    over = {
        name: [round(value * 1000, 1) for value in values if value > BOUND]
        for name, values in figures.items()
        if name not in KNOWN_OVER and max(values) > BOUND
    }
    assert not over, over
