"""U-HUB-contexts (LISTS-TOOK-PART-MADE): beside a page of the tasks that took part in a pull request the rows in which
a session made it and the tasks that may answer for it, whatever the page; and the same page for more tags than an
address carries, with a body."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.contexts import took_part, who
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.contexts.test_pr_involvement import (  # the fixtures by name, as pytest finds them here
    TAG,
    fresh_budget,  # noqa: F401
    ops,  # noqa: F401
    sealed,
)
from tests.platform.hub.contexts.test_pr_who import NOTHING, ROUTE, at, hidden_workgroup
from tests.platform.hub.contexts.test_took_part import across, listed, name, rows_of
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.tasks.support import audit_rows


def post(ops: Ops, *places: str, **body: Any) -> dict[str, Any]:  # noqa: F811
    status, answer = error(ops.scene.reader.browser.post(ROUTE, json={"at": list(places), **body}))
    assert status == 200, answer
    return dict(answer)


def link(checkpoints: Checkpoints, ops: Ops, task: str, session: str) -> None:  # noqa: F811
    body = sealed(task, f"device:{session}", wg=ops.scene.wg)
    linked = checkpoints.client().post(
        "/v1/device/pr-links", json={"session_id": session, "epoch": 1, "tag": TAG, "sealed": body}
    )
    assert error(linked) == (200, {"replayed": False})


def made(answer: dict[str, Any]) -> list[tuple[int, str, str]]:
    return [(item["epoch"], item["row"]["task_id"], item["row"]["role"]) for item in answer["made"]]


def test_the_sessions_that_made_it_stand_beside_every_page(ops: Ops) -> None:  # noqa: F811
    (first, creator), (second, adopter), (third, pusher) = ops.session(), ops.session(), ops.session()
    rows_of(ops, second, adopter, minutes=[2], role="adopted", epoch=2)
    rows_of(ops, first, creator, minutes=[1], role="created", epoch=1)
    rows_of(ops, third, pusher, minutes=[9], role="pushed", epoch=1)
    name(ops, 1, 2)
    asked = (at(ops.scene.wg), at(ops.scene.wg, epoch=2))
    page = across(ops, *asked, limit="1", made="1")
    # the page holds the task that worked on it last, and beside it who made it, the oldest row of all epochs first
    assert (listed(page), page["total"]) == ([third], 3)
    assert made(page) == [(1, first, "created"), (2, second, "adopted")]
    assert {(item["wg_id"], item["tag"]) for item in page["made"]} == {(ops.scene.wg, TAG)}
    assert [task["task_id"] for task in page["made_tasks"]] == [first, second]
    assert set(page["made_tasks"][0]) == set(page["tasks"][0])
    # without the parameter the page is the one of before, and the parameter alone asks for a page of ten
    assert not {"made", "made_tasks"} & set(across(ops, *asked, limit="1"))
    assert len(across(ops, *asked, made="1")["tasks"]) == 3


def test_a_link_names_its_task_after_the_sessions_that_made_it(checkpoints: Checkpoints, ops: Ops) -> None:  # noqa: F811
    (linked, session), (creating, creator), (late, pusher) = ops.session(), ops.session(), ops.session()
    link(checkpoints, ops, linked, session)
    rows_of(ops, late, pusher, minutes=[30])
    page = across(ops, at(ops.scene.wg), limit="1", made="1")
    assert (listed(page), page["made"]) == ([late], [])
    assert [task["task_id"] for task in page["made_tasks"]] == [linked]
    rows_of(ops, creating, creator, minutes=[5], role="created")
    page = across(ops, at(ops.scene.wg), limit="1", made="1")
    assert [task["task_id"] for task in page["made_tasks"]] == [creating, linked]


def test_the_links_of_devices_lead_those_of_persons_the_oldest_first() -> None:
    def answer(task: str, person: str | None, created_at: str) -> dict[str, Any]:
        return {"link": {"task_id": task, "linked_by": person, "created_at": created_at}}

    answers: dict[Any, Any] = {
        1: answer("of a person", "p", "1"),
        2: answer("newer", None, "3"),
        3: answer("older", None, "2"),
        4: {"link": None},
    }
    page = took_part.Page(answers, [], None, 4, None, [(("wg", 1, "tag"), {"task_id": "made"})])  # type: ignore[list-item]
    assert who._candidates(page) == ["made", "older", "newer", "of a person"]


def test_no_more_candidates_than_the_bound(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    tasks = [ops.session() for _ in range(3)]
    for minute, (task, session) in enumerate(tasks):
        rows_of(ops, task, session, minutes=[minute], role="created")
    monkeypatch.setattr(took_part, "MADE_MAX", 2)
    page = across(ops, at(ops.scene.wg), limit="10", made="1")
    oldest = [task for task, _session in tasks[:2]]
    assert [task for _epoch, task, _role in made(page)] == oldest
    assert [task["task_id"] for task in page["made_tasks"]] == oldest


def test_a_workgroup_the_caller_does_not_read_names_nobody(ops: Ops) -> None:  # noqa: F811
    task, session = ops.session()
    rows_of(ops, task, session, minutes=[1], role="created")
    stranger = ops.scene.stranger.browser
    query = {"at": at(ops.scene.wg), "made": "1"}
    for answer in (
        stranger.get(ROUTE, params=query).json(),
        stranger.post(ROUTE, json={"at": [at(ops.scene.wg)], "made": True}).json(),
    ):
        assert answer == {
            "places": [],
            "tasks": [],
            "unread": [ops.scene.wg],
            "next_before": None,
            "total": 0,
            "first_review_at": None,
            "made": [],
            "made_tasks": [],
        }


def test_the_body_asks_for_the_page_of_the_address(ops: Ops) -> None:  # noqa: F811
    tasks = [ops.session() for _ in range(3)]
    for minute, (task, session) in enumerate(tasks):
        rows_of(ops, task, session, minutes=[minute], role="created")
    asked = (at(ops.scene.wg), at(ops.scene.wg, epoch=2))
    page = post(ops, *asked, limit=2, made=True)
    assert page == across(ops, *asked, limit="2", made="1")
    behind = post(ops, *asked, limit=2, before=page["next_before"])
    assert behind == across(ops, *asked, limit="2", before=page["next_before"])
    assert "made" not in behind
    assert post(ops, *asked) == across(ops, *asked, limit="10")


def test_a_page_without_a_task_still_says_who_made_it(checkpoints: Checkpoints, ops: Ops) -> None:  # noqa: F811
    """LISTS-TOOK-PART-SORT: a client whose ten tasks came with the newest epochs asks the others for this alone."""
    (linked, session), (creating, creator), (late, pusher) = ops.session(), ops.session(), ops.session()
    link(checkpoints, ops, linked, session)
    rows_of(ops, creating, creator, minutes=[5], role="created")
    rows_of(ops, late, pusher, minutes=[30], role="reviewed")
    whole = across(ops, at(ops.scene.wg), limit="10", made="1")
    page = across(ops, at(ops.scene.wg), limit="0", made="1")
    assert (page["tasks"], page["next_before"], page["total"]) == ([], None, 3)
    [place] = page["places"]
    assert (place["answer"]["link"]["task_id"], place["answer"]["involved"], place["answer"]["tasks"]) == (
        linked,
        [],
        [],
    )
    for part in ("made", "made_tasks", "first_review_at"):
        assert page[part] == whole[part] != []
    assert post(ops, at(ops.scene.wg), limit=0, made=True) == page


def test_the_body_takes_the_order_of_the_address(ops: Ops) -> None:  # noqa: F811
    for minute in range(3):
        task, session = ops.session()
        rows_of(ops, task, session, minutes=[minute])
    page = post(ops, at(ops.scene.wg), limit=2, sort="oldest")
    assert page == across(ops, at(ops.scene.wg), limit="2", sort="oldest")
    assert listed(page) != listed(post(ops, at(ops.scene.wg), limit=2, sort="newest"))


def test_the_body_names_a_thousand_tags_and_no_more(ops: Ops) -> None:  # noqa: F811
    task, session = ops.session()
    rows_of(ops, task, session, minutes=[1], epoch=1000)
    places = [at(ops.scene.wg, epoch=epoch) for epoch in range(1, who.PLACES_POSTED + 1)]
    page = post(ops, *places)
    assert (listed(page), page["total"]) == ([task], 1)
    browser = ops.scene.reader.browser
    refused = {"pointers": ["/at"]}
    bodies: list[dict[str, list[str]]] = [
        {"at": [*places, at(ops.scene.wg, epoch=1001)]},
        {"at": []},
        {},
        {"at": ["x"]},
    ]
    for body in bodies:
        answer = browser.post(ROUTE, json=body, extensions=NOT_CONTRACT)
        assert (answer.status_code, answer.json()["detail"]) == (400, refused)
    # the address keeps its own bound
    params = [("at", place) for place in places[: who.PLACES_MAX + 1]]
    answer = browser.get(ROUTE, params=params, extensions=NOT_CONTRACT)
    assert (answer.status_code, answer.json()["detail"]) == (400, refused)


@pytest.mark.parametrize(
    ("body", "pointer"),
    [
        ({"limit": 0}, "/limit"),
        ({"limit": -1, "made": True}, "/limit"),
        ({"limit": 21}, "/limit"),
        ({"before": "x"}, "/before"),
        ({"made": "1"}, "/made"),
        ({"sort": "title"}, "/sort"),
    ],
)
def test_a_malformed_body_is_refused(ops: Ops, body: dict[str, Any], pointer: str) -> None:  # noqa: F811
    answer = ops.scene.reader.browser.post(ROUTE, json={"at": [at(ops.scene.wg)], **body}, extensions=NOT_CONTRACT)
    assert (answer.status_code, answer.json()["detail"]) == (400, {"pointers": [pointer]})


def test_a_malformed_made_or_sort_is_refused(ops: Ops) -> None:  # noqa: F811
    for parameter, value in (("made", "0"), ("sort", "title"), ("sort", "")):
        params = {"at": at(ops.scene.wg), parameter: value}
        answer = ops.scene.reader.browser.get(ROUTE, params=params, extensions=NOT_CONTRACT)
        assert (answer.status_code, answer.json()["detail"]) == (400, {"pointers": [f"/{parameter}"]})


def test_a_read_with_a_body_is_audited_like_every_post(ops: Ops) -> None:  # noqa: F811
    before = len(audit_rows(ops.desk, "request.write"))
    page = post(ops, at(ops.scene.wg, NOTHING), at(hidden_workgroup(ops)))
    assert (page["tasks"], len(page["unread"])) == ([], 1)
    assert len(audit_rows(ops.desk, "request.write")) == before + 1
