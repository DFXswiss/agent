"""U-HUB-pull-open-all (ADR-1516 section 10, contracts/changes/PULLS-EVERY-OPEN.md): every open pull request of the
repositories of the organization's overview setting, the full list of the one page "Pull Requests" - exactly the rows
`open-counts` counts, split into feature and release pull requests, each with its state in the order of precedence, its
blockers, its responsible task and person of a readable workgroup and who acts next; the total of the same statement;
the hub's filters, orders and keyset pages; a route only while the feature `pulls_one_page` is on."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from agent_hub import features
from agent_hub.crypto.encoding import format_time
from agent_hub.features import Switches
from agent_hub.pulls import every
from agent_hub.tasks import people
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.support import SHA_A, SHA_B, Seed
from tests.platform.hub.pulls.routes.test_pull_overview import people_world, put

Json = dict[str, Any]
ONE_PAGE_OFF = Switches("dev", frozenset(features.FEATURES) - {features.PULLS_ONE_PAGE})
"""A hub with every feature on but `pulls_one_page`."""
AGE_OFF = Switches("dev", frozenset(features.FEATURES) - {features.PULLS_AGE_FILTER})
"""A hub with every feature on but `pulls_age_filter`."""
CLEAN = {"mergeable": "clean", "mergeable_current": True, "mergeable_head_sha": SHA_A, "mergeable_base_sha": SHA_B}
R1_OK = {"review1_result": "no_defect", "review1_head_sha": SHA_A, "review1_on_head": True, "review1_count": 1}
R2_OK = {"review2_result": "no_defect", "review2_head_sha": SHA_A, "review2_on_head": True, "review2_count": 1}


@pytest.fixture
def seed(desk: Desk) -> Seed:
    return Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())


def path(desk: Desk) -> str:
    return f"/v1/orgs/{desk.scene.org}/pulls/open-all"


def read(desk: Desk, status: int = 200, actor: Any = None, **params: str) -> Json:
    extensions = NOT_CONTRACT if status != 200 else {}
    response = (actor or desk.scene.reader).browser.get(path(desk), params=params, extensions=extensions)
    assert response.status_code == status, response.text
    return dict(response.json())


def numbers(answer: Json) -> list[int]:
    return [item["number"] for item in answer["pulls"]]


def states_world(seed: Seed) -> dict[str, str]:
    """One pull request of each state and blocker in a current repository of the setting, a release pull request,
    ended ones and a repository without a current read."""
    now = seed.now
    app = seed.repo("example-org/app", read_at=now, reconciled_at=now)

    def pull(number: int, hours: int, **values: Any) -> None:
        seed.pull(
            app, number, created_at=now - timedelta(hours=hours), changed_at=now - timedelta(minutes=number), **values
        )

    pull(1, 1, draft=True, **{"class": "draft"})
    pull(2, 30, ci="success", mergeable="conflict", mergeable_current=True, **{"class": "conflict"})
    pull(3, 200, ci="failure", **CLEAN, **R1_OK, **{"class": "red"})
    pull(4, 3, ci="success", review1_result="defects", review1_head_sha=SHA_A, review1_on_head=True, **CLEAN)
    pull(5, 800, ci="pending", **CLEAN, **R1_OK, **R2_OK)
    pull(6, 5, ci="success", merge_ready=True, **CLEAN, **R1_OK, **R2_OK, **{"class": "merge_ready"})
    pull(7, 6, title="Superseded by #6", ci="success", **CLEAN, **{"class": "superseded"})
    pull(
        8,
        2,
        head="develop",
        base="staging",
        counted=False,
        release=True,
        merge_ready=True,
        ci="success",
        **CLEAN,
        **R1_OK,
        **R2_OK,
        **{"class": "release"},
    )
    pull(9, 1, state="merged", merged_by="someone", merged_at=now, closed_at=now)
    pull(10, 1, state="closed", closed_at=now)
    unread = seed.repo("example-org/unread")
    seed.pull(unread, 1)
    return {"app": app}


def test_every_open_pull_request_with_its_state_blockers_and_who_acts_next(desk: Desk, seed: Seed) -> None:
    states_world(seed)
    put(desk, ["Example-Org/App", "example-org/unread"])
    answer = read(desk)
    assert (answer["total"], answer["uncounted"], answer["more"], answer["next"]) == (7, 1, False, None)
    rows = {item["number"]: item for item in answer["pulls"]}
    assert numbers(answer) == [1, 4, 6, 7, 2, 3, 5]  # newest first by GitHub's creation time
    assert {number: (row["state"], row["blockers"], row["next"]) for number, row in rows.items()} == {
        1: ("draft", ["draft", "merge_state", "checks_none", "review1_missing", "review2_missing"], "author"),
        2: ("conflict", ["conflict", "review1_missing", "review2_missing"], "author"),
        3: ("red", ["checks_red", "review2_missing"], "author"),
        4: ("review", ["review1_defects", "review2_missing"], "author"),
        5: ("waiting", ["checks_running"], "ci"),
        6: ("ready", [], "merge"),
        7: ("review", ["review1_missing", "review2_missing", "superseded"], "author"),
    }
    first = rows[1]
    assert first["repo"] == "Example-Org/App"  # as the setting names it
    assert (first["task"], first["task_hidden"], first["person_id"]) == (None, False, None)
    assert first["created_at"] == format_time(seed.now - timedelta(hours=1))
    assert first["changed_at"] == format_time(seed.now - timedelta(minutes=1))
    assert first["updated_at"] == format_time(seed.now)
    release = read(desk, kind="release")
    assert (release["total"], numbers(release)) == (1, [8])
    assert (release["pulls"][0]["state"], release["pulls"][0]["blockers"], release["pulls"][0]["next"]) == (
        "ready",
        ["release"],
        "release",
    )
    # the total of `open-counts` is the feature and the release pull requests together
    counts = desk.scene.reader.browser.get(f"/v1/orgs/{desk.scene.org}/pulls/open-counts").json()
    assert counts["total"] == answer["total"] + release["total"]


def test_no_author_is_waived_review_2_and_who_acts_on_a_waiting_pull_request(desk: Desk, seed: Seed) -> None:
    """An author `one_review_authors` lists (any case) still needs Review 2, as every merge does (ADR-1153): without it
    the row is `review` with the Review 2 blocker, like any other author's; `ci` acts only while the checks run or
    GitHub computes the merge state, a waiting row without checks names the author."""
    now = seed.now
    app = seed.repo("example-org/app", read_at=now, reconciled_at=now, one_review_authors=["listed-author"])
    seed.pull(app, 1, author="Listed-Author", ci="pending", **CLEAN, **R1_OK)
    seed.pull(app, 2, ci="pending", **CLEAN, **R1_OK)
    seed.pull(app, 3, ci="none", **CLEAN, **R1_OK, **R2_OK)
    seed.pull(app, 4, ci="success", mergeable="clean", mergeable_current=False, **R1_OK, **R2_OK)
    put(desk, ["example-org/app"])
    rows = {item["number"]: item for item in read(desk)["pulls"]}
    assert {number: (row["state"], row["blockers"], row["next"]) for number, row in rows.items()} == {
        1: ("review", ["checks_running", "review2_missing"], "author"),
        2: ("review", ["checks_running", "review2_missing"], "author"),
        3: ("waiting", ["checks_none"], "author"),
        4: ("waiting", ["merge_state"], "ci"),
    }
    assert sorted(numbers(read(desk, state="waiting"))) == [3, 4]


def test_the_filters_of_the_hub(desk: Desk, seed: Seed) -> None:
    states_world(seed)
    put(desk, ["Example-Org/App", "example-org/unread"])
    for state, expected in (("draft", [1]), ("review", [4, 7]), ("ready", [6]), ("waiting", [5]), ("red", [3])):
        found = read(desk, state=state)
        assert (numbers(found), found["total"]) == (expected, len(expected)), state
    # the age is the page's age filter at the top while `pulls_age_filter` is on (the test hub's state)
    assert numbers(read(desk, age="24h")) == [2, 3, 5]
    assert numbers(read(desk, age="3d")) == [3, 5]
    assert numbers(read(desk, age="7d")) == [3, 5]
    assert numbers(read(desk, repo="EXAMPLE-ORG/APP", state="conflict")) == [2]
    # a repository of the setting without a current read holds no row; one the setting does not name is not found
    assert read(desk, repo="example-org/unread")["total"] == 0
    read(desk, status=404, repo="example-org/elsewhere")
    for name, value in (
        ("kind", "other"),
        ("state", "merged"),
        ("age", "year"),
        ("age", "day"),
        ("sort", "title"),
        ("person", "somebody"),
        ("after", "17"),
        ("after", ""),
        ("repo", "no slash"),
        ("limit", "1" * 4301),
        ("limit", ""),
        ("limit", "0"),
        ("limit", "51"),
        ("limit", "010"),
        ("limit", "ten"),
    ):
        refused = read(desk, status=400, **{name: value})
        assert refused == {"error": "request_invalid", "detail": {"pointers": [f"/{name}"]}}, name
    # a page after a pull request that is not the organization's is no page
    other = seed.id()
    elsewhere = seed.repo("example-org/other", org=other)
    stranger = seed.pull(elsewhere, 1, org_id=other)
    assert read(desk, status=400, after=stranger) == {"error": "request_invalid", "detail": {"pointers": ["/after"]}}


def test_the_orders_and_the_keyset_pages(desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch) -> None:
    states_world(seed)
    put(desk, ["Example-Org/App"])
    monkeypatch.setattr(every, "OPEN_ALL_MAX", 2)
    expected = {
        "newest": [1, 4, 6, 7, 2, 3, 5],
        "oldest": [5, 3, 2, 7, 6, 4, 1],
        "changed": [1, 2, 3, 4, 5, 6, 7],
        # by the order of `STATES`, then newest first
        "state": [1, 2, 3, 4, 7, 5, 6],
    }
    for sort, order in expected.items():
        seen: list[int] = []
        after: str | None = None
        while True:
            answer = read(desk, sort=sort) if after is None else read(desk, sort=sort, after=after)
            assert answer["total"] == len(order)
            seen += numbers(answer)
            after = answer["next"]
            assert answer["more"] == (after is not None)
            if after is None:
                break
        assert seen == order, sort


def test_a_short_page_names_the_total_of_the_whole_list_and_its_next_page(desk: Desk, seed: Seed) -> None:
    """The preview of a page (contracts/changes/LISTS-OPEN-PULLS.md): `limit` rows, the total of the whole list under
    the same filters, and the pages after it in the same order; a page that holds the whole list has no next one."""
    states_world(seed)
    put(desk, ["Example-Org/App", "example-org/unread"])
    whole = read(desk)
    first = read(desk, limit="3")
    assert (numbers(first), first["total"], first["uncounted"], first["more"]) == ([1, 4, 6], 7, 1, True)
    assert first["pulls"] == whole["pulls"][:3]
    second = read(desk, limit="3", after=first["next"])
    last = read(desk, limit="3", after=second["next"])
    assert (numbers(second), numbers(last)) == ([7, 2, 3], [5])
    assert (last["total"], last["more"], last["next"]) == (7, False, None)
    # the total follows the filters of the request, not the page
    aged = read(desk, limit="1", age="24h", sort="oldest")
    assert (numbers(aged), aged["total"], aged["more"]) == ([5], 3, True)
    release = read(desk, limit="1", kind="release")
    assert (numbers(release), release["total"], release["more"]) == ([8], 1, False)
    assert read(desk, limit="7") == read(desk, limit="50") == whole


def test_the_responsible_task_and_person_of_a_readable_workgroup(desk: Desk, seed: Seed) -> None:
    w = people_world(desk, seed)
    writer, admin = w["writer"], w["admin"]
    answer = read(desk)
    rows = {(item["repo"], item["number"]): item for item in answer["pulls"]}
    assert answer["total"] == 8  # lib 1 is a draft of the writer: every open one, drafts too
    assert rows[("example-org/app", 1)]["person_id"] == writer
    assert rows[("example-org/app", 1)]["task"]["id"] == w["mine"]
    assert rows[("example-org/app", 1)]["next"] == "person"
    assert rows[("example-org/app", 5)]["task"]["id"] == w["titled"]  # by its title
    assert rows[("example-org/lib", 3)]["person_id"] == admin  # the open working task before the closed creating one
    # a task of a workgroup the reader does not read: named as hidden, never with its number or person
    hidden = rows[("example-org/app", 3)]
    assert (hidden["task"], hidden["task_hidden"], hidden["person_id"], hidden["next"]) == (None, True, None, "author")
    assert rows[("example-org/app", 4)]["task"] is None
    assert not rows[("example-org/app", 4)]["task_hidden"]
    # the admin reads that workgroup too
    admin_rows = {(item["repo"], item["number"]): item for item in read(desk, actor=desk.scene.admin)["pulls"]}
    assert admin_rows[("example-org/app", 3)]["person_id"] == writer
    # the filter by person: the counts of `open-counts` with the same person, row for row
    mine = read(desk, person=writer)
    assert sorted((item["repo"], item["number"]) for item in mine["pulls"]) == [
        ("example-org/app", 1),
        ("example-org/app", 5),
        ("example-org/lib", 1),
        ("example-org/lib", 2),
    ]
    assert mine["total"] == 4
    counted = desk.scene.reader.browser.get(
        f"/v1/orgs/{desk.scene.org}/pulls/open-counts", params={"person": writer}
    ).json()
    assert counted["total"] == mine["total"]
    assert {item["person_id"] for item in mine["pulls"]} == {writer}
    assert numbers(read(desk, person=admin)) == [3, 2]
    assert read(desk, person=str(desk.scene.stranger.id))["total"] == 0
    # `none`: the open pull requests without any responsible task
    assert [(item["repo"], item["number"]) for item in read(desk, person="none")["pulls"]] == [("example-org/app", 4)]


def test_the_person_of_the_list_is_the_rule_of_the_task_list() -> None:
    """`every.PERSON` is `agent_hub.tasks.people.PERSON_SQL` over the task `tt`."""
    assert people.PERSON_SQL.replace("t.", "tt.") == every.PERSON


@pytest.mark.parametrize("switches", [ONE_PAGE_OFF], ids=["one-page-off"])
def test_with_the_switch_off_the_route_does_not_exist(desk: Desk, seed: Seed) -> None:
    states_world(seed)
    put(desk, ["Example-Org/App"])
    response = desk.scene.reader.browser.get(path(desk), extensions=NOT_CONTRACT)
    assert response.status_code == 404
    # the other reads of the overview answer as before
    assert desk.scene.reader.browser.get(f"/v1/orgs/{desk.scene.org}/pulls/open-counts").status_code == 200


@pytest.mark.parametrize("switches", [AGE_OFF], ids=["age-off"])
def test_with_the_age_filter_off_the_list_keeps_its_own_ages(desk: Desk, seed: Seed) -> None:
    """While `pulls_age_filter` is off the list's `age` is its own, exactly as #2021 built it: a day, a week or 30
    days; the page's values are refused at `/age`."""
    states_world(seed)
    put(desk, ["Example-Org/App", "example-org/unread"])
    assert numbers(read(desk, age="day")) == [2, 3, 5]
    assert numbers(read(desk, age="week")) == [3, 5]
    assert numbers(read(desk, age="month")) == [5]
    for value in every.PAGE_AGES:
        refused = read(desk, status=400, age=value)
        assert refused == {"error": "request_invalid", "detail": {"pointers": ["/age"]}}, value


def test_a_stranger_reads_nothing(desk: Desk) -> None:
    assert desk.scene.stranger.browser.get(path(desk), extensions=NOT_CONTRACT).status_code == 404
