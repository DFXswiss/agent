"""U-HUB-fleet (rule E-87, ADR-1191 sections 2 and 6): `GET /v1/platform/fleet`, every single request and every
statement behind it, at a fleet far larger than production's (marked `timing`, ADR-3753), and in every test run, on the
small scene of `test_fleet.py`, that each read runs the same statements, several clients at once get the whole answer
and the read after a new sample shows it (`test_every_read_runs_the_same_statements_and_shows_the_newest_samples`).

The estate (`_fleet`, on top of the estate of `test_runner_version_timing.py`: `DEVICES` online devices, 100,000
tasks, 500,000 ended and 20,000 resting main sessions): `AGENT_VMS` workgroup VMs with two occupying sessions each,
`POOL_VMS` reserve VMs, `WORK_VMS` running work VMs and `CI_VMS` running CI VMs - half of them recorded in
`hub.ci_vm`, half named only by a `runtime` item in `hub.reservation_counter` -, each device and VM sampled every
`STEP` seconds over the raw retention (`HISTORY` samples), `OLD_WORK_VMS` work VMs that ended within it, `OLD_CI_VMS`
CI VMs of the past in `hub.ci_vm` and `COUNTERS` other rows of `hub.reservation_counter`.

The hub builds the answer outside the request and stores it (`agent_hub.platform.fleet_store`); the estate is written
and analysed before the first build, which the first read asks for. Measured at the hub as ADR-1191 section 2 says
(`HubTime`: from the request handed to the application to the last byte handed to the transport): that first read,
`503 unavailable` with `Retry-After: 1` (`unavailable`), the first request after the build (`cold`), `TRIES` requests
one after another (`warm`), the parts the first page and the page of one device ask (`pages`), `PARALLEL` clients at
once, each in a process of its own over a socket as browsers are (`fleet_clients`), `ROUNDS` requests each
(`concurrent`), and the same clients again while the devices' metrics items arrive at `LOAD_FACTOR` times the runners'
rate (`mutation`, `Mutation`); in every phase the reads keep the answer current as the served hub does
(`fleet_store.KEEP_SECONDS`), so the builder builds every `fleet_store.REFRESH_SECONDS` and for each read beside them.
The read after a mutation phase, once a build that began after its last item is stored, shows the newest sample of
every device and VM written, with the statements of a warm request. Each statement of the route and of the builds is
measured by the hub's own timing (`agent_hub.http.timing.TIMINGS`, per statement shape and owner); the statement
budget of the test run (`tests/platform/hub/statement_budget.py`) fails the test on any one over 100 ms as well.
Printed: per phase the slowest request and the number over the bound, per statement shape of the route and of the
builds its count and slowest run, and the statements of one request. The bound holds for the slowest single request
and statement."""

from __future__ import annotations

import inspect
import multiprocessing
import os
import queue
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest
import uvicorn
from cryptography.hazmat.primitives import serialization

from agent_core.signing import format_time as signing_time
from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import CENTRAL_HOST
from agent_hub.http import timing
from agent_hub.platform import fleet_pages, fleet_store
from agent_hub.scheduler.load import OCCUPYING
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.fleet_beat import built
from tests.platform.hub.monitoring import fleet_clients, test_fleet
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.orgs.support import World
from tests.platform.hub.placement.test_placement import grant_operator
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import _DEVICES, DEVICES, SEEDED, HubTime, _estate
from tests.platform.hub.tasks.support import Desk

BOUND = 0.1
"""ADR-1191 section 1: every request and every statement within 100 ms, each single one."""
SERVED_KEEP = fleet_store.KEEP_SECONDS
"""The span in which the served hub keeps the answer current after a read, read when this module is imported (a test
hub keeps none, the fixture `fleet_read_once`): the phases read with it."""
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
  disk_used_bytes, disk_limit_bytes, net_rx_bytes, net_tx_bytes, uptime_seconds, reachable, state, free_mem_bytes)
SELECT 'device', d.id::text, %(now)s - make_interval(secs => k * %(step)s + 2), d.id, 4.0, 32 * 2^30, 64 * 2^30,
  2^38, 2^40, k, k, 86400, true, 'running', 16 * 2^30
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
LOAD_FACTOR = 4
"""The mutation phase replays the runners' metrics at this multiple of their real rate: each device's runner sends one
`metrics` item every `STEP` seconds with the samples of the device and of every VM on it, which the outbox handler
stores in one transaction; here the items of the estate's devices arrive one after another, round-robin, every
`STEP / devices / LOAD_FACTOR` seconds (80 items and about 680 samples a second at 302 devices)."""
_MUTATE = """
INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, session_id, cpu_ratio, mem_used_bytes,
  mem_limit_bytes, disk_used_bytes, disk_limit_bytes, net_rx_bytes, net_tx_bytes, uptime_seconds, reachable, state,
  cpus)
SELECT l.entity_kind, l.entity_id, %(ts)s, l.device_id, l.session_id, 0.75, 3 * 2^30, 8 * 2^30, 2^30, 20 * 2^30,
  %(counter)s, %(counter)s, 3600, true, l.state, CASE WHEN l.entity_kind = 'device' THEN NULL ELSE 2 END
FROM hub.metric_latest l
WHERE l.device_id = %(device)s AND l.entity_kind IN ('device', 'vm', 'workvm') AND l.ts > %(window)s
"""
_MUTATE_LATEST = """
UPDATE hub.metric_latest SET ts = %(ts)s
WHERE device_id = %(device)s AND entity_kind IN ('device', 'vm', 'workvm') AND ts > %(window)s AND ts < %(ts)s
"""
"""The newest sample of each entity of the item, as the outbox handler keeps it in the samples' transaction
(`handlers_metrics.LATEST`)."""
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


BUILDER = "fleet_answer"
"""The owner of the builder's statements (`agent_hub.platform.fleet_store.Builds`, task `fleet_answer`)."""


def _route_statements(owner: str = ROUTE) -> dict[str, tuple[int, float]]:
    """Per statement shape of the route (or of the builds of its stored answer, `BUILDER`): how many ran so far and the
    slowest, from the hub's own timing."""
    found: dict[str, tuple[int, float]] = {}
    for item in timing.TIMINGS.snapshot().statements:
        if owner in item.owner:
            found[f"{item.shape.digest} {item.shape.text}"] = (item.count, item.largest)
    return found


def _statement_count() -> int:
    """The statements the route ran so far (the hub's own timing)."""
    return sum(count for count, _ in _route_statements().values())


def _get(browser: Any) -> dict[str, Any]:
    response = browser.get(ROUTE)
    assert response.status_code == 200, response.text
    return dict(response.json())


class Mutation:
    """The mutation load (`LOAD_FACTOR`): while it is entered, a writer of its own stores the devices' metrics items
    one after another, each a new newest sample of the device and of every VM on it sampled within the window, in one
    transaction, as the outbox handler stores them."""

    def __init__(self, owner: psycopg.Connection[Any], url: str, now: datetime) -> None:
        self.url, self.now = url, now
        self.items = 0
        """The items written so far, so each sample is newer than the one before."""
        self.window = now - timedelta(minutes=15)
        self.entities: dict[str, list[tuple[str, str]]] = {}
        for device, kind, entity in owner.execute(
            "SELECT device_id::text, entity_kind, entity_id FROM hub.metric_latest"
            " WHERE entity_kind IN ('device', 'vm', 'workvm') AND ts > %s ORDER BY device_id, entity_kind, entity_id",
            (self.window,),
        ).fetchall():
            self.entities.setdefault(str(device), []).append((str(kind), str(entity)))
        self.pause = STEP / len(self.entities) / LOAD_FACTOR
        self.written: dict[str, datetime] = {}
        self.slowest = 0.0
        """The slowest transaction of one item, in seconds: the device writes beside the builds and renewals."""
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.write, name="fleet-writer")

    def write(self) -> None:
        devices = list(self.entities)
        with psycopg.connect(self.url, autocommit=True) as connection:
            for _ in range(10 * len(devices)):
                if self.stop.is_set():
                    return
                began = time.perf_counter()
                item = self.items
                device = devices[item % len(devices)]
                # newer than every sample of the estate (the newest is 1 s old) and in the order written
                ts = self.now - timedelta(microseconds=900_000 - 100 * item)
                values = {"device": device, "window": self.window, "ts": ts, "counter": 10**9 + item}
                with connection.transaction():
                    connection.execute(_MUTATE, values)
                    connection.execute(_MUTATE_LATEST, values)
                self.slowest = max(self.slowest, time.perf_counter() - began)
                self.written[device] = ts
                self.items += 1
                time.sleep(max(self.pause - (time.perf_counter() - began), 0))

    def __enter__(self) -> Mutation:
        self.thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stop.set()
        self.thread.join(60)
        assert self.written, "the writer stored no item while the clients read"

    def samples(self) -> int:
        return sum(len(self.entities[device]) for device in self.written)

    def shown(self, answer: dict[str, Any]) -> None:
        """No stale answer: every device and VM of a device written shows the sample of its last item, and none of the
        estate is without one."""
        _shown(answer, {key: ts for device, ts in self.written.items() for key in self.entities[device]}, set())


def _shown(answer: dict[str, Any], written: dict[tuple[str, str], datetime], unsampled: set[tuple[str, str]]) -> None:
    """Every device and VM of `written` (its kind and ID) shows the sample of that time, and exactly those of
    `unsampled` show none."""
    latest = {("device", item["device_id"]): item["latest"] for item in answer["devices"]}
    for item in answer["vms"]:
        kind = "vm" if item["vm_id"].startswith("vm-") else "workvm"
        latest[kind, item["vm_id"]] = item["latest"]
    assert {key for key, sample in latest.items() if sample is None} == unsampled
    assert {key: latest[key]["ts"] for key in written} == {key: format_time(ts) for key, ts in written.items()}


class GilProbe:
    """The contention of the hub process's interpreter lock, measured, not inferred: a thread of the hub's process asks
    to sleep 1 ms again and again and records how much later than that it runs again (`take` per phase). A thread of
    the hub that needs the lock after a statement or between two steps of a request waits as long."""

    def __init__(self) -> None:
        self.delays: list[float] = []
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, name="fleet-gil-probe", daemon=True)

    def run(self) -> None:
        while not self.stop.is_set():
            began = time.perf_counter()
            time.sleep(0.001)
            self.delays.append(time.perf_counter() - began - 0.001)

    def take(self) -> list[float]:
        found, self.delays = self.delays, []
        return found


@contextmanager
def served(app: Any) -> Iterator[str]:
    """The hub's app (the same object, its `HubTime` in place) behind a real socket of its own server, for clients in
    other processes; its lifespan already runs under the test client."""
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="off", log_level="warning", access_log=False)
    )
    thread = threading.Thread(target=server.run, name="fleet-server", daemon=True)
    thread.start()
    deadline = time.monotonic() + 30
    while not server.started:
        assert time.monotonic() < deadline, "the hub's server did not start"
        time.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(30)


def _processes(spec: fleet_clients.Spec) -> tuple[float, list[fleet_clients.Report]]:
    """`PARALLEL` client processes at once (`fleet_clients.run`), `ROUNDS` requests each, each request and answer
    checked in full inside its call; the wall time and each client's report."""
    context = multiprocessing.get_context("spawn")
    ready = [context.Event() for _ in range(PARALLEL)]
    start, results = context.Event(), context.Queue()
    processes = [
        context.Process(target=fleet_clients.run, args=(spec, ready[n], start, results)) for n in range(PARALLEL)
    ]
    for process in processes:
        process.start()
    for event in ready:
        assert event.wait(120), "a client process did not get ready"
    began = time.perf_counter()
    start.set()
    found = [results.get(timeout=300) for _ in processes]
    wall = time.perf_counter() - began
    for process in processes:
        process.join(60)
    failures = [report.failure for report in found if report.failure is not None]
    assert not failures, failures
    return wall, found


def _client_lines(name: str, wall: float, reports: list[fleet_clients.Report]) -> list[str]:
    """What the client processes of a phase measured: their CPUs, each request's time and CPU at the client."""
    seconds = [value for report in reports for value in report.seconds]
    cpu = [value for report in reports for value in report.cpu]
    masks = sorted({tuple(report.cpus) for report in reports})
    return [
        f"fleet clients {name}: wall {wall * 1000:.0f} ms, {len(seconds)} requests, CPUs of the client processes"
        f" {masks} (hub process {sorted(os.sched_getaffinity(0))}); at the clients slowest {max(seconds) * 1000:.1f}"
        f" ms; client CPU per request (signing, receiving, contract check, decoding) at most"
        f" {max(cpu) * 1000:.1f} ms, {sum(cpu) / len(cpu) * 1000:.1f} ms on average"
    ]


def _spec(hub: Any, user: Any, url: str) -> fleet_clients.Spec:
    """The client processes' key: a session key of the same platform admin, as the test client's own."""
    key = hub.keys.session(uuid.UUID(str(user.id)))
    private = inspect.getclosurevars(key.sign).nonlocals["private"]
    signer = hub.config.signer()
    return fleet_clients.Spec(
        url=url,
        host=hub.config.public.host,
        route=ROUTE,
        rounds=ROUNDS,
        key_id=key.key_id,
        private_pem=private.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ),
        hub_key=signer.public_key,
        hub_key_id=signer.key_id,
        agent_time=signing_time(int(hub.clock().timestamp())),
    )


@dataclass
class Phases:
    """Every request of each phase at the hub (`HubTime`), the lock delays of the hub process (`GilProbe`) and the
    statistics of the hub's pool (`psycopg_pool` `pop_stats`) while it ran."""

    hub_time: Any
    probe: GilProbe
    pool: Any
    requests: dict[str, list[float]] = field(default_factory=dict)
    locks: dict[str, list[float]] = field(default_factory=dict)
    pools: dict[str, dict[str, int]] = field(default_factory=dict)

    def run(self, name: str, action: Any) -> Any:
        self.probe.take()
        self.pool.pop_stats()
        start = len(self.hub_time.seconds)
        found = action()
        self.requests[name] = self.hub_time.seconds[start:]
        self.locks[name] = self.probe.take()
        self.pools[name] = self.pool.pop_stats()
        return found

    def lines(self) -> list[str]:
        found = []
        for name, delays in self.locks.items():
            ordered = sorted(delays) or [0.0]
            found.append(
                f"fleet lock {name}: {len(delays)} probes, the hub process waited for its lock at most"
                f" {ordered[-1] * 1000:.1f} ms, {sum(delay > 0.01 for delay in delays)} times over 10 ms,"
                f" {sum(delays) * 1000:.0f} ms in all"
            )
        for name, stats in self.pools.items():
            shown = {
                key: stats.get(key, 0) for key in ("requests_num", "requests_queued", "requests_wait_ms", "pool_max")
            }
            found.append(f"fleet pool {name}: {shown}")
        return found


def _after_mutation(browser: Any, mutation: Mutation, per_warm: int) -> dict[str, Any]:
    """The read after a mutation phase, once a build that began after its last item is stored (`fleet_beat.built`: the
    answer holds a change after at most two builds, `agent_hub.platform.fleet_store`): the newest sample of every device
    and VM written, with the statements of a warm request (no extra read)."""
    built(browser)
    counted = _statement_count()
    answer = _get(browser)
    after = _statement_count() - counted
    mutation.shown(answer)
    assert after == per_warm, (after, per_warm)
    _complete(answer)
    return answer


def _pages(browser: Any) -> None:
    """What the first page and the page of one device ask, in every order of the first page (`fleet_pages`)."""
    device = _get(browser)["devices"][0]["device_id"]
    asked = [{"part": "overview", "limit": "10", "sort": sort, "dir": "desc"} for sort in fleet_pages.SORTS]
    asked += [{"part": "overview", "limit": "10", "state": "restricted"}, {"part": "device", "device": device}]
    for params in asked:
        assert browser.get(ROUTE, params=params).status_code == 200, params


def _counted(browser: Any) -> tuple[dict[str, Any], int]:
    """One read: its answer and the statements the route ran for it."""
    before = _statement_count()
    answer = _get(browser)
    return answer, _statement_count() - before


def test_every_read_runs_the_same_statements_and_shows_the_newest_samples(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    # as the served hub: the builder's task stays on the test client's event loop while the clients below read
    monkeypatch.setattr(fleet_store, "KEEP_SECONDS", SERVED_KEEP)
    reader = test_fleet.admin(watch)
    browser, ids = reader.browser, test_fleet.scene(watch)
    built(browser)
    _get(browser)  # the first read also stores itself in the read log
    warm = [_counted(browser)[1] for _ in range(3)]
    assert warm[0] > 0
    assert warm == warm[:1] * 3
    # clients at once over a socket, each checking its requests and answers (`fleet_clients.run`), here on threads
    ready = [threading.Event() for _ in range(3)]
    start, results = threading.Event(), queue.Queue[fleet_clients.Report]()
    with served(watch.hub.app) as url:
        spec = replace(_spec(watch.hub, reader, url), rounds=2)
        clients = [threading.Thread(target=fleet_clients.run, args=(spec, event, start, results)) for event in ready]
        for client in clients:
            client.start()
        for event in ready:
            assert event.wait(60), "a client did not get ready"
        start.set()  # every client waits for it, so all of them read at once
        reports = [results.get(timeout=60) for _ in clients]
        for client in clients:
            client.join(60)
    assert [(report.failure, len(report.seconds)) for report in reports] == [(None, 2)] * 3
    session = ids["session"]
    written = {
        ("device", watch.own.id): watch.sample("device", watch.own.id, watch.own, age=1),
        ("vm", ids["agent"]): watch.sample("vm", ids["agent"], watch.own, age=1),
        ("workvm", test_fleet.WVM): watch.sample("workvm", test_fleet.WVM, watch.own, age=1, session=session, cpus=4),
    }
    built(browser)
    answer, statements = _counted(browser)
    # the scene writes no sample of the desk's own two devices and of these two VMs
    desk = watch.desk.scene
    unsampled = {("device", desk.device.id), ("device", desk.other_device.id)}
    _shown(answer, written, unsampled | {("vm", ids["pool"]), ("vm", ids["foreign"])})
    assert statements == warm[0]  # the newest samples come with no statement more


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
    probe = GilProbe()
    probe.thread.start()
    phases = Phases(hub_time, probe, hub.pool)

    def unavailable() -> None:
        response = browser.get(ROUTE)
        assert (response.status_code, response.headers.get("retry-after")) == (503, "1"), response.text

    # the estate is committed before the first build begins (a test hub runs no jobs, so nothing was built at its
    # start): the first read of the database finds no answer, is `503 unavailable` with `Retry-After: 1` and asks for
    # the build; from then on every read keeps the answer current as the served hub does, a build every
    # `REFRESH_SECONDS` beside the phases (`agent_hub.platform.fleet_store`)
    phases.run("unavailable", unavailable)
    monkeypatch.setattr(fleet_store, "KEEP_SECONDS", SERVED_KEEP)
    built(browser)
    before = _route_statements()

    def timed(count: int) -> None:
        for _ in range(count):
            _get(browser)

    phases.run("cold", lambda: timed(1))
    after_cold = _statement_count()
    per_request = after_cold - sum(count for count, _ in before.values())
    phases.run("warm", lambda: timed(TRIES))
    # every warm request runs the same statements (the first one also stores its first read in the read log)
    per_warm, rest = divmod(_statement_count() - after_cold, TRIES)
    assert rest == 0

    phases.run("pages", lambda: _pages(browser))
    # the clients in processes of their own over a socket, as browsers are, each checking every request and answer
    # inside its call: a client in the hub's own process would spend the hub's interpreter on its own checks
    with served(hub.app) as url:
        spec = _spec(hub, scene.writer, url)
        wall, reports = phases.run("concurrent", lambda: _processes(spec))
        mutation = Mutation(owner, migrated_db.owner_url, hub.clock())
        with mutation:
            loaded_wall, loaded_reports = phases.run("mutation", lambda: _processes(spec))
    answer = _after_mutation(browser, mutation, per_warm)
    probe.stop.set()
    lines, slowest_statement = _figures(phases.requests, _route_statements(), wall, per_request)
    lines.extend(_client_lines("concurrent", wall, reports))
    lines.extend(_client_lines("mutation", loaded_wall, loaded_reports))
    lines.append(
        f"fleet mutation: {len(mutation.written)} devices' items written, {mutation.samples()} newest samples,"
        f" one item every {mutation.pause * 1000:.1f} ms,"
        f" the slowest item's transaction {mutation.slowest * 1000:.1f} ms"
    )
    lines.append(f"fleet statements of a warm request: {per_warm}")
    lines.extend(phases.lines())
    print("\n".join(lines))
    assert all(
        len(phases.requests[name]) == PARALLEL * ROUNDS
        for name in phases.requests
        if name not in ("unavailable", "cold", "warm", "pages")
    )
    # `_after_mutation` checked this answer with `_complete` (the estate, every VM once, the groups)
    assert set(hidden).isdisjoint(device["device_id"] for device in answer["devices"])
    over = sum(value > BOUND for found in phases.requests.values() for value in found)
    assert (over, slowest_statement <= BOUND) == (0, True), "\n".join(lines)


def _figures(
    phases: dict[str, list[float]], statements: dict[str, tuple[int, float]], wall: float, per_request: int
) -> tuple[list[str], float]:
    """The printed figures (module docstring): per phase every request, then per statement shape of the route and of
    the builds of its stored answer (`BUILDER`) its slowest run; and the slowest statement of both."""
    builds = _route_statements(BUILDER)
    assert builds, "no build of the stored answer ran"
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
    lines.extend(
        f"fleet build statement: {count} runs, slowest {largest * 1000:.1f} ms: {shape[:160]}"
        for shape, (count, largest) in sorted(builds.items(), key=lambda item: -item[1][1])
    )
    slowest = max((largest for _, largest in (*statements.values(), *builds.values())), default=0.0)
    return lines, slowest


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
    assert summary["active_test_vms"] == {"ci": CI_VMS, "test_run": 0}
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
