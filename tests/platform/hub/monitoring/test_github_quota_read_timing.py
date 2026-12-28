"""E-87 / ADR-1191 for `GET /v1/platform/github-quota` and `GET /v1/platform/github-quota/identities` (ADR-1914): every
single request of every period holds the bound of 100 ms at a volume above production's.

`hub.github_budget_hour` holds a year of hours of `BUDGETS` identities and `hub.github_budget_count` 30 days of minutes
of `COUNT_BUDGETS` of them (`github_capacity_volume`), the last day of all of them, both also of a second resource,
which the read must leave aside: more identities than a page lists, each full. The mirror holds `PULLS` pull
requests of other authors, among which the hub looks for the logins. The rows reach up to the hub's clock
(`NEWEST_MINUTES`, `NEWEST_HOUR`), so each range is read full. Each request is measured at the hub as ADR-1191 section
2 says, from the request handed to the application to the last byte; the suite's guard holds every statement to the
bound. The figures are printed (`pytest -s`).

The figures of all identities are kept: `KEPT` fills them as the migration does, for the rows this test writes and
renames in bulk, and the pass of the job that keeps the scarcest identity and the free share holds the bound as well,
with a live word of every identity (`WORDS`), also of `MORE_WORDS` further ones.

A request reads the rows of its page by an index, so `MORE_ROWS` further kept identities, more than the platform will
ever use, stand beside them while the requests are measured: the overview, the pages by name and those of the full list
in both orders, from the start and from their middle.
"""

from __future__ import annotations

import gc
import time
from typing import Any

import pytest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agent_hub.github_budgets import jobs, quota
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring import github_capacity_volume as volume
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.quiet import quiet

QUOTA = "/v1/platform/github-quota"
IDENTITIES = "/v1/platform/github-quota/identities"
PULLS = 20_000
LISTED = quota.PAGE
RUNS = 30
"""The requests of each measured page."""
MORE_WORDS = 200
MORE_ROWS = 20_000

SECOND_RESOURCE = """
INSERT INTO {0} SELECT (jsonb_populate_record(b, '{{"resource": "graphql"}}')).* FROM {0} b
"""
NEWEST_MINUTES = """
INSERT INTO hub.github_budget_count (identity, resource, minute, rate_limit, remaining_min, held_read)
SELECT 'installation:' || b, 'core', date_trunc('minute', %(now)s::timestamptz) - make_interval(mins => m), 6750,
  (m * 7 + b) %% 6750, m %% 3
FROM generate_series(1, %(budgets)s) b CROSS JOIN generate_series(0, 1500) m ON CONFLICT DO NOTHING
"""
NEWEST_HOUR = """
INSERT INTO hub.github_budget_hour (identity, resource, hour, rate_limit, remaining_min)
SELECT 'installation:' || b, 'core', date_trunc('hour', %(now)s::timestamptz), 6750, 0
FROM generate_series(1, %(budgets)s) b ON CONFLICT DO NOTHING
"""
KEPT = (
    "TRUNCATE hub.github_held_total, hub.github_quota_identity",
    "INSERT INTO hub.github_held_total (resource, seconds, start, held) SELECT resource, 3600, hour,"
    " sum(held_write + held_read + held_background) FROM hub.github_budget_hour GROUP BY 1, 3",
    "INSERT INTO hub.github_held_total (resource, seconds, start, held) SELECT resource, 60, minute,"
    " sum(held_write + held_read + held_background) FROM hub.github_budget_count GROUP BY 1, 3",
    "INSERT INTO hub.github_quota_identity (resource, identity, last_hour) SELECT resource, identity, max(hour)"
    " FROM hub.github_budget_hour GROUP BY 1, 2",
)
WORDS = """
INSERT INTO hub.github_hub_word (identity, resource, rate_limit, remaining, reset_at, written_at)
SELECT identity, resource, 6750, 3375, %(now)s::timestamptz + interval '30 minutes', %(now)s
FROM hub.github_quota_identity WHERE resource = 'core'
"""
"""A live word of every identity, so a pass of the job adds up all of them and the free share is on every page."""
MORE_IDENTITIES = """
INSERT INTO hub.github_quota_identity (resource, identity, last_hour)
SELECT 'core', 'account:' || 1000 + n, date_trunc('hour', %(now)s::timestamptz) FROM generate_series(1, %(count)s) n
"""
"""Accounts whose logins the job looks for among the pull requests, each with a live word (`WORDS`) in a first run."""
KEPT_ROWS = """
INSERT INTO hub.github_quota_row (resource, identity, last_hour, place, rate_limit, remaining, free_percent, reset_at,
  scarcity)
SELECT 'core', 'key:' || lpad(to_hex(n), 32, '0'), date_trunc('hour', %(now)s::timestamptz),
  '3 ~ ~ key:' || lpad(to_hex(n), 32, '0'), 1000, n %% 1000, (n %% 1000) / 10.0,
  %(now)s::timestamptz + interval '1 hour', (n %% 1000) / 1000.0
FROM generate_series(1, %(count)s) n
"""
ACCOUNTS = (
    # half of the identities are accounts, so the read looks for their logins
    "UPDATE {0} SET identity = 'account:' || split_part(identity, ':', 2)"
    " WHERE split_part(identity, ':', 2)::int % 2 = 0"
)
SEED_PULLS = """
INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, author_id, author_login, head_ref,
  head_sha, base_ref, base_sha, label_ids, labels, created_at, auto_merge, declared_switches, text_seq, text_digest,
  fact_digest, seq, as_of, written_at, source)
SELECT n, 'example-org', 5, n, 'closed', true, false, 1000 + n %% 50, 'dev', 'work', repeat('a', 40), 'develop',
  repeat('b', 40), '{}', '{}', now(), false, '{}', 1, decode(repeat('00', 32), 'hex'),
  decode(repeat('00', 32), 'hex'), 1, now(), now(), 'delivery'
FROM generate_series(1, %s) n
"""


MEASURED = (("GET", QUOTA), ("GET", IDENTITIES))


class HubTime:
    """ADR-1191 section 2 at the hub for both routes (as `test_github_capacity_read_timing.HubTime`)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.seconds: list[float] = []

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or (scope["method"], scope["path"]) not in MEASURED:
            await self.app(scope, receive, send)
            return
        begun = time.perf_counter()

        async def timed_send(message: Message) -> None:
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                self.seconds.append(time.perf_counter() - begun)

        await self.app(scope, receive, timed_send)


def _passes(watch: Watch, name: str) -> None:
    """`RUNS` whole passes of the job, each within the bound."""
    passes = []
    for _run in range(RUNS):
        begun = time.perf_counter()
        jobs.keep_quota(watch.hub)
        passes.append(time.perf_counter() - begun)
    volume.figures(name, passes)
    assert not volume.over(passes)


def _full_list(reader: Any, hub_time: HubTime) -> None:
    """The pages of the full list in both orders, from the start and from the middle of the kept rows."""
    places: dict[str, dict[str, str]] = {"first": {}, "middle": {"after": f"key:{MORE_ROWS // 2:032x}"}}
    for sort in ("scarcest", "name"):
        for place, begins in places.items():
            hub_time.seconds.clear()
            for run in range(RUNS):
                extensions = {} if run == 0 else {"contract": False}
                answer = reader.get(IDENTITIES, params={"range": "90d", "sort": sort, **begins}, extensions=extensions)
                assert answer.status_code == 200, answer.text
                assert (len(answer.json()["identities"]), answer.json()["next_after"] is None) == (quota.ROWS, False)
            volume.figures(f"GET {IDENTITIES}?sort={sort} {place} page", hub_time.seconds)
            assert len(hub_time.seconds) == RUNS
            over = volume.over(hub_time.seconds)
            assert not over, f"GET {IDENTITIES}?sort={sort} {place} page: {len(over)} requests over 100 ms: {over}"


@pytest.mark.timing
def test_every_request_of_every_period_holds_the_bound(
    watch: Watch, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    tables = (volume.HOUR_TABLE, volume.MINUTE_TABLE)
    volume.seed(watch, migrated_db, *tables)
    with migrated_db.admin() as connection:
        connection.execute(NEWEST_MINUTES, {"now": watch.now(), "budgets": volume.BUDGETS})
        connection.execute(NEWEST_HOUR, {"now": watch.now(), "budgets": volume.BUDGETS})
        for table in tables:
            connection.execute(ACCOUNTS.format(table))
            connection.execute(SECOND_RESOURCE.format(table))
        connection.execute(SEED_PULLS, (PULLS,))
        for statement in KEPT:
            connection.execute(statement)
        connection.execute(MORE_IDENTITIES, {"now": watch.now(), "count": MORE_WORDS})
        connection.execute(WORDS, {"now": watch.now()})
    quiet(migrated_db, *tables, "hub.gh_pull", "hub.github_held_total", "hub.github_quota_identity")
    _passes(watch, f"job github_budgets.quota, {volume.BUDGETS + MORE_WORDS} identities")
    with migrated_db.admin() as connection:
        for table in ("hub.github_quota_identity", "hub.github_hub_word", "hub.github_quota_row"):
            connection.execute(f"DELETE FROM {table} WHERE split_part(identity, ':', 2)::int > 1000")
    _passes(watch, f"job github_budgets.quota, {volume.BUDGETS} identities")
    with migrated_db.admin() as connection:
        connection.execute(KEPT_ROWS, {"now": watch.now(), "count": MORE_ROWS})
    quiet(migrated_db, "hub.github_quota_row")
    stack = watch.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(watch.hub.app, "middleware_stack", hub_time)
    reader = admin(watch).browser
    gc.collect()  # the garbage of the seeding, noise the route does not cause
    for range_id in quota.RANGES:
        hub_time.seconds.clear()
        for run in range(RUNS):
            extensions = {} if run == 0 else {"contract": False}
            answer = reader.get(QUOTA, params={"range": range_id}, extensions=extensions)
            assert answer.status_code == 200, answer.text
            found = answer.json()
            # as many lines as a page has at most, each full: a day of minutes, 90 days of hours
            assert (len(found["lines"]), found["next_after"] is None) == (LISTED, False)
            assert any(value is not None for value in found["lines"][0]["values"])
            assert (found["free"]["percent"], found["free"]["live"]) == (50, volume.BUDGETS)
            assert (len(found["overview"]["identities"]), found["overview"]["more"]) == (quota.OVERVIEW, True)
        first = list(hub_time.seconds)
        hub_time.seconds.clear()
        following = {"range": range_id, "after": found["next_after"], "to": found["to"]}
        for _run in range(RUNS):
            rest = reader.get(QUOTA, params=following, extensions={"contract": False}).json()
            # the others, and after them kept identities without an hour, so without a line
            assert (len(rest["lines"]), rest["next_after"] is None) == (volume.BUDGETS - LISTED, False)
            assert (rest["held"], rest["scarcest"]) == (found["held"], found["scarcest"])
        for page, seconds in (("first", first), ("second", list(hub_time.seconds))):
            volume.figures(f"GET {QUOTA}?range={range_id} {page} page", seconds)
            assert len(seconds) == RUNS
            over = volume.over(seconds)
            assert not over, f"GET {QUOTA}?range={range_id} {page} page: {len(over)} requests over 100 ms: {over}"
    _full_list(reader, hub_time)
