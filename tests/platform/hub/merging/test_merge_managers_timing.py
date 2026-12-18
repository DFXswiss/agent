"""U-HUB-merging (timing, ADR-1660 owner decision of 2026-12-18, ADR-1191): the routes of the merge managers and the
audit list's `target` filter answer each call within 100 ms in the hub's process, on a real PostgreSQL.

Volume: 20,000 rows of `hub.merge_manager` of other organizations, and in the measured organization 97 live managers
(the admin and the timed person bring it to 99, one below `managers.MAX_LIVE`) and 1,000 ended ones; `AUDIT_ROWS`
audit rows of the measured organization spread over 50,000 other targets, among them `TARGET_ROWS` rows of the
measured target (every other one `pr.merge_request` of the scene's workgroup). The audit list's plan must read the
measured target's own rows through `audit_org_target`, so its time does not grow with the organization's audit
(production held about 11.8 million rows in all on 2026-12-14, ADR-1191).

Each call is measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI
stack (`Timer`, `Bench`), every one of `CALLS` calls of each route below 100 ms (section 1); the 99th percentile and the
median are printed only as an aid for reports. The writes are measured on a fresh state each call, prepared through the
owner's connection outside the timer: a new manager (the timed person's live row ended before), the same live manager
again, and the end of a fresh live manager."""

from __future__ import annotations

import itertools
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.http import limits
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Bench, Timer, figures, ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet

AUDIT_ROWS = 1_000_000
"""Audit rows of the measured organization written by SQL with stand-in hashes (module docstring)."""
TARGET_ROWS = 400
"""Of them, the rows of the measured target, one in every `AUDIT_ROWS // TARGET_ROWS`."""
TARGET = "0193002d-0000-7000-8000-0000000000aa"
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
  CASE WHEN i %% (2 * %(every)s) = 0 THEN 'pr.merge_request' ELSE 'read.org.audit' END, 'ok',
  %(org)s, CASE WHEN i %% (2 * %(every)s) = 0 THEN %(wg)s::uuid END, 'merge_request',
  CASE WHEN i %% %(every)s = 0 THEN %(target)s ELSE 'other-' || (i %% 50000) END, '{}'::jsonb,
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
        "count": AUDIT_ROWS,
    }
    owner.execute(_AUDIT, values)
    owner.execute("ANALYZE hub.audit")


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

    def target(client: Any, **query: str) -> Callable[[], Any]:
        def call() -> Any:
            body = ok(client.get(audit, params={"target": TARGET, "limit": next(limits_), **query}))
            assert body["rows"]
            assert {row["target_id"] for row in body["rows"]} == {TARGET}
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
        "GET /v1/orgs/{org}/audit?target (admin)": target(admin),
        "GET /v1/orgs/{org}/audit?target&action&wg (admin)": target(admin, action="pr.merge_request", wg=wg),
        "GET /v1/orgs/{org}/audit?target (member)": target(reader, wg=wg),
    }
    bench.resets = {
        "POST /v1/orgs/{org}/merge-managers (new)": end_timed,
        "POST /v1/orgs/{org}/merge-managers/{manager}/end": ended_fresh,
    }
    return bench


def _plan(owner: psycopg.Connection[Any], org: str) -> str:
    rows = owner.execute(
        "EXPLAIN SELECT seq FROM hub.audit WHERE org_id = %s AND target_id = %s ORDER BY seq DESC LIMIT 51",
        (org, TARGET),
    ).fetchall()
    return "\n".join(str(row[0]) for row in rows)


@pytest.mark.timing
def test_every_route_of_merge_managers_and_the_audit_target_filter_stay_below_100_ms(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = prepare(checkpoints, owner, monkeypatch)
    quiet(migrated_db, *SEEDED)
    plan = _plan(owner, str(checkpoints.scene.org))
    assert "audit_org_target" in plan, plan
    measured = {name: bench.measure(name) for name in bench.routes}
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}
