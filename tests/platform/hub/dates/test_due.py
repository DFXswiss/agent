"""U-HUB-due (ADR-906 section 9 and section 12, invariant 15; work package WM-09): the one job `dates.due` that finds
the tasks whose due day is reached - the UTC day of the hub's clock -, tells the assignee `task.due` once, records the
event for the rules and audits it; exactly once per task and due day also under two runs at once and after a run that
ended with a crash, bounded per run, never for a task the assignee cannot read, never on the wrong day, and nothing at
all while the feature is off."""

from __future__ import annotations

import threading
from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.dates import due, jobs
from agent_hub.features import WORK_MANAGEMENT, Switches
from agent_hub.jobs.runner import Job
from agent_hub.notifications import work
from tests.platform.hub.dates.support import capture, dates, fields, ok, set_clock
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.watchers.support import access, audits

ON = Switches("local", frozenset({WORK_MANAGEMENT}))
OFF = Switches("stg", frozenset())
TODAY = "2026-11-21"


def _context(desk: Desk, switches: Switches = ON) -> Any:
    return SimpleNamespace(pool=desk.hub.pool, clock=desk.hub.clock, config=SimpleNamespace(features=switches))


def _task(desk: Desk, due_date: str, assignee: Any = None) -> str:
    task = capture(desk)
    body: dict[str, Any] = {"due_date": due_date}
    if assignee is not None:
        body["assignee_id"] = assignee.id
    ok(fields(desk, task, body))
    return task


def _recorded(desk: Desk, task: str) -> list[date]:
    return [row[0] for row in desk.rows("SELECT day FROM hub.task_due_day WHERE task_id = %s ORDER BY day", task)]


def _due_rows(desk: Desk, user: Any) -> list[tuple[str, str]]:
    found = desk.rows(
        "SELECT task_id::text, ref FROM hub.notification WHERE recipient_id = %s AND kind = 'task.due' ORDER BY id",
        user.id,
    )
    return [(row[0], row[1]) for row in found]


def test_the_job_is_registered_once() -> None:
    (job,) = jobs.JOBS
    assert isinstance(job, Job)
    assert job.name == "dates.due"
    assert job.interval_seconds == due.INTERVAL_SECONDS
    assert job.run is due.run


def test_a_due_day_is_told_to_the_assignee_recorded_and_audited_once(desk: Desk) -> None:
    scene = desk.scene
    set_clock(desk, "2026-11-21T00:00:01.000Z")
    task = _task(desk, TODAY, scene.reader)
    assert due.run(_context(desk)) == 1
    assert _recorded(desk, task) == [date(2026, 11, 21)]
    assert _due_rows(desk, scene.reader) == [(task, TODAY)]
    assert [detail for _actor, detail in audits_of(desk, task)] == [{"day": TODAY, "notified": 1}]
    # the API names the kind with its day and opens the task
    listed = ok(scene.reader.browser.get("/v1/notifications"))["notifications"]
    (row,) = [item for item in listed if item["kind"] == "task.due"]
    assert (row["ref"], row["detail"], row["target"]["kind"]) == (TODAY, {"day": TODAY}, "task")
    # a later run of the same day changes nothing
    set_clock(desk, "2026-11-21T23:59:59.999Z")
    assert due.run(_context(desk)) == 0
    assert _due_rows(desk, scene.reader) == [(task, TODAY)]
    assert len(audits_of(desk, task)) == 1


def audits_of(desk: Desk, task: str) -> list[tuple[str, dict[str, Any]]]:
    from tests.platform.hub.whiteboards.support import Board  # noqa: PLC0415 - `audits` reads the scene of a board

    return audits(Board(desk.scene, desk.scene.writer, desk.wg), task, "task.due")


def test_only_the_utc_day_counts_never_a_day_before_or_after(desk: Desk) -> None:
    scene = desk.scene
    set_clock(desk, "2026-11-21T12:00:00.123Z")
    yesterday = _task(desk, "2026-11-20", scene.reader)
    tomorrow = _task(desk, "2026-11-22", scene.reader)
    plain = capture(desk)
    assert due.run(_context(desk)) == 0
    assert _recorded(desk, yesterday) == _recorded(desk, tomorrow) == _recorded(desk, plain) == []
    # the next UTC day reaches `tomorrow`, and `yesterday` is not told late
    set_clock(desk, "2026-11-22T00:00:00.000Z")
    assert due.run(_context(desk)) == 1
    assert _recorded(desk, tomorrow) == [date(2026, 11, 22)]
    assert _recorded(desk, yesterday) == []


def test_the_due_date_moved_to_today_is_told_on_the_next_run_and_a_new_due_day_again(desk: Desk) -> None:
    scene = desk.scene
    set_clock(desk, "2026-11-21T12:00:00.123Z")
    task = _task(desk, "2026-11-25", scene.reader)
    assert due.run(_context(desk)) == 0
    ok(dates(desk, task, due_date=TODAY))
    assert due.run(_context(desk)) == 1
    # moved away and back the same day: told once that day
    ok(dates(desk, task, due_date="2026-11-22"))
    ok(dates(desk, task, due_date=TODAY))
    assert due.run(_context(desk)) == 0
    ok(dates(desk, task, due_date="2026-11-22"))
    set_clock(desk, "2026-11-22T00:00:00.000Z")
    assert due.run(_context(desk)) == 1
    assert _recorded(desk, task) == [date(2026, 11, 21), date(2026, 11, 22)]
    assert _due_rows(desk, scene.reader) == [(task, TODAY), (task, "2026-11-22")]


def test_who_is_told(desk: Desk) -> None:
    scene = desk.scene
    set_clock(desk, "2026-11-21T12:00:00.123Z")
    nobody = _task(desk, TODAY)
    own = _task(desk, TODAY, scene.writer)  # the writer wrote the date: a job acts for nobody, so the writer is told
    lost = _task(desk, TODAY, scene.reader)
    quiet = _task(desk, TODAY, scene.admin)
    done = _task(desk, TODAY, scene.reader)
    ok(fields(desk, done, {"status": "completed"}))
    from tests.platform.hub.whiteboards.support import Board  # noqa: PLC0415 - `access` reads the scene of a board

    access(Board(scene, scene.writer, desk.wg), scene.reader, revoked=True)
    settings = {"model_access": "auto", "model_id": None, "locale": "en", "work_notifications": {"due": False}}
    ok(scene.admin.browser.put("/v1/me/settings", json=settings))
    assert due.run(_context(desk)) == 4
    for task in (nobody, own, lost, quiet):
        assert _recorded(desk, task) == [date(2026, 11, 21)]
    assert _recorded(desk, done) == []
    assert _due_rows(desk, scene.writer) == [(own, TODAY)]
    assert _due_rows(desk, scene.reader) == []
    assert _due_rows(desk, scene.admin) == []
    notified = {
        task: [detail["notified"] for _actor, detail in audits_of(desk, task)] for task in (nobody, own, lost, quiet)
    }
    assert notified == {nobody: [0], own: [1], lost: [0], quiet: [0]}


def test_switched_off_the_job_does_nothing(desk: Desk) -> None:
    scene = desk.scene
    set_clock(desk, "2026-11-21T12:00:00.123Z")
    task = _task(desk, TODAY, scene.reader)
    assert due.run(_context(desk, OFF)) == 0
    assert _recorded(desk, task) == []
    assert _due_rows(desk, scene.reader) == []
    assert audits_of(desk, task) == []


def test_a_run_is_bounded_and_the_rest_waits_for_the_next(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    set_clock(desk, "2026-11-21T12:00:00.123Z")
    tasks = [_task(desk, TODAY) for _ in range(7)]
    monkeypatch.setattr(due, "BATCH", 2)
    monkeypatch.setattr(due, "PASS_STEPS", 2)
    assert due.run(_context(desk)) == 4
    assert due.run(_context(desk)) == 3
    assert due.run(_context(desk)) == 0
    assert all(_recorded(desk, task) == [date(2026, 11, 21)] for task in tasks)


def test_two_runs_at_once_tell_every_task_once(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The first run holds its inserted rows uncommitted until the second has started its insert, which waits on the
    key of the first one's rows (read from `pg_stat_activity`, `lock_waits`, not a barrier that timed out after 3 s
    and made the wait a hub statement over the budget); then the first commits and the second inserts nothing."""
    scene = desk.scene
    set_clock(desk, "2026-11-21T12:00:00.123Z")
    tasks = [_task(desk, TODAY, scene.reader) for _ in range(5)]
    arrived: list[None] = []
    arriving = threading.Lock()
    original = work.notify

    def slow(*args: Any, **kwargs: Any) -> Any:
        with arriving:
            arrived.append(None)
            first = len(arrived) == 1
        if first:  # both runs have selected the same tasks before either commits: the second waits for the first
            until_waiting(desk.hub.pool, what="the second run's insert")
        return original(*args, **kwargs)

    monkeypatch.setattr(work, "notify", slow)
    results: list[int] = []
    runners = [threading.Thread(target=lambda: results.append(due.run(_context(desk)))) for _ in range(2)]
    for runner in runners:
        runner.start()
    for runner in runners:
        runner.join(60)
    assert sorted(results) == [0, 5]
    assert sorted(task for task, _day in _due_rows(desk, scene.reader)) == sorted(tasks)
    assert all(len(audits_of(desk, task)) == 1 for task in tasks)


def test_a_run_that_ends_with_a_crash_leaves_nothing_and_the_next_does_it(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = desk.scene
    set_clock(desk, "2026-11-21T12:00:00.123Z")
    task = _task(desk, TODAY, scene.reader)

    def crash(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("the process ended")

    with monkeypatch.context() as patch:
        patch.setattr(due, "append_audits", crash)
        with pytest.raises(RuntimeError):
            due.run(_context(desk))
    assert _recorded(desk, task) == []
    assert _due_rows(desk, scene.reader) == []
    assert due.run(_context(desk)) == 1
    assert _due_rows(desk, scene.reader) == [(task, TODAY)]


def test_the_kind_splits_only_a_day() -> None:
    from agent_hub.dates import notification_kinds  # noqa: PLC0415

    (entry,) = notification_kinds.KINDS.values()
    assert (entry.preference, entry.collapse) == ("due", False)
    assert entry.detail("2026-11-21") == {"day": "2026-11-21"}
    for other in (None, "", "2026-02-31", "1899-12-31", "2026-11-21T00:00:00.000Z", ":2026-11-21"):
        assert entry.detail(other) is None


def test_the_day_is_the_utc_day_of_the_clock() -> None:
    from datetime import UTC, datetime, timedelta, timezone  # noqa: PLC0415

    assert due.today(datetime(2026, 11, 21, 23, 59, 59, tzinfo=UTC)) == date(2026, 11, 21)
    assert due.today(datetime(2026, 11, 22, 1, 0, tzinfo=timezone(timedelta(hours=2)))) == date(2026, 11, 21)
