"""U-HUB-merging (timing, contracts/changes/LISTS-MERGES.md, ADR-1191): every page of the merge grants, merge requests
and merge managers, with its total, and each whole list answer each call within the maximum in the hub's process, on a
real PostgreSQL.

Volume of the measured workgroup and organization: 100,000 ended requests - every tenth refused with the 20 blockers a
request keeps at most - and 500 live ones, older than every ended one, so a plan that walks the list's order to find
them passes all of them; 30,000 revoked grants and 199 open ones, 3,000 and 20 of them of one person; 20,000 ended
managers and 99 live ones, each likewise the oldest; 12,000 ended requests of one pull request. Beside them 50,000
requests, 10,000 grants and 10,000 managers of others. Every total but those of the live rows, of most pull requests
and of one person is beyond `pages.TOTAL_MAX`, the most a count reads.

The backlog is the other way round: 100,000 live requests, all newer than the 15 ended ones, and as many open grants
(200) and live managers (100) as the hub allows, newer than the 15 revoked and the 15 ended ones. So a page or a count
of the ended rows that passes the live ones passes all of them (red on the old state: it counted them all).

In both volumes no count reads more than `pages.TOTAL_MAX` + 1 rows of its list and no page, the first one or a later
one, more than the one row beyond its limit, by the plan PostgreSQL ran, before the seeded tables have statistics and
after; only the open grants and the live managers are read whole (`pages.Kind.few`).

Each call is measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI
stack (`Timer`, `Bench`), every one of its calls below the maximum - from the first one of the process on, none before
the measurement that does not count -, and so is every statement of the three reads by the hub's own figures
(`agent_hub.http.timing.TIMINGS`).

The timed tests run only in a measuring run of the response times (ADR-3753). The rows each read takes are judged in
every test run by `test_no_read_of_the_merge_lists_takes_more_rows_than_its_bound`, with the plans PostgreSQL chooses
itself: the same lists of both kinds with fewer rows (`SMALL`), and counts that stop after `SMALL_MORE` rows instead of
`pages.TOTAL_MAX` + 1."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.events import paging
from agent_hub.http import limits, timing
from agent_hub.merging import grants, managers, pages, requests
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Bench, Timer, figures, ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import grants_path, managers_path, requests_path
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet

CALLS, DEEP = 40, 8
"""The calls of each page, and the pages of 200 rows passed before the deep one."""
_REQUEST = (
    "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin,"
    " grant_id, policy_version, idempotency_key, state, merge_sha, reason, blockers, created_at, updated_at, ended_at)"
)
VOLUME = f"""
{_REQUEST}
SELECT {V7}, %(org)s, %(wg)s, 'dfxswiss/api', 1 + n %% %(pulls)s, 'develop', repeat('a', 40), 'user', %(admin)s,
  'api', {V7}, 'v1', 'ended-key-' || n, CASE WHEN n %% 10 = 0 THEN 'refused' ELSE 'merged' END,
  CASE WHEN n %% 10 <> 0 THEN repeat('c', 40) END, CASE WHEN n %% 10 = 0 THEN 'assessment_failed' END,
  CASE WHEN n %% 10 = 0 THEN ARRAY['draft', 'review1', 'review2', 'checks', 'not_mergeable', 'changes_requested',
    'pr_text', 'merge_criteria', 'protected_path', 'merge_method', 'approvals', 'named_checks', 'quiet_time', 'guard',
    'migrations', 'fork', 'draft_hold', 'base_not_allowed', 'release_base', 'closed'] END,
  %(now)s - n * interval '1 minute', %(now)s, %(now)s FROM generate_series(1, %(requests)s) n;
{_REQUEST}
SELECT {V7}, %(org)s, %(wg)s, 'dfxswiss/front-api', n, 'develop', repeat('a', 40), 'user', %(admin)s, 'api', {V7}, 'v1',
  'live-key-' || n, 'queued', NULL, NULL, NULL, %(now)s - interval '300 days' - n * interval '1 minute', %(now)s, NULL
  FROM generate_series(1, %(live)s) n;
{_REQUEST}
SELECT {V7}, %(org)s, %(wg)s, 'dfxswiss/docs', 1, 'develop', repeat('a', 40), 'user', %(admin)s, 'api', {V7}, 'v1',
  'many-key-' || n, 'merged', repeat('c', 40), NULL, NULL, %(now)s - interval '200 days' - n * interval '1 minute',
  %(now)s, %(now)s FROM generate_series(1, %(many)s) n;
{_REQUEST}
SELECT {V7}, {V7}, {V7}, 'dfxswiss/app', n, 'develop', repeat('a', 40), 'user', {V7}, 'api', {V7}, 'v1',
  'other-key-' || n, 'merged', repeat('c', 40), NULL, NULL, %(now)s, %(now)s, %(now)s
  FROM generate_series(1, %(others)s) n;
INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at, revoked_by, revoked_at)
SELECT {V7}, %(org)s, %(wg)s, CASE WHEN n %% 10 = 0 THEN %(person)s::uuid ELSE {V7} END, 'dfxswiss/docs', 'develop',
  false, %(admin)s, %(now)s - n * interval '1 minute',
  %(admin)s, %(now)s FROM generate_series(1, %(grants)s) n;
INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at)
SELECT {V7}, %(org)s, %(wg)s, CASE WHEN n <= 20 THEN %(person)s::uuid ELSE {V7} END, 'dfxswiss/docs', 'b-' || n,
  false, %(admin)s, %(now)s - interval '300 days'
  FROM generate_series(1, 199) n;
INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at)
SELECT {V7}, {V7}, {V7}, {V7}, 'dfxswiss/app', 'develop', false, {V7}, %(now)s
  FROM generate_series(1, %(others)s / 5) n;
INSERT INTO hub.merge_manager (id, org_id, person_id, set_by, set_at, ended_by, ended_at)
SELECT {V7}, %(org)s, {V7}, %(admin)s, %(now)s - n * interval '1 minute', %(admin)s, %(now)s
  FROM generate_series(1, %(managers)s) n;
INSERT INTO hub.merge_manager (id, org_id, person_id, set_by, set_at)
SELECT {V7}, %(org)s, {V7}, %(admin)s, %(now)s - interval '300 days' FROM generate_series(1, 99) n;
INSERT INTO hub.merge_manager (id, org_id, person_id, set_by, set_at)
SELECT {V7}, {V7}, {V7}, {V7}, %(now)s FROM generate_series(1, %(others)s / 5) n
"""
_BACKLOG_ENDED = "%(now)s - interval '300 days' - n * interval '1 minute'"
BACKLOG = f"""
{_REQUEST}
SELECT {V7}, %(org)s, %(wg)s, 'dfxswiss/api', n, 'develop', repeat('a', 40), 'user', %(admin)s, 'api', {V7}, 'v1',
  'live-key-' || n, 'queued', NULL, NULL, NULL, %(now)s - n * interval '1 minute', %(now)s, NULL
  FROM generate_series(1, %(requests)s) n;
{_REQUEST}
SELECT {V7}, %(org)s, %(wg)s, 'dfxswiss/api', n, 'develop', repeat('a', 40), 'user', %(admin)s, 'api', {V7}, 'v1',
  'ended-key-' || n, 'merged', repeat('c', 40), NULL, NULL, {_BACKLOG_ENDED}, %(now)s, %(now)s
  FROM generate_series(1, 15) n;
INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at)
SELECT {V7}, %(org)s, %(wg)s, {V7}, 'dfxswiss/docs', 'b-' || n, false, %(admin)s, %(now)s - n * interval '1 minute'
  FROM generate_series(1, {grants.MAX_OPEN}) n;
INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at, revoked_by, revoked_at)
SELECT {V7}, %(org)s, %(wg)s, {V7}, 'dfxswiss/docs', 'develop', false, %(admin)s, {_BACKLOG_ENDED}, %(admin)s, %(now)s
  FROM generate_series(1, 15) n;
INSERT INTO hub.merge_manager (id, org_id, person_id, set_by, set_at)
SELECT {V7}, %(org)s, {V7}, %(admin)s, %(now)s - n * interval '1 minute'
  FROM generate_series(1, {managers.MAX_LIVE}) n;
INSERT INTO hub.merge_manager (id, org_id, person_id, set_by, set_at, ended_by, ended_at)
SELECT {V7}, %(org)s, {V7}, %(admin)s, {_BACKLOG_ENDED}, %(admin)s, %(now)s FROM generate_series(1, 15) n
"""
SEEDED = ("hub.merge_request", "hub.merge_grant", "hub.merge_manager")
MORE = pages.TOTAL_MAX + 1
FULL = {"requests": 100_000, "pulls": 5_000, "live": 500, "many": 12_000, "others": 50_000}
FULL |= {"grants": 30_000, "managers": 20_000}
"""The rows of the volumes the timed tests measure at (module docstring)."""
SMALL = {"requests": 3_000, "pulls": 100, "live": 300, "many": 1_000, "others": 3_000}
SMALL |= {"grants": 60_000, "managers": 60_000}
"""The rows of the volumes every test run reads. The open grants and the live managers of others, a fifth of `others`
each, are more than twice `SMALL_MORE`, so a count that walks their whole index passes its bound. With fewer revoked
grants and ended managers beside them, PostgreSQL reads those tables whole for these counts, though an index fits."""
SMALL_MORE = 251
"""The most a count reads on the small volumes: fewer rows than each list whose count is to stop early, and more than
the open grants and the live managers the hub allows at most, which are read whole."""
Totals = Mapping[str, tuple[str, Mapping[str, int]]]
"""Per list the name of its rows and the total of each `state` (empty: without one)."""
TOTALS: Totals = {
    "merge-grants": ("grants", {"": MORE, "open": 199, "revoked": MORE}),
    "merge-requests": ("requests", {"": MORE, "live": 500, "ended": MORE}),
    "merge-managers": ("managers", {"": MORE, "live": 99, "ended": MORE}),
}
OPEN, LIVE = grants.MAX_OPEN, managers.MAX_LIVE
BACKLOG_TOTALS: Totals = {
    "merge-grants": ("grants", {"": OPEN + 15, "open": OPEN, "revoked": 15}),
    "merge-requests": ("requests", {"": MORE, "live": MORE, "ended": 15}),
    "merge-managers": ("managers", {"": LIVE + 15, "live": LIVE, "ended": 15}),
}


def _rows_read(plan: Mapping[str, Any], table: str) -> int:
    """The rows every scan of `table` below `plan` read, also those a filter removed."""
    read = 0
    if plan.get("Relation Name") == table:
        removed = plan.get("Rows Removed by Filter", 0) + plan.get("Rows Removed by Index Recheck", 0)
        read = round((plan["Actual Rows"] + removed) * plan["Actual Loops"])
    return read + sum(_rows_read(part, table) for part in plan.get("Plans", ()))


def _no_read_passes_its_bound(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], when: str, more: int = MORE
) -> None:
    """Every count and every page of the three lists, run as its request runs it, reads at most `more` rows or one
    more than its limit of its table."""
    window = paging.page(None, "10", str)
    later = replace(window, before=(checkpoints.outbox.hub.clock() - timedelta(days=1), uuid7()))
    asks = {f"live={live}": pages.Asked(window, live) for live in (None, True, False)}
    counts = [(kind, name, ask) for kind in (requests.KIND, grants.KIND, managers.KIND) for name, ask in asks.items()]
    counts += [
        (requests.ONE_PULL, f"one pull request, live={live}", pages.Asked(window, live, *only))
        for only in (requests.only_pull("DFXswiss/docs", 1), requests.only_pull("DFXswiss/api", 77))
        for live in (None, True, False)
    ]
    reads = [("count", pages.SNAPSHOT, pages._count(kind, ask), more, kind, name, ask) for kind, name, ask in counts]
    for kind, name, ask in counts:
        if kind in (grants.KIND, managers.KIND) and ask.live:
            continue
        after = replace(ask, window=later)
        rows = window.limit + 1
        reads += [
            ("first page", pages.SNAPSHOT, pages._page(kind, ask), rows, kind, name, ask),
            ("later page", pages.ORDERED, pages._page(kind, after), rows, kind, name, after),
        ]
    for what, settings, statement, bound, kind, name, ask in reads:
        scope = checkpoints.scene.org if kind is managers.KIND else checkpoints.scene.wg
        values = {"scope": scope, "bound": more, "rows": window.limit + 1, **ask.params}
        if ask.window.before is not None:
            values["at"], values["id"] = ask.window.before
        with owner.transaction():
            owner.execute(settings)
            explained = owner.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {statement}", values).fetchone()
        assert explained is not None
        [found] = explained[0]
        read = _rows_read(found["Plan"], kind.table.removeprefix("hub."))
        print(f"{when}: {what} of {kind.table} {name}: {read} rows, {found['Execution Time']:.1f} ms")
        assert read <= bound, (when, what, kind.table, name, found)


def _values(checkpoints: Checkpoints, sizes: Mapping[str, int]) -> dict[str, Any]:
    """The parameters of the statements of a volume of `sizes`."""
    scene_ = checkpoints.scene
    values: dict[str, Any] = {"org": str(scene_.org), "wg": str(scene_.wg), "admin": scene_.admin.id}
    return {**values, "now": checkpoints.outbox.hub.clock(), "person": scene_.reader.id, **sizes}


@pytest.mark.parametrize("volume", [VOLUME, BACKLOG], ids=["ended", "live backlog"])
def test_no_read_of_the_merge_lists_takes_more_rows_than_its_bound(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], volume: str
) -> None:
    """No count reads more rows of its list than its bound and no page, the first or a later one, more than the one row
    beyond its limit, by the plan PostgreSQL ran, before the tables have statistics and after: also where a few live
    rows lie behind thousands of ended ones, and where a few ended ones lie behind thousands of live ones."""
    for table in SEEDED:  # no statistics of the seed before the first reads
        owner.execute(f"ALTER TABLE {table} SET (autovacuum_enabled = false)")
    values = _values(checkpoints, SMALL)
    for statement in volume.split(";"):
        owner.execute(statement, values)
    _no_read_passes_its_bound(checkpoints, owner, "before the statistics", SMALL_MORE)
    owner.execute("ANALYZE " + ", ".join(SEEDED))
    _no_read_passes_its_bound(checkpoints, owner, "after the statistics", SMALL_MORE)


def _prepare(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    database: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    *,
    volume: str,
    expected: Totals,
) -> Bench:
    """Seed the volume, then start the figures and read what the deep pages need: these calls count as well."""
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    values = _values(checkpoints, FULL)
    for statement in volume.split(";"):
        owner.execute(statement, values)
    _no_read_passes_its_bound(checkpoints, owner, "before the statistics")
    quiet(database, *SEEDED)
    _no_read_passes_its_bound(checkpoints, owner, "after the statistics")
    monkeypatch.setattr(timing, "TIMINGS", timing.Timings())
    reader = scene_.reader.browser

    def read(path: str, params: dict[str, str]) -> Callable[[], Any]:
        """The read one second later on the hub's clock, so no two signed requests carry the same time."""

        def call() -> Any:
            hub.clock.advance(1)
            return ok(reader.get(path, params=params))

        return call

    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    bench = Bench(checkpoints, timer)
    paths = {
        "merge-grants": grants_path(checkpoints),
        "merge-requests": requests_path(checkpoints),
        "merge-managers": managers_path(checkpoints),
    }
    for name, (rows, totals) in expected.items():
        bench.routes[f"{name} whole"] = read(paths[name], {})
        for state, total in totals.items():
            only = {"state": state} if state else {}
            for limit in ("10", "200"):
                bench.routes[f"{name} {state or 'all'} first {limit}"] = read(paths[name], {**only, "limit": limit})
            body = read(paths[name], {**only, "limit": "200"})()
            assert body["total"] == total, (name, state)
            assert len(body[rows]) == min(total, 200), (name, state)
            if total < MORE:
                continue
            for _ in range(DEEP):
                body = read(paths[name], {**only, "limit": "200", "before": body["next_before"]})()
            deep = {**only, "limit": "200", "before": body["next_before"]}
            bench.routes[f"{name} {state or 'all'} deep 200"] = read(paths[name], deep)
    if volume is VOLUME:
        _single(checkpoints, bench, paths, read)
    return bench


def _single(
    checkpoints: Checkpoints,
    bench: Bench,
    paths: Mapping[str, str],
    read: Callable[[str, dict[str, str]], Callable[[], Any]],
) -> None:
    """The pages of one pull request and of one person, read once here as well."""
    many = {"repo": "DFXswiss/docs", "number": "1", "limit": "10"}
    for label, query in (("", many), (", ended", {**many, "state": "ended"})):
        assert read(paths["merge-requests"], query)()["total"] == MORE
        bench.routes[f"merge-requests of the pull request with most{label}"] = read(paths["merge-requests"], query)
    one = {"repo": "DFXswiss/api", "number": "77", "limit": "10"}
    for label, query in (("", one), (", ended", {**one, "state": "ended"})):
        body = read(paths["merge-requests"], query)()
        assert (len(body["requests"]), body["total"]) == (10, 20)  # more than the page, so the hub counts them
        bench.routes[f"merge-requests of one pull request{label}"] = read(paths["merge-requests"], query)
        after = {**query, "before": body["next_before"]}
        bench.routes[f"merge-requests of one pull request{label}, second page"] = read(paths["merge-requests"], after)
    live = {"repo": "DFXswiss/front-api", "number": "77", "state": "live"}
    assert read(paths["merge-requests"], live)()["total"] == 1
    bench.routes["merge-requests of one pull request, live"] = read(paths["merge-requests"], live)
    person = {"state": "open", "person": checkpoints.scene.reader.id, "limit": "10"}
    body = read(paths["merge-grants"], person)()
    assert (len(body["grants"]), body["total"]) == (10, 20)
    bench.routes["merge-grants of one person"] = read(paths["merge-grants"], person)
    after = {**person, "before": body["next_before"]}
    bench.routes["merge-grants of one person, second page"] = read(paths["merge-grants"], after)


def _hold(bench: Bench) -> None:
    """Every call of the bench, those of its preparation included, and every statement of them stay below the bound."""
    first = list(bench.timer.seen)
    measured = {"the calls before, from the first one on": first}
    measured |= {name: bench.measure(name, CALLS, warm=0) for name in bench.routes}
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}
    statements = [item for item in timing.TIMINGS.snapshot().statements if "/merge-" in item.owner]
    assert statements
    slowest = max(statements, key=lambda item: item.largest)
    print(f"ms slowest statement {slowest.largest * 1000:.1f} {slowest.owner} {slowest.shape.text[:80]!r}")
    assert slowest.largest < BOUND_SECONDS, slowest


@pytest.mark.timing
def test_every_page_of_the_merge_lists_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    _hold(_prepare(checkpoints, owner, migrated_db, monkeypatch, volume=VOLUME, expected=TOTALS))


@pytest.mark.timing
def test_a_large_live_backlog_before_few_ended_rows_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    _hold(_prepare(checkpoints, owner, migrated_db, monkeypatch, volume=BACKLOG, expected=BACKLOG_TOTALS))
