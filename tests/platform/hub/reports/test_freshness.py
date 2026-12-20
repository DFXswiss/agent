"""U-HUB-reports (ADR-906 section 7; work package WM-12): what a reader sees while the job catches up or rebuilds, and
that the job, a second job and `agent-hub reports-reset` at once leave the tables as one of them alone would.

While the job has not reached the head of the audit chain the answers say so: `current` is false, and after a reset
`projected_at` is null until the job stood at the head again - no figure of a projection that is behind is presented
as complete.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest

from agent_hub.reports import projection
from tests.platform.hub.reports.support import created, project, report
from tests.platform.hub.sprints.support import get, in_topic, ok, topic
from tests.platform.hub.tasks.support import Desk

DAY: dict[str, Any] = {"from": "2026-11-21", "to": "2026-11-21"}


def _created(desk: Desk, topic_id: str) -> dict[str, Any]:
    """The answer as it is now, without a pass of the job first."""
    return dict(ok(get(desk, f"/topics/{topic_id}/reports/created-resolved", **DAY))["report"])


def _tables(desk: Desk) -> dict[str, list[Any]]:
    return {
        table: desk.rows(f"SELECT * FROM hub.{table} ORDER BY 1, 2")
        for table in ("report_task", "report_topic", "report_sprint_series", "report_sprint", "report_scope_wg")
    }


def test_current_while_at_the_head_and_not_while_behind(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    main = topic(desk)
    in_topic(desk, main, 3)
    before = _created(desk, main)
    assert (before["projected_at"], before["current"]) == (None, False)
    assert before["figures"] == {"created": 0, "resolved": 0, "net": 0}
    found = created(desk, main, **DAY)  # after the job's passes
    assert found["current"] is True
    assert found["projected_at"] == "2026-11-21T12:00:00.123Z"
    assert found["figures"] == {"created": 3, "resolved": 0, "net": 3}
    # the reset: nothing projected, no time it stood at the head
    with desk.hub.pool.connection() as connection:
        projection.reset(connection, desk.hub.clock())
    reset = _created(desk, main)
    assert (reset["projected_at"], reset["current"], reset["figures"]) == (
        None,
        False,
        {"created": 0, "resolved": 0, "net": 0},
    )
    # one step of a few rows: behind the head, so not current, and still no time at the head
    monkeypatch.setattr(projection, "SCAN_ROWS", 3)
    with desk.hub.pool.connection() as connection:
        assert projection.step(connection, desk.hub.clock()) is True
    partial = _created(desk, main)
    assert (partial["projected_at"], partial["current"]) == (None, False)
    monkeypatch.setattr(projection, "SCAN_ROWS", 5000)
    again = created(desk, main, **DAY)
    assert (again["current"], again["figures"]) == (True, {"created": 3, "resolved": 0, "net": 3})
    # behind again after it stood at the head: the time it stood there stays, and the answer is not current
    desk.hub.clock.advance(60)
    in_topic(desk, main, 3)
    monkeypatch.setattr(projection, "SCAN_ROWS", 1)
    with desk.hub.pool.connection() as connection:
        assert projection.step(connection, desk.hub.clock()) is True
    behind = _created(desk, main)
    assert (behind["projected_at"], behind["current"]) == ("2026-11-21T12:00:00.123Z", False)
    monkeypatch.setattr(projection, "SCAN_ROWS", 5000)
    last = created(desk, main, **DAY)
    assert (last["projected_at"], last["current"]) == ("2026-11-21T12:01:00.123Z", True)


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
        # the reset waits for the step that holds the lock (briefly: the run judges every statement against 100 ms)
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


def test_every_answer_names_its_freshness(desk: Desk) -> None:
    main = topic(desk)
    found = report(desk, f"/topics/{main}/reports/cumulative-flow", **DAY)
    assert (found["current"], found["next_from"], found["figures"]) == (True, None, {"open": 0})
