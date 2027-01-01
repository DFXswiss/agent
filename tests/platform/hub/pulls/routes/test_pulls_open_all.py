"""U-HUB-pull-open-all (ADR-1516 section 10, contracts/changes/PULLS-EVERY-OPEN.md): every open pull request of the
repositories of the organization's overview setting, the full list of the one page "Pull Requests" - exactly the rows
`open-counts` counts, split into feature and release pull requests, each with its state in the order of precedence, its
blockers, its responsible task and person of a readable workgroup and who acts next; the total of the same statement;
the hub's filters, orders and keyset pages; a route only while the feature `pulls_one_page` is on."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_hub import features
from agent_hub.automerge import selfmerge
from agent_hub.automerge.rules import policy
from agent_hub.coordinator import jobs as coordinator_jobs
from agent_hub.coordinator import nextstep, nextstore
from agent_hub.coordinator import store as coordinated
from agent_hub.crypto.encoding import format_time
from agent_hub.features import Switches
from agent_hub.pulls import every, frames, history, shown
from agent_hub.tasks import people
from tests.platform.hub import person_waits
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.decisions import EARLIER, UNJUDGED, UNREAD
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


def sending(told: list[Any]) -> Callable[[Any], list[UUID]]:
    """`frames.send` that notes the organizations in `told` instead of publishing, and names them like `frames.send`, so
    that `frames.counted` hands them on to the course."""

    def send(org_ids: Any) -> list[UUID]:
        found = sorted({UUID(str(org)) for org in org_ids}, key=str)
        told.extend(found)
        return found

    return send


def path(desk: Desk) -> str:
    return f"/v1/orgs/{desk.scene.org}/pulls/open-all"


def sending(told: list[Any]) -> Callable[[Any], list[Any]]:
    """`frames.send` that only notes the organizations in `told` and, as the real one, answers with them."""

    def send(org_ids: Any) -> list[Any]:
        orgs = list(org_ids)
        told.extend(orgs)
        return orgs

    return send


def read(desk: Desk, status: int = 200, actor: Any = None, **params: str) -> Json:
    """The answer to a client that knows the present words (`every.FORM`)."""
    return former(desk, status, actor, **{"form": every.FORM, **params})


def former(desk: Desk, status: int = 200, actor: Any = None, **params: str) -> Json:
    """The answer to a client from before them, which sends no `form`."""
    extensions = NOT_CONTRACT if status != 200 else {}
    response = (actor or desk.scene.reader).browser.get(path(desk), params=params, extensions=extensions)
    assert response.status_code == status, response.text
    return dict(response.json())


def numbers(answer: Json) -> list[int]:
    return [item["number"] for item in answer["pulls"]]


def states_world(seed: Seed, name: str = "example-org/app") -> dict[str, str]:
    """One pull request of each state and blocker in the current repository `name`, a release pull request, ended ones
    and a repository without a current read."""
    now = seed.now
    app = seed.repo(name, read_at=now, reconciled_at=now)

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
    seed.judge()  # the hub's merge decision holds none of the ready ones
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
        4: ("review_defects", ["review1_defects", "review2_missing"], "author"),
        5: ("waiting", ["checks_running"], "ci"),
        6: ("ready", [], "merge"),
        7: ("review_missing", ["review1_missing", "review2_missing", "superseded"], "author"),
    }
    assert {number: row["age"] for number, row in rows.items() if row["age"] is not None} == {
        2: "24h",
        3: "7d",
        5: "7d",
    }
    assert answer["counted_at"] == format_time(seed.now)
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
    # both kinds in one list, in the same order
    both = read(desk, kind="all")
    assert (both["total"], numbers(both)) == (counts["total"], [1, 8, 4, 6, 7, 2, 3, 5])


def test_every_figure_is_the_number_of_the_rows_of_its_list(desk: Desk, seed: Seed) -> None:
    """ADR-1516 section 13: each figure of `open-counts` is the total of `open-all` with that one filter, and the list
    holds exactly so many rows - of every kind, for the setting and for a workgroup, a person in it and an age."""
    states_world(seed, "example-org/states")
    w = people_world(desk, seed)
    put(desk, ["example-org/states", "example-org/app", "example-org/lib"])
    path_counts = f"/v1/orgs/{desk.scene.org}/pulls/open-counts"
    wg = str(desk.scene.wg)
    for scope in ({}, {"age": "24h"}, {"wg": wg}, {"wg": wg, "person": w["writer"]}, {"wg": wg, "age": "7d"}):
        asked_as = {**scope, "form": every.FORM}
        figures = desk.scene.reader.browser.get(path_counts, params=asked_as).json()["figures"]
        for kind, split in figures.items():
            asked: list[tuple[int, dict[str, str]]] = [(split["open"], {})]
            asked += [(value, {"state": state}) for state, value in split["states"].items()]
            asked += [(value, {"next": actor}) for actor, value in split["next"].items()]
            if not scope.keys() & {"wg", "person"}:
                asked.append((split["no_task"], {"person": "none"}))
            for value, only in asked:
                found = read(desk, status=200, kind=kind, **{**scope, **only})
                assert (found["total"], len(found["pulls"])) == (value, value), (scope, kind, only)
            assert sum(split["states"].values()) == sum(split["next"].values()) == split["open"]
    assert figures["all"]["open"] == 0  # the last scope holds nothing: a real zero, not a dash


@pytest.mark.parametrize(
    ("judged", "hold"),
    [
        ({"verdict": "blocked", "blockers": ["checks"], "hold": EARLIER}, EARLIER),
        ({"built_at": timedelta(seconds=-601)}, UNREAD),
        (None, UNJUDGED),
    ],
    ids=["aggregate_earlier", "stale", "unjudged"],
)
def test_a_pull_request_the_hub_holds_is_waiting_and_names_its_condition(
    desk: Desk, seed: Seed, judged: Json | None, hold: Json
) -> None:
    """ADR-1869 section 7: reviews, checks and merge state are clean, and the hub's stored merge decision holds the
    pull request. Red before: the row said `ready` and that the merge is next, and the figure of the ready ones counted
    it."""
    states_world(seed)
    if judged is None:
        # the decision is of the head before the last push
        old = "UPDATE hub.core_pull_decision SET head_sha = %(old)s, assessed_sha = %(old)s WHERE number = 6"
        seed.run(old, {"old": SHA_B})
        seed.settle()
    else:
        built = {"built_at": seed.now + judged["built_at"]} if "built_at" in judged else {}
        seed.judge(number=6, **{**judged, **built})
    put(desk, ["Example-Org/App"])
    rows = {item["number"]: item for item in read(desk)["pulls"]}
    assert (rows[6]["state"], rows[6]["blockers"], rows[6]["merge_hold"]) == ("waiting", [], hold)
    assert rows[6]["next"] == "hub"  # nobody else has its step
    assert {number for number, row in rows.items() if row["merge_hold"] is not None} == {6}
    assert (read(desk, state="ready")["total"], read(desk, state="waiting")["total"]) == (0, 2)
    counts = desk.scene.reader.browser.get(f"/v1/orgs/{desk.scene.org}/pulls/open-counts").json()
    figures = counts["figures"]["feature"]["states"]
    assert (figures["ready"], figures["waiting"]) == (0, 2)
    assert {item["number"]: item["state"] for item in former(desk)["pulls"]}[6] == "waiting"
    # the hub's next decision ends the hold, and the next pass of the job stores it
    seed.judge(number=6)
    assert store(desk) == 1
    rows = {item["number"]: item for item in read(desk)["pulls"]}
    assert (rows[6]["state"], rows[6]["merge_hold"], rows[6]["next"]) == ("ready", None, "merge")


@pytest.fixture
def named(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, float]]:
    """The wakes of the job of the named pull requests (no job loop runs in a test), with none named before the test."""
    woken: list[tuple[str, float]] = []

    def wake(name: str, after: float = 0.0) -> None:
        if name == nextstore.CHANGED_JOB:  # the saved setting of `put` wakes its own job
            woken.append((name, after))

    monkeypatch.setattr(nextstore, "wake", wake)
    monkeypatch.setattr(nextstore, "CHANGED", nextstore.Changed())
    return woken


def test_a_named_pull_request_and_its_figures_are_stored_by_its_own_event(
    desk: Desk, seed: Seed, named: list[tuple[str, float]]
) -> None:
    """KONZEPT E-105: the job of the merge holds names what it changed, and no pass of `coordinator.next_steps` and no
    guard of open pull requests runs here. Red before: the row and the figures said "ready" until that pass."""
    states_world(seed)
    put(desk, ["Example-Org/App"])
    hub = desk.hub.app.state.hub

    def ready() -> tuple[str, int, int]:
        rows = {item["number"]: item for item in read(desk)["pulls"]}
        counts = desk.scene.reader.browser.get(f"/v1/orgs/{desk.scene.org}/pulls/open-counts").json()
        states = counts["figures"]["feature"]["states"]
        return rows[6]["state"], states["ready"], states["waiting"]

    assert ready() == ("ready", 1, 1)
    [(ident,)] = desk.fleet.rows("SELECT id FROM hub.core_pull WHERE number = 6")
    nextstore.changed({})
    assert named == []  # nothing changed, nothing to store
    seed.judge(number=6, verdict="blocked", blockers=["checks"], hold=EARLIER)
    assert ready() == ("ready", 1, 1)
    nextstore.changed({ident: UUID(seed.org)})
    assert named == [(nextstore.CHANGED_JOB, 0.0)]
    assert nextstore.store_changed(hub) == 1
    assert ready() == ("waiting", 0, 2)
    assert (nextstore.store_changed(hub), named[1:]) == (0, [])  # nothing is left over


def test_the_named_pull_requests_of_a_page_another_hub_holds_are_stored_right_after_it(
    desk: Desk, seed: Seed, named: list[tuple[str, float]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other hub may have read its snapshot before the change, so its own write is no substitute. A lost connection
    keeps every named pull request for the next pass."""
    states_world(seed)
    put(desk, ["Example-Org/App"])
    hub, org = desk.hub.app.state.hub, UUID(seed.org)
    [(ident,)] = desk.fleet.rows("SELECT id FROM hub.core_pull WHERE number = 6")
    seed.judge(number=6, verdict="blocked", blockers=["checks"], hold=EARLIER)
    monkeypatch.setattr(nextstore, "_pause", lambda: None)
    nextstore.changed({ident: org})
    with desk.hub.pool.connection() as other, shown.held(other, [org]):
        assert nextstore.store_changed(hub) == 0
    assert named == [(nextstore.CHANGED_JOB, 0.0), (nextstore.CHANGED_JOB, nextstore.PAUSE_SECONDS)]

    def lost(*_args: Any, **_named: Any) -> Any:
        raise psycopg.OperationalError("the server closed the connection")

    with monkeypatch.context() as patch:
        patch.setattr(nextstore, "_written", lost)
        with pytest.raises(psycopg.OperationalError):
            nextstore.store_changed(hub)
    assert nextstore.store_changed(hub) == 1
    assert read(desk, state="ready")["total"] == 0
    assert [job.name for job in coordinator_jobs.JOBS if job.wakeable and job.run is nextstore.store_changed] == [
        nextstore.CHANGED_JOB
    ]


def test_no_author_is_waived_review_2_and_who_acts_on_a_waiting_pull_request(desk: Desk, seed: Seed) -> None:
    """An author `one_review_authors` lists (any case) still needs Review 2, as every merge does (ADR-1153): without it
    the row is `review_missing` with the Review 2 blocker, like any other author's; `ci` acts only while the checks run
    or GitHub computes the merge state, a waiting row without checks names the author."""
    now = seed.now
    app = seed.repo("example-org/app", read_at=now, reconciled_at=now, one_review_authors=["listed-author"])
    seed.pull(app, 1, author="Listed-Author", ci="pending", **CLEAN, **R1_OK)
    seed.pull(app, 2, ci="pending", **CLEAN, **R1_OK)
    seed.pull(app, 3, ci="none", **CLEAN, **R1_OK, **R2_OK)
    seed.pull(app, 4, ci="success", mergeable="clean", mergeable_current=False, **R1_OK, **R2_OK)
    put(desk, ["example-org/app"])
    rows = {item["number"]: item for item in read(desk)["pulls"]}
    assert {number: (row["state"], row["blockers"], row["next"]) for number, row in rows.items()} == {
        1: ("review_missing", ["checks_running", "review2_missing"], "author"),
        2: ("review_missing", ["checks_running", "review2_missing"], "author"),
        3: ("waiting", ["checks_none"], "author"),
        4: ("waiting", ["merge_state"], "ci"),
    }
    assert sorted(numbers(read(desk, state="waiting"))) == [3, 4]


@pytest.mark.parametrize("merges", [True, False], ids=["the hub merges by itself", "it does not"])
def test_a_missing_review_is_named_only_where_it_is_due(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch, *, merges: bool
) -> None:
    """Red before: a release and a head whose Review 2 follows the merge named missing reviews nobody has to give. The
    rule holds per base (`hub.core_merge_rule`), Review 1 stays due, and defects count wherever they were found. It
    holds only while the hub merges by itself (`selfmerge.review2_after`), as at the merge. Red before: without that
    the rule alone hid a Review 2 the merge still asks for."""
    monkeypatch.setattr(selfmerge, "_BOUND", [merges])
    now = seed.now
    app = seed.repo("example-org/app", read_at=now, reconciled_at=now)
    rule = {"org_id": seed.org, "repo": "example-org/app", "base": "develop", "merge_after": "review1", "pulls": "all"}
    seed.insert("core_merge_rule", {**rule, "set_at": now})
    release = {"head": "develop", "base": "staging", "counted": False, "release": True, "class": "release"}
    bad = {"review2_result": "defects", "review2_head_sha": SHA_A, "review2_on_head": True}
    seed.pull(app, 1, ci="success", merge_ready=True, **CLEAN, **R1_OK)
    seed.pull(app, 2, ci="success", **CLEAN)
    seed.pull(app, 3, ci="success", **CLEAN, **R1_OK, **bad)
    seed.pull(app, 4, ci="success", base="other", **CLEAN, **R1_OK)
    seed.pull(app, 5, ci="success", merge_ready=True, **CLEAN, **release)
    seed.pull(app, 6, ci="success", merge_ready=True, **CLEAN, **bad, **release)
    seed.judge()  # the hub's merge decision holds none of the ready ones
    put(desk, ["example-org/app"])
    rows = {item["number"]: item for item in read(desk, kind="all")["pulls"]}
    assert {number: (row["state"], row["blockers"]) for number, row in rows.items()} == {
        1: ("ready", []) if merges else ("review_missing", ["review2_missing"]),
        2: ("review_missing", ["review1_missing"] if merges else ["review1_missing", "review2_missing"]),
        3: ("review_defects", ["review2_defects"]),
        4: ("review_missing", ["review2_missing"]),
        5: ("ready", ["release"]),
        6: ("review_defects", ["review2_defects", "release"]),
    }


def test_the_approval_policy_asks_no_review_of_a_release() -> None:
    """`shown._due` names no missing review of a release because the policy asks for none into its bases."""
    bases = policy.SHIPPED["bases"]
    assert {name: rule["reviews"] for name, rule in bases.items()} == {
        "develop": "a38",
        "staging": "none",
        "main": "none",
    }


def test_the_filters_of_the_hub(desk: Desk, seed: Seed) -> None:
    states_world(seed)
    put(desk, ["Example-Org/App", "example-org/unread"])
    states = {"draft": [1], "conflict": [2], "red": [3], "review_defects": [4], "review_missing": [7], "waiting": [5]}
    # the former state of a kept address means both states of a review. Red before: it was refused, and the page showed
    # a failed read (Review 2 of #4386)
    states["review"] = [4, 7]
    for state, expected in {**states, "ready": [6]}.items():
        found = read(desk, state=state)
        assert (numbers(found), found["total"]) == (expected, len(expected)), state
    for actor, expected in {"author": [1, 4, 7, 2, 3], "ci": [5], "merge": [6], "session": []}.items():
        found = read(desk, next=actor)
        assert (numbers(found), found["total"]) == (expected, len(expected)), actor
    # the hub keeps a figure for one of these filters at a time: with two of them the rows and no total (E-101)
    for several, expected in (
        ({"state": "red", "next": "author"}, [3]),
        ({"state": "red", "repo": "example-org/app"}, [3]),
        ({"state": "review", "next": "author"}, [4, 7]),
    ):
        found = read(desk, status=200, **several)
        assert (numbers(found), found["total"], found["uncounted"]) == (expected, None, 1), several
    # a bar has a figure for each of them (`agent_hub.pulls.persons`); a page from before it has none
    for form, total in ((every.FORM, 1), (every.FORM_WG, None)):
        found = read(desk, next="ci", person="none", form=form)
        assert (numbers(found), found["total"], found["uncounted"]) == ([5], total, 1), form
    # the age is the page's age filter at the top while `pulls_age_filter` is on (the test hub's state)
    assert numbers(read(desk, age="24h")) == [2, 3, 5]
    assert numbers(read(desk, age="3d")) == [3, 5]
    assert numbers(read(desk, age="7d")) == [3, 5]
    assert numbers(read(desk, repo="EXAMPLE-ORG/APP", state="conflict")) == [2]
    # a repository of the setting without a current read has no count, never a 0; one the setting does not name is not
    # found
    unread = read(desk, repo="example-org/unread")
    assert (unread["total"], unread["uncounted"], unread["pulls"]) == (None, 1, [])
    read(desk, status=404, repo="example-org/elsewhere")
    for name, value in (
        ("kind", "other"),
        ("state", "merged"),
        ("form", "1"),
        ("form", ""),
        ("next", "nobody"),
        ("wg", "x"),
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
    # a pull request of a workgroup has a responsible task, so `none` goes with no workgroup
    refused = read(desk, status=400, person="none", wg=str(desk.scene.wg))
    assert refused == {"error": "request_invalid", "detail": {"pointers": ["/person"]}}
    # a page after a pull request that is not the organization's is no page
    other = seed.id()
    elsewhere = seed.repo("example-org/other", org=other)
    stranger = seed.pull(elsewhere, 1, org_id=other)
    assert read(desk, status=400, after=stranger) == {"error": "request_invalid", "detail": {"pointers": ["/after"]}}


def test_a_client_from_before_the_present_words_gets_an_answer_it_can_read(desk: Desk, seed: Seed) -> None:
    """The decoder of the release before knows one state `review`, five actors and a number for every total, and refuses
    the whole list for one row of another form. A page open during the deployment sends no `form`. Red before: it got
    the new words and showed a failed read (Review 2 of #4386)."""
    known = {"draft", "conflict", "red", "review", "waiting", "ready"}
    actors = {"person", "author", "merge", "ci", "release"}
    put(desk, ["Example-Org/App", "example-org/unread"], counted=False)
    nothing = former(desk)
    assert (nothing["total"], nothing["uncounted"], nothing["pulls"]) == (0, 2, [])
    states_world(seed)
    store(desk)
    rows = {item["number"]: item for kind in ("feature", "release") for item in former(desk, kind=kind)["pulls"]}
    assert sorted(rows) == [1, 2, 3, 4, 5, 6, 7, 8]
    assert {item["state"] for item in rows.values()} == known
    assert {item["next"] for item in rows.values()} <= actors
    assert [number for number, item in rows.items() if item["state"] == "review"] == [4, 7]
    for asked, expected in (
        ({}, 7),
        ({"kind": "release"}, 1),
        ({"state": "review"}, 2),
        ({"state": "red", "age": "24h"}, 1),
        ({"repo": "example-org/app"}, 7),
        ({"person": "none"}, 7),
        ({"repo": "example-org/unread"}, 0),
    ):
        found = former(desk, status=200, **asked)
        assert (found["total"], len(found["pulls"])) == (expected, expected), asked
    page = former(desk, limit="2")
    assert (page["total"], len(page["pulls"]), page["more"]) == (7, 2, True)
    rest = former(desk, after=page["next"])
    assert (rest["total"], len(rest["pulls"])) == (7, 5)


def test_a_client_from_before_is_refused_what_its_words_cannot_answer_and_nothing_is_counted(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KONZEPT E-101: a number for every total, but the hub stores none for two of these filters together. Red before:
    the request counted the rows of the list (Review 2 of #4386). The values that client does not know need the present
    form as well. The same queries with `form` are answered, and no statement of either counts."""
    states_world(seed)
    put(desk, ["Example-Org/App", "example-org/unread"])
    texts: list[str] = []
    real = every.open_all

    class Recorded:
        """The connection of the request, which notes the whole text of each statement."""

        def __init__(self, connection: Any) -> None:
            self.connection = connection

        def execute(self, query: Any, *args: Any, **named: Any) -> Any:
            texts.append(str(query))
            return self.connection.execute(query, *args, **named)

    def recorded(connection: Any, *args: Any) -> Json:
        return real(cast(Any, Recorded(connection)), *args)

    monkeypatch.setattr(every, "open_all", recorded)
    combined = (
        {"state": "red", "repo": "example-org/app"},
        {"state": "review", "person": "none"},
        {"person": "none", "repo": "example-org/app"},
        {"person": "none", "repo": "example-org/app", "limit": "2"},
        {"state": "red", "repo": "example-org/unread"},
    )
    unknown = (
        {"kind": "all"},
        {"next": "author"},
        {"state": "review_defects"},
        {"state": "review_missing"},
        {"wg": str(desk.scene.wg)},
        {"person": str(desk.scene.writer.id)},
        {"wg": str(desk.scene.wg), "person": str(desk.scene.writer.id)},
    )
    for asked in (*combined, *unknown):
        assert former(desk, status=409, **asked) == {"error": "client_outdated"}, asked
        known = read(desk, status=200, form=every.FORM_WG, **asked)
        assert (known["total"] is None) == (asked in combined), asked
        read(desk, status=200, **asked)
    former(desk)
    assert any("core_pull_shown" in text for text in texts)
    assert [text for text in texts if "count(" in text.lower()] == []


@pytest.mark.parametrize("switches", [AGE_OFF], ids=["age-off"])
def test_a_client_from_before_with_the_ages_of_the_list_gets_the_stored_totals_only(desk: Desk, seed: Seed) -> None:
    """`day` and `week` are ages the hub stores figures of; for `month` it stores none."""
    states_world(seed)
    put(desk, ["Example-Org/App"])
    assert [former(desk, age=age)["total"] for age in ("day", "week")] == [3, 2]
    assert former(desk, status=409, age="month") == {"error": "client_outdated"}
    assert read(desk, age="month")["total"] is None


def test_a_client_from_before_names_the_person_where_a_session_or_the_hub_acts(desk: Desk, seed: Seed) -> None:
    w = people_world(desk, seed)
    new = {(item["repo"], item["number"]): item for item in read(desk)["pulls"]}
    old = {(item["repo"], item["number"]): item for item in former(desk)["pulls"]}
    assert {item["next"] for item in new.values()} <= {"session", "author"}
    mine, hidden = ("example-org/app", 1), ("example-org/app", 3)
    assert (old[mine]["next"], old[mine]["person_id"]) == ("person", w["writer"])
    assert (old[hidden]["next"], old[hidden]["person_id"], old[hidden]["task_hidden"]) == ("author", None, True)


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
    writer, admin, wg = w["writer"], w["admin"], str(desk.scene.wg)
    answer = read(desk)
    rows = {(item["repo"], item["number"]): item for item in answer["pulls"]}
    assert answer["total"] == 8  # lib 1 is a draft of the writer: every open one, drafts too
    assert rows[("example-org/app", 1)]["person_id"] == writer
    assert rows[("example-org/app", 1)]["task"]["id"] == w["mine"]
    assert rows[("example-org/app", 1)]["next"] == "session"  # its task's session works
    assert rows[("example-org/app", 5)]["task"]["id"] == w["titled"]  # by its title
    assert rows[("example-org/lib", 3)]["person_id"] == admin  # the open working task before the closed creating one
    # a task of a workgroup the reader does not read: named as hidden, never with its number or person
    hidden = rows[("example-org/app", 3)]
    assert (hidden["task"], hidden["task_hidden"], hidden["person_id"], hidden["next"]) == (None, True, None, "session")
    assert hidden["work"]["kind"] == "hidden"
    assert rows[("example-org/app", 4)]["task"] is None
    assert rows[("example-org/app", 4)]["next"] == "author"
    assert not rows[("example-org/app", 4)]["task_hidden"]
    # the admin reads that workgroup too
    admin_rows = {(item["repo"], item["number"]): item for item in read(desk, actor=desk.scene.admin)["pulls"]}
    assert admin_rows[("example-org/app", 3)]["person_id"] == writer
    # the filter by workgroup and person: the counts of `open-counts` with the same scope, row for row
    mine = read(desk, wg=wg, person=writer)
    assert sorted((item["repo"], item["number"]) for item in mine["pulls"]) == [
        ("example-org/app", 1),
        ("example-org/app", 5),
        ("example-org/lib", 1),
        ("example-org/lib", 2),
    ]
    assert mine["total"] == 4
    counted = desk.scene.reader.browser.get(
        f"/v1/orgs/{desk.scene.org}/pulls/open-counts", params={"wg": wg, "person": writer, "form": every.FORM}
    ).json()
    assert counted["total"] == mine["total"]
    assert {item["person_id"] for item in mine["pulls"]} == {writer}
    assert numbers(read(desk, wg=wg, person=admin)) == [3, 2]
    assert read(desk, wg=wg, person=str(desk.scene.stranger.id))["total"] == 0
    group = read(desk, wg=wg)
    assert (group["total"], len(group["pulls"])) == (6, 6)
    # `none`: the open pull requests without any responsible task
    assert [(item["repo"], item["number"]) for item in read(desk, person="none")["pulls"]] == [("example-org/app", 4)]


def work_world(desk: Desk, seed: Seed, *, counted: bool = True) -> dict[str, str]:
    """Eight open pull requests: 1, 2, 3 and 8 of the led task, whose main session has the job of 3; 4 of a task without
    the mode, 5 of a task of a workgroup the reader does not read, 6 and 7 of none, 7 with the decision that a person
    merges it. The ids of the repository, the two tasks and the main session. The job had its first pass unless
    `counted` is false."""
    now, writer = seed.now, str(desk.scene.writer.id)
    app = seed.repo("example-org/app", read_at=now, reconciled_at=now, coordinated=True)
    hidden = seed.id()
    seed.run(
        "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%(id)s, %(org)s, false, 0)",
        {"id": hidden, "org": seed.org},
    )
    seed.run(
        "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq, inherited)"
        " VALUES (%(wg)s, %(user)s, 'read', 0, true)",
        {"wg": hidden, "user": str(desk.scene.admin.id)},
    )
    led, secret = seed.task(desk.scene.wg, writer), seed.task(hidden, writer, session="idle")
    # every link is older than the job of number 3, so the session works on that one (`store.Touches.on`)
    made = now - timedelta(minutes=10)
    plain = seed.task(desk.scene.wg, writer, session="idle")
    main = str(desk.fleet.rows("SELECT id FROM hub.session WHERE task_id = %s", led)[0][0])
    tasks = {1: led, 2: led, 3: led, 4: plain, 5: secret, 8: led}
    for number in range(1, 9):
        seed.pull(app, number, created_at=now - timedelta(hours=2), changed_at=now, author=f"author-{number}")
        if number in tasks:
            row = {"id": seed.id(), "org_id": seed.org, "repo_id": app, "number": number, "task_id": tasks[number]}
            link = {"operation_id": seed.id(), "role": "created", "source": "operation", "at": made, "session_id": main}
            seed.insert("core_pull_task", {**row, **(link if tasks[number] == led else {**link, "session_id": None})})

    def kept(number: int, step: str, **values: Any) -> Json:
        since = format_time(now - timedelta(minutes=5))
        return {"step": step, "repo": "example-org/app", "number": number, "head": SHA_A, "since": since, **values}

    given = format_time(now - timedelta(minutes=5))
    order = {"id": seed.id(), "kind": "review_1", "at": given, "delivered_at": given, "session_id": main}
    states = {
        **kept(3, "review_1", order=order),
        "others": {
            "example-org/app#1": kept(1, "checks", wait_reason="checks_pending"),
            "example-org/app#2": kept(2, "observe", wait_reason="new_wait"),
        },
    }
    for task, state in ((led, states), (secret, kept(5, "checks", wait_reason="checks_pending"))):
        seed.run(
            "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at, driver_state)"
            " VALUES (%(task)s, 'coordinator', 1, 'on', %(by)s, 'web', %(now)s, %(state)s)",
            {"task": task, "by": writer, "now": now, "state": json.dumps(state)},
        )
    decision = {"repo_id": app, "org_id": seed.org, "head_sha": SHA_A, "assessed_sha": SHA_A, "rule_version": "1"}
    seed.insert(
        "core_pull_decision",
        {**decision, "number": 7, "verdict": "person", "assessed_at": now, "source_changed_at": now},
    )
    # a decision on an earlier state of the pull request counts for nothing
    earlier = now - timedelta(minutes=1)
    seed.insert(
        "core_pull_decision",
        {**decision, "number": 6, "verdict": "person", "assessed_at": earlier, "source_changed_at": earlier},
    )
    leads = {"wg_id": desk.scene.wg, "org_id": seed.org, "enabled": True, "set_by": writer, "set_at": now}
    seed.insert("wg_hub_leads", leads)
    put(desk, ["example-org/app"], counted=counted)
    return {"app": app, "led": led, "plain": plain, "main": main}


def store(desk: Desk) -> int:
    """One pass of the job `coordinator.next_steps`; the number of answers that changed."""
    return nextstore.run_job(desk.hub.app.state.hub)


def works(desk: Desk, actor: Any = None, *, stored: bool = True) -> dict[int, Json]:
    """The field `work` of every row by its number, after a pass of the job that stores it (`stored`)."""
    if stored:
        store(desk)
    return {item["number"]: item["work"] for item in read(desk, actor=actor)["pulls"]}


def test_a_step_a_page_from_before_does_not_know_comes_as_unknown_with_its_word(desk: Desk, seed: Seed) -> None:
    """Red before: a page loaded before the deployment refused the whole list for one such row."""
    assert set(nextstep.STEPS) >= every.LATER_STEPS
    assert every.UNKNOWN == nextstep.UNKNOWN
    app = work_world(desk, seed)["app"]
    before = works(desk)
    for step in sorted(every.LATER_STEPS):
        seed.run(
            f"UPDATE {shown.CORE.shown} SET work = work || jsonb_build_object('step', %(step)s::text)"
            " WHERE repo_id = %(app)s AND number = 1",
            {"step": step, "app": app},
        )
        for asked in (read, former):
            found = {item["number"]: item["work"] for item in asked(desk)["pulls"]}
            assert found == {**before, 1: {**before[1], "step": "unknown", "unknown": step}}, step


def test_the_place_in_the_queue_comes_beside_the_word_of_its_step(desk: Desk, seed: Seed) -> None:
    work_world(desk, seed)
    since = format_time(seed.now - timedelta(minutes=5))
    queued = {"wait_reason": "heavy_queue", "queued_since": since, "queue_place": 2}
    seed.run(
        "UPDATE hub.task_mode SET driver_state = jsonb_set(driver_state, '{others,example-org/app#1}',"
        " (driver_state #> '{others,example-org/app#1}') || %(queued)s::jsonb)"
        " WHERE driver_state #> '{others,example-org/app#1}' IS NOT NULL",
        {"queued": json.dumps(queued)},
    )
    found = works(desk)[1]
    assert (found["kind"], found["step"], found["unknown"]) == ("waiting", "unknown", "heavy_queue")
    assert (found["by"], found["since"], found["place"]) == ({"kind": "hub", "id": None}, since, 2)


def test_the_next_step_of_every_open_pull_request(desk: Desk, seed: Seed) -> None:
    """The field `work` (ADR-3368) of the task's newest pull request and of its others, of a task without the mode, of a
    word the hub does not know, of no task, of the owner's merge, and of a task of a hidden workgroup."""
    main, now = work_world(desk, seed)["main"], seed.now
    found = works(desk)
    by = {"kind": "session", "id": main}
    assert (found[3]["kind"], found[3]["step"], found[3]["by"]) == ("running", "review_1", by)
    assert found[3]["until"] == format_time(now - timedelta(minutes=5) + timedelta(hours=4))
    assert (found[1]["kind"], found[1]["step"], found[1]["by"]["kind"]) == ("waiting", "checks_pending", "checks")
    assert (found[2]["kind"], found[2]["step"], found[2]["unknown"]) == ("idle", "unknown", "new_wait")
    assert (found[8]["kind"], found[8]["step"]) == ("idle", "not_seen")
    assert found[5] == {
        "kind": "hidden",
        "step": None,
        "unknown": None,
        "by": None,
        "since": None,
        "until": None,
        "overdue": False,
    }
    assert works(desk, desk.scene.admin)[5]["step"] == "checks_pending"
    assert (found[4]["kind"], found[4]["step"]) == ("idle", "not_led")
    assert (found[6]["kind"], found[6]["step"]) == ("idle", "no_task")
    assert (found[7]["kind"], found[7]["step"], found[7]["by"]) == ("owner", "merge", {"kind": "owner", "id": None})
    # who acts next is read off the full answer, so a caller who sees it hidden sees the same actor
    actors = {1: "ci", 2: "session", 3: "session", 4: "session", 5: "ci", 6: "author", 7: "person", 8: "session"}
    for caller in (desk.scene.reader, desk.scene.admin):
        assert {item["number"]: item["next"] for item in read(desk, actor=caller)["pulls"]} == actors


def test_a_failing_decision_is_shown_and_an_unreadable_state_stops_no_other_row(desk: Desk, seed: Seed) -> None:
    """ADR-1417 addendum "One failing pull request stops no other": the row names the class of the error from the third
    failure in a row on. Red before for the unreadable state: a job whose session is no ID ended the whole pass."""
    world = work_world(desk, seed)
    before = works(desk)

    def keep(path: str, value: Json) -> None:
        seed.run(
            "UPDATE hub.task_mode SET driver_state = jsonb_set(driver_state, %(path)s::text[], %(value)s::jsonb)"
            " WHERE task_id = %(task)s",
            {"path": path, "value": json.dumps(value), "task": world["led"]},
        )

    entry = {"count": 3, "error": "QueryCanceled", "since": format_time(seed.now)}
    keep("{failed}", {"example-org/app#8": entry, "example-org/app#1": {**entry, "count": 2}})
    keep("{others,example-org/app#2,order}", {"id": "no ID", "kind": "review_1", "session_id": "no ID"})
    found = works(desk)
    assert (found[8]["kind"], found[8]["step"], found[8]["unknown"]) == ("idle", "step_failed", "QueryCanceled")
    assert found[8]["since"] == format_time(seed.now)
    assert {item["number"]: item["next"] for item in read(desk)["pulls"]}[8] == "hub"
    assert {number: found[number] for number in (1, 3, 4, 6, 7)} == {n: before[n] for n in (1, 3, 4, 6, 7)}
    keep("{failed}", {"*": entry})  # what all pull requests of the task share fails: every one it leads shows it
    found = works(desk)
    assert {number: found[number]["step"] for number in (1, 2, 8)} == dict.fromkeys((1, 2, 8), "step_failed")
    assert found[4] == before[4]


def test_a_review_with_defects_is_no_wait_for_a_person(desk: Desk, seed: Seed) -> None:
    """Defect 8 (ADR-1516 section 13): a pull request the machine does not lead has a wait for a person and Review 1
    found defects. Red before: the stored step was `person_wait`, beside the state `review`, though the wait holds only
    Ready and the merge (ADR-3398). Finished, it does wait for the person."""
    work_world(desk, seed)
    person_waits.wait(desk.fleet, number=4)

    def change(**values: Any) -> tuple[Any, ...]:
        columns = ", ".join(f"{name} = %({name})s" for name in values)
        seed.run(f"UPDATE hub.core_pull SET {columns} WHERE number = 4", values)
        store(desk)
        [row] = [item for item in read(desk)["pulls"] if item["number"] == 4]
        return row["state"], row["next"], row["work"]["kind"], row["work"]["step"], row["blockers"]

    found = change(ci="success", **CLEAN, **{**R1_OK, "review1_result": "defects"})
    assert found == ("review_defects", "session", "idle", "not_led", ["review1_defects", "review2_missing"])
    assert change(**R1_OK) == ("review_missing", "session", "idle", "not_led", ["review2_missing"])
    assert change(**R2_OK) == ("waiting", "person", "idle", "person_wait", [])
    # the checks run again: the row waits for them and not for the person
    assert change(ci="pending") == ("waiting", "ci", "waiting", "checks_pending", ["checks_running"])


def test_the_facts_and_the_step_of_a_row_are_of_one_snapshot(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A push committed between the two reads of a page (Review 1 of #4386). Red before: the row held the state of the
    old head and the step of the new one, a finished head beside a machine that has not decided it yet."""
    world = work_world(desk, seed)
    finished = {"step": "done", "repo": "example-org/app", "number": 8, "head": SHA_A, "wait_reason": "merge_pending"}
    seed.run(
        "UPDATE hub.task_mode SET driver_state = %(state)s WHERE task_id = %(task)s",
        {"state": json.dumps(finished), "task": world["led"]},
    )
    ready = {"ci": "success", "merge_ready": True, **CLEAN, **R1_OK, **R2_OK}
    seed.run(f"UPDATE hub.core_pull SET {', '.join(f'{name} = %({name})s' for name in ready)} WHERE number = 8", ready)
    seed.judge(world["app"], 8)
    real = nextstep.read
    pushed: list[bool] = []

    def push_between(connection: Any, pulls: Any, now: Any) -> Any:
        if not pushed:
            pushed.append(True)
            seed.run(
                "UPDATE hub.core_pull SET head_sha = %(head)s, ci = 'pending', merge_ready = false,"
                " review1_on_head = false, review2_on_head = false WHERE number = 8",
                {"head": SHA_B},
            )
        return real(connection, pulls, now)

    def row() -> tuple[str, str, str]:
        [found] = [item for item in read(desk)["pulls"] if item["number"] == 8]
        return found["state"], found["next"], found["work"]["step"]

    monkeypatch.setattr(nextstep, "read", push_between)
    store(desk)
    assert row() == ("ready", "merge", "merge_pending")
    store(desk)
    assert row() == ("review_missing", "hub", "head_unread")


def test_a_hub_that_waited_for_another_one_writes_no_older_facts_over_newer_ones(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two hubs of a deployment: the lock comes before every read of the page, and ends after its transaction. A write
    past the lock, which no writer of the hub makes, PostgreSQL refuses to write over, and the page is read again."""
    work_world(desk, seed)
    real, held = shown.facts, shown.held
    order: list[str] = []

    @contextmanager
    def locked(connection: Any, orgs: Any, *, wait_ms: int = 0) -> Iterator[None]:
        with held(connection, orgs, wait_ms=wait_ms):
            # nothing of the lock's own transaction is left, so the snapshot of the next one is younger than the lock
            assert connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
            order.append("lock")
            yield

    def overtaken(connection: Any, pulls: Any, *, records: bool) -> Any:
        order.append("facts")
        found = real(connection, pulls, records=records)
        if order.count("facts") == 1:  # the other hub read a newer state of number 4 and stored it
            seed.run("UPDATE hub.core_pull SET draft = true WHERE number = 4", {})
            seed.run(
                "UPDATE hub.core_pull_shown SET state = 'draft', rank = 1, blockers = '{draft}' WHERE number = 4", {}
            )
        return found

    # what this hub read before is a change too: without the refusal it would replace the newer row
    seed.run("UPDATE hub.core_pull SET ci = 'failure' WHERE number = 4", {})
    monkeypatch.setattr(shown, "held", locked)
    monkeypatch.setattr(shown, "facts", overtaken)
    store(desk)
    assert order == ["lock", "facts", "lock", "facts", "lock"]  # the page twice, then the end of the pass
    [row] = [item for item in read(desk)["pulls"] if item["number"] == 4]
    assert (row["state"], "checks_red" in row["blockers"]) == ("draft", True)
    assert read(desk, state="draft")["total"] == 1


def test_a_hub_never_waits_in_a_statement_for_another_one(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Another hub holds the figures of the organization, here on the same thread: a statement that waited for it would
    wait for ever. Red before: the lock waited for the other's whole transaction (Review 2 of
    #4386). The pass tries `ATTEMPTS` times and leaves the page to the next one; released in time, the same pass goes on
    with a snapshot of after the other's commit."""
    work_world(desk, seed)
    before = read(desk)
    seed.run("UPDATE hub.core_pull SET draft = true WHERE number = 4", {})
    desk.hub.clock.advance(5)
    pauses: list[int] = []
    monkeypatch.setattr(nextstore, "_pause", lambda: pauses.append(1))
    with desk.hub.pool.connection() as other, shown.held(other, [UUID(seed.org)]):
        assert store(desk) == 0
        # the page and the end of the pass, each with a pause before every further try
        assert len(pauses) == 2 * (nextstore.ATTEMPTS - 1)
    assert read(desk) == before
    assert "coordinator.next_steps" not in caplog.text
    with desk.hub.pool.connection() as other:
        holding = shown.held(other, [UUID(seed.org)])
        holding.__enter__()

        def commit() -> None:
            seed.run("UPDATE hub.core_pull SET draft = true WHERE number = 6", {})
            holding.__exit__(None, None, None)

        monkeypatch.setattr(nextstore, "_pause", commit)
        assert store(desk) == 2
    assert sorted(numbers(read(desk, state="draft"))) == [4, 6]
    assert read(desk)["counted_at"] == format_time(desk.hub.clock())


class Before:
    """A pooled connection that calls `before` with the parameters of every request for a lock of the figures, ahead of
    it; everything else goes to the real connection."""

    def __init__(self, real: Any, before: Callable[[Any], None]) -> None:
        self.real, self.before = real, before

    def execute(self, query: Any, params: Any = None, **named: Any) -> Any:
        if "_advisory_" in str(query) and "unlock" not in str(query):
            self.before(params)
        return self.real.execute(query, params, **named)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.real, name)


class BeforePool:
    """The hub's pool lending its connections as `Before`."""

    def __init__(self, pool: Any, before: Callable[[Any], None]) -> None:
        self.pool, self.before = pool, before

    @contextmanager
    def connection(self) -> Iterator[Any]:
        with self.pool.connection() as real:
            yield Before(real, self.before)


def test_a_repository_another_hub_took_out_while_this_one_locked_its_page_does_not_come_back(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two hubs on two connections. The page of this one holds pull requests of two organizations; between its two locks
    the other hub settles the second one, of which `gone`, a repository with a current count and no row, was removed.
    Red before: this hub's snapshot was of its first lock, so it stored the new pull request of `gone` as counted, with
    its figures, and PostgreSQL refused nothing: `open-all` answered 500 (Review 2 of #4386)."""
    now = seed.now
    first = "00000000-0000-7000-8000-000000000001"  # its lock comes before the one of the scene's organization
    other = seed.repo("example-org/first", org=first, read_at=now, reconciled_at=now)
    seed.pull(other, 1, org_id=first)
    gone, stays = (seed.repo(f"example-org/{name}", read_at=now, reconciled_at=now) for name in ("gone", "stays"))
    seed.pull(stays, 1)
    put(desk, ["example-org/gone", "example-org/stays"])
    assert (read(desk)["total"], read(desk)["uncounted"]) == (1, 0)
    seed.pull(gone, 7)
    put(desk, ["example-org/stays"], counted=False)
    seed.run("UPDATE hub.core_repo SET unlisted_at = %(at)s WHERE id = %(id)s", {"at": now, "id": gone})
    settled: list[Any] = []

    def settle_there(params: Any) -> None:
        if settled or str(params[0]) != seed.org:
            return
        settled.append(params)
        monkeypatch.setattr(nextstore, "_pause", lambda: None)
        store(desk)  # the other hub: its page meets the lock this one holds, its settlement does not
        # what this hub's own settlement would repair later is read before it
        monkeypatch.setattr(nextstore, "_settle", lambda *_args: None)

    hub = desk.hub.app.state.hub
    nextstore.run_job(replace(hub, pool=cast(Any, BeforePool(hub.pool, settle_there))))
    assert len(settled) == 1
    found = read(desk)
    assert (found["total"], found["uncounted"], numbers(found)) == (1, 0, [1])
    counts = desk.scene.reader.browser.get(f"/v1/orgs/{desk.scene.org}/pulls/open-counts").json()
    assert (counts["total"], [entry["open"] for entry in counts["repos"]]) == (1, [1])
    # worked out, so there is a row, and it counts nowhere
    assert desk.fleet.rows("SELECT counted FROM hub.core_pull_shown WHERE repo_id = %s", gone) == [(False,)]
    figure = "SELECT count(*) FROM hub.core_pull_figure WHERE name = 'repo' AND key = %s AND value > 0"
    assert desk.fleet.rows(figure, gone) == [(0,)]


def test_a_counted_row_outside_the_setting_never_fails_the_list(
    desk: Desk, seed: Seed, caplog: pytest.LogCaptureFixture
) -> None:
    """No writer leaves one; if one stood there, the list would answer the rows of the setting, page by page, and say so
    in the log. Red before: 500."""
    app, lib = (seed.repo(f"example-org/{name}", read_at=seed.now, reconciled_at=seed.now) for name in ("app", "lib"))
    for number in (1, 2, 3):
        seed.pull(app, number, created_at=seed.now - timedelta(hours=number))
    seed.pull(lib, 9, created_at=seed.now - timedelta(minutes=90))
    put(desk, ["example-org/app", "example-org/lib"])
    seed.run("UPDATE hub.core_pull_counted SET repos = repos - 1, size = 1", {})
    first = read(desk, limit="2")
    assert (numbers(first), first["more"]) == ([1], True)
    second = read(desk, limit="2", after=first["next"])
    assert (numbers(second), second["more"], second["next"]) == ([2, 3], False, None)
    assert f"open-all of organization {seed.org} left out counted rows" in caplog.text


FIXTURES = Path(__file__).parents[5] / "contracts/fixtures/api"
READS = ("open-all", "open-counts", "open-list", "open-history")


@pytest.mark.parametrize("switches", [AGE_OFF], ids=["age-off"])  # `age=week` is a value of the list's own filter
@pytest.mark.parametrize("name", READS)
def test_the_route_answers_every_valid_fixture_of_its_query(desk: Desk, seed: Seed, name: str) -> None:
    """Red before: a fixture with a person and without `form` was valid by the schema and `409` by the route."""
    states_world(seed)
    put(desk, ["Example-Org/App"])
    known = {"wg": str(desk.scene.wg), "person": str(desk.scene.reader.id), "after": read(desk)["pulls"][0]["id"]}
    fixtures = sorted((FIXTURES / f"pulls-{name}.request/valid").glob("*.json"))
    assert fixtures
    for fixture in fixtures:
        query = json.loads(fixture.read_text())
        named = {key: value for key, value in known.items() if query.get(key, "").count("-") == 4}
        url = f"/v1/orgs/{desk.scene.org}/pulls/{name}"
        response = desk.scene.reader.browser.get(url, params={**query, **named})
        assert response.status_code == 200, (fixture.name, response.text)


def test_the_step_a_hub_of_the_release_before_writes_stands_beside_no_facts(desk: Desk, seed: Seed) -> None:
    """During a deployment that hub still stores its own step of every pull request in `hub.core_pull_next`. Red before:
    the list read it there, so a wait for a person stood beside the next actor `session` (Review 2 of #4386)."""
    work_world(desk, seed)
    before = read(desk)
    step = json.dumps({**works(desk, stored=False)[4], "step": "person_wait"})
    seed.run(
        "INSERT INTO hub.core_pull_next (pull_id, org_id, wgs, work, outside, changed_at)"
        " SELECT id, org_id, '{}', %(step)s, %(step)s, %(now)s FROM hub.core_pull",
        {"step": step, "now": seed.now},
    )
    assert read(desk) == before
    assert store(desk) == 0
    assert read(desk) == before


def test_a_writer_that_is_overtaken_every_time_leaves_its_page_to_the_next_pass(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    work_world(desk, seed, counted=False)
    asked: list[int] = []

    def overtaken(_connection: Any, pulls: Any, **_named: Any) -> Any:
        asked.append(len(pulls))
        raise psycopg.errors.SerializationFailure("invented")

    monkeypatch.setattr(shown, "facts", overtaken)
    assert (store(desk), asked) == (0, [8] * nextstore.ATTEMPTS)


def test_a_row_that_cannot_be_worked_out_concerns_its_own_organization_alone(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two organizations, one with a row that fails in every pass (Review 1 of #4386). Red before: `counted_at` stood
    still for both, and after a minute every snapshot of both charts was partial."""
    other = seed.id()
    for org, name in ((seed.org, "example-org/app"), (other, "example-org/other")):
        repo = seed.repo(name, org=org, read_at=seed.now, reconciled_at=seed.now)
        for number in (1, 2):
            seed.pull(repo, number, org_id=org)
        seed.insert(
            "core_pull_overview",
            {"org_id": org, "repos": [name], "set_by": str(desk.scene.admin.id), "set_at": seed.now},
        )
    assert store(desk) == 4
    [(broken,)] = desk.fleet.rows("SELECT id FROM hub.core_pull WHERE org_id = %s AND number = 2", other)
    real = nextstep.read

    def read_but_one(connection: Any, pulls: Any, now: Any) -> Any:
        if broken in pulls:
            raise ValueError("invented")
        return real(connection, pulls, now)

    monkeypatch.setattr(nextstep, "read", read_but_one)
    desk.hub.clock.advance(120)
    store(desk)
    now = desk.hub.clock()
    times = {
        str(org): counted for org, counted in desk.fleet.rows("SELECT org_id, counted_at FROM hub.core_pull_counted")
    }
    assert times == {seed.org: now, other: seed.now}
    assert history.run_job(desk.hub.app.state.hub) == 2
    assert desk.fleet.rows("SELECT DISTINCT complete, total FROM hub.core_pull_open_snapshot") == [(True, 2)]


def test_the_page_shows_what_the_job_stored_and_works_out_nothing(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KONZEPT E-101: the list says so while the hub has no answer yet, shows the stored one, and follows a change only
    with the next pass. Red before: the request worked the field out itself. Only a changed answer is written, and the
    browsers are told of it."""
    world = work_world(desk, seed, counted=False)
    told: list[Any] = []
    monkeypatch.setattr(frames, "send", sending(told))
    nothing: Json = {"total": None, "uncounted": 1, "pulls": [], "more": False, "next": None, "counted_at": None}
    assert read(desk) == nothing
    assert store(desk) == 8
    assert {str(org) for org in told} == {seed.org}
    before = works(desk, stored=False)
    assert (before[3]["kind"], before[4]["step"], before[5]["kind"]) == ("running", "not_led", "hidden")
    times = desk.fleet.rows("SELECT max(stored_at) FROM hub.core_pull_shown")
    desk.hub.clock.advance(10)
    told.clear()
    assert (store(desk), told) == (0, [])
    assert desk.fleet.rows("SELECT max(stored_at) FROM hub.core_pull_shown") == times
    desk.fleet.rows("UPDATE hub.session SET state = 'working' WHERE task_id = %s RETURNING id", world["plain"])
    assert works(desk, stored=False) == before
    assert store(desk) == 1
    assert works(desk, stored=False)[4]["kind"] == "running"


def test_the_list_is_read_whole_while_a_page_of_the_job_is_written_and_not_committed(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A request beside a pass of the job (ADR-1191 section 6): with each page written in a transaction that is still
    open, the list holds every row, those of the committed pages with their new facts and the others with their last
    ones, and each total is the number of the rows of its list at that moment."""
    work_world(desk, seed)
    seed.run("UPDATE hub.core_pull SET draft = true WHERE org_id = %(org)s", {"org": seed.org})
    monkeypatch.setattr(nextstore, "PAGE", 4)
    keep = nextstore.keep
    beside: list[tuple[Json, Json]] = []

    def written(*args: Any, **named: Any) -> Any:
        found = keep(*args, **named)
        # on another connection: the job commits only after these answers
        beside.append((read(desk), read(desk, state="draft")))
        return found

    monkeypatch.setattr(nextstore, "keep", written)
    assert store(desk) == 8
    after = read(desk)
    assert (after["total"], len(after["pulls"])) == (8, 8)
    assert [(whole["total"], numbers(whole)) for whole, _drafts in beside] == [(8, numbers(after))] * 2
    assert [(drafts["total"], len(drafts["pulls"])) for _whole, drafts in beside] == [(0, 0), (4, 4)]
    assert read(desk, state="draft")["total"] == 8


def test_a_pull_request_that_cannot_be_worked_out_holds_back_no_other(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A repository is counted once every open pull request of it was worked out. After that a new one that cannot be
    worked out is missing in the list and its total alike, and one that was keeps its last answer; `counted_at` moves
    only with a pass that worked out every pull request."""
    world = work_world(desk, seed, counted=False)
    [(broken,)] = desk.fleet.rows("SELECT id FROM hub.core_pull WHERE number = 2")
    real = nextstep.read

    def read_but_one(connection: Any, pulls: Any, now: Any) -> Any:
        if broken in pulls:
            raise ValueError("invented")
        return real(connection, pulls, now)

    monkeypatch.setattr(nextstep, "read", read_but_one)
    assert store(desk) == 7
    found = read(desk)
    # red before: the first fill without number 2 was a total of 7 (Review 2 of #4386)
    assert (found["total"], found["uncounted"], numbers(found), found["counted_at"]) == (None, 1, [], None)
    assert f"coordinator.next_steps failed for 1 pull requests from {broken} on" in caplog.text
    monkeypatch.setattr(nextstep, "read", real)
    assert store(desk) == 1
    whole, at = read(desk), format_time(desk.hub.clock())
    assert (whole["total"], whole["counted_at"]) == (8, at)
    monkeypatch.setattr(nextstep, "read", read_but_one)
    desk.hub.clock.advance(5)
    assert store(desk) == 0
    assert read(desk) == whole
    # a new one of a counted repository that fails in its first pass hides none of the others
    new = seed.pull(world["app"], 9)
    broken = type(broken)(new)
    assert store(desk) == 0
    assert read(desk) == whole
    counts = desk.scene.reader.browser.get(f"/v1/orgs/{desk.scene.org}/pulls/open-counts").json()
    assert (counts["total"], counts["figures"]["feature"]["open"], len(whole["pulls"])) == (8, 8, 8)
    monkeypatch.setattr(nextstep, "read", real)
    assert store(desk) == 1
    assert (read(desk)["total"], read(desk)["counted_at"]) == (9, format_time(desk.hub.clock()))

    def lost(*_args: Any) -> Any:
        raise psycopg.OperationalError("invented")

    # without the database a pass ends at its first page: the next one tries again
    monkeypatch.setattr(nextstep, "read", lost)
    with pytest.raises(psycopg.OperationalError):
        store(desk)


def failing(monkeypatch: pytest.MonkeyPatch, broken: str) -> Any:
    """The job cannot work out the pull request `broken`; what works out every one, to be set back."""
    real = nextstep.read

    def read_but_one(connection: Any, pulls: Any, now: Any) -> Any:
        if UUID(broken) in pulls:
            raise ValueError("invented")
        return real(connection, pulls, now)

    monkeypatch.setattr(nextstep, "read", read_but_one)
    return real


@pytest.mark.parametrize("before", ["never read", "read failed", "stood empty"])
def test_a_repository_gets_its_count_only_from_a_pass_that_worked_out_all_of_it(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch, before: str
) -> None:
    """The setting names a repository before its first reconciliation completed, and a pass settles it meanwhile; then
    the reader stores eight pull requests and the hub cannot work out one of them. Red before: the pass without a read
    set `worked_at`, and the ten minutes of a repository that had a count let this one show seven of eight (Review 2 of
    #4386). The same for one that had a count and lost it with its read; `stood empty` had none but an empty one, a real
    count, which it keeps for these ten minutes."""
    whole: dict[str, Any] = {} if before == "never read" else {"read_at": seed.now, "reconciled_at": seed.now}
    app = seed.repo("example-org/app", **whole)
    put(desk, ["example-org/app"])

    def shows() -> tuple[Any, ...]:
        found = read(desk)
        counts = desk.scene.reader.browser.get(f"/v1/orgs/{desk.scene.org}/pulls/open-counts").json()
        return found["total"], found["uncounted"], len(found["pulls"]), counts["repos"][0]["open"]

    dash = (None, 1, 0, None)
    assert shows() == (dash if before == "never read" else (0, 0, 0, 0))
    if before == "read failed":
        seed.run("UPDATE hub.core_repo SET read_error = 'forbidden'", {})
        store(desk)
        assert shows() == dash
    desk.hub.clock.advance(60)
    pulls = [seed.pull(app, number) for number in range(1, 9)]
    seed.run(
        "UPDATE hub.core_repo SET read_error = NULL, read_at = %(at)s, reconciled_at = %(at)s",
        {"at": desk.hub.clock()},
    )
    real = failing(monkeypatch, pulls[-1])
    for _ in range(2):
        store(desk)
        assert shows() == ((7, 0, 7, 7) if before == "stood empty" else dash)
        desk.hub.clock.advance(5)
    monkeypatch.setattr(nextstep, "read", real)
    store(desk)
    assert shows() == (8, 0, 8, 8)


def test_a_pull_request_reopened_during_the_pass_waits_for_the_next_one(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It has a row of before it was closed. Reopened after the pass had listed the open ones, it was not worked out:
    `counted_at` stands still, and that old row counts nowhere. Red before: it counted with its old facts beside a check
    of this moment (Review 1 of #4386)."""
    app = seed.repo("example-org/app", read_at=seed.now, reconciled_at=seed.now)
    for number in (1, 2):
        seed.pull(app, number)
    put(desk, ["example-org/app"])

    def moved(state: str) -> None:
        seed.run(
            "UPDATE hub.core_pull SET state = %(state)s, draft = true, closed_at = %(at)s WHERE number = 2",
            {"state": state, "at": None if state == "open" else desk.hub.clock()},
        )

    moved("closed")
    desk.hub.clock.advance(5)
    store(desk)
    checked = read(desk)
    assert (checked["total"], checked["counted_at"]) == (1, format_time(desk.hub.clock()))
    settle = nextstore._settle

    def reopened(*args: Any) -> None:
        moved("open")
        settle(*args)

    monkeypatch.setattr(nextstore, "_settle", reopened)
    desk.hub.clock.advance(5)
    store(desk)
    assert read(desk) == checked
    monkeypatch.setattr(nextstore, "_settle", settle)
    store(desk)
    found = read(desk)
    assert {item["number"]: item["state"] for item in found["pulls"]} == {1: "review_missing", 2: "draft"}
    assert (found["total"], found["counted_at"]) == (2, format_time(desk.hub.clock()))


def test_a_row_the_hub_cannot_work_out_again_is_shown_for_ten_minutes_only(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its last facts are kept, with the age and the person of that time. Red before: they were shown as present ones
    without an end (Review 1 of #4386). After `shown.STALE_SECONDS` its repository alone has no current count, until a
    pass works out all of it again."""
    app, lib = (seed.repo(f"example-org/{name}", read_at=seed.now, reconciled_at=seed.now) for name in ("app", "lib"))
    broken = UUID(seed.pull(app, 1))
    seed.pull(app, 2)
    seed.pull(lib, 1)
    put(desk, ["example-org/app", "example-org/lib"])
    real = nextstep.read

    def read_but_one(connection: Any, pulls: Any, now: Any) -> Any:
        if broken in pulls:
            raise ValueError("invented")
        return real(connection, pulls, now)

    def later(seconds: int) -> tuple[Any, ...]:
        """The figures after a pass so much later, with every repository read again."""
        desk.hub.clock.advance(seconds)
        seed.run("UPDATE hub.core_repo SET read_at = %(at)s", {"at": desk.hub.clock()})
        store(desk)
        found = read(desk)
        return found["total"], found["uncounted"], len(found["pulls"]), found["counted_at"]

    checked = format_time(seed.now)
    monkeypatch.setattr(nextstep, "read", read_but_one)
    assert later(shown.STALE_SECONDS) == (3, 0, 3, checked)
    assert later(1) == (1, 1, 1, checked)
    counts = desk.scene.reader.browser.get(f"/v1/orgs/{desk.scene.org}/pulls/open-counts").json()
    assert [entry["open"] for entry in counts["repos"]] == [None, 1]
    monkeypatch.setattr(nextstep, "read", real)
    assert later(1) == (3, 0, 3, format_time(desk.hub.clock()))
    # a pass that only moves the time of the last check is no news for a page
    told: list[Any] = []
    monkeypatch.setattr(frames, "send", sending(told))
    assert later(5) == (3, 0, 3, format_time(desk.hub.clock()))
    assert told == []


@pytest.mark.parametrize(
    ("error", "ends"),
    [
        (psycopg.errors.DeadlockDetected("invented"), False),
        (psycopg.errors.QueryCanceled("invented"), False),
        (psycopg.errors.AdminShutdown("invented"), True),
        (psycopg.errors.ConnectionFailure("invented"), True),
    ],
    ids=lambda value: type(value).__name__,
)
def test_a_page_the_database_refused_holds_back_no_other_page(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch, error: psycopg.OperationalError, ends: bool
) -> None:
    """Red before: a deadlock of the first page ended the pass, so the pages after it kept their old answers. It is not
    asked again in the same pass; a lost connection ends the pass."""
    work_world(desk, seed, counted=False)
    monkeypatch.setattr(nextstore, "PAGE", 4)
    real = nextstep.read
    asked: list[int] = []

    def read(connection: Any, pulls: Any, now: Any) -> Any:
        asked.append(len(pulls))
        if len(asked) == 1:
            raise error
        return real(connection, pulls, now)

    monkeypatch.setattr(nextstep, "read", read)
    if ends:
        with pytest.raises(type(error)):
            store(desk)
        assert asked == [4]
        return
    assert (store(desk), asked) == (4, [4, 4])


@pytest.mark.parametrize("error", [ValueError("invented"), psycopg.errors.ConnectionFailure("invented")])
def test_an_organization_whose_figures_cannot_be_settled_keeps_its_last_ones(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    """The end of a pass for one organization fails alone; only a lost connection ends the pass."""
    work_world(desk, seed)
    before = read(desk)
    told: list[Any] = []
    monkeypatch.setattr(frames, "send", sending(told))

    def refused(*_args: Any, **_named: Any) -> Any:
        raise error

    monkeypatch.setattr(shown, "settle", refused)
    desk.hub.clock.advance(5)
    if isinstance(error, psycopg.OperationalError):
        with pytest.raises(type(error)):
            store(desk)
    else:
        assert store(desk) == 0
        assert f"could not settle the figures of organization {seed.org}" in caplog.text
    assert (read(desk), told) == (before, [])


def test_a_merge_of_a_hidden_workgroup_is_hidden_and_the_owners_merge_is_not(desk: Desk, seed: Seed) -> None:
    """The answer for a caller who does not read a workgroup of the full one: no word of its merge request. A merge that
    lies with the owner is shown to everybody, but not while a merge request is live: then the hub merges it, as `next`
    says. Red before: the owner's merge stood beside the next actor `merge` (Review 1 of #4386)."""
    now = seed.now
    work_world(desk, seed)
    [(hidden,)] = desk.fleet.rows(
        "SELECT t.wg_id FROM hub.core_pull_task c JOIN hub.task t ON t.id = c.task_id WHERE c.number = 5"
    )
    merge = {"org_id": seed.org, "wg_id": str(hidden), "repo": "example-org/app", "base": "develop"}
    made_by = {"actor_kind": "hub", "origin": "coordinator", "state": "queued", "created_at": now, "updated_at": now}
    for number in (6, 7):
        key = {"id": seed.id(), "number": number, "head_sha": SHA_A, "idempotency_key": f"hidden-{number}"}
        seed.insert("merge_request", {**merge, **made_by, **key})
    found = works(desk)
    assert (found[6]["kind"], found[6]["step"]) == ("hidden", None)
    assert (found[7]["kind"], found[7]["step"]) == ("hidden", None)
    whole = works(desk, desk.scene.admin, stored=False)
    assert {whole[number]["step"] for number in (6, 7)} == {"merge_queued"}

    def actors() -> dict[int, str]:
        return {item["number"]: item["next"] for item in read(desk)["pulls"] if item["number"] in (6, 7)}

    assert actors() == {6: "merge", 7: "merge"}
    desk.fleet.rows("UPDATE hub.merge_request SET state = 'cancelled', ended_at = now() WHERE number = 7 RETURNING id")
    found = works(desk)
    assert (found[7]["kind"], found[7]["step"], actors()[7]) == ("owner", "merge", "person")


def test_the_next_step_follows_the_work_and_the_merge_of_the_hub(desk: Desk, seed: Seed) -> None:
    """The field `work` while the session of a task without the mode, a test run and a review work, after all of it
    ended, and with the merge in the hub's queue."""
    world = work_world(desk, seed)
    now, led, plain, main = seed.now, world["led"], world["plain"], world["main"]
    session = desk.fleet.rows("UPDATE hub.session SET state = 'working' WHERE task_id = %s RETURNING id", plain)[0][0]
    found = works(desk)[4]
    assert (found["kind"], found["by"]) == ("running", {"kind": "session", "id": str(session)})
    # a test run the session waits for goes before its session
    operation = seed.id()
    seed.insert(
        "operation",
        {
            "id": operation,
            "org_id": seed.org,
            "wg_id": desk.scene.wg,
            "task_id": led,
            "session_id": main,
            "device_id": seed.id(),
            "actor_id": str(desk.scene.writer.id),
            "type": "test.run",
            "state": "executing",
            "created_at": now,
        },
    )
    assert works(desk)[3]["by"] == {"kind": "test_run", "id": operation}
    # a review created before the job works on the pull request it read; one created after it belongs to the job
    review = seed.id()
    profile = json.dumps({"name": "review", "operations": [], "reads": "all"})
    seed.run(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, state, created_at,"
        " agent_profile) SELECT %(id)s, task_id, org_id, wg_id, owner_id, id, 1, 'working', %(at)s, %(profile)s::jsonb"
        " FROM hub.session WHERE id = %(main)s",
        {"id": review, "at": now - timedelta(minutes=7), "profile": profile, "main": main},
    )
    read_link = {"operation_id": seed.id(), "role": "read", "source": "operation", "at": now, "session_id": review}
    row = {"id": seed.id(), "org_id": seed.org, "repo_id": world["app"], "number": 2, "task_id": led}
    seed.insert("core_pull_task", {**row, **read_link})
    found = works(desk)[2]
    assert (found["kind"], found["by"]) == ("running", {"kind": "review", "id": review})
    # nothing runs any more: the delivered job rests
    desk.fleet.rows("UPDATE hub.operation SET state = 'succeeded' WHERE id = %s RETURNING id", operation)
    desk.fleet.rows("UPDATE hub.session SET state = 'stopped' WHERE task_id = %s RETURNING id", led)
    desk.fleet.rows("UPDATE hub.session SET state = 'idle' WHERE task_id = %s RETURNING id", plain)
    found = works(desk)[3]
    assert (found["kind"], found["step"], found["by"]) == ("idle", "review_1", None)
    # the hub has the merge of a pull request in its queue, also one no task works on
    merge = {"org_id": seed.org, "wg_id": desk.scene.wg, "repo": "example-org/app", "number": 6, "base": "develop"}
    made_by = {"actor_kind": "hub", "origin": "coordinator", "idempotency_key": "next-step-1"}
    times = {"state": "queued", "created_at": now, "updated_at": now}
    seed.insert("merge_request", {"id": seed.id(), "head_sha": SHA_A, **merge, **made_by, **times})
    queued = works(desk)[6]
    assert (queued["kind"], queued["step"], queued["by"]) == ("waiting", "merge_queued", {"kind": "hub", "id": None})
    assert (queued["since"], queued["until"]) == (format_time(now), None)
    # it merges exactly the head and base it names: after a push or a new base it says nothing of the pull request any
    # more (red before: it hid the step of the new head)
    for column, value in (("head_sha", SHA_B), ("base", "staging")):
        [(kept,)] = desk.fleet.rows(f"SELECT {column} FROM hub.merge_request WHERE number = 6")
        for changed, step in ((value, "no_task"), (kept, "merge_queued")):
            desk.fleet.rows(f"UPDATE hub.merge_request SET {column} = %s WHERE number = 6 RETURNING id", changed)
            assert works(desk)[6]["step"] == step


def test_a_task_that_handed_the_pull_request_back_goes_after_the_one_that_drives_it(desk: Desk, seed: Seed) -> None:
    """Review 2 of #3368: two tasks in the mode have a link to number 6, and the responsible one handed it back. Red
    before: the row still showed its hand-back, not what holds for the task the machine drives it for (`store.SOLE`).
    Without another task the hand-back is what the row says, however many links the task has."""
    world = work_world(desk, seed)
    since = format_time(seed.now - timedelta(minutes=5))
    back = {"step": "handed_back", "repo": "example-org/app", "number": 6, "head": None, "since": since}
    other = seed.task(desk.scene.wg, str(desk.scene.writer.id), session="idle")
    seed.run(
        "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at, driver_state)"
        " VALUES (%(task)s, 'coordinator', 1, 'on', %(by)s, 'web', %(now)s, %(state)s)",
        {
            "task": other,
            "by": str(desk.scene.writer.id),
            "now": seed.now,
            "state": json.dumps({"step": "start", "others": {f"{coordinated.HANDED}1:invented": back}}),
        },
    )
    row = {"org_id": seed.org, "repo_id": world["app"], "number": 6, "role": "created", "source": "operation"}
    for task, step in ((other, "hand_back"), (other, "hand_back"), (world["led"], "not_seen")):
        seed.insert(
            "core_pull_task", {**row, "id": seed.id(), "operation_id": seed.id(), "task_id": task, "at": seed.now}
        )
        # after the link: the database works the responsible task out again with every new one
        desk.fleet.rows("UPDATE hub.core_pull SET responsible_task = %s WHERE number = 6 RETURNING id", other)
        assert works(desk)[6]["step"] == step


def test_a_delivered_job_shows_what_the_machine_counts_for_it(desk: Desk, seed: Seed) -> None:
    """The field `work` of a delivered fix job (ADR-3364, ADR-3368): the time the machine orders it again at, later with
    a check run that ended after the delivery; until then a running check run of the head, or a subagent that pushed
    nothing yet, is what it waits for. Work of another pull request never holds it (ADR-3364, decision 1)."""
    world = work_world(desk, seed)
    given, repeat = seed.now - timedelta(minutes=5), timedelta(minutes=30)
    times = {"at": format_time(given), "delivered_at": format_time(given)}
    order = {"id": seed.id(), "kind": "fix_review", **times, "session_id": world["main"], "rested": 1}
    state = {"step": "fixing", "repo": "example-org/app", "number": 3, "head": SHA_A, "since": times["at"]}
    seed.run(
        "UPDATE hub.task_mode SET driver_state = %(state)s WHERE task_id = %(task)s",
        {"state": json.dumps({**state, "order": order}), "task": world["led"]},
    )
    # the session began its turn on the job right after the delivery, and rests now
    seed.run(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)"
        " SELECT %(id)s, coalesce(max(seq), 0) + 1, 'working', %(at)s, %(received)s FROM hub.session_transition"
        " WHERE session_id = %(id)s",
        {"id": world["main"], "at": given, "received": given + timedelta(seconds=1)},
    )
    seed.run("UPDATE hub.session SET state = 'idle' WHERE id = %(id)s", {"id": world["main"]})
    resting = {"kind": "idle", "step": "fix_review", "unknown": None, "by": None, "since": times["at"]}
    assert works(desk)[3] == {**resting, "until": format_time(given + repeat), "overdue": False}
    # a check run of the head runs, then it ended: the machine counts from that end
    check = {"id": seed.id(), "org_id": seed.org, "repo_id": world["app"], "head_sha": SHA_A, "github_id": 1}
    run = {"kind": "check_run", "name": "tests", "status": "in_progress", "read_at": seed.now}
    seed.insert("core_check", {**check, **run})
    found = works(desk)[3]
    assert (found["kind"], found["step"], found["by"]) == ("waiting", "checks_pending", {"kind": "checks", "id": None})
    ended = seed.now - timedelta(minutes=1)
    seed.run("UPDATE hub.core_check SET status = 'completed', completed_at = %(at)s", {"at": ended})
    assert works(desk)[3] == {**resting, "until": format_time(ended + repeat), "overdue": False}
    # only a push tells what a subagent writes: before its first one it may be for this job
    seed.child(world["led"], desk.scene.wg, str(desk.scene.writer.id), "working")
    helper = str(desk.fleet.rows("SELECT id FROM hub.session WHERE task_id = %s AND depth = 1", world["led"])[0][0])
    by = {"kind": "session", "id": helper}
    found = works(desk)[3]
    assert (found["kind"], found["step"], found["by"]) == ("waiting", "work_running", by)
    # once it pushed number 8 it works there, and holds this job no longer
    row = {"id": seed.id(), "org_id": seed.org, "repo_id": world["app"], "number": 8, "task_id": world["led"]}
    link = {"operation_id": seed.id(), "role": "pushed", "source": "operation", "at": seed.now, "session_id": helper}
    seed.insert("core_pull_task", {**row, **link})
    rows = works(desk)
    assert rows[3] == {**resting, "until": format_time(ended + repeat), "overdue": False}
    assert (rows[8]["kind"], rows[8]["by"]) == ("running", by)


def test_a_pull_request_that_waits_for_a_person_says_so_until_a_person_ends_it(desk: Desk, seed: Seed) -> None:
    """The wait is the row of the hub (`agent_hub.personwaits`), no label, and holds a finished pull request only; after
    it the hub has its time for the merge, counted from the newest end of a check run of the head too."""
    world = work_world(desk, seed)
    person_waits.wait(desk.fleet, number=8)
    assert works(desk)[8]["step"] == "not_seen"
    ready = {"ci": "success", "merge_ready": True, **CLEAN, **R1_OK, **R2_OK}
    seed.run(f"UPDATE hub.core_pull SET {', '.join(f'{name} = %({name})s' for name in ready)} WHERE number = 8", ready)
    seed.judge(world["app"], 8)
    since, ended = seed.now - timedelta(minutes=20), seed.now - timedelta(minutes=2)
    state = {"step": "done", "repo": "example-org/app", "number": 8, "head": SHA_A, "since": format_time(since)}
    seed.run(
        "UPDATE hub.task_mode SET driver_state = %(state)s WHERE task_id = %(task)s",
        {
            "state": json.dumps({**state, "wait_reason": "merge_pending", "hub_since": format_time(since)}),
            "task": world["led"],
        },
    )
    check = {"id": seed.id(), "org_id": seed.org, "repo_id": world["app"], "head_sha": SHA_A, "github_id": 1}
    run = {"kind": "check_run", "name": "tests", "status": "completed", "completed_at": ended, "read_at": seed.now}
    seed.insert("core_check", {**check, **run})
    found = works(desk)[8]
    assert (found["kind"], found["step"], found["by"], found["until"]) == ("idle", "person_wait", None, None)
    person_waits.end(desk.fleet, number=8)
    found = works(desk)[8]
    assert (found["kind"], found["step"], found["since"]) == ("waiting", "merge_pending", format_time(since))
    assert found["until"] == format_time(ended + timedelta(hours=1))


def test_the_person_of_the_list_is_the_rule_of_the_task_list() -> None:
    """`shown.PERSON` is `agent_hub.tasks.people.PERSON_SQL` over the task `tt`."""
    assert people.PERSON_SQL.replace("t.", "tt.") == shown.PERSON


def test_the_reads_answer_exactly_what_the_database_holds(desk: Desk, seed: Seed) -> None:
    """KONZEPT E-101: a stored value changed in the database alone is answered as it is stored - every figure and total,
    the state, blockers, next actor, age class, person and currency - and selects and sorts the rows. Red before: each
    was worked out in the request. The next pass of the job puts the facts back."""
    states_world(seed)
    put(desk, ["Example-Org/App", "example-org/unread"])
    counts = f"/v1/orgs/{desk.scene.org}/pulls/open-counts"
    before = read(desk), desk.scene.reader.browser.get(counts).json()
    seed.run(
        "UPDATE hub.core_pull_shown SET state = 'ready', rank = 7, blockers = '{superseded}', next = 'hub',"
        " age_hours = 168 WHERE number = 1",
        {},
    )
    seed.run(
        "UPDATE hub.core_pull_figure SET value = value + 40 WHERE org_id = %(org)s AND wg_id IS NULL",
        {"org": seed.org},
    )
    at = desk.hub.clock() - timedelta(hours=3)
    seed.run("UPDATE hub.core_pull_counted SET uncounted = 0, counted_at = %(at)s", {"at": at})
    answer = read(desk)
    [row] = [item for item in answer["pulls"] if item["number"] == 1]
    assert (row["state"], row["blockers"], row["next"], row["age"]) == ("ready", ["superseded"], "hub", "7d")
    assert (answer["total"], answer["uncounted"], answer["counted_at"]) == (47, 0, format_time(at))
    ready = read(desk, state="ready")
    assert (numbers(ready), ready["total"]) == ([1, 6], 41)
    assert numbers(read(desk, sort="state"))[-2:] == [1, 6]
    assert numbers(read(desk, age="7d")) == [1, 3, 5]
    assert numbers(read(desk, next="hub")) == [1]
    figures = desk.scene.reader.browser.get(counts).json()
    assert (figures["total"], figures["uncounted"], figures["counted_at"]) == (48, 0, format_time(at))
    assert figures["figures"]["all"]["states"]["ready"] == 42
    assert figures["figures"]["feature"]["no_task"] == 47
    assert [entry["open"] for entry in figures["repos"]] == [48, None]
    listed = desk.scene.reader.browser.get(
        f"/v1/orgs/{desk.scene.org}/pulls/open-list", params={"repo": "example-org/app", "age": "7d"}
    ).json()
    assert ([item["number"] for item in listed["pulls"]], listed["open"]) == ([5, 3, 1], 42)
    store(desk)
    assert (read(desk), desk.scene.reader.browser.get(counts).json()) == before
    # how many repositories the setting has and whether its totals are known are stored as well. Red before: the request
    # counted the names and compared two numbers (Review 1 of #4386)
    seed.run("UPDATE hub.core_pull_counted SET size = 41", {})
    short = desk.scene.reader.browser.get(counts, params={"limit": "1"}).json()
    assert (len(short["repos"]), short["repos_total"], short["total"]) == (1, 41, 8)
    seed.run("UPDATE hub.core_pull_counted SET known = false", {})
    unknown = desk.scene.reader.browser.get(counts).json()
    assert (unknown["total"], unknown["figures"], read(desk)["total"]) == (None, None, None)


def test_the_state_before_the_first_pass_is_stored_with_the_setting(desk: Desk, seed: Seed) -> None:
    """KONZEPT E-101: the first save writes that no repository is counted yet. Red before: the request counted the names
    of the setting."""
    put(desk, ["example-org/app", "example-org/lib"], counted=False)
    kept = "SELECT size, uncounted, known, counted_at FROM hub.core_pull_counted"
    assert desk.fleet.rows(kept) == [(2, 2, False, None)]
    counts = f"/v1/orgs/{desk.scene.org}/pulls/open-counts?limit=1"
    answer = desk.scene.reader.browser.get(counts).json()
    assert (answer["repos"], answer["repos_total"]) == ([{"repo": "example-org/app", "open": None}], 2)
    seed.run("UPDATE hub.core_pull_counted SET uncounted = 1", {})
    assert (read(desk)["uncounted"], desk.scene.reader.browser.get(counts).json()["uncounted"]) == (1, 1)


def test_the_age_class_and_the_currency_change_with_the_job_and_not_with_the_request(desk: Desk, seed: Seed) -> None:
    """ADR-1516 section 13: a bound crossed and a read that grew too old are facts the next pass stores."""
    app = seed.repo("example-org/app", read_at=seed.now, reconciled_at=seed.now)
    seed.pull(app, 1, created_at=seed.now - timedelta(hours=24) + timedelta(seconds=30))
    put(desk, ["example-org/app"])
    desk.hub.clock.advance(60)
    assert (read(desk)["pulls"][0]["age"], read(desk, age="24h")["total"]) == (None, 0)
    assert store(desk) == 1
    assert (read(desk)["pulls"][0]["age"], read(desk, age="24h")["total"]) == ("24h", 1)
    desk.hub.clock.advance(shown.STALE_SECONDS)
    assert (read(desk)["total"], read(desk)["uncounted"]) == (1, 0)
    assert store(desk) == 0
    gone = read(desk)
    assert (gone["total"], gone["uncounted"], gone["pulls"]) == (None, 1, [])
    # an ended pull request leaves the list and its figures together
    seed.run("UPDATE hub.core_repo SET read_at = %(now)s", {"now": desk.hub.clock()})
    store(desk)
    assert read(desk)["total"] == 1
    seed.run("UPDATE hub.core_pull SET state = 'closed', closed_at = %(now)s", {"now": desk.hub.clock()})
    assert (read(desk)["total"], numbers(read(desk))) == (1, [1])
    store(desk)
    assert (read(desk)["total"], numbers(read(desk))) == (0, [])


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
    # a day and a week are ages the hub keeps figures of, 30 days is not
    assert [read(desk, age=value)["total"] for value in every.AGES] == [3, 2, None]
    for value in every.PAGE_AGES:
        refused = read(desk, status=400, age=value)
        assert refused == {"error": "request_invalid", "detail": {"pointers": ["/age"]}}, value


def test_a_stranger_reads_nothing(desk: Desk) -> None:
    assert desk.scene.stranger.browser.get(path(desk), extensions=NOT_CONTRACT).status_code == 404
