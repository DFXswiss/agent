"""The measurement of the launcher's routes and statements at a production volume (ADR-1191, ML-03), shared by the
timing test (`test_launcher_timing.py`) and a plain run on a work VM (the figures of the inventory of hub calls,
docs/platform/hub-call-inventory.md).

Volume (`seed`), the rows a long use of a fleet leaves, since the hub never deletes one (E-66):

- `DEVICES` further platform devices, each with its newest report and `OTHER_QUEUED` queued orders;
- `ENDED` ended orders (done, failed, expired) over every device, `OWN_ENDED` of them of the measured device;
- `HISTORY` rows of `hub.row_history` of the two tables.

Calls, each measured by the auto-fix timing test's timer around the hub app's whole ASGI stack (`Timer`, ADR-1191
section 2), `CALLS` calls after `WARM` ones, every one below the maximum (section 1); what a call needs is prepared
before it through the writer pool, outside the timer:

- `GET /v1/device/launcher/orders` with the largest answer: `QUEUE_MAX` queued start orders of the measured device, each
  with boot data of `BOOT_MAX` bytes, every one signed;
- `POST .../orders/{id}/result`: the first `done` of a queued start (the update, its history row and the audit row), a
  repeated one (the recorded state), and a first `failed` with the longest tail;
- `POST /v1/device/launcher/report`: the regular report (the upsert, no history), one that changes the instances (the
  history row), and one with the largest evidence snapshot.

Statements, each on a new connection, its `FIRST` first executions and `WARM` more, every one below the maximum: the
open orders, the claim and the end of an order, the count of open orders, the report's claim, its claim of the device
row and its upsert, the queue's count, its lock and insert, and one batch of the job `launcher.expire` over
`SWEEP_LIMIT` overdue orders.
"""

from __future__ import annotations

import base64
import gc
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.audit import readwait
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.crypto.ids import uuid7
from agent_hub.http import limits, maximum
from agent_hub.launcher import jobs, models, orders, reports
from tests.platform.hub.autofix.test_autofix_timing import Timer, figures
from tests.platform.hub.launcher.support import (
    EVIDENCE,
    ORDERS,
    REPORT,
    done,
    failed,
    report,
    result_path,
    start_params,
)

DEVICES, OTHER_QUEUED = 200, 8
ENDED, OWN_ENDED = 1_000_000, 20_000
HISTORY = 200_000
CALLS, WARM = 200, 20
FIRST, WARM_STATEMENTS = 5, 15
BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call and every statement within the maximum, each single one."""
SEEDED = ("hub.launcher_order", "hub.launcher_report", "hub.row_history", "hub.device", "hub.principal")
LARGEST_BOOT = base64.urlsafe_b64encode(b"\x07" * models.BOOT_MAX).rstrip(b"=").decode()
LONGEST_TAIL = "E" * models.TAIL_MAX
SEED = """
INSERT INTO hub.principal (id, kind, created_at)
SELECT gen_random_uuid(), 'device', %(now)s FROM generate_series(1, %(devices)s);
INSERT INTO hub.device (id, kind, kem_pub, sig_pub, state, enrolled_at, agent_version, os, arch, capacity, updated_at)
SELECT p.id, 'platform', decode(repeat('01', 32), 'hex'), decode(repeat('02', 32), 'hex'), 'active', %(now)s, '0.1.0',
  'macos', 'arm64', '{}'::jsonb, %(now)s
FROM hub.principal p WHERE p.kind = 'device' AND NOT EXISTS (SELECT 1 FROM hub.device d WHERE d.id = p.id);
INSERT INTO hub.launcher_order (id, device_id, kind, spec, state, created_at, expires_at, ended_at, fault, tail)
SELECT gen_random_uuid(), CASE WHEN n <= %(own_ended)s THEN %(device)s::uuid ELSE d.a[1 + n %% cardinality(d.a)] END,
  (ARRAY['start', 'stop', 'delete'])[1 + n %% 3], '{"vm_id": "vm-0a1b2c3d"}'::jsonb,
  (ARRAY['done', 'done', 'failed', 'expired'])[1 + n %% 4], %(old)s - n * interval '1 second',
  %(old)s - n * interval '1 second' + interval '5 minutes', %(old)s - n * interval '1 second' + interval '1 minute',
  CASE WHEN n %% 4 = 2 THEN 'limactl' END, CASE WHEN n %% 4 = 2 THEN 'FATA[0000] failed' END
FROM (SELECT array_agg(id) AS a FROM hub.device WHERE kind = 'platform' AND id <> %(device)s) d,
  generate_series(1, %(ended)s) n;
INSERT INTO hub.launcher_order (id, device_id, kind, spec, state, created_at, expires_at)
SELECT gen_random_uuid(), d.id, 'stop', '{"vm_id": "vm-0a1b2c3d"}'::jsonb, 'queued', %(now)s,
  %(now)s + interval '1 hour'
FROM hub.device d, generate_series(1, %(queued)s) n WHERE d.kind = 'platform' AND d.id <> %(device)s;
INSERT INTO hub.launcher_report (device_id, received_at, measured_at, version, uptime_s, instances, images, capacity,
  health, running)
SELECT d.id, %(now)s, %(now)s, '1.0.0', 3600, %(instances)s, %(images)s, %(capacity)s, %(health)s, '[]'::jsonb
FROM hub.device d WHERE d.kind = 'platform' AND d.id <> %(device)s;
INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id, changed_at)
SELECT CASE WHEN n %% 10 = 0 THEN 'launcher_report' ELSE 'launcher_order' END, 'update',
  jsonb_build_object('id', gen_random_uuid()), '{"state": "queued"}'::jsonb, 'device', d.a[1 + n %% cardinality(d.a)],
  %(old)s - n * interval '1 second'
FROM (SELECT array_agg(id) AS a FROM hub.device WHERE kind = 'platform') d, generate_series(1, %(history)s) n
"""


def seed(owner: psycopg.Connection[Any], device: str, now: datetime) -> float:
    """The volume of the module docstring; the seconds it took."""
    started = time.perf_counter()
    body = report()
    values = {
        "now": now,
        "old": now - timedelta(days=1),
        "device": device,
        "devices": DEVICES,
        "ended": ENDED,
        "own_ended": OWN_ENDED,
        "queued": OTHER_QUEUED,
        "history": HISTORY,
        "instances": Jsonb(body["instances"]),
        "images": Jsonb(body["images"]),
        "capacity": Jsonb(body["capacity"]),
        "health": Jsonb(body["health"]),
    }
    for statement in SEED.split(";"):
        if statement.strip():
            owner.execute(statement, values)
    return time.perf_counter() - started


def statement_figures(connect: Callable[[], psycopg.Connection[Any]], statement: str, values: Any) -> list[float]:
    """The durations of the `FIRST` first and `WARM_STATEMENTS` further executions of `statement` on a new connection,
    in seconds; each runs in a transaction that is rolled back, so a write leaves nothing."""
    durations = []
    with connect() as connection:
        for _ in range(FIRST + WARM_STATEMENTS):
            with connection.transaction(force_rollback=True):
                started = time.perf_counter()
                cursor = connection.execute(statement, values)
                if cursor.description is not None:
                    cursor.fetchall()
                durations.append(time.perf_counter() - started)
    return durations


class Run:
    """The seeded hub with the timer in place, and the measurement of the module docstring."""

    def __init__(self, hub: Any, device: str, client: Any) -> None:
        self.hub, self.device, self.client = hub, uuid.UUID(device), client
        self.timer = Timer(hub.app.middleware_stack)
        hub.app.middleware_stack = self.timer
        self.state: dict[str, Any] = {}

    def enqueue(self, kind: str = "start", boot: str = LARGEST_BOOT) -> uuid.UUID:
        params = (
            start_params(vm=f"vm-{uuid.uuid4().hex[:8]}", boot=boot) if kind == "start" else {"vm_id": "vm-0a1b2c3d"}
        )
        with self.hub.pool.connection() as connection, connection.transaction():
            return orders.enqueue(
                connection, self.device, kind, params, now=self.hub.clock(), order_id=uuid.UUID(uuid7())
            ).id

    def measure(self, call: Callable[[], Any], reset: Callable[[], Any] = lambda: None) -> list[float]:
        for _ in range(WARM):
            reset()
            call()
        gc.collect()
        found = []
        for _ in range(CALLS):
            reset()
            before = len(self.timer.seen)
            call()
            assert len(self.timer.seen) == before + 1
            found.append(self.timer.seen[-1])
        return found

    def ok(self, response: Any) -> Any:
        assert response.status_code == 200, response.text
        return response.json()

    def calls(self) -> dict[str, list[float]]:
        """Every call of the module docstring, by its name."""
        for kind in limits.PER_MINUTE:  # the routes are measured, not the rate limits of one client
            limits.PER_MINUTE[kind] = 10_000_000
        for _ in range(orders.QUEUE_MAX):
            self.enqueue()
        measured: dict[str, list[float]] = {}

        def largest() -> None:
            answer = self.ok(self.client.get(ORDERS))
            assert len(answer["orders"]) == orders.QUEUE_MAX

        measured["GET /v1/device/launcher/orders, 32 starts with 16 KiB boot data each"] = self.measure(largest)
        with self.hub.pool.connection() as connection:
            connection.execute(
                "UPDATE hub.launcher_order SET state = 'done', ended_at = %s, boot = NULL"
                " WHERE device_id = %s AND state = 'queued'",
                (self.hub.clock(), self.device),
            )

        def fresh() -> None:
            self.hub.clock.advance(0.001)
            self.state["order"] = self.enqueue()

        def first_done() -> None:
            assert self.ok(self.client.post(result_path(self.state["order"]), json=done())) == {"state": "done"}

        measured["POST .../orders/{id}/result, the first done of a start"] = self.measure(first_done, fresh)

        def repeated() -> None:
            assert self.ok(self.client.post(result_path(self.state["order"]), json=done())) == {"state": "done"}

        measured["POST .../orders/{id}/result, a repeated done"] = self.measure(repeated)

        def first_failed() -> None:
            body = failed("limactl", LONGEST_TAIL)
            assert self.ok(self.client.post(result_path(self.state["order"]), json=body)) == {"state": "failed"}

        measured["POST .../orders/{id}/result, the first failed with the longest tail"] = self.measure(
            first_failed, fresh
        )

        def regular() -> None:
            self.ok(self.client.post(REPORT, json=report()))

        measured["POST /v1/device/launcher/report, regular (no history)"] = self.measure(regular)
        self.state["flip"] = False

        def flip() -> None:
            self.state["flip"] = not self.state["flip"]

        def changed() -> None:
            state = "Stopped" if self.state["flip"] else "Running"
            self.ok(self.client.post(REPORT, json=report(instances=[{"vm_id": "vm-0a1b2c3d", "state": state}])))

        measured["POST /v1/device/launcher/report, changed instances (history row)"] = self.measure(changed, flip)
        largest_evidence = {
            **EVIDENCE,
            "processes": [{**EVIDENCE["processes"][0], "pid": pid} for pid in range(models.EVIDENCE_PROCESSES_MAX)],
            "per_user": [{"id": uid, "count": 3} for uid in range(models.EVIDENCE_GROUPS_MAX)],
            "per_parent": [{"id": pid, "count": 3} for pid in range(models.EVIDENCE_GROUPS_MAX)],
        }

        def evidence() -> None:
            self.state["taken"] = self.state.get("taken", 0) + 1
            taken = f"2026-11-21T11:{self.state['taken'] // 60 % 60:02d}:{self.state['taken'] % 60:02d}.000Z"
            self.ok(self.client.post(REPORT, json=report(evidence={**largest_evidence, "taken_at": taken})))

        measured["POST /v1/device/launcher/report, the largest evidence snapshot (history row)"] = self.measure(
            evidence
        )
        return measured

    def statements(self) -> dict[str, list[float]]:
        """Every statement of the module docstring with its real parameters (`statement_figures`)."""
        pool = self.hub.pool

        def connect() -> psycopg.Connection[Any]:
            return psycopg.connect(pool.conninfo, **(pool.kwargs or {}))

        now = self.hub.clock()
        with pool.connection() as connection:
            connection.execute(
                "INSERT INTO hub.launcher_order (id, device_id, kind, spec, state, created_at, expires_at)"
                " SELECT gen_random_uuid(), %s, 'stop', '{\"vm_id\": \"vm-0a1b2c3d\"}'::jsonb, 'queued', %s, %s"
                " FROM generate_series(1, %s)",
                (self.device, now - timedelta(hours=2), now - timedelta(hours=1), orders.SWEEP_LIMIT),
            )
            found = connection.execute(
                "SELECT id FROM hub.launcher_order WHERE device_id = %s AND state = 'queued' LIMIT 1", (self.device,)
            ).fetchone()
        assert found is not None
        queued = found[0]
        body = models.ReportRequest.model_validate(report(evidence=EVIDENCE))
        report_values = {
            "device": self.device,
            "now": now,
            "measured": now,
            "version": body.version,
            "uptime": body.uptime_s,
            "instances": Jsonb([]),
            "images": Jsonb([]),
            "capacity": Jsonb(body.model_dump(mode="json")["capacity"]),
            "health": Jsonb(body.model_dump(mode="json")["health"]),
            "running": Jsonb([]),
            "evidence": Jsonb(EVIDENCE),
            "evidence_at": now,
        }
        statements: dict[str, tuple[str, Any]] = {
            "open orders": (orders._OPEN, (self.device, now, orders.QUEUE_MAX)),
            "claim of an order": (orders._CLAIM, (queued, self.device)),
            "end of an order": (orders._END, ("done", now, None, None, queued, self.device)),
            "count of open orders": (reports._OPEN_COUNT, (self.device, now, orders.QUEUE_MAX)),
            "report claim": (reports._CLAIM, (self.device,)),
            "report device claim": (reports._DEVICE, (self.device,)),
            "report upsert": (reports._UPSERT, report_values),
            "queue count": (orders._COUNT, (self.device, orders.QUEUE_MAX)),
            "queue lock": (orders._LOCK, (self.device,)),
            "queue insert": (
                orders._INSERT,
                (
                    uuid.UUID(uuid7()),
                    self.device,
                    "stop",
                    Jsonb({"vm_id": "vm-0a1b2c3d"}),
                    None,
                    now,
                    now + orders.ORDER_TTL,
                ),
            ),
            "expire batch": (
                orders._EXPIRE,
                {"now": now, "before": now - timedelta(seconds=orders.RESULT_GRACE_S), "limit": orders.SWEEP_LIMIT},
            ),
        }
        return {name: statement_figures(connect, sql, values) for name, (sql, values) in statements.items()}


LOCKED_CALLS = 30
"""Calls of each route, and passes of the job, while another transaction holds the global audit lock."""


class LockedRun:
    """Every route and one pass of the job `launcher.expire` while another transaction holds the global audit lock
    (`AUDIT_LOCK`, a writer of the chain before its commit; the pattern of
    `tests/platform/hub/capacity/test_work_start_lock_wait_timing.py`): each call is sent in a thread of its own while
    the lock is held, must end within 10 s (a call that waited for the lock never ends before the holder lets go) and is
    timed at the hub by the run's timer; the job's pass is timed around its function. Afterwards no row may be lost:
    every row that waited is appended by `readwait.chain_all` once the lock is free."""

    def __init__(self, run: Run) -> None:
        self.run = run

    def held(self, call: Callable[[], Any]) -> Any:
        """`call` while another transaction holds the audit lock; its answer. The worker is made before the lock is
        taken, so the lock is let go before the executor joins its thread: a call that waits for the lock fails after
        10 s instead of hanging the run."""
        pool = self.run.hub.pool
        with ThreadPoolExecutor(max_workers=1) as worker, pool.connection() as writer, writer.transaction():
            writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            return worker.submit(call).result(timeout=10)

    def timed(self, call: Callable[[], Any], reset: Callable[[], Any] = lambda: None) -> list[float]:
        found = []
        for _ in range(LOCKED_CALLS):
            reset()
            before = len(self.run.timer.seen)
            self.held(call)
            assert len(self.run.timer.seen) == before + 1
            found.append(self.run.timer.seen[-1])
        return found

    def calls(self) -> dict[str, list[float]]:
        """Every route and the job under the held lock, by name."""
        run, ok = self.run, self.run.ok
        state: dict[str, Any] = {}
        measured: dict[str, list[float]] = {}

        def settle() -> None:
            """No queued order of the measured device is left from an earlier step."""
            with run.hub.pool.connection() as connection:
                connection.execute(
                    "UPDATE hub.launcher_order SET state = 'done', ended_at = %s, boot = NULL"
                    " WHERE device_id = %s AND state = 'queued'",
                    (run.hub.clock(), run.device),
                )

        settle()
        for _ in range(orders.QUEUE_MAX):
            run.enqueue()
        measured["GET /v1/device/launcher/orders, 32 starts, audit lock held"] = self.timed(
            lambda: ok(run.client.get(ORDERS))
        )
        settle()

        def fresh() -> None:
            run.hub.clock.advance(0.001)
            state["order"] = run.enqueue()

        measured["POST .../orders/{id}/result, first done, audit lock held"] = self.timed(
            lambda: ok(run.client.post(result_path(state["order"]), json=done())), fresh
        )
        measured["POST .../orders/{id}/result, repeated done, audit lock held"] = self.timed(
            lambda: ok(run.client.post(result_path(state["order"]), json=done()))
        )

        def unknown() -> None:
            assert run.client.post(result_path(uuid7()), json=done()).status_code == 404

        measured["POST .../orders/{id}/result, unknown order (404), audit lock held"] = self.timed(unknown)
        measured["POST /v1/device/launcher/report, audit lock held"] = self.timed(
            lambda: ok(run.client.post(REPORT, json=report()))
        )

        def overdue() -> None:
            now = run.hub.clock()
            with run.hub.pool.connection() as connection:
                connection.execute(
                    "INSERT INTO hub.launcher_order (id, device_id, kind, spec, state, created_at, expires_at)"
                    " SELECT i, %s, 'stop', '{\"vm_id\": \"vm-0a1b2c3d\"}'::jsonb, 'queued', %s, %s"
                    " FROM unnest(%s::uuid[]) i",
                    (
                        run.device,
                        now - timedelta(hours=2),
                        now - timedelta(hours=1),
                        [uuid7() for _ in range(orders.SWEEP_LIMIT)],
                    ),
                )

        context = SimpleNamespace(config=run.hub.config, pool=run.hub.pool, clock=run.hub.clock)
        passes = []
        for _ in range(LOCKED_CALLS):
            overdue()

            def one_pass() -> float:
                started = time.perf_counter()
                assert jobs.expire(context) == orders.SWEEP_LIMIT
                return time.perf_counter() - started

            passes.append(self.held(one_pass))
        measured["job launcher.expire, one pass of 100 orders, audit lock held"] = passes
        waiting = waiting_count(run.hub.pool)
        assert waiting > 0, "no row waited: the lock was not held"
        readwait.chain_all(run.hub.pool)
        assert waiting_count(run.hub.pool) == 0
        return measured


def waiting_count(pool: Any) -> int:
    """The rows of `hub.audit_read_wait` that wait for their place in the chain."""
    with pool.connection() as connection:
        found = connection.execute("SELECT count(*) FROM hub.audit_read_wait WHERE chained_seq IS NULL").fetchone()
    return int(found[0]) if found is not None else 0


def over(found: dict[str, list[float]]) -> dict[str, list[float]]:
    """Per name the durations at or above the bound, in milliseconds."""
    return {name: [round(value * 1000, 1) for value in values if value >= BOUND] for name, values in found.items()}


def lines(found: dict[str, list[float]]) -> list[str]:
    """Per call `slowest / p99 / median` in milliseconds."""
    return [f"{name}: " + " / ".join(f"{value:.1f}" for value in figures(values)) for name, values in found.items()]


def statement_lines(found: dict[str, list[float]]) -> list[str]:
    """Per statement the slowest of its `FIRST` first and of its further executions in milliseconds."""
    return [
        f"{name}: first {max(values[:FIRST]) * 1000:.1f}, warm {max(values[FIRST:]) * 1000:.1f}"
        for name, values in found.items()
    ]
