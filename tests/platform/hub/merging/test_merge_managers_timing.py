"""U-HUB-merging (timing, ADR-1660 owner decision of 2026-12-18, ADR-1191): the routes of the merge managers and the
audit list's `target` filter answer each call within the maximum in the hub's process, on a real PostgreSQL, and so does
the one statement of an admin's list of one action of a target (`agent_hub.audit.query.target_window_statement`) with
the other filters, on its first executions on a fresh connection (custom plans) and warm (prepared, generic plans
allowed).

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

Statements (`cases`): each combination with a leaf action as an admin's first page, the page behind a cursor deep in the
organization's dense target with the leaf `org.merge_freeze`, and the largest cursor `decode_before` admits
(`query.SEQ_MAX`) with the leaf. Every other list reads other indexes in steps, which
`tests/platform/hub/audit_api/test_walk.py` holds to their bound; here its calls are timed. For each statement
the test asserts `EXPLAIN EXECUTE` of the real statement with its real parameters, as a forced custom and as a forced
generic plan: both scans of `hub.audit` (the page and the window's size behind it, #1755) read
`audit_org_target_action_newest`, no other node reads the table, and
no plan names `audit_pkey` - first with no column statistics of the seeded audit (no ANALYZE, autovacuum held, as after
a restore or an upgrade), then analyzed; the statements are timed in both states. Calls: the same combinations as an
admin, two as a member, and the next pages (`before` the deep cursor) as an admin (alone, group, leaf) and as a member
(group). With `AGENT_HUB_AUDIT_TIMING_BASE=1` the test also measures the base's statement of the same lists (before
Review 2 of #1687: `target` as a plain filter, ordered by `seq DESC`, over `audit_org_target`, which it builds for
that and drops again), printed only, for the report "before" (hub-call inventory M52).

Cold first calls (`cold_cases`, #1755): first of all, right after the bulk load (no ANALYZE, no VACUUM, the rows'
hint bits unset) and before any statement read the rows they read, each statement's very first execution on a new
connection is timed below the maximum - scattered targets whose every row lies on its own page of the table, on pages no
other cold target uses (`COLD_ROWS`), with their action and with a `wg` that matches nothing, and the organization's
dense target with the leaf; so is the first `list_audit` of an admin that goes down the ranges of a target
(`cold_lists`) and a member's of a scattered target of which the member may read no row, which answers its end at once.
Two more such statements run first as `EXPLAIN (ANALYZE, BUFFERS)`: a full page reads `limit + 1` rows of the target
through `audit_org_target_action_newest` and never the window's size, a window that matches nothing reads
`query.TARGET_SCAN` rows, never more, and each scan touches at most a page per row read plus `HEAP_SLACK`, so the bound
of a cold request is a count of pages that does not depend on the disk or on what the operating system still caches.

Each call is measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI
stack (`Timer`, `Bench`), every one of `CALLS` calls of each route below the maximum (section 1); each statement is
timed on a new connection, its `FIRST` first executions (custom plans) and `WARM` more (psycopg prepares it, PostgreSQL
may choose a generic plan), every one below the maximum. The 99th percentile and the median are printed only as an aid
for reports. The writes are measured on a fresh state each call, prepared through the owner's connection outside the
timer: a new manager (the timed person's live row ended before), the same live manager again, the end of a fresh live
manager, and the end of an ended manager again (`ended_one`, appointed and ended once in `prepare`: since #1762 it is
answered from an unlocked read and waits for no flush of the WAL). After the calls, `assert_manager_statements` reads
the hub's own figures of every statement the two write routes ran in the bench, warm calls included
(`agent_hub.http.timing.TIMINGS`): it prints each with its count and slowest run, requires a `COMMIT` of both routes
among them, and asserts none over the maximum (#1762).

Every test run (ADR-3753): `test_each_page_of_a_target_reads_its_window_alone_through_the_index_of_its_filters` proves
the plans and the rows and pages read, with the same assertions on `SMALL_AUDIT_ROWS` audit rows and without a time."""

from __future__ import annotations

import itertools
import json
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
COLD_ROWS, COLD_TARGETS = 1000, 8
"""The cold first calls' own targets `cold-0` to `cold-7`: about `COLD_ROWS` rows each, scattered over the measured
organization's rows so that every row lies on its own page of the table and no two cold targets share a page (Review 2
of #1755), and read by no statement before the cold phase (`cold_cases`); more rows than `query.TARGET_SCAN`, so a
window that matches nothing reads a full window."""
COLD_GAP_MIN = 100
"""The fewest rows between two cold targets' rows: more than a page of the table holds (about 25 rows of the seed)."""
HEAP_SLACK = 32
"""The pages besides the target's rows one scan of `hub.audit` may touch in the cold phase: the index's root, inner
and leaf pages (`assert_cold_first_calls`)."""
SMALL_AUDIT_ROWS, SMALL_TARGET_ROWS, SMALL_FREEZE_EVERY = 200_000, 800, 16
"""The volume of the test every run executes, in place of `CI_AUDIT_ROWS`, `TARGET_ROWS` and `FREEZE_EVERY`: with the
statistics of these rows PostgreSQL plans the index scans of the large table. It expects well over `query.TARGET_SCAN`
rows of the target, and of the freezes behind a cursor, or at most one row (the target's merge requests); where it
expects a few rows up to a window's, a bitmap scan costs it about the same or less, by the order of the random IDs."""
SMALL_COLD_ROWS, SMALL_GAP_MIN = 300, 40
"""The rows of a cold target in that test (still more than `query.TARGET_SCAN`) and the fewest rows between two cold
targets' rows (still more than a page holds)."""
TARGET = "0193002d-0000-7000-8000-0000000000aa"
COLD_ACTION = "read.org.audit"
"""The action of the cold targets' rows."""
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
    THEN %(target)s WHEN i %% 2 = 1 THEN %(org)s::text
    WHEN i %% %(cold_every)s %% %(cold_gap)s = 2 AND i %% %(cold_every)s / %(cold_gap)s < %(cold_targets)s
    THEN 'cold-' || (i %% %(cold_every)s / %(cold_gap)s)
    ELSE 'other-' || (i %% 50000) END,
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


def _audit(
    owner: psycopg.Connection[Any],
    org: str,
    wg: str,
    count: int,
    *,
    target_rows: int = TARGET_ROWS,
    freeze_every: int = FREEZE_EVERY,
    cold_rows: int = COLD_ROWS,
    gap_min: int = COLD_GAP_MIN,
) -> int:
    """`count` stand-in rows after the head (module docstring); the `seq` of a row of the organization's own target in
    the middle of its rows, the cursor of a page deep in the dense target (`deep`)."""
    found = owner.execute("SELECT seq, hash, at FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
    assert found is not None
    mine = count - count // NEWEST_SHARE
    deep = mine // 2
    while deep % 4 != 1:  # an odd row of the measured organization: its own target (`_AUDIT`)
        deep += 1
    # the cold targets (`COLD_ROWS`): one row of each in every block of `cold_every` rows, `cold_gap` rows apart, so no
    # two of them share a page of the table; both even, so every such row is even and none the organization's target
    cold_every = mine // cold_rows // 4 * 4
    cold_gap = cold_every // COLD_TARGETS // 2 * 2
    assert cold_gap >= gap_min, (cold_every, cold_gap)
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
        "every": count // target_rows,
        "cold_every": cold_every,
        "cold_gap": cold_gap,
        "cold_targets": COLD_TARGETS,
        "freeze": freeze_every,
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
    deep = _audit(owner, org, wg, audit_rows())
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


Case = tuple[dict[str, str], int | None]
"""The query filters of an admin's list and its cursor's `seq` (None: the first page)."""


def cases(org: str, wg: str, admin: str, deep: int) -> dict[str, Case]:
    """Every statement the test asserts and times: each combination with a leaf action as an admin's first page and a
    page behind a cursor deep in the organization's dense target."""
    found: dict[str, Case] = {
        name: (raw, None) for name, raw in combinations(org, wg, admin).items() if query._leaf(raw.get("action", ""))
    }
    found["org target&action leaf, deep cursor"] = ({"target": org, "action": "org.merge_freeze"}, deep)
    # the largest cursor `decode_before` admits (a larger one is `400 request_invalid`): still a bigint bound
    leaf = {"target": org, "action": "org.merge_freeze"}
    found["org target&action leaf, largest cursor"] = (leaf, query.SEQ_MAX)
    return found


def _clauses(org: str, raw: dict[str, str], cursor: int | None) -> tuple[dict[str, Any], list[str], list[Any]]:
    """The filters, the clauses and the parameters `list_audit` builds for the page of `raw` (`Case`)."""
    filters = query.parse_filters(raw)
    window = query.parse_window(raw.get("from"), raw.get("to"))
    clauses, params = ["org_id = %s", query.HIDDEN], list[Any]([UUID(org)])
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
    for name, (raw, cursor) in all_cases.items():
        filters, clauses, params = _clauses(org, raw, cursor)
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


def _connects(checkpoints: Checkpoints) -> Connect:
    """New connections of the hub's own role and database (the pool's settings), outside the pool."""
    pool = checkpoints.outbox.hub.pool
    return lambda: psycopg.connect(pool.conninfo, **{**(pool.kwargs or {}), "autocommit": True})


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


_AUDIT_SCAN = re.compile(r"\bon audit\b(?: \w+)?(?:\s+\(|\s*$)")
"""A line of a text plan that scans `hub.audit` (`Seq Scan on audit`, `Bitmap Heap Scan on audit`, `Index Scan using
... on audit`, also with the alias `audit_1` EXPLAIN gives a second reference), never `... on audit_org_target_ranges`.
"""


def audit_scan_lines(plan: str) -> list[str]:
    """Every line of the text plan `plan` that scans `hub.audit`, whatever the node (`_AUDIT_SCAN`)."""
    return [line for line in plan.splitlines() if _AUDIT_SCAN.search(line)]


def _uses(line: str, index: str) -> bool:
    """Whether the scan of `hub.audit` on `line` is an index scan through `index` itself (no bitmap, no other index)."""
    return re.search(rf"Index (?:Only )?Scan(?: Backward)? using {re.escape(index)} on audit\b", line) is not None


def test_audit_scan_lines_name_every_scan_of_the_audit() -> None:
    """`audit_scan_lines` and `_uses` find each node that reads `hub.audit` and accept only the named index."""
    plan = "\n".join(
        (
            "Append  (cost=1.00..2.00 rows=1 width=8)",
            "  ->  Index Scan using audit_org_target_ranges on audit  (cost=0.56..8.58 rows=1 width=8)",
            "        Index Cond: ((org_id = $1) AND (target_id = $2))",
            "  ->  Bitmap Heap Scan on audit audit_1  (cost=4.18..12.64 rows=4 width=8)",
            "        ->  Bitmap Index Scan on audit_org_target_ranges  (cost=0.00..4.18 rows=4 width=0)",
            "  ->  Index Scan using audit_pkey on audit audit_2  (cost=0.56..8.58 rows=1 width=8)",
            "  ->  Seq Scan on audit audit_3  (cost=0.00..1.00 rows=1 width=8)",
            "  ->  CTE Scan on page  (cost=0.00..0.02 rows=1 width=8)",
        )
    )
    scans = audit_scan_lines(plan)
    assert len(scans) == 4, scans
    assert [_uses(line, "audit_org_target_ranges") for line in scans] == [True, False, False, False]
    assert not _uses(scans[0], "audit_org_target_action_newest")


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


def cold_cases(org: str, wg: str) -> tuple[dict[str, Case], dict[str, Case]]:
    """The cold phase's statements (#1755), each on rows no statement read before it: the timed ones and the explained
    ones. A scattered target (`cold-0` to `cold-7`, `COLD_ROWS`) puts each of its rows on its own page of the table, on
    pages no other cold target uses, so each row the window reads is one more page; with a filter that matches nothing
    the window is read whole. `cold-2` is the member's, the others are those of `cold_lists`."""
    timed: dict[str, Case] = {
        "scattered target": ({"target": "cold-0", "action": COLD_ACTION}, None),
        "scattered target&wg, nothing matches": ({"target": "cold-1", "action": COLD_ACTION, "wg": wg}, None),
        "org target&action leaf": ({"target": org, "action": "org.merge_freeze"}, None),
    }
    explained: dict[str, Case] = {
        "scattered target": ({"target": "cold-4", "action": COLD_ACTION}, None),
        "scattered target&wg, nothing matches": ({"target": "cold-5", "action": COLD_ACTION, "wg": wg}, None),
    }
    return timed, explained


def first_calls(connect: Connect, prepared: dict[str, tuple[str, list[Any]]]) -> dict[str, float]:
    """Per statement, on a new connection: its very first execution, in seconds."""
    found: dict[str, float] = {}
    for name, (statement, values) in prepared.items():
        with connect() as connection:
            started = time.perf_counter()
            connection.execute(statement, values).fetchall()
            found[name] = time.perf_counter() - started
    return found


def cold_lists(org: str, wg: str, deep: int) -> dict[str, Case]:
    """The cold phase's first lists of an admin that go down the ranges of a target (`agent_hub.audit.walk`), on rows no
    statement read before them."""
    return {
        "scattered target": ({"target": "cold-3"}, None),
        "scattered target&wg, nothing matches": ({"target": "cold-6", "wg": wg}, None),
        "scattered target&action group, nothing matches": ({"target": "cold-7", "action": "org"}, None),
        "org target": ({"target": org}, None),
        "org target&action group, deep cursor": ({"target": org, "action": "org"}, deep),
    }


def first_list(connect: Connect, org: str, user: str, case: Case) -> tuple[float, dict[str, Any]]:
    """The seconds of a person's first list of `case` on a new connection, and its page."""
    raw, cursor = case
    with connect() as connection:
        started = time.perf_counter()
        page = query.list_audit(
            connection,
            UUID(org),
            UUID(user),
            filters=query.parse_filters(raw),
            before=None if cursor is None else query.encode_before(cursor),
            limit=200,
            window=query.Window(),
            key=bytes(32),
        )
        return time.perf_counter() - started, page


def _audit_scans(node: dict[str, Any]) -> list[tuple[str, int, int, int, int]]:
    """The scans of `hub.audit` in a plan of `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`: index (empty for a scan without
    one), actual rows, loops, and the pages it found in shared buffers and the pages it read from outside them."""
    found = []
    if node.get("Relation Name") == "audit":
        found.append(
            (
                str(node.get("Index Name", "")),
                int(node["Actual Rows"]),
                int(node["Actual Loops"]),
                int(node.get("Shared Hit Blocks", 0)),
                int(node.get("Shared Read Blocks", 0)),
            )
        )
    for child in node.get("Plans", []):
        found.extend(_audit_scans(child))
    return found


def explained_first(connect: Connect, prepared: dict[str, tuple[str, list[Any]]]) -> dict[str, tuple[Any, float]]:
    """Per statement, on a new connection: `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` as its very first execution, its
    plan and its planning and execution time in seconds."""
    found: dict[str, tuple[Any, float]] = {}
    for name, (statement, values) in prepared.items():
        with connect() as connection:
            row = connection.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + statement, values).fetchone()
        assert row is not None
        plan = json.loads(row[0]) if isinstance(row[0], str) else row[0]
        found[name] = (plan[0], (plan[0]["Planning Time"] + plan[0]["Execution Time"]) / 1000)
    return found


def assert_plans(state: str, found: dict[str, dict[str, str]], all_cases: dict[str, Case]) -> None:
    """Every plan of `plans` reads the audit twice, both times through the index of its filters (module docstring), and
    enters it by the organization, the target and the action: a scan of more of the index names it too."""
    assert found.keys() == all_cases.keys()
    index, columns = "audit_org_target_action_newest", ("org_id", "target_id", "action")
    for name, modes in found.items():
        for mode, plan in modes.items():
            scans = audit_scan_lines(plan)
            # the page's scan and the window's size behind it (#1755): both, and each through the window's index
            assert len(scans) == 2, (state, name, mode, plan)
            assert all(_uses(line, index) for line in scans), (state, name, mode, plan)
            assert "audit_pkey" not in plan, (state, name, mode, plan)
            lines = plan.splitlines()
            entries = [below for line, below in itertools.pairwise(lines) if _AUDIT_SCAN.search(line)]
            for entry in entries:
                assert entry.lstrip().startswith("Index Cond: "), (state, name, mode, plan)
                assert all(f"({column} = " in entry for column in columns), (state, name, mode, plan)
    # at least its first pages, behind the deep and behind the largest cursor
    assert len(found) >= 4, found


def assert_cold_scans(name: str, plan: dict[str, Any]) -> None:
    """The rows and the pages one explained cold statement read (`cold_cases`, `assert_cold_first_calls`)."""
    scans = _audit_scans(plan["Plan"])
    assert {scan[0] for scan in scans} == {"audit_org_target_action_newest"}, (name, plan)
    assert "audit_pkey" not in json.dumps(plan), (name, plan)
    assert len(scans) == 2, (name, plan)
    page, stats = scans  # the page's scan, then the window's size behind it (`target_window_statement`)
    if name == "scattered target":  # a full page: limit + 1 rows of the target, the window's size never read
        assert page[1:3] == (201, 1), (name, scans)
        assert stats[2] == 0, (name, scans)
    else:  # nothing matches: the whole window, and its size read again from the rows just read
        assert page[1:3] == (query.TARGET_SCAN, 1), (name, scans)
        assert stats[1:3] == (query.TARGET_SCAN, 1), (name, scans)
        assert stats[4] == 0, (name, scans)  # every page of the second scan is in shared buffers already
    # every row of a cold target lies on a page of its own: a page per row read, never more than the window's
    assert page[1] <= page[3] + page[4] <= page[1] + HEAP_SLACK, (name, scans)
    assert page[3] + page[4] <= query.TARGET_SCAN + HEAP_SLACK, (name, scans)


def assert_cold_first_calls(connect: Connect, org: str, wg: str, admin: str, member: str, *, deep: int) -> None:
    """The cold phase (module docstring, `cold_cases`): every first execution below the maximum, and the explained ones
    read the window through `audit_org_target_action_newest` only as far as their page needs.

    The bound that does not depend on the disk (Review 2 of #1755): the explained statement's page scan touches at most
    as many pages as it reads rows of the target plus `HEAP_SLACK` (each row of a cold target on its own page, the rest
    the index), and the scan of the window's size behind a short page reads no page from outside shared buffers - so a
    request reads at most `query.TARGET_SCAN + HEAP_SLACK` pages from the disk, whatever the disk's random read time,
    and the test's bulk load leaving the pages in the operating system's cache changes none of these counts."""
    timed, explained = cold_cases(org, wg)
    cold = first_calls(connect, statements(org, timed))
    for name, case in cold_lists(org, wg, deep).items():
        cold[f"admin: {name}"] = first_list(connect, org, admin, case)[0]
    # the member may read none of its rows, more than a page looks at: the page is empty and at its end
    took, page = first_list(connect, org, member, ({"target": "cold-2"}, None))
    assert (page["rows"], page["next_before"]) == ([], None), page
    cold["member: scattered target, nothing readable"] = took
    for name, took in cold.items():
        print(f"ms statement cold first {name} {took * 1000:.1f}")
    plans_ = explained_first(connect, statements(org, explained))
    for name, (plan, took) in plans_.items():
        print(f"ms statement cold explained {name} {took * 1000:.1f} scans {_audit_scans(plan['Plan'])}")
        assert_cold_scans(name, plan)
    slow = {name: took for name, took in cold.items() if took >= BOUND_SECONDS}
    slow.update({name: took for name, (_plan, took) in plans_.items() if took >= BOUND_SECONDS})
    assert not slow, slow


def assert_manager_statements() -> None:
    """The hub's own figures of every statement of the merge-manager writes in the bench, warm calls included
    (`agent_hub.http.timing.TIMINGS`, #1762): each statement shape with its count and its slowest run, the `COMMIT` of
    each write route among them, and none over the maximum."""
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


def test_each_page_of_a_target_reads_its_window_alone_through_the_index_of_its_filters(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any]
) -> None:
    """An admin's first pages and pages behind a cursor of one action of one target (`cases`): both scans of the
    audit go through the index of the filters, without statistics of the table and with them, for a custom and a generic
    plan. A target scattered over the table costs the rows of one page of the list, or the window of `query.TARGET_SCAN`
    rows where no row matches, and at most a page of the table per row."""
    org, wg = str(checkpoints.scene.org), str(checkpoints.scene.wg)
    deep = _audit(
        owner,
        org,
        wg,
        SMALL_AUDIT_ROWS,
        target_rows=SMALL_TARGET_ROWS,
        freeze_every=SMALL_FREEZE_EVERY,
        cold_rows=SMALL_COLD_ROWS,
        gap_min=SMALL_GAP_MIN,
    )
    all_cases = cases(org, wg, checkpoints.scene.admin.id, deep)
    windows, connect = statements(org, all_cases), _connects(checkpoints)
    for name, (plan, _took) in explained_first(connect, statements(org, cold_cases(org, wg)[1])).items():
        assert_cold_scans(name, plan)
    assert_plans("no statistics", plans(connect, windows), all_cases)
    owner.execute("ANALYZE hub.audit")
    assert_plans("analyzed", plans(connect, windows), all_cases)


@pytest.mark.timing
def test_every_route_of_merge_managers_and_the_audit_target_filter_stay_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench, deep = prepare(checkpoints, owner, monkeypatch)
    org, wg, admin = str(checkpoints.scene.org), str(checkpoints.scene.wg), checkpoints.scene.admin.id
    all_cases = cases(org, wg, admin, deep)
    windows = statements(org, all_cases)
    connect = _connects(checkpoints)
    print("audit rows", audit_rows())
    # no column statistics of the seeded audit, as after a restore or an upgrade (Review 2 of #1709)
    columns = owner.execute(
        "SELECT count(*) FROM pg_catalog.pg_stats WHERE schemaname = 'hub' AND tablename = 'audit'"
    ).fetchone()
    assert columns == (0,), columns
    # cold first calls (#1755): right after the bulk load, before any statement read these rows, on new connections
    assert_cold_first_calls(connect, org, wg, admin, checkpoints.scene.reader.id, deep=deep)
    assert_plans("no statistics", plans(connect, windows), all_cases)
    unanalyzed = executions(connect, windows)
    _report("window, no statistics", unanalyzed)
    owner.execute("ALTER TABLE hub.audit RESET (autovacuum_enabled)")
    quiet(migrated_db, *SEEDED)
    if os.environ.get("AGENT_HUB_AUDIT_TIMING_BASE") == "1":
        owner.execute(BASE_INDEX)
        owner.execute("ANALYZE hub.audit")
        _report("base", executions(connect, statements(org, all_cases, base=True)))
        owner.execute("DROP INDEX hub.audit_org_target")
    assert_plans("analyzed", plans(connect, windows), all_cases)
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
