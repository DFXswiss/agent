"""U-HUB-merging (timing, ADR-1660 owner decision of 2026-12-18, ADR-1191): the routes of the merge managers and the
audit list's `target` filter answer each call within 100 ms in the hub's process, on a real PostgreSQL, and so does the
target filter's one statement (`agent_hub.audit.query.target_window_statement`) for every combination with the other
filters, on its first executions on a fresh connection (custom plans) and warm (prepared, generic plans allowed).

Volume (`audit_rows`): `CI_AUDIT_ROWS` by default, `PRODUCTION_AUDIT_ROWS` (production's `hub.audit` held about 11.8
million rows on 2026-12-14, ADR-1191) with `AGENT_HUB_AUDIT_TIMING_VOLUME=production`. Of the audit rows, oldest first:
- the newest `NEWEST_SHARE` belong to another organization (its own reads), so a plan that walks `audit_pkey`
  backwards for the measured organization passes all of them first (Review 2 of #1709: 97 to 257 ms);
- of the rest, one in four belongs to a third organization;
- the measured organization's rows: its own target on every odd one, as every read of an org route writes
  (`agent_hub.http.readlog`) - the dense target, one in every `FREEZE_EVERY` of them `org.merge_freeze` -, a merge
  request's target scattered over the whole range (`TARGET_ROWS`, every other one `pr.merge_request` of the scene's
  workgroup), the rest over 50,000 other targets.
Beside it 20,000 rows of `hub.merge_manager` of other organizations, and in the measured organization 97 live managers
(the admin and the timed person bring it to 99, one below `managers.MAX_LIVE`) and 1,000 ended ones.

Statements (`cases`): every combination as an admin's first page, the pages behind a cursor deep in the organization's
dense target (alone, with the group `org` and with the leaf `org.merge_freeze`), and a member's statements with the
member clause of `list_audit` (the organization's target, the merge request's target with `wg`, and the group behind
the deep cursor), and the largest cursor `decode_before` admits (`query.SEQ_MAX`, alone and with the leaf). For each
the test asserts `EXPLAIN EXECUTE` of the real statement with its real parameters, as a forced custom and as a forced
generic plan: the window reads `audit_org_target_newest` (or `audit_org_target_action_newest` for a leaf action) and
never `audit_pkey` - first with no column statistics of the seeded audit (no ANALYZE, autovacuum held, as after a
restore or an upgrade), then analyzed; the statements are timed in both states. Calls: the same combinations as an
admin, two as a member, and the next pages (`before` the deep cursor) as an admin (alone, group, leaf) and as a member
(group). With `AGENT_HUB_AUDIT_TIMING_BASE=1` the test also measures the base's statement of the same lists (before
Review 2 of #1687: `target` as a plain filter, ordered by `seq DESC`, over `audit_org_target`, which it builds for
that and drops again), printed only, for the report "before" (hub-call inventory M52).

Each call is measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI
stack (`Timer`, `Bench`), every one of `CALLS` calls of each route below 100 ms (section 1); each statement is timed on
a new connection, its `FIRST` first executions (custom plans) and `WARM` more (psycopg prepares it, PostgreSQL may
choose a generic plan), every one below 100 ms. The 99th percentile and the median are printed only as an aid for
reports. The writes are measured on a fresh state each call, prepared through the owner's connection outside the timer:
a new manager (the timed person's live row ended before), the same live manager again, the end of a fresh live
manager, and the end of an ended manager again (`ended_one`, appointed and ended once in `prepare`: since #1762 it is
answered from an unlocked read and waits for no flush of the WAL). After the calls, `assert_manager_statements` reads
the hub's own figures of every statement the two write routes ran in the bench, warm calls included
(`agent_hub.http.timing.TIMINGS`): it prints each with its count and slowest run, requires a `COMMIT` of both routes
among them, and asserts none over 100 ms (#1762)."""

from __future__ import annotations

import itertools
import os
import re
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg import sql

from agent_hub.audit import query
from agent_hub.crypto.ids import uuid7
from agent_hub.http import limits, timing
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Bench, Timer, figures, ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet

CI_AUDIT_ROWS = 2_000_000
"""The audit rows of the default run (module docstring)."""
PRODUCTION_AUDIT_ROWS = 11_800_000
"""The audit rows of the run at production's volume (`AGENT_HUB_AUDIT_TIMING_VOLUME=production`), the run hub-call
inventory M52 records."""
NEWEST_SHARE = 10
"""The newest one in this many audit rows belongs to another organization (1,180,000 at production's volume)."""
FREEZE_EVERY = 20_000
"""One in every this many of the rows is `org.merge_freeze`, always one of the organization's own rows."""
TARGET_ROWS = 400
"""The rows of the merge request's target, one in every `audit_rows() // TARGET_ROWS`."""
TARGET = "0193002d-0000-7000-8000-0000000000aa"
FIRST, WARM = 5, 15
"""Executions of each statement on a new connection: the first ones (custom plans) and the warm ones after them."""
VOLUME = f"""
INSERT INTO hub.merge_manager (id, org_id, person_id, set_by, set_at)
SELECT {V7}, {V7}, {V7}, {V7}, %(now)s FROM generate_series(1, 20000) n;
INSERT INTO hub.merge_manager (id, org_id, person_id, set_by, set_at)
SELECT {V7}, %(org)s, {V7}, %(admin)s, %(now)s FROM generate_series(1, 97) n;
INSERT INTO hub.merge_manager (id, org_id, person_id, set_by, set_at, ended_by, ended_at)
SELECT {V7}, %(org)s, {V7}, %(admin)s, %(now)s, %(admin)s, %(now)s FROM generate_series(1, 1000) n;
ANALYZE hub.merge_manager
"""
_AUDIT = """
INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, wg_id, target_kind, target_id, detail, prev_hash,
  hash)
SELECT %(head)s + i, %(at)s + i * interval '1 millisecond', 'hub',
  CASE WHEN i > %(mine)s OR i %% 4 = 3 THEN 'read.org.audit' WHEN i %% (2 * %(every)s) = 0 THEN 'pr.merge_request'
    WHEN i %% %(freeze)s = 1 THEN 'org.merge_freeze' ELSE 'read.org.audit' END, 'ok',
  CASE WHEN i > %(mine)s THEN %(newest)s::uuid WHEN i %% 4 = 3 THEN %(third)s::uuid ELSE %(org)s::uuid END,
  CASE WHEN i <= %(mine)s AND i %% 4 <> 3 AND i %% (2 * %(every)s) = 0 THEN %(wg)s::uuid END, 'merge_request',
  CASE WHEN i > %(mine)s THEN %(newest)s::text WHEN i %% 4 = 3 THEN %(third)s::text WHEN i %% %(every)s = 0
    THEN %(target)s WHEN i %% 2 = 1 THEN %(org)s::text ELSE 'other-' || (i %% 50000) END,
  '{}'::jsonb,
  CASE WHEN i = 1 THEN %(hash)s ELSE encode(sha256(convert_to((%(head)s + i - 1)::text, 'UTF8')), 'hex') END,
  encode(sha256(convert_to((%(head)s + i)::text, 'UTF8')), 'hex')
FROM generate_series(1, %(count)s) i
"""
SEEDED = ("hub.merge_manager", "hub.audit")
"""The tables `prepare` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
BASE_INDEX = (
    "CREATE INDEX audit_org_target ON hub.audit (org_id, target_id, seq DESC)"
    " WHERE org_id IS NOT NULL AND target_id IS NOT NULL"
)
"""The index of the base (migration `20261218190123_audit_target`), which `20261218203702_audit_target_action` drops."""


def audit_rows() -> int:
    """The audit rows of this run (module docstring)."""
    production = os.environ.get("AGENT_HUB_AUDIT_TIMING_VOLUME") == "production"
    return PRODUCTION_AUDIT_ROWS if production else CI_AUDIT_ROWS


def _audit(owner: psycopg.Connection[Any], org: str, wg: str) -> int:
    """`audit_rows()` stand-in rows after the head (module docstring); the `seq` of a row of the organization's own
    target in the middle of its rows, the cursor of a page deep in the dense target (`deep`)."""
    found = owner.execute("SELECT seq, hash, at FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
    assert found is not None
    count = audit_rows()
    mine = count - count // NEWEST_SHARE
    deep = mine // 2
    while deep % 4 != 1:  # an odd row of the measured organization: its own target (`_AUDIT`)
        deep += 1
    values = {
        "head": int(found[0]),
        "hash": str(found[1]),
        "at": found[2],
        "org": org,
        "wg": wg,
        "newest": str(uuid7()),
        "third": str(uuid7()),
        "mine": mine,
        "target": TARGET,
        "every": count // TARGET_ROWS,
        "freeze": FREEZE_EVERY,
        "count": count,
    }
    # no statistics of the seed until the test measured that state (`test_...`): no ANALYZE, no autovacuum
    owner.execute("ALTER TABLE hub.audit SET (autovacuum_enabled = false)")
    owner.execute(_AUDIT, values)
    seq = int(found[0]) + deep
    row = owner.execute("SELECT target_id FROM hub.audit WHERE seq = %s", (seq,)).fetchone()
    assert row is not None
    assert row[0] == org, row
    return seq


def combinations(org: str, wg: str, admin: str) -> dict[str, dict[str, str]]:
    """The filters the measured lists combine with `target`: the scattered merge request's target and the
    organization's own dense target, alone and with each other filter of the list (the organization's: no row passes
    most of them, the worst case of a window that finds nothing)."""
    early = {"from": "2000-01-01T00:00:00.000Z", "to": "2000-01-02T00:00:00.000Z"}
    return {
        "target": {"target": TARGET},
        "target&action&wg": {"target": TARGET, "action": "pr.merge_request", "wg": wg},
        "org target": {"target": org},
        "org target&action leaf": {"target": org, "action": "org.merge_freeze"},
        "org target&action group": {"target": org, "action": "org"},
        "org target&wg": {"target": org, "wg": wg},
        "org target&actor": {"target": org, "actor": admin},
        "org target&task": {"target": org, "task": str(uuid7())},
        "org target&session": {"target": org, "session": str(uuid7())},
        "org target&on_behalf_of": {"target": org, "on_behalf_of": admin},
        "org target&from&to": {"target": org, **early},
        "org target&action leaf&wg&from&to": {"target": org, "action": "org.merge_freeze", "wg": wg, **early},
    }


def prepare(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> tuple[Bench, int]:
    """Seed the volume and put the timer around the app (module docstring); the bench and the deep cursor's `seq`."""
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    org, wg, now = str(scene_.org), str(scene_.wg), hub.clock()
    for statement in VOLUME.split(";"):
        owner.execute(statement, {"org": org, "admin": scene_.admin.id, "now": now} if "%(" in statement else None)
    deep = _audit(owner, org, wg)
    before = query.encode_before(deep)
    admin, reader = scene_.admin.browser, scene_.reader.browser
    path = f"/v1/orgs/{org}/merge-managers"
    audit = f"/v1/orgs/{org}/audit"
    ok(admin.post(path, json={"person_id": scene_.admin.id}))
    timed = {"person_id": scene_.writer.id}
    # an ended manager whose end is repeated (#1762: answered from an unlocked read, no flush of the WAL)
    ended_one = ok(admin.post(path, json={"person_id": scene_.reader.id}))["id"]
    ok(admin.post(f"{path}/{ended_one}/end", json={}))
    fresh: list[str] = []
    limits_ = itertools.cycle(("50", "200"))

    def end_timed() -> None:
        owner.execute(
            "UPDATE hub.merge_manager SET ended_by = %s, ended_at = %s WHERE org_id = %s AND person_id = %s"
            " AND ended_at IS NULL",
            (scene_.admin.id, hub.clock(), org, scene_.writer.id),
        )

    def live_one() -> None:
        ident = uuid7()
        owner.execute(
            "INSERT INTO hub.merge_manager (id, org_id, person_id, set_by, set_at) VALUES (%s, %s, %s, %s, %s)",
            (ident, org, uuid7(), scene_.admin.id, hub.clock()),
        )
        fresh.append(ident)

    def ended_fresh() -> None:
        """The previous call's manager ended, so the live count stays below the cap; then a fresh live one."""
        if fresh:
            owner.execute(
                "UPDATE hub.merge_manager SET ended_by = %s, ended_at = %s WHERE id = %s AND ended_at IS NULL",
                (scene_.admin.id, hub.clock(), fresh[-1]),
            )
        live_one()

    def ticked(call: Callable[[], Any]) -> Callable[[], Any]:
        """The call one second later on the hub's clock, so no two signed requests carry the same time."""

        def run() -> Any:
            hub.clock.advance(1)
            return call()

        return run

    def listed(client: Any, filters: dict[str, str]) -> Callable[[], Any]:
        def call() -> Any:
            body = ok(client.get(audit, params={"limit": next(limits_), **filters}))
            assert {row["target_id"] for row in body["rows"]} <= {filters["target"]}
            if "action" in filters:
                assert all(row["action"].startswith(filters["action"]) for row in body["rows"])
            return body

        return ticked(call)

    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    bench = Bench(checkpoints, timer)
    bench.routes = {
        "GET /v1/orgs/{org}/merge-managers (admin)": ticked(lambda: ok(admin.get(path))),
        "GET /v1/orgs/{org}/merge-managers (member)": ticked(lambda: ok(reader.get(path))),
        "POST /v1/orgs/{org}/merge-managers (new)": ticked(lambda: ok(admin.post(path, json=timed))),
        "POST /v1/orgs/{org}/merge-managers (unchanged)": ticked(lambda: ok(admin.post(path, json=timed))),
        "POST /v1/orgs/{org}/merge-managers/{manager}/end": ticked(
            lambda: ok(admin.post(f"{path}/{fresh[-1]}/end", json={}))
        ),
        "POST /v1/orgs/{org}/merge-managers/{manager}/end (ended)": ticked(
            lambda: ok(admin.post(f"{path}/{ended_one}/end", json={}))
        ),
    }
    for name, filters in combinations(org, wg, scene_.admin.id).items():
        bench.routes[f"GET /v1/orgs/{{org}}/audit?{name} (admin)"] = listed(admin, filters)
    bench.routes["GET /v1/orgs/{org}/audit?target&wg (member)"] = listed(reader, {"target": TARGET, "wg": wg})
    bench.routes["GET /v1/orgs/{org}/audit?org target (member)"] = listed(reader, {"target": org})
    # next pages: a cursor deep in the organization's dense target, as an admin and as a member
    bench.routes["GET /v1/orgs/{org}/audit?org target&before (admin)"] = listed(
        admin, {"target": org, "before": before}
    )
    for kind, action in (("group", "org"), ("leaf", "org.merge_freeze")):
        bench.routes[f"GET /v1/orgs/{{org}}/audit?org target&action {kind}&before (admin)"] = listed(
            admin, {"target": org, "action": action, "before": before}
        )
    bench.routes["GET /v1/orgs/{org}/audit?org target&action group&before (member)"] = listed(
        reader, {"target": org, "action": "org", "before": before}
    )
    bench.resets = {
        "POST /v1/orgs/{org}/merge-managers (new)": end_timed,
        "POST /v1/orgs/{org}/merge-managers/{manager}/end": ended_fresh,
    }
    return bench, deep


Case = tuple[dict[str, str], str | None, int | None]
"""The query filters of a list, the member who asks it (None: an admin) and its cursor's `seq` (None: the first
page)."""


def cases(org: str, wg: str, admin: str, member: str, deep: int) -> dict[str, Case]:
    """Every statement the test asserts and times: each combination as an admin's first page, pages behind a cursor deep
    in the organization's dense target (alone, with a group and with a leaf action), and the member's statements, whose
    clause names the member's workgroups and own rows (`list_audit`)."""
    found: dict[str, Case] = {name: (raw, None, None) for name, raw in combinations(org, wg, admin).items()}
    found["org target, deep cursor"] = ({"target": org}, None, deep)
    found["org target&action group, deep cursor"] = ({"target": org, "action": "org"}, None, deep)
    found["org target&action leaf, deep cursor"] = ({"target": org, "action": "org.merge_freeze"}, None, deep)
    found["member: org target"] = ({"target": org}, member, None)
    found["member: target&wg"] = ({"target": TARGET, "wg": wg}, member, None)
    found["member: org target&action group, deep cursor"] = ({"target": org, "action": "org"}, member, deep)
    # the largest cursor `decode_before` admits (a larger one is `400 request_invalid`): still a bigint bound
    found["org target, largest cursor"] = ({"target": org}, None, query.SEQ_MAX)
    leaf = {"target": org, "action": "org.merge_freeze"}
    found["org target&action leaf, largest cursor"] = (leaf, None, query.SEQ_MAX)
    return found


def _clauses(
    org: str, raw: dict[str, str], member: str | None, cursor: int | None
) -> tuple[dict[str, Any], list[str], list[Any]]:
    """The filters, the clauses and the parameters `list_audit` builds for the page of `raw` (`Case`)."""
    filters = query.parse_filters(raw)
    window = query.parse_window(raw.get("from"), raw.get("to"))
    clauses, params = ["org_id = %s", query.HIDDEN], list[Any]([UUID(org)])
    if member is not None:
        clauses.append(
            "(actor_id = %s OR wg_id IN (SELECT a.wg_id FROM hub.wg_access a JOIN hub.wg w ON w.id = a.wg_id"
            " WHERE w.org_id = %s AND a.user_id = %s AND a.revoked_seq IS NULL))"
        )
        params.extend([UUID(member), UUID(org), UUID(member)])
    if cursor is not None:
        clauses.append("seq < %s::bigint")
        params.append(cursor)
    for key, value in filters.items():
        if key == "action":
            clauses.append("(action = %s OR left(action, %s) = %s)")
            params.extend([value, len(value) + 1, value + "."])
        else:
            clauses.append(f"{query._FILTER_COLUMNS[key]} = %s")
            params.append(value)
    window.apply(clauses, params)
    return filters, clauses, params


def statements(org: str, all_cases: dict[str, Case], *, base: bool = False) -> dict[str, tuple[str, list[Any]]]:
    """The statement and parameters per case: the window of `target_window_statement`, or with `base` the base's plain
    statement (`target` as a filter, ordered by `seq DESC`, limit 201)."""
    found: dict[str, tuple[str, list[Any]]] = {}
    for name, (raw, member, cursor) in all_cases.items():
        filters, clauses, params = _clauses(org, raw, member, cursor)
        if base:
            found[name] = (
                f"SELECT {query.COLUMNS} FROM hub.audit WHERE {' AND '.join(clauses)} ORDER BY seq DESC LIMIT %s",
                [*params, 201],
            )
        else:
            found[name] = query.target_window_statement(
                UUID(org), filters=filters, cursor=cursor, clauses=clauses, params=params, limit=200
            )
    return found


def _numbered(statement: str) -> str:
    """`statement` with its placeholders as `$1`, `$2`, ... for `PREPARE`."""
    counter = itertools.count(1)
    return re.sub(r"%s", lambda _match: f"${next(counter)}", statement)


def _type(value: Any) -> str:
    """The SQL type `PREPARE` gives a parameter of the statement, as psycopg sends it."""
    if isinstance(value, UUID):
        return "uuid"
    if isinstance(value, datetime):
        return "timestamptz"
    if isinstance(value, int):
        return "integer" if -(2**31) <= value < 2**31 else "bigint"
    return "text"


Connect = Callable[[], "psycopg.Connection[Any]"]
"""A new connection of the hub's role and database, in autocommit."""


def plans(connect: Connect, prepared: dict[str, tuple[str, list[Any]]]) -> dict[str, dict[str, str]]:
    """`EXPLAIN EXECUTE` of each prepared statement with its real parameters, as a forced custom and a forced generic
    plan."""
    found: dict[str, dict[str, str]] = {}
    with connect() as connection:
        connection.prepare_threshold = None  # only the statement prepared here, none of psycopg's own
        for name, (statement, values) in prepared.items():
            types = ", ".join(_type(value) for value in values)
            connection.execute(f"PREPARE window_stmt ({types}) AS {_numbered(statement)}")
            # EXECUTE takes no bound parameters inside EXPLAIN: the real values as quoted literals of their types
            arguments = sql.SQL(", ").join(
                sql.SQL("{}::{}").format(sql.Literal(value), sql.SQL(_type(value))) for value in values
            )
            explain = sql.SQL("EXPLAIN EXECUTE window_stmt({})").format(arguments)
            found[name] = {}
            for mode in ("force_custom_plan", "force_generic_plan"):
                connection.execute(f"SET plan_cache_mode = {mode}")
                rows = connection.execute(explain).fetchall()
                found[name][mode] = "\n".join(str(row[0]) for row in rows)
            connection.execute("RESET plan_cache_mode")
            connection.execute("DEALLOCATE window_stmt")
    return found


def executions(connect: Connect, prepared: dict[str, tuple[str, list[Any]]]) -> dict[str, tuple[float, float]]:
    """Per statement, on a new connection: the slowest of its `FIRST` first executions and of the `WARM` ones after
    them, in seconds (ADR-1191: every single one)."""
    found: dict[str, tuple[float, float]] = {}
    for name, (statement, values) in prepared.items():
        with connect() as connection:
            durations = []
            for _ in range(FIRST + WARM):
                started = time.perf_counter()
                connection.execute(statement, values).fetchall()
                durations.append(time.perf_counter() - started)
        found[name] = (max(durations[:FIRST]), max(durations[FIRST:]))
    return found


def assert_manager_statements() -> None:
    """The hub's own figures of every statement of the merge-manager writes in the bench, warm calls included
    (`agent_hub.http.timing.TIMINGS`, #1762): each statement shape with its count and its slowest run, the `COMMIT` of
    each write route among them, and none over 100 ms."""
    found = [
        item
        for item in timing.TIMINGS.snapshot().statements
        if "/merge-managers" in item.owner and item.owner.startswith("POST ")
    ]
    for item in found:
        print(f"ms hub statement {item.owner} {item.shape.text[:48]!r} n {item.count} max {item.largest * 1000:.1f}")
    commits = {item.owner for item in found if item.shape.text.strip().upper().startswith("COMMIT")}
    assert len(commits) == 2, found  # the two write routes: appoint and end, each with its repeat
    assert not [item for item in found if item.largest >= BOUND_SECONDS], found


def _report(kind: str, measured: dict[str, tuple[float, float]]) -> None:
    for name, (first, warm) in measured.items():
        print(f"ms statement {kind} {name} first {first * 1000:.1f} warm {warm * 1000:.1f}")


@pytest.mark.timing
def test_every_route_of_merge_managers_and_the_audit_target_filter_stay_below_100_ms(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench, deep = prepare(checkpoints, owner, monkeypatch)
    org, wg, admin = str(checkpoints.scene.org), str(checkpoints.scene.wg), checkpoints.scene.admin.id
    all_cases = cases(org, wg, admin, checkpoints.scene.reader.id, deep)
    windows = statements(org, all_cases)
    pool = checkpoints.outbox.hub.pool

    def connect() -> psycopg.Connection[Any]:
        """A new connection of the hub's own role and database (the pool's settings), outside the pool."""
        return psycopg.connect(pool.conninfo, **{**(pool.kwargs or {}), "autocommit": True})

    def assert_plans(state: str) -> None:
        for name, modes in plans(connect, windows).items():
            raw = all_cases[name][0]
            leaf = "action" in raw and query._leaf(raw["action"])
            index = "audit_org_target_action_newest" if leaf else "audit_org_target_newest"
            for mode, plan in modes.items():
                assert f"using {index} on audit" in plan, (state, name, mode, plan)
                assert "audit_pkey" not in plan, (state, name, mode, plan)

    print("audit rows", audit_rows())
    # no column statistics of the seeded audit, as after a restore or an upgrade (Review 2 of #1709)
    columns = owner.execute(
        "SELECT count(*) FROM pg_catalog.pg_stats WHERE schemaname = 'hub' AND tablename = 'audit'"
    ).fetchone()
    assert columns == (0,), columns
    assert_plans("no statistics")
    unanalyzed = executions(connect, windows)
    _report("window, no statistics", unanalyzed)
    owner.execute("ALTER TABLE hub.audit RESET (autovacuum_enabled)")
    quiet(migrated_db, *SEEDED)
    if os.environ.get("AGENT_HUB_AUDIT_TIMING_BASE") == "1":
        owner.execute(BASE_INDEX)
        owner.execute("ANALYZE hub.audit")
        _report("base", executions(connect, statements(org, all_cases, base=True)))
        owner.execute("DROP INDEX hub.audit_org_target")
    assert_plans("analyzed")
    measured_statements = executions(connect, windows)
    _report("window", measured_statements)
    slow_unanalyzed = {name: pair for name, pair in unanalyzed.items() if max(pair) >= BOUND_SECONDS}
    assert not slow_unanalyzed, slow_unanalyzed
    timing.TIMINGS.snapshot(interval=True)  # the hub's slowest statements count from the bench on (#1762)
    timing.TIMINGS.written()
    measured = {name: bench.measure(name) for name in bench.routes}
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    assert_manager_statements()
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}
    slow = {name: pair for name, pair in measured_statements.items() if max(pair) >= BOUND_SECONDS}
    assert not slow, slow
