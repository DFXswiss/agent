"""The short pages of the repositories and of their pull requests answer within 100 ms (KONZEPT E-87, ADR-1191 section
6; contracts/changes/LISTS-REPOSITORIES.md): `GET /v1/orgs/{org}/pulls/summary` with `show`, `repo`, `sort` and `limit`
and `GET /v1/orgs/{org}/pulls` with `limit` and `total`, at the volume of `test_pulls_read_timing` (50 repositories of
1,000 open pull requests each with their task links, a reader who ignores 500 of them), with every open pull request of
half the repositories merged in the second part, so the count of a history is measured as well, and with the planner's
statistics gone in the third: a page and its count must not depend on a plan that only fresh statistics bring about.

Measured `ROUNDS` times each: the first page of every filter of the page, over every repository and over one - the
count meets its end (`read.TOTAL_MAX`) or reads the whole filter, and every filter but the one of nobody has rows in
every part -, a late page over every repository, which goes on in the last one of the list with such rows, and in the
first part every form of the summary; once, there, every page of the list page of one repository. Every request,
from the client's call to its answer through the hub app, and every statement of the two routes the hub records
(`agent_hub.http.timing`) must hold the bound - no percentile and no second round (ADR-1191 section 2). The test
prints the figures a pull request names. Marked `timing`: CI runs it without coverage tracing (CONTRIBUTING, "Tests
marked `timing`")."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.http import limits, timing
from agent_hub.pulls import read
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.test_pulls_read_timing import PULLS, REPOS, SEED, SEEDED
from tests.platform.hub.quiet import quiet

ROUNDS = 10
BOUND_MS = 100.0
PAGE = 50
"""Rows per page of a list page."""
SUMMARY, LIST = "GET /v1/orgs/{org}/pulls/summary", "GET /v1/orgs/{org}/pulls"
REPO = "dfxswiss/repo-25"
MERGED = """
UPDATE hub.core_pull SET state = 'merged', merged_at = updated_at, closed_at = updated_at, merged_by = 'someone'
WHERE org_id = %(org)s AND repo_id IN (SELECT id FROM hub.core_repo WHERE org_id = %(org)s ORDER BY id LIMIT 25)
"""
ENDS = "SELECT full_name FROM hub.core_repo WHERE org_id = %(org)s ORDER BY id"
"""The repositories in the order of `MERGED`: the pull requests of the first are merged, those of the last open."""
STATISTICS = ("hub.core_repo", "hub.core_pull", "hub.core_pull_ignore")
"""The tables whose statistics the third part takes away, as before the first analysis of a new or restored database."""
SUMMARIES: dict[str, dict[str, str]] = {
    "preview": {"limit": "10"},
    "ordered preview": {"limit": "10", "sort": "open_desc"},
    "blocked": {"limit": "10", "show": "blocked", "sort": "name_asc"},
    "one repository": {"repo": REPO},
}
LISTS: dict[str, dict[str, str]] = {
    "every repository": {},
    "one repository": {"repo": REPO},
    "a class": {"class": "conflict"},
    "a class of one repository": {"repo": REPO, "class": "conflict"},
    "an author": {"author": "author-7"},
    "nobody": {"author": "nobody"},
    "ignored": {"ignored": "1"},
    "without a task": {"task": "none"},
    "releases": {"release": "1"},
    "ready": {"merge_ready": "1"},
}
Call = Callable[[str, str, dict[str, str]], dict[str, Any]]
"""One measured request: its kind in the figures, the path after `/pulls` and the query; the answer."""


def _forget_statistics(database: HubDatabase) -> None:
    with database.admin() as admin:
        for table in STATISTICS:
            admin.execute("DELETE FROM pg_statistic WHERE starelid = %s::regclass", (table,))
        # never vacuumed or analyzed: the planner guesses the caller's ignored pull requests from the table's size
        admin.execute("UPDATE pg_class SET reltuples = 0, relpages = 0 WHERE oid = 'hub.core_pull_ignore'::regclass")


def _caller(desk: Desk, measured: dict[str, list[float]]) -> Call:
    def call(kind: str, path: str, query: dict[str, str]) -> dict[str, Any]:
        url = f"/v1/orgs/{desk.scene.org}/pulls{path}"
        started = time.perf_counter()
        response = desk.scene.reader.browser.get(url, params=query, extensions=NOT_CONTRACT)
        measured.setdefault(kind, []).append((time.perf_counter() - started) * 1000)
        assert response.status_code == 200, response.text
        return dict(response.json())

    return call


def _first_pages(call: Call, part: str, state: str, repo: str, page_sizes: tuple[int, ...]) -> None:
    """The first page with its total of every filter; `repo` is the one repository, with pull requests of `state`."""
    for name, query in LISTS.items():
        one = {"repo": repo} if "repo" in query else {}
        for limit in page_sizes:
            asked = {**query, **one, "state": state, "limit": str(limit), "total": "true"}
            total = call(f"{part}: {name}", "", asked)["total"]
            assert (total > 0) == (name != "nobody"), (part, name)
            assert name != "every repository" or total == read.TOTAL_MAX + 1, part


def _every_page(call: Call) -> None:
    """Every page of the list page of one repository; its first page names the number of their rows."""
    cursor: dict[str, str] = {}
    count, total = 0, None
    while True:
        query = {"repo": REPO, "limit": str(PAGE), "total": "true", **cursor}
        body = call("open: every page of one repository", "", query)
        count, total = count + len(body["pulls"]), body.get("total", total)
        if not body["more"]:
            break
        cursor = {"after": body["next"]}
    assert count == total
    assert PULLS / 2 < count < PULLS  # the release pull requests and the ignored ones are left out


def _late_page(call: Call, part: str, state: str, repo: str) -> None:
    """A late page over every repository: it goes on within `repo`, the last one of the list with rows of `state`."""
    asked = {"state": state, "limit": "10"}
    after = call(f"{part}: one repository", "", {**asked, "repo": repo})["next"]
    found = call(f"{part}: a late page over every repository", "", {**asked, "after": after})["pulls"]
    assert [pull["repo"] for pull in found] == [repo] * 10, part


def _hold(figures: timing.Timings, measured: dict[str, list[float]]) -> None:
    """Print the slowest request of each kind and the slowest statement, and hold every one to the bound."""
    longest = max(
        (kept for kept in figures.snapshot().statements if kept.owner in (SUMMARY, LIST)), key=lambda kept: kept.largest
    )
    print("per request, the slowest in ms:", {name: round(max(took), 1) for name, took in measured.items()})
    print(f"the slowest statement: {longest.largest * 1000:.1f} ms ({longest.shape.text!r})")
    over = {name: max(took) for name, took in measured.items() if max(took) > BOUND_MS}
    assert not over, over
    assert longest.largest * 1000 <= BOUND_MS, longest


@pytest.mark.timing
def test_every_short_page_answers_within_100_ms(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    # the reads are measured, not the rate limit of one browser session within the fixed test clock
    monkeypatch.setitem(limits.PER_MINUTE, "session", 10_000)
    params = {"org": desk.scene.org, "user": desk.scene.reader.id, "now": desk.hub.clock()}
    for statement in SEED.split(";"):
        if statement.strip():
            owner.execute(statement, params if "%(" in statement else None)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoint and autovacuum before the first timed call
    figures = timing.Timings()
    measured: dict[str, list[float]] = {}
    call = _caller(desk, measured)
    whole = call("whole", "/summary", {})  # the first call of the process is checked and not measured
    assert (len(whole["repos"]), whole["totals"]["open"] > read.TOTAL_MAX) == (REPOS, True)
    measured.clear()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    names = [str(row[0]) for row in owner.execute(ENDS, params).fetchall()]
    for _ in range(ROUNDS):
        for name, query in SUMMARIES.items():
            assert call(f"summary: {name}", "/summary", query)["totals"] == whole["totals"]
        _first_pages(call, "open", "open", REPO, (10, PAGE))
        _late_page(call, "open", "open", names[0])
    _every_page(call)
    owner.execute(MERGED, params)
    quiet(migrated_db, *SEEDED)
    for _ in range(ROUNDS):
        _first_pages(call, "merged", "merged", names[0], (10,))
        _late_page(call, "merged", "merged", names[0])
    _forget_statistics(migrated_db)
    for _ in range(ROUNDS):
        _first_pages(call, "merged without statistics", "merged", names[0], (10,))
        _late_page(call, "merged without statistics", "merged", names[0])
        _first_pages(call, "open without statistics", "open", names[-1], (10,))
    _hold(figures, measured)
