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
from tests.platform.hub.reports.support import later, project
from tests.platform.hub.sprints.support import act, capture, fields, in_topic, ok, planned, scrum, sprint_of
from tests.platform.hub.tasks.support import Desk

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
    edited = changed(unknown, _row("task.worklog", seconds=900, replaced_seconds=600, remaining_after=None))
    assert (edited[0].remaining_seconds, edited[1]) == (None, 300)
    voided = changed(unknown, _row("task.worklog_void", seconds=600, remaining_after=1800))
    assert (voided[0].remaining_seconds, voided[1]) == (1800, -600)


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
    return {
        table: desk.rows(f"SELECT * FROM hub.{table} ORDER BY 1, 2")
        for table in ("report_task", "report_topic", "report_sprint_series", "report_sprint", "report_scope_wg")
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
        applied = projection.rebuild(connection)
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
