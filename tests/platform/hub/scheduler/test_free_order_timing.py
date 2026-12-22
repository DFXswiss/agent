"""U-HUB-scheduler (timing, rule E-87, ADR-1191 sections 2 and 6): the placement by the free figure (ADR-2020
D-2020-15, package ML-22) at a volume like production's, each single call within 100 ms (`BOUND`).

The estate of `test_runner_version_timing.py` (`DEVICES` online devices assigned to the workgroup, 100,000 tasks,
500,000 ended and 20,000 resting main sessions), and on top every device of class M6 with its disk figures, its
container size, a fresh load and a stored free figure (`FIGURES`). With the switch `placement_free_figure` on (every
candidate then carries its figure and the expected work VM, `agent_hub.scheduler.load._with_free`), measured `TRIES`
times each: the candidates of the workgroup (`load.candidates`), the reservations of every candidate
(`diskroom.reservations`), the whole session placement (`load.decide`), `POST /v1/tasks` and a follow-up
`POST /v1/tasks/{task}/prompts` that place a new main session in the request, and `GET /v1/device/state`; then the
candidates and the reservations again while another writer holds the global audit lock (they take none; the decision
itself takes the placement lock after them, as before). The figures of
the pull request are in docs/platform/hub-call-inventory.md, entry M73."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.scheduler import diskroom, load
from agent_hub.scheduler.core import Placement
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import (
    DEVICES,
    SEEDED,
    TRIES,
    HubTime,
    _at_hub,
    _estate,
    _ok,
    _slowest,
)
from tests.platform.hub.tasks.support import Desk

BOUND = 0.1
"""ADR-1191 section 1: every call within 100 ms, each single one."""
FIGURES = """
UPDATE hub.device SET vm_class = 'M6',
  capacity = coalesce(capacity, '{}'::jsonb) || jsonb_build_object(
    'vm_memory_budget_mib', 28672, 'vm_memory_used_mib', 8192, 'vm_slots_total', 3, 'vm_slots_free', 2,
    'pool_ready', 0, 'memory_free_mib', 204800, 'disk_container_free_mib', 2000 * 1024,
    'disk_container_growth_mib', 100 * 1024, 'disk_container_size_mib', 2100 * 1024),
  load_score = 30, load_measured_at = %(now)s,
  free_milli = (abs(hashtext(id::text)) %% 1000), free_binding = 'disk'
"""
"""Every device of the estate: class M6, a stored free figure, and room for a new session VM beside the work VMs its
placed sessions let expect. The estate's 20,000 resting sessions have no session VM (`vm_id` NULL), so each of them
counts one expected work VM on its device (about 66 per device, `Reserved.sessions`): with the room of a real device
every device would be full and no placement would be measured."""
_ENDED = "UPDATE hub.session SET state = 'stopped', ended_at = %s WHERE task_id = %s AND state <> 'stopped'"


@pytest.mark.timing
@pytest.mark.timeout(1200)
def test_the_placement_by_the_free_figure_answers_within_100_ms_at_production_volume(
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
    monkeypatch.setitem(load._bound, "placement_free_figure", True)
    online = hub.config.device_online_seconds
    figures: dict[str, list[float]] = {}
    now = hub.clock()
    with hub.pool.connection() as connection:
        found = load.candidates(connection, desk.wg, now, online)
        assert len(found) >= DEVICES
        assert all(item.free_milli is not None and item.work_disk_mib > 0 for item in found)
        ids = [item.device_id for item in found]
        figures["load.candidates"] = _slowest(lambda: load.candidates(connection, desk.wg, now, online))
        figures["diskroom.reservations"] = _slowest(lambda: diskroom.reservations(connection, ids, now))
        figures["load.decide"] = _slowest(lambda: load.decide(connection, desk.wg, now, online))
        decision = load.decide(connection, desk.wg, now, online)
        assert isinstance(decision, Placement), decision
        assert " free=" in decision.detail
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    writer = desk.scene.writer
    tasks: list[str] = []

    def created() -> None:
        response = desk.create(writer)
        _ok(response)
        tasks.append(response.json()["task"]["task_id"])

    figures["POST /v1/tasks"], _client = _at_hub(hub_time, created)
    for task in tasks:
        desk.execute(_ENDED, hub.clock(), task)
    remaining = iter(tasks)
    figures["POST /v1/tasks/{task}/prompts"], _client = _at_hub(
        hub_time, lambda: _ok(desk.prompt(writer, next(remaining)))
    )
    figures["GET /v1/device/state"], _client = _at_hub(
        hub_time, lambda: _ok(fleet.client(desk.scene.device).get("/v1/device/state"))
    )
    # another writer holds the global audit lock: the reads this change touches take none and never wait for it (the
    # decision itself takes the placement lock after them, `load.refreshed`, as before this change)
    with migrated_db.connect(migrated_db.writer_role) as holder:
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        now = hub.clock()
        with hub.pool.connection() as connection:
            figures["load.candidates (audit lock held)"] = _slowest(
                lambda: load.candidates(connection, desk.wg, now, online)
            )
            figures["diskroom.reservations (audit lock held)"] = _slowest(
                lambda: diskroom.reservations(connection, ids, now)
            )
        holder.rollback()
    print(
        "\n".join(
            f"ML-22 {name}: {max(values) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in values]}"
            for name, values in figures.items()
        )
    )
    assert all(len(values) == TRIES for values in figures.values())
    over = {name: max(values) for name, values in figures.items() if max(values) > BOUND}
    assert not over, over
