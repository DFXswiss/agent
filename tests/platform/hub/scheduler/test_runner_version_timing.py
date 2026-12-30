"""U-HUB-scheduler (timing, rule E-87, ADR-1191 sections 2 and 6): the calls and statements the minimum runner version
(KONZEPT E-89, ADR-1299) adds or changes, measured each single one at a volume like production's; those the rule
decides answer within the maximum (`BOUNDED`).

The estate: `DEVICES` devices of the scene's organization, all assigned to its workgroup and online, `TASKS` tasks and
`SESSIONS` ended main sessions spread over the devices, and `RESTING` resting main sessions of which the old device
holds its share. Measured (the slowest of `TRIES` calls each): the scheduler's candidates (`load.candidates`, its
`_rows`), `GET /v1/orgs/{org}/devices` (`workgroups.read.org_devices`), `GET /v1/platform/fleet` (`fleet._devices`),
the executors of an operation (`central.store.candidates`, the query of the route of a pre-check and of the routing of a
hand-over), `GET /v1/me/devices`
(`requests.device_list.answer`), the check of a new device request (`requests.store._require_device`), the child
placement's lookup (`placement.below_minimum`), the shared check of the central executors over every device
(`central.store.current`), the monitor work of the old device's resting tasks (`failover.outdated.monitor_work`), the
device state of the old device (`GET /v1/device/state`, also announcing `run.placed`, ADR-1776), a
follow-up prompt to a resting main session on the old device (`POST /v1/tasks/{task}/prompts`) and the pass of the
failover sweep that continues it (`failover.sweep.sweep` with `failover.outdated.sweep`); since RUNNER-NOT-UPDATED also
the version stored on a connection (`runner_version.record`, with `runner_below_since`), the session rows of a task
(`rows.task_sessions`, with `runner_not_updated`) and the cut-off of an event (`events.store.session_device`);
what a production rollout runs on the devices (`release.rollout`, `_rollout_figures`), and the operator's pause route
(`PUT /v1/platform/devices/{device}/pause`, closing and opening in turn).

With `E87_BASE=1` the same estate is measured on a hub from before the rule (the figures "before" of the pull
request): the parts the rule adds are left out there.

The HTTP calls are measured as ADR-1191 section 2 says, at the hub: from the request handed to the application (the
outermost ASGI layer, `HubTime`) to the last byte of the answer handed to the transport, as the other timing tests of
the hub measure theirs. The time at the client holds the test client's own work after the answer - the harness checks
every answer against its contract with a JSON schema, most of the time of the first `GET /v1/me/devices` - so it is
printed next to the figure (`client`), never held to the bound."""

from __future__ import annotations

import importlib
import itertools
import os
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agent_hub.central import store as central
from agent_hub.credentials.eligibility import eligible_device_ids
from agent_hub.crypto.encoding import format_time
from agent_hub.device import runner_version
from agent_hub.events import store as events
from agent_hub.failover import sweep as failover_sweep
from agent_hub.http import maximum
from agent_hub.scheduler import load
from agent_hub.sessions import rows
from tests.platform.hub.conftest import HubDatabase, admin_params
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.fleet_beat import built
from tests.platform.hub.orgs.support import World
from tests.platform.hub.placement.test_placement import grant_operator
from tests.platform.hub.quiet import quiet
from tests.platform.hub.seeding import seeding
from tests.platform.hub.tasks.support import Desk

BASE = os.environ.get("E87_BASE") == "1"
"""Measure a hub from before the rule (module docstring)."""
BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call within the maximum, each single one."""
TRIES = 20
BOUNDED = frozenset(
    {
        "central.candidates",
        "requests.store device check",
        "placement.below_minimum",
        "failover.outdated.due",
        "central.store.current",
        "failover.outdated.monitor_work",
        "GET /v1/me/devices",
        "POST /v1/tasks/{task}/prompts",
        "load.candidates (_rows)",
        "GET /v1/orgs/{org}/devices",
        "GET /v1/platform/fleet",
        "runner_version.record (connect)",
        "runner_version.record (connect, another release)",
        "PUT /v1/platform/devices/{device}/pause",
        "rows.task_sessions",
        "events.store.session_device",
        "release.rollout pause, takeover and reopen",
        "release.rollout runs",
        "release.rollout devices",
    }
)
"""The calls held to the bound here: those the rule adds or whose figure its change decides, and the scheduler's
candidates, `GET /v1/orgs/{org}/devices` and `GET /v1/platform/fleet`, which the rule reads as well. The last two were
over the bound only at the client (102 and 150 ms on a work VM with 4 cores, the harness's check included); at the hub
they took 17 and 35 ms, the candidates 14 ms. The device state of the old device is the known violation V1 of
`docs/platform/hub-call-inventory.md` (53 ms at the hub here): measured for the record, held to the bound by the
repair of that entry (ADR-1191 section 6)."""
DEVICES = 300
TASKS = 100_000
SESSIONS = 500_000
RESTING = 20_000
STEP = 50_000
"""The sessions `_estate` writes per step. Written at once, the estate left 1.0 GB of write-ahead log beside 0.7 GB of
data since every session has its row of `hub.session_figure` (#2866), more than the 1.5 GB a test VM leaves free on the
disk of its database: the server stopped with "No space left on device" (#3004)."""
SEEDED = (
    "hub.principal",
    "hub.device",
    "hub.org_member",
    "hub.wg_device",
    "hub.device_presence",
    "hub.task",
    "hub.session",
)
"""The tables `_estate` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""

V7 = (
    "(lpad(to_hex((extract(epoch FROM clock_timestamp()) * 1000)::bigint), 12, '0') || '7'"
    " || substr(md5(random()::text), 1, 3) || '8' || substr(md5(random()::text), 1, 15))::uuid"
)
"""SQL: a new UUIDv7 (the contracts take no other ID)."""
_DEVICES = f"""
WITH made AS (SELECT {V7} AS id FROM generate_series(1, %(count)s))
, principals AS (INSERT INTO hub.principal (id, kind, created_at) SELECT id, 'device', now() FROM made RETURNING id)
, devices AS (
  INSERT INTO hub.device SELECT (jsonb_populate_record(d, jsonb_build_object('id', p.id,
    'kem_pub', '\\x' || md5(random()::text) || md5(random()::text),
    'sig_pub', '\\x' || md5(random()::text) || md5(random()::text)))).*
  FROM principals p, hub.device d WHERE d.id = %(device)s RETURNING id)
, members AS (
  INSERT INTO hub.org_member SELECT (jsonb_populate_record(m, jsonb_build_object('principal_id', v.id))).*
  FROM devices v, hub.org_member m WHERE m.principal_id = %(device)s RETURNING principal_id)
INSERT INTO hub.wg_device SELECT (jsonb_populate_record(a, jsonb_build_object('device_id', n.principal_id))).*
FROM members n, hub.wg_device a WHERE a.device_id = %(device)s
"""
_PRESENCE = """
INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at)
SELECT d.id, 'test', %(now)s, %(now)s FROM hub.device d
ON CONFLICT (device_id) DO UPDATE SET last_heartbeat_at = EXCLUDED.last_heartbeat_at, disconnected_at = NULL
"""
_TASKS = """
INSERT INTO hub.task (<columns>)
SELECT <values>
FROM hub.task x, generate_series(1, %(count)s) i WHERE x.id = %(task)s
"""
_TASK_VALUES = {"id": V7, "number": "x.number + i", "rank": "x.rank || lpad(i::text, 8, '0') || '1'"}
_SESSIONS = """
WITH t AS (SELECT array_agg(id) AS a FROM hub.task WHERE id <> %(task)s),
  d AS (SELECT array_agg(id) AS a FROM hub.device)
INSERT INTO hub.session (<columns>)
SELECT <values>
FROM hub.session x, t, d, generate_series(1, %(count)s) i
WHERE x.id = %(session)s
"""
_SESSION_VALUES = {
    "id": V7,
    "task_id": "t.a[1 + i %% cardinality(t.a)]",
    "device_id": "d.a[1 + i %% cardinality(d.a)]",
    "state": "%(state)s::text",
    "vm_id": "NULL",
}
"""The copies of the template row `x` with the values above, every other column as the template's. Each copy names
its columns (`_copied`) instead of passing the whole row through `jsonb_populate_record(x, ...)`, the same values: that
round trip of a row of about seventy columns took 0.24 ms per row, 135 s for the 500,000 ended sessions on a 4-CPU
machine, most of the file's time."""


def _copied(connection: Any, statement: str, table: str, values: dict[str, str]) -> str:
    """`statement` with the column list of `hub.<table>` and, per column, its value in `values` or else the template
    row's (`x.<column>`)."""
    names = [
        str(row[0])
        for row in connection.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'hub' AND table_name = %s"
            " ORDER BY ordinal_position",
            (table,),
        ).fetchall()
    ]
    assert set(values) <= set(names), table
    columns = ", ".join(f'"{name}"' for name in names)
    copied = ", ".join(values.get(name, f'x."{name}"') for name in names)
    return statement.replace("<columns>", columns).replace("<values>", copied)


def _slowest(call: Callable[[], object]) -> list[float]:
    """The durations of `TRIES` calls in seconds, each measured on its own (ADR-1191 section 2: every single call); the
    slowest is the figure held to the bound."""
    found = []
    for _ in range(TRIES):
        started = time.perf_counter()
        call()
        found.append(time.perf_counter() - started)
    return found


class HubTime:
    """ADR-1191 section 2 at the hub (as `test_central_transfers_timing.HubTime`): the time of every HTTP request from
    the request handed to the application to the last byte of its answer handed to the transport, in order."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.seconds: list[float] = []

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        begun = time.perf_counter()

        async def timed_send(message: Message) -> None:
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                self.seconds.append(time.perf_counter() - begun)

        await self.app(scope, receive, timed_send)


RELEASES = 1000
"""Stored release requests beside the two of the takeover: years of releases (`release.rollout._older`)."""
_RELEASES = f"""
INSERT INTO hub.release_request (id, request_id, org_id, wg_id, number, base, head, tree, target, seq, text,
  proposal_sig, issued, not_after, state, reason, created_by, created_at, updated_at)
SELECT {V7}, lpad(to_hex(i), 64, '0'), {V7}, {V7}, i, repeat('a', 40), repeat('b', 40), repeat('c', 40), {V7}, i,
  repeat('x', 1024), 'y', %(now)s + i * interval '1 second', %(now)s, 'void', 'expired', {V7}, %(now)s, %(now)s
FROM generate_series(1, %(count)s) i
"""
WAITING_STARTS = 1000
"""Live waiting central work starts spread over the devices for the fleet call (WORK-DISK, `starts.waiting`): far more
than the fleet ever has waiting at once."""
_WAITING_STARTS = """
WITH s AS (SELECT array_agg(id) AS a FROM hub.session WHERE state = 'stopped'),
  d AS (SELECT array_agg(id) AS a FROM hub.device)
INSERT INTO hub.work_start (session_id, ticket, caller, kind, cpus, memory_mib, disk_mib, created_at, expires_at,
  retry_at, reason)
SELECT s.a[1 + i %% cardinality(s.a)], lpad(to_hex(i), 16, '0'), d.a[1 + i %% cardinality(d.a)], 'work', 2, 4096, 30720,
  %(now)s - interval '2 minutes', %(now)s + interval '1 hour', %(now)s, 'disk'
FROM s, d, generate_series(1, %(count)s) i
"""


def _at_hub(hub_time: HubTime, call: Callable[[], object]) -> tuple[list[float], list[float]]:
    """The durations at the hub of `TRIES` calls that make one HTTP request each (the figure held to the bound), and
    their durations at the client (printed only, module docstring)."""
    client: list[float] = []
    hub: list[float] = []
    for _ in range(TRIES):
        before = len(hub_time.seconds)
        started = time.perf_counter()
        call()
        client.append(time.perf_counter() - started)
        assert len(hub_time.seconds) == before + 1, "a measured call makes exactly one request"
        hub.append(hub_time.seconds[-1])
    return hub, client


def _http_figures(
    desk: Desk, fleet: Fleet, task: str, monkeypatch: pytest.MonkeyPatch, figures: dict[str, list[float]]
) -> dict[str, list[float]]:
    """The HTTP calls of the module docstring, measured at the hub into `figures`; their durations at the client, by
    name (printed only)."""
    scene, hub = desk.scene, desk.hub
    browser = scene.writer.browser
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    client: dict[str, list[float]] = {}

    def at_hub(name: str, call: Callable[[], object]) -> None:
        figures[name], client[name] = _at_hub(hub_time, call)

    at_hub("GET /v1/orgs/{org}/devices", lambda: _ok(browser.get(f"/v1/orgs/{desk.org}/devices")))
    # WORK-DISK: live central work starts wait on every device, so the fleet's `work_starts` (`starts.waiting`) counts
    # them for every listed device
    with seeding(hub.pool) as connection:  # the test's own bulk rows, off the hub's timed pool (as `_estate`)
        connection.execute(_WAITING_STARTS, {"now": hub.clock(), "count": WAITING_STARTS})
        connection.execute("ANALYZE hub.work_start")
    if not BASE:
        built(browser)  # the stored answer holds the waiting starts (`agent_hub.platform.fleet_store`)
    at_hub("GET /v1/platform/fleet", lambda: _ok(browser.get("/v1/platform/fleet")))
    waits = browser.get("/v1/platform/fleet").json()["devices"]
    assert sum((device["work_starts"] or {}).get("waiting", 0) for device in waits) == WAITING_STARTS
    # ADR-075 addenda 11 and 12: the operator closes and opens the device in turn, so every call writes
    if not BASE:
        bodies = itertools.cycle(({"paused": True, "reason": "Hardware maintenance"}, {"paused": False}))
        pause = f"/v1/platform/devices/{scene.other_device.id}/pause"
        at_hub("PUT /v1/platform/devices/{device}/pause", lambda: _ok(browser.put(pause, json=next(bodies))))
    at_hub("GET /v1/me/devices", lambda: _ok(browser.get("/v1/me/devices")))
    at_hub("GET /v1/device/state (old device)", lambda: _ok(fleet.client(scene.device).get("/v1/device/state")))
    # the same device announcing the placed test runs (ADR-1776: the section `run_placements`); run on a hub from before
    # them as well, this gives the figure before and after of #1776 for a device that announces them
    desk.execute(
        "UPDATE hub.device SET features = array_append(array_remove(features, 'run.placed'), 'run.placed')"
        " WHERE id = %s",
        scene.device.id,
    )
    at_hub(
        "GET /v1/device/state (old device, run.placed)",
        lambda: _ok(fleet.client(scene.device).get("/v1/device/state")),
    )
    # the number of SQL statements of one device state, deterministic where the figures of a small machine scatter
    statements: list[str] = []
    execute = psycopg.Connection.execute

    def counted(self: psycopg.Connection[Any], query: Any, *args: Any, **kwargs: Any) -> Any:
        statements.append(str(query)[:60])
        return execute(self, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Connection, "execute", counted)
    _ok(fleet.client(scene.device).get("/v1/device/state"))
    monkeypatch.setattr(psycopg.Connection, "execute", execute)
    print(f"E-87 GET /v1/device/state (old device, run.placed): statements={len(statements)}")

    def prompted() -> None:
        hub.clock.advance(1)
        _ok(desk.prompt(scene.writer, task))

    at_hub("POST /v1/tasks/{task}/prompts", prompted)
    return client


def _ok(response: Any) -> None:
    assert response.status_code == 200, response.text


def _estate(desk: Desk, owner: psycopg.Connection[Any]) -> tuple[str, str]:
    """The volume of the module docstring; a task whose main session rests on the scene's device, and its ID. The bulk
    rows go through the test's own owner connection: they are the test's SQL, no statement of the hub, so they never
    run on the hub's timed pool (tests/platform/hub/statement_budget.py)."""
    desk.online(desk.scene.device)
    desk.online(desk.scene.other_device)
    task, session = desk.started()
    desk.walk(session, "vm_assigning", "prompt_delivering", "working", "idle")
    values: dict[str, Any] = {"device": desk.scene.device.id, "task": task, "session": session, "now": desk.hub.clock()}
    connection = owner
    with connection.transaction():
        connection.execute(_DEVICES, {**values, "count": DEVICES})
        connection.execute(_PRESENCE, values)
        connection.execute(_copied(connection, _TASKS, "task", _TASK_VALUES), {**values, "count": TASKS})
    _checkpoint()
    sessions = _copied(connection, _SESSIONS, "session", _SESSION_VALUES)
    _in_steps(connection, sessions, {**values, "state": "stopped"}, SESSIONS)
    _in_steps(connection, sessions, {**values, "state": "idle"}, RESTING)
    connection.execute("ANALYZE hub.device, hub.session, hub.task, hub.wg_device, hub.org_member")
    return task, session


def _in_steps(connection: psycopg.Connection[Any], statement: str, values: dict[str, Any], count: int) -> None:
    """The `count` rows of `statement` (its `generate_series` from 1 to `count`), the same rows in steps of `STEP`, each
    committed and followed by a checkpoint."""
    whole = "generate_series(1, %(count)s)"
    assert statement.count(whole) == 1
    step = statement.replace(whole, "generate_series(%(first)s::integer, %(last)s::integer)")
    for first in range(1, count + 1, STEP):
        connection.execute(step, {**values, "first": first, "last": min(first + STEP - 1, count)})
        _checkpoint()


def _checkpoint() -> None:
    """Let the test server reuse its write-ahead log (`CHECKPOINT` needs its superuser); no setting changes."""
    with psycopg.connect(**admin_params(), autocommit=True) as admin:
        admin.execute("CHECKPOINT")


def _rollout_figures(desk: Desk, now: Any, online: int, figures: dict[str, list[float]]) -> None:
    """What a production rollout runs on the devices (`agent_hub.release.rollout`, ADR-075 addendum 12), each command
    with its statements and its audit row in a transaction of its own that is rolled back, so the estate stays; beside
    `RELEASES` stored release requests. The list is read with every device one of the platform."""
    rollout = importlib.import_module("agent_hub.release.rollout")
    device, commit = UUID(desk.scene.other_device.id), "0" * 40
    older, newer = f"{1:064x}", f"{2:064x}"
    with seeding(desk.hub.pool) as connection:
        connection.execute(_RELEASES, {"now": now, "count": RELEASES})
        connection.execute("ANALYZE hub.release_request")

    def rolled_back(work: Callable[[Any], object]) -> None:
        with desk.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
            work(connection)

    def pause_and_reopen(connection: Any) -> None:
        assert rollout.pause(connection, device, commit, older, now).done
        assert rollout.pause(connection, device, commit, newer, now).done
        assert rollout.reopen(connection, device, commit, newer, now).text.startswith("The device is open")

    # the connection of a runner of another release each time, with the history row it keeps (rule E-66)
    old, commits = UUID(desk.scene.device.id), itertools.cycle(["a" * 40, "b" * 40])
    with desk.hub.pool.connection() as connection:
        figures["runner_version.record (connect, another release)"] = _slowest(
            lambda: runner_version.record(connection, old, runner_version.Reported(None, next(commits)), now)
        )
    figures["release.rollout pause, takeover and reopen"] = _slowest(lambda: rolled_back(pause_and_reopen))
    figures["release.rollout runs"] = _slowest(
        lambda: rolled_back(lambda connection: rollout.runs(connection, device, commit, now, online))
    )
    own = "UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE kind = 'org' RETURNING id"
    with seeding(desk.hub.pool) as connection:
        moved = [row[0] for row in connection.execute(own).fetchall()]
    with desk.hub.pool.connection() as connection:
        assert len(rollout.devices(connection, now, online)) > DEVICES
        figures["release.rollout devices"] = _slowest(lambda: rollout.devices(connection, now, online))
    with seeding(desk.hub.pool) as connection:
        connection.execute(
            "UPDATE hub.device SET kind = 'org', owner_org = %s WHERE id = ANY(%s)", (UUID(desk.org), moved)
        )


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_minimum_runner_version_answers_within_the_maximum_at_production_volume(
    world: World,
    fleet: Fleet,
    migrated_db: HubDatabase,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk = Desk(org_device_scene(world))
    scene, hub = desk.scene, desk.hub
    task, session = _estate(desk, owner)
    quiet(migrated_db, *SEEDED)  # before the first commit on the hub's pool, which else waits for the estate's writes
    grant_operator(desk, fleet, scene.writer)
    device, executor = UUID(scene.device.id), UUID(scene.other_device.id)
    with seeding(hub.pool) as connection:  # the test's own changes of three devices, off the hub's timed pool
        connection.execute(
            "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", (central.HANDOVER, device)
        )
        connection.execute("UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s", (executor,))
        if not BASE:
            # the old device: the scene's device, whose runner named no version
            connection.execute("UPDATE hub.device SET runner_version = NULL WHERE id = %s", (device,))
    monkeypatch.setattr(central, "serving", lambda _connection, _root, _function: [executor])
    monkeypatch.setattr(central, "online", lambda _connection, devices, **_options: list(devices))
    now, online = hub.clock(), hub.config.device_online_seconds
    figures: dict[str, list[float]] = {}
    with hub.pool.connection() as connection:
        figures["load.candidates (_rows)"] = _slowest(lambda: load.candidates(connection, desk.wg, now, online))
        figures["central.candidates"] = _slowest(
            lambda: central.candidates(
                connection,
                device=device,
                wg_id=UUID(desk.wg),
                root_key=hub.config.platform_root_key,
                now=now,
                online_seconds=online,
            )
        )
        # RUNNER-NOT-UPDATED (Review 1 of #1940): the statements that change for the grace and the new reason - the
        # version stored on every connection (`runner_below_since`), the session rows (`runner_not_updated`) and the
        # cut-off of an event of a moved session
        reported = runner_version.Reported(None)
        if BASE:
            figures["runner_version.record (connect)"] = _slowest(
                lambda: runner_version.record(connection, device, reported)
            )
        else:
            figures["runner_version.record (connect)"] = _slowest(
                lambda: runner_version.record(connection, device, reported, now)
            )
        figures["rows.task_sessions"] = _slowest(lambda: rows.task_sessions(connection, task, 50))
        header = {"session": session, "task": task, "scope_id": desk.wg, "kind": "message", "ts": format_time(now)}
        figures["events.store.session_device"] = _slowest(lambda: events.session_device(connection, header))
        user = UUID(scene.writer.id)
        if BASE:
            figures["requests.store device check"] = _slowest(lambda: device in eligible_device_ids(connection, user))
        else:
            store = importlib.import_module("agent_hub.requests.store")
            placement = importlib.import_module("agent_hub.operations.placement")
            figures["requests.store device check"] = _slowest(
                lambda: store._require_device(connection, user, executor, follows=False)
            )
            figures["placement.below_minimum"] = _slowest(lambda: placement.below_minimum(connection, device))
            outdated = importlib.import_module("agent_hub.failover.outdated")
            figures["failover.outdated.due"] = _slowest(lambda: outdated.due(connection, {str(device)}, now))
            # the shared check of the central executors over every device of the estate (`serving`, `online`)
            every = [UUID(str(row[0])) for row in connection.execute("SELECT id FROM hub.device").fetchall()]
            figures["central.store.current"] = _slowest(lambda: central.current(connection, every))
            # the monitor work of every task with a resting main session on the old device (`due`, `_pending`)
            resting = [
                UUID(str(row[0]))
                for row in connection.execute(
                    "SELECT DISTINCT task_id FROM hub.session WHERE device_id = %s AND depth = 0"
                    " AND state IN ('idle', 'suspended')",
                    (device,),
                ).fetchall()
            ]
            figures["failover.outdated.monitor_work"] = _slowest(
                lambda: outdated.monitor_work(connection, resting, now)
            )
    if not BASE:
        _rollout_figures(desk, now, online, figures)
    client = _http_figures(desk, fleet, task, monkeypatch, figures)
    started = time.perf_counter()
    failover_sweep.sweep(hub.app.state.hub)
    figures["failover sweep pass (job)"] = [time.perf_counter() - started]
    label = "E-87 before" if BASE else "E-87"
    # the slowest call (the figure held to the bound), then every call of the figure in milliseconds
    print(
        "\n".join(
            f"{label} {name}: {max(found) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in found]}"
            + (
                ""
                if name not in client
                else f"; client {max(client[name]) * 1000:.1f} ms, every call ms"
                f" {[round(value * 1000, 1) for value in client[name]]}"
            )
            for name, found in figures.items()
        )
    )
    calls = {name: max(found) for name, found in figures.items() if name in BOUNDED}
    assert all(seconds < BOUND for seconds in calls.values()), figures
