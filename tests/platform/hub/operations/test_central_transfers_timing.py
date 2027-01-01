"""E-87 / ADR-1191 for the six routes of the operation protocol (ADR-538 section 4b; `agent_hub.central.transfers`) and
the registration of a hand-over (`POST /v1/device/operations` with `handover`, which reads the operation's newest route
and the executors that may take it, `agent_hub.central.store.route_operation`): every single request holds the maximum
at a volume like production's.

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
candidates statement reads, and `CHANNELS` addresses of the executors' archive channels (`hub.central_channel`). The
desired state of the executor and of the session's device (`GET /v1/device/state`, the section `central` api 3 with
its lists `checks`, `redeliveries` and `transfers`) and the outbox item `central_channel` (`POST /v1/device/outbox`)
are measured with the routes. Then every route runs `RUNS` times on new operations of the scene, each
measured as ADR-1191 section 2 says, at the hub: from the request handed to the application (the outermost ASGI
layer, `HubTime`) to the last byte of the answer handed to the transport. The bound is asserted for every single
request, never a percentile; a failure names each request over the bound with its time and the route's max, p50 and
p99. The figures and the plans of the statements are printed (`pytest -s`) for the pull request.
`AGENT_HUB_TRANSFER_VOLUME_OPERATIONS` sets `OPERATIONS`.

The measuring test is marked `timing` like the other volume tests of the hub: it runs without the coverage tracer and
with the earlier tests' objects frozen (`tests/platform/conftest.py`, `pytest_runtest_call`). The test of every run
(ADR-3753) holds the same statements to the same plans on the smaller estate `PLANNED` and judges no time.
"""

from __future__ import annotations

import os
import re
import statistics
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import pytest
from psycopg import sql
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agent_hub.central import channel, device_state, store, transfers
from agent_hub.central.transfer import KEEP
from agent_hub.http import maximum
from tests.platform.hub import statement_budget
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
from tests.platform.hub.outbox.support import item as outbox_item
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
BOUND_S = maximum.DEFAULT_SECONDS
REGISTER = "/v1/device/operations"
STATE = "/v1/device/state"
OUTBOX = "/v1/device/outbox"
CHANNELS = 10_000
"""Rows of `hub.central_channel` seeded over the executors (ADR-538 section 4b point 3): one executor reports its
address once per change of its setting and daemon start, so this is far above what production holds."""
PATHS = frozenset({ROUTE, CHECKS, ANSWER, PEEK, TAKE, REDELIVER, REGISTER, STATE, OUTBOX})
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
    "hub.central_channel",
)
"""The tables `seed` (with `seed_sessions`) and `seed_routing` fill, quieted before the measurement
(`tests/platform/hub/quiet.py`)."""


@dataclass(frozen=True)
class Volume:
    """What `seed` and `seed_routing` write (module docstring)."""

    operations: int
    tasks: int
    sessions: int
    devices: int
    membership_entries: int
    channels: int


MEASURED = Volume(OPERATIONS, TASKS, SESSIONS, DEVICES, MEMBERSHIP_ENTRIES, CHANNELS)
PLANNED = Volume(60_000, 20, 200, 5, 5_000, 500)
"""The estate of the test of every run: more than a page of operations ended inside every window, and of each table
enough rows that the planner reads it by the index it takes at `MEASURED`."""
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


def seed_sessions(ops: Ops, session: str, volume: Volume) -> list[str]:
    """`tasks - 1` further tasks of the scene's workgroup and `sessions - 1` further ended sessions on the scene's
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
        volume.tasks - 1,
    )
    others = ops.desk.rows("SELECT id::text FROM hub.task WHERE wg_id = %s AND id <> %s ORDER BY id", wg, task)
    tasks = [task, *[row[0] for row in others][: volume.tasks - 1]]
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
        volume.sessions - 1,
    )
    stopped = ops.desk.rows(
        "SELECT id::text FROM hub.session WHERE device_id = %s AND state = 'stopped' AND id <> %s ORDER BY id",
        device,
        session,
    )
    return [session, *[row[0] for row in stopped][: volume.sessions - 1]]


def seed(ops: Ops, scene: Scene, session: str, volume: Volume) -> None:
    """`operations` ended operations routed to the executor, spread round-robin over `sessions` sessions of `tasks`
    tasks (the scene's own among them), with their routes and records, one per second back from the hub's own clock
    (the clock every list reads its window against), so only the newest of them fall inside the relay's 30 minutes
    (`transfer.KEEP`), as in production."""
    sessions = seed_sessions(ops, session, volume)
    ops.desk.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " created_at, decided_at, finished_at, executor_id)"
        f" SELECT {V7}, s.org_id, s.wg_id, s.task_id, s.id, s.device_id, s.owner_id, 'github.commit', 'succeeded',"
        " c.at - make_interval(secs => n), c.at - make_interval(secs => n), c.at - make_interval(secs => n), %s"
        " FROM generate_series(1, %s) n CROSS JOIN (SELECT %s::timestamptz AS at) c"
        " JOIN (SELECT k - 1 AS k, x.id FROM unnest(%s::uuid[]) WITH ORDINALITY AS x(id, k)) m ON m.k = n %% %s"
        " JOIN hub.session s ON s.id = m.id",
        scene.executor.id,
        volume.operations,
        ops.hub.clock(),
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


def seed_routing(ops: Ops, scene: Scene, volume: Volume) -> list[Actor]:
    """`devices` certified platform devices, `EXECUTORS` online executors of the workgroup in all and
    `membership_entries` membership entries of `ORGS` other organizations (module docstring); the executors, the one
    the routing names (the smallest ID) first."""
    for _ in range(volume.devices):
        ops.hub.clock.advance(5)  # the enrollments of a fleet come over time, within the anonymous rate limit
        ops.fleet.platform_device()
    found = sorted([scene.executor] + [scene.central() for _ in range(EXECUTORS - 1)], key=lambda actor: actor.id)
    executors = [actor.id for actor in found]
    # the enrollments above are requests of the hub and count as always; only the bulk inserts below run as marked
    # fixture setup (`tests/platform/hub/statement_budget.py`)
    with statement_budget.fixture_setup("seeded"):
        _routing_bulk(ops, executors, volume)
    return found


def _routing_bulk(ops: Ops, executors: list[str], volume: Volume) -> None:
    """The membership entries and the archive channels of `seed_routing` at volume, then `ANALYZE`."""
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
        volume.membership_entries,
    )
    for table in ("membership_entry", "device", "org_member", "wg_device"):
        ops.desk.execute(f"ANALYZE hub.{table}")
    ops.desk.execute(
        "INSERT INTO hub.central_channel (executor_id, url, reported_at)"
        " SELECT (%s::uuid[])[1 + n %% %s], 'https://archive-' || n || '.example/archive/v1',"
        " now() - make_interval(secs => n) FROM generate_series(1, %s) AS n",
        executors,
        len(executors),
        volume.channels,
    )
    ops.desk.execute("ANALYZE hub.central_channel")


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


def generic_plan(ops: Ops, query: str, *params: object) -> str:
    """The plan of `query` as a prepared statement plans it once it keeps a generic plan (`plan_cache_mode`
    `force_generic_plan`), run with `params`; on one connection of the hub's pool, which it leaves as it found it."""
    text = query
    for number in range(1, query.count("%s") + 1):
        text = text.replace("%s", f"${number}", 1)
    with ops.desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL plan_cache_mode = force_generic_plan")
        connection.execute(f"PREPARE generic_probe AS {text}")
        try:  # `EXECUTE` takes no bind parameters: the values go in as quoted literals
            values = sql.SQL(", ").join(sql.Literal(value) for value in params)
            command = sql.SQL("EXPLAIN (ANALYZE, BUFFERS) EXECUTE generic_probe({})").format(values)
            rows = connection.execute(command).fetchall()
        finally:
            connection.execute("DEALLOCATE generic_probe")
    found = "\n".join(str(row[0]) for row in rows)
    print(f"generic plan:\n{found}")
    return found


def execution_ms(text: str) -> float:
    """The `Execution Time` of an `EXPLAIN ANALYZE` plan, in milliseconds."""
    [line] = [line for line in text.splitlines() if line.startswith("Execution Time:")]
    return float(line.split()[2])


def vacuumed(database: HubDatabase, *tables: str) -> None:
    """The statistics and the visibility map the plans need, for the test of every run: the part of `quiet` that waits
    for nothing. How long an autovacuum worker runs says nothing about a plan."""
    with database.admin() as admin:
        for table in tables:
            name = sql.Identifier(*table.split("."))
            admin.execute(sql.SQL("VACUUM (ANALYZE, PARALLEL 0) {}").format(name))


def assert_enters(text: str, index: str, *conditions: str) -> None:
    """The plan `text` scans `index`, and every scan of it enters by each of `conditions` in its `Index Cond`: an index
    named without them is walked from end to end."""
    lines = text.splitlines()
    keys = [lines[number + 1].strip() for number, line in enumerate(lines[:-1]) if re.search(rf"\b{index}\b", line)]
    assert keys != [], text
    for key in keys:
        assert key.startswith("Index Cond: "), text
        assert [condition for condition in conditions if condition not in key] == [], text


def assert_transfers_by_their_indexes(text: str) -> None:
    """The plan `text` of `device_state.TRANSFERS` enters the device's index by the device and the window, and whether a
    later record closes a row is a probe by the operation and the row's own ID."""
    assert "Seq Scan on central_transfer" not in text, text
    assert "Anti Join" not in text, text
    assert_enters(text, "central_transfer_device", "(device_id = ", "(at > ")
    assert_enters(text, "central_transfer_operation", "(operation_id = t.operation_id)", "(id > t.id)")


def assert_bounded_lists(ops: Ops, device: UUID) -> list[str]:
    """`transfers` of the session's device is bounded on its own, in the plan of a single run and in the generic plan
    a prepared statement takes after its first runs, also when every seeded value lies inside the window (a million
    open pre-check answers and a million results the device took - the walk stops at the page). The two plans, whose
    time the measuring test judges."""
    every = (device, ops.hub.clock() - 1000 * KEEP, device_state.PAGE)
    texts = [plan(ops, device_state.TRANSFERS, *every), generic_plan(ops, device_state.TRANSFERS, *every)]
    for text in texts:
        assert_transfers_by_their_indexes(text)
        # of the two values each seeded operation has for the device one is open, so a page takes at most twice as many
        # rows, each probed once
        [read] = re.findall(r"using central_transfer_device .*actual time=\S+ rows=(\d+) loops=1\)", text)
        [probes] = re.findall(r"using central_transfer_operation .*actual time=\S+ rows=\d+ loops=(\d+)\)", text)
        assert device_state.PAGE <= int(read) <= 2 * device_state.PAGE, text
        assert probes == read, text
    return texts


def assert_routed_stops_at_the_page(ops: Ops, device: UUID) -> list[str]:
    """`routed` of a device whose million routed operations ended is bounded on its own, in the plan of a single run
    and in the generic plan: each half on its own index, the ended one no further than the page (a sort of the same end
    reads a few rows beyond it). Called after `VACUUM (ANALYZE)`, which gives the tables the statistics production has:
    the `ANALYZE` of the seed runs as the hub's writer, which owns no table, so PostgreSQL skips it. The two plans,
    whose time the measuring test judges."""
    now = ops.hub.clock()
    since, until = now - device_state.ROUTED_WINDOW, now + device_state.ROUTED_WINDOW
    page = device_state.PAGE
    routed = (device, page, device, since, until, page, page)
    texts = [plan(ops, device_state.ROUTED, *routed), generic_plan(ops, device_state.ROUTED, *routed)]
    for text in texts:
        assert_enters(text, "operation_routed_open", "(device_id = ")
        assert_enters(text, "operation_routed_finished", "(device_id = ", "(finished_at > ", "(finished_at < ")
        [read] = re.findall(r"using operation_routed_finished .*actual time=\S+ rows=(\d+)", text)
        assert page <= int(read) < page + 100, text
    return texts


def register_each_kind(scene: Scene, hub_time: HubTime, session: str, operation: str) -> None:
    """The registrations of a round, each measured under its kind: the hand-over of `operation`, a hand-over
    without a route and a registration without a hand-over."""
    hub_time.label = "handover"
    assert scene.register(session, operation)["executor_id"] == scene.executor.id
    hub_time.label = "lost"
    assert scene.register(session, new_id())["error_code"] == store.LOST
    hub_time.label = "none"
    assert "executor_id" not in scene.register(session, new_id(), handed=False)
    hub_time.label = ""


Seeded = tuple[Scene, str, list[Actor]]


def _estate(ops: Ops, volume: Volume) -> Seeded:
    """The scene, its session and the executors over the estate of `volume`, before the test's call. The bulk inserts of
    `seed` and `seed_routing` (its `_routing_bulk`) and the counts of the seed run as marked fixture setup
    (`tests/platform/hub/statement_budget.py`): the test's own SQL, reported with the test, not hub work; the
    enrollments of `seed_routing` are requests of the hub and count as always."""
    scene = Scene(ops)  # real platform devices, a real central certificate: nothing of the routing is replaced
    session = scene.session()
    with statement_budget.fixture_setup("seeded"):
        seed(ops, scene, session, volume)
        transfers_seeded = volume.operations * TRANSFERS_PER_OPERATION
        assert ops.desk.rows("SELECT count(*) FROM hub.central_transfer") == [(transfers_seeded,)]
    executors = seed_routing(ops, scene, volume)
    with statement_budget.fixture_setup("seeded"):
        entries = ops.desk.rows("SELECT count(*) >= %s FROM hub.membership_entry", volume.membership_entries)
        devices = ops.desk.rows("SELECT count(*) >= %s FROM hub.device WHERE kind = 'platform'", volume.devices)
        assert (entries, devices) == ([(True,)], [(True,)])
    return scene, session, executors


@pytest.fixture
def seeded(ops: Ops) -> Seeded:
    """The estate the bound is measured on."""
    return _estate(ops, MEASURED)


@pytest.fixture
def planned(ops: Ops) -> Seeded:
    """The estate the plans are read on in every run."""
    return _estate(ops, PLANNED)


def assert_read_by_their_indexes(ops: Ops, seeded: Seeded) -> list[str]:
    """Every statement of the routes, the section `central` and the channel on the seeded and analyzed estate, by its
    plan: each table by the condition of its own index and no list further than its page. The plans of the two lists,
    whose time the measuring test judges."""
    scene, _session, executors = seeded
    some = ops.desk.rows("SELECT operation_id FROM hub.central_route LIMIT 1")[0][0]
    for index, text in (
        ("central_route_operation", plan(ops, transfers.ROUTE_NEWEST, some)),
        ("central_transfer_operation", plan(ops, transfers.RECORD, some)),
    ):
        assert "Seq Scan" not in text, text
        assert_enters(text, index, "(operation_id = ")
    # the statements of `central` api 3 and of the channel (ADR-538 section 4b), on the seeded record
    since = ops.hub.clock() - KEEP
    for index, query in (
        ("central_transfer_check", device_state.CHECKS),
        ("central_transfer_redeliver", device_state.REDELIVERIES),
    ):
        text = plan(ops, query, UUID(scene.executor.id), since, device_state.PAGE)
        assert "Seq Scan on central_transfer" not in text, text
        assert_enters(text, index, "(executor_id = ", "(at > ")
        assert_enters(text, "central_transfer_operation", "(operation_id = t.operation_id)", "(id > t.id)")
    text = plan(ops, device_state.TRANSFERS, UUID(scene.device.id), since, device_state.PAGE)
    assert "Seq Scan on central_channel" not in text, text
    assert_transfers_by_their_indexes(text)
    # of an executor that reported often the newest address is among the last rows of the table; one that reported none
    # is where a read without the index of the executor walks every row
    assert "Seq Scan on central_channel" not in plan(ops, channel.NEWEST, UUID(executors[0].id))
    text = plan(ops, channel.NEWEST, UUID(scene.device.id))
    assert_enters(text, "central_channel_executor", "(executor_id = ")
    # the statement of `store.candidates`, which lost its `LIMIT 1`: it returns at most the present executors
    text = plan(ops, store.candidates_sql(), UUID(ops.scene.wg), [actor.id for actor in executors])
    assert "Seq Scan on membership_entry" not in text, text
    assert_enters(text, "membership_entry_subject", "(subject_id = ")
    device = UUID(scene.device.id)
    return [*assert_bounded_lists(ops, device), *assert_routed_stops_at_the_page(ops, device)]


def test_the_statements_of_the_protocol_read_by_their_indexes_and_no_further_than_the_page(
    ops: Ops, planned: Seeded, migrated_db: HubDatabase
) -> None:
    vacuumed(migrated_db, *SEEDED)
    assert_read_by_their_indexes(ops, planned)


@pytest.mark.timing
def test_the_protocol_holds_the_bound_at_production_volume(
    ops: Ops, seeded: Seeded, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene, session, executors = seeded
    quiet(migrated_db, *SEEDED)  # the statistics production has, and the seed's checkpoints before the first timed call
    for text in assert_read_by_their_indexes(ops, seeded):
        assert execution_ms(text) < BOUND_S * 1000, text
    scene.executor = executors[0]  # the one the routing names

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
        register_each_kind(scene, hub_time, session, operation)
        assert scene.answer(operation, "result", **scene.sealed()).status_code == 200
        scene.peek(scene.device, operation, "result")
        scene.take(scene.device, operation, "result")
        scene.expire(operation)
        assert scene.redeliver(scene.device, operation).status_code == 200
        assert scene.peek(scene.device, operation, "result") == {"pending": True}
        # the outbox item `central_channel` and the section `central` api 3 of both parties
        seq = ops.outbox.position(scene.executor) + 1
        body = {"url": f"https://archive.example/archive/{seq}", "at": ops.outbox.now(-0.01)}
        assert ops.outbox.statuses(outbox_item(seq, "central_channel", body), device=scene.executor)[0][1] == "ok"
        for device in (scene.executor, scene.device):
            assert ops.fleet.client(device).get(STATE).json()["central"]["api"] == device_state.API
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
