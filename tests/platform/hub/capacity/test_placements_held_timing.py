"""U-HUB-capacity (timing, rule E-87, ADR-1191): the source's list of the work VM placements it holds (ML-18,
`agent_hub.workplace.store.held`, the body `{held}` of `POST /v1/device/work-placements/cancel`) at a volume like
production's.

The estate is the one of `test_work_start_timing.py` (`_seeded`) plus the `PLACEMENTS` ended placements of
`test_work_start_placed_timing.py` and `RUNNING` running ones, of which `OWN` belong to the caller: more than the work
VMs of one device, and as many changes in one call as a call may make (`store.HELD_STEP`).

Every call of `PATHS` is measured at the hub around the whole request (`HubTime`), `TRIES` times without a held lock and
`TRIES` times while another connection holds the audit lock and the placement lock, there each as the write log's first
row of its key; each single one is asserted below `BOUND`. The plan of `HELD_SQL` scans neither the
placements nor the tickets sequentially, also for a list of the most IDs the route takes.
"""

from __future__ import annotations

import contextlib
import time
from typing import Any

import pytest

from agent_hub.features import WORK_VM_ONE_CORE_ALL, Switches
from agent_hub.scheduler import occupancy
from agent_hub.workplace import store
from agent_hub.workplace.routes import HELD_MAX
from tests.platform import feature_switches
from tests.platform.hub.capacity.test_work_start_placed_switched_off_timing import _RUNNING, RUNNING
from tests.platform.hub.capacity.test_work_start_placed_timing import _HISTORY, HELD, PLACEMENTS, _first_rows
from tests.platform.hub.capacity.test_work_start_timing import BOUND, TRIES, _report, _seeded
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime
from tests.platform.hub.seeding import seeding
from tests.platform.hub.tasks.support import Desk

CANCEL = "/v1/device/work-placements/cancel"
"""Named here, so `scripts/measure_response_time.py` measures the endpoint with this test."""
OWN = 2 * store.HELD_STEP
_OWN = (
    "UPDATE hub.work_placement SET source = %(caller)s, id = overlay(id::text PLACING '7' FROM 15)::uuid WHERE id IN"
    " (SELECT id FROM hub.work_placement WHERE state = 'running' ORDER BY work_start LIMIT %(count)s)"
    " RETURNING id::text"
)
"""The caller's running placements, under IDs of the form the route takes (version 7; the seeded ones are random)."""
_OTHERS = (
    "UPDATE hub.work_placement SET source = %(other)s"
    " WHERE state = 'running' AND source = %(caller)s AND NOT (id = ANY(%(own)s::uuid[]))"
)
_REVIVED = (
    "UPDATE hub.work_placement SET state = 'running', reason = NULL, ended_at = NULL, missing_since = NULL"
    " WHERE id = ANY(%s::uuid[])"
)
"""The ended placements run again for the next round (the test's own step)."""
STRANGERS = [f"0193002d-0000-7000-8000-{number:012x}" for number in range(HELD_MAX - store.HELD_STEP)]
"""IDs the hub does not know, which fill a list up to the most IDs the route takes (`HELD_MAX`)."""
PATHS = ("all named", "1,000 named", "missing for the first time", "named again", "missing again", "ended")
"""`1,000 named` changes nothing; `ended` ends `HELD_STEP` placements and names 1,000 IDs as well."""


@pytest.fixture
def switches() -> Switches | None:
    """Every feature on but the one-core rule of every work VM: `work_vm_anywhere` on."""
    return feature_switches.without(WORK_VM_ONE_CORE_ALL)


def _volume(desk: Desk, migrated_db: HubDatabase) -> list[str]:
    """Seed the volume of the module docstring; the running placements of the caller."""
    _seeded(desk, migrated_db)
    scene, hub = desk.scene, desk.hub
    values = {"now": hub.clock(), "caller": scene.device.id, "other": scene.other_device.id}
    with seeding(hub.pool) as connection:  # the test's own bulk rows, off the hub's timed pool
        connection.execute(_HISTORY, {**values, "count": PLACEMENTS})
        connection.execute(_RUNNING, {**values, "count": RUNNING})
        own = [str(row[0]) for row in connection.execute(_OWN, {**values, "count": OWN}).fetchall()]
        connection.execute(_OTHERS, {**values, "own": own})
        connection.execute("ANALYZE hub.work_placement, hub.work_start")
    quiet(migrated_db, "hub.work_placement", "hub.work_start")
    assert len(own) == OWN
    return own


@pytest.mark.timing
@pytest.mark.timeout(1200)
def test_the_list_of_held_placements_answers_within_the_maximum_at_production_volume(
    world: World, fleet: Fleet, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = Desk(org_device_scene(world))
    scene, hub = desk.scene, desk.hub
    own = _volume(desk, migrated_db)
    kept, forgotten = own[: store.HELD_STEP], own[store.HELD_STEP :]
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    source = fleet.client(scene.device)
    figures: dict[str, list[float]] = {}
    client: dict[str, list[float]] = {}
    answers: dict[str, list[str]] = {}

    def measured(name: str, named: list[str], ended: int, *, locked: bool) -> None:
        requests = len(hub_time.seconds)
        with contextlib.ExitStack() as holding:
            if locked:
                holder: Any = holding.enter_context(hub.pool.connection())
                holding.enter_context(holder.transaction())
                occupancy.lock(holder)
                _first_rows(hub.app.state.hub.read_log)
            started = time.perf_counter()
            response = source.post(CANCEL, json={"held": named})
            seconds = time.perf_counter() - started
        assert response.status_code == 200, (name, response.text)
        assert len(response.json()["ended"]) == ended, name
        assert len(hub_time.seconds) == requests + 1, name
        path = name + (HELD if locked else "")
        figures.setdefault(path, []).append(hub_time.seconds[-1])
        client.setdefault(path, []).append(seconds)
        answers.setdefault(path, []).append(str(ended))

    for index in range(2 * TRIES):
        locked = bool(index % 2)
        measured("all named", own, 0, locked=locked)
        measured("1,000 named", (own + STRANGERS)[:HELD_MAX], 0, locked=locked)
        measured("missing for the first time", kept, 0, locked=locked)
        measured("named again", own, 0, locked=locked)
        measured("missing again", kept, 0, locked=locked)
        hub.clock.advance(60)
        measured("ended", STRANGERS + kept, len(forgotten), locked=locked)
        with seeding(hub.pool) as connection:
            connection.execute(_REVIVED, (forgotten,))
    _report(figures, client, answers)
    for named in (own, STRANGERS + kept):
        _plan(hub, scene.device.id, named)
    assert set(figures) == {name + suffix for name in PATHS for suffix in ("", HELD)}
    assert {len(found) for found in figures.values()} == {TRIES}
    assert all(max(found) < BOUND for found in figures.values()), figures


def _plan(hub: Any, device: str, named: list[str]) -> None:
    now = hub.clock()
    values = {"held": named, "source": device, "due": now - store.FORGOTTEN_AFTER, "step": store.HELD_STEP}
    with hub.pool.connection() as connection:
        plan = "\n".join(str(row[0]) for row in connection.execute("EXPLAIN " + store.HELD_SQL, values))
        asked = (named, device, list(store.STARTING), ["stopped"])
        plan += "\n" + "\n".join(str(row[0]) for row in connection.execute("EXPLAIN " + store.STANDING_SQL, asked))
    print(f"ML-18 held: plan\n{plan}")
    assert "Seq Scan on work_placement" not in plan, plan
    assert "Seq Scan on work_start" not in plan, plan
