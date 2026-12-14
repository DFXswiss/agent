"""U-HUB-boards (ADR-906 section 3, invariants 1, 2 and 5; work package WM-05): the rank of a task and its moves.

Every task has a rank from its insert on, in the order of creation; a person moves a task before or after another one
with `rank` of the fields route (one task, alone or with its status - the drop on a board) or `POST /v1/tasks/rank`
(several tasks of one organization in the order named). Each stored change is audited; a repetition changes nothing;
the rights of the moved tasks and of the anchor are checked, and an anchor the caller cannot read is answered like an
unknown one. A gap too narrow for a midpoint is widened by a spread of the neighbours, each audited."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.boards import rank, ranks
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor
from tests.platform.hub.boards.support import (
    audited,
    capture,
    fields,
    move,
    order,
    rank_many,
    rank_of,
    refusal,
    second_wg,
    topic,
)
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk

INVALID = (400, "request_invalid", {"pointers": ["/rank"]})


def _tasks(desk: Desk, count: int, wg: str | None = None) -> list[str]:
    return [capture(desk, wg=wg) for _ in range(count)]


def test_a_new_task_is_ranked_after_the_last_of_its_organization(desk: Desk) -> None:
    first, second, third = _tasks(desk, 3)
    assert order(desk, [third, first, second]) == [first, second, third]
    assert all(rank.valid(rank_of(desk, task)) for task in (first, second, third))
    # the task row answers the rank while the hub serves work management
    row = desk.scene.reader.browser.get(f"/v1/tasks/{first}").json()["task"]
    assert row["rank"] == rank_of(desk, first)


def test_a_move_before_and_after_another_task(desk: Desk, published: Any) -> None:
    first, second, third = _tasks(desk, 3)
    response = move(desk, third, before=first)
    assert response.status_code == 200, response.text
    assert response.json()["task"]["rank"] == rank_of(desk, third)
    assert order(desk, [first, second, third]) == [third, first, second]
    assert move(desk, third, after=second).status_code == 200
    assert order(desk, [first, second, third]) == [first, second, third]
    assert move(desk, first, after=third).status_code == 200
    assert order(desk, [first, second, third]) == [second, third, first]
    rows = [entry for entry in audited(desk, "task.fields") if "rank" in entry[3]]
    assert [entry[2] for entry in rows] == [third, third, first]
    assert rows[-1][3] == {"rank": rank_of(desk, first)}
    # every move sent the task's frame with its new rank
    sent = [entry.data for entry in published.items() if entry.frame == "task"]
    assert any(data.get("task_id") == first and data.get("rank") == rank_of(desk, first) for data in sent)


def test_a_repeated_move_changes_nothing(desk: Desk) -> None:
    first, second, third = _tasks(desk, 3)
    before = rank_of(desk, second)
    assert move(desk, second, after=first).status_code == 200
    assert rank_of(desk, second) == before
    # a task in its place off the midpoint of its gap keeps its rank too
    off = rank.between(rank_of(desk, first), rank.between(rank_of(desk, first), rank_of(desk, third)))
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", off, second)
    assert move(desk, second, after=first).status_code == 200
    assert move(desk, second, before=third).status_code == 200
    assert rank_of(desk, second) == off
    assert [entry for entry in audited(desk, "task.fields") if "rank" in entry[3]] == []


def test_a_spread_takes_no_plan_that_keeps_one_moved_task_s_rank(monkeypatch: pytest.MonkeyPatch) -> None:
    """Of two moved tasks, a spread that would give the second its current rank is not taken: the next width is."""
    window = [(UUID(new_id()), text) for text in ("r1", "", "", "r2")]
    answers = {4: ["a", "x", "c2", "b"], 5: ["a", "x", "y", "b", "z"]}
    monkeypatch.setattr(ranks, "fill", lambda low, high, count: answers[count])
    found = ranks._spread_window(window, "", "z", start=1, current=["c1", "c2"])
    assert found is not None
    assert found.ranks == ["x", "y"]


def test_a_drop_sets_the_status_and_the_rank_in_one_request(desk: Desk) -> None:
    first, second = _tasks(desk, 2)
    response = move(desk, second, before=first, status="inProgress")
    assert response.status_code == 200, response.text
    assert order(desk, [first, second]) == [second, first]
    (row,) = [entry[3] for entry in audited(desk, "task.fields") if entry[2] == second]
    assert row == {"rank": rank_of(desk, second), "status": "inProgress"}


@pytest.mark.parametrize(
    "place",
    [
        {},
        {"before_task_id": None},
        {"after_task_id": "nope"},
        {"beside_task_id": "0193002d-0000-7000-8000-000000000042"},
        {
            "before_task_id": "0193002d-0000-7000-8000-000000000042",
            "after_task_id": "0193002d-0000-7000-8000-000000000042",
        },
        "after",
        None,
    ],
)
def test_a_place_out_of_form_is_refused(desk: Desk, place: Any) -> None:
    (task,) = _tasks(desk, 1)
    assert refusal(fields(desk, task, {"rank": place}, extensions={"contract": False})) == INVALID


def test_an_anchor_the_caller_cannot_read_is_answered_like_an_unknown_one(desk: Desk) -> None:
    (task,) = _tasks(desk, 1)
    hidden_wg = second_wg(desk)
    hidden = capture(desk, actor=desk.scene.admin, wg=hidden_wg)
    before = rank_of(desk, task)
    assert refusal(move(desk, task, before=hidden)) == INVALID
    assert refusal(move(desk, task, before=new_id())) == INVALID
    assert refusal(move(desk, task, before=task)) == INVALID
    assert rank_of(desk, task) == before


def test_a_task_the_caller_may_not_write_is_not_moved(desk: Desk) -> None:
    first, second = _tasks(desk, 2)
    response = move(desk, second, before=first, actor=desk.scene.reader)
    assert response.status_code == 403
    assert order(desk, [first, second]) == [first, second]


def test_many_tasks_are_moved_in_the_order_named(desk: Desk) -> None:
    tasks = _tasks(desk, 5)
    response = rank_many(desk, [tasks[4], tasks[3]], before=tasks[0])
    assert response.status_code == 200, response.text
    assert [entry["task_id"] for entry in response.json()["ranks"]] == [tasks[4], tasks[3]]
    assert order(desk, tasks) == [tasks[4], tasks[3], tasks[0], tasks[1], tasks[2]]
    response = rank_many(desk, [tasks[0], tasks[1]], after=tasks[2])
    assert order(desk, tasks) == [tasks[4], tasks[3], tasks[2], tasks[0], tasks[1]]
    rows = audited(desk, "task.rank")
    assert [(entry[2], entry[3]["cause"]) for entry in rows] == [
        (tasks[4], "moved"),
        (tasks[3], "moved"),
        (tasks[0], "moved"),
        (tasks[1], "moved"),
    ]
    assert all(entry[3]["rank"] != entry[3]["from_rank"] for entry in rows)
    # a repetition changes nothing and audits nothing
    again = rank_many(desk, [tasks[0], tasks[1]], after=tasks[2])
    assert again.status_code == 200
    assert len(audited(desk, "task.rank")) == 4


def test_a_moved_task_that_keeps_its_rank_is_not_audited(desk: Desk) -> None:
    anchor, nxt, kept, mover = _tasks(desk, 4)
    # `kept` already stands where the plan of the move puts the second task named: inside the gap after the anchor
    low = rank_of(desk, anchor)
    top = rank.limit(low, rank_of(desk, nxt))
    # a person's move: each midpoint followed by three digits of its task's own ID
    planned = ranks.with_salt(rank.spread(low, top, 2), low, top, [UUID(mover), UUID(kept)])
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", planned[1], kept)
    response = rank_many(desk, [mover, kept], after=anchor)
    assert response.status_code == 200, response.text
    assert [entry["rank"] for entry in response.json()["ranks"]] == planned
    assert order(desk, [anchor, nxt, kept, mover]) == [anchor, mover, kept, nxt]
    rows = audited(desk, "task.rank")
    assert [(entry[2], entry[3]["rank"]) for entry in rows] == [(mover, planned[0])]


def test_the_route_of_many_checks_every_task_and_the_anchor(desk: Desk) -> None:
    first, second, third = _tasks(desk, 3)
    hidden_wg = second_wg(desk)
    hidden = capture(desk, actor=desk.scene.admin, wg=hidden_wg)
    before = [rank_of(desk, task) for task in (first, second, third)]
    assert refusal(rank_many(desk, [first, first], before=third, checked=False))[:2] == (400, "request_invalid")
    assert refusal(rank_many(desk, [first], before=first))[:2] == (400, "request_invalid")
    assert rank_many(desk, [first], before=hidden).status_code == 404
    assert rank_many(desk, [first], before=new_id()).status_code == 404
    assert rank_many(desk, [hidden], before=first).status_code == 404
    assert rank_many(desk, [new_id()], before=first).status_code == 404
    assert rank_many(desk, [first], before=third, actor=desk.scene.reader).status_code == 403
    assert rank_many(desk, [first], checked=False).status_code == 400
    assert rank_many(desk, [first], before=third, after=second, checked=False).status_code == 400
    assert rank_many(desk, ["nope"], before=third, checked=False).status_code == 400
    assert rank_many(desk, [first], before="nope", checked=False).status_code == 400
    assert rank_many(desk, [first], after="nope", checked=False).status_code == 400
    assert rank_many(desk, [], before=first, checked=False).status_code == 400
    assert (
        rank_many(desk, [new_id() for _ in range(ranks.MOVE_MAX + 1)], before=first, checked=False).status_code == 400
    )
    assert [rank_of(desk, task) for task in (first, second, third)] == before


def test_tasks_of_two_organizations_are_not_moved_together(desk: Desk) -> None:
    (task,) = _tasks(desk, 1)
    other_org_task = new_id()
    desk.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " SELECT %s, gen_random_uuid(), wg_id, owner_id, state, created_at, state_at, last_activity_at"
        " FROM hub.task WHERE id = %s",
        other_org_task,
        task,
    )
    (anchor,) = _tasks(desk, 1)
    answer = rank_many(desk, [task, other_org_task], before=anchor)
    assert refusal(answer) == (400, "request_invalid", {"pointers": ["/task_ids"]})
    # a task of another organization is no anchor, even in a workgroup the caller reads
    before = rank_of(desk, task)
    assert rank_many(desk, [task], after=other_org_task).status_code == 404
    assert refusal(move(desk, task, after=other_org_task)) == INVALID
    assert rank_of(desk, task) == before


def test_a_gap_too_narrow_is_widened_by_a_spread_of_the_neighbours(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    first, second = _tasks(desk, 2)
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", "1" + "0" * (rank.MAX - 2) + "1", first)
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", "1" + "0" * (rank.MAX - 2) + "2", second)
    (mover,) = _tasks(desk, 1)
    monkeypatch.setattr(ranks, "SPREAD_START", 1)
    response = move(desk, mover, after=first)
    assert response.status_code == 200, response.text
    assert order(desk, [first, second, mover]) == [first, mover, second]
    assert all(len(rank_of(desk, task)) <= rank.MAX for task in (first, second, mover))
    spread = audited(desk, "task.rank")
    assert {entry[3]["cause"] for entry in spread} == {"spread"}
    assert {entry[2] for entry in spread} <= {first, second}
    assert spread


def _deep(desk: Desk, count: int) -> list[str]:
    """`count` tasks whose ranks are the longest ones and next to each other: no midpoint fits between two of them."""
    tasks = _tasks(desk, count)
    for index, task in enumerate(tasks):
        desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", "1" * (rank.MAX - 1) + rank.DIGITS[index + 1], task)
    return tasks


def test_a_spread_widens_until_its_ranks_fit(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    deep = _deep(desk, 6)
    (mover,) = _tasks(desk, 1)
    monkeypatch.setattr(ranks, "SPREAD_START", 1)
    assert move(desk, mover, after=deep[2]).status_code == 200
    assert order(desk, [*deep, mover]) == [*deep[:3], mover, *deep[3:]]
    assert all(len(rank_of(desk, task)) <= rank.MAX for task in (*deep, mover))
    assert {entry[2] for entry in audited(desk, "task.rank")} <= set(deep)


def test_a_spread_before_the_first_task(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    mover, first, second = _tasks(desk, 3)
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", "0" * (rank.MAX - 1) + "1", first)
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", "0" * (rank.MAX - 1) + "2", second)
    monkeypatch.setattr(ranks, "SPREAD_START", 1)
    assert move(desk, mover, before=first).status_code == 200
    assert order(desk, [mover, first, second]) == [mover, first, second]
    assert all(len(rank_of(desk, task)) <= rank.MAX for task in (mover, first, second))


def test_a_gap_without_room_is_refused_and_nothing_moves(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    first, second, mover = _tasks(desk, 3)
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", "1" + "0" * (rank.MAX - 2) + "1", first)
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", "1" + "0" * (rank.MAX - 2) + "2", second)
    monkeypatch.setattr(ranks, "SPREAD_MAX", 0)
    before = [rank_of(desk, task) for task in (first, second, mover)]
    assert refusal(move(desk, mover, after=first)) == (409, "conflict", {"reason": "rank"})
    assert refusal(rank_many(desk, [mover], after=first)) == (409, "conflict", {"reason": "rank"})
    assert [rank_of(desk, task) for task in (first, second, mover)] == before


def test_a_spread_never_plans_the_current_rank_of_a_moved_task(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    first, second, mover = _tasks(desk, 3)
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", "1" + "0" * (rank.MAX - 2) + "1", first)
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", "1" + "0" * (rank.MAX - 2) + "2", second)
    monkeypatch.setattr(ranks, "SPREAD_START", 1)
    monkeypatch.setattr(ranks, "SPREAD_MAX", 1)
    own = rank_of(desk, mover)
    real = ranks.fill
    monkeypatch.setattr(ranks, "fill", lambda low, high, count: [own] * count if count > 1 else real(low, high, count))
    # every spread would give the moved task its current rank: no plan, the move is refused and nothing moves
    assert refusal(move(desk, mover, after=first)) == (409, "conflict", {"reason": "rank"})
    assert rank_of(desk, mover) == own
    assert second


def test_store_neighbours_without_neighbours_writes_nothing(desk: Desk) -> None:
    with desk.hub.pool.connection() as connection, connection.transaction():
        ranks.store_neighbours(
            connection, ranks.Plan(["1"]), actor=Actor("user"), now=desk.hub.clock(), effects=Effects()
        )
    assert audited(desk, "task.rank") == []


def test_the_task_list_in_the_order_of_the_rank(desk: Desk) -> None:
    tasks = _tasks(desk, 3)
    assert move(desk, tasks[2], before=tasks[0]).status_code == 200
    browser = desk.scene.reader.browser
    page = browser.get(f"/v1/workgroups/{desk.wg}/tasks", params={"order": "rank", "limit": 2}).json()
    assert [row["task_id"] for row in page["tasks"]] == [tasks[2], tasks[0]]
    rest = browser.get(
        f"/v1/workgroups/{desk.wg}/tasks", params={"order": "rank", "limit": 2, "before": page["next_before"]}
    ).json()
    assert [row["task_id"] for row in rest["tasks"]] == [tasks[1]]
    assert rest["next_before"] is None
    for cursor in ("nope", "x" * 500, "eyJyYW5rIjoiMCJ9", "eyJyYW5rIjoxfQ", "W10"):
        answer = browser.get(
            f"/v1/workgroups/{desk.wg}/tasks",
            params={"order": "rank", "before": cursor},
            extensions={"contract": False},
        )
        assert refusal(answer) == (400, "request_invalid", {"pointers": ["/before"]})


def test_a_topic_move_keeps_the_rank(desk: Desk) -> None:
    (task,) = _tasks(desk, 1)
    before = rank_of(desk, task)
    assert fields(desk, task, {"topic_id": topic(desk)}).status_code == 200
    assert rank_of(desk, task) == before
