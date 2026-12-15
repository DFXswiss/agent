"""U-HUB-boards (ADR-906 section 3, invariants 1, 2 and 5; work package WM-05): the rank of a task and its moves.

Every task has a rank from its insert on, in the order of creation; a person moves a task before or after another one
with `rank` of the fields route (one task, alone or with its status - the drop on a board) or `POST /v1/tasks/rank`
(several tasks of one organization in the order named). Each stored change is audited; a repetition changes nothing;
the rights of the moved tasks and of the anchor are checked, and an anchor the caller cannot read is answered like an
unknown one. A gap too narrow for a midpoint is widened by a spread of the neighbours, each audited."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest

from agent_hub.boards import rank, ranks
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical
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
    # the rank is hub-internal: the task row never answers it (the contract of the row has no such field either)
    row = desk.scene.reader.browser.get(f"/v1/tasks/{first}").json()["task"]
    assert "rank" not in row


def test_a_move_before_and_after_another_task(desk: Desk, published: Any) -> None:
    first, second, third = _tasks(desk, 3)
    response = move(desk, third, before=first)
    assert response.status_code == 200, response.text
    assert "rank" not in response.json()["task"]
    assert order(desk, [first, second, third]) == [third, first, second]
    assert move(desk, third, after=second).status_code == 200
    assert order(desk, [first, second, third]) == [first, second, third]
    assert move(desk, first, after=third).status_code == 200
    assert order(desk, [first, second, third]) == [second, third, first]
    rows = [entry for entry in audited(desk, "task.fields") if "rank" in entry[3]]
    assert [entry[2] for entry in rows] == [third, third, first]
    # each row names the move and its anchor (of the task's own workgroup), never a rank
    assert [entry[3] for entry in rows] == [
        {"rank": "moved", "before_task_id": first},
        {"rank": "moved", "after_task_id": second},
        {"rank": "moved", "after_task_id": third},
    ]
    # every move sent the task's frame, without a rank
    sent = [entry.data for entry in published.items() if entry.frame == "task"]
    assert any(data.get("task_id") == first for data in sent)
    assert all("rank" not in data for data in sent)


def test_the_anchor_of_another_workgroup_is_named_in_no_audit_row(desk: Desk) -> None:
    """A reader of the moved task's workgroup may not read the anchor's: the rows of the move name no anchor then."""
    other_wg = second_wg(desk, desk.scene.writer)
    anchor = capture(desk, wg=other_wg)
    first, second = _tasks(desk, 2)
    assert move(desk, first, before=anchor).status_code == 200
    assert rank_many(desk, [second], before=anchor).status_code == 200
    assert order(desk, [anchor, first, second]) == [first, second, anchor]
    assert [entry[3] for entry in audited(desk, "task.fields") if entry[2] == first] == [{"rank": "moved"}]
    assert [entry[3] for entry in _moved(desk)] == [{"cause": "moved"}]
    # each of the two move requests wrote its one spread row, last: no spread here, so none shifted
    assert _spreads(desk) == [(first, 0), (second, 0)]


def _moved(desk: Desk) -> list[tuple[str, str, str, dict[str, Any]]]:
    """The rows `task.rank` of moved tasks (`cause` `moved`), oldest first."""
    return [entry for entry in audited(desk, "task.rank") if entry[3]["cause"] == "moved"]


def _spreads(desk: Desk) -> list[tuple[str, int]]:
    """`(task, shifted)` of each move request's one spread row, oldest first."""
    return [(entry[2], entry[3]["shifted"]) for entry in audited(desk, "task.rank") if entry[3]["cause"] == "spread"]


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


def test_a_shift_stops_at_the_first_task_with_room_after_it() -> None:
    """A run walked up stops at the first task whose shifted rank stays strictly below the next one (or the band's
    end); walked down, strictly above; none within `SPREAD_MAX` is None."""
    one, two, three = (UUID(new_id()) for _ in range(3))
    step = rank.SHIFT
    at = [rank.text(rank.value("5") + offset) for offset in (0, 1, step + 2, 2 * step + 2)]
    up = ranks._shifted([(one, at[0]), (two, at[1]), (three, at[3])], "6", step)
    assert up == [(one, at[0], rank.text(rank.value(at[0]) + step)), (two, at[1], rank.text(rank.value(at[1]) + step))]
    # a shifted rank equal to the next one is no room: the run goes on to the band's end
    exact = ranks._shifted([(one, at[0]), (two, at[2])], "6", step + 2)
    assert exact is not None
    assert [task for task, _old, _new in exact] == [one, two]
    assert ranks._shifted([(one, at[3])], rank.text(rank.value(at[3]) + step), step) is None
    down = ranks._shifted([(three, at[3]), (two, at[1]), (one, at[0])], "", -step)
    assert down == [(three, at[3], rank.text(rank.value(at[3]) - step))]
    # down to the band's lower end itself is no room either
    assert ranks._shifted([(one, at[0])], "", -rank.value(at[0])) is None
    assert ranks._shifted([], "6", step) is None


def test_rank_values_and_texts_are_twins() -> None:
    for text in ("", "1", "0001", "z" * rank.MAX, "5" + "0" * 20 + "7"):
        assert rank.text(rank.value(text)) == text
    assert rank.value("") == 0
    assert rank.value("1") == rank.BASE ** (rank.MAX - 1)
    assert rank.text(rank.BASE**rank.MAX - 1) == "z" * rank.MAX
    assert rank.value("a") < rank.value("a01") < rank.value("a1")


def test_a_drop_sets_the_status_and_the_rank_in_one_request(desk: Desk) -> None:
    first, second = _tasks(desk, 2)
    response = move(desk, second, before=first, status="inProgress")
    assert response.status_code == 200, response.text
    assert order(desk, [first, second]) == [second, first]
    (row,) = [entry[3] for entry in audited(desk, "task.fields") if entry[2] == second]
    assert row == {"rank": "moved", "before_task_id": first, "status": "inProgress"}
    # a drop onto the place the task holds already changes the status alone: the row names no move
    assert move(desk, second, before=first, status="todo").status_code == 200
    assert [entry[3] for entry in audited(desk, "task.fields") if entry[2] == second][-1] == {"status": "todo"}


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
    # the answer: the moved task rows in the order named, without a rank
    assert [row["task_id"] for row in response.json()["tasks"]] == [tasks[4], tasks[3]]
    assert all("rank" not in row for row in response.json()["tasks"])
    assert order(desk, tasks) == [tasks[4], tasks[3], tasks[0], tasks[1], tasks[2]]
    response = rank_many(desk, [tasks[0], tasks[1]], after=tasks[2])
    assert order(desk, tasks) == [tasks[4], tasks[3], tasks[2], tasks[0], tasks[1]]
    rows = audited(desk, "task.rank")
    # each request: its moved tasks' rows, then its one spread row on its first moved task
    assert [(entry[2], entry[3]) for entry in rows] == [
        (tasks[4], {"cause": "moved", "before_task_id": tasks[0]}),
        (tasks[3], {"cause": "moved", "before_task_id": tasks[0]}),
        (tasks[4], {"cause": "spread", "shifted": 0}),
        (tasks[0], {"cause": "moved", "after_task_id": tasks[2]}),
        (tasks[1], {"cause": "moved", "after_task_id": tasks[2]}),
        (tasks[0], {"cause": "spread", "shifted": 0}),
    ]
    # a repetition changes nothing and audits nothing; it answers the same rows
    again = rank_many(desk, [tasks[0], tasks[1]], after=tasks[2])
    assert again.status_code == 200
    assert [row["task_id"] for row in again.json()["tasks"]] == [tasks[0], tasks[1]]
    assert len(audited(desk, "task.rank")) == 6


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
    assert [rank_of(desk, task) for task in (mover, kept)] == planned
    assert order(desk, [anchor, nxt, kept, mover]) == [anchor, mover, kept, nxt]
    assert [(entry[2], entry[3]) for entry in _moved(desk)] == [(mover, {"cause": "moved", "after_task_id": anchor})]
    assert _spreads(desk) == [(mover, 0)]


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


def _shifted_by(desk: Desk, task: str, before: str) -> int:
    return rank.value(rank_of(desk, task)) - rank.value(before)


def test_a_gap_too_narrow_is_widened_by_a_spread_of_the_neighbours(desk: Desk) -> None:
    first, second = _tasks(desk, 2)
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", "1" + "0" * (rank.MAX - 2) + "1", first)
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", "1" + "0" * (rank.MAX - 2) + "2", second)
    (mover,) = _tasks(desk, 1)
    response = move(desk, mover, after=first)
    assert response.status_code == 200, response.text
    assert order(desk, [first, second, mover]) == [first, mover, second]
    assert all(len(rank_of(desk, task)) <= rank.MAX for task in (first, second, mover))
    # the request's one spread row names the number shifted, on the moved task; no row of the neighbour
    assert _spreads(desk) == [(mover, 1)]
    # the task above the gap moved up by the one distance, the task below stayed
    assert _shifted_by(desk, second, "1" + "0" * (rank.MAX - 2) + "2") == rank.SHIFT
    assert rank_of(desk, first) == "1" + "0" * (rank.MAX - 2) + "1"
    # the neighbour's overwritten rank is kept by the history trigger `task_history_rank` (invariant 5)
    assert "1" + "0" * (rank.MAX - 2) + "2" in _kept(desk, second)


def _kept(desk: Desk, task: str) -> list[str]:
    """The ranks `hub.row_history` keeps of a task (in no particular order within one transaction)."""
    return [
        str(found)
        for (found,) in desk.rows(
            "SELECT old_values ->> 'rank' FROM hub.row_history WHERE table_name = 'task' AND row_key ->> 'id' = %s"
            " AND old_values ? 'rank' ORDER BY id",
            task,
        )
    ]


def test_a_spread_against_the_band_s_end_shifts_down(desk: Desk) -> None:
    """The gap's lower end lies right below the next head: there is no room above it, so the tasks from the lower end
    downwards are shifted; the head stays."""
    head_task, anchor, mover = _tasks(desk, 3)
    head = rank_of(desk, anchor)  # the next head above the band of the rank set below
    low = rank.text(rank.value(head) - 1)
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", low, head_task)
    response = move(desk, mover, after=head_task)
    assert response.status_code == 200, response.text
    assert order(desk, [head_task, anchor, mover]) == [head_task, mover, anchor]
    assert rank_of(desk, anchor) == head
    assert _shifted_by(desk, head_task, low) == -rank.SHIFT
    assert _spreads(desk) == [(mover, 1)]
    assert low in _kept(desk, head_task)


def _deep(desk: Desk, count: int) -> list[str]:
    """`count` tasks whose ranks are the longest ones and next to each other: no midpoint fits between two of them."""
    tasks = _tasks(desk, count)
    for index, task in enumerate(tasks):
        desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", "1" * (rank.MAX - 1) + rank.DIGITS[index + 1], task)
    return tasks


def test_a_spread_shifts_its_run_until_it_finds_room(desk: Desk) -> None:
    deep = _deep(desk, 6)
    before = {task: rank_of(desk, task) for task in deep}
    kept = {task: _kept(desk, task) for task in deep}  # the setup's own writes
    (mover,) = _tasks(desk, 1)
    assert move(desk, mover, after=deep[2]).status_code == 200
    assert order(desk, [*deep, mover]) == [*deep[:3], mover, *deep[3:]]
    assert all(len(rank_of(desk, task)) <= rank.MAX for task in (*deep, mover))
    assert [_shifted_by(desk, task, before[task]) for task in deep] == [0, 0, 0, rank.SHIFT, rank.SHIFT, rank.SHIFT]
    assert _spreads(desk) == [(mover, 3)]
    # the history keeps the old rank of each shifted task, and nothing more of the others
    assert all(sorted(_kept(desk, task)) == sorted([*kept[task], before[task]]) for task in deep[3:])
    assert all(sorted(_kept(desk, task)) == sorted(kept[task]) for task in deep[:3])


def test_a_spread_before_the_first_task(desk: Desk) -> None:
    mover, first, second = _tasks(desk, 3)
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", "0" * (rank.MAX - 1) + "1", first)
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", "0" * (rank.MAX - 1) + "2", second)
    assert move(desk, mover, before=first).status_code == 200
    assert order(desk, [mover, first, second]) == [mover, first, second]
    assert all(len(rank_of(desk, task)) <= rank.MAX for task in (mover, first, second))


def test_a_spread_tells_nothing_of_how_many_unseen_tasks_it_shifted(desk: Desk) -> None:
    """The reproduction at the level of the workgroup: two bands alike but for the number of tasks of a workgroup the
    mover cannot read packed above the gap - one there, four here. The mover's rank and the shifts of the tasks it
    reads are the same in both: every shifted rank moved by `rank.SHIFT`, whoever's tasks stood in the run."""
    hidden_wg = second_wg(desk)
    (mover,) = _tasks(desk, 1)
    found: list[tuple[str, int, int]] = []
    for count in (1, 4):
        base, low, high = _tasks(desk, 3)
        hidden = [capture(desk, actor=desk.scene.admin, wg=hidden_wg) for _ in range(count)]
        prefix = rank_of(desk, base) + "1" * 28  # in the band above the head of `base`, 39 characters
        for index, task in enumerate([low, high, *hidden], 1):
            desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", prefix + rank.DIGITS[index], task)
        answer = move(desk, mover, after=low)
        assert answer.status_code == 200, answer.text
        assert order(desk, [low, mover, high, *hidden]) == [low, mover, high, *hidden]
        assert [_shifted_by(desk, task, prefix + rank.DIGITS[index]) for index, task in enumerate(hidden, 3)] == [
            rank.SHIFT
        ] * count
        answered = rank_of(desk, mover)
        found.append(
            (
                answered[len(prefix) - 16 :],
                rank.value(answered) - rank.value(prefix + "1"),
                _shifted_by(desk, high, prefix + "2"),
            )
        )
    # the same answer below the bands' heads, the same distance from the anchor, the same shift of the task above
    assert found[0] == found[1]
    assert found[0][2] == rank.SHIFT


def test_a_gap_without_room_is_refused_and_nothing_moves(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    first, second, mover = _tasks(desk, 3)
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", "1" + "0" * (rank.MAX - 2) + "1", first)
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", "1" + "0" * (rank.MAX - 2) + "2", second)
    monkeypatch.setattr(ranks, "SPREAD_MAX", 0)
    before = [rank_of(desk, task) for task in (first, second, mover)]
    assert refusal(move(desk, mover, after=first)) == (409, "conflict", {"reason": "rank"})
    assert refusal(rank_many(desk, [mover], after=first)) == (409, "conflict", {"reason": "rank"})
    assert [rank_of(desk, task) for task in (first, second, mover)] == before
    # a shift that opens no room is refused the same way
    monkeypatch.setattr(ranks, "SPREAD_MAX", 1600)
    monkeypatch.setattr(ranks, "_shifted", lambda run, _bound, _step: [(task, old, old) for task, old in run[:1]])
    assert refusal(move(desk, mover, after=first)) == (409, "conflict", {"reason": "rank"})
    assert [rank_of(desk, task) for task in (first, second, mover)] == before


def test_a_spread_never_crosses_a_head(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """A shift wider than the band between two heads finds no room on either side: `409`, and no task - none holding a
    head either - changes, although there is room beyond the heads."""
    first, second, mover, below, _above = _tasks(desk, 5)  # `_above` keeps its head, above the band's upper head
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", "1" + "0" * (rank.MAX - 2) + "1", first)
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", "1" + "0" * (rank.MAX - 2) + "2", second)
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", "05", below)  # below the band's lower head
    monkeypatch.setattr(rank, "SHIFT", rank.BASE ** (rank.MAX - 9))
    before = desk.rows("SELECT id, rank FROM hub.task WHERE org_id = %s ORDER BY id", desk.org)
    assert refusal(move(desk, mover, after=first)) == (409, "conflict", {"reason": "rank"})
    assert desk.rows("SELECT id, rank FROM hub.task WHERE org_id = %s ORDER BY id", desk.org) == before


def test_a_rank_a_shifted_task_takes_or_leaves_counts_after_the_shift(desk: Desk) -> None:
    held, leaving = _tasks(desk, 2)
    taken, left = rank_of(desk, held), rank_of(desk, leaving)
    with desk.hub.pool.connection() as connection:
        found = ranks._taken(connection, UUID(desk.org), [taken, left, "5"], [], [(UUID(leaving), left, "5")])
    assert sorted(found) == sorted([taken, "5"])


def test_a_spread_never_plans_the_current_rank_of_a_moved_task(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    first, second, mover = _tasks(desk, 3)
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", "1" + "0" * (rank.MAX - 2) + "1", first)
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", "1" + "0" * (rank.MAX - 2) + "2", second)
    own = rank_of(desk, mover)
    real = ranks.fill
    calls: list[str] = []

    def fill(low: str, high: str, count: int) -> list[str]:
        calls.append(low)
        return real(low, high, count) if len(calls) == 1 else [own] * count

    monkeypatch.setattr(ranks, "fill", fill)
    # (the salt of a person's move left out: a task moved before holds a salted rank of its own the same way)
    monkeypatch.setattr(ranks, "with_salt", lambda planned, _low, _top, _moved: list(planned))
    # the plan after the spread would give the moved task its current rank: the move is refused and nothing moves
    before = [rank_of(desk, task) for task in (first, second)]
    assert refusal(move(desk, mover, after=first)) == (409, "conflict", {"reason": "rank"})
    assert rank_of(desk, mover) == own
    assert [rank_of(desk, task) for task in (first, second)] == before
    assert len(calls) == 2


def test_store_neighbours_without_neighbours_writes_nothing(desk: Desk) -> None:
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert ranks.store_neighbours(connection, ranks.Plan(["1"])) == 0
    assert audited(desk, "task.rank") == []


def test_the_task_list_in_the_order_of_the_rank(desk: Desk) -> None:
    tasks = _tasks(desk, 3)
    assert move(desk, tasks[2], before=tasks[0]).status_code == 200
    browser = desk.scene.reader.browser
    page = browser.get(f"/v1/workgroups/{desk.wg}/tasks", params={"order": "rank", "limit": 2}).json()
    assert [row["task_id"] for row in page["tasks"]] == [tasks[2], tasks[0]]
    # the cursor names the page's last task, never a rank (the rank is hub-internal)
    assert json.loads(b64u_decode(page["next_before"])) == {"id": tasks[0]}
    assert all("rank" not in row for row in page["tasks"])
    rest = browser.get(
        f"/v1/workgroups/{desk.wg}/tasks", params={"order": "rank", "limit": 2, "before": page["next_before"]}
    ).json()
    assert [row["task_id"] for row in rest["tasks"]] == [tasks[1]]
    assert rest["next_before"] is None
    hidden = capture(desk, actor=desk.scene.admin, wg=second_wg(desk))
    out_of_form = [
        "nope",
        "x" * 500,
        "eyJyYW5rIjoiMCJ9",  # {"rank": "0"}: the form of an earlier build
        "eyJyYW5rIjoxfQ",
        "W10",
        b64u_encode(canonical({"id": 1})),
        b64u_encode(canonical({"id": tasks[0].upper()})),
        b64u_encode(canonical({"id": tasks[0], "rank": "1"})),
        b64u_encode(canonical({"id": new_id()})),  # no task
        b64u_encode(canonical({"id": hidden})),  # a task of another workgroup: like an unknown one
    ]
    for cursor in out_of_form:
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
