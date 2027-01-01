"""U-HUB-scheduler (timing, rule E-87, ADR-1191 sections 2 and 6): the session VMs a new session can join (ADR-3028) at
a volume like production's, every single call measured.

The estate of `test_free_order_timing.py` (`DEVICES` online devices assigned to one workgroup, 100,000 tasks, 500,000
ended and 20,000 resting main sessions, every device with its figures), and on top on every device one running VM
of the workgroup with a fresh sample, `WORKING` working sessions with theirs, `SUSPENDED` suspended ones and one session
on its way to the VM, and on every second device a child that waits for a new VM. All of it belongs to one workgroup -
more than any workgroup of production has, so the read of one workgroup's VMs is held to the bound at its worst.

`TRIES` calls each, every one held to the maximum (`BOUND`): the VMs of the workgroup (`sessionvms.read`), the VM a
session joins on one device (`sessionvms.join`), the candidates (`load.candidates`), the bookings of the children
(`placement.booked_many`), the reservations (`diskroom.reservations`), the whole placement (`load.decide`), and at the
hub `POST /v1/tasks`, which places the new session."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.agents.combinations import CLAUDE_CODE
from agent_hub.http import maximum
from agent_hub.operations import placement
from agent_hub.scheduler import diskroom, load, sessionvms
from agent_hub.scheduler.core import Placement
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_free_order_timing import FIGURES
from tests.platform.hub.scheduler.test_runner_version_timing import (
    DEVICES,
    SEEDED,
    TRIES,
    V7,
    HubTime,
    _at_hub,
    _copied,
    _estate,
    _ok,
)
from tests.platform.hub.tasks.support import Desk

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call within the maximum, each single one."""
WORKING, SUSPENDED = 12, 40
_VMS = """
INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib, created_at, state_at)
SELECT 'vm-' || lpad(to_hex(row_number() OVER (ORDER BY a.device_id)), 8, '0'), a.device_id, a.wg_id, 'running',
  'golden-1', 4, 8192, 60, %(now)s - interval '1 day', %(now)s
FROM hub.wg_device a WHERE a.wg_id = %(wg)s AND a.unassigned_seq IS NULL
"""
_SESSIONS = """
WITH t AS (SELECT array_agg(id) AS a FROM hub.task WHERE id <> %(task)s)
INSERT INTO hub.session (<columns>)
SELECT <values>
FROM hub.session x, t, hub.vm v, generate_series(1, %(count)s) i WHERE x.id = %(session)s AND v.wg_id = %(wg)s
"""
_VALUES = {
    "id": V7,
    "task_id": "t.a[1 + (i * 7919 + hashtext(v.id) %% 90000 + 90000) %% cardinality(t.a)]",
    "device_id": "v.device_id",
    "state": "%(state)s::text",
    "vm_id": "v.id",
    "join_vm_id": "NULL",
}
_SAMPLES = """
INSERT INTO hub.metric_latest (entity_kind, entity_id, ts, device_id, state, mem_used_bytes)
SELECT 'session', s.id::text, %(now)s, s.device_id, 'running', 314572800 FROM hub.session s
WHERE s.vm_id IS NOT NULL AND s.state = 'working'
UNION ALL SELECT 'vm', v.id, %(now)s, v.device_id, 'running', 0 FROM hub.vm v
"""
_ROOM = """
UPDATE hub.metric_latest SET guest_mem_available_bytes = 4294967296, load1 = 0.8 WHERE entity_kind = 'vm'
"""


def _seed(desk: Desk, owner: psycopg.Connection[Any]) -> None:
    """The volume of the module docstring on top of `_estate`."""
    task, session = _estate(desk, owner)
    now = desk.hub.clock()
    values = {"task": task, "session": session, "now": now, "wg": desk.wg}
    with owner.transaction():
        owner.execute(FIGURES, {"now": now})
        owner.execute(_VMS, values)
        rows = _copied(owner, _SESSIONS, "session", _VALUES)
        owner.execute(rows, {**values, "count": WORKING, "state": "working"})
        owner.execute(rows, {**values, "count": SUSPENDED, "state": "suspended"})
        joining = {**_VALUES, "vm_id": "NULL", "join_vm_id": "v.id", "placed_at": "%(now)s"}
        owner.execute(_copied(owner, _SESSIONS, "session", joining), {**values, "count": 1, "state": "requested"})
        waiting = {**joining, "join_vm_id": "NULL", "depth": "1", "parent_session_id": "x.id"}
        owner.execute(
            _copied(owner, _SESSIONS + " AND right(v.id, 1) < '8'", "session", waiting),
            {**values, "count": 1, "state": "requested"},
        )
        owner.execute(_SAMPLES, values)
        owner.execute(_ROOM)


def _calls(desk: Desk, connection: Any) -> dict[str, Callable[[], object]]:
    now, online = desk.hub.clock(), desk.hub.config.device_online_seconds
    ids = [item.device_id for item in load.candidates(connection, desk.wg, now, online)]
    assert len(ids) >= DEVICES
    return {
        "sessionvms.read": lambda: sessionvms.read(connection, desk.wg, now),
        "sessionvms.join": lambda: sessionvms.join(connection, desk.wg, ids[0], CLAUDE_CODE, now),
        "load.candidates": lambda: load.candidates(connection, desk.wg, now, online),
        "placement.booked_many": lambda: placement.booked_many(connection, ids),
        "diskroom.reservations": lambda: diskroom.reservations(connection, ids, now),
        "load.decide": lambda: load.decide(connection, desk.wg, now, online),
    }


@pytest.mark.timing
@pytest.mark.timeout(1800)
def test_the_running_vms_are_read_within_the_maximum_at_production_volume(
    world: World, migrated_db: HubDatabase, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = Desk(org_device_scene(world))
    _seed(desk, owner)
    quiet(migrated_db, *SEEDED, "hub.vm", "hub.metric_latest")
    hub = desk.hub
    figures: dict[str, list[float]] = {}
    with hub.pool.connection() as connection:
        found = sessionvms.read(connection, desk.wg, hub.clock())
        assert sum(len(vms) for vms in found.vms.values()) >= DEVICES
        assert all(vm.sessions == WORKING and vm.room for vms in found.vms.values() for vm in vms)
        assert len(placement.booked_many(connection, list(found.vms))) > DEVICES // 3
        decision = load.decide(connection, desk.wg, hub.clock(), hub.config.device_online_seconds)
        assert isinstance(decision, Placement)
        assert " new_vm=no " in decision.detail
        connection.rollback()
        for name, call in _calls(desk, connection).items():
            figures[name] = []
            for _ in range(TRIES):
                started = time.perf_counter()
                call()
                figures[name].append(time.perf_counter() - started)
                connection.rollback()
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    figures["POST /v1/tasks"], _client = _at_hub(hub_time, lambda: _ok(desk.create(desk.scene.writer)))
    print(
        "\n".join(
            f"ADR-3028 {name}: {max(values) * 1000:.1f} ms; every call ms {[round(v * 1000, 1) for v in values]}"
            for name, values in figures.items()
        )
    )
    over = {name: max(values) for name, values in figures.items() if max(values) > BOUND}
    assert not over, over
