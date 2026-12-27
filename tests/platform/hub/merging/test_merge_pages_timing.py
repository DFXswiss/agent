"""U-HUB-merging (timing, contracts/changes/LISTS-MERGES.md, ADR-1191): every page of the merge grants, merge requests
and merge managers, with its total, and each whole list answer each call within 100 ms in the hub's process, on a real
PostgreSQL.

Volume of the measured workgroup and organization: 100,000 ended requests - every tenth refused with the 20 blockers a
request keeps at most - and 500 live ones, older than every ended one, so a plan that walks the list's order to find
them passes all of them; 30,000 revoked grants and 199 open ones, 3,000 and 20 of them of one person; 20,000 ended
managers and 99 live ones, each likewise the oldest. Beside them 50,000 requests, 10,000 grants and 10,000 managers
of others. Every total but those of the live rows, of one pull request and of one person is beyond
`pages.TOTAL_MAX`, the most a count reads.

Each call is measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI
stack (`Timer`, `Bench`), every one of its calls below 100 ms - from the first one of the process on, none before the
measurement that does not count -, and so is every statement of the three reads by the hub's own figures
(`agent_hub.http.timing.TIMINGS`)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.http import limits, timing
from agent_hub.merging import pages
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
SELECT {V7}, %(org)s, %(wg)s, 'dfxswiss/api', 1 + n %% 5000, 'develop', repeat('a', 40), 'user', %(admin)s, 'api', {V7},
  'v1', 'ended-key-' || n, CASE WHEN n %% 10 = 0 THEN 'refused' ELSE 'merged' END,
  CASE WHEN n %% 10 <> 0 THEN repeat('c', 40) END, CASE WHEN n %% 10 = 0 THEN 'assessment_failed' END,
  CASE WHEN n %% 10 = 0 THEN ARRAY['draft', 'review1', 'review2', 'checks', 'not_mergeable', 'changes_requested',
    'pr_text', 'merge_criteria', 'protected_path', 'merge_method', 'approvals', 'named_checks', 'quiet_time', 'guard',
    'migrations', 'fork', 'draft_hold', 'base_not_allowed', 'release_base', 'closed'] END,
  %(now)s - n * interval '1 minute', %(now)s, %(now)s FROM generate_series(1, 100000) n;
{_REQUEST}
SELECT {V7}, %(org)s, %(wg)s, 'dfxswiss/front-api', n, 'develop', repeat('a', 40), 'user', %(admin)s, 'api', {V7}, 'v1',
  'live-key-' || n, 'queued', NULL, NULL, NULL, %(now)s - interval '300 days' - n * interval '1 minute', %(now)s, NULL
  FROM generate_series(1, 500) n;
{_REQUEST}
SELECT {V7}, {V7}, {V7}, 'dfxswiss/app', n, 'develop', repeat('a', 40), 'user', {V7}, 'api', {V7}, 'v1',
  'other-key-' || n, 'merged', repeat('c', 40), NULL, NULL, %(now)s, %(now)s, %(now)s FROM generate_series(1, 50000) n;
INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at, revoked_by, revoked_at)
SELECT {V7}, %(org)s, %(wg)s, CASE WHEN n %% 10 = 0 THEN %(person)s::uuid ELSE {V7} END, 'dfxswiss/docs', 'develop',
  false, %(admin)s, %(now)s - n * interval '1 minute',
  %(admin)s, %(now)s FROM generate_series(1, 30000) n;
INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at)
SELECT {V7}, %(org)s, %(wg)s, CASE WHEN n <= 20 THEN %(person)s::uuid ELSE {V7} END, 'dfxswiss/docs', 'b-' || n,
  false, %(admin)s, %(now)s - interval '300 days'
  FROM generate_series(1, 199) n;
INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at)
SELECT {V7}, {V7}, {V7}, {V7}, 'dfxswiss/app', 'develop', false, {V7}, %(now)s FROM generate_series(1, 10000) n;
INSERT INTO hub.merge_manager (id, org_id, person_id, set_by, set_at, ended_by, ended_at)
SELECT {V7}, %(org)s, {V7}, %(admin)s, %(now)s - n * interval '1 minute', %(admin)s, %(now)s
  FROM generate_series(1, 20000) n;
INSERT INTO hub.merge_manager (id, org_id, person_id, set_by, set_at)
SELECT {V7}, %(org)s, {V7}, %(admin)s, %(now)s - interval '300 days' FROM generate_series(1, 99) n;
INSERT INTO hub.merge_manager (id, org_id, person_id, set_by, set_at)
SELECT {V7}, {V7}, {V7}, {V7}, %(now)s FROM generate_series(1, 10000) n
"""
SEEDED = ("hub.merge_request", "hub.merge_grant", "hub.merge_manager")
MORE = pages.TOTAL_MAX + 1
TOTALS = {
    "merge-grants": ("grants", {"": MORE, "open": 199, "revoked": MORE}),
    "merge-requests": ("requests", {"": MORE, "live": 500, "ended": MORE}),
    "merge-managers": ("managers", {"": MORE, "live": 99, "ended": MORE}),
}
"""Per list the name of its rows and the total of each `state` (empty: without one)."""


def _prepare(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], database: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> Bench:
    """Seed the volume, then start the figures and read what the deep pages need: these calls count as well."""
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    values = {"org": str(scene_.org), "wg": str(scene_.wg), "admin": scene_.admin.id, "now": hub.clock()}
    values["person"] = scene_.reader.id
    for statement in VOLUME.split(";"):
        owner.execute(statement, values)
    quiet(database, *SEEDED)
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
    for name, (rows, totals) in TOTALS.items():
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
    person = {"state": "open", "person": scene_.reader.id, "limit": "10"}
    body = read(paths["merge-grants"], person)()
    assert (len(body["grants"]), body["total"]) == (10, 20)
    bench.routes["merge-grants of one person"] = read(paths["merge-grants"], person)
    after = {**person, "before": body["next_before"]}
    bench.routes["merge-grants of one person, second page"] = read(paths["merge-grants"], after)
    return bench


@pytest.mark.timing
def test_every_page_of_the_merge_lists_stays_below_100_ms(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = _prepare(checkpoints, owner, migrated_db, monkeypatch)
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
