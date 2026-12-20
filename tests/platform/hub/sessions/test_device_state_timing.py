"""U-HUB-sessions (timing, rule E-87, ADR-1191 sections 2 and 6): `GET /v1/device/state` of a device that lists hundreds
of sessions, every single request and every statement behind it (the violation V1 of
`docs/platform/hub-call-inventory.md`).

The fixture is the one of `tests/platform/hub/placement/test_density_timing.py` of pull request #1872, which verifies
its own change on it; the SQL below is copied from there unchanged. Two scenes, each measured on its own:

- `original`: the estate of `test_runner_version_timing.py` (`DEVICES` online devices, 100,000 tasks, 500,000 ended
  and 20,000 resting main sessions, all resting on the measured device), and on that device `OWN_VMS` running 4-core
  VMs with `PER_VM` occupying sessions each;
- `device_600`: the same estate with the resting sessions on the scene's other device, so the measured device holds
  only the 600 sessions on its VMs.

Both have `OTHER_VMS` running VMs spread over the other devices, and a sample of every VM and of every occupying
session every `STEP` seconds over `HISTORY` samples, with `hub.metric_latest` kept as the outbox handler keeps it.

Measured: the device state of the device at the hub (`HubTime`, ADR-1191 section 2: the first request cold, then
`TRIES` more) and every statement of those requests by the hub's own timing (`agent_hub.http.timing.TIMINGS`, per
statement shape of the route: this scene's runs and runs over 100 ms; the slowest is the process's, so a figure per
scene comes from a run of that scene alone). The statement budget of the test run
(`tests/platform/hub/statement_budget.py`) fails the test on any statement over 100 ms as well. Printed: every figure.
The bound holds for every single request and statement, the cold one included; nothing is retried, averaged or
skipped."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub.http import timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import SEEDED, HubTime, _estate
from tests.platform.hub.tasks.support import Desk

BOUND = 0.1
"""ADR-1191 section 1: every request and every statement within 100 ms, each single one."""
ROUTE = "/v1/device/state"
TRIES = 20
OWN_VMS = 40
PER_VM = 15
OTHER_VMS = 600
STEP = 15
HISTORY = 3600 // STEP
"""An hour of samples per VM and session."""
OWN_FIRST = 0xF0000000

_VMS = """
INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib, created_at, state_at)
SELECT 'vm-' || lpad(to_hex(%(first)s + i), 8, '0'), %(device)s, %(wg)s::uuid, 'running', 'golden-1', 4, 8192, 60,
  %(now)s, %(now)s
FROM generate_series(0, %(own)s - 1) i
UNION ALL
SELECT 'vm-' || lpad(to_hex(i), 8, '0'), d.a[1 + i %% cardinality(d.a)], %(wg)s::uuid, 'running', 'golden-1', 4, 8192,
  60, %(now)s, %(now)s
FROM (SELECT array_agg(id ORDER BY id) AS a FROM hub.device WHERE id <> %(device)s) d, generate_series(1, %(other)s) i
"""
_OCCUPY = """
UPDATE hub.session s SET vm_id = 'vm-' || lpad(to_hex(%(first)s + (n.r - 1) / %(per)s), 8, '0'), device_id = %(device)s,
  state = CASE WHEN n.r %% 3 = 0 THEN 'working' ELSE 'idle' END
FROM (SELECT id, row_number() OVER (ORDER BY id) AS r FROM hub.session WHERE state = 'idle' AND vm_id IS NULL) n
WHERE s.id = n.id AND n.r <= %(own)s * %(per)s
"""
_ELSEWHERE = """
UPDATE hub.session SET device_id = %(other_device)s WHERE device_id = %(device)s AND vm_id IS NULL AND state = 'idle'
"""
_VM_SAMPLES = """
INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, mem_used_bytes, mem_limit_bytes, reachable,
  state, cpus, guest_mem_total_bytes, guest_mem_available_bytes, mem_reserve_bytes, load1, mem_psi_some_avg60,
  mem_psi_full_avg60)
SELECT 'vm', v.id, %(now)s - make_interval(secs => k * %(step)s + 1), v.device_id, 4 * 2^30, 8 * 2^30, true, 'running',
  4, 8 * 2^30, (2 + (v.id > 'vm-f') :: int) * 2^30, 793 * 2^20, 1.5, 0, 0
FROM hub.vm v, generate_series(0, %(history)s - 1) k
"""
_SESSION_SAMPLES = """
INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, mem_used_bytes, reachable, state)
SELECT 'session', s.id::text, %(now)s - make_interval(secs => k * %(step)s + 2), s.device_id, 280 * 2^20, true,
  'running'
FROM hub.session s, generate_series(0, %(history)s - 1) k
WHERE s.vm_id IS NOT NULL
"""
_LATEST = """
INSERT INTO hub.metric_latest (entity_kind, entity_id, ts, device_id, session_id, state)
SELECT DISTINCT ON (entity_kind, entity_id) entity_kind, entity_id, ts, device_id, session_id, state
FROM hub.metric_sample ORDER BY entity_kind, entity_id, ts DESC
ON CONFLICT (entity_kind, entity_id) DO UPDATE SET ts = EXCLUDED.ts WHERE hub.metric_latest.ts < EXCLUDED.ts
"""
TABLES = ("hub.vm", "hub.session", "hub.metric_sample", "hub.metric_latest", "hub.device")


def _vms(owner: psycopg.Connection[Any], desk: Desk, *, elsewhere: bool) -> None:
    """The VMs, their occupying sessions and their samples of the module docstring (the SQL of #1872)."""
    values: dict[str, Any] = {
        "now": desk.hub.clock(), "device": desk.scene.device.id, "other_device": desk.scene.other_device.id,
        "wg": desk.wg, "first": OWN_FIRST, "own": OWN_VMS, "other": OTHER_VMS, "per": PER_VM, "step": STEP,
        "history": HISTORY,
    }  # fmt: skip
    with owner.transaction():
        owner.execute(_VMS, values)
        owner.execute(_OCCUPY, values)
        if elsewhere:
            owner.execute(_ELSEWHERE, values)
        owner.execute(_VM_SAMPLES, values)
        owner.execute(_SESSION_SAMPLES, values)
        owner.execute(_LATEST)
        owner.execute(
            'UPDATE hub.device SET capacity = \'{"vm_slots_free": 1, "pool_ready": 0}\'::jsonb WHERE id = %s',
            (desk.scene.device.id,),
        )
    owner.execute("ANALYZE " + ", ".join(TABLES))


def _route_statements() -> dict[str, tuple[int, int, float]]:
    """Per statement shape of the route: how many ran, how many of them over 100 ms and the slowest of the process,
    from the hub's own timing."""
    found: dict[str, tuple[int, int, float]] = {}
    for item in timing.TIMINGS.snapshot().statements:
        if ROUTE in item.owner:
            found[f"{item.shape.digest} {item.shape.text}"] = (item.count, item.over, item.largest)
    return found


@pytest.mark.timing
@pytest.mark.timeout(1800)
@pytest.mark.parametrize("scene", ["original", "device_600"])
def test_the_device_state_of_a_device_with_hundreds_of_sessions_answers_within_100_ms(  # noqa: PLR0917
    world: World,
    fleet: Fleet,
    migrated_db: HubDatabase,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    scene: str,
) -> None:
    desk = Desk(org_device_scene(world))
    _estate(desk, owner)
    _vms(owner, desk, elsewhere=scene == "device_600")
    quiet(migrated_db, *dict.fromkeys((*SEEDED, *TABLES)))
    hub = desk.hub
    listed = desk.rows(
        "SELECT count(*) FROM hub.session WHERE device_id = %s AND state NOT IN ('stopped', 'failed')",
        desk.scene.device.id,
    )[0][0]
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    client = fleet.client(desk.scene.device)
    before = _route_statements()
    for _ in range(1 + TRIES):  # the first one cold
        response = client.get(ROUTE)
        assert response.status_code == 200, response.text
    assert len(hub_time.seconds) == 1 + TRIES
    sessions = response.json()["sessions"]
    assert len(sessions) == listed
    assert len(response.json()["agent_profiles"]["sessions"]) == listed
    # this scene's runs and runs over 100 ms of each statement (the hub keeps its figures per process; the slowest is
    # the process's, so the bound is judged on the runs over 100 ms of this scene)
    statements = {
        shape: (count - before.get(shape, (0, 0, 0.0))[0], over - before.get(shape, (0, 0, 0.0))[1], largest)
        for shape, (count, over, largest) in _route_statements().items()
    }
    lines = [
        f"{scene}: {listed} sessions listed for the measured device",
        f"{scene} device state at the hub: slowest {max(hub_time.seconds) * 1000:.1f} ms,"
        f" cold {hub_time.seconds[0] * 1000:.1f} ms, {sum(value > BOUND for value in hub_time.seconds)} over 100 ms,"
        f" every request ms {[round(value * 1000, 1) for value in hub_time.seconds]}",
        f"{scene} statements of the route: {sum(count for count, _, _ in statements.values())} runs in"
        f" {1 + TRIES} requests",
    ]
    lines.extend(
        f"{scene} statement: {count} runs, {over} over 100 ms, slowest in the process {largest * 1000:.1f} ms:"
        f" {shape[:160]}"
        for shape, (count, over, largest) in sorted(statements.items(), key=lambda item: (-item[1][1], -item[1][2]))
        if count
    )
    print("\n".join(lines))
    statements_over = sum(over for _, over, _ in statements.values())
    assert (max(hub_time.seconds) <= BOUND, statements_over) == (True, 0), "\n".join(lines)
