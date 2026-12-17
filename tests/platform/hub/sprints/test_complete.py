"""U-HUB-sprints (ADR-906 section 4, invariants 1, 2 and 5; work package WM-07): completing and archiving a sprint,
and archiving a board or changing it to Kanban - the container rule: the open tasks the acting person may write go where
the person says, every other one to the backlog, each move audited on its task, and the answer counts only tasks the
person reads."""

from __future__ import annotations

import pytest

from agent_hub.workplan import store
from tests.platform.hub.boards.support import column
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.sprints.support import (
    act,
    active,
    audited,
    fields,
    in_topic,
    ok,
    planned,
    put_board,
    read_wg,
    refusal,
    scrum,
    second_wg,
    sprint_of,
    sprints,
    state,
)
from tests.platform.hub.tasks.support import Desk


def _spread(desk: Desk, topic_id: str, sprint: str) -> tuple[list[str], list[str], list[str]]:
    """Open tasks of the sprint in three workgroups: `(writable, readable only, unreadable)` for the scene's writer -
    the scene's workgroup, one the writer only reads, one the writer does not read."""
    admin = desk.scene.admin
    own = in_topic(desk, topic_id, 2)
    seen = in_topic(desk, topic_id, 2, wg=read_wg(desk, desk.scene.writer), actor=admin)
    unseen = in_topic(desk, topic_id, 2, wg=second_wg(desk), actor=admin)
    for task in own:
        planned(desk, task, sprint)
    for task in seen + unseen:
        planned(desk, task, sprint, admin)
    return own, seen, unseen


def test_completing_moves_the_writable_open_tasks_where_the_person_says(desk: Desk) -> None:
    board, topic_id = scrum(desk)
    sprint = active(desk, board)
    target = sprint_of(desk, board)
    own, seen, unseen = _spread(desk, topic_id, sprint)
    (done,) = in_topic(desk, topic_id, 1)
    planned(desk, done, sprint)
    assert fields(desk, done, {"status": "completed"}).status_code == 200
    answer = ok(act(desk, sprint, "complete", to_sprint_id=target))
    # the writer reads `own` and `seen`: two moved, two to the backlog; `unseen` counts in no number (invariant 2)
    assert (answer["moved"], answer["to_backlog"]) == (2, 2)
    assert sprints(desk, own) == [target, target]
    assert sprints(desk, seen + unseen) == [None] * 4
    assert sprints(desk, [done]) == [sprint]
    # one audit row per moved task, marked as the consequence of the act: under the acting person for a task the person
    # reads, under the hub with the person in `by` for one the person cannot read (whose own actions list no such task)
    moved = {row[2]: (row[0], row[1], row[3]) for row in audited(desk, "task.fields") if row[3].get("cause")}
    writer = desk.scene.writer.id
    assert moved == {
        **{task: ("user", writer, {"sprint_id": target, "cause": "sprint_complete"}) for task in own},
        **{task: ("user", writer, {"sprint_id": None, "cause": "sprint_complete"}) for task in seen},
        **{task: ("hub", "None", {"sprint_id": None, "cause": "sprint_complete", "by": writer}) for task in unseen},
    }
    assert [row[3] for row in audited(desk, "sprint.complete")] == [{"board_id": board, "to_sprint_id": target}]


def test_only_the_active_sprint_is_completed(desk: Desk) -> None:
    board, topic_id = scrum(desk)
    planned_sprint = sprint_of(desk, board)
    (task,) = in_topic(desk, topic_id, 1)
    planned(desk, task, planned_sprint)
    assert refusal(act(desk, planned_sprint, "complete")) == (409, "conflict", {"reason": "state"})
    assert state(desk, planned_sprint) == ("planned", False)
    assert sprints(desk, [task]) == [planned_sprint]
    closed = active(desk, board)
    ok(act(desk, closed, "complete"))
    assert refusal(act(desk, closed, "complete")) == (409, "conflict", {"reason": "state"})
    assert len(audited(desk, "sprint.complete")) == 1


def test_the_target_of_a_completion_is_a_planned_sprint_of_the_board(desk: Desk) -> None:
    board, _topic = scrum(desk)
    other, _topic2 = scrum(desk)
    sprint = active(desk, board)
    archived = sprint_of(desk, board)
    ok(act(desk, archived, "archive"))
    for target in (new_id(), sprint, archived, sprint_of(desk, other)):
        assert refusal(act(desk, sprint, "complete", to_sprint_id=target)) == (
            400,
            "request_invalid",
            {"pointers": ["/to_sprint_id"]},
        ), target
    assert state(desk, sprint) == ("active", False)


def test_the_target_sprint_keeps_its_capacity(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    board, topic_id = scrum(desk)
    sprint = active(desk, board)
    target = sprint_of(desk, board)
    tasks = in_topic(desk, topic_id, 3)
    for task in tasks[:2]:
        planned(desk, task, sprint)
    planned(desk, tasks[2], target)
    monkeypatch.setattr(store, "CAPACITY", 2)
    assert refusal(act(desk, sprint, "complete", to_sprint_id=target)) == (
        413,
        "quota_exceeded",
        {"quota": {"scope": "sprint", "limit": 2, "used": 3}},
    )
    assert state(desk, sprint) == ("active", False)
    assert sprints(desk, tasks) == [sprint, sprint, target]
    # into the backlog there is no bound
    assert ok(act(desk, sprint, "complete"))["to_backlog"] == 2


def test_archiving_a_planned_sprint_moves_every_task_to_the_backlog(desk: Desk) -> None:
    board, topic_id = scrum(desk)
    sprint = sprint_of(desk, board)
    own, seen, unseen = _spread(desk, topic_id, sprint)
    answer = ok(act(desk, sprint, "archive"))
    assert answer["to_backlog"] == 4
    assert sprints(desk, own + seen + unseen) == [None] * 6
    causes = {row[2]: row[3] for row in audited(desk, "task.fields") if row[3].get("cause") == "sprint_archived"}
    assert set(causes) == set(own + seen + unseen)
    # a restored sprint holds nothing
    assert ok(act(desk, sprint, "unarchive"))["to_backlog"] == 0
    assert sprints(desk, own) == [None, None]


def test_a_board_with_an_active_sprint_is_neither_archived_nor_changed_to_kanban(desk: Desk) -> None:
    board, topic_id = scrum(desk)
    sprint = active(desk, board)
    archive = desk.scene.admin.browser.post(f"/v1/orgs/{desk.org}/boards/{board}/archive", json={})
    assert refusal(archive) == (409, "conflict", {"reason": "sprint_active"})
    columns = [column(new_id(), "todo")]
    found = desk.rows("SELECT version FROM hub.board WHERE id = %s", board)[0][0]
    stored = ok(desk.scene.admin.browser.get(f"/v1/orgs/{desk.org}/boards/{board}"))["board"]
    columns = [{"column_id": c["column_id"], "statuses": c["statuses"]} for c in stored["columns"]]
    change = put_board(desk, board, columns, version=found, mode="kanban")
    assert refusal(change) == (409, "conflict", {"reason": "sprint_active"})
    ok(act(desk, sprint, "complete"))
    # the planned sprints go with the board, their tasks to the backlog
    planned_sprint = sprint_of(desk, board)
    (task,) = in_topic(desk, topic_id, 1)
    planned(desk, task, planned_sprint)
    changed = ok(put_board(desk, board, columns, version=found, mode="kanban"))["board"]
    assert changed["mode"] == "kanban"
    assert state(desk, planned_sprint) == ("planned", True)
    assert sprints(desk, [task]) == [None]
    assert [row[3] for row in audited(desk, "sprint.archive")] == [{"board_id": board, "cause": "board_kanban"}]
    assert [row[3] for row in audited(desk, "task.fields") if row[2] == task][-1] == {
        "sprint_id": None,
        "cause": "board_kanban",
    }
    # a Kanban board takes no sprint, and restoring the board's Scrum mode restores none
    assert refusal(act(desk, planned_sprint, "unarchive")) == (409, "conflict", {"reason": "board_not_scrum"})


def test_archiving_a_board_archives_its_planned_sprints(desk: Desk) -> None:
    board, topic_id = scrum(desk)
    sprint = sprint_of(desk, board)
    (task,) = in_topic(desk, topic_id, 1)
    planned(desk, task, sprint)
    ok(desk.scene.admin.browser.post(f"/v1/orgs/{desk.org}/boards/{board}/archive", json={}))
    assert state(desk, sprint) == ("planned", True)
    assert sprints(desk, [task]) == [None]
    assert [row[3] for row in audited(desk, "sprint.archive")] == [{"board_id": board, "cause": "board_archived"}]
    ok(desk.scene.admin.browser.post(f"/v1/orgs/{desk.org}/boards/{board}/unarchive", json={}))
    assert state(desk, sprint) == ("planned", True)


def test_a_board_whose_planned_sprints_hold_more_than_one_act_moves_keeps_them(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The planned sprints of a board that is archived or changed to Kanban go with it only while they hold at most
    `CAPACITY` tasks together - every task counted, also one the acting person cannot read (rule E-87)."""
    board, topic_id = scrum(desk)
    first, second = sprint_of(desk, board), sprint_of(desk, board)
    tasks = in_topic(desk, topic_id, 3)
    planned(desk, tasks[0], first)
    planned(desk, tasks[1], second)
    planned(desk, tasks[2], second)
    monkeypatch.setattr(store, "CAPACITY", 2)
    before = len(audited(desk, "task.fields"))
    archive = desk.scene.admin.browser.post(f"/v1/orgs/{desk.org}/boards/{board}/archive", json={})
    assert refusal(archive) == (409, "conflict", {"reason": "sprint_tasks"})
    assert (state(desk, first), state(desk, second)) == (("planned", False), ("planned", False))
    assert sprints(desk, tasks) == [first, second, second]
    assert len(audited(desk, "task.fields")) == before
    # exactly `CAPACITY` tasks go with the board
    planned(desk, tasks[2], None)
    ok(desk.scene.admin.browser.post(f"/v1/orgs/{desk.org}/boards/{board}/archive", json={}))
    assert (state(desk, first), state(desk, second)) == (("planned", True), ("planned", True))
    assert sprints(desk, tasks) == [None, None, None]
