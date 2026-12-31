"""U-HUB-models (#4724): the hub measures a start without a decision (`agent_hub.sessions.start_figures`) and a queue of
access decisions that stands still (`agent_hub.models.pending_figures`), and its textfile names both."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.models import access, pending, pending_figures
from agent_hub.models.pending_figures import Progress
from agent_hub.sessions import first_start, start_figures
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.start_figures import ALARM_SECONDS, ORDER, PLACEMENT, State
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_occasions import _placed

AT = datetime.fromisoformat("2026-12-31T10:00:00+00:00")


def _later(seconds: float) -> datetime:
    return AT + timedelta(seconds=seconds)


def test_the_longest_wait_of_the_last_minutes_is_named() -> None:
    """A start that was repaired between two writes of the textfile still reaches the alert rule."""
    state = State()
    assert state.worst(AT) == {ORDER: 0.0, PLACEMENT: 0.0}
    state.keep(AT, {ORDER: _later(-12), PLACEMENT: None})
    state.keep(_later(5), {ORDER: None, PLACEMENT: _later(3)})
    assert state.worst(_later(60)) == {ORDER: 12.0, PLACEMENT: 2.0}
    assert start_figures.lines(state, _later(60))[2:] == [
        'agent_hub_start_undecided_seconds{kind="order"} 12.0',
        'agent_hub_start_undecided_seconds{kind="placement"} 2.0',
    ]
    assert state.worst(_later(ALARM_SECONDS + 6)) == {ORDER: 0.0, PLACEMENT: 0.0}


def test_the_queue_stands_still_while_rows_are_due_and_none_is_closed() -> None:
    progress = Progress()
    assert progress.still(0, AT) == 0
    assert progress.still(5, _later(60)) == 0  # the first look that finds rows
    assert progress.still(9, _later(120)) == 60
    progress.closed()
    assert progress.still(9, _later(180)) == 0
    assert progress.still(9, _later(400)) == 220
    assert progress.still(0, _later(460)) == 0
    assert progress.still(1, _later(520)) == 0


def _waiting(keys: Keys, reason: str | None) -> str:
    """A main session without a device whose task names `reason`."""
    session, _task = _placed(keys)
    keys.execute("DELETE FROM hub.session_access WHERE session_id = %s", session)
    keys.execute(
        "UPDATE hub.session SET device_id = NULL, state = 'requested', created_at = %s WHERE id = %s",
        keys.hub.clock() - timedelta(seconds=20),
        session,
    )
    keys.execute(
        "UPDATE hub.task SET state = 'scheduling', state_reason = %s"
        " WHERE id = (SELECT task_id FROM hub.session WHERE id = %s)",
        reason,
        session,
    )
    return session


@pytest.mark.parametrize(("reason", "waited"), [(None, 20.0), ("capacity_exhausted", 0.0)])
def test_a_main_session_nobody_judged_counts_and_one_with_a_reason_does_not(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, reason: str | None, waited: float
) -> None:
    monkeypatch.setattr(start_figures, "STATE", State())
    _waiting(keys, reason)
    first_start.run(keys.hub)
    assert start_figures.STATE.worst(keys.hub.clock()) == {ORDER: 0.0, PLACEMENT: waited}


def test_a_drain_tells_that_the_queue_moves(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """Due rows without a drain stand still, also while a device reports on them again; a drain that closes one moves
    the queue, and a row that waits for its next try is not due."""
    progress = Progress()
    monkeypatch.setattr(pending, "PROGRESS", progress)
    session = UUID(_placed(keys)[0])

    def reported() -> None:
        with keys.hub.pool.connection() as connection, connection.transaction():
            pending.sessions(connection, Effects(), [session], access.OBSERVATION, keys.hub.clock())

    def figures() -> list[str]:
        with keys.hub.pool.connection() as connection:
            lines = pending_figures.lines(connection, progress, keys.hub.clock())
        return [line.rsplit(" ", 1)[1] for line in lines if not line.startswith("#")]

    reported()
    assert figures() == ["1", "0.0", "0.0"]
    keys.hub.clock.advance(200)
    reported()
    assert figures() == ["1", "0.0", "200.0"]

    def refused(*_args: Any, **_options: Any) -> bool:
        raise RuntimeError("the hub's own state")

    with monkeypatch.context() as patch:
        patch.setattr(access, "changes", refused)
        pending.drain(keys.hub)
    assert figures() == ["0", "0.0", "0.0"]
    reported()
    pending.drain(keys.hub)
    reported()
    assert figures() == ["1", "0.0", "0.0"]
