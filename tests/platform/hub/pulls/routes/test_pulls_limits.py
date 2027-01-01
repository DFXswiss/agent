"""The filtered, ordered and cut lists of the repositories and of their pull requests
(contracts/changes/LISTS-REPOSITORIES.md): `GET /v1/orgs/{org}/pulls/summary` with `show`, `repo`, `sort` and `limit`,
and `GET /v1/orgs/{org}/pulls` with `limit` and `total` - the figures of every repository stay in the answer of a short
page, the total is the number of rows the pages bring, and a request without the parameters is answered as before."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.pulls import read
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.support import Seed

Json = dict[str, Any]
FIGURES = ("totals", "blocked", "ignored")


def get(desk: Desk, path: str = "", status: int = 200, **params: str) -> Json:
    """A read of the reader; a refused malformed request is outside the request contract on purpose."""
    extensions = NOT_CONTRACT if status == 400 else {}
    url = f"/v1/orgs/{desk.scene.org}/pulls{path}"
    response = desk.scene.reader.browser.get(url, params=params, extensions=extensions)
    assert response.status_code == status, response.text
    return dict(response.json())


def names(body: Json) -> list[str]:
    return [str(repo["repo"] or repo["alias"]) for repo in body["repos"]]


def by_figure(repos: list[Json], figure: str, sign: int) -> list[Json]:
    """The repositories by a figure, highest first with `sign` -1; those without it last, in the order of the list."""
    known = [repo for repo in repos if repo["counts"][figure] is not None]
    rest = [repo for repo in repos if repo["counts"][figure] is None]
    return sorted(known, key=lambda repo: sign * int(repo["counts"][figure])) + rest


@pytest.fixture
def seed(desk: Desk) -> Seed:
    return Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())


@pytest.fixture
def repos(seed: Seed) -> dict[str, str]:
    """Five listed repositories in an order that is neither the one of their names nor of any figure: two blocked
    ones, one of them only by an alias, one whose reader is throttled, two with superseded pull requests."""
    reads: Json = {"reader": "ok", "reconcile_seconds": 60}
    ten = seed.repo("dfxswiss/repo-10", open_issues=3, **reads)
    two = seed.repo("dfxswiss/repo-2", open_issues=9, reader="throttled", reader_reset_at=seed.now)
    alias = seed.repo(None, alias="zeta", open_issues=None, **reads)
    api = seed.repo("dfxswiss/api", open_issues=1, **reads)
    web = seed.repo("dfxswiss/web", open_issues=3, **reads)
    seed.branch(ten, "develop", ci="failure")
    seed.branch(alias, "staging", ci="failure")
    seed.branch(api, "main", ci="failure")  # a red `main` blocks nothing
    for repo, classes in (
        (ten, ("waiting", "superseded", "red")),
        (two, ("waiting", "conflict", "conflict", "draft")),
        (api, ("superseded",)),
        (web, ("waiting", "red", "red")),
    ):
        for number, name in enumerate(classes, 1):
            seed.pull(repo, number, **{"class": name})
    return {"ten": ten, "two": two, "alias": alias, "api": api, "web": web}


LISTED = ["dfxswiss/repo-10", "dfxswiss/repo-2", "zeta", "dfxswiss/api", "dfxswiss/web"]
BY_NAME = ["dfxswiss/api", "dfxswiss/repo-2", "dfxswiss/repo-10", "dfxswiss/web", "zeta"]


@pytest.mark.usefixtures("repos")
def test_a_short_summary_keeps_the_figures_of_every_repository(desk: Desk) -> None:
    whole = get(desk, "/summary")
    assert names(whole) == LISTED
    assert not {"repos_total", "reader", "blocked_repos"} & whole.keys()  # without `limit` as before
    short = get(desk, "/summary", limit="2")
    assert short["repos"] == whole["repos"][:2]
    assert [short[name] for name in FIGURES] == [whole[name] for name in FIGURES]
    assert short["repos_total"] == len(LISTED)
    # what the notes above the list need, also of the repositories the two rows leave out
    assert short["reader"] == whole["repos"][1]["reader"]
    assert short["blocked_repos"] == ["dfxswiss/repo-10", "zeta"]


@pytest.mark.usefixtures("repos")
@pytest.mark.parametrize(
    ("params", "found"),
    [
        ({"show": "blocked"}, ["dfxswiss/repo-10", "zeta"]),
        ({"show": "superseded"}, ["dfxswiss/repo-10", "dfxswiss/api"]),
        ({"repo": "DFXswiss/Web"}, ["dfxswiss/web"]),
        ({"repo": "zeta"}, ["zeta"]),
        ({"repo": "dfxswiss/none"}, []),
        ({"repo": "dfxswiss/web", "show": "blocked"}, []),
    ],
)
def test_the_summary_answers_the_chosen_repositories(desk: Desk, params: dict[str, str], found: list[str]) -> None:
    whole = get(desk, "/summary")
    chosen = get(desk, "/summary", 200, **params)
    assert names(chosen) == found
    assert [chosen[name] for name in FIGURES] == [whole[name] for name in FIGURES]
    cut = get(desk, "/summary", 200, **params, limit="1")
    assert (names(cut), cut["repos_total"]) == (found[:1], len(found))


@pytest.mark.usefixtures("repos")
def test_the_summary_orders_by_name_and_by_every_figure(desk: Desk) -> None:
    whole = get(desk, "/summary")
    assert names(get(desk, "/summary", sort="name_asc")) == BY_NAME
    assert names(get(desk, "/summary", sort="name_desc")) == BY_NAME[::-1]
    # equal figures keep the order of the list, and the repository without the figure is last in both directions
    assert names(get(desk, "/summary", sort="open_issues_asc")) == [
        "dfxswiss/api",
        "dfxswiss/repo-10",
        "dfxswiss/web",
        "dfxswiss/repo-2",
        "zeta",
    ]
    assert names(get(desk, "/summary", sort="open_issues_desc")) == [
        "dfxswiss/repo-2",
        "dfxswiss/repo-10",
        "dfxswiss/web",
        "dfxswiss/api",
        "zeta",
    ]
    for figure in read.SORTED:
        for way, sign in (("asc", 1), ("desc", -1)):
            expected = by_figure(whole["repos"], figure, sign)
            assert get(desk, "/summary", sort=f"{figure}_{way}")["repos"] == expected, (figure, way)
    cut = get(desk, "/summary", sort="red_desc", limit="1")
    assert (names(cut), cut["repos_total"]) == (["dfxswiss/web"], len(LISTED))


def test_the_summary_names_at_most_ten_blocked_repositories(desk: Desk, seed: Seed) -> None:
    for number in range(read.BLOCKED_NAMES + 1):
        seed.branch(seed.repo(f"dfxswiss/red-{number}", reader="not_configured"), "develop", ci="failure")
    body = get(desk, "/summary", limit="1")
    assert body["blocked"] == read.BLOCKED_NAMES + 1
    assert body["blocked_repos"] == [f"dfxswiss/red-{number}" for number in range(read.BLOCKED_NAMES)]
    assert body["reader"] is not None  # the reader of a repository never read is not configured


def pages(desk: Desk, limit: int, **params: str) -> tuple[list[tuple[str, int]], list[Json]]:
    """Every pull request of the filter, page by page, and the pages."""
    found: list[tuple[str, int]] = []
    answers: list[Json] = []
    cursor: dict[str, str] = {}
    while True:
        body = get(desk, "", 200, **params, **cursor, limit=str(limit), total="true")
        assert len(body["pulls"]) <= limit
        answers.append(body)
        found += [(item["repo"], item["number"]) for item in body["pulls"]]
        if not body["more"]:
            assert body["next"] is None
            return found, answers
        cursor = {"after": body["next"]}


@pytest.mark.parametrize(
    ("params", "stored"),
    [
        ({}, True),
        ({"repo": "dfxswiss/repo-2"}, True),
        *(({"class": name}, True) for name in read.CLASSES),
        *(({"repo": "dfxswiss/web", "class": name}, True) for name in read.CLASSES),
        ({"release": "1"}, True),
        ({"release": "1", "class": "release"}, True),
        ({"release": "0", "class": "red"}, True),
        *(({"repo": "dfxswiss/web", "counted_as": name}, True) for name in read.COUNTED_AS),
        ({"author": "nobody"}, False),
        ({"author": "someone"}, False),
        ({"task": "none"}, False),
        ({"mergeable": "clean"}, False),
        ({"merge_ready": "0"}, False),
        ({"release": "1", "class": "red"}, False),
        ({"release": "0", "class": "release"}, False),
        ({"repo": "dfxswiss/web", "counted_as": "open", "class": "red"}, False),
        ({"state": "merged"}, False),
    ],
)
def test_the_pages_of_the_list_bring_as_many_rows_as_the_total_says(
    desk: Desk, seed: Seed, repos: dict[str, str], params: dict[str, str], stored: bool
) -> None:
    """The number of a filter is the one the hub stored before (KONZEPT E-101): a page that does not hold every pull
    request names none where none is stored. Red before: each request counted the filter."""
    release: Json = {"release": True, "counted": False, "head": "develop", "base": "staging", "class": "release"}
    states: list[Json] = [
        {"class": "red", "ci": "failure"},
        {"class": "conflict", "mergeable": "conflict"},
        {"class": "draft", "draft": True},
        {"class": "draft", "draft": True, "review1_on_head": True, "review1_result": "defects"},
        {"class": "superseded", "merge_ready": True, "mergeable": "clean"},
        {"class": "merge_ready", "merge_ready": True, "mergeable": "clean"},
        {"class": "waiting", "base": "other", "counted": False},
        release,
        {"state": "merged", "merged_by": "someone", "merged_at": seed.now, "closed_at": seed.now},
    ]
    for index, values in enumerate(states):
        for number in (40 + index, 60 + index):
            seed.pull(repos["web"], number, **values)
    seed.judge()
    whole = get(desk, "", 200, **params)
    assert "total" not in whole
    every = [(item["repo"], item["number"]) for item in whole["pulls"]]
    for limit in (1, 2, len(every) + 1):
        found, answers = pages(desk, limit, **params)
        assert found == every
        total = len(every) if stored or len(every) <= limit else None
        assert answers[0].get("total") == total, limit
        assert not any("total" in answer for answer in answers[1:])  # only the first page names it


def test_the_total_leaves_out_what_the_caller_ignores(desk: Desk, seed: Seed, repos: dict[str, str]) -> None:
    whole = get(desk, "", limit="1", total="true")["total"]
    ignored = seed.pull(repos["web"], 9)
    seed.insert(
        "core_pull_ignore",
        {
            "id": seed.id(),
            "org_id": desk.scene.org,
            "user_id": desk.scene.reader.id,
            "core_pull_id": ignored,
            "created_at": seed.now,
        },
    )
    assert get(desk, "", limit="1", total="true")["total"] == whole
    assert get(desk, "", ignored="1", limit="1", total="true")["total"] == 1


def test_the_ignored_ones_of_another_organization_are_not_read(desk: Desk, seed: Seed, repos: dict[str, str]) -> None:
    """What the caller ignores in another organization is no part of this one's list. Red on the old state: the IDs of
    every organization were read."""
    row = {"user_id": desk.scene.reader.id, "created_at": seed.now}
    here, there = seed.pull(repos["web"], 9), seed.pull(repos["web"], 10)
    seed.insert("core_pull_ignore", {**row, "id": seed.id(), "org_id": desk.scene.org, "core_pull_id": here})
    seed.insert("core_pull_ignore", {**row, "id": seed.id(), "org_id": seed.id(), "core_pull_id": there})
    body = get(desk, "", ignored="1", limit="10", total="true")
    assert ([item["number"] for item in body["pulls"]], body["total"]) == ([9], 1)


def test_a_page_of_the_list_and_its_total_are_one_snapshot(
    desk: Desk, seed: Seed, repos: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pull request that commits on another connection between the page and the count is in neither of them; the next
    read has it in both."""
    before = get(desk, "", repo="dfxswiss/web", limit="1", total="true")
    original = read._total
    meanwhile: list[str] = []

    def written_between(*args: Any, **kwargs: Any) -> int | None:
        meanwhile.append(seed.pull(repos["web"], 9))
        return original(*args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(read, "_total", written_between)
        page = get(desk, "", repo="dfxswiss/web", limit="1", total="true")
    assert len(meanwhile) == 1
    assert (page["pulls"], page["total"]) == (before["pulls"], before["total"])
    after = get(desk, "", repo="dfxswiss/web", limit="1", total="true")
    assert ([item["number"] for item in after["pulls"]], after["total"]) == ([9], before["total"] + 1)


def test_a_count_of_the_overview_page_has_pages_and_a_total(desk: Desk, seed: Seed, repos: dict[str, str]) -> None:
    """`counted_as` with `limit` and `total` (ADR-2895): the pages hold only the pull requests of that count, and the
    total counts them with the ones the reader ignores."""
    for number in (21, 22, 23):
        seed.pull(repos["web"], number, ci="failure")
    row = {"id": seed.id(), "org_id": desk.scene.org, "user_id": desk.scene.reader.id, "created_at": seed.now}
    seed.insert("core_pull_ignore", {**row, "core_pull_id": seed.pull(repos["web"], 24, ci="failure")})
    red = [("dfxswiss/web", number) for number in (24, 23, 22, 21)]
    for counted_as, every in (("red", red), ("open", [*red, *(("dfxswiss/web", number) for number in (3, 2, 1))])):
        for limit in (1, 2, len(every)):
            found, answers = pages(desk, limit, repo="dfxswiss/web", counted_as=counted_as)
            assert (found, answers[0]["total"]) == (every, len(every)), (counted_as, limit)
            assert [item["number"] for body in answers for item in body["pulls"] if item["ignored"]] == [24]


def test_the_later_pages_of_the_ignored_and_of_the_merged_ones(desk: Desk, seed: Seed, repos: dict[str, str]) -> None:
    """Three ignored and three merged pull requests of two repositories: every page brings the next ones once."""
    merged = {"state": "merged", "merged_by": "someone", "merged_at": seed.now, "closed_at": seed.now}
    for name, number in (("web", 11), ("web", 12), ("api", 11)):
        seed.pull(repos[name], number + 10, **merged)
        row = {"id": seed.id(), "org_id": desk.scene.org, "user_id": desk.scene.reader.id, "created_at": seed.now}
        seed.insert("core_pull_ignore", {**row, "core_pull_id": seed.pull(repos[name], number)})
    for params, offset in (({"ignored": "1"}, 0), ({"state": "merged"}, 10)):
        every = [("dfxswiss/web", 12 + offset), ("dfxswiss/web", 11 + offset), ("dfxswiss/api", 11 + offset)]
        for limit in (1, 2):
            found, answers = pages(desk, limit, **params)
            total = 3 if "ignored" in params else None  # the number of the merged ones is stored nowhere
            assert (found, answers[0].get("total"), len(answers)) == (every, total, -(-3 // limit)), params


@pytest.mark.usefixtures("repos")
def test_the_total_ends_at_its_bound(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(read, "TOTAL_MAX", 3)
    assert get(desk, "", limit="1", total="true")["total"] == 4  # more than three
    assert get(desk, "", repo="dfxswiss/web", limit="1", total="true")["total"] == 3


@pytest.mark.parametrize(
    ("path", "params"),
    [
        ("/summary", {"limit": ""}),
        ("/summary", {"limit": "0"}),
        ("/summary", {"limit": "51"}),
        ("/summary", {"limit": "05"}),
        ("/summary", {"limit": "1" * 4301}),
        ("/summary", {"sort": "open"}),
        ("/summary", {"show": "red"}),
        ("/summary", {"repo": "a/b/c"}),
        ("/summary", {"evidence": "some"}),
        ("/summary", {"evidence": ""}),
        ("", {"limit": ""}),
        ("", {"limit": "0"}),
        ("", {"limit": "51"}),
        ("", {"limit": "x"}),
        ("", {"limit": "1" * 4301}),
        ("", {"after": ""}),
        ("", {"after": "0" * 4301}),
        ("", {"total": "false"}),
        ("", {"total": "true"}),  # a count goes only with a short page
    ],
)
def test_a_malformed_value_is_refused_at_its_name(desk: Desk, path: str, params: dict[str, str]) -> None:
    refused = {"error": "request_invalid", "detail": {"pointers": [f"/{next(iter(params))}"]}}
    assert get(desk, path, 400, **params) == refused
