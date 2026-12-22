"""U-HUB-monitoring-overview (timing, rule E-87, ADR-1191 sections 2 and 6, V57): `GET /v1/monitoring/overview` of an
org whose sessions carry many work VMs, every single request and every statement behind it.

The estate (`_estate`): `SESSIONS` resting main sessions of the scene's workgroup and `ENDED_SESSIONS` sessions of it
that ended an hour ago (an org's history), on `SESSIONS` tasks; `RUNNING_VMS` running and `STOPPED_VMS` stopped work
VMs of the resting sessions and `KEPT_VMS` running work VMs of as many ended sessions (each such session is kept by its
work VM, `read._VISIBLE_SESSION`), each sampled every `STEP` seconds over the 15-minute grace (`WINDOW` samples); and
`OLD_VMS` work VMs of the ended sessions that ended an hour ago with `WINDOW` samples each - outside the grace, so no
list reads them, but their raw samples lie in the table. Every sample carries the disk reads of a runner since #1865
(DISK-SERIES: both statuses and the guest's root and task volume); the overview leaves them out (`read.FLEET_COLUMNS`),
so wider rows are all they cost it.

Measured at the hub as ADR-1191 section 2 says (`HubTime`: from the request handed to the application to the last byte
handed to the transport): the first request after the estate was written and analysed (`cold`) and `TRIES` requests
one after another (`warm`). Each statement of the route is measured by the hub's own timing
(`agent_hub.http.timing.TIMINGS`, per statement shape: its runs and its largest single run), and the statement budget
of the test run fails the test on any one over 100 ms as well. Printed: per phase every request and its largest, the
largest single request over both phases (the cold one included) and every statement shape with its largest run. The
bound holds for the slowest single request and statement; no percentile and no average decides.

Develop before V57's repair read the work VMs over every raw sample of the grace (`DISTINCT ON`); the figures of both
reads are in `docs/platform/hub-call-inventory.md`, V57."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub.http import timing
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
"""With the kept ended sessions below `read.SESSIONS_MAX`, so every visible session and its work VMs are listed (the
largest answer)."""
ENDED_SESSIONS = 20_000
RUNNING_VMS = 1000
STOPPED_VMS = 1000
KEPT_VMS = 200
OLD_VMS = 5000
STEP = 15
WINDOW = 15 * 60 // STEP
"""Samples per work VM: the 15-minute grace (`read.SESSION_GRACE`) at the runner's interval."""
RUNNING_FIRST = 0x40000000
STOPPED_FIRST = 0x50000000
KEPT_FIRST = 0x58000000
OLD_FIRST = 0x60000000
TABLES = ("hub.task", "hub.session", "hub.metric_sample", "hub.metric_latest")

_WORK_SAMPLES = """
INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, session_id, cpu_ratio, mem_used_bytes,
  mem_limit_bytes, disk_used_bytes, disk_limit_bytes, net_rx_bytes, net_tx_bytes, uptime_seconds, reachable, state,
  cpus, disk_host_probe, disk_guest_probe, guest_root_total_bytes, guest_root_used_bytes, guest_root_avail_bytes,
  guest_root_inodes_free, guest_task_total_bytes, guest_task_used_bytes, guest_task_avail_bytes, guest_task_inodes_free)
SELECT 'workvm', 'wvm-' || lpad(to_hex(%(first)s + i), 8, '0'),
  %(now)s - make_interval(secs => %(ago)s + k * %(step)s + 3), %(device)s, s.a[1 + i %% cardinality(s.a)],
  1.0, 2^30, 4 * 2^30, 2^30, 50 * 2^30, k, k, 600, true, %(state)s, 1, 'ok', 'ok', 10 * 2^30, 3 * 2^30, 7 * 2^30,
  600000, 40 * 2^30, 2^30, 39 * 2^30, 2600000
FROM (SELECT array_agg(id ORDER BY id) AS a FROM (SELECT id FROM hub.session WHERE wg_id = %(wg)s
  AND id <> %(template)s AND state = %(owners)s ORDER BY id LIMIT %(spread)s) x) s,
  generate_series(0, %(count)s - 1) i, generate_series(0, %(window)s - 1) k
"""
"""`count` work VMs of the state `state` over the first `spread` sessions of the estate in the state `owners`, each
with `window` samples, the newest `ago` seconds old."""
_ENDED = "UPDATE hub.session SET ended_at = %(now)s - interval '1 hour' WHERE wg_id = %(wg)s AND state = 'stopped'"


def _estate(desk: Desk, owner: psycopg.Connection[Any]) -> None:
    """The volume of the module docstring, through the test's own owner connection (no statement of the hub)."""
    desk.online(desk.scene.device)
    task, session = desk.started()
    desk.walk(session, "vm_assigning", "prompt_delivering", "working", "idle")
    values: dict[str, Any] = {"device": desk.scene.device.id, "task": task, "session": session, "now": desk.hub.clock()}
    samples = {**values, "step": STEP, "window": WINDOW, "wg": desk.wg, "template": session}
    with owner.transaction():
        owner.execute(_copied(owner, _TASKS, "task", _TASK_VALUES), {**values, "count": SESSIONS})
        sessions = _copied(owner, _SESSIONS, "session", _SESSION_VALUES)
        owner.execute(sessions, {**values, "count": SESSIONS, "state": "idle"})
        owner.execute(sessions, {**values, "count": ENDED_SESSIONS, "state": "stopped"})
        owner.execute(_ENDED, {**values, "wg": desk.wg})
        for first, count, ago, state, owners, spread in (
            (RUNNING_FIRST, RUNNING_VMS, 0, "running", "idle", SESSIONS),
            (STOPPED_FIRST, STOPPED_VMS, 0, "stopped", "idle", SESSIONS),
            (KEPT_FIRST, KEPT_VMS, 0, "running", "stopped", KEPT_VMS),
            (OLD_FIRST, OLD_VMS, 3600, "running", "stopped", ENDED_SESSIONS),
        ):
            owner.execute(
                _WORK_SAMPLES,
                {
                    **samples,
                    "first": first,
                    "count": count,
                    "ago": ago,
                    "state": state,
                    "owners": owners,
                    "spread": spread,
                },
            )
        owner.execute(_LATEST)
    owner.execute("ANALYZE " + ", ".join(TABLES))


def _route_statements() -> dict[str, tuple[int, float]]:
    """Per statement shape of the route: how many ran so far and the largest single run, from the hub's own timing."""
    found: dict[str, tuple[int, float]] = {}
    for item in timing.TIMINGS.snapshot().statements:
        if ROUTE in item.owner:
            found[f"{item.shape.digest} {item.shape.text}"] = (item.count, item.largest)
    return found


@pytest.mark.timing
@pytest.mark.timeout(1200)
def test_the_overview_answers_every_request_within_100_ms_with_many_work_vms(
    world: World,
    fleet: Fleet,
    migrated_db: HubDatabase,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk = Desk(org_device_scene(world))
    _estate(desk, owner)
    quiet(migrated_db, *TABLES)
    browser = desk.scene.writer.browser
    stack = desk.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(desk.hub.app, "middleware_stack", hub_time)
    answer: dict[str, Any] = {}

    def timed(count: int) -> list[float]:
        start = len(hub_time.seconds)
        for _ in range(count):
            response = browser.get(ROUTE, params={"org": desk.org})
            assert response.status_code == 200, response.text
            answer.update(response.json())
        return hub_time.seconds[start:]

    phases = {"cold": timed(1), "warm": timed(TRIES)}
    statements = _route_statements()
    every = [value for found in phases.values() for value in found]
    lines = [
        f"overview {name}: {len(found)} requests, largest {max(found) * 1000:.1f} ms,"
        f" {sum(value > BOUND for value in found)} over 100 ms; every request ms"
        f" {[round(value * 1000, 1) for value in found]}"
        for name, found in phases.items()
    ]
    lines.append(f"overview largest single request, cold included: {max(every) * 1000:.1f} ms")
    lines.extend(
        f"overview statement: {count} runs, largest {largest * 1000:.1f} ms: {shape[:160]}"
        for shape, (count, largest) in sorted(statements.items(), key=lambda item: -item[1][1])
    )
    print("\n".join(lines))
    # every work VM of the grace is listed, each once; the ended ones of an hour ago are not; the visible sessions are
    # the resting ones, the template's and the ended ones a running work VM keeps
    listed = [item["workvm_id"] for item in answer["workvms"]]
    assert len(listed) == len(set(listed)) == RUNNING_VMS + STOPPED_VMS + KEPT_VMS
    assert answer["sessions_total"] == SESSIONS + 1 + KEPT_VMS
    slowest_statement = max((largest for _, largest in statements.values()), default=0.0)
    over = sum(value > BOUND for value in every)
    assert (over, slowest_statement <= BOUND) == (0, True), "\n".join(lines)
