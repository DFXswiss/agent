"""U-HUB-contexts (LISTS-TOOK-PART): one page of the tasks that took part in a pull request - the newest first, a task
under several key epochs once, the total whatever the page, the bounds of its rows and sessions, and the answer without
the parameters as before."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.contexts import took_part
from agent_hub.crypto.encoding import format_time
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.contexts.test_pr_involvement import (  # the fixtures by name, as pytest finds them here
    EMPTY,
    TAG,
    done,
    fresh_budget,  # noqa: F401
    ops,  # noqa: F401
    path,
    sealed,
)
from tests.platform.hub.contexts.test_pr_who import BODY, ROUTE, at
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id


def rows_of(
    ops: Ops,  # noqa: F811
    task: str,
    session: str,
    *,
    minutes: list[int],
    role: str = "pushed",
    epoch: int = 1,
) -> None:
    """Involvement rows of a task as the device's registration stores them, `minutes` after the hub's present."""
    now = ops.hub.clock()
    for minute in minutes:
        ops.desk.execute(
            "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            new_id(),
            ops.scene.wg,
            epoch,
            TAG,
            task,
            session,
            role,
            BODY,
            now + timedelta(minutes=minute),
            now,
        )


def get(ops: Ops, **query: str) -> dict[str, Any]:  # noqa: F811
    status, answer = error(ops.scene.reader.browser.get(path(ops), params=query))
    assert status == 200, answer
    return dict(answer)


def across(ops: Ops, *places: str, **query: str) -> dict[str, Any]:  # noqa: F811
    params = [("at", place) for place in places] + list(query.items())
    status, answer = error(ops.scene.reader.browser.get(ROUTE, params=params))
    assert status == 200, answer
    return dict(answer)


def listed(answer: dict[str, Any]) -> list[str]:
    return [item["task_id"] for item in answer["tasks"]]


def test_the_pages_hold_every_task_once_the_newest_first(ops: Ops) -> None:  # noqa: F811
    tasks = [ops.session() for _ in range(5)]
    for index, (task, session) in enumerate(tasks):
        # the first rows lie the other way round: only the last time a task took part decides its place
        rows_of(ops, task, session, minutes=[10 - index, 20 + index])
    newest_first = [task for task, _session in reversed(tasks)]
    seen: list[str] = []
    before: dict[str, str] = {}
    for size in (2, 2, 1):
        page = get(ops, limit="2", **before)
        assert (page["total"], len(page["tasks"])) == (5, size)
        assert {row["task_id"] for row in page["involved"]} == set(listed(page))
        assert [row["at"] for row in page["involved"]] == sorted(row["at"] for row in page["involved"])
        seen += listed(page)
        before = {"before": page["next_before"]} if page["next_before"] else {}
    assert (seen, before) == (newest_first, {})
    assert listed(get(ops, limit="20")) == newest_first
    assert len(get(ops, before=get(ops, limit="1")["next_before"])["tasks"]) == 4


def test_the_other_order_is_that_of_the_whole_list_the_other_way_round(ops: Ops) -> None:  # noqa: F811
    """LISTS-TOOK-PART-SORT: the pages of `sort=oldest` together are those of the order without it, turned round."""
    tasks = [ops.session() for _ in range(5)]
    for index, (task, session) in enumerate(tasks):
        # two of them took part last at the same time: the ID decides there in both orders
        rows_of(ops, task, session, minutes=[max(index, 1)], epoch=1 + index % 2)
    asked = (at(ops.scene.wg), at(ops.scene.wg, epoch=2))
    newest = listed(across(ops, *asked, limit="20"))
    assert listed(across(ops, *asked, limit="20", sort="newest")) == newest
    seen: list[str] = []
    before: dict[str, str] = {}
    for size in (2, 2, 1):
        page = across(ops, *asked, limit="2", sort="oldest", **before)
        assert (page["total"], len(page["tasks"])) == (5, size)
        seen += listed(page)
        before = {"before": page["next_before"]} if page["next_before"] else {}
    assert (seen, before) == (newest[::-1], {})
    # the parameter alone asks for a page of ten
    alone = across(ops, *asked, sort="oldest")
    assert (listed(alone), alone["total"]) == (seen, 5)
    # one that takes part again between two pages stands at the end now, and none of the others is missed
    page = across(ops, *asked, limit="2", sort="oldest")
    again, session = next(item for item in tasks if item[0] == seen[0])
    rows_of(ops, again, session, minutes=[30])
    rest = across(ops, *asked, limit="20", sort="oldest", before=page["next_before"])
    assert listed(rest) == [*seen[2:], again]


def test_without_the_parameters_the_answer_is_the_one_of_before(ops: Ops) -> None:  # noqa: F811
    task, session = ops.session()
    rows_of(ops, task, session, minutes=[1])
    assert set(get(ops)) == set(EMPTY)
    assert set(across(ops, at(ops.scene.wg))) == {"places", "tasks", "unread"}


def test_a_pull_request_nothing_names_has_an_empty_page(ops: Ops) -> None:  # noqa: F811
    assert get(ops, limit="10") == {**EMPTY, "next_before": None, "total": 0, "first_review_at": None}
    assert across(ops, at(ops.scene.wg), limit="10") == {
        "places": [],
        "tasks": [],
        "unread": [],
        "next_before": None,
        "total": 0,
        "first_review_at": None,
    }


def test_a_task_under_several_epochs_is_one_entry(ops: Ops) -> None:  # noqa: F811
    (first, session), (second, other) = ops.session(), ops.session()
    rows_of(ops, first, session, minutes=[1], epoch=1)
    rows_of(ops, first, session, minutes=[9], epoch=2)
    rows_of(ops, second, other, minutes=[5], epoch=1)
    wg = ops.scene.wg
    page = across(ops, at(wg), at(wg, epoch=2), at(wg, epoch=3), limit="1")
    assert (listed(page), page["total"]) == ([first], 2)
    # both places name the task of the page, and each only its own rows
    assert [(place["epoch"], len(place["answer"]["involved"])) for place in page["places"]] == [(1, 1), (2, 1)]
    assert all("total" not in place["answer"] for place in page["places"])
    page = across(ops, at(wg), at(wg, epoch=2), limit="1", before=page["next_before"])
    assert (listed(page), page["total"], page["next_before"]) == ([second], 2, None)


def test_the_task_of_a_link_is_listed_without_a_row(checkpoints: Checkpoints, ops: Ops) -> None:  # noqa: F811
    task, session = ops.session()
    body = sealed(task, f"device:{session}", wg=ops.scene.wg)
    linked = checkpoints.client().post(
        "/v1/device/pr-links", json={"session_id": session, "epoch": 1, "tag": TAG, "sealed": body}
    )
    assert error(linked) == (200, {"replayed": False})
    page = get(ops, limit="10")
    assert (listed(page), page["total"], page["involved"]) == ([task], 1, [])
    other, pusher = ops.session()
    rows_of(ops, other, pusher, minutes=[5])
    page = get(ops, limit="1")
    # the link stands on every page, its task only on the page of its time
    assert (listed(page), page["total"], page["link"]["task_id"]) == ([other], 2, task)


def test_reads_give_way_to_what_changed_the_pull_request(ops: Ops) -> None:  # noqa: F811
    task, session = ops.session()
    rows_of(ops, task, session, minutes=[1, 2], role="pushed")
    rows_of(ops, task, session, minutes=list(range(3, 3 + took_part.ROWS_MAX)), role="read")
    page = get(ops, limit="10")
    roles = [row["role"] for row in page["involved"]]
    assert (len(roles), roles.count("pushed"), page["truncated"]) == (took_part.ROWS_MAX, 2, True)
    assert roles[:2] == ["pushed", "pushed"]


def reviews(answer: dict[str, Any]) -> list[tuple[str, int | None]]:
    """The session and the number of each listed review, in the order of the rows."""
    return [(row["session_id"], row.get("review")) for row in answer["involved"] if row["role"] == "reviewed"]


def test_every_page_says_the_number_of_a_review_and_the_time_of_the_first(
    ops: Ops,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (task, first), (other, foreign) = ops.session(), ops.session()
    second, third = new_id(), new_id()
    # the first review stands under an older epoch, and so many rows follow that the page of its task leaves it out
    rows_of(ops, task, first, minutes=[1], role="reviewed", epoch=1)
    rows_of(ops, task, second, minutes=[3, 4], role="reviewed", epoch=2)
    rows_of(ops, task, third, minutes=list(range(5, 5 + took_part.ROWS_MAX)), role="reviewed", epoch=2)
    rows_of(ops, task, first, minutes=[40], role="reviewed", epoch=2)
    rows_of(ops, other, foreign, minutes=[50], role="reviewed", epoch=2)
    wg = ops.scene.wg
    asked = (at(wg), at(wg, epoch=2))
    started = format_time(ops.hub.clock() + timedelta(minutes=1))
    page = across(ops, *asked, limit="1")
    [place] = page["places"]
    # every task numbers its own reviews, and the time of the first one stands on every page
    assert (listed(page), reviews(place["answer"]), page["first_review_at"]) == ([other], [(foreign, 1)], started)
    assert "first_review_at" not in place["answer"]
    page = across(ops, *asked, limit="1", before=page["next_before"])
    shown = [item for place in page["places"] for item in reviews(place["answer"])]
    assert (listed(page), page["first_review_at"]) == ([task], started)
    assert set(shown) == {(third, 3), (first, 1)}
    # behind the reviews the hub reads there is no number, and never a wrong one: the review read beyond the bound,
    # which says that there are more, is behind it too (the third session is the third review under its epoch), and so
    # is a review of an epoch whose reviews are all read, when it is newer than the last one read of the other
    rows_of(ops, other, foreign, minutes=[51], role="reviewed", epoch=3)
    places = (*asked, at(wg, epoch=3))
    for bound, number in ((2, None), (3, 3)):
        monkeypatch.setattr(took_part, "REVIEWS_READ", bound)
        page = across(ops, *places, limit="20")
        shown = [item for place in page["places"] for item in reviews(place["answer"])]
        assert (set(shown), page["first_review_at"]) == ({(third, number), (first, 1), (foreign, None)}, started)


def test_the_sessions_of_a_task_are_bounded_and_hold_the_acting_one(ops: Ops) -> None:  # noqa: F811
    task, main = ops.session()
    scene, late = ops.scene, ""
    for minute in range(1, took_part.SESSIONS_MAX + 5):
        late = new_id()
        ops.desk.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
            " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 'stopped', %s)",
            late,
            task,
            scene.org,
            scene.wg,
            scene.writer.id,
            ops.device.id,
            main,
            ops.hub.clock() + timedelta(minutes=minute),
        )
    rows_of(ops, task, late, minutes=[60])
    [found] = get(ops, limit="10")["tasks"]
    sessions = [item["session_id"] for item in found["sessions"]]
    assert (len(sessions), sessions[0], sessions[-1]) == (took_part.SESSIONS_MAX + 1, main, late)
    assert found["sessions_truncated"] is True


def test_more_tasks_than_the_hub_counts_give_no_number(
    ops: Ops,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(took_part, "PARTS_MAX", 3)
    for minute in range(3):
        task, session = ops.session()
        rows_of(ops, task, session, minutes=[minute])
    assert get(ops, limit="2")["total"] == 3
    task, session = ops.session()
    rows_of(ops, task, session, minutes=[9])
    page = get(ops, limit="2")
    assert (page["total"], len(page["tasks"])) == (None, 2)


@pytest.mark.parametrize(
    ("query", "pointer"),
    [({"limit": "0"}, "/limit"), ({"limit": "21"}, "/limit"), ({"limit": "x"}, "/limit"), ({"before": "x"}, "/before")],
)
def test_a_malformed_page_is_refused(ops: Ops, query: dict[str, str], pointer: str) -> None:  # noqa: F811
    browser = ops.scene.reader.browser
    for answer in (
        browser.get(path(ops), params=query, extensions=NOT_CONTRACT),
        browser.get(ROUTE, params={"at": at(ops.scene.wg), **query}, extensions=NOT_CONTRACT),
    ):
        assert (answer.status_code, answer.json()["detail"]) == (400, {"pointers": [pointer]})


def test_a_page_names_no_workgroup_the_caller_does_not_read(ops: Ops) -> None:  # noqa: F811
    task, session = ops.session()
    assert UUID(done(ops, session, "github.push"))
    rows_of(ops, task, session, minutes=[1])
    stranger = ops.scene.stranger.browser
    answer = stranger.get(ROUTE, params={"at": at(ops.scene.wg), "limit": "10"}).json()
    nothing: dict[str, Any] = {"places": [], "tasks": [], "next_before": None, "total": 0, "first_review_at": None}
    assert answer == {**nothing, "unread": [ops.scene.wg]}
    assert stranger.get(path(ops), params={"limit": "10"}).status_code == 404
