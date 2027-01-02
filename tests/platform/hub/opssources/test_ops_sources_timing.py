"""U-HUB-opssources (timing, rule E-87, ADR-1191, ADR-4755): the job and the list of the operations sources.

- Passes of the job `ops.probe` over as many live environments as the hub takes (`store.MAX_LIVE`) beside the rows of
  retired ones. The slowest statement of the job is the row `WORK opssources.probe` of the list of the response times,
  which holds it to its bound.
- The list beside `OLD` retired environments, far more than any hub will see: their rows stay (E-66), so the one
  statement of `GET /v1/platform/ops-sources` sorts all of them for the newest 100. The plans of it and of the expiry,
  which reads every result and ends those of the live ones, are printed, and nothing of that expiry stays.

No test here judges a time (ADR-3753)."""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest

from agent_hub.http import timing
from agent_hub.opssources import jobs, store
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.measured import measured
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.opssources.test_ops_sources import PATH, add, healthy
from tests.platform.hub.quiet import quiet

JOB = "opssources.probe"
RETIRED = 60
"""Retired environments, whose rows stay (E-66)."""
OLD = 20_000
RUNS = 30
ENDED = """
WITH made AS (
  INSERT INTO hub.ops_source (id, kind, name, origin, log_store, token_sha256, created_by, created_at, retired_at)
  SELECT (substr(md5(n::text), 1, 12) || '7' || substr(md5(n::text), 14, 3) || '8' || substr(md5(n::text), 18))::uuid,
    'hub_env', 'hub-env-old-' || n, 'https://hub-a.example', true, sha256(n::text::bytea), %(user)s,
    %(now)s - interval '2 days', %(now)s - interval '1 day' + n * interval '1 second'
  FROM generate_series(1, %(count)s) n RETURNING id
)
INSERT INTO hub.ops_report (source_id, kind, state, colour, value, measured_at, received_at, stale_at, changed_at)
SELECT id, kind, 'outdated', 'grey', '{}'::jsonb, t, t, t + interval '3 minutes', t + interval '3 minutes'
FROM made CROSS JOIN unnest(%(kinds)s::text[]) AS kind CROSS JOIN (SELECT %(now)s - interval '1 day' AS t) AS at
"""
"""Retired environments with every result an environment has, all of them ended."""


@pytest.mark.timing
@pytest.mark.timeout(300)
def test_the_statements_of_a_pass_over_every_environment_are_measured(
    watch: Watch,
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    network: Callable[[Callable[[httpx.Request], httpx.Response]], None],
) -> None:
    operator = admin(watch)
    for number in range(RETIRED):
        source = add(operator, f"hub-env-old-{number}")
        assert operator.browser.post(f"{PATH}/{source['id']}/retire", json={}).status_code == 200
    for number in range(store.MAX_LIVE):
        add(operator, f"hub-env-{number}")
    quiet(migrated_db, "hub.ops_source", "hub.ops_report")
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    stored = []
    # every result changes, each is renewed unchanged, and twice more every result changes
    for answer in (healthy, healthy, lambda request: httpx.Response(502), healthy):
        network(answer)
        with timing.attributed(JOB):
            stored.append(jobs.run(watch.hub.app.state.hub))
        watch.hub.clock.advance(60)
    assert stored == [True] * 4
    statements = [kept for kept in figures.snapshot().statements if kept.owner.endswith(JOB)]
    assert any("UPDATE hub.ops_report" in kept.shape.text for kept in statements)
    slowest = max(statements, key=lambda kept: kept.largest)
    measured(JOB, slowest.largest, slowest.shape.text[:120])


@pytest.mark.timing
@pytest.mark.timeout(300)
def test_the_list_beside_many_retired_sources(
    watch: Watch, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    operator = admin(watch)
    for number in range(store.MAX_LIVE):
        add(operator, f"hub-env-{number}")
    kinds = list(store.EXPECTED[store.HUB_ENV])
    with migrated_db.admin() as connection:
        connection.execute(ENDED, {"user": operator.id, "now": watch.now(), "count": OLD, "kinds": kinds})
    quiet(migrated_db, "hub.ops_source", "hub.ops_report")
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    for _run in range(RUNS):
        # the whole address, by which `scripts/measure_response_time.py` finds this test for the endpoint
        found = operator.browser.get("/v1/platform/ops-sources").json()
        assert (len(found["sources"]), found["truncated"]) == (store.MAX_LISTED, True)
    newest = [f"hub-env-old-{OLD - place}" for place in range(store.MAX_LISTED - store.MAX_LIVE)]
    assert [source["name"] for source in found["sources"][store.MAX_LIVE :]] == newest
    (route,) = [kept for kept in figures.snapshot().routes if kept.route == PATH]
    print(f"{PATH}: the slowest of {route.count} requests {route.largest * 1000:.1f} ms beside {OLD} retired sources")
    now = watch.now()
    later = now + store.STALE_AFTER[store.HUB]
    come = "UPDATE hub.ops_report SET (measured_at, received_at, stale_at) = (%s, %s, %s) WHERE state <> 'outdated'"
    left = "SELECT count(*) FROM hub.ops_report WHERE state <> 'outdated'"
    with migrated_db.admin() as connection:
        before = connection.execute(left).fetchall()
        with connection.transaction(force_rollback=True):  # `ANALYZE` carries the expiry out
            connection.execute(come, (now, now, later))
            for name, query, params in (
                ("list", store.LISTED, (store.MAX_LISTED + 1,)),
                ("expiry", store.EXPIRE, {"outdated": store.OUTDATED, "now": later}),
            ):
                plan = connection.execute(f"EXPLAIN (ANALYZE, BUFFERS) {query}", params).fetchall()
                print("\n".join([f"{name}:", *(str(row[0]) for row in plan)]))
            assert connection.execute(left).fetchall() == [(0,)]
        assert connection.execute(left).fetchall() == before == [(store.MAX_LIVE * len(kinds),)]
