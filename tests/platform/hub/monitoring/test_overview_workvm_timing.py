"""U-HUB-monitoring-overview (timing, rule E-87, ADR-1191 sections 2 and 6): `GET /v1/monitoring/overview` of an org
whose sessions carry many work VMs, half of them deleted with the runner's one `deleted` sample (task 01a297b9), every
single request and every statement behind it.

The estate (`_estate`): `SESSIONS` resting main sessions of the scene's workgroup (each of its own task), `LIVE_VMS`
running work VMs and `ENDED_VMS` work VMs whose newest sample is the `deleted` one, each sampled every `STEP` seconds
over the 15-minute grace (`WINDOW` samples), and `OLD_VMS` work VMs of the same sessions that ended an hour ago with
`WINDOW` samples each - outside the grace, so they are read by no list.

Measured at the hub as ADR-1191 section 2 says (`HubTime`): the first request after the estate was written and
analysed (`cold`) and `TRIES` requests one after another (`warm`). Each statement of the route is measured by the
hub's own timing (`agent_hub.http.timing.TIMINGS`), and the statement budget of the test run fails the test on any one
over 100 ms as well. The bound holds for the slowest single request and statement.

At this estate develop's read of the work VMs (every raw sample of the grace, `DISTINCT ON`) took 48.6 ms and the
request 133.1 ms warm in the median, 145.0 ms at most (21 of 21 over 100 ms, 4 CPUs, PostgreSQL 16, 2026-12-21);
the read from `hub.metric_latest` brings them to about 4 ms and 70 ms."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub.http import timing
from agent_hub.monitoring import read
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.monitoring.test_fleet_timing import _LATEST
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import (
    _SESSION_VALUES,
    _SESSIONS,
    _TASK_VALUES,
    _TASKS,
    HubTime,
    _copied,
)
from tests.platform.hub.tasks.support import Desk

BOUND = 0.1
"""ADR-1191 section 1: every request and every statement within 100 ms, each single one."""
ROUTE = "/v1/monitoring/overview"
TRIES = 20
SESSIONS = 1000
"""Below `read.SESSIONS_MAX`, so every session and its work VMs are listed (the largest answer)."""
LIVE_VMS = 1000
ENDED_VMS = 1000
OLD_VMS = 5000
STEP = 15
WINDOW = 15 * 60 // STEP
"""Samples per work VM: the 15-minute grace (`read.SESSION_GRACE`) at the runner's interval."""
LIVE_FIRST = 0x40000000
ENDED_FIRST = 0x50000000
OLD_FIRST = 0x60000000
TABLES = ("hub.task", "hub.session", "hub.metric_sample", "hub.metric_latest")

_WORK_SAMPLES = """
INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, session_id, cpu_ratio, mem_used_bytes,
  mem_limit_bytes, disk_used_bytes, disk_limit_bytes, net_rx_bytes, net_tx_bytes, uptime_seconds, reachable, state,
  cpus)
SELECT 'workvm', 'wvm-' || lpad(to_hex(%(first)s + i), 8, '0'),
  %(now)s - make_interval(secs => %(ago)s + k * %(step)s + 3), %(device)s, s.a[1 + i %% cardinality(s.a)],
  1.0, 2^30, 4 * 2^30, 2^30, 50 * 2^30, k, k, 600, true,
  CASE WHEN k = 0 THEN %(newest)s ELSE 'running' END, 1
FROM (SELECT array_agg(id ORDER BY id) AS a FROM hub.session WHERE wg_id = %(wg)s AND id <> %(template)s) s,
  generate_series(0, %(count)s - 1) i, generate_series(0, %(window)s - 1) k
"""
"""`count` work VMs over the sessions of the estate, each with `window` samples, the newest `ago` seconds old and of
the state `newest`."""


def _estate(desk: Desk, owner: psycopg.Connection[Any]) -> None:
    """The volume of the module docstring, through the test's own owner connection (no statement of the hub)."""
    desk.online(desk.scene.device)
    task, session = desk.started()
    desk.walk(session, "vm_assigning", "prompt_delivering", "working", "idle")
    now = desk.hub.clock()
    values: dict[str, Any] = {"device": desk.scene.device.id, "task": task, "session": session, "now": now}
    with owner.transaction():
        owner.execute(_copied(owner, _TASKS, "task", _TASK_VALUES), {**values, "count": SESSIONS})
        owner.execute(
            _copied(owner, _SESSIONS, "session", _SESSION_VALUES), {**values, "count": SESSIONS, "state": "idle"}
        )
        samples = {**values, "step": STEP, "window": WINDOW, "wg": desk.wg, "template": session}
        owner.execute(_WORK_SAMPLES, {**samples, "first": LIVE_FIRST, "count": LIVE_VMS, "ago": 0, "newest": "running"})
        owner.execute(
            _WORK_SAMPLES, {**samples, "first": ENDED_FIRST, "count": ENDED_VMS, "ago": 0, "newest": read.ENDED}
        )
        owner.execute(
            _WORK_SAMPLES, {**samples, "first": OLD_FIRST, "count": OLD_VMS, "ago": 3600, "newest": "running"}
        )
        owner.execute(_LATEST)
    owner.execute("ANALYZE " + ", ".join(TABLES))


def _route_statements() -> dict[str, tuple[int, float]]:
    found: dict[str, tuple[int, float]] = {}
    for item in timing.TIMINGS.snapshot().statements:
        if ROUTE in item.owner:
            found[f"{item.shape.digest} {item.shape.text}"] = (item.count, item.largest)
    return found


@pytest.mark.timing
@pytest.mark.timeout(1200)
def test_the_overview_answers_every_request_within_100_ms_with_many_ended_work_vms(
    world: World,
    fleet: Fleet,
    migrated_db: HubDatabase,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk = Desk(org_device_scene(world))
    hub = desk.hub
    _estate(desk, owner)
    quiet(migrated_db, *TABLES)
    browser = desk.scene.writer.browser
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    answers: dict[str, dict[str, Any]] = {}

    def timed(name: str, count: int) -> list[float]:
        start = len(hub_time.seconds)
        for _ in range(count):
            response = browser.get(ROUTE, params={"org": desk.org})
            assert response.status_code == 200, response.text
            answers[name] = dict(response.json())
        return hub_time.seconds[start:]

    phases = {"cold": timed("answer", 1), "warm": timed("answer", TRIES)}
    statements = _route_statements()
    lines = [
        f"overview {name}: {len(found)} requests, slowest {max(found) * 1000:.1f} ms,"
        f" median {sorted(found)[len(found) // 2] * 1000:.1f} ms, {sum(value > BOUND for value in found)} over 100 ms"
        for name, found in phases.items()
    ]
    lines.extend(
        f"overview statement: {count} runs, slowest {largest * 1000:.1f} ms: {shape[:160]}"
        for shape, (count, largest) in sorted(statements.items(), key=lambda item: -item[1][1])
    )
    print("\n".join(lines))
    # the confirmed deleted work VMs are listed no more, the running ones all
    assert len(answers["answer"]["workvms"]) == LIVE_VMS
    assert {item["state"] for item in answers["answer"]["workvms"]} == {"running"}
    slowest_statement = max((largest for _, largest in statements.values()), default=0.0)
    over = sum(value > BOUND for found in phases.values() for value in found)
    assert (over, slowest_statement <= BOUND) == (0, True), "\n".join(lines)
