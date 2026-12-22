"""U-HUB-reports (ADR-906 section 7; work package WM-12): the projection of the audit rows - what each row changes, a
row whose quarter hour lies before the newest stored one, the steps and passes of the job, its lock, and the rebuild,
which equals what the job kept."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import pytest

from agent_hub.backup import rebuild as backup_rebuild
from agent_hub.reports import projection
from agent_hub.reports.projection import ALL, Row, TaskState, bucket_of, changed
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.reports.support import burnup, later, project, rebuild
from tests.platform.hub.sprints.support import (
    act,
    capture,
    fields,
    in_topic,
    ok,
    planned,
    scrum,
    sprint_of,
    task_of,
    topic,
)
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workflows.support import Flow, assign, move, status
from tests.platform.hub.workitems.support import followed

WG, TOPIC, OTHER, STATUS = (UUID(new_id()) for _ in range(4))
AT = datetime(2026, 11, 21, 12, 7, 30, tzinfo=UTC)


def _row(action: str, **detail: Any) -> Row:
    return Row(seq=1, at=AT, action=action, wg_id=WG, task_id=UUID(new_id()), target_id=None, detail=detail)


def test_a_quarter_hour_is_utc() -> None:
    assert bucket_of(AT) == datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
    nepal = AT.astimezone(timezone(timedelta(hours=5, minutes=45)))
    assert bucket_of(nepal) == datetime(2026, 11, 21, 12, 0, tzinfo=UTC)


def test_what_each_row_changes() -> None:
    state, logged = changed(None, _row("task.create", origin="browser", captured=True, topic_id=str(TOPIC)))
    assert (state, logged) == (TaskState(wg_id=WG, topic_id=TOPIC, category="todo"), 0)
    assert changed(None, _row("task.create", origin="device"))[0] == TaskState(wg_id=WG, category="inProgress")
    assert changed(state, _row("task.create", origin="browser")) == (state, 0)
    own, _ = changed(state, _row("task.fields", status_id=str(STATUS)))
    assert own.status_id == STATUS
    assert own.category == "todo"
    moved, _ = changed(own, _row("task.fields", status="inProgress"))
    assert (moved.category, moved.status_id) == ("inProgress", None)
    named, _ = changed(own, _row("task.fields", status="inProgress", status_id=str(STATUS)))
    assert named.status_id == STATUS
    elsewhere, _ = changed(own, _row("task.fields", topic_id=str(OTHER)))
    assert (elsewhere.topic_id, elsewhere.status_id) == (OTHER, None)
    closed, _ = changed(own, _row("task.close", by="user"))
    assert (closed.category, closed.status_id) == ("completed", None)
    unknown, _ = changed(None, _row("task.fields", points=3))
    assert unknown == TaskState(wg_id=WG, points=3)
    log = changed(unknown, _row("task.worklog", seconds=600, remaining_before=None, remaining_after=1200))
    assert (log[0].remaining_seconds, log[1]) == (1200, 600)
    # the seconds an edit or a void takes back are booked on the sprint of the log they take back (`apply`)
    edited = changed(unknown, _row("task.worklog", seconds=900, replaced_seconds=600, remaining_after=None))
    assert (edited[0].remaining_seconds, edited[1]) == (None, 900)
    voided = changed(unknown, _row("task.worklog_void", seconds=600, remaining_after=1800))
    assert (voided[0].remaining_seconds, voided[1]) == (1800, 0)


def test_logged_work_counts_in_the_sprint_it_was_logged_in(desk: Desk) -> None:
    board, topic_id = scrum(desk, unit="time")
    sprint = sprint_of(desk, board)
    (task,) = in_topic(desk, topic_id, 1)
    planned(desk, task, sprint, estimate_seconds=7200)
    ok(act(desk, sprint, "start", start_date="2026-11-21", end_date="2026-11-27"))
    response = desk.scene.writer.browser.post(
        f"/v1/tasks/{task}/worklogs",
        json={
            "worklog_id": new_id(),
            "started_at": "2026-11-21T10:00:00.000Z",
            "seconds": 1800,
            "adjust": "set",
            "remaining_seconds": 5400,
        },
    )
    assert response.status_code == 200, response.text
    project(desk)
    rows = desk.rows(
        "SELECT seconds, logged_seconds FROM hub.report_sprint_series WHERE sprint_id = %s AND wg_id = %s"
        " ORDER BY bucket DESC LIMIT 1",
        sprint,
        str(ALL),
    )
    assert rows == [(5400, 1800)]


def _log(desk: Desk, task: str, seconds: int, replaces: str | None = None) -> str:
    worklog = new_id()
    body: dict[str, Any] = {
        "worklog_id": worklog,
        "started_at": "2026-11-21T10:00:00.000Z",
        "seconds": seconds,
        "adjust": "set",
        "remaining_seconds": 3600,
    }
    if replaces is not None:
        body["replaces_id"] = replaces
    response = desk.scene.writer.browser.post(f"/v1/tasks/{task}/worklogs", json=body)
    assert response.status_code == 200, response.text
    return worklog


def _void(desk: Desk, task: str, worklog: str) -> None:
    response = desk.scene.writer.browser.post(f"/v1/tasks/{task}/worklogs/{worklog}/void", json={})
    assert response.status_code == 200, response.text


def _logged(desk: Desk, sprint: str) -> int:
    found = desk.rows(
        "SELECT logged_seconds FROM hub.report_sprint_series WHERE sprint_id = %s AND wg_id = %s"
        " ORDER BY bucket DESC LIMIT 1",
        sprint,
        str(ALL),
    )
    return int(found[0][0]) if found else 0


def test_a_void_or_an_edit_takes_back_from_the_sprint_of_the_log(desk: Desk) -> None:
    """The seconds of a log stay with the sprint the task stood in when it was logged: a void or an edit after the task
    moved to another sprint takes them back from that sprint, so per sprint the logged work is the hub's sum of the
    logs booked on it that are not voided - also for a completed sprint, on the day of the void."""
    board, topic_id = scrum(desk, unit="time")
    first, second = sprint_of(desk, board), sprint_of(desk, board)
    (task,) = in_topic(desk, topic_id, 1)
    planned(desk, task, first, estimate_seconds=7200)
    ok(act(desk, first, "start", start_date="2026-11-21", end_date="2026-11-27"))
    logged = _log(desk, task, 3600)
    project(desk)
    assert (_logged(desk, first), _logged(desk, second)) == (3600, 0)
    # moved to the next sprint, then voided: the first sprint gives the hour back, the second has nothing to give
    planned(desk, task, second)
    _void(desk, task, logged)
    project(desk)
    assert (_logged(desk, first), _logged(desk, second)) == (0, 0)
    # logged in the second sprint, edited after the task came back: the replaced half hour leaves the second sprint,
    # the new 40 minutes count in the first
    later_log = _log(desk, task, 1800)
    planned(desk, task, first)
    edited = _log(desk, task, 2400, replaces=later_log)
    project(desk)
    assert (_logged(desk, first), _logged(desk, second)) == (2400, 0)
    unvoided = desk.rows("SELECT sum(seconds) FROM hub.work_log WHERE task_id = %s AND voided_at IS NULL", task)
    assert unvoided == [(2400,)]
    # a void after the sprint's completion lands on that sprint at the time of the void
    ok(act(desk, first, "complete", to_sprint_id=second))
    later(desk)
    _void(desk, task, edited)
    project(desk)
    assert (_logged(desk, first), _logged(desk, second)) == (0, 0)
    found = burnup(desk, first)
    assert found["figures"]["logged"] == 0
    assert desk.rows("SELECT count(*) FROM hub.report_worklog") == [(3,)]  # every log booked on a sprint, kept
    kept = _tables(desk)
    with desk.hub.pool.connection() as connection, connection.transaction():
        rebuild(connection)
    assert _tables(desk) == kept


def test_a_row_before_the_newest_quarter_reaches_every_later_quarter(desk: Desk) -> None:
    topic_id, wg = UUID(new_id()), UUID(desk.wg)
    first = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)

    def row(seq: int, at: datetime, task: UUID) -> Row:
        return Row(seq, at, "task.create", wg, task, None, {"origin": "browser", "topic_id": str(topic_id)})

    with desk.hub.pool.connection() as connection, connection.transaction():
        projection.apply(
            connection, [row(1, first, UUID(new_id())), row(2, first + timedelta(hours=1), UUID(new_id()))]
        )
        projection.apply(connection, [row(3, first + timedelta(minutes=20), UUID(new_id()))])
        found = connection.execute(
            "SELECT bucket, created FROM hub.report_topic WHERE topic_id = %s AND wg_id = %s ORDER BY bucket",
            (topic_id, wg),
        ).fetchall()
    assert found == [
        (first, 1),
        (first + timedelta(minutes=15), 2),
        (first + timedelta(hours=1), 3),
    ]


def test_the_hour_a_clock_goes_back_is_one_quarter_per_instant(desk: Desk) -> None:
    """A session in a zone with a clock change answers the quarters of the repeated hour with `fold`; a second step in
    such a quarter adds to its stored row instead of writing it twice (found at 2,000,000 audit rows over two years)."""
    topic_id, wg = UUID(new_id()), UUID(desk.wg)
    repeated = datetime(2026, 10, 25, 1, 5, tzinfo=UTC)  # 02:05 CET, the second 02:05 of Europe/Zurich that night

    def row(seq: int, task: UUID) -> Row:
        return Row(seq, repeated, "task.create", wg, task, None, {"origin": "browser", "topic_id": str(topic_id)})

    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL TimeZone = 'Europe/Zurich'")
        projection.apply(connection, [row(1, UUID(new_id()))])
        projection.apply(connection, [row(2, UUID(new_id()))])
        found = connection.execute(
            "SELECT bucket, created FROM hub.report_topic WHERE topic_id = %s AND wg_id = %s", (topic_id, wg)
        ).fetchall()
    assert [(bucket.astimezone(UTC), created) for bucket, created in found] == [
        (datetime(2026, 10, 25, 1, 0, tzinfo=UTC), 2)
    ]


def test_a_step_waits_for_no_other_step(desk: Desk) -> None:
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (projection.REPORT_LOCK,))
        with desk.hub.pool.connection() as connection:
            assert projection.step(connection, desk.hub.clock()) is False


def test_a_pass_ends_after_its_time(desk: Desk) -> None:
    ticks = iter([0.0, 0.0, projection.PASS_SECONDS + 1])
    slept: list[float] = []
    calls: list[int] = []

    def step(connection: Any, now: datetime) -> bool:
        calls.append(1)
        return True

    original = projection.step
    projection.step = step
    try:
        moved = projection.project_pass(
            desk.hub.pool.connection, desk.hub.clock, sleep=slept.append, monotonic=lambda: next(ticks)
        )
    finally:
        projection.step = original
    assert (moved, slept) == (2, [projection.PAUSE_SECONDS])


def _tables(desk: Desk) -> dict[str, list[Any]]:
    """Every row of the report tables, ordered by all their values, so two equal tables compare equal."""
    return {
        table: sorted(desk.rows(f"SELECT * FROM hub.{table}"), key=repr)
        for table in (
            "report_task",
            "report_topic",
            "report_sprint_series",
            "report_sprint",
            "report_scope_wg",
            "report_worklog",
        )
    }


def test_the_rebuild_equals_what_the_job_kept(desk: Desk) -> None:
    board, topic_id = scrum(desk, unit="points")
    sprint = sprint_of(desk, board)
    tasks = in_topic(desk, topic_id, 3)
    for task, points in zip(tasks, (1, 2, 3), strict=True):
        planned(desk, task, sprint, points=points)
    ok(act(desk, sprint, "start", start_date="2026-11-21", end_date="2026-11-27"))
    project(desk)
    assert fields(desk, tasks[0], {"status": "completed"}).status_code == 200
    later(desk)
    assert fields(desk, tasks[1], {"points": 5}).status_code == 200
    ok(act(desk, sprint, "complete"))
    project(desk)
    kept = _tables(desk)
    assert kept["report_sprint"]
    assert kept["report_topic"]
    with desk.hub.pool.connection() as connection, connection.transaction():
        applied = rebuild(connection)
    assert applied > 0
    assert _tables(desk) == kept
    # the reset deletes the derived rows and starts the cursor again; the job's passes then keep the same tables
    with desk.hub.pool.connection() as connection:
        deleted = projection.reset(connection, desk.hub.clock())
    assert deleted == sum(len(rows) for rows in kept.values())
    assert desk.rows("SELECT seq, reached_at FROM hub.report_cursor") == [(0, None)]
    assert all(not rows for rows in _tables(desk).values())
    project(desk)
    assert _tables(desk) == kept


def test_a_move_between_two_topics_of_one_workflow_keeps_the_own_status(desk: Desk) -> None:
    """The hub keeps an own status that is valid in the target topic's workflow (`Place.keeps`); the audit row of the
    move names it, so the projection - and a rebuild from the audit - keeps it too."""
    review = new_id()
    flow = Flow(desk, statuses=[status(review, "inProgress")])
    flow.transitions = [move(new_id(), None, review)]
    flow.saved()
    first, second, third = topic(desk), topic(desk), topic(desk)
    for each in (first, second):
        assert assign(desk, each, flow.id).status_code == 200
    (task,) = in_topic(desk, first, 1)
    assert fields(desk, task, {"status_id": review}).status_code == 200
    assert fields(desk, task, {"topic_id": second}).status_code == 200
    assert desk.rows("SELECT status, status_id::text FROM hub.task WHERE id = %s", task) == [("inProgress", review)]
    project(desk)
    assert desk.rows("SELECT category, status_id::text FROM hub.report_task WHERE task_id = %s", task) == [
        ("inProgress", review)
    ]

    def bands(scope: str) -> dict[str, int]:
        found = desk.rows(
            "SELECT flow FROM hub.report_topic WHERE topic_id = %s AND wg_id = %s ORDER BY bucket DESC LIMIT 1",
            scope,
            str(ALL),
        )
        return dict(found[0][0]) if found else {}

    assert (bands(first), bands(second)) == ({}, {f"inProgress/{review}": 1})
    # a topic on the built-in default workflow: the default status of the category, as the hub stores it
    assert fields(desk, task, {"topic_id": third}).status_code == 200
    project(desk)
    assert desk.rows("SELECT status_id FROM hub.task WHERE id = %s", task) == [(None,)]
    assert (bands(second), bands(third)) == ({}, {"inProgress": 1})
    kept = _tables(desk)
    with desk.hub.pool.connection() as connection, connection.transaction():
        rebuild(connection)
    assert _tables(desk) == kept


def test_a_sub_task_that_follows_its_parent_keeps_its_own_status(desk: Desk) -> None:
    """A sub-task follows its parent to the other topic (the job `workitems.follow`, after the request) and keeps its
    own status there as the hub does (`Place.keeps`); its audit row of the move (`cause` `parent_moved`) names that
    status, so the projection - and a rebuild from the audit - keeps it too."""
    review = new_id()
    flow = Flow(desk, statuses=[status(review, "inProgress")])
    flow.transitions = [move(new_id(), None, review)]
    flow.saved()
    first, second = topic(desk), topic(desk)
    for each in (first, second):
        assert assign(desk, each, flow.id).status_code == 200
    story = task_of(desk, "story")
    assert fields(desk, story, {"topic_id": first}).status_code == 200
    sub = task_of(desk, "subtask", story)
    assert fields(desk, sub, {"status_id": review}).status_code == 200
    assert fields(desk, story, {"topic_id": second}).status_code == 200
    assert followed(desk) == 1
    assert desk.rows("SELECT topic_id::text, status, status_id::text FROM hub.task WHERE id = %s", sub) == [
        (second, "inProgress", review)
    ]
    moved = desk.rows(
        "SELECT detail FROM hub.audit WHERE task_id = %s AND action = 'task.fields' ORDER BY seq DESC LIMIT 1", sub
    )
    assert moved[0][0]["cause"] == "parent_moved"
    assert moved[0][0]["status_id"] == review
    project(desk)
    projected = "SELECT topic_id::text, category, status_id::text FROM hub.report_task WHERE task_id = %s"
    assert desk.rows(projected, sub) == [(second, "inProgress", review)]
    kept = _tables(desk)
    with desk.hub.pool.connection() as connection, connection.transaction():
        rebuild(connection)
    assert _tables(desk) == kept


def test_the_projection_is_no_part_of_the_locked_rebuild() -> None:
    """`agent-hub rebuild-projections` neither locks nor digests nor rebuilds the tables of the reports."""
    assert "reports" not in backup_rebuild.rebuilders()
    tables = {
        "report_cursor",
        "report_task",
        "report_topic",
        "report_sprint_series",
        "report_sprint",
        "report_scope_wg",
        "report_worklog",
    }
    assert tables <= backup_rebuild.NOT_PROJECTED


def test_a_task_of_unknown_status_moves_between_topics_without_a_band() -> None:
    """A task whose create row the job never met has no status yet: entering a topic counts it as created, and no band
    of the cumulative flow, in the topic it leaves or the one it enters."""
    deltas = projection.Deltas()
    old = TaskState(wg_id=WG, topic_id=TOPIC)
    new = TaskState(wg_id=WG, topic_id=OTHER)
    projection.record(deltas, old, new, 0, AT)
    bucket = bucket_of(AT)
    assert deltas.topic[(OTHER, WG)] == {bucket: {projection.CREATED: 1}}
    assert (TOPIC, WG) not in deltas.topic
    assert projection.flow_key(new) is None


def test_a_row_without_a_task_or_workgroup_changes_nothing(desk: Desk) -> None:
    with desk.hub.pool.connection() as connection, connection.transaction():
        projection.apply(
            connection,
            [
                Row(1, AT, "task.fields", None, UUID(new_id()), None, {"points": 1}),
                Row(2, AT, "task.fields", WG, None, None, {"points": 1}),
            ],
        )
        assert connection.execute("SELECT count(*) FROM hub.report_task").fetchone() == (0,)


def test_a_step_ends_at_its_last_applied_row(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """With `APPLY_ROWS` rows read, a step moves the cursor to the last of them, not to the end of its scan."""
    capture(desk)
    capture(desk)
    monkeypatch.setattr(projection, "APPLY_ROWS", 1)
    with desk.hub.pool.connection() as connection:
        after = projection.cursor(connection)[0]
        assert projection.step(connection, desk.hub.clock()) is True
        through = projection.cursor(connection)[0]
        (first,) = connection.execute(
            "SELECT min(seq) FROM hub.audit WHERE seq > %s AND action = ANY(%s::text[]) AND result = 'ok'",
            (after, list(projection.ACTIONS)),
        ).fetchone()
    assert through == first
    project(desk)


def test_a_step_commits_without_waiting_for_the_disk_and_only_itself(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The step's transaction has `synchronous_commit` off; the connection has it on again after the step."""
    seen: list[tuple[Any, ...] | None] = []
    original = projection.apply

    def watched(inner: Any, rows: Any) -> None:
        seen.append(inner.execute("SHOW synchronous_commit").fetchone())
        original(inner, rows)

    capture(desk)
    monkeypatch.setattr(projection, "apply", watched)
    with desk.hub.pool.connection() as connection:
        assert projection.step(connection, desk.hub.clock()) is True
        assert connection.execute("SHOW synchronous_commit").fetchone() == ("on",)
    assert seen == [("off",)]
    project(desk)


@pytest.mark.parametrize("action", ["sprint.start", "sprint.complete"])
def test_a_sprint_row_without_a_target_changes_nothing(desk: Desk, action: str) -> None:
    with desk.hub.pool.connection() as connection, connection.transaction():
        projection.apply(connection, [Row(1, AT, action, None, None, None, {})])
        assert connection.execute("SELECT count(*) FROM hub.report_sprint").fetchone() == (0,)
