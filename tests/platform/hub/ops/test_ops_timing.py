"""E-87 / ADR-1191 for the operations page (ADR-4753) at a volume far above any real one: `DEVICES` runner devices.

`GET /v1/platform/operations` is asked `RUNS` times in each order with the full page of `LISTED_MAX` items; every single
request is timed by the hub and printed. A pass of `ops.collect`, which runs outside every request, is measured as the
work `ops.collect` of the response times (`measured-work.csv`): the slowest statement of the job, because the bound
holds for each statement and the pass takes a few more with more devices. The work `ops.sources` is measured alike, with
as many live sources as the hub takes, and the work `ops.alerts` with as many firing series as the hub lists. No time
fails this test (docs/a38.md); the list of the response times judges them."""

from __future__ import annotations

import time
from datetime import timedelta

import pytest

from agent_hub.alerts import rules
from agent_hub.alerts.evaluate import SERIES_MAX, STALE_SECONDS
from agent_hub.http import limits, timing
from agent_hub.ops import jobs, store
from agent_hub.opssources import store as registered
from tests.platform.hub.alerts.test_alerts_timing import LISTED
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.measured import measured
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.opssources.test_ops_sources import PATH as SOURCES_PATH
from tests.platform.hub.opssources.test_ops_sources import add
from tests.platform.hub.quiet import quiet

PATH = "/v1/platform/operations"
SEARCH = "/v1/platform/operations/search"
WORK = "ops.collect"
SOURCES_WORK = "ops.sources"
ALERTS_WORK = "ops.alerts"
RETIRED = 60
"""Retired sources, whose rows stay (E-66)."""
OWN = (
    "INSERT INTO hub.alert_state (rule, labels, state, rank, listed, since, value, reason, evaluated_at, stale_at)"
    " SELECT DISTINCT ON (rule) rule, '{}'::jsonb, state, rank, false, since, value, reason, evaluated_at, stale_at"
    " FROM hub.alert_state"
)
"""The own row of every rule, which the evaluation keeps beside those of its series."""
DEVICES = 1000
RUNS = 30
COPIES = """
WITH made AS (
  INSERT INTO hub.principal (id, kind, created_at)
  SELECT (substr(md5(n::text), 1, 12) || '7' || substr(md5(n::text), 14, 3) || '8' || substr(md5(n::text), 18))::uuid,
    'device', %(now)s FROM generate_series(1, %(count)s) n RETURNING id
), copied AS (
  INSERT INTO hub.device SELECT (jsonb_populate_record(NULL::hub.device, to_jsonb(d) || jsonb_build_object(
    'id', m.id, 'name_hint', 'device-' || left(m.id::text, 8)))).*
  FROM hub.device d CROSS JOIN made m WHERE d.id = %(device)s RETURNING id
)
INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at)
SELECT id, 'test', %(now)s, %(now)s FROM copied
"""


@pytest.mark.timing
def test_the_page_and_the_collection_at_volume(
    watch: Watch, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limit of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    with migrated_db.admin() as connection:
        connection.execute(COPIES, {"now": watch.now(), "count": DEVICES, "device": watch.own.id})
    quiet(migrated_db, "hub.device", "hub.device_presence")
    context = watch.hub.app.state.hub
    reader = admin(watch).browser
    fresh = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", fresh)
    passes = []
    for _run in range(5):
        begun = time.perf_counter()
        with timing.attributed(WORK):
            assert jobs.collect_items(context) > DEVICES
        passes.append(time.perf_counter() - begun)
    statements = [found for found in fresh.snapshot().statements if WORK in found.owner]
    assert statements
    print(f"{WORK}: {len(statements)} statements, the longest pass {max(passes) * 1000:.1f} ms")
    measured(WORK, max(found.largest for found in statements), "the slowest statement of the passes")
    for order in store.ORDERS:
        for _run in range(RUNS):
            found = reader.get(PATH, params={"order": order}).json()
            assert (len(found["items"]), found["truncated"]) == (store.LISTED_MAX, True)
            assert found["summary"]["total"] > DEVICES
        for _run in range(RUNS):  # a text many names hold, and one none does: every row is looked at
            for text, hits in (("device-", store.LISTED_MAX), ("no such name", 0)):
                found = reader.post(SEARCH, json={"q": text, "order": order}).json()
                assert len(found["items"]) == hits
    for path, count in ((PATH, RUNS * len(store.ORDERS)), (SEARCH, 2 * RUNS * len(store.ORDERS))):
        (route,) = [found for found in fresh.snapshot().routes if found.route == path]
        assert route.count == count
        print(f"{path}: the slowest of {count} requests {route.largest * 1000:.2f} ms, {route.over} over the bound")


@pytest.mark.timing
def test_the_sources_at_their_bound(watch: Watch, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch) -> None:
    """The work `ops.sources`: as many live sources as the hub takes beside retired ones, every result renewed before
    each pass, so each pass writes every item, and a last one after the clock was set back."""
    for kind in limits.PER_MINUTE:
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    operator = admin(watch)
    for number in range(RETIRED):
        source = add(operator, f"hub-env-old-{number}")
        assert operator.browser.post(f"{SOURCES_PATH}/{source['id']}/retire", json={}).status_code == 200
    for number in range(registered.MAX_LIVE):
        add(operator, f"hub-env-{number}")
    quiet(migrated_db, "hub.ops_source", "hub.ops_report")
    context = watch.hub.app.state.hub
    fresh = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", fresh)
    for _run in range(5):
        watch.hub.clock.advance(60)
        now = watch.now()
        watch.desk.execute(
            "UPDATE hub.ops_report SET state = 'ok', colour = 'green', measured_at = %s, received_at = %s,"
            " stale_at = %s",
            now,
            now,
            now + timedelta(minutes=3),
        )
        with timing.attributed(SOURCES_WORK):
            assert jobs.store_sources(context) == registered.MAX_LIVE
    watch.hub.clock.advance(-10)  # every result lies in the future now, and the pass stores the end of each
    with timing.attributed(SOURCES_WORK):
        assert jobs.store_sources(context) == registered.MAX_LIVE
    assert watch.desk.rows("SELECT count(*) FROM hub.ops_report WHERE state <> 'outdated'") == [(0,)]
    statements = [found for found in fresh.snapshot().statements if SOURCES_WORK in found.owner]
    assert statements
    measured(SOURCES_WORK, max(found.largest for found in statements), "the slowest statement of the passes")


@pytest.mark.timing
def test_the_alerts_at_their_bound(watch: Watch, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch) -> None:
    """The work `ops.alerts`: every rule fires with as many series as the hub lists one by one, and every evaluation is
    a new one, so each pass writes every item."""
    watch.desk.execute(LISTED, [rule.id for rule in rules.RULES], SERIES_MAX)
    watch.desk.execute(OWN)
    quiet(migrated_db, "hub.alert_state")
    context = watch.hub.app.state.hub
    fresh = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", fresh)
    for _run in range(5):
        watch.hub.clock.advance(60)
        now = watch.now()
        end = now + timedelta(seconds=STALE_SECONDS)
        watch.desk.execute("UPDATE hub.alert_state SET evaluated_at = %s, stale_at = %s", now, end)
        with timing.attributed(ALERTS_WORK):
            assert jobs.store_alerts(context) == len(rules.RULES) * SERIES_MAX
    statements = [found for found in fresh.snapshot().statements if ALERTS_WORK in found.owner]
    assert statements
    measured(ALERTS_WORK, max(found.largest for found in statements), "the slowest statement of the passes")
