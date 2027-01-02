"""The short pages of the repositories and of their pull requests answer within the maximum (KONZEPT E-87, ADR-1191
section 6; contracts/changes/LISTS-REPOSITORIES.md): `GET /v1/orgs/{org}/pulls/summary` with `show`, `repo`, `sort` and
`limit` and `GET /v1/orgs/{org}/pulls` with `limit` and `total`, at the volume of `test_pulls_read_timing` (50
repositories of 1,000 open pull requests each with their task links, a reader who ignores 500 of them), with every open
pull request of half the repositories merged in the second part and a history of 100,000 merged ones in all, written in
random order, and with the planner's statistics gone in the third: a page and its count must not depend on a plan that
only fresh statistics bring about.

Measured `ROUNDS` times each: the first page of every filter of the page, over every repository and over one - with its
number where the hub stored one (`read._stored`); every filter but the one of nobody has rows in every
part, the one of `RARE` only `RARE_ROWS`, so a filter with few or no matches is measured against the whole history -,
a late page over every repository, which goes on in the last one of the list with such rows, the full page a request
without `limit` gets of the merged ones (`FULL`), and in the first part every form of the summary; once, there, every
page of the list page of one repository. Every request, the first one of the process included, and every statement of
the two routes must hold the bound by the hub's own clock (`agent_hub.http.timing`), from the request it receives to
the last byte of its answer - no percentile and no second round (ADR-1191 section 2). The test client's work is no part
of it: before its first request it compiles the patterns of every endpoint of the index (`conftest.endpoints`), which
took 185 of the 208 ms a client's clock showed under coverage. The test prints the figures a pull request names. Marked
`timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import psycopg
import pytest

from agent_hub.http import limits, maximum, timing
from agent_hub.pulls import read
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.decisions import JUDGE, judge, settle
from tests.platform.hub.pulls.routes.support import count
from tests.platform.hub.pulls.routes.test_pulls_read_timing import PULLS, REPOS, SEED, SEEDED, V7
from tests.platform.hub.quiet import quiet

ROUNDS = 10
BOUND_MS = maximum.DEFAULT_MS
PAGE = 50
"""Rows per page of a list page."""
STEP, READERS, BURSTS = 40, 2, 20
"""The rows between two reads at once of one list (`STEP` of the web), the open pages and the frames measured."""
RARE, RARE_ROWS = "rare", 3
"""An author of few pull requests: so many of each state (`FEW`)."""
SUMMARY, LIST = "GET /v1/orgs/{org}/pulls/summary", "GET /v1/orgs/{org}/pulls"
REPO = "dfxswiss/repo-25"
MERGED = """
UPDATE hub.core_pull SET state = 'merged', merged_at = updated_at, closed_at = updated_at, merged_by = 'someone'
WHERE org_id = %(org)s AND repo_id IN (SELECT id FROM hub.core_repo WHERE org_id = %(org)s ORDER BY id LIMIT 25)
"""
HISTORY = f"""
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head, head_sha,
  merged_by, created_at, updated_at, changed_at, merged_at, closed_at, mergeable, mergeable_head_sha, ci, class,
  counted, merge_ready, release, read_at, written_by)
SELECT {V7}, p.org_id, p.repo_id, p.number + k * {PULLS}, p.title, p.author, p.draft, p.labels, p.state, p.base, p.head,
  p.head_sha, p.merged_by, p.created_at, p.updated_at, p.changed_at, p.merged_at, p.closed_at, p.mergeable,
  p.mergeable_head_sha, p.ci, p.class, p.counted, p.merge_ready, p.release, p.read_at, p.written_by
FROM hub.core_pull p CROSS JOIN generate_series(1, 3) k
WHERE p.org_id = %(org)s AND p.state = 'merged' AND p.author <> '{RARE}' ORDER BY random()
"""
"""Three more merged pull requests for each one of `MERGED`: about 100,000 in all, in the order of no list."""
FEW = f"""
UPDATE hub.core_pull p SET author = '{RARE}' FROM (SELECT id, row_number() OVER (ORDER BY id) AS first,
  row_number() OVER (ORDER BY id DESC) AS last FROM hub.core_repo WHERE org_id = %(org)s) r
WHERE p.repo_id = r.id AND p.number = 501 AND (r.first <= {RARE_ROWS} OR r.last <= {RARE_ROWS})
"""
"""`RARE_ROWS` pull requests of `RARE` that `MERGED` merges, and as many that stay open."""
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
    "a rare author": {"author": RARE},
    "ignored": {"ignored": "1"},
    "without a task": {"task": "none"},
    "releases": {"release": "1"},
    "ready": {"merge_ready": "1"},
}
UNCOUNTED = ("an author", "without a task", "ready")
"""The filters of open pull requests whose number the hub does not store (`read._stored`)."""
FULL: dict[str, dict[str, str]] = {
    "every repository": {},
    "not ready": {"merge_ready": "0"},
    "an author": {"author": "author-7"},
    "one repository": {"repo": REPO},
}
"""The filters of the page of `read.PULLS_MAX` rows, the one a request without `limit` gets."""
Call = Callable[[str, str, dict[str, str]], dict[str, Any]]
"""One measured request: its kind in the figures, the path after `/pulls` and the query; the answer."""


def _forget_statistics(database: HubDatabase) -> None:
    with database.admin() as admin:
        for table in STATISTICS:
            admin.execute("DELETE FROM pg_statistic WHERE starelid = %s::regclass", (table,))
        # never vacuumed or analyzed: the planner guesses the caller's ignored pull requests from the table's size
        admin.execute("UPDATE pg_class SET reltuples = 0, relpages = 0 WHERE oid = 'hub.core_pull_ignore'::regclass")


class HubFigures(timing.Timings):
    """The hub's figures, which also keep the time of each request by itself, in ms."""

    def __init__(self) -> None:
        super().__init__()
        self.requests: list[float] = []

    def request(self, method: str, route: str, kind: str, seconds: float) -> None:
        super().request(method, route, kind, seconds)
        self.requests.append(seconds * 1000)


def _caller(desk: Desk, figures: HubFigures, measured: dict[str, list[float]]) -> Call:
    def call(kind: str, path: str, query: dict[str, str]) -> dict[str, Any]:
        url = f"/v1/orgs/{desk.scene.org}/pulls{path}"
        figures.requests.clear()
        response = desk.scene.reader.browser.get(url, params=query, extensions=NOT_CONTRACT)
        (took,) = figures.requests  # exactly this request
        measured.setdefault(kind, []).append(took)
        assert response.status_code == 200, response.text
        return dict(response.json())

    return call


def _first_pages(call: Call, part: str, state: str, repo: str, page_sizes: tuple[int, ...]) -> None:
    """The first page with its total of every filter; `repo` is the one repository, with pull requests of `state`."""
    for name, query in LISTS.items():
        one = {"repo": repo} if "repo" in query else {}
        for limit in page_sizes:
            asked = {**query, **one, "state": state, "limit": str(limit), "total": "true"}
            body = call(f"{part}: {name}", "", asked)
            total = body.get("total")
            assert bool(body["pulls"]) == (name != "nobody"), (part, name)
            # a number the hub stored before, or the one of a page that holds them all
            stored = state == "open" and name not in UNCOUNTED
            assert (total is not None) == (stored or not body["more"]), (part, name)
            assert name != "every repository" or total == (read.TOTAL_MAX + 1 if stored else None), part
            # in the open part every row of the rare author is open still
            assert name != "a rare author" or total == RARE_ROWS * (2 if part == "open" else 1), part


def _full_pages(call: Call, part: str, repo: str) -> None:
    """The page without `limit` of the merged pull requests, full for every filter of `FULL`."""
    for name, query in FULL.items():
        one = {"repo": repo} if "repo" in query else {}
        body = call(f"{part}: a full page, {name}", "", {**query, **one, "state": "merged"})
        assert (len(body["pulls"]), body["more"]) == (read.PULLS_MAX, True), (part, name)


def _every_page(call: Call) -> None:
    """Every page of the list page of one repository; its first page names the number of their rows."""
    cursor: dict[str, str] = {}
    count = 0
    total: int | None = None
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


def _seed(
    desk: Desk, owner: psycopg.Connection[Any], database: HubDatabase, patch: pytest.MonkeyPatch
) -> dict[str, Any]:
    """The volume of the first part; the parameters of its statements."""
    # the reads are measured, not the rate limit of one browser session within the fixed test clock
    patch.setitem(limits.PER_MINUTE, "session", 10_000)
    params = {"org": desk.scene.org, "user": desk.scene.reader.id, "now": desk.hub.clock()}
    for statement in SEED.split(";"):
        if statement.strip():
            owner.execute(statement, params if "%(" in statement else None)
    owner.execute(FEW, params)
    owner.execute(JUDGE, judge(desk.hub.clock()))  # the hub's merge decision holds none of them
    settle(owner, desk.hub.clock())
    count(owner, desk.hub.clock())
    # the seed's checkpoint and autovacuum before the first timed call
    quiet(database, *SEEDED, "hub.core_pull_decision")
    return params


@pytest.mark.timing
def test_the_reads_of_a_long_list_at_once_answer_within_the_maximum(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the list page asks for on one frame (`web/src/ui/screens/repos/hooks.ts`, `readPages`): two pages and, for a
    list of more than 120, all that follows, at the same time; here for `READERS` open pages at once."""
    _seed(desk, owner, migrated_db, monkeypatch)
    figures = HubFigures()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    url = f"/v1/orgs/{desk.scene.org}/pulls"

    def read_page(query: dict[str, str]) -> list[dict[str, Any]]:
        response = desk.scene.reader.browser.get(url, params=query, extensions=NOT_CONTRACT)
        assert response.status_code == 200, response.text
        return list(response.json()["pulls"])

    first = {"repo": REPO, "limit": str(PAGE)}
    second = {**first, "after": read_page(first)[STEP - 1]["id"]}
    rest = {"repo": REPO, "after": read_page(second)[STEP - 1]["id"]}
    with ThreadPoolExecutor(3 * READERS) as threads:
        for _ in range(BURSTS):
            found = list(threads.map(read_page, [first, second, rest] * READERS))
            assert [len(pulls) for pulls in found[:2]] == [PAGE, PAGE]
            assert len(found[2]) > PULLS / 2 - 2 * PAGE
    assert len(figures.requests) == 2 + 3 * READERS * BURSTS
    _hold(figures, {f"{3 * READERS} reads at once": figures.requests})


@pytest.mark.timing
def test_every_short_page_answers_within_the_maximum(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    params = _seed(desk, owner, migrated_db, monkeypatch)
    figures = HubFigures()
    measured: dict[str, list[float]] = {}
    call = _caller(desk, figures, measured)
    monkeypatch.setattr(timing, "TIMINGS", figures)  # before the first call, which counts like every other one
    whole = call("summary: whole, the first call", "/summary", {})
    assert (len(whole["repos"]), whole["totals"]["open"] > read.TOTAL_MAX) == (REPOS, True)
    names = [str(row[0]) for row in owner.execute(ENDS, params).fetchall()]
    for _ in range(ROUNDS):
        for name, query in SUMMARIES.items():
            assert call(f"summary: {name}", "/summary", query)["totals"] == whole["totals"]
        _first_pages(call, "open", "open", REPO, (10, PAGE))
        _late_page(call, "open", "open", names[0])
    _every_page(call)
    owner.execute(MERGED, params)
    owner.execute(HISTORY, params)
    owner.execute(JUDGE, judge(desk.hub.clock()))
    count(owner, desk.hub.clock())
    quiet(migrated_db, *SEEDED, "hub.core_pull_decision")
    for _ in range(ROUNDS):
        _first_pages(call, "merged", "merged", names[0], (10,))
        _late_page(call, "merged", "merged", names[0])
        _full_pages(call, "merged", names[0])
    _forget_statistics(migrated_db)
    for _ in range(ROUNDS):
        _first_pages(call, "merged without statistics", "merged", names[0], (10,))
        _late_page(call, "merged without statistics", "merged", names[0])
        _full_pages(call, "merged without statistics", names[0])
        _first_pages(call, "open without statistics", "open", names[-1], (10,))
    _hold(figures, measured)
