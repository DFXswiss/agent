"""U-HUB-operations-timing (rule E-87, ADR-1191 sections 2 and 6): `remote_children` of `GET /v1/device/state`
(`agent_hub.operations.remote.listing`, ADR-631 section 7) and the whole request answer within the maximum each, every
single call, the cold first one included, for a device that ran `ENDED` sessions before (most of them main sessions,
every third a child its parent placed on another device, all ended hours ago), while `LIVE_ELSEWHERE` children of other
devices' parents run and as many ended within the hour on the whole hub. The device itself lists its one live child
placed elsewhere and `OWN_RECENT` children that ended within the hour (`remote.RECENT`). It also runs `RESTING`
`suspended` children with sessions below them on other devices, beside the ended jobs of every child of the history, so
each device state reads what rests and what runs around them (`agent_hub.operations.resting`).

The statement is measured on one connection of the hub's pool, so psycopg prepares it after its first runs, and once
more on a connection with `plan_cache_mode = force_generic_plan`: the generic plan a prepared statement may keep. Its
plan reads `session_remote_child`, no table scan of `hub.session` and no parallel workers. The request is measured at
the hub (`Timer` around the app's whole ASGI stack, ADR-1191 section 2). The answer is held to the join the statement
ran before (`FORMER`): the same children, in the same order, with the same parents and states.

The device's session list of the device state (`agent_hub.sessions.device_state.provide`, V1 of
`docs/platform/hub-call-inventory.md`) is held the same way: its two reads (`agent_hub.device.state.LIVE_SQL`,
`SESSIONS_SQL`) on every call in the prepared and in the generic plan, no parallel workers and no compilation (JIT) in
their executed plans, the live sessions read by `session_device_open`, and its rows equal to the one statement it ran
before, which took 90 to 150 ms here for one row (a parallel plan and its JIT, from an estimate of the device's
history). The former statements and the counts of the volume are the test's own (`_reference`): only their rows count,
so they run without parallel workers and JIT; every statement of the hub runs as the served hub runs it.

`CLIENTS` clients of the device ask for its state at the same time from the hub's first request on, on the pools of the
served hub (`hub_pool`): every single request within the maximum, the cold first ones included. Nothing here hides a
call. Before its first request each test prepares the connections of the device calls with the function the served hub
calls at its start, before it listens (`_started`): here after the seed, since the served hub starts on a database that
has its rows. So the first request is the first one after a start of the served hub.

The "before" figures of ADR-1191 section 6 come from this same file on the base branch's source, run with
`AGENT_HUB_E87_BEFORE=1` (`BEFORE`): only the check of the plan, which names the index of this change, is left out
there. CI never sets the variable. The figures are printed (`pytest -s`).

The maximum is the measurement's (ADR-3753): the tests marked `timing` hold it. The plans and the rows are
proved in every run beside `PLANNED_ENDED` ended sessions, with the planner's thresholds lowered in proportion
(`PLANNER`) and every table of the hub analyzed (`_vacuumed`). The plans of the statements of a replaced start are
read in every run as well, beside all `ENDED` sessions."""

from __future__ import annotations

import gc
import json
import os
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any, cast
from uuid import UUID

import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub.db.pool import HubPool, open_served_pool
from agent_hub.device import rehearsal
from agent_hub.device.state import LIVE_SQL
from agent_hub.failover import watchdog
from agent_hub.http import maximum
from agent_hub.operations import remote, resting
from agent_hub.sessions import child_retry, device_state
from tests.platform.hub import statement_budget
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.test_program_limits_timing import clone
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_remote_children import _remote_child, _third
from tests.platform.hub.quiet import quiet

CLIENTS = 8
"""Devices' clients that ask for the device state at the same time
(`test_the_device_state_answers_within_the_maximum_for_concurrent_clients`), each with its own connection,
signature and nonces."""
SERVED, LIFETIME = 25.0, 10.0
"""Seconds `CLIENTS` devices ask without a pause, and the age at which the pool replaces a connection meanwhile
(`test_the_device_state_answers_within_the_maximum_while_connections_are_replaced`; the served hub's pool: an hour)."""


@pytest.fixture
def hub_pool(migrated_db: HubDatabase) -> Iterator[HubPool]:
    """The served hub's pools as `agent_hub.app` opens them (`open_served_pool`), not the smaller pool of the other hub
    tests, so the requests here wait as they do in production."""
    pool = open_served_pool(parse_connection_string(migrated_db.writer_url))
    try:
        yield pool
    finally:
        pool.close()


BEFORE = os.environ.get("AGENT_HUB_E87_BEFORE") == "1"
"""The run on the base branch's source (module docstring); never set in CI."""
BOUND = maximum.of_seconds("GET /v1/device/state")
"""ADR-1191 section 1: every call within the maximum, each single one."""
TRIES = 20
ENDED = 300_000
"""Sessions the measured device ran before, all ended two hours ago or earlier (E-66: never deleted); every third one a
child of the session before it, placed on the other device."""
TASKS = 30_000
"""Their tasks."""
LIVE_ELSEWHERE = 2_000
"""Running children on the whole hub whose parents run on the other device (none of the measured device's); as many
children of such parents ended within the hour."""
LIVE_INDEXES = frozenset({"session_device_open"})
"""The partial index of `hub.session` over the device's sessions that have not ended (`WHERE state NOT IN ('stopped',
'failed')`, hub migration `20261221143853_session_device_open`): the first read of the device's session list uses it,
never the index of every live session of the hub."""
OWN_RECENT = 50
"""Children of the measured device's ended sessions, placed on the other device, that ended within the hour: listed."""
PLANNED_ENDED, PLANNED_TASKS, PLANNED_ELSEWHERE = 20_000, 2_000, 200
"""`ENDED`, `TASKS` and `LIVE_ELSEWHERE` of the test of every run."""
RESTING = 40
"""`suspended` children on the measured device whose parent rests on the other one, each with a chain of two sessions
below it on two other devices; below every second one a job runs (`_RESTING`, `hub.child_jobs`)."""
PLANNED_RESTING = 2
"""`RESTING` of the test of every run."""
JIT_ABOVE = 3_000
PLANNER = {
    "max_parallel_workers_per_gather": "2",
    "min_parallel_table_scan_size": "0",
    "parallel_setup_cost": "100",
    "jit_above_cost": str(JIT_ABOVE),
}
"""The planner's thresholds for parallel workers and compilation (JIT) at that volume: the statement the session list
ran before crosses both, as it does beside `ENDED` sessions at the server's own values, so a plan without them says
something there too. The former statement costs about 6,200 there, the statements of the hub at most 1,000."""


def _v7(text: str) -> str:
    """The SQL of a UUIDv7-shaped ID derived from the SQL text expression `text` (its md5 with the version nibble 7 and
    the variant 8): the contracts of the device state take only UUIDv7 IDs."""
    digest = f"md5({text})"
    return f"(substr({digest}, 1, 12) || '7' || substr({digest}, 14, 3) || '8' || substr({digest}, 18, 15))::uuid"


_TASK = {"id": _v7("'task' || i"), "number": "NULL", "rank": "NULL"}
"""A task of its own; the hub's triggers number and rank it."""
_ENDED = {
    "id": _v7("'ended' || i"),
    "task_id": _v7("'task' || (1 + ((i + 2) / 3) %% %(tasks)s)"),
    "depth": "CASE WHEN i %% 3 = 0 THEN 1 ELSE 0 END",
    "parent_session_id": "CASE WHEN i %% 3 = 0 THEN " + _v7("'ended' || (i - 1)") + " END",
    "device_id": "CASE WHEN i %% 3 = 0 THEN %(other)s::uuid ELSE t.device_id END",
    "vm_id": "NULL",
    "state": "'stopped'",
    "created_at": "%(now)s - interval '2 hours' - i * interval '1 second'",
    "ended_at": "%(now)s - interval '2 hours' - i * interval '1 second' + interval '1 minute'",
}
"""The device's history: a main session on it, or (every third) a child of the session before, on the other device."""
_ELSEWHERE = {
    "id": _v7("'elsewhere' || i"),
    "task_id": _v7("'task' || (1 + ((i + 1) / 2) %% %(tasks)s)"),
    "depth": "CASE WHEN i %% 2 = 0 THEN 1 ELSE 0 END",
    "parent_session_id": "CASE WHEN i %% 2 = 0 THEN " + _v7("'elsewhere' || (i - 1)") + " END",
    "device_id": "CASE WHEN i %% 2 = 0 THEN %(third)s::uuid ELSE %(other)s::uuid END",
    "vm_id": "NULL",
    "state": "CASE WHEN i %% 4 = 2 THEN 'stopped' ELSE 'working' END",
    "created_at": "%(now)s - interval '50 minutes' - i * interval '1 millisecond'",
    "ended_at": "CASE WHEN i %% 4 = 2 THEN %(now)s - interval '30 minutes' + i * interval '1 millisecond' END",
}
"""Other devices' work: a running main session on the other device and its child on the third device, every second
child ended within the hour."""
_OWN = {
    "id": _v7("'own' || i"),
    "task_id": _v7("'task' || (1 + ((i + 1) / 2) %% %(tasks)s)"),
    "depth": "CASE WHEN i %% 2 = 0 THEN 1 ELSE 0 END",
    "parent_session_id": "CASE WHEN i %% 2 = 0 THEN " + _v7("'own' || (i - 1)") + " END",
    "device_id": "CASE WHEN i %% 2 = 0 THEN %(other)s::uuid ELSE t.device_id END",
    "vm_id": "NULL",
    "state": "'stopped'",
    "created_at": "%(now)s - interval '3 hours' + i * interval '1 second'",
    "ended_at": "CASE WHEN i %% 2 = 0 THEN %(now)s - interval '40 minutes' + i * interval '1 second'"
    " ELSE %(now)s - interval '2 hours' END",
}
"""The measured device's recent children: an ended main session on the device and its child on the other device that
ended within the hour."""
_RESTING = {
    "id": _v7("'resting' || i"),
    "task_id": _v7("'task' || (1 + (%(tasks)s / 2 + (i + 3) / 4) %% %(tasks)s)"),
    "depth": "(i + 3) %% 4",
    "parent_session_id": "CASE WHEN i %% 4 <> 1 THEN " + _v7("'resting' || (i - 1)") + " END",
    "device_id": "CASE i %% 4 WHEN 2 THEN t.device_id WHEN 0 THEN %(third)s::uuid ELSE %(other)s::uuid END",
    "vm_id": "NULL",
    "state": "'suspended'",
    "created_at": "%(now)s - interval '20 minutes' + i * interval '1 millisecond'",
}
"""A resting chain of four sessions in a task of its own: the main session on the other device, its child on the
measured device, and below that one session on the other and one on the third device."""
_RAN = (
    "INSERT INTO hub.child_jobs (id, session_id, reported_at, ended_at) SELECT "
    + _v7("'ran' || i")
    + ", "
    + _v7("'ended' || i")
    + ", %(now)s - interval '3 hours', %(now)s - interval '2 hours' FROM generate_series(3, %(ended)s, 3) i"
)
"""A job that ended, of every child of the device's history: the hub keeps its row (E-66)."""
_RUNS = (
    "INSERT INTO hub.child_jobs (id, session_id, reported_at) SELECT "
    + _v7("'runs' || i")
    + ", "
    + _v7("'resting' || i")
    + ", %(now)s FROM generate_series(8, 4 * %(resting)s, 8) i"
)
"""A running job of the lowest session of every second resting chain."""
FORMER = (
    "SELECT c.id::text, c.parent_session_id::text, c.state"
    " FROM hub.session c JOIN hub.session p ON p.id = c.parent_session_id"
    f" WHERE p.device_id = %s AND {remote.ELSEWHERE} AND (c.ended_at IS NULL OR c.ended_at > %s)"
    " ORDER BY c.created_at, c.id"
)
"""The children the statement listed before this change (the join over the device's sessions), with their parents and
states, the reference of the answer."""


def _vacuumed(database: HubDatabase) -> None:
    """The statistics and the visibility map the plans need, for the test of every run: the part of `quiet` that waits
    for nothing. How long an autovacuum worker runs says nothing about a plan."""
    with database.admin() as admin:
        admin.execute("VACUUM (ANALYZE, PARALLEL 0) hub.task, hub.session")
        admin.execute("ANALYZE")  # the small tables too: a cost with their guessed sizes moves with autovacuum


def _seed(ops: Ops, ended: int, tasks: int, elsewhere: int, resting_children: int = 0) -> tuple[Ops, str]:
    """`ended` sessions of the device's history in `tasks` tasks, `elsewhere` running children of other devices and
    `resting_children` resting ones of the device, if any beside the ended jobs of the history (module docstring; none
    for `test_instruction_push_timing.py`), around a parent on the measured device whose live
    child runs on the other device; its bulk inserts are the test's own SQL, reported with the test
    (`tests/platform/hub/statement_budget.py`). Returns the scene and the live child."""
    with statement_budget.fixture_setup("seeded"):
        task, parent, _request, child = _remote_child(ops)
        third = _third(ops)
        values = {
            "now": ops.hub.clock(),
            "tasks": tasks,
            "other": ops.scene.other_device.id,
            "third": third.id,
        }
        with ops.hub.pool.connection() as connection, connection.transaction():
            clone(connection, "task", task, tasks, _TASK)
            clone(connection, "session", parent, ended, _ENDED, **values)
            clone(connection, "session", parent, 4 * elsewhere, _ELSEWHERE, **values)
            clone(connection, "session", parent, 2 * OWN_RECENT, _OWN, **values)
            if resting_children:
                clone(connection, "session", parent, 4 * resting_children, _RESTING, **values)
                connection.execute(_RAN, {"now": values["now"], "ended": ended})
                connection.execute(_RUNS, {"now": values["now"], "resting": resting_children})
    return ops, child


@pytest.fixture
def seeded(ops: Ops, migrated_db: HubDatabase) -> tuple[Ops, str]:
    """The volume the bound is measured beside and the plans of a replaced start are read beside."""
    scene = _seed(ops, ENDED, TASKS, LIVE_ELSEWHERE, RESTING)
    with statement_budget.fixture_setup("seeded"):
        quiet(migrated_db, "hub.task", "hub.session", "hub.child_jobs")
    return scene


@pytest.fixture
def planned(ops: Ops, migrated_db: HubDatabase) -> tuple[Ops, str]:
    """The volume the plans are read beside in every run."""
    scene = _seed(ops, PLANNED_ENDED, PLANNED_TASKS, PLANNED_ELSEWHERE, PLANNED_RESTING)
    with statement_budget.fixture_setup("planned"):
        _vacuumed(migrated_db)
    return scene


@pytest.fixture
def former_session_list(seeded: tuple[Ops, str]) -> list[float]:
    """For the record, outside the pass condition: the former one statement of the device's session list at the
    hub's normal settings (the plan with parallel workers and JIT it chooses from its estimate), five calls, timed in
    this fixture's setup, where the statement budget reports a statement over the maximum instead of failing the test.
    Empty on the base branch's source (`BEFORE`), which runs that statement in the route itself."""
    ops, _child = seeded
    if BEFORE:
        return []
    former = device_state.SESSIONS_SQL.replace("s.id = ANY(%s::uuid[]) AND ", "")
    found = []
    with statement_budget.fixture_setup("former_session_list"), ops.hub.pool.connection() as connection:
        for _ in range(5):
            started = time.perf_counter()
            connection.execute(former, (device_state.LOGS_READ_OUTCOME, UUID(ops.device.id))).fetchall()
            found.append(time.perf_counter() - started)
    return found


def _calls(call: Callable[[], object]) -> list[float]:
    """The duration of each of `TRIES` calls in seconds, each on its own (ADR-1191 section 2: every single call)."""
    found = []
    for _ in range(TRIES):
        started = time.perf_counter()
        call()
        found.append(time.perf_counter() - started)
    return found


def _started(ops: Ops, pool: HubPool) -> None:
    """The start of the served hub before it listens (`agent_hub.app`): its own function prepares the connections of the
    device calls (`agent_hub.device.rehearsal.prepare`). Printed: what it prepared."""
    print(f"\nE-87 the start: {rehearsal.prepare(pool, ops.hub.config, ops.hub.clock)}")


def _nodes(node: dict[str, Any]) -> list[dict[str, Any]]:
    """`node` of a JSON plan and every node below it."""
    return [node, *(found for child in node.get("Plans", []) for found in _nodes(child))]


def _entered(node: dict[str, Any]) -> str:
    """The condition a scan enters its index by; a condition judged row by row along the index (`Filter`) is none."""
    return str(node.get("Index Cond", ""))


def _reference(ops: Ops, sql: str, *params: Any) -> list[tuple[Any, ...]]:
    """The rows of a statement of the test itself - a count of the volume, or a former statement whose result the
    answers are compared with - never one of the hub's: only its result counts, not its plan, so it runs without
    parallel workers and compilation (JIT), which made the former statements take over the maximum on their own."""
    with ops.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL jit = off")
        connection.execute("SET LOCAL max_parallel_workers_per_gather = 0")
        return [tuple(row) for row in connection.execute(sql, params).fetchall()]


def _resting_children(ops: Ops) -> list[str]:
    """The `suspended` children the measured device runs (`_RESTING`)."""
    found = _reference(
        ops, "SELECT id::text FROM hub.session WHERE device_id = %s AND state = 'suspended'", UUID(ops.device.id)
    )
    return sorted(str(row[0]) for row in found)


def _named(answer: dict[str, Any], field: str) -> list[str]:
    """The sessions of a device state that carry `field`."""
    return sorted(item["session_id"] for item in answer["sessions"] if item.get(field) is True)


def _analyzed(connection: Any, sql: str, params: tuple[Any, ...]) -> dict[str, Any]:
    """The executed plan of `sql` (`EXPLAIN (ANALYZE, FORMAT JSON)`): its top object, with `JIT` when it compiled."""
    [(plan,)] = connection.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {sql}", params).fetchall()
    return cast(dict[str, Any], (json.loads(plan) if isinstance(plan, str) else plan)[0])


@contextmanager
def _planned_with(connection: Any, planner: Mapping[str, str]) -> Iterator[None]:
    """The settings `planner` on a connection of the pool, which gets it back without them."""
    for name, value in planner.items():
        connection.execute(f"SET {name} = {value}")
    yield
    for name in planner:
        connection.execute(f"RESET {name}")


def _session_list(ops: Ops, device: UUID, figures: dict[str, list[float]], planner: Mapping[str, str]) -> None:
    """The device's session list of the device state (`device_state.provide`, V1): its two reads timed on every call,
    in the plan psycopg prepares and in the generic plan, no parallel workers and no compilation (JIT) in either read,
    the live sessions read by `session_device_open`, and the rows equal to the one statement it ran before."""
    outcome = device_state.LOGS_READ_OUTCOME
    former = device_state.SESSIONS_SQL.replace("s.id = ANY(%s::uuid[]) AND ", "")
    assert former != device_state.SESSIONS_SQL
    expected = _reference(ops, former, outcome, device)
    with ops.hub.pool.connection() as connection, _planned_with(connection, planner):
        assert expected, "the device lists its live session"
        for mode in ("auto", "force_generic_plan"):
            connection.execute(f"SET plan_cache_mode = {mode}")
            suffix = "" if mode == "auto" else " (generic plan)"
            live: list[list[Any]] = []
            rows: list[list[Any]] = []

            def read_live(into: list[list[Any]] = live) -> None:
                into.append([row[0] for row in connection.execute(LIVE_SQL, (device,)).fetchall()])

            def read_rows(into: list[list[Any]] = rows, ids: list[list[Any]] = live) -> None:
                into.append(connection.execute(device_state.SESSIONS_SQL, (outcome, ids[-1], device)).fetchall())

            figures[f"device_state live sessions{suffix}"] = _calls(read_live)
            figures[f"device_state session rows{suffix}"] = _calls(read_rows)
            assert all(found == expected for found in rows), (rows[0], expected)
        connection.execute("RESET plan_cache_mode")
        for sql, params in (
            (LIVE_SQL, (device,)),
            (device_state.SESSIONS_SQL, (outcome, live[-1], device)),
        ):
            top = _analyzed(connection, sql, params)
            nodes = _nodes(top["Plan"])
            assert not any(node["Node Type"].startswith("Gather") for node in nodes), nodes
            assert "JIT" not in top, top["JIT"]
            scans = [node for node in nodes if node.get("Relation Name") == "session" and "Seq" in node["Node Type"]]
            assert scans == [], nodes  # no table scan of `hub.session`, parallel or not
        live_plan = _nodes(_analyzed(connection, LIVE_SQL, (device,))["Plan"])
        # by a partial index of the sessions that have not ended: bounded by live sessions, never the device's history,
        # and entered by the device: without that key the index is walked through every device's live sessions
        entered = [_entered(node) for node in live_plan if node.get("Index Name") in LIVE_INDEXES]
        assert len(entered) == 1, live_plan
        assert "(device_id = " in entered[0], live_plan


def _children(
    ops: Ops, child: str, figures: dict[str, list[float]], planner: Mapping[str, str]
) -> list[tuple[Any, ...]]:
    """The children the device lists, as the join listed them before (`FORMER`), from their index in the plan of a
    single run and in the generic plan, and the device's session list (`_session_list`); the children."""
    device, now = UUID(ops.device.id), ops.hub.clock()
    expected = _reference(ops, FORMER, device, now - remote.RECENT)
    # the session below each resting child runs on the other device, so the device lists it as well
    assert len(expected) == 1 + OWN_RECENT + len(_resting_children(ops)), expected
    assert child in {row[0] for row in expected}
    with ops.hub.pool.connection() as connection, _planned_with(connection, planner):
        found: list[list[dict[str, Any]]] = []
        figures["remote.listing"] = _calls(lambda: found.append(remote.listing(connection, device, now)))
        if not BEFORE:  # the plan names the index of this change
            params = {
                "instruct": remote.INSTRUCT,
                "max": remote.LIST_MAX,
                "since": now - remote.RECENT,
                "until": remote.UNTIL,
                "device": device,
            }
            [(plan,)] = connection.execute(f"EXPLAIN (FORMAT JSON) {remote.LISTING_SQL}", params).fetchall()
            nodes = _nodes((json.loads(plan) if isinstance(plan, str) else plan)[0]["Plan"])
            scans = [
                node for node in nodes if node["Node Type"] == "Seq Scan" and node.get("Relation Name") == "session"
            ]
            assert scans == [], nodes
            assert not any(node["Node Type"].startswith("Gather") for node in nodes), nodes  # no worker start
            # the children without an end and those that ended within the window, each a range of the device's own
            ranges = [_entered(node) for node in nodes if node.get("Index Name") == "session_remote_child"]
            assert len(ranges) == 2, nodes
            assert all("(parent_device_id = " in entered for entered in ranges), nodes
            [running] = [entered for entered in ranges if "(ended_at IS NULL)" in entered]
            [recent] = [entered for entered in ranges if entered != running]
            assert "(ended_at > " in recent, nodes
            assert "(ended_at <= " in recent, nodes
    with ops.hub.pool.connection() as generic, _planned_with(generic, planner):
        generic.execute("SET plan_cache_mode = force_generic_plan")
        figures["remote.listing (generic plan)"] = _calls(lambda: found.append(remote.listing(generic, device, now)))
        generic.execute("RESET plan_cache_mode")
    if not BEFORE:  # the two reads of the device's session list (`device_state.provide`) are of this change
        _session_list(ops, device, figures, planner)
    for answer in found:
        assert [(item["session_id"], item["parent_session_id"], item["state"]) for item in answer] == expected
    return expected


def test_the_children_and_the_sessions_of_a_device_are_read_by_their_indexes_and_as_before(
    planned: tuple[Ops, str],
) -> None:
    ops, child = planned
    former = device_state.SESSIONS_SQL.replace("s.id = ANY(%s::uuid[]) AND ", "")
    with ops.hub.pool.connection() as connection, _planned_with(connection, PLANNER):
        plan = _analyzed(connection, former, (device_state.LOGS_READ_OUTCOME, UUID(ops.device.id)))["Plan"]
    assert any(node["Node Type"].startswith("Gather") for node in _nodes(plan)), plan
    assert plan["Total Cost"] > JIT_ABOVE, plan
    expected = _children(ops, child, {}, PLANNER)
    response = ops.fleet.client(ops.device).get("/v1/device/state")
    assert response.status_code == 200, response.text
    assert [item["session_id"] for item in response.json()["remote_children"]] == [row[0] for row in expected]


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_remote_children_and_the_device_state_answer_within_the_maximum_beside_a_long_history(
    seeded: tuple[Ops, str], hub_pool: HubPool, monkeypatch: pytest.MonkeyPatch, former_session_list: list[float]
) -> None:
    ops, child = seeded
    print(
        "\nE-87 the former session list (for the record, not held): every call ms"
        f" {[round(value * 1000, 1) for value in former_session_list]}"
    )
    device = UUID(ops.device.id)
    [(sessions,)] = _reference(ops, "SELECT count(*) FROM hub.session")
    [(on_device,)] = _reference(
        ops,
        "SELECT count(*) FROM hub.session c LEFT JOIN hub.session p ON p.id = c.parent_session_id"
        " WHERE c.device_id = %s OR p.device_id = %s",
        device,
        device,
    )
    figures: dict[str, list[float]] = {}
    expected = _children(ops, child, figures, {})
    timer = Timer(ops.hub.app.middleware_stack)
    monkeypatch.setattr(ops.hub.app, "middleware_stack", timer)
    client = ops.fleet.client(ops.device)
    listed: list[Any] = []
    named: list[tuple[list[str], list[str]]] = []

    def state() -> None:
        response = client.get("/v1/device/state")
        assert response.status_code == 200, response.text
        listed.append(response.json()["remote_children"])
        named.append((_named(response.json(), "jobs_below"), _named(response.json(), "parent_rests")))

    _started(ops, hub_pool)
    gc.collect()
    for _ in range(TRIES):
        state()
    figures["GET /v1/device/state"] = list(timer.seen)
    assert len(figures["GET /v1/device/state"]) == TRIES, figures  # every call, the cold first one included
    assert all([item["session_id"] for item in answer] == [row[0] for row in expected] for answer in listed)
    # every answer read what runs below the resting children (`resting.JOBS_BELOW_SQL`) and whose parents rest
    for busy, rests in named:
        assert (len(busy), len(rests)) == (RESTING // 2, RESTING // 2)
        assert sorted([*busy, *rests]) == _resting_children(ops)
    print(
        f"\nV1 remote_children: {sessions} sessions, {on_device} of them on the device or children of its sessions,"
        f" {len(expected)} listed"
        + "".join(
            f"\nE-87 {name}: {max(values) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in values]}"
            for name, values in figures.items()
        )
    )
    assert all(max(values) < BOUND for values in figures.values()), figures


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_device_state_answers_within_the_maximum_for_concurrent_clients(
    seeded: tuple[Ops, str], hub_pool: HubPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`CLIENTS` clients of the device ask for its state at the same time, `TRIES` times each, from the hub's first
    request on: every single request at the hub (ADR-1191 section 2: its wait for a worker thread, a pool connection
    and the database included) within the maximum, the cold first ones included, and every answer the same."""
    ops, _child = seeded
    timer = Timer(ops.hub.app.middleware_stack)
    monkeypatch.setattr(ops.hub.app, "middleware_stack", timer)
    clients = [ops.fleet.client(ops.device) for _ in range(CLIENTS)]
    answers: list[Any] = []
    failures: list[str] = []
    start = threading.Barrier(CLIENTS)

    def run(client: Any) -> None:
        start.wait()
        for _ in range(TRIES):
            response = client.get("/v1/device/state")
            if response.status_code != 200:
                failures.append(response.text)
                return
            body = response.json()
            answers.append((body["sessions"], body["remote_children"]))

    threads = [threading.Thread(target=run, args=(client,)) for client in clients]
    _started(ops, hub_pool)
    gc.collect()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    seen = list(timer.seen)
    print(
        f"\nE-87 GET /v1/device/state, {CLIENTS} clients at once: worst {max(seen) * 1000:.1f} ms,"
        f" {sum(value >= BOUND for value in seen)} of {len(seen)} over the maximum;"
        f" every call ms {[round(value * 1000, 1) for value in seen]}"
    )
    assert failures == [], failures
    assert len(seen) == CLIENTS * TRIES, len(seen)  # every request, the cold first ones included
    assert all(answer == answers[0] for answer in answers)
    assert max(seen) < BOUND, sorted(seen)[-10:]


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_device_state_answers_within_the_maximum_for_concurrent_devices(
    seeded: tuple[Ops, str], hub_pool: HubPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`CLIENTS` distinct devices of the workgroup - the measured one with its history and `CLIENTS - 1` enrolled
    devices of their own identity - ask for their state at the same time, `TRIES` times each, from the hub's first
    request on: no two requests share a read (`agent_hub.device.routes._coalesced_state` joins only one device's
    requests), and every single request at the hub stays within the maximum, the cold first ones included."""
    ops, _child = seeded
    devices = [ops.device, *(_third(ops) for _ in range(CLIENTS - 1))]
    assert len({device.id for device in devices}) == CLIENTS
    timer = Timer(ops.hub.app.middleware_stack)
    monkeypatch.setattr(ops.hub.app, "middleware_stack", timer)
    clients = [ops.fleet.client(device) for device in devices]
    failures: list[str] = []
    start = threading.Barrier(CLIENTS)

    def run(client: Any) -> None:
        start.wait()
        for _ in range(TRIES):
            response = client.get("/v1/device/state")
            if response.status_code != 200:
                failures.append(response.text)
                return

    threads = [threading.Thread(target=run, args=(client,)) for client in clients]
    _started(ops, hub_pool)
    gc.collect()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    seen = list(timer.seen)
    print(
        f"\nE-87 GET /v1/device/state, {CLIENTS} devices at once: worst {max(seen) * 1000:.1f} ms,"
        f" {sum(value >= BOUND for value in seen)} of {len(seen)} over the maximum;"
        f" every call ms {[round(value * 1000, 1) for value in seen]}"
    )
    assert failures == [], failures
    assert len(seen) == CLIENTS * TRIES, len(seen)
    assert max(seen) < BOUND, sorted(seen)[-10:]


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_device_state_answers_within_the_maximum_while_connections_are_replaced(
    seeded: tuple[Ops, str], hub_pool: HubPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`CLIENTS` distinct devices ask for their state without a pause for `SERVED` seconds, while the pool replaces
    every connection of the device lane that is `LIFETIME` seconds old by a new one, whose statements are prepared
    before it is lent (`agent_hub.device.rehearsal.renew`): every single request at the hub within the maximum."""
    ops, _child = seeded
    clients = [ops.fleet.client(device) for device in (ops.device, *(_third(ops) for _ in range(CLIENTS - 1)))]
    timer = Timer(ops.hub.app.middleware_stack)
    monkeypatch.setattr(ops.hub.app, "middleware_stack", timer)
    failures: list[str] = []
    start = threading.Barrier(CLIENTS)

    def run(client: Any) -> None:
        start.wait()
        ends = time.monotonic() + SERVED
        while time.monotonic() < ends:
            response = client.get("/v1/device/state")
            if response.status_code != 200:
                failures.append(response.text)
                return

    def backends() -> set[int]:
        with hub_pool.lane(30.0) as connections:
            return {connection.info.backend_pid for connection in connections}

    threads = [threading.Thread(target=run, args=(client,)) for client in clients]
    _started(ops, hub_pool)
    hub_pool.max_lifetime = LIFETIME  # of every connection the pool opens from now on
    with hub_pool.lane(30.0) as connections:
        for connection in connections:
            hub_pool._set_connection_expiry_date(connection)
    before = backends()
    gc.collect()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    seen = list(timer.seen)
    print(
        f"\nE-87 GET /v1/device/state, {CLIENTS} devices for {SERVED:.0f} s, connections replaced after"
        f" {LIFETIME:.0f} s: worst {max(seen) * 1000:.1f} ms, {sum(value >= BOUND for value in seen)} of {len(seen)}"
        " over the maximum"
    )
    assert failures == [], failures
    assert len(before) == hub_pool.max_size
    assert before & backends() == set()  # every one was replaced
    assert max(seen) < BOUND, sorted(seen)[-10:]


@pytest.mark.timeout(900)
def test_the_statements_of_a_replaced_start_read_by_keys(seeded: tuple[Ops, str], hub_pool: HubPool) -> None:
    """ADR-2928: what the watchdog reads before its locks, the reason a waiting child keeps and the children the hub
    placed itself, each by the primary keys of the rows it names, never by a scan of the sessions, beside the hub's
    whole history. The two reads about the resting children of a device state likewise, and by no scan of the jobs."""
    ops, child = seeded
    session = UUID(child)
    at_rest = [UUID(one) for one in _resting_children(ops)]
    [(task,)] = _reference(ops, "SELECT task_id FROM hub.session WHERE id = %s", session)
    recent = [
        str(row[0]) for row in _reference(ops, "SELECT id FROM hub.session ORDER BY created_at DESC LIMIT %s", 200)
    ]
    statements: dict[str, tuple[str, tuple[Any, ...]]] = {
        "watchdog.PLACED_SQL": (watchdog.PLACED_SQL, (session,)),
        "watchdog.TASK_SQL": (watchdog.TASK_SQL, (task,)),
        "child_retry.UNJUDGED_SQL": (child_retry.UNJUDGED_SQL, (session,)),
        "child_retry.KEEP_REASON_SQL": (child_retry.KEEP_REASON_SQL, ("load_unknown", session, "load_unknown")),
        "remote.HANDED_SQL": (remote.HANDED_SQL, (recent,)),
        # of every device state with a suspended child (ADR-093 addendum PR-4761)
        "resting.RESTING_SQL": (resting.RESTING_SQL, (at_rest,)),
        # of the same device states (ADR-093 addendum PR-5503)
        "resting.JOBS_BELOW_SQL": (resting.JOBS_BELOW_SQL, (at_rest,)),
    }
    with hub_pool.connection() as connection:
        for name, (sql, params) in statements.items():
            nodes = _nodes(_analyzed(connection, sql, params)["Plan"])
            scans = [node["Relation Name"] for node in nodes if node["Node Type"] == "Seq Scan"]
            assert not {"session", "session_transition", "task", "child_jobs"} & set(scans), (name, nodes)
        assert len(resting.jobs_below(connection, [str(one) for one in at_rest])) == RESTING // 2
        assert remote.handed(connection, [child])[child][0] is True  # its parent runs on another device
        connection.rollback()
