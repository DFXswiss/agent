"""U-HUB-webhooks (timing, rule E-87, ADR-1191 sections 2 and 6): the operator's list of GitHub hooks reads each hook's
figures by key and stays within 100 ms however long the feed is (the repair of V-PR2114 of
`docs/platform/hub-call-inventory.md`).

At `HOOKS` hooks and `FEED_ROWS` rows of the feed `hub.github_delivery` spread over them - about two weeks of production
(GitHub sent up to 76,049 deliveries a day in the week of 2026-12-15) - the test fills the kept figures
(`hub.github_hook_delivered`) with the migration's own step (`STEP`, read from the migration file) and times every step,
then times `GET /v1/platform/github-hooks` as ADR-1191 section 2 says (`Timer` around the app's whole stack) with every
statement by the hub's own figures, and asserts the list statement's plan: it reads no row of the feed. Before the
repair the list counted every feed row of each hook (develop 17d7b1eb: 125.8 to 151.6 ms per request at 975,000 rows).

The relay's feed write moves the figures in its own statement (`store.RECORD`): the relay of `RELAYED` deliveries
makes as many statements per delivery as before, and none of them reaches 100 ms."""

from __future__ import annotations

import gc
import re
import time
from collections import Counter
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_doubles.github import webhooks as gh
from agent_hub.http import limits, timing
from agent_hub.webhooks import store
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_webhooks import (
    MIGRATION,
    PATH,
    SHA,
    create,
    fill_step_rows,
    relayed,
    repo,
    secret_of,
)
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet

HOOKS = 450
FEED_ROWS = 975_000
CALLS = 50
WARM = 10
RELAYED = 100
STEP = re.search(r"(INSERT INTO hub\.github_hook_delivered AS k .*?);", MIGRATION.read_text(), re.S)
"""The migration's fill step: one statement per `seq` range of the feed."""
STEP_ROWS = fill_step_rows()
"""The rows of `seq` per fill step, read from the migration as well."""

SEED = f"""
INSERT INTO hub.github_hook (id, owner, secret, created_at, created_by, retired_at)
SELECT {V7}, 'seed-' || i, decode(md5(i::text) || md5(i::text || 'x'), 'hex'),
  %(now)s - interval '30 days' + i * interval '1 s', %(admin)s, CASE WHEN i > 20 THEN %(now)s - interval '1 day' END
  FROM generate_series(1, {HOOKS}) i;
INSERT INTO hub.github_delivery (seq, delivery_id, hook_id, event, action, sent_at, received_at)
SELECT i, 'feed-' || i, h.id, 'push', NULL, %(now)s - interval '15 days',
  %(now)s - interval '15 days' + i * interval '1 s'
  FROM generate_series(1, {FEED_ROWS}) i
  JOIN (SELECT id, row_number() OVER (ORDER BY id) - 1 AS n FROM hub.github_hook) h ON h.n = i %% {HOOKS};
ANALYZE hub.github_hook, hub.github_delivery
"""


def plan(owner: psycopg.Connection[Any], statement: str, params: Any) -> list[str]:
    rows = owner.execute("EXPLAIN (ANALYZE, COSTS OFF) " + statement, params).fetchall()
    return [str(row[0]).strip() for row in rows]


@pytest.mark.timing
def test_the_hook_list_reads_each_hook_s_figures_by_key_at_a_long_feed(
    watch: Watch, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limits of one source
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    operator = admin(watch)
    now = watch.hub.clock()
    for statement in SEED.split(";"):  # through the owner's own connection, outside the hub's figures
        if statement.strip():
            owner.execute(statement, {"now": now, "admin": UUID(operator.id)})
    assert STEP is not None
    # the migration fills a feed written long before, on a stopped hub: the server works off the fresh seed (its
    # checkpoints and autovacuum) before the first timed step, as before the timed calls below
    quiet(migrated_db, "hub.github_hook", "hub.github_delivery")
    steps = []
    for low in range(0, FEED_ROWS, STEP_ROWS):
        started = time.perf_counter()
        owner.execute(
            STEP.group(1).replace("low + step", "%(high)s").replace("low", "%(low)s"),
            {"low": low, "high": low + STEP_ROWS},
        )
        steps.append(time.perf_counter() - started)
    print("fill steps ms", [round(value * 1000, 1) for value in steps])
    assert max(steps) < BOUND_SECONDS
    kept = owner.execute("SELECT sum(deliveries), count(*) FROM hub.github_hook_delivered").fetchall()
    assert [(int(total), int(rows)) for total, rows in kept] == [(FEED_ROWS, HOOKS)]
    quiet(migrated_db, "hub.github_hook", "hub.github_delivery", "hub.github_hook_delivered")
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    timer = Timer(watch.hub.app.middleware_stack)
    monkeypatch.setattr(watch.hub.app, "middleware_stack", timer)
    for _ in range(WARM):
        assert operator.browser.get("/v1/platform/github-hooks").status_code == 200
    gc.collect()
    seen = len(timer.seen)
    for _ in range(CALLS):
        answer = operator.browser.get("/v1/platform/github-hooks")
        assert answer.status_code == 200
    listed = answer.json()["hooks"]
    assert len(listed) == store.MAX_LISTED
    assert [item["owner"] for item in listed] == [f"seed-{i}" for i in range(HOOKS, HOOKS - store.MAX_LISTED, -1)]
    assert answer.json()["truncated"] is True
    assert {item["deliveries"] for item in listed} <= {FEED_ROWS // HOOKS, FEED_ROWS // HOOKS + 1}
    durations = timer.seen[seen:]
    print("GET /v1/platform/github-hooks ms max/p99/median", [round(value, 1) for value in figures(durations)])
    statements = [entry for entry in found.snapshot().statements if "github-hooks" in entry.owner]
    for entry in statements:
        print("statement ms largest", round(entry.largest * 1000, 1), entry.shape.text[:80])
    lines = plan(owner, store.LISTED_HOOKS, (store.MAX_LISTED + 1,))
    print("plan", lines)
    assert not any("github_delivery " in line or line.endswith("github_delivery") for line in lines), lines
    assert max(durations) < BOUND_SECONDS
    assert all(entry.largest < BOUND_SECONDS for entry in statements)


@pytest.mark.timing
def test_the_feed_write_moves_the_figures_without_a_statement_more(
    watch: Watch, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hook = create(admin(watch), "dfx-org", watch)
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    for _ in range(RELAYED):
        delivery = gh.deliver("push", gh.push(repo("dfx-org"), "refs/heads/main", "0" * 40, SHA, 1000), secret_of(hook))
        assert watch.hub.anon.post(PATH, content=delivery.body, headers=delivery.headers).status_code == 200
    with timing.attributed("webhooks.relay"):
        assert relayed(watch) == RELAYED
    made: Counter[str] = Counter()
    for entry in found.snapshot().statements:
        if "webhooks.relay" in entry.owner:
            made[entry.shape.text[:70]] += entry.count
            assert entry.largest < BOUND_SECONDS, entry.shape.text
    print("relay statements per delivery", sum(made.values()) / RELAYED, {k: v / RELAYED for k, v in made.items()})
    assert made[store.RECORD[:70]] == RELAYED  # the feed's write and the figures: one statement per delivery
    assert not any(text.startswith("INSERT INTO hub.github_delivery (") for text in made)
    kept = owner.execute(
        "SELECT deliveries, last_received_at FROM hub.github_hook_delivered WHERE hook_id = %s", (UUID(hook["id"]),)
    ).fetchall()
    newest = owner.execute(
        "SELECT count(*), max(received_at) FROM hub.github_delivery WHERE hook_id = %s", (UUID(hook["id"]),)
    ).fetchall()
    assert [tuple(row) for row in kept] == [tuple(row) for row in newest]
