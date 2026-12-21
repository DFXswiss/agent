"""U-HUB-fleet (timing, rule E-87, ADR-1191 sections 2 and 6): `GET /v1/platform/fleet`, every single request and
every statement behind it, at a fleet far larger than production's.

The estate (`_fleet`, on top of the estate of `test_runner_version_timing.py`: `DEVICES` online devices, 100,000
tasks, 500,000 ended and 20,000 resting main sessions): `AGENT_VMS` workgroup VMs with two occupying sessions each,
`POOL_VMS` reserve VMs, `WORK_VMS` running work VMs and `CI_VMS` running CI VMs - half of them recorded in
`hub.ci_vm`, half named only by a `runtime` item in `hub.reservation_counter` -, each device and VM sampled every
`STEP` seconds over the raw retention (`HISTORY` samples), `OLD_WORK_VMS` work VMs that ended within it, `OLD_CI_VMS`
CI VMs of the past in `hub.ci_vm` and `COUNTERS` other rows of `hub.reservation_counter`.

Measured at the hub as ADR-1191 section 2 says (`HubTime`: from the request handed to the application to the last
byte handed to the transport): the first request after the estate was written and analysed (`cold`), `TRIES`
requests one after another (`warm`) and `PARALLEL` clients at once, `ROUNDS` requests each (`concurrent`). Each
statement of the route is measured by the hub's own timing (`agent_hub.http.timing.TIMINGS`, per statement shape and
owner); the statement budget of the test run (`tests/platform/hub/statement_budget.py`) fails the test on any one over
100 ms as well. Printed: per phase the slowest request and the number over the bound, per statement shape its count
and slowest run, and the statements of one request. The bound holds for the slowest single request and statement."""

from __future__ import annotations

import threading
import time
from typing import Any

import psycopg
import pytest

from agent_hub.device.features import CENTRAL_HOST
from agent_hub.http import timing
from agent_hub.scheduler.load import OCCUPYING
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.placement.test_placement import grant_operator
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import _DEVICES, DEVICES, SEEDED, HubTime, _estate
from tests.platform.hub.tasks.support import Desk

BOUND = 0.1
"""ADR-1191 section 1: every request and every statement within 100 ms, each single one."""
ROUTE = "/v1/platform/fleet"
TRIES = 20
PARALLEL = 8
ROUNDS = 5
AGENT_VMS = 600
POOL_VMS = 150
WORK_VMS = 1200
CI_VMS = 300
OLD_WORK_VMS = 6000
OLD_CI_VMS = 50_000
COUNTERS = 500_000
STEP = 15
"""Seconds between two samples of one entity, as the runner sends them."""
HISTORY = 7 * 3600 // STEP
"""Samples per device and VM over the raw retention (`agent_hub.monitoring.rollup.RAW_RETENTION`, 7 h)."""
WORK_HISTORY = 3600 // STEP
"""Samples per running or ended work VM: an hour of life each."""

_AGENT_VMS = """
INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib, created_at, state_at)
SELECT 'vm-' || lpad(to_hex(i), 8, '0'), d.a[1 + i %% cardinality(d.a)],
  CASE WHEN i <= %(agent)s THEN %(wg)s::uuid END, 'running', 'golden-1', 4, 8192, 20, %(now)s, %(now)s
FROM (SELECT array_agg(id ORDER BY id) AS a FROM hub.device) d, generate_series(1, %(agent)s + %(pool)s) i
"""
_OCCUPY = """
UPDATE hub.session s SET vm_id = 'vm-' || lpad(to_hex(1 + (n.r - 1) / 2), 8, '0')
FROM (SELECT id, row_number() OVER (ORDER BY id) AS r FROM hub.session WHERE state = 'idle') n
WHERE s.id = n.id AND n.r <= 2 * %(agent)s
"""
_VM_SAMPLES = """
INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, cpu_ratio, mem_used_bytes, mem_limit_bytes,
  disk_used_bytes, disk_limit_bytes, net_rx_bytes, net_tx_bytes, uptime_seconds, reachable, state, cpus)
SELECT 'vm', v.id, %(now)s - make_interval(secs => k * %(step)s + 1), v.device_id, 0.5, 4 * 2^30, 8 * 2^30, 2^30,
  20 * 2^30, k, k, 3600, true, 'running', 4
FROM hub.vm v, generate_series(0, %(history)s - 1) k
"""
_DEVICE_SAMPLES = """
INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, cpu_ratio, mem_used_bytes, mem_limit_bytes,
  disk_used_bytes, disk_limit_bytes, net_rx_bytes, net_tx_bytes, uptime_seconds, reachable, state, free_vm_slots,
  free_mem_bytes)
SELECT 'device', d.id::text, %(now)s - make_interval(secs => k * %(step)s + 2), d.id, 4.0, 32 * 2^30, 64 * 2^30,
  2^38, 2^40, k, k, 86400, true, 'running', 2, 16 * 2^30
FROM hub.device d, generate_series(0, %(history)s - 1) k
"""
_WORK_SAMPLES = """
INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, session_id, cpu_ratio, mem_used_bytes,
  mem_limit_bytes, disk_used_bytes, disk_limit_bytes, net_rx_bytes, net_tx_bytes, uptime_seconds, reachable, state,
  cpus)
SELECT 'workvm', 'wvm-' || lpad(to_hex(%(first)s + i), 8, '0'),
  %(now)s - make_interval(secs => %(ended)s + k * %(step)s + 3), d.a[1 + i %% cardinality(d.a)],
  s.a[1 + i %% cardinality(s.a)], 1.0, 2^30, 4 * 2^30, 2^30, 50 * 2^30, k, k, 600, true, 'running', 2
FROM (SELECT array_agg(id ORDER BY id) AS a FROM hub.device) d,
  (SELECT array_agg(id ORDER BY id) AS a FROM (SELECT id FROM hub.session WHERE state = 'stopped' LIMIT 20000) x) s,
  generate_series(0, %(count)s - 1) i, generate_series(0, %(history)s - 1) k
"""
_CI_RECORDED = """
INSERT INTO hub.ci_vm (vm_id, session_id, recorded_at)
SELECT DISTINCT entity_id, session_id, %(now)s FROM hub.metric_sample
WHERE entity_kind = 'workvm' AND entity_id >= %(low)s AND entity_id < %(high)s
"""
_CI_COUNTED = """
INSERT INTO hub.reservation_counter (session_id, vm_id, vm_kind, resource, price_id, quantity)
SELECT DISTINCT session_id, entity_id, 'ci', 'held', 0, 5000 FROM hub.metric_sample
WHERE entity_kind = 'workvm' AND entity_id >= %(low)s AND entity_id < %(high)s
"""
_OLD_CI = """
INSERT INTO hub.ci_vm (vm_id, session_id, recorded_at)
SELECT 'wvm-' || lpad(to_hex(4026531840 + i), 8, '0'), s.a[1 + i %% cardinality(s.a)], %(now)s - interval '30 days'
FROM (SELECT array_agg(id ORDER BY id) AS a FROM (SELECT id FROM hub.session WHERE state = 'stopped' LIMIT 20000) x) s,
  generate_series(1, %(count)s) i
"""
_COUNTERS = """
INSERT INTO hub.reservation_counter (session_id, vm_id, vm_kind, resource, price_id, quantity)
SELECT s.a[1 + i %% cardinality(s.a)], 'wvm-' || lpad(to_hex(3758096384 + i), 8, '0'),
  (ARRAY['session', 'work', 'ci'])[1 + i %% 3], 'held', 0, 1000
FROM (SELECT array_agg(id ORDER BY id) AS a FROM (SELECT id FROM hub.session WHERE state = 'stopped' LIMIT 50000) x) s,
  generate_series(1, %(count)s) i
"""
_LATEST = """
INSERT INTO hub.metric_latest (entity_kind, entity_id, ts, device_id, session_id, state)
SELECT DISTINCT ON (entity_kind, entity_id) entity_kind, entity_id, ts, device_id, session_id, state
FROM hub.metric_sample ORDER BY entity_kind, entity_id, ts DESC
ON CONFLICT (entity_kind, entity_id) DO UPDATE SET ts = EXCLUDED.ts, device_id = EXCLUDED.device_id,
  session_id = EXCLUDED.session_id, state = EXCLUDED.state WHERE hub.metric_latest.ts < EXCLUDED.ts
"""
"""The newest sample of every entity of the estate, as the outbox handler keeps it (`handlers_metrics.LATEST`)."""
_ASSIGNMENTS = """
INSERT INTO hub.workvm_assignment (vm_id, session_id, device_id, ts, role, image, executing, check_id, check_name,
  head_sha)
SELECT l.entity_id, l.session_id, l.device_id, l.ts, CASE WHEN c THEN 'ci' ELSE 'task' END, 'work-2026.12.20', true,
  CASE WHEN c THEN 'ck-' || lpad(right(l.entity_id, 8), 12, '0') END, CASE WHEN c THEN 'light' END,
  CASE WHEN c THEN lpad(right(l.entity_id, 8), 40, '0') END
FROM hub.metric_latest l, LATERAL (SELECT l.entity_id >= %(ci_low)s AND l.entity_id < %(ci_high)s AS c) k
WHERE l.entity_kind = 'workvm'
"""
"""The assignment of every work and CI VM of the estate, the ended ones too (rows that stay, E-66), as the outbox
handler keeps it (`handlers_metrics.ASSIGNMENT`); each CI VM carries a check of its own head."""
_REPO = """
INSERT INTO hub.core_repo (id, org_id, full_name, github_id, listed_at, reader, reconcile_seconds)
SELECT gen_random_uuid(), w.org_id, 'dfxswiss/repo-' || i, 1000 + i, %(now)s, 'ok', 60
FROM hub.wg w, generate_series(1, 3) i WHERE w.id = %(wg)s
"""
_PULLS = """
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
  updated_at, class, counted, merge_ready, release, read_at, written_by)
SELECT gen_random_uuid(), r.org_id, r.id, i, 'A change', 'someone', true, CASE WHEN i %% 4 = 0 THEN 'merged' ELSE 'open'
  END, 'develop', 'feature/x', lpad(to_hex(CASE WHEN i <= %(ci)s THEN %(ci_first)s + i - 1 ELSE i END), 40, '0'),
  %(now)s, %(now)s, 'conflict', true, false, false, %(now)s, 'reconcile'
FROM (SELECT id, org_id, row_number() OVER (ORDER BY id) AS n FROM hub.core_repo) r, generate_series(1, %(count)s) i
WHERE i %% 3 = r.n - 1
"""
"""Open and merged pull requests of three core repositories of the estate's organization, the heads of the CI VMs among
them (`hub.core_pull`, index `core_pull_head_sha`)."""
_QUEUES = """
INSERT INTO hub.device_vm_queue (device_id, ts, counts, entries)
SELECT d.id, %(now)s - interval '5 seconds', '{"session": 1, "work": 50, "ci": 49}'::jsonb,
  (SELECT jsonb_agg(jsonb_build_object('kind', CASE WHEN k %% 2 = 0 THEN 'work' ELSE 'ci' END, 'task_id', null,
    'memory_mib', 4096, 'cpus', 2,
    'since', to_char(%(now)s - make_interval(secs => k), 'YYYY-MM-DD"T"HH24:MI:SS.000"Z"'),
    'reason', (ARRAY['cpu', 'memory', 'disk', 'turn'])[1 + k %% 4], 'hold', false))
   FROM generate_series(1, 100) k)
FROM hub.device d
"""
"""A full queue (100 entries, the bound of VM-QUEUE) on every device."""
PULLS = 20_000
WORK_FIRST = 0x10000000
CI_FIRST = 0x20000000
OLD_FIRST = 0x30000000
FLEET_TABLES = (
    "hub.vm",
    "hub.session",
    "hub.metric_sample",
    "hub.metric_latest",
    "hub.ci_vm",
    "hub.reservation_counter",
    "hub.workvm_assignment",
    "hub.core_repo",
    "hub.core_pull",
    "hub.device_vm_queue",
    "hub.central_certificate",
)


def _central_hosts(owner: psycopg.Connection[Any], device: str, now: Any) -> list[str]:
    """Two more devices like the scene's, which the answer must not list (`agent_hub.platform.fleet`, "Runner devices
    only"): one whose runner announced `host.central_executor`, one a central certificate names; their IDs. Added after
    the VMs, so the estate's figures stay those of `_complete`."""
    with owner.transaction():
        owner.execute(_DEVICES, {"device": device, "count": 2})
        rows = owner.execute("SELECT id FROM hub.device ORDER BY id DESC LIMIT 2").fetchall()
        first, second = (str(row[0]) for row in rows)
        owner.execute(
            "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", (CENTRAL_HOST, first)
        )
        owner.execute(
            "INSERT INTO hub.central_certificate (device_id, seq, sig, created_at) VALUES (%s, 0, %s, %s)",
            (second, bytes(64), now),
        )
    owner.execute("ANALYZE hub.device, hub.central_certificate")
    return [first, second]


def _wvm(number: int) -> str:
    return f"wvm-{number:08x}"


def _fleet(owner: psycopg.Connection[Any], wg: str, now: Any) -> None:
    """The VMs, samples and CI records of the module docstring, through the test's own owner connection (no statement
    of the hub)."""
    values: dict[str, Any] = {"now": now, "step": STEP, "wg": wg, "agent": AGENT_VMS, "pool": POOL_VMS}
    with owner.transaction():
        owner.execute(_AGENT_VMS, values)
        owner.execute(_OCCUPY, values)
        owner.execute(_VM_SAMPLES, {**values, "history": HISTORY})
        owner.execute(_DEVICE_SAMPLES, {**values, "history": HISTORY})
        live = {"history": WORK_HISTORY, "ended": 0}
        owner.execute(_WORK_SAMPLES, {**values, **live, "first": WORK_FIRST, "count": WORK_VMS})
        owner.execute(_WORK_SAMPLES, {**values, **live, "first": CI_FIRST, "count": CI_VMS})
        # ended within the raw retention: the newest sample at least an hour old, so they are no longer listed
        old = {"history": WORK_HISTORY, "ended": 3600, "first": OLD_FIRST, "count": OLD_WORK_VMS}
        owner.execute(_WORK_SAMPLES, {**values, **old})
        half = CI_FIRST + CI_VMS // 2
        owner.execute(_CI_RECORDED, {**values, "low": _wvm(CI_FIRST), "high": _wvm(half)})
        owner.execute(_CI_COUNTED, {**values, "low": _wvm(half), "high": _wvm(CI_FIRST + CI_VMS)})
        owner.execute(_OLD_CI, {**values, "count": OLD_CI_VMS})
        owner.execute(_COUNTERS, {**values, "count": COUNTERS})
        owner.execute(_LATEST)
        # FLEET-ASSIGNMENT: what every work and CI VM carries, the pull requests of the CI heads among many, the queues
        owner.execute(_ASSIGNMENTS, {"ci_low": _wvm(CI_FIRST), "ci_high": _wvm(CI_FIRST + CI_VMS)})
        owner.execute(_REPO, values)
        owner.execute(_PULLS, {**values, "ci": CI_VMS, "ci_first": CI_FIRST, "count": PULLS})
        owner.execute(_QUEUES, values)
    owner.execute("ANALYZE " + ", ".join(FLEET_TABLES))


def _route_statements() -> dict[str, tuple[int, float]]:
    """Per statement shape of the route: how many ran so far and the slowest, from the hub's own timing."""
    found: dict[str, tuple[int, float]] = {}
    for item in timing.TIMINGS.snapshot().statements:
        if ROUTE in item.owner:
            found[f"{item.shape.digest} {item.shape.text}"] = (item.count, item.largest)
    return found


def _get(browser: Any) -> dict[str, Any]:
    response = browser.get(ROUTE)
    assert response.status_code == 200, response.text
    return dict(response.json())


@pytest.mark.timing
@pytest.mark.timeout(1800)
def test_the_fleet_answers_every_request_within_100_ms_at_a_large_fleet(
    world: World,
    fleet: Fleet,
    migrated_db: HubDatabase,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk = Desk(org_device_scene(world))
    scene, hub = desk.scene, desk.hub
    _estate(desk, owner)
    grant_operator(desk, fleet, scene.writer)
    _fleet(owner, desk.wg, hub.clock())
    hidden = _central_hosts(owner, scene.device.id, hub.clock())
    quiet(migrated_db, *dict.fromkeys((*SEEDED, *FLEET_TABLES)))
    browser = scene.writer.browser
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    before = _route_statements()

    def timed(count: int) -> list[float]:
        start = len(hub_time.seconds)
        for _ in range(count):
            _get(browser)
        return hub_time.seconds[start:]

    cold = timed(1)
    after_one = _route_statements()
    per_request = sum(count for count, _ in after_one.values()) - sum(count for count, _ in before.values())
    warm = timed(TRIES)
    start = len(hub_time.seconds)
    failures: list[BaseException] = []

    def client() -> None:
        try:
            for _ in range(ROUNDS):
                _get(browser)
        except BaseException as exc:  # reported below
            failures.append(exc)

    threads = [threading.Thread(target=client, name=f"fleet-client-{n}") for n in range(PARALLEL)]
    began = time.perf_counter()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(120)
    wall = time.perf_counter() - began
    assert not failures, failures
    concurrent = hub_time.seconds[start:]
    assert len(concurrent) == PARALLEL * ROUNDS
    answer = _get(browser)
    statements = _route_statements()
    phases = {"cold": cold, "warm": warm, "concurrent": concurrent}
    lines = _figures(phases, statements, wall, per_request)
    print("\n".join(lines))
    _complete(answer)
    assert set(hidden).isdisjoint(device["device_id"] for device in answer["devices"])
    slowest_statement = max((largest for _, largest in statements.values()), default=0.0)
    over = sum(value > BOUND for found in phases.values() for value in found)
    assert (over, slowest_statement <= BOUND) == (0, True), "\n".join(lines)


def _figures(
    phases: dict[str, list[float]], statements: dict[str, tuple[int, float]], wall: float, per_request: int
) -> list[str]:
    """The printed figures (module docstring): per phase every request, then per statement shape its slowest run."""
    lines = [
        f"fleet {name}: {len(found)} requests, slowest {max(found) * 1000:.1f} ms,"
        f" {sum(value > BOUND for value in found)} over 100 ms; every request ms"
        f" {[round(value * 1000, 1) for value in found]}"
        for name, found in phases.items()
    ]
    lines.append(f"fleet concurrent wall time {wall * 1000:.0f} ms for {PARALLEL} x {ROUNDS} requests")
    lines.append(f"fleet statements per request: {per_request}")
    lines.extend(
        f"fleet statement: {count} runs, slowest {largest * 1000:.1f} ms: {shape[:160]}"
        for shape, (count, largest) in sorted(statements.items(), key=lambda item: -item[1][1])
    )
    return lines


def _complete(answer: dict[str, Any]) -> None:
    """The estate is what the answer shows: every VM once, the CI VMs as CI, the groups adding up."""
    summary = answer["summary"]
    groups = summary["groups"]
    assert len(answer["devices"]) == summary["devices"] > DEVICES
    assert (groups["agent"], groups["pool"], groups["work"], groups["ci"]) == (AGENT_VMS, POOL_VMS, WORK_VMS, CI_VMS)
    assert summary["vms"] == sum(groups.values()) == len(answer["vms"])
    assert len({vm["vm_id"] for vm in answer["vms"]}) == len(answer["vms"])
    assert "idle" in OCCUPYING  # the resting sessions of the estate occupy their agent VMs
    # ADR-1836: the active CI VMs count apart from the agent and ordinary work VMs (`active_test_vms`)
    assert (summary["active_vms"], summary["active_test_vms"]["ci"]) == (AGENT_VMS + WORK_VMS, CI_VMS)
    assert summary["active_sessions"] == 2 * AGENT_VMS
    # FLEET-ASSIGNMENT: every listed work and CI VM names what it carries; the CI checks their open pull requests
    # (three in four of the heads are open: the merged ones stay unnamed); every device its full queue
    carried = [vm["assignment"] for vm in answer["vms"] if vm["kind"] in ("work", "ci")]
    assert len(carried) == WORK_VMS + CI_VMS
    assert all(given["activity"] == "executing" for given in carried)
    assert sum(given["ci"] is not None for given in carried) == CI_VMS
    # the reader is a member of the estate's org: it gets the head of each check, the open pull requests named
    assert len(answer["ci_pulls"]) == CI_VMS
    assert 0 < sum(pull["repo"] is not None for pull in answer["ci_pulls"]) < CI_VMS
    assert answer["work_state"]["vms"]["ci"]["executing"] == CI_VMS
    assert answer["work_state"]["vms"]["work"]["executing"] == WORK_VMS
    assert answer["work_state"]["waiting_for_vm"]["work"] == 50 * len(answer["devices"])
