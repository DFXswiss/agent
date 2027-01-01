"""U-HUB-monitoring-overview (timing, rule E-87, ADR-1191 sections 2 and 6, V57): `GET /v1/monitoring/overview` of an
org whose sessions carry many work VMs, every single request and every statement behind it.

The estate (`_estate`) of each of two scenes: `resting` resting main sessions of the scene's workgroup on as many
tasks and `ENDED_SESSIONS` sessions of it that ended an hour ago (an org's history); every copied session has
`TRANSITIONS` (four) transitions, the newest at its own time within an hour, so the list's order is each session's
newest transition and not the copies' common creation time. `RUNNING_VMS` running and `STOPPED_VMS` stopped work VMs
of the resting sessions and `KEPT_VMS` running work VMs of as many ended sessions (each such session is kept by its
work VM, `read._VISIBLE_SESSION`), each sampled every `STEP` seconds over the 15-minute grace (`WINDOW` samples); and
`OLD_VMS` work VMs of the ended sessions that ended an hour ago with `WINDOW` samples each - outside the grace, so no
list reads them, but their raw samples lie in the table. Every sample carries the disk reads of a runner since #1865
(DISK-SERIES: both statuses and the guest's root and task volume); the overview leaves them out (`read.FLEET_COLUMNS`),
so wider rows are all they cost it.

The scenes: `listed` with `SESSIONS` resting sessions (1,201 visible sessions, below `read.SESSIONS_MAX`, so every
visible session and its work VMs are listed: the largest answer) and `capped` with `CAPPED_SESSIONS` resting sessions
(20,001 visible sessions, ten times the cap, so the counts stand for sessions the list leaves out). In both the list,
`sessions_total` and `summary.unassigned` must equal what the definition derives (`_TRUTH`, read by the owner).

Measured at the hub as ADR-1191 section 2 says (`HubTime`: from the request handed to the application to the last byte
handed to the transport): the first request after the estate was written and analysed (`cold`) and `TRIES` requests
one after another (`warm`). Each statement of the route is measured by the hub's own timing
(`agent_hub.http.timing.TIMINGS`, per statement shape), and the statement budget of the test run fails the test on any
one over the maximum as well. Printed: per phase every request, its largest and its median; the largest single request
over both phases (the cold one included); the statements per request; and every statement shape of this test with its
runs, its largest and its median run. The bound holds for the slowest single request and statement; no percentile and no
average decides.

Develop before V57's repair read the work VMs over every raw sample of the grace (`DISTINCT ON`); the figures of both
reads are in `docs/platform/hub-call-inventory.md`, V57."""

from __future__ import annotations

import statistics
from typing import Any

import psycopg
import pytest

from agent_hub.http import maximum, timing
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

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every request and every statement within the maximum, each single one."""
ROUTE = "/v1/monitoring/overview"
TRIES = 20
SESSIONS = 1000
"""The resting sessions of the first scene: with the kept ended sessions below `read.SESSIONS_MAX`, so every visible
session and its work VMs are listed (the largest answer)."""
CAPPED_SESSIONS = 19_800
"""The resting sessions of the second scene: with the template and the kept ended sessions 20,001 visible sessions, ten
times `read.SESSIONS_MAX`, so the cap cuts the list and the counts stand for sessions the list leaves out (V57 as
measured by #2093: the visible sessions' order and counts over every one of them took up to 83 ms of 125 ms)."""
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
TABLES = ("hub.task", "hub.session", "hub.session_transition", "hub.metric_sample", "hub.metric_latest")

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
_TRANSITIONS = """
INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at, reported_by)
SELECT s.id, k, s.state, NULL, t, t, NULL FROM hub.session s, generate_series(1, %(transitions)s) k,
  LATERAL (SELECT %(now)s - interval '2 hours' + make_interval(secs => (hashtext(s.id::text) & 4095) + k) AS t) w
WHERE s.wg_id = %(wg)s AND s.id <> %(template)s
"""
"""`transitions` transitions of every copied session, the newest of each at its own time within an hour (as live
sessions: each session's order is its newest transition, so the order of the list is not the copies' common creation
time)."""
TRANSITIONS = 4


def _estate(desk: Desk, owner: psycopg.Connection[Any], resting: int) -> None:
    """The volume of the module docstring with `resting` resting sessions, through the test's own owner connection (no
    statement of the hub)."""
    desk.online(desk.scene.device)
    task, session = desk.started()
    desk.walk(session, "vm_assigning", "prompt_delivering", "working", "idle")
    values: dict[str, Any] = {"device": desk.scene.device.id, "task": task, "session": session, "now": desk.hub.clock()}
    samples = {**values, "step": STEP, "window": WINDOW, "wg": desk.wg, "template": session}
    with owner.transaction():
        owner.execute(_copied(owner, _TASKS, "task", _TASK_VALUES), {**values, "count": resting})
        sessions = _copied(owner, _SESSIONS, "session", _SESSION_VALUES)
        owner.execute(sessions, {**values, "count": resting, "state": "idle"})
        owner.execute(sessions, {**values, "count": ENDED_SESSIONS, "state": "stopped"})
        owner.execute(_ENDED, {**values, "wg": desk.wg})
        owner.execute(_TRANSITIONS, {**values, "wg": desk.wg, "template": session, "transitions": TRANSITIONS})
        for first, count, ago, state, owners, spread in (
            (RUNNING_FIRST, RUNNING_VMS, 0, "running", "idle", resting),
            (STOPPED_FIRST, STOPPED_VMS, 0, "stopped", "idle", resting),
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


_TRUTH = (
    "SELECT s.id::text, count(*) OVER (), count(*) FILTER (WHERE NOT EXISTS (SELECT 1 FROM hub.vm v"
    " WHERE v.id = s.vm_id AND v.wg_id = %(wg)s AND v.state <> 'deleted')) OVER () FROM hub.session s"
    " WHERE s.wg_id = %(wg)s"
    " AND (s.ended_at IS NULL OR s.ended_at > %(grace)s OR s.id IN (SELECT session_id FROM hub.metric_latest"
    " WHERE entity_kind = 'workvm' AND ts > %(grace)s AND state IN ('starting', 'running')))"
    " ORDER BY COALESCE((SELECT t.received_at FROM hub.session_transition t WHERE t.session_id = s.id"
    " ORDER BY t.seq DESC LIMIT 1), s.created_at) DESC, s.id DESC LIMIT %(limit)s"
)
"""The visible sessions as their definition derives them (the newest transition's time, else the creation; every
visible session counted), read by the test's owner connection: the list and counts the answer must carry."""


def _truth(desk: Desk, owner: psycopg.Connection[Any]) -> tuple[list[str], int, int]:
    """The listed session IDs, `sessions_total` and `sessions_unassigned` the overview must answer (`_TRUTH`)."""
    rows = owner.execute(
        _TRUTH, {"wg": desk.wg, "grace": desk.hub.clock() - read.SESSION_GRACE, "limit": read.SESSIONS_MAX}
    ).fetchall()
    return [str(row[0]) for row in rows], int(rows[0][1]), int(rows[0][2])


def _route_statements() -> dict[str, tuple[int, float]]:
    """Per statement shape of the route: how many ran so far and the largest single run, from the hub's own timing."""
    found: dict[str, tuple[int, float]] = {}
    for item in timing.TIMINGS.snapshot().statements:
        if ROUTE in item.owner:
            found[f"{item.shape.digest} {item.shape.text}"] = (item.count, item.largest)
    return found


@pytest.mark.timing
@pytest.mark.timeout(1200)
@pytest.mark.parametrize("resting", [SESSIONS, CAPPED_SESSIONS], ids=["listed", "capped"])
def test_the_overview_answers_every_request_within_the_maximum_with_many_work_vms(
    world: World,
    fleet: Fleet,
    migrated_db: HubDatabase,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    *,
    resting: int,
) -> None:
    desk = Desk(org_device_scene(world))
    _estate(desk, owner, resting)
    quiet(migrated_db, *TABLES)
    listed_truth, total_truth, unassigned_truth = _truth(desk, owner)
    browser = desk.scene.writer.browser
    stack = desk.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(desk.hub.app, "middleware_stack", hub_time)
    runs: dict[str, list[float]] = {}
    record = timing.TIMINGS.statement

    def statement(owner_name: str, shape: timing.Shape, seconds: float, *limit: float) -> None:
        # every single run of each statement shape of the route, for its median next to its largest run
        record(owner_name, shape, seconds, *limit)
        if ROUTE in owner_name:
            runs.setdefault(f"{shape.digest} {shape.text}", []).append(seconds)

    monkeypatch.setattr(timing.TIMINGS, "statement", statement)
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
        f" median {statistics.median(found) * 1000:.1f} ms, {sum(value > BOUND for value in found)} over the maximum;"
        f" every request ms {[round(value * 1000, 1) for value in found]}"
        for name, found in phases.items()
    ]
    lines.append(f"overview largest single request, cold included: {max(every) * 1000:.1f} ms")
    lines.append(f"overview statements per request: {sum(len(found) for found in runs.values()) / len(every):.1f}")
    # the figures of this test's own runs (`statements` holds the runs of the whole test session)
    lines.extend(
        f"overview statement: {len(found)} runs, largest {max(found) * 1000:.1f} ms,"
        f" median {statistics.median(found) * 1000:.1f} ms: {shape[:160]}"
        for shape, found in sorted(runs.items(), key=lambda item: -max(item[1]))
    )
    print("\n".join(lines))
    # the visible sessions are the resting ones, the template's and the ended ones a running work VM keeps; the list
    # and both counts are those the definition derives (`_TRUTH`), the most recently active first
    assert answer["sessions_total"] == total_truth == resting + 1 + KEPT_VMS
    devices = {item["device_id"] for item in answer["devices"]}
    unlisted_vms = sum(1 for item in answer["vms"] if item["device_id"] not in devices)
    assert answer["summary"]["unassigned"] == unlisted_vms + unassigned_truth
    assert [item["session_id"] for item in answer["sessions"]] == listed_truth
    listed = [item["workvm_id"] for item in answer["workvms"]]
    assert len(listed) == len(set(listed))
    if resting == SESSIONS:
        # every work VM of the grace is listed, each once; the ended ones of an hour ago are not
        assert len(listed) == RUNNING_VMS + STOPPED_VMS + KEPT_VMS
    else:
        assert len(answer["sessions"]) == read.SESSIONS_MAX
    slowest_statement = max((largest for _, largest in statements.values()), default=0.0)
    over = sum(value > BOUND for value in every)
    assert (over, slowest_statement <= BOUND) == (0, True), "\n".join(lines)
