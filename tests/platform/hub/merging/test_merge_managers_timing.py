"""U-HUB-merging (timing, ADR-1660 owner decision of 2026-12-18, ADR-1191): the routes of the merge managers and the
audit list's `target` filter answer each call within 100 ms in the hub's process, on a real PostgreSQL, and so does the
target filter's single statement (`agent_hub.audit.query._target_window`) for every combination with the other filters.

Volume: 20,000 rows of `hub.merge_manager` of other organizations, and in the measured organization 97 live managers
(the admin and the timed person bring it to 99, one below `managers.MAX_LIVE`) and 1,000 ended ones; `AUDIT_ROWS`
audit rows of the measured organization:
- every second one names the organization itself as its target, as every read of an org route does
  (`agent_hub.http.readlog`): `ORG_ROWS` rows of one target, of them one in every `FREEZE_EVERY` `org.merge_freeze`
  and the rest `read.org.audit`, none of a workgroup (Review 2 of #1687 measured 197-206 ms for such a target combined
  with an action before the window);
- `TARGET_ROWS` rows of a merge request's target (every other one `pr.merge_request` of the scene's workgroup);
- the rest spread over 50,000 other targets.
The list with `target` reads at most `query.TARGET_SCAN` rows of the target (`audit_org_target`), a leaf action only
its own rows (`audit_org_target_action`; the plans are asserted), so its time does not grow with the target's rows or
the organization's audit (production held about 11.8 million rows in all on 2026-12-14, ADR-1191).

Each call is measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI
stack (`Timer`, `Bench`), every one of `CALLS` calls of each route below 100 ms (section 1); the statement of the window
is timed on its own, its slowest of `STATEMENT_TRIES` per combination below 100 ms. The 99th percentile and the median
are printed only as an aid for reports. The writes are measured on a fresh state each call, prepared through the
owner's connection outside the timer: a new manager (the timed person's live row ended before), the same live manager
again, and the end of a fresh live manager."""

from __future__ import annotations

import itertools
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit import query
from agent_hub.crypto.ids import uuid7
from agent_hub.http import limits
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Bench, Timer, figures, ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet

AUDIT_ROWS = 2_000_000
"""Audit rows of the measured organization written by SQL with stand-in hashes (module docstring)."""
ORG_ROWS = AUDIT_ROWS // 2
"""Of them, the rows whose target is the organization itself (every odd one)."""
FREEZE_EVERY = 20_000
"""One in every this many of the rows is `org.merge_freeze`, always one of the organization's own rows."""
TARGET_ROWS = 400
"""Of them, the rows of the measured target, one in every `AUDIT_ROWS // TARGET_ROWS`."""
TARGET = "0193002d-0000-7000-8000-0000000000aa"
STATEMENT_TRIES = 20
"""Timed runs of the window's statement per combination, the slowest counted (ADR-1191: every single one)."""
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
  CASE WHEN i %% (2 * %(every)s) = 0 THEN 'pr.merge_request' WHEN i %% %(freeze)s = 1 THEN 'org.merge_freeze'
    ELSE 'read.org.audit' END, 'ok',
  %(org)s::uuid, CASE WHEN i %% (2 * %(every)s) = 0 THEN %(wg)s::uuid END, 'merge_request',
  CASE WHEN i %% %(every)s = 0 THEN %(target)s WHEN i %% 2 = 1 THEN %(org)s::text ELSE 'other-' || (i %% 50000) END,
  '{}'::jsonb,
  CASE WHEN i = 1 THEN %(hash)s ELSE encode(sha256(convert_to((%(head)s + i - 1)::text, 'UTF8')), 'hex') END,
  encode(sha256(convert_to((%(head)s + i)::text, 'UTF8')), 'hex')
FROM generate_series(1, %(count)s) i
"""
SEEDED = ("hub.merge_manager", "hub.audit")
"""The tables `prepare` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""


def _audit(owner: psycopg.Connection[Any], org: str, wg: str) -> None:
    """`AUDIT_ROWS` stand-in rows after the head (module docstring)."""
    found = owner.execute("SELECT seq, hash, at FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
    assert found is not None
    values = {
        "head": int(found[0]),
        "hash": str(found[1]),
        "at": found[2],
        "org": org,
        "wg": wg,
        "target": TARGET,
        "every": AUDIT_ROWS // TARGET_ROWS,
        "freeze": FREEZE_EVERY,
        "count": AUDIT_ROWS,
    }
    owner.execute(_AUDIT, values)
    owner.execute("ANALYZE hub.audit")


def combinations(org: str, wg: str, admin: str) -> dict[str, dict[str, str]]:
    """The filters the measured lists combine with `target`: the merge request's target and the organization's own
    target, alone and with each other filter of the list (the organization's: no row passes most of them, the worst
    case of a window that finds nothing)."""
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


def prepare(checkpoints: Checkpoints, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch) -> Bench:
    """Seed the volume and put the timer around the app (module docstring)."""
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    org, wg, now = str(scene_.org), str(scene_.wg), hub.clock()
    for statement in VOLUME.split(";"):
        owner.execute(statement, {"org": org, "admin": scene_.admin.id, "now": now} if "%(" in statement else None)
    _audit(owner, org, wg)
    admin, reader = scene_.admin.browser, scene_.reader.browser
    path = f"/v1/orgs/{org}/merge-managers"
    audit = f"/v1/orgs/{org}/audit"
    ok(admin.post(path, json={"person_id": scene_.admin.id}))
    timed = {"person_id": scene_.writer.id}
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
    }
    for name, filters in combinations(org, wg, scene_.admin.id).items():
        bench.routes[f"GET /v1/orgs/{{org}}/audit?{name} (admin)"] = listed(admin, filters)
    bench.routes["GET /v1/orgs/{org}/audit?target&wg (member)"] = listed(reader, {"target": TARGET, "wg": wg})
    bench.routes["GET /v1/orgs/{org}/audit?org target (member)"] = listed(reader, {"target": org})
    bench.resets = {
        "POST /v1/orgs/{org}/merge-managers (new)": end_timed,
        "POST /v1/orgs/{org}/merge-managers/{manager}/end": ended_fresh,
    }
    return bench


def _plan(owner: psycopg.Connection[Any], org: str, action: str | None) -> str:
    leaf = "" if action is None else " AND action = %s"
    rows = owner.execute(
        f"EXPLAIN SELECT seq FROM hub.audit WHERE org_id = %s AND target_id = %s{leaf} ORDER BY seq DESC LIMIT %s",
        (org, org, *([] if action is None else [action]), query.TARGET_SCAN),
    ).fetchall()
    return "\n".join(str(row[0]) for row in rows)


def _statements(checkpoints: Checkpoints, org: str, wg: str, admin: str) -> dict[str, float]:
    """The slowest of `STATEMENT_TRIES` runs of the window's one statement per combination, in seconds (ADR-1191)."""
    figures_: dict[str, float] = {}
    with checkpoints.outbox.hub.pool.connection() as connection:
        connection.autocommit = True
        for name, raw in combinations(org, wg, admin).items():
            filters = query.parse_filters(raw)
            window = query.parse_window(raw.get("from"), raw.get("to"))
            clauses, params = ["org_id = %s", query.HIDDEN], list[Any]([UUID(org)])
            for key, value in filters.items():
                if key == "action":
                    clauses.append("(action = %s OR left(action, %s) = %s)")
                    params.extend([value, len(value) + 1, value + "."])
                else:
                    clauses.append(f"{query._FILTER_COLUMNS[key]} = %s")
                    params.append(value)
            window.apply(clauses, params)
            slowest = 0.0
            for _ in range(STATEMENT_TRIES):
                started = time.perf_counter()
                query._target_window(
                    connection, UUID(org), filters=filters, cursor=None, clauses=clauses, params=params, limit=200
                )
                slowest = max(slowest, time.perf_counter() - started)
            figures_[name] = slowest
    return figures_


@pytest.mark.timing
def test_every_route_of_merge_managers_and_the_audit_target_filter_stay_below_100_ms(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = prepare(checkpoints, owner, monkeypatch)
    quiet(migrated_db, *SEEDED)
    org, wg = str(checkpoints.scene.org), str(checkpoints.scene.wg)
    assert "using audit_org_target on" in _plan(owner, org, None), _plan(owner, org, None)
    assert "audit_org_target_action" in _plan(owner, org, "org.merge_freeze"), _plan(owner, org, "org.merge_freeze")
    statements = _statements(checkpoints, org, wg, checkpoints.scene.admin.id)
    for name, seconds in statements.items():
        print("ms statement", name, round(seconds * 1000, 1))
    measured = {name: bench.measure(name) for name in bench.routes}
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}
    assert all(seconds < BOUND_SECONDS for seconds in statements.values()), statements
