"""U-HUB-prflow view (timing, ADR-1661, ADR-1191): `GET /v1/orgs/{org}/pr-intents` answers each call within 100 ms in
the hub's process, on a real PostgreSQL, at a volume far above the real one, and so does its one statement
(`agent_hub.prflow.view.read`) on its first executions on a fresh connection and warm; the route never prepares it, so
PostgreSQL plans every execution with the organization's value.

Volume (`TOTAL` intents, about 25 times the shadow's rows on DEV after its first days): the measured organization's
`MINE` intents are the oldest, and `OTHERS` organizations hold the rest, all newer - so a read along
`core_pull_intent_recorded (recorded_at, org_id, key)` would walk every other organization's newer rows before the
measured one's (the worst case of the index the brief named). Every second intent is `live`; each live intent has its
claim, and three in four of them an outcome (`done`, `stale` or `refused:not_mergeable`), so the run's read finds one or
two rows per key. Kinds cycle through all fifteen.

The test asserts, without column statistics of the seeded rows (no ANALYZE, autovacuum held) and analyzed, that the
plan of the statement as the route sends it (`EXPLAIN` with the real parameters) reads the intents through
`core_pull_intent_org_recorded` and the runs through an index of `hub.core_pull_intent_run`, never by a sequential scan,
and analyzed in the index's order; it times the statement in both states. It prints the forced generic plan of a
prepared statement and its time, which the route never takes (`view.read`): it walks `core_pull_intent_recorded`
across the other organizations' newer intents. With `AGENT_HUB_PR_INTENTS_TIMING_BASE=1` it also times the statement
without the new index (dropped and built again), printed only, for the report "before".

Each call is measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI
stack (`Timer`, `Bench`), every one of `CALLS` calls below 100 ms (section 1), as an admin and as a member; the 99th
percentile and the median are printed only as an aid for reports.

The timed test runs only in a measuring run of the response times (ADR-3753). The plan is judged in every test run by
`test_the_view_of_the_intents_reads_by_its_indexes_in_their_order`, on `SMALL_TOTAL` intents and without a clock, by
the same assertions (`assert_plan`)."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg import sql

from agent_hub.http import limits
from agent_hub.prflow import view
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Bench, Timer, figures, ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet

TOTAL = 50_000
"""Every seeded intent (module docstring)."""
MINE = 30_000
"""The measured organization's intents, the oldest: the core organization holds nearly every intent in reality."""
SMALL_TOTAL, SMALL_MINE = 4_000, 2_400
"""The same shares for the test of the plan; the measured organization holds more intents than the view shows."""
OTHERS = 8
"""The other organizations, which hold the newer `TOTAL - MINE` intents."""
FIRST, WARM = 5, 15
"""Executions of the statement on a new connection: the first ones (custom plans) and the warm ones after them."""
KINDS = (
    "ARRAY['ci_cancel', 'draft_hold', 'status', 'review_1', 'review_2', 'fix_review', 'ci_dispatch', 'ci_recover',"
    " 'ci_rerun', 'fix_checks', 'conflict', 'ready', 'merge_request', 'ask', 'ci_approve']"
)
OTHER_ORG = f"('01930000-0000-7000-8000-' || lpad((1 + n %% {OTHERS})::text, 12, '0'))::uuid"
"""The other organization of the n-th intent."""
_INTENTS = f"""
INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)
SELECT {V7}, o.org, r.id, 1 + n %% 500, lpad(to_hex(n), 40, '0'), ({KINDS})[1 + n %% 15],
  encode(sha256(convert_to(o.org::text || ':' || n, 'UTF8')), 'hex'),
  CASE WHEN n %% 2 = 0 THEN 'live' ELSE 'shadow' END, '{{"description": "review1_missing", "cycle": "0"}}'::jsonb,
  %(start)s::timestamptz + n * interval '1 second'
FROM generate_series(1, %(total)s) n
CROSS JOIN LATERAL (SELECT CASE WHEN n <= %(mine)s THEN %(org)s::uuid ELSE {OTHER_ORG} END AS org) o
JOIN hub.core_repo r ON r.org_id = o.org
"""
VOLUME = f"""
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds)
VALUES ({V7}, %(org)s, 'dfxswiss/agent', %(now)s, 'ok', 60);
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds)
SELECT {V7}, {OTHER_ORG}, 'dfxswiss/agent', %(now)s, 'ok', 60 FROM generate_series(1, {OTHERS}) n;
{_INTENTS};
INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at)
SELECT {V7}, org_id, key, 'claimed', recorded_at + interval '1 second' FROM hub.core_pull_intent WHERE mode = 'live';
INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at)
SELECT {V7}, org_id, key, (ARRAY['done', 'stale', 'refused:not_mergeable'])[1 + number %% 3],
  recorded_at + interval '2 seconds' FROM hub.core_pull_intent
  WHERE mode = 'live' AND get_byte(decode(key, 'hex'), 0) %% 4 <> 0
"""
SEEDED = ("hub.core_repo", "hub.core_pull_intent", "hub.core_pull_intent_run")
"""The tables `prepare` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
INDEX = "CREATE INDEX core_pull_intent_org_recorded ON hub.core_pull_intent (org_id, recorded_at DESC, id DESC)"
"""The index of migration `20261219082502_core_pull_intent_org_recorded`, built again after the base's figures."""

Connect = Callable[[], "psycopg.Connection[Any]"]
"""A new connection of the hub's role and database, in autocommit."""


def seed(checkpoints: Checkpoints, owner: psycopg.Connection[Any], total: int, mine: int) -> None:
    """`total` intents, the oldest `mine` of them of the measured organization, without statistics."""
    now = checkpoints.outbox.hub.clock()
    for table in SEEDED:  # no statistics of the seed until the test measured that state
        owner.execute(f"ALTER TABLE {table} SET (autovacuum_enabled = false)")
    values = {"org": str(checkpoints.scene.org), "now": now, "start": now, "total": total, "mine": mine}
    for statement in VOLUME.split(";"):
        owner.execute(statement, values)


def prepare(checkpoints: Checkpoints, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch) -> Bench:
    """Seed the volume without statistics and put the timer around the app (module docstring)."""
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    org = str(scene_.org)
    seed(checkpoints, owner, TOTAL, MINE)
    admin, reader = scene_.admin.browser, scene_.reader.browser
    path = f"/v1/orgs/{org}/pr-intents"

    def listed(client: Any) -> Callable[[], Any]:
        def call() -> Any:
            hub.clock.advance(1)  # no two signed requests carry the same time
            body = ok(client.get(path))
            assert (len(body["intents"]), body["cut"]) == (view.SHOWN, True)
            return body

        return call

    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    bench = Bench(checkpoints, timer)
    bench.routes = {
        "GET /v1/orgs/{org}/pr-intents (admin)": listed(admin),
        "GET /v1/orgs/{org}/pr-intents (member)": listed(reader),
    }
    return bench


def _numbered() -> str:
    """`view.LIST` with its placeholders as `$1` (the organization) and `$2` (the limit) for `PREPARE`."""
    return view.LIST.replace("%(org)s", "$1").replace("%(limit)s", "$2")


def plan(connect: Connect, org: str) -> str:
    """`EXPLAIN` of the statement as the route sends it: unnamed, never prepared (`view.read`), so PostgreSQL plans it
    with the organization's value."""
    with connect() as connection:
        params = {"org": UUID(org), "limit": view.SHOWN + 1}
        rows = connection.execute("EXPLAIN " + view.LIST, params, prepare=False).fetchall()
    return "\n".join(str(row[0]) for row in rows)


def generic(connect: Connect, org: str) -> tuple[str, float]:
    """The forced generic plan of the prepared statement and the slowest of `WARM` executions with it, printed only: the
    plan the route never takes (`view.read`)."""
    with connect() as connection:
        connection.prepare_threshold = None  # only the statement prepared here, none of psycopg's own
        connection.execute(f"PREPARE intents_stmt (uuid, integer) AS {_numbered()}")
        execute = sql.SQL("EXECUTE intents_stmt({}::uuid, {}::integer)").format(
            sql.Literal(org), sql.Literal(view.SHOWN + 1)
        )
        connection.execute("SET plan_cache_mode = force_generic_plan")
        found = "\n".join(str(row[0]) for row in connection.execute(sql.SQL("EXPLAIN ") + execute).fetchall())
        slowest = 0.0
        for _ in range(WARM):
            started = time.perf_counter()
            connection.execute(execute).fetchall()
            slowest = max(slowest, time.perf_counter() - started)
        connection.execute("RESET plan_cache_mode")
        connection.execute("DEALLOCATE intents_stmt")
    return found, slowest


def executions(connect: Connect, org: str) -> tuple[float, float]:
    """On a new connection: the slowest of the route's statement's (`view.read`) `FIRST` first executions and of the
    `WARM` ones after them, in seconds (ADR-1191: every single one)."""
    durations = []
    with connect() as connection:
        for _ in range(FIRST + WARM):
            started = time.perf_counter()
            rows = view.read(connection, UUID(org))
            durations.append(time.perf_counter() - started)
            assert len(rows) == view.SHOWN + 1
    return max(durations[:FIRST]), max(durations[FIRST:])


def _report(kind: str, measured: tuple[float, float]) -> None:
    print(f"ms statement {kind} first {measured[0] * 1000:.1f} warm {measured[1] * 1000:.1f}")


def assert_plan(connect: Connect, org: str, state: str, *, ordered: bool) -> None:
    """The plan of the statement as the route sends it reads the intents and their runs by their indexes, and `ordered`
    in the order of the index."""
    found = plan(connect, org)
    print(f"plan {state}\n{found}")
    lower = found.lower()
    assert "on core_pull_intent_org_recorded" in lower or "using core_pull_intent_org_recorded" in lower, (state, found)
    # the intents and their runs only through their indexes (the handful of repositories may be scanned)
    assert "seq scan on core_pull_intent " not in lower, (state, found)
    assert "seq scan on core_pull_intent_run" not in lower, (state, found)
    assert "using core_pull_intent_run_" in lower, (state, found)
    if ordered:  # the newest rows in the index's order: no read of the organization's older intents
        assert "index scan using core_pull_intent_org_recorded on core_pull_intent" in lower, (state, found)


def test_the_view_of_the_intents_reads_by_its_indexes_in_their_order(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any]
) -> None:
    """The view reads an organization's newest intents by `core_pull_intent_org_recorded` and their runs by an index of
    the runs, never a table whole, without statistics and with them, there in the order of the index, past none of the
    other organizations' newer intents; it reads one row more than it shows and says that it cut the list."""
    seed(checkpoints, owner, SMALL_TOTAL, SMALL_MINE)
    org, pool = str(checkpoints.scene.org), checkpoints.outbox.hub.pool

    def connect() -> psycopg.Connection[Any]:
        return psycopg.connect(pool.conninfo, **{**(pool.kwargs or {}), "autocommit": True})

    assert_plan(connect, org, "no statistics", ordered=False)
    owner.execute("ANALYZE " + ", ".join(SEEDED))
    assert_plan(connect, org, "analyzed", ordered=True)
    with connect() as connection:
        assert len(view.read(connection, UUID(org))) == view.SHOWN + 1
    body = ok(checkpoints.scene.reader.browser.get(f"/v1/orgs/{org}/pr-intents"))
    assert (len(body["intents"]), body["cut"]) == (view.SHOWN, True)


@pytest.mark.timing
def test_the_view_of_the_intents_stays_below_100_ms(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = prepare(checkpoints, owner, monkeypatch)
    org = str(checkpoints.scene.org)
    pool = checkpoints.outbox.hub.pool

    def connect() -> psycopg.Connection[Any]:
        """A new connection of the hub's own role and database (the pool's settings), outside the pool."""
        return psycopg.connect(pool.conninfo, **{**(pool.kwargs or {}), "autocommit": True})

    counted = owner.execute("SELECT count(*) FROM hub.core_pull_intent").fetchone()
    assert counted == (TOTAL,), counted
    runs = owner.execute(
        "SELECT count(*) FILTER (WHERE outcome = 'claimed'), count(*) FILTER (WHERE outcome <> 'claimed')"
        " FROM hub.core_pull_intent_run"
    ).fetchone()
    print("runs claimed/outcomes", runs)
    assert runs is not None
    assert runs[0] == TOTAL // 2, runs
    assert 0 < runs[1] < runs[0], runs  # some live intents have only their claim
    columns = owner.execute(
        "SELECT count(*) FROM pg_catalog.pg_stats WHERE schemaname = 'hub' AND tablename = 'core_pull_intent'"
    ).fetchone()
    assert columns == (0,), columns  # no column statistics, as after a restore or an upgrade
    # without statistics the planner may read the organization's rows by a bitmap and sort them; timed all the same
    assert_plan(connect, org, "no statistics", ordered=False)
    unanalyzed = executions(connect, org)
    _report("no statistics", unanalyzed)
    for table in SEEDED:
        owner.execute(f"ALTER TABLE {table} RESET (autovacuum_enabled)")
    quiet(migrated_db, *SEEDED)
    if os.environ.get("AGENT_HUB_PR_INTENTS_TIMING_BASE") == "1":
        owner.execute("DROP INDEX hub.core_pull_intent_org_recorded")
        owner.execute("ANALYZE hub.core_pull_intent")
        _report("base, without core_pull_intent_org_recorded", executions(connect, org))
        print(f"plan base\n{plan(connect, org)}")
        owner.execute(INDEX)
        owner.execute("ANALYZE hub.core_pull_intent")
    assert_plan(connect, org, "analyzed", ordered=True)
    analyzed = executions(connect, org)
    _report("analyzed", analyzed)
    generic_plan, generic_slowest = generic(connect, org)
    print(f"plan forced generic (never taken by the route)\n{generic_plan}")
    print(f"ms statement forced generic plan warm {generic_slowest * 1000:.1f}")
    measured = {name: bench.measure(name) for name in bench.routes}
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}
    statements = {"no statistics": unanalyzed, "analyzed": analyzed}
    assert all(max(pair) < BOUND_SECONDS for pair in statements.values()), statements
