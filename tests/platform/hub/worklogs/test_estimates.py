"""U-HUB-worklogs (ADR-906 section 9; work package WM-16b): the two estimates of a task through the fields route
(`estimate_seconds`, `remaining_seconds`), the time of the task row, the sums over the children in the per-reader
object (`time_children`, `time_total`) - after a log, a void, an edit, a re-parenting, a topic move and a close -, and
the switched-off state of every part."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub.boards import ranks
from agent_hub.worklogs import store
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.watchers.support import execute, put, told, watch
from tests.platform.hub.whiteboards.support import Board
from tests.platform.hub.workflows.support import topic
from tests.platform.hub.worklogs.support import (
    START,
    audits,
    capture,
    estimates,
    log,
    logged,
    new_id,
    tick,
    void,
)

FREE = {"extensions": {"contract": False}}
NOTHING = {"original": None, "remaining": None, "spent": 0}


def _read(board: Board, task: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """`(task_row.time, reader)` of `GET /v1/tasks/{task}` for the writer."""
    response = board.scene.writer.browser.get(f"/v1/tasks/{task}")
    assert response.status_code == 200, response.text
    body = response.json()
    return body["task"]["time"], body["reader"]


def _sums(board: Board, task: str) -> tuple[dict[str, Any], dict[str, Any]]:
    reader = _read(board, task)[1]
    return reader["time_children"], reader["time_total"]


def _parent(board: Board, child: str, parent: str | None) -> None:
    put(board, board.scene.writer, child, parent_id=parent)


def test_the_estimates_are_set_cleared_audited_kept_and_told(board: Board) -> None:
    scene = board.scene
    writer, reader = scene.writer, scene.reader
    task = capture(board, writer)
    watch(reader, task)
    put(board, writer, task, estimate_seconds=28800, remaining_seconds=7200)
    assert estimates(board, task) == (28800, 7200)
    assert _read(board, task)[0] == {"original": 28800, "remaining": 7200, "spent": 0}
    put(board, writer, task, estimate_seconds=None)
    assert estimates(board, task) == (None, 7200)
    assert [detail for _actor, detail in audits(board, task, "task.fields")] == [
        {"estimate_seconds": 28800, "remaining_seconds": 7200},
        {"estimate_seconds": None},
    ]
    kept = board.rows(
        "SELECT old_values -> 'estimate_seconds' FROM hub.row_history WHERE table_name = 'task'"
        " AND row_key ->> 'id' = %s ORDER BY changed_at",
        task,
    )
    assert kept[-1] == (28800,)
    assert told(board, reader, task)[0] == (
        "task.changed",
        {"by": writer.id, "fields": ["estimate_seconds", "remaining_seconds"]},
    )
    # the same values again change nothing and write no audit row
    put(board, writer, task, remaining_seconds=7200)
    assert len(audits(board, task, "task.fields")) == 2
    # the bound is taken
    put(board, writer, task, estimate_seconds=store.ESTIMATE_MAX, remaining_seconds=0)
    assert estimates(board, task) == (store.ESTIMATE_MAX, 0)


def test_a_move_beside_the_estimates_is_one_request(board: Board) -> None:
    """ADR-906 sections 3 and 9 (WM-05 beside WM-16b): `rank` and the two estimates in one `PUT .../fields` are one
    change - one audit row `task.fields` naming all three; the watchers are told of the estimates and never of the
    rank; only the rank takes the organization's lock of its ranks, so a write of estimates alone waits for no move."""
    scene = board.scene
    writer, reader = scene.writer, scene.reader
    first, task = capture(board, writer), capture(board, writer)
    watch(reader, task)
    put(board, writer, task, rank={"before_task_id": first}, estimate_seconds=3600, remaining_seconds=1800)
    ((moved,), (anchor,)) = (board.rows("SELECT rank FROM hub.task WHERE id = %s", one)[0] for one in (task, first))
    assert moved < anchor
    assert estimates(board, task) == (3600, 1800)
    assert [detail for _actor, detail in audits(board, task, "task.fields")] == [
        # the move is named with its anchor, never with a rank (the rank is hub-internal)
        {"rank": "moved", "before_task_id": first, "estimate_seconds": 3600, "remaining_seconds": 1800}
    ]
    assert told(board, reader, task) == [
        ("task.changed", {"by": writer.id, "fields": ["estimate_seconds", "remaining_seconds"]})
    ]
    with scene.world.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (ranks.RANK_LOCK, scene.org))
        put(board, writer, task, remaining_seconds=900)
    assert estimates(board, task) == (3600, 900)


@pytest.mark.parametrize("value", [-1, 1000000000, 10**400, 3600.0, 1.5, True, "3600", [3600], {"s": 1}])
@pytest.mark.parametrize("name", ["estimate_seconds", "remaining_seconds"])
def test_an_estimate_out_of_form_is_refused_at_its_pointer(board: Board, name: str, value: Any) -> None:
    scene = board.scene
    task = capture(board, scene.writer)
    answer = scene.writer.browser.put(f"/v1/tasks/{task}/fields", json={name: value}, **FREE)
    assert (answer.status_code, answer.json()["error"]) == (400, "request_invalid")
    assert answer.json()["detail"]["pointers"] == [f"/{name}"]
    assert estimates(board, task) == (None, None)


def test_a_reader_may_not_set_an_estimate(board: Board) -> None:
    scene = board.scene
    task = capture(board, scene.writer)
    answer = scene.reader.browser.put(f"/v1/tasks/{task}/fields", json={"estimate_seconds": 60})
    assert answer.status_code == 403
    assert estimates(board, task) == (None, None)


def test_a_task_without_children_has_zero_sums(board: Board) -> None:
    scene = board.scene
    task = capture(board, scene.writer)
    log(board, scene.writer, task, 600)
    children, total = _sums(board, task)
    assert children == NOTHING
    assert total == {"original": None, "remaining": None, "spent": 600}


def test_the_sums_of_a_task_and_its_children(board: Board) -> None:
    """The sums count exactly the live logs of the direct children; a voided or replaced log counts nowhere; a
    re-parented child moves its time from one parent to the other; a topic move and a close change nothing."""
    scene = board.scene
    writer = scene.writer
    story, other = capture(board, writer), capture(board, writer)
    put(board, writer, story, issue_type="story", estimate_seconds=36000)
    put(board, writer, other, issue_type="story")
    first, second = capture(board, writer), capture(board, writer)
    for child in (first, second):
        put(board, writer, child, issue_type="subtask", parent_id=story)
    put(board, writer, first, estimate_seconds=7200, remaining_seconds=7200)
    log(board, writer, first, 3600)
    replaced = log(board, writer, second, 1800)["worklog"]["worklog_id"]
    log(board, writer, second, 600, replaces_id=replaced)
    voided = log(board, writer, second, 900)["worklog"]["worklog_id"]
    void(board, writer, second, voided)
    log(board, writer, story, 300)
    children, total = _sums(board, story)
    assert children == {"original": 7200, "remaining": 3600, "spent": 3600 + 600}
    # the story's own log lowered its remaining estimate from its original one (36000 - 300)
    assert total == {"original": 36000 + 7200, "remaining": 35700 + 3600, "spent": 300 + 3600 + 600}
    # the list of a workgroup answers the same readers
    listed = writer.browser.get(f"/v1/workgroups/{scene.wg}/tasks").json()
    readers = {row["task_id"]: row for row in listed["readers"]}
    assert readers[story]["time_children"] == children
    assert readers[first]["time_children"] == NOTHING
    # re-parenting: the time of the child moves to the other parent
    _parent(board, second, other)
    assert _sums(board, story)[0] == {"original": 7200, "remaining": 3600, "spent": 3600}
    assert _sums(board, other)[0] == {"original": None, "remaining": None, "spent": 600}
    # a closed child still counts, a topic move changes nothing
    put(board, writer, first, status="completed")
    assert _sums(board, story)[0] == {"original": 7200, "remaining": 3600, "spent": 3600}
    put(board, writer, story, topic_id=topic(Desk(scene)))
    assert _sums(board, story) == (
        {"original": 7200, "remaining": 3600, "spent": 3600},
        {"original": 36000 + 7200, "remaining": 35700 + 3600, "spent": 300 + 3600},
    )
    # the sub-task that followed its parent into the topic counts for it once, and the other parent keeps its own
    assert _sums(board, other)[0] == {"original": None, "remaining": None, "spent": 600}


def test_the_sums_never_reach_beyond_the_workgroup(board: Board, migrated_db: Any) -> None:
    """A tree lives in one workgroup (invariant 3); the sums join only children of the parent's own workgroup, so even
    a row that bypassed the trigger `task_tree` across workgroups counts nowhere (invariant 2)."""
    scene = board.scene
    story = capture(board, scene.writer)
    put(board, scene.writer, story, issue_type="story")
    foreign = scene.new_task(new_id())
    with psycopg.connect(migrated_db.owner_url, autocommit=True) as owner:
        owner.execute("ALTER TABLE hub.task DISABLE TRIGGER task_tree")
        try:
            owner.execute("UPDATE hub.task SET parent_id = %s, estimate_seconds = 60 WHERE id = %s", (story, foreign))
        finally:
            owner.execute("ALTER TABLE hub.task ENABLE TRIGGER task_tree")
    assert _sums(board, story)[0] == NOTHING


def test_the_sums_are_bounded_and_never_overflow(board: Board) -> None:
    """The largest figures the bounds allow: every estimate at its bound and a child's time spent at its bound stay
    exact integers in the answer (the contract's maximum is 2^53 - 1)."""
    scene = board.scene
    story = capture(board, scene.writer)
    put(board, scene.writer, story, issue_type="story")
    children = [capture(board, scene.writer) for _ in range(3)]
    now = scene.world.hub.clock()
    for child in children:
        put(board, scene.writer, child, issue_type="subtask", parent_id=story)
        execute(
            board,
            "UPDATE hub.task SET estimate_seconds = %s, remaining_seconds = %s WHERE id = %s",
            store.ESTIMATE_MAX,
            store.ESTIMATE_MAX,
            child,
        )
        execute(
            board,
            "INSERT INTO hub.work_log (id, org_id, task_id, user_id, started_at, seconds, created_at, created_by)"
            " SELECT gen_random_uuid(), %s, %s, %s, %s, %s, %s, %s FROM generate_series(1, %s)",
            scene.org,
            child,
            scene.writer.id,
            now,
            store.LOG_MAX,
            now,
            scene.writer.id,
            store.LIVE_MAX,
        )
    most = store.LIVE_MAX * store.LOG_MAX
    assert _read(board, children[0])[0] == {
        "original": store.ESTIMATE_MAX,
        "remaining": store.ESTIMATE_MAX,
        "spent": most,
    }
    assert _sums(board, story)[0] == {
        "original": 3 * store.ESTIMATE_MAX,
        "remaining": 3 * store.ESTIMATE_MAX,
        "spent": 3 * most,
    }


@switched_off
def test_switched_off_nothing_of_the_time_is_reachable(board: Board) -> None:
    """Off: the three routes do not exist (byte for byte an unknown path), the two fields are refused at their
    pointer, a task row carries no `time` and an answer no reader; rows stored while the feature was on stay as they
    are, and the integrity of a log (its trigger) stays on (invariant 10)."""
    scene = board.scene
    writer = scene.writer
    task = capture(board, writer)
    worklog = new_id()
    body = {"worklog_id": worklog, "started_at": START, "seconds": 600}
    answers = [
        writer.browser.get(f"/v1/tasks/{task}/worklogs", **FREE),
        writer.browser.post(f"/v1/tasks/{task}/worklogs", json=body, **FREE),
        writer.browser.post(f"/v1/tasks/{task}/worklogs/{worklog}/void", json={}, **FREE),
    ]
    unknown = [
        writer.browser.get(f"/v1/tasks/{task}/nope", **FREE),
        writer.browser.post(f"/v1/tasks/{task}/nope", json=body, **FREE),
        writer.browser.post(f"/v1/tasks/{task}/nope/{worklog}/void", json={}, **FREE),
    ]
    assert [(a.status_code, a.content) for a in answers] == [(b.status_code, b.content) for b in unknown]
    assert {answer.status_code for answer in answers} == {404}
    for name in ("estimate_seconds", "remaining_seconds"):
        answer = writer.browser.put(f"/v1/tasks/{task}/fields", json={name: 60}, **FREE)
        assert (answer.status_code, answer.json()["detail"]["pointers"]) == (400, [f"/{name}"])
    now = scene.world.hub.clock()
    execute(
        board,
        "INSERT INTO hub.work_log (id, org_id, task_id, user_id, started_at, seconds, created_at, created_by)"
        " VALUES (%s, %s, %s, %s, %s, 600, %s, %s)",
        worklog,
        scene.org,
        task,
        writer.id,
        now,
        now,
        writer.id,
    )
    execute(board, "UPDATE hub.task SET estimate_seconds = 60 WHERE id = %s", task)
    got = writer.browser.get(f"/v1/tasks/{task}").json()
    assert "time" not in got["task"]
    assert "reader" not in got
    # the old behaviour of the fields route is unchanged
    put(board, writer, task, urgency="high")
    assert estimates(board, task) == (60, None)
    assert board.rows("SELECT seconds FROM hub.work_log WHERE id = %s", worklog) == [(600,)]


def test_a_log_and_its_estimate_on_the_previous_release_stay_valid(board: Board) -> None:
    """Invariant 6: the previous hub code names neither the estimates nor the logs; a task it inserts takes NULL and
    its writes of other fields leave the estimates and the logs as they are."""
    scene = board.scene
    task = scene.new_task()
    tick(board)
    log(board, scene.writer, task, 600)
    execute(board, "UPDATE hub.task SET urgency = 'high', status = 'inProgress' WHERE id = %s", task)
    assert _read(board, task)[0] == {"original": None, "remaining": None, "spent": 600}
    assert logged(scene.writer, task, 60).status_code == 200
