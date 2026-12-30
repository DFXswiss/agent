"""U-HUB-reports (ADR-906 section 7; work package WM-12): what a reader sees while the job catches up or rebuilds, and
that the job, a second job and `agent-hub reports-reset` at once leave the tables as one of them alone would.

While the oldest audit row the job has not applied is over a minute old the answers say so: `current` is false, and
after a reset `projected_at` is null until the job stood at the head again - no figure of a projection that is behind
is presented as complete. While a reset has begun and not ended (the marker `reset_at`) the job writes nothing, so no
delete step of the reset removes a row it projected; a reset stopped before its end is ended by the next one, and a
second reset while one runs is refused.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, cast

import pytest

from agent_hub.reports import projection
from agent_hub.reports.projection import ALL
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.reports.support import created, equals_rebuild, project, report
from tests.platform.hub.sprints.support import act, get, in_topic, ok, planned, scrum, sprint_of, topic
from tests.platform.hub.tasks.support import Desk

DAY: dict[str, Any] = {"from": "2026-11-21", "to": "2026-11-21"}


def _created(desk: Desk, topic_id: str) -> dict[str, Any]:
    """The answer as it is now, without a pass of the job first."""
    return dict(ok(get(desk, f"/topics/{topic_id}/reports/created-resolved", **DAY))["report"])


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


def test_current_while_at_the_head_and_not_while_behind(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    main = topic(desk)
    in_topic(desk, main, 3)
    # before the job's first step: being built, no figures
    before = _created(desk, main)
    assert (before["projected_at"], before["current"], before["rebuilding"]) == (None, False, True)
    assert (before["figures"], before["days"], before["from"]) == (None, [], None)
    found = created(desk, main, **DAY)  # after the job's passes
    assert (found["current"], found["rebuilding"]) == (True, False)
    assert found["projected_at"] == "2026-11-21T12:00:00.123Z"
    assert found["figures"] == {"created": 3, "resolved": 0, "net": 3}
    # the reset: nothing projected, no time it stood at the head - being built again
    with desk.hub.pool.connection() as connection:
        projection.reset(connection, desk.hub.clock())
    reset = _created(desk, main)
    assert (reset["projected_at"], reset["current"], reset["rebuilding"], reset["figures"]) == (None, False, True, None)
    # one step of a few rows: behind the head, so still being built - no partial figure is presented
    monkeypatch.setattr(projection, "SCAN_ROWS", 3)
    with desk.hub.pool.connection() as connection:
        assert projection.step(connection, desk.hub.clock()) is True
    partial = _created(desk, main)
    assert (partial["projected_at"], partial["current"], partial["rebuilding"], partial["days"]) == (
        None,
        False,
        True,
        [],
    )
    monkeypatch.setattr(projection, "SCAN_ROWS", 5000)
    again = created(desk, main, **DAY)
    assert (again["current"], again["rebuilding"], again["figures"]) == (
        True,
        False,
        {"created": 3, "resolved": 0, "net": 3},
    )
    # rows the job has not applied yet, younger than a minute: still current, the time of the last step
    in_topic(desk, main, 3)
    monkeypatch.setattr(projection, "SCAN_ROWS", 1)
    with desk.hub.pool.connection() as connection:
        assert projection.step(connection, desk.hub.clock()) is True
    young = _created(desk, main)
    assert (young["projected_at"], young["current"]) == ("2026-11-21T12:00:00.123Z", True)
    # the oldest of them over a minute old: not current, whatever the step found
    desk.hub.clock.advance(61)
    with desk.hub.pool.connection() as connection:
        assert projection.step(connection, desk.hub.clock()) is True
    behind = _created(desk, main)
    assert (behind["projected_at"], behind["current"]) == ("2026-11-21T12:01:01.123Z", False)
    monkeypatch.setattr(projection, "SCAN_ROWS", 5000)
    last = created(desk, main, **DAY)
    assert (last["projected_at"], last["current"]) == ("2026-11-21T12:01:01.123Z", True)


def test_a_reset_waits_for_a_step_and_a_step_skips_a_reset(desk: Desk) -> None:
    """A step holds `REPORT_LOCK` for its transaction: a reset waits for it, a second step skips; both orders leave the
    tables as the job alone leaves them."""
    main = topic(desk)
    in_topic(desk, main, 2)
    project(desk)
    kept = _tables(desk)
    done = threading.Event()
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (projection.REPORT_LOCK,))

        def reset() -> None:
            with desk.hub.pool.connection() as connection:
                projection.reset(connection, desk.hub.clock())
            done.set()

        runner = threading.Thread(target=reset)
        runner.start()
        # the reset waits for the step that holds the lock (briefly: the run judges every statement against the maximum)
        assert not done.wait(0.03)
        with desk.hub.pool.connection() as connection:
            assert projection.step(connection, desk.hub.clock()) is False  # a second step skips
    runner.join(10)
    assert done.is_set()
    assert all(not rows for rows in _tables(desk).values())
    project(desk)
    assert _tables(desk) == kept
    # a reset while no step runs, then the job: the same tables again
    with desk.hub.pool.connection() as connection:
        projection.reset(connection, desk.hub.clock())
    project(desk)
    assert _tables(desk) == kept


def test_a_reset_deletes_in_bounded_steps_and_the_job_waits_for_its_end(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reset deletes at most `RESET_ROWS` rows per transaction, after the key it reached; a reset stopped half way
    (cursor at `seq` 0, the marker `reset_at` set, rows left) keeps the job from stepping until a reset runs again, then
    the job keeps the same tables."""
    main = topic(desk)
    in_topic(desk, main, 3)
    project(desk)
    kept = _tables(desk)
    total = sum(len(rows) for rows in kept.values())
    monkeypatch.setattr(projection, "RESET_ROWS", 2)
    steps: list[int] = []
    original = projection._delete_step

    def counted(*args: Any) -> Any:
        found = original(*args)
        steps.append(len(found))
        return found

    monkeypatch.setattr(projection, "_delete_step", counted)
    with desk.hub.pool.connection() as connection:
        assert projection.reset(connection, desk.hub.clock()) == total
    assert max(steps) == 2
    assert len(steps) > len(kept)  # tables of more than two rows took several steps
    assert all(not rows for rows in _tables(desk).values())
    project(desk)
    assert _tables(desk) == kept
    # a reset stopped after its first transaction: the marker set, rows left at seq 0, the job does not step
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.report_cursor SET seq = 0, reached_at = NULL, reset_at = stepped_at")
    with desk.hub.pool.connection() as connection:
        assert projection.step(connection, desk.hub.clock()) is False
    assert _tables(desk) == kept
    with desk.hub.pool.connection() as connection:
        projection.reset(connection, desk.hub.clock())
    project(desk)
    assert _tables(desk) == kept


class _Watched:
    """A connection that records, after each statement of the reset, its kind and the transaction's
    `synchronous_commit` (and for the last transaction the position of the write-ahead log)."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.seen: list[tuple[str, str, str]] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def execute(self, query: Any, params: Any = None) -> Any:
        found = self.inner.execute(query, params)
        text = str(query)
        kind = (
            "begin"
            if text.startswith("INSERT INTO hub.report_cursor")
            else "delete"
            if text.startswith("DELETE")
            else "finish"
            if "reset_at = NULL" in text
            else None
        )
        if kind is not None:
            ((setting, written),) = self.inner.execute(
                "SELECT current_setting('synchronous_commit'), pg_current_wal_insert_lsn()::text"
            ).fetchall()
            self.seen.append((kind, setting, written))
        return found


def test_the_reset_begins_and_ends_with_a_durable_commit(desk: Desk) -> None:
    """With `synchronous_commit` off for the session, the reset's first transaction (the marker) and its last one (the
    marker cleared, after every delete step) still commit with it on, so the last commit - and the log before it,
    every delete step - is flushed before `reset` returns and the command answers; the delete steps commit without the
    wait; the session has its own setting again afterwards."""
    main = topic(desk)
    in_topic(desk, main, 3)
    project(desk)
    with desk.hub.pool.connection() as connection:
        connection.execute("SET synchronous_commit = off")
        connection.commit()
        watched = _Watched(connection)
        projection.reset(cast(projection.Connection, watched), desk.hub.clock())
        assert connection.execute("SHOW synchronous_commit").fetchone() == ("off",)
        written = watched.seen[-1][2]
        assert connection.execute("SELECT pg_current_wal_flush_lsn() >= %s::pg_lsn", (written,)).fetchone() == (True,)
        connection.execute("RESET synchronous_commit")
        connection.commit()
    kinds = [kind for kind, _, _ in watched.seen]
    assert (kinds[0], kinds[-1], kinds.count("finish")) == ("begin", "finish", 1)
    assert kinds.count("delete") >= 6  # one or more per derived table
    assert {(kind, setting) for kind, setting, _ in watched.seen} == {
        ("begin", "on"),
        ("delete", "off"),
        ("finish", "on"),
    }
    assert all(not rows for rows in _tables(desk).values())
    assert desk.rows("SELECT seq, reached_at, reset_at FROM hub.report_cursor") == [(0, None, None)]


def _log(desk: Desk, task: str, seconds: int) -> str:
    worklog = new_id()
    body = {
        "worklog_id": worklog,
        "started_at": "2026-11-21T10:00:00.000Z",
        "seconds": seconds,
        "adjust": "set",
        "remaining_seconds": 3600,
    }
    response = desk.scene.writer.browser.post(f"/v1/tasks/{task}/worklogs", json=body)
    assert response.status_code == 200, response.text
    return worklog


def _logged(desk: Desk, sprint: str) -> int:
    found = desk.rows(
        "SELECT logged_seconds FROM hub.report_sprint_series WHERE sprint_id = %s AND wg_id = %s"
        " ORDER BY bucket DESC LIMIT 1",
        sprint,
        str(ALL),
    )
    return int(found[0][0]) if found else 0


@pytest.mark.parametrize("rows", [1, 2, 5000])
def test_the_job_writes_nothing_a_running_reset_deletes(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, rows: int
) -> None:
    """The job tries a step after every delete step of the reset - also once every table is empty, before the reset's
    last delete call (from no key for `report_worklog`, empty at the reset, and after the key of a last batch of
    exactly `RESET_ROWS` rows) - and skips each time while the marker is set, logging it; so no row it projects is
    deleted, and a log projected after the reset and voided later leaves the sprint's logged work at the hub's sum, 0,
    the projection equal to one computed anew from the audit."""
    board, topic_id = scrum(desk, unit="time")
    sprint = sprint_of(desk, board)
    (task,) = in_topic(desk, topic_id, 1)
    planned(desk, task, sprint, estimate_seconds=7200)
    ok(act(desk, sprint, "start", start_date="2026-11-21", end_date="2026-11-27"))
    project(desk)
    assert desk.rows("SELECT count(*) FROM hub.report_worklog") == [(0,)]
    log = _log(desk, task, 1800)  # not projected before the reset
    monkeypatch.setattr(projection, "RESET_ROWS", rows)
    deleting = projection._delete_step
    tried: list[bool] = []

    def beside(*args: Any) -> Any:
        found = deleting(*args)
        with desk.hub.pool.connection() as other:
            tried.append(projection.step(other, desk.hub.clock()))
        return found

    monkeypatch.setattr(projection, "_delete_step", beside)
    with caplog.at_level(logging.WARNING, logger="agent_hub.reports"), desk.hub.pool.connection() as connection:
        projection.reset(connection, desk.hub.clock())
    assert tried
    assert not any(tried)
    assert sum("has not ended" in record.getMessage() for record in caplog.records) == len(tried)
    project(desk)
    assert _logged(desk, sprint) == 1800
    response = desk.scene.writer.browser.post(f"/v1/tasks/{task}/worklogs/{log}/void", json={})
    assert response.status_code == 200, response.text
    project(desk)
    assert _logged(desk, sprint) == 0
    assert equals_rebuild(desk)


def test_a_reset_that_stopped_before_its_end_is_ended_by_the_next(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A reset that ended after its last delete but before `_finish` (its process or the database stopped) leaves the
    marker: the job skips and logs every pass, the answers say `projected_at` null and `current` false, whatever the
    tables hold; the next reset ends it, and the job then keeps what one computed anew from the audit keeps."""
    main = topic(desk)
    in_topic(desk, main, 3)
    project(desk)

    def stopped(_connection: Any) -> None:
        raise RuntimeError("stopped before the end")

    with monkeypatch.context() as patched:
        patched.setattr(projection, "_finish", stopped)
        with desk.hub.pool.connection() as connection, pytest.raises(RuntimeError):
            projection.reset(connection, desk.hub.clock())
    assert all(not rows for rows in _tables(desk).values())
    ((marker,),) = desk.rows("SELECT reset_at FROM hub.report_cursor")
    assert marker is not None
    in_topic(desk, main, 2)
    with caplog.at_level(logging.WARNING, logger="agent_hub.reports"):
        assert project(desk) == 0
        assert project(desk) == 0
    assert sum("has not ended" in record.getMessage() for record in caplog.records) == 2
    found = _created(desk, main)
    assert (found["projected_at"], found["current"]) == (None, False)
    with desk.hub.pool.connection() as connection:
        assert projection.reset(connection, desk.hub.clock()) == 0
    assert desk.rows("SELECT reset_at FROM hub.report_cursor") == [(None,)]
    assert project(desk) > 0
    assert _created(desk, main)["current"] is True
    assert equals_rebuild(desk)


def test_a_second_reset_while_one_runs_is_refused(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two resets at once: the second one, started while the first deletes, is refused (`ResetRunning`) and changes
    nothing; the first ends, the job projects again, and a reset after it runs."""
    main = topic(desk)
    in_topic(desk, main, 3)
    project(desk)
    deleting = projection._delete_step
    refused: list[bool] = []

    def beside(*args: Any) -> Any:
        if not refused:
            with desk.hub.pool.connection() as other:
                with pytest.raises(projection.ResetRunning):
                    projection.reset(other, desk.hub.clock())
                refused.append(True)
        return deleting(*args)

    monkeypatch.setattr(projection, "_delete_step", beside)
    with desk.hub.pool.connection() as connection:
        assert projection.reset(connection, desk.hub.clock()) > 0
    assert refused == [True]
    assert desk.rows("SELECT reset_at FROM hub.report_cursor") == [(None,)]
    project(desk)
    assert equals_rebuild(desk)
    monkeypatch.setattr(projection, "_delete_step", deleting)
    with desk.hub.pool.connection() as connection:
        assert projection.reset(connection, desk.hub.clock()) > 0
    project(desk)
    assert equals_rebuild(desk)


def test_every_answer_names_its_freshness(desk: Desk) -> None:
    main = topic(desk)
    found = report(desk, f"/topics/{main}/reports/cumulative-flow", **DAY)
    assert (found["current"], found["next_from"], found["figures"]) == (True, None, {"open": 0})
