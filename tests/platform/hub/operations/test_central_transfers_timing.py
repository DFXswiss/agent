"""E-87 / ADR-1191 for the six routes of the operation protocol (ADR-538 section 4b; `agent_hub.central.transfers`) and
the registration of a hand-over (`POST /v1/device/operations` with `handover`, which reads the operation's newest route
and the executors that may take it, `agent_hub.central.store.route_operation`): every single request holds the bound
of 100 ms at a volume like production's.

The scene is the real one of `test_central_transfers.Scene`: certified platform devices, a root-signed central
certificate and a live executor, so the route and the registration run `store.candidates` and `store.route_operation`
themselves. The tables the routes read are seeded first: `hub.operation` with `OPERATIONS` ended operations routed to
the executor (default one million), spread round-robin over `SESSIONS` sessions of `TASKS` tasks of the scene's
workgroup on the scene's device - the volume of V1 in docs/platform/hub-call-inventory.md (#1341), like production's,
so the registration's reads of its task (the attention of `agent_hub.attention.store`) see a task of about 1,600
operations as there, and the scene's own task and session are one of them -, each with one row in
`hub.central_route` and `TRANSFERS_PER_OPERATION` rows in
`hub.central_transfer` (a pre-check request, its answer, a result and its take), so a statement that read more than
the record of its own operation would show. The tables of the executor's routing (`store.candidates`) are seeded as
well: `DEVICES` further certified platform devices (a few hundred, enrolled and certified in the platform log),
`EXECUTORS` online central executors of the workgroup in all, and `MEMBERSHIP_ENTRIES` rows of `hub.membership_entry`
over `ORGS` other organizations, some of them naming the executors as subject, which the self-join check of the
candidates statement reads. Then every route runs `RUNS` times on new operations of the scene, each
measured as ADR-1191 section 2 says, at the hub: from the request handed to the application (the outermost ASGI
layer, `HubTime`) to the last byte of the answer handed to the transport. The bound is asserted for every single
request, never a percentile; a failure names each request over the bound with its time and the route's max, p50 and
p99. The figures and the plans of the statements are printed (`pytest -s`) for the pull request.
`AGENT_HUB_TRANSFER_VOLUME_OPERATIONS` sets `OPERATIONS`.

Marked `timing` like the other volume tests of the hub: it runs without the coverage tracer and with the earlier
tests' objects frozen (`tests/platform/conftest.py`, `pytest_runtest_call`).
"""

from __future__ import annotations

import os
import statistics
import time
from collections import defaultdict
from typing import Any
from uuid import UUID

import pytest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agent_hub.central import store, transfers
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_central_transfers import (
    ANSWER,
    CHECKS,
    PEEK,
    REDELIVER,
    ROUTE,
    TAKE,
    Scene,
)
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.quiet import quiet

OPERATIONS = int(os.environ.get("AGENT_HUB_TRANSFER_VOLUME_OPERATIONS", "1000000"))
TASKS = 620
SESSIONS = 8_680
"""The tasks and sessions the operations are spread over: the volume docs/platform/hub-call-inventory.md records for
V1, like production's (#1341: 8,680 sessions in 620 tasks at about two million transitions), so a task holds about
1,600 operations and a session about 115, as there; not every operation in one task, which no production task holds."""
TRANSFERS_PER_OPERATION = 4
DEVICES = 300
EXECUTORS = 3
MEMBERSHIP_ENTRIES = 100_000
ORGS = 1_000
RUNS = 100
BOUND_S = 0.100
REGISTER = "/v1/device/operations"
PATHS = frozenset({ROUTE, CHECKS, ANSWER, PEEK, TAKE, REDELIVER, REGISTER})
SEEDED = (
    "hub.task",
    "hub.session",
    "hub.operation",
    "hub.central_route",
    "hub.central_transfer",
    "hub.membership_entry",
    "hub.device",
    "hub.org_member",
    "hub.wg_device",
)
"""The tables `seed` (with `seed_sessions`) and `seed_routing` fill, quieted before the measurement
(`tests/platform/hub/quiet.py`)."""
V7 = (
    "(substr(md5(random()::text), 1, 12) || '7' || substr(md5(random()::text), 1, 3) || '8'"
    " || substr(md5(random()::text), 1, 15))::uuid"
)
"""A random UUIDv7-shaped ID per row."""


class HubTime:
    """ADR-1191 section 2 at the hub, per route of `PATHS` (as `test_dispatch_volume.HubTime`); a registration under
    the kind `label` names (`REGISTER (handover)`, `(lost)`, `(none)`), so each kind shows its own figures."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.seconds: dict[str, list[float]] = defaultdict(list)
        self.label = ""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] not in PATHS:
            await self.app(scope, receive, send)
            return
        begun, path = time.perf_counter(), scope["path"]
        if path == REGISTER and self.label:
            path = f"{REGISTER} ({self.label})"

        async def timed_send(message: Message) -> None:
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                self.seconds[path].append(time.perf_counter() - begun)

        await self.app(scope, receive, timed_send)


def seed_sessions(ops: Ops, session: str) -> list[str]:
    """`TASKS - 1` further tasks of the scene's workgroup and `SESSIONS - 1` further ended sessions on the scene's
    device, spread round-robin over the scene's task and the new ones (module docstring); every session, the scene's
    first."""
    task, wg = ops.scene.sessions[session]
    org, owner, device = ops.desk.rows(
        "SELECT org_id::text, owner_id::text, device_id::text FROM hub.session WHERE id = %s", session
    )[0]
    ops.desk.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number)"
        f" SELECT {V7}, %s, %s, %s, 'idle', now(), now(), now(),"
        " (SELECT coalesce(max(number), 0) FROM hub.task WHERE org_id = %s) + i FROM generate_series(1, %s) i",
        org,
        wg,
        owner,
        org,
        TASKS - 1,
    )
    others = ops.desk.rows("SELECT id::text FROM hub.task WHERE wg_id = %s AND id <> %s ORDER BY id", wg, task)
    tasks = [task, *[row[0] for row in others][: TASKS - 1]]
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
        f" SELECT {V7}, (%s::uuid[])[1 + j %% %s], %s, %s, %s, %s, 0, 'stopped', now()"
        " FROM generate_series(1, %s) j",
        tasks,
        len(tasks),
        org,
        wg,
        owner,
        device,
        SESSIONS - 1,
    )
    stopped = ops.desk.rows(
        "SELECT id::text FROM hub.session WHERE device_id = %s AND state = 'stopped' AND id <> %s ORDER BY id",
        device,
        session,
    )
    return [session, *[row[0] for row in stopped][: SESSIONS - 1]]


def seed(ops: Ops, scene: Scene, session: str) -> None:
    """`OPERATIONS` ended operations routed to the executor, spread round-robin over `SESSIONS` sessions of `TASKS`
    tasks (the scene's own among them), with their routes and records."""
    sessions = seed_sessions(ops, session)
    ops.desk.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " created_at, decided_at, finished_at, executor_id)"
        f" SELECT {V7}, s.org_id, s.wg_id, s.task_id, s.id, s.device_id, s.owner_id, 'github.commit', 'succeeded',"
        " now() - make_interval(secs => n), now() - make_interval(secs => n), now() - make_interval(secs => n), %s"
        " FROM generate_series(1, %s) n"
        " JOIN (SELECT k - 1 AS k, x.id FROM unnest(%s::uuid[]) WITH ORDINALITY AS x(id, k)) m ON m.k = n %% %s"
        " JOIN hub.session s ON s.id = m.id",
        scene.executor.id,
        OPERATIONS,
        sessions,
        len(sessions),
    )
    ops.desk.execute(
        "INSERT INTO hub.central_route (operation_id, session_id, device_id, type, executor_id, executor_seq,"
        " routed_at) SELECT id, session_id, device_id, type, executor_id, %s, created_at FROM hub.operation"
        " WHERE executor_id = %s",
        scene.seq(scene.executor),
        scene.executor.id,
    )
    ops.desk.execute(
        "INSERT INTO hub.central_transfer (operation_id, session_id, step, kind, device_id, executor_id, at)"
        " SELECT r.operation_id, r.session_id, s.step, s.kind, r.device_id, r.executor_id, r.routed_at"
        " FROM hub.central_route r CROSS JOIN (VALUES ('came', 'params'), ('came', 'check'), ('came', 'result'),"
        " ('taken', 'result')) AS s(step, kind)"
    )
    ops.desk.execute("ANALYZE hub.operation")
    ops.desk.execute("ANALYZE hub.central_route")
    ops.desk.execute("ANALYZE hub.central_transfer")


def seed_routing(ops: Ops, scene: Scene) -> list[Actor]:
    """`DEVICES` certified platform devices, `EXECUTORS` online executors of the workgroup in all and
    `MEMBERSHIP_ENTRIES` membership entries of `ORGS` other organizations (module docstring); the executors, the one
    the routing names (the smallest ID) first."""
    for _ in range(DEVICES):
        ops.hub.clock.advance(5)  # the enrollments of a fleet come over time, within the anonymous rate limit
        ops.fleet.platform_device()
    found = sorted([scene.executor] + [scene.central() for _ in range(EXECUTORS - 1)], key=lambda actor: actor.id)
    executors = [actor.id for actor in found]
    ops.desk.execute(
        "INSERT INTO hub.membership_entry (org_id, seq, entry_text, entry_hash, type, by_id, subject_id, received_at)"
        " SELECT md5('org-' || (n %% %s))::uuid, n, '{}', md5('entry-' || n),"
        " (ARRAY['member_add', 'device_assign', 'device_assign_org', 'grant'])[1 + n %% 4],"
        " md5('by-' || (n %% 500))::uuid,"
        " CASE WHEN n %% 100 = 0 THEN (%s::uuid[])[1 + (n / 100) %% %s] ELSE md5('subject-' || n)::uuid END,"
        " now() - make_interval(secs => n) FROM generate_series(1, %s) AS n",
        ORGS,
        executors,
        len(executors),
        MEMBERSHIP_ENTRIES,
    )
    for table in ("membership_entry", "device", "org_member", "wg_device"):
        ops.desk.execute(f"ANALYZE hub.{table}")
    return found


def figures(name: str, seconds: list[float]) -> dict[str, Any]:
    ordered = sorted(seconds)
    shown = {
        "p50_ms": statistics.median(ordered) * 1000,
        "p99_ms": ordered[max(0, round(0.99 * len(ordered)) - 1)] * 1000,
        "max_ms": ordered[-1] * 1000,
    }
    print(f"{name}: operations={OPERATIONS} runs={len(ordered)} " + " ".join(f"{k}={v:.2f}" for k, v in shown.items()))
    return {**shown, "all_ms": [value * 1000 for value in seconds]}


def plan(ops: Ops, query: str, *params: object) -> str:
    rows = ops.desk.rows("EXPLAIN (ANALYZE, BUFFERS) " + query, *params)
    text = "\n".join(str(row[0]) for row in rows)
    print(f"plan:\n{text}")
    return text


@pytest.mark.timing
def test_the_protocol_holds_the_bound_at_production_volume(
    ops: Ops, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(ops)  # real platform devices, a real central certificate: nothing of the routing is replaced
    session = scene.session()
    seed(ops, scene, session)
    assert ops.desk.rows("SELECT count(*) FROM hub.central_transfer") == [(OPERATIONS * TRANSFERS_PER_OPERATION,)]
    some = ops.desk.rows("SELECT operation_id FROM hub.central_route LIMIT 1")[0][0]
    for text in (
        plan(ops, transfers.ROUTE_NEWEST, some),
        plan(ops, transfers.RECORD, some),
    ):
        assert "Seq Scan" not in text, text
    executors = seed_routing(ops, scene)
    scene.executor = executors[0]  # the one the routing names
    assert ops.desk.rows("SELECT count(*) >= %s FROM hub.membership_entry", MEMBERSHIP_ENTRIES) == [(True,)]
    assert ops.desk.rows("SELECT count(*) >= %s FROM hub.device WHERE kind = 'platform'", DEVICES) == [(True,)]
    # the statement of `store.candidates`, which lost its `LIMIT 1`: it returns at most the present executors
    text = plan(ops, store.candidates_sql(), UUID(ops.scene.wg), [actor.id for actor in executors])
    assert "Seq Scan on membership_entry" not in text, text
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call

    hub_time = HubTime(ops.hub.app.middleware_stack)
    monkeypatch.setattr(ops.hub.app, "middleware_stack", hub_time)
    for _ in range(RUNS):
        for executor in executors:  # a live executor's heartbeat, as its connection sends one
            scene.heartbeat(executor)
        operation = new_id()
        scene.route(operation, session)  # a new route
        scene.route(operation, session)  # the same again
        scene.request(operation, session)
        assert scene.peek(scene.executor, operation, "params")["items"]
        scene.take(scene.executor, operation, "params")
        assert scene.answer(operation, "check", **scene.sealed()).status_code == 200
        scene.peek(scene.device, operation, "check")
        scene.take(scene.device, operation, "check")
        hub_time.label = "handover"
        assert scene.register(session, operation)["executor_id"] == scene.executor.id  # the hand-over
        hub_time.label = "lost"
        assert scene.register(session, new_id())["error_code"] == store.LOST  # a hand-over without a route
        hub_time.label = "none"
        assert "executor_id" not in scene.register(session, new_id(), handed=False)  # no hand-over
        hub_time.label = ""
        assert scene.answer(operation, "result", **scene.sealed()).status_code == 200
        scene.peek(scene.device, operation, "result")
        scene.take(scene.device, operation, "result")
        scene.expire(operation)
        assert scene.redeliver(scene.device, operation).status_code == 200
        assert scene.peek(scene.device, operation, "result") == {"pending": True}
    found = {path: figures(path, seconds) for path, seconds in sorted(hub_time.seconds.items())}
    assert {path.split(" (")[0] for path in found} == PATHS
    assert {path for path in found if path.startswith(f"{REGISTER} (")} == {
        f"{REGISTER} ({kind})" for kind in ("handover", "lost", "none")
    }
    over = [
        f"{path}: request {index + 1} of {len(shown['all_ms'])} took {ms:.2f} ms"
        for path, shown in found.items()
        for index, ms in enumerate(shown["all_ms"])
        if ms >= BOUND_S * 1000
    ]
    summary = " | ".join(
        f"{path}: max={shown['max_ms']:.2f} p50={shown['p50_ms']:.2f} p99={shown['p99_ms']:.2f} ms"
        for path, shown in found.items()
    )
    assert not over, f"over {BOUND_S * 1000:.0f} ms at {OPERATIONS} operations | {summary} | {', '.join(over)}"
