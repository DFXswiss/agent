"""U-HUB-models (#4724): the hub measures a start without a decision (`agent_hub.sessions.start_figures`) and a queue of
access decisions that stands still (`agent_hub.models.pending_figures`), and its textfile names both."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.alerts.rules import RULES
from agent_hub.models import access, pending, pending_figures
from agent_hub.models.pending_figures import Progress
from agent_hub.scheduler.reschedule import reschedule
from agent_hub.sessions import first_start, start_figures
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.start_figures import ALARM_SECONDS, ORDER, PLACEMENT, State
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _session
from tests.platform.hub.models.test_occasions import _placed

AT = datetime.fromisoformat("2026-12-31T10:00:00+00:00")


def _later(seconds: float) -> datetime:
    return AT + timedelta(seconds=seconds)


def _values(state: State, seconds: float) -> dict[str, float]:
    """What the textfile names `seconds` after `AT`: the kinds, and the age of the measurement as `age`."""
    found = [line.rsplit(" ", 1) for line in start_figures.lines(state, _later(seconds)) if not line.startswith("#")]
    names = {"agent_hub_start_measured_age_seconds": "age"}
    names |= {f'agent_hub_start_undecided_seconds{{kind="{kind}"}}': kind for kind in start_figures.KINDS}
    return {names[name]: float(value) for name, value in found}


def test_the_longest_wait_of_the_last_minutes_is_named() -> None:
    """A start that was repaired between two writes of the textfile still reaches the alert rule."""
    state = State()
    state.keep(AT, {ORDER: _later(-12), PLACEMENT: None})
    state.keep(_later(5), {ORDER: None, PLACEMENT: _later(3)})
    assert state.worst(_later(60)) == {ORDER: 12.0, PLACEMENT: 2.0}
    assert _values(state, 60) == {"order": 12.0, "placement": 2.0, "age": 55.0}
    state.keep(_later(ALARM_SECONDS + 6), {ORDER: None, PLACEMENT: None})
    assert state.worst(_later(ALARM_SECONDS + 6)) == {ORDER: 0.0, PLACEMENT: 0.0}


def test_a_hub_that_does_not_measure_names_no_0_but_the_age_of_its_newest_measurement() -> None:
    """#5159: nobody knows of the waits of a hub whose job stands still, so it names none. A wait somebody decided
    lately is still named, and it is no measurement."""
    state = State()
    assert _values(state, 0) == {}
    state.keep(AT, {ORDER: None, PLACEMENT: None})
    assert _values(state, ALARM_SECONDS) == {"order": 0.0, "placement": 0.0, "age": float(ALARM_SECONDS)}
    assert _values(state, ALARM_SECONDS + 1) == {"age": ALARM_SECONDS + 1.0}
    state.decided(PLACEMENT, _later(ALARM_SECONDS), _later(ALARM_SECONDS + 15))
    assert _values(state, ALARM_SECONDS + 15) == {"placement": 15.0, "age": ALARM_SECONDS + 15.0}
    [rule] = [found for found in RULES if found.id == "agent-hub-start-unmeasured"]
    assert rule.threshold < ALARM_SECONDS  # it fires while the kinds are still named


def test_a_wait_that_ends_between_two_looks_is_named_with_its_whole_length() -> None:
    """#5159: the job looks every 5 s, so a start that waited 11 s was seen at 4 s and at 9 s."""
    state = State()
    for look in (4, 9, 14):
        state.keep(_later(look), {ORDER: None, PLACEMENT: AT if look < 11 else None})
        if look == 9:
            assert state.worst(_later(look)) == {ORDER: 0.0, PLACEMENT: 9.0}
            state.decided(PLACEMENT, AT, _later(11))
    assert state.worst(_later(60)) == {ORDER: 0.0, PLACEMENT: 11.0}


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
    session = _session(keys)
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


def test_the_scheduler_names_the_whole_wait_of_a_start_it_decides(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """#5159: also when no look of the job fell on the start, and once: a session that names why it waits is decided."""
    monkeypatch.setattr(start_figures, "STATE", State())
    first_start.run(keys.hub)
    session = _waiting(keys, None)
    [(wg,)] = keys.rows("SELECT wg_id FROM hub.session WHERE id = %s", session)
    reschedule(keys.hub.app.state.hub, [wg])
    assert start_figures.STATE.worst(keys.hub.clock()) == {ORDER: 0.0, PLACEMENT: 20.0}
    keys.hub.clock.advance(10)
    reschedule(keys.hub.app.state.hub, [wg])
    assert start_figures.STATE.worst(keys.hub.clock()) == {ORDER: 0.0, PLACEMENT: 20.0}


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
