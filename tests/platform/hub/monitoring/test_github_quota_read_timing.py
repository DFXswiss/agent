"""E-87 / ADR-1191 for `GET /v1/platform/github-quota` and `GET /v1/platform/github-quota/identities` (ADR-1914): every
single request of every period holds the maximum at a volume above production's.

`hub.github_budget_hour` holds a year of hours of `BUDGETS` identities and `hub.github_budget_count` 30 days of minutes
of `COUNT_BUDGETS` of them (`github_capacity_volume`), the last day of all of them, both also of a second resource,
which the read must leave aside: more identities than a page lists, each full. The mirror holds `PULLS` pull
requests of other authors, among which the hub looks for the logins. The rows reach up to the hub's clock
(`NEWEST_MINUTES`, `NEWEST_HOUR`), so each range is read full. Each request is measured at the hub as ADR-1191 section
2 says, from the request handed to the application to the last byte; the suite's guard holds every statement to the
bound. The figures are printed (`pytest -s`).

The figures of all identities are kept: `KEPT` fills them as the migration does, for the rows this test writes and
renames in bulk, and the pass of the job that keeps the scarcest identity, the free share and the order holds the bound
as well, with a live word of every identity (`WORDS`), also of `MORE_WORDS` further ones.

A request reads the rows of its page by an index, so `FRESH` further identities of this hour, more than the platform
will ever use, and `STALE` ones whose only hour is `STALE_DAYS` old, which the periods up to 30 days do not show, stand
beside them while the requests are measured: the chart, the overview and the pages of the full list in both orders, from
the start and from their middle. The job itself keeps them, in `PASSES` passes that each find another order while the
first of them go out of `quota.GENERATION_KEPT`, and in one that finds the last order again. With so many a pass takes
as many statements more as there are chunks, so not the pass but each statement of it holds the bound; every statement
is timed by its name (`Timed`).
"""

from __future__ import annotations

import gc
import time
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from typing import Any

import pytest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agent_hub.github_budgets import jobs, quota
from agent_hub.http import limits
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
FRESH = 20_000
STALE = 20_000
STALE_DAYS = 40
PASSES = 8
"""The passes with all of them, a minute apart: the last one removes the order of the first."""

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
    # an hour never holds less than its minutes: the fold writes both in one transaction
    "INSERT INTO hub.github_held_total AS t (resource, seconds, start, held) SELECT resource, 3600,"
    " date_trunc('hour', minute, 'UTC'), sum(held_write + held_read + held_background) FROM hub.github_budget_count"
    " GROUP BY 1, 3 ON CONFLICT (resource, seconds, start) DO UPDATE SET held = GREATEST(t.held, EXCLUDED.held)",
    "INSERT INTO hub.github_quota_identity (resource, identity, last_hour) SELECT resource, identity, max(hour)"
    " FROM hub.github_budget_hour GROUP BY 1, 2",
)
WORDS = """
INSERT INTO hub.github_hub_word (identity, resource, rate_limit, remaining, reset_at, written_at)
SELECT identity, resource, 6750, 3375, %(now)s::timestamptz + interval '30 minutes', %(now)s
FROM hub.github_quota_identity
WHERE resource = 'core' AND last_hour >= date_trunc('hour', %(now)s::timestamptz) ON CONFLICT DO NOTHING
"""
"""A live word of every identity of this hour, so a pass of the job multiplies the shares of all of them and the free
share is on every page."""
MORE_ACCOUNTS = """
INSERT INTO hub.github_budget_hour (identity, resource, hour, rate_limit, remaining_min)
SELECT 'account:' || 1000 + n, 'core', date_trunc('hour', %(now)s::timestamptz), 6750, 3375
FROM generate_series(1, %(count)s) n
"""
"""Accounts whose logins the job looks for among the pull requests, each with a live word (`WORDS`) in a first run."""
KEYS = """
INSERT INTO hub.github_budget_hour (identity, resource, hour, rate_limit, remaining_min)
SELECT 'key:' || md5(%(name)s || n), 'core',
  date_trunc('hour', %(now)s::timestamptz) - make_interval(days => %(days)s), 6750, 3375
FROM generate_series(1, %(count)s) n
"""
"""Tokens with one hour each; the trigger `github_budget_hour_kept` keeps the identities."""
TURNED = """
UPDATE hub.github_hub_word SET remaining = 1000 + %(number)s
WHERE identity = (SELECT identity FROM hub.github_hub_word ORDER BY identity DESC OFFSET %(number)s LIMIT 1)
"""
"""A word that moves another identity to the start of the order by what is left."""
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


NAMES = {value: name for name, value in vars(quota).items() if name.isupper() and isinstance(value, str)}


class Timed:
    """A connection that keeps how long each statement of `quota` took, by its name there."""

    def __init__(self, connection: Any, seconds: dict[str, list[float]]) -> None:
        self.connection = connection
        self.seconds = seconds

    def execute(self, statement: Any, values: Any = ()) -> Any:
        begun = time.perf_counter()
        done = self.connection.execute(statement, values)
        self.seconds[NAMES.get(statement, "of store")].append(time.perf_counter() - begun)
        return done


def _statements(title: str, seconds: dict[str, list[float]]) -> None:
    """The longest run of each statement, each within the bound."""
    for name, taken in sorted(seconds.items()):
        print(f"{title} statement {name}: runs={len(taken)} max_ms={max(taken) * 1000:.2f}")
        assert not volume.over(taken), (title, name, volume.over(taken))


def _many(watch: Watch, database: HubDatabase) -> None:
    """The passes of the job with `FRESH` and `STALE` further identities (module docstring)."""
    with database.admin() as connection:
        for name, count, days in (("fresh", FRESH, 0), ("stale", STALE, STALE_DAYS)):
            connection.execute(KEYS, {"now": watch.now(), "name": name, "count": count, "days": days})
        connection.execute(WORDS, {"now": watch.now()})
    quiet(database, volume.HOUR_TABLE, "hub.github_quota_identity", "hub.github_hub_word")
    passes: list[float] = []
    seconds: dict[str, list[float]] = defaultdict(list)
    for number in range(PASSES + 1):
        if number < PASSES:  # the one after them finds the last order again
            with database.admin() as connection:
                connection.execute(TURNED, {"number": number})
        with watch.hub.pool.connection() as connection, connection.transaction():
            begun = time.perf_counter()
            quota.keep_scarcest(Timed(connection, seconds), watch.now())
            passes.append(time.perf_counter() - begun)
        if number < PASSES - 1:
            watch.hub.clock.advance(60)
    volume.figures(f"job github_budgets.quota, {volume.BUDGETS + FRESH + STALE} identities", passes)
    _statements("job", seconds)
    named = {"ORDERS_REMOVED", "PAGES_REMOVED", "PAGES_INSERT", "ROWS_UPSERT", "SEEN", "CONFIRMED"}
    assert named <= seconds.keys()
    with database.admin() as connection:
        kept = connection.execute("SELECT count(*) FROM hub.github_quota_order").fetchone()
    assert kept is not None
    assert kept[0] < PASSES
    quiet(database, "hub.github_quota_row", "hub.github_quota_page")


def _reads(watch: Watch, now: datetime) -> None:
    """Every statement of both reads by its name, in every period: the first page, and the next one, which names the
    order and the window of the first."""
    sorts: Sequence[quota.Sort] = ("scarcest", "name")
    firsts: dict[str, list[float]] = defaultdict(list)
    nexts: dict[str, list[float]] = defaultdict(list)
    with watch.hub.pool.connection() as connection:
        first, following = Timed(connection, firsts), Timed(connection, nexts)
        for _run in range(RUNS):
            for range_id in quota.RANGES:
                found = quota.read(first, range_id, now)
                assert found.following is not None
                after = quota.read(following, range_id, now, found.following, found.end)
                assert (after.start, after.end, len(after.lines)) == (found.start, found.end, quota.PAGE)
                for sort in sorts:
                    page = quota.identities(first, range_id, now, sort)
                    assert page.following is not None
                    assert len(quota.identities(following, range_id, now, sort, page.following).rows) == quota.ROWS
    _statements("first page", firsts)
    _statements("next page", nexts)
    # a page after the first reads the order it names, never the newest one
    assert ("NEWEST" in firsts, "PINNED" in firsts) == (True, False)
    assert ("NEWEST" in nexts, len(nexts["PINNED"])) == (False, 3 * RUNS * len(quota.RANGES))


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
    """The pages of the full list in both orders, from the start and from the middle, of the period that leaves the
    identities of long ago out and of the one that shows them."""
    for range_id, count in (("1h", volume.BUDGETS + FRESH), ("90d", volume.BUDGETS + FRESH + STALE)):
        for sort in ("scarcest", "name"):
            begins: dict[str, str] = {}
            for place in ("first", "middle", "last"):
                hub_time.seconds.clear()
                for run in range(RUNS):
                    extensions = {} if run == 0 else {"contract": False}
                    params = {"range": range_id, "sort": sort, **begins}
                    answer = reader.get(IDENTITIES, params=params, extensions=extensions)
                    assert answer.status_code == 200, answer.text
                    found = answer.json()
                    rows = volume.BUDGETS if place == "last" else quota.ROWS
                    assert (len(found["identities"]), found["next_after"] is None) == (rows, place == "last")
                name = f"GET {IDENTITIES}?range={range_id}&sort={sort} {place} page"
                volume.figures(name, hub_time.seconds)
                assert len(hub_time.seconds) == RUNS
                over = volume.over(hub_time.seconds)
                assert not over, f"{name}: {len(over)} requests over the maximum: {over}"
                if place != "last":
                    generation = found["next_after"].partition(".")[0]
                    following = count // 2 if place == "first" else count - volume.BUDGETS
                    begins = {"after": f"{generation}.{following}"}


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_every_request_of_every_period_holds_the_bound(
    watch: Watch, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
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
        connection.execute(MORE_ACCOUNTS, {"now": watch.now(), "count": MORE_WORDS})
        connection.execute(WORDS, {"now": watch.now()})
    quiet(migrated_db, *tables, "hub.gh_pull", "hub.github_held_total", "hub.github_quota_identity")
    _passes(watch, f"job github_budgets.quota, {volume.BUDGETS + MORE_WORDS} identities")
    with migrated_db.admin() as connection:
        for table in (volume.HOUR_TABLE, "hub.github_quota_identity", "hub.github_hub_word"):
            connection.execute(f"DELETE FROM {table} WHERE split_part(identity, ':', 2)::int > 1000")
    _passes(watch, f"job github_budgets.quota, {volume.BUDGETS} identities")
    _many(watch, migrated_db)
    _reads(watch, watch.now())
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
            # the product of so many halves is next to nothing, and none of them is used up
            assert (found["free"]["percent"], found["free"]["live"]) == (0.1, volume.BUDGETS + FRESH)
            assert (len(found["overview"]["identities"]), found["overview"]["more"]) == (quota.OVERVIEW, True)
        first = list(hub_time.seconds)
        hub_time.seconds.clear()
        following = {"range": range_id, "after": found["next_after"], "to": found["to"]}
        for _run in range(RUNS):
            rest = reader.get(QUOTA, params=following, extensions={"contract": False}).json()
            assert (len(rest["lines"]), rest["next_after"] is None) == (LISTED, False)
            assert (rest["held"], rest["scarcest"]) == (found["held"], found["scarcest"])
        for page, seconds in (("first", first), ("second", list(hub_time.seconds))):
            volume.figures(f"GET {QUOTA}?range={range_id} {page} page", seconds)
            assert len(seconds) == RUNS
            over = volume.over(seconds)
            assert not over, f"GET {QUOTA}?range={range_id} {page} page: {len(over)} requests over the maximum: {over}"
    _full_list(reader, hub_time)
