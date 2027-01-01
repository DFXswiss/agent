"""E-87 / ADR-1191 for the overview page of a GitHub owner (ADR-2895): `GET /v1/orgs/{org}/github/{owner}` and
`GET /v1/orgs/{org}/github/{owner}/entries` with each kind of filter, at its first page and one from the end, within
the maximum, each single request by the hub's own clock and not rounded (ADR-1191 section 2, `agent_hub.http.timing`),
and each statement. The client's times are printed beside them, by the filter.

The volume, seeded as marked fixture setup: `REPOS` repositories of the owner with both lists on both branches (`ROWS`
rows each, 4,800 of one branch together, where production holds about 1,350, and as many rows that are gone), an
assignment for every fifth row, times up to 645 ms, so that some are over the default maximum, `MARKERS` tests skipped in the code of each and as many that are gone, `PULLS` pull
requests for each repository, a tenth of them open, and an open release pull request with `CHECKS` checks at its head
for each. The figures go to the job summary and to the log.

Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

from functools import partial

import pytest

from agent_hub.http import timing
from agent_hub.pulls import lists, owner
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.operations.test_task_todos_timing import BOUND_MS, V7, Clock
from tests.platform.hub.pulls.routes.support import SHA_A, Seed
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

OVERVIEW = "GET /v1/orgs/{org}/github/{owner}"
ENTRIES = "GET /v1/orgs/{org}/github/{owner}/entries"
OWNER = "invented"
RUNS, REPOS, ROWS, PULLS, CHECKS, MARKERS = 15, 8, 300, 3_000, 150, 500
_FILES = (
    "INSERT INTO hub.core_list (org_id, repo_id, branch, list, path, seen_sha, seen_at, blob_sha, written_at)"
    " SELECT r.org_id, r.id, b, l, 'docs/' || l || '.csv', %(sha)s, %(now)s, %(mark)s, %(now)s FROM hub.core_repo r"
    " CROSS JOIN unnest(ARRAY['develop', 'staging']) b CROSS JOIN unnest(%(lists)s::text[]) l"
)
_ROWS = (
    "INSERT INTO hub.core_list_row (org_id, repo_id, branch, list, entry, state, at, duration, result, ignored_until,"
    " gone_at) SELECT f.org_id, f.repo_id, f.branch, f.list, 'entry number ' || i, 'run',"
    " %(now)s::timestamptz - (i %% 100) * interval '1 hour', 5 * (i %% 130), CASE WHEN f.list = 'test-results' THEN"
    " CASE WHEN i %% 9 = 0 THEN 'fail' ELSE 'pass' END END,"
    " CASE WHEN i %% 4 = 0 THEN %(now)s::timestamptz + (1 + i %% 600) * interval '1 hour' END,"
    " CASE WHEN i > %(rows)s THEN %(now)s::timestamptz END"
    " FROM hub.core_list f CROSS JOIN generate_series(1, 2 * %(rows)s) i"
)
_PULLS = (
    "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
    " created_at, updated_at, closed_at, class, counted, merge_ready, release, read_at, written_by)"
    f" SELECT {V7}, r.org_id, r.id, i, 'Pull ' || i, 'someone', i %% 3 = 0,"
    " CASE WHEN i %% 10 = 0 THEN 'open' ELSE 'closed' END, 'develop', 'feature-' || i, md5(i::text) || '00000000',"
    " %(now)s, %(now)s, CASE WHEN i %% 10 <> 0 THEN %(now)s::timestamptz END, 'waiting', true, false, false, %(now)s,"
    " 'reconcile' FROM hub.core_repo r CROSS JOIN generate_series(1, %(pulls)s) i"
)
_CHECKS = (
    "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion, github_id,"
    f" read_at) SELECT {V7}, r.org_id, r.id, %(sha)s, 'check_run', 'ci', 'check ' || i, 'completed', 'success', i,"
    " %(now)s FROM hub.core_repo r CROSS JOIN generate_series(1, %(checks)s) i"
)
_REPAIRS = (
    "INSERT INTO hub.entry_repair (org_id, repo_id, list, entry, number, asking_task_id, operation_id, assigned_at)"
    f" SELECT r.org_id, r.id, l, 'entry number ' || i, 10 * (1 + i %% 100), {V7}, {V7}, %(now)s FROM hub.core_repo r"
    " CROSS JOIN unnest(%(lists)s::text[]) l CROSS JOIN generate_series(5, %(rows)s, 5) i"
)
_READS = (
    "INSERT INTO hub.core_skip_read (org_id, repo_id, branch, started_at, head_sha, markers, read_at)"
    " SELECT r.org_id, r.id, 'develop', %(now)s, %(sha)s, %(markers)s, %(now)s FROM hub.core_repo r"
)
_MARKERS = (
    "INSERT INTO hub.core_skip (org_id, repo_id, path, line, kind, gone_at) SELECT r.org_id, r.id,"
    " 'tests/unit/group-' || i %% 40 || '/some-file.test.ts', i, 'failing',"
    " CASE WHEN i > %(markers)s THEN %(now)s::timestamptz END"
    " FROM hub.core_skip_read s JOIN hub.core_repo r ON r.id = s.repo_id "
    " CROSS JOIN generate_series(1, 2 * %(markers)s) i"
)
TABLES = (
    "hub.core_list",
    "hub.core_list_row",
    "hub.core_pull",
    "hub.core_check",
    "hub.entry_repair",
    "hub.core_repo",
    "hub.core_skip_read",
    "hub.core_skip",
)


@pytest.fixture
def volume(desk: Desk) -> Seed:
    seed = Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())
    values = {
        "sha": SHA_A,
        "mark": lists.mark(SHA_A),
        "now": seed.now,
        "lists": list(lists.LISTS),
        "rows": ROWS,
        "pulls": PULLS,
        "checks": CHECKS,
        "markers": MARKERS,
    }
    with statement_budget.fixture_setup("volume"):
        for index in range(REPOS):
            made = seed.repo(f"{OWNER}/repo-{index}", private=False, read_at=seed.now, reconciled_at=seed.now)
            for branch in lists.BRANCHES:
                seed.branch(made, branch, head_sha=SHA_A, ci="success", read_at=seed.now)
            facts = {"head": "staging", "base": "main", "counted": False, "release": True}
            seed.pull(made, PULLS + 1, **facts, **{"class": "release"})
        with desk.hub.pool.connection() as connection:
            for statement in (_FILES, _ROWS, _PULLS, _CHECKS, _REPAIRS, _READS, _MARKERS):
                connection.execute(statement, values)
            connection.commit()
            connection.execute("ANALYZE " + ", ".join(TABLES))
        seed.count()
    return seed


@pytest.mark.timing
def test_the_page_and_its_lists_answer_within_the_maximum_at_volume(
    desk: Desk, volume: Seed, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    quiet(migrated_db, *TABLES)  # the seed's checkpoints and autovacuum before the timed calls
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    clock, reader = Clock(), desk.scene.reader.browser
    path = f"/v1/orgs/{desk.scene.org}/github/{OWNER}"  # both addresses as `measure_response_time.py` looks for them
    rows = f"/v1/orgs/{desk.scene.org}/github/{OWNER}/entries"
    last = str(REPOS * ROWS * len(lists.LISTS) - owner.PAGE)
    filters: dict[str, dict[str, str]] = {
        "first": {},
        "last": {"after": last},
        "one repository": {"repo": "repo-1", "list": lists.TESTS},
        **{state: {"state": state} for state in (*owner.FILTERS, owner.SKIPPED)},
        "skipped of one repository": {"state": owner.SKIPPED, "repo": "repo-1", "after": str(MARKERS - owner.PAGE)},
    }
    for _run in range(RUNS):
        with contracts_after():  # the client's checks after the timed calls: the first one loads `contracts/`, 0.4 s
            assert clock(OVERVIEW, partial(reader.get, path))["totals"]["repos"] == REPOS
            for name, params in filters.items():
                found = clock(f"{ENTRIES} {name}", partial(reader.get, rows, params=params))
                assert found["entries"] or name in ("never", "invalid"), name
    snapshot = figures.snapshot()
    routes = {f"{kept.method} {kept.route}": kept for kept in snapshot.routes}
    statements = [kept for kept in snapshot.statements if kept.owner in {OVERVIEW, ENTRIES}]
    assert {kept.owner for kept in statements} == {OVERVIEW, ENTRIES}
    lines = [
        f"E-87 {call}, at the client: {len(ms)} requests, slowest {max(ms):.1f} ms,"
        f" median {sorted(ms)[len(ms) // 2]:.1f} ms"
        for call, ms in sorted(clock.ms.items())
    ]
    for call in (OVERVIEW, ENTRIES):
        longest = max((kept for kept in statements if kept.owner == call), key=lambda kept: kept.largest)
        lines.append(f"E-87 {call}, at the hub: slowest of {routes[call].count} {routes[call].largest * 1000:.1f} ms")
        lines.append(f"E-87 {call}: longest statement {longest.largest * 1000:.1f} ms ({longest.shape.text!r})")
    for line in lines:
        print(line)  # `pytest -s`
        job_summary(line)
    # the hub measured every request, and its own time of each one is held to the bound (ADR-1191 section 2)
    assert {call: routes[call].count for call in (OVERVIEW, ENTRIES)} == {OVERVIEW: RUNS, ENTRIES: RUNS * len(filters)}
    over = {call: routes[call].largest * 1000 for call in (OVERVIEW, ENTRIES) if routes[call].largest * 1000 > BOUND_MS}
    assert not over, over
    slow = [kept for kept in statements if kept.largest * 1000 > BOUND_MS]
    assert not slow, slow
