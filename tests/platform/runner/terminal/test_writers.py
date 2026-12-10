"""U-RUN-terminal: the people attached to write into a session's pane (KONZEPT E-71, ADR-636 point 5;
`agent_runner.terminal.attached.writing`, `writer`, `agent_runner.terminal.requests._writer`).

A connection the hub paired with `write` counts its verified requester as a writer while it runs; a reader never
counts. `writer` names the one person attached to write now or within `GRACE_SECONDS`, else nobody - the person the
audit names for a typed turn (`credentials.acting.prompt_accepted`, through the journal in
`operations/test_acting.py`).
"""

from __future__ import annotations

import contextlib

import pytest

from agent_runner.terminal import attached, requests

SESSION = "01930005-0000-7000-8000-000000000001"
OTHER = "01930005-0000-7000-8000-000000000002"
BOB = "01930005-0000-7000-8000-0000000000b0"
CAROL = "01930005-0000-7000-8000-0000000000c0"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    found = Clock()
    monkeypatch.setattr(attached, "CLOCK", found)
    return found


def test_one_writer_is_named_while_attached_and_for_a_grace_after(clock: Clock) -> None:
    assert attached.writer(SESSION) is None
    with attached.writing(SESSION, BOB):
        assert attached.writer(SESSION) == BOB
        with attached.writing(SESSION, BOB):  # a second window of bob: still one person
            assert attached.writer(SESSION) == BOB
        assert attached.writer(SESSION) == BOB  # one of bob's windows is still open
        assert attached.LEFT == {}
        assert attached.writer(OTHER) is None  # per session
    assert attached.WRITERS == {}
    assert attached.LEFT == {SESSION: {BOB: 1000.0}}
    clock.now += attached.GRACE_SECONDS
    assert attached.writer(SESSION) == BOB  # the journal may come a moment after the keys
    clock.now += 1
    assert attached.writer(SESSION) is None
    assert attached.LEFT == {}


def test_two_writers_name_nobody_until_one_is_gone_long_enough(clock: Clock) -> None:
    with attached.writing(SESSION, BOB):
        with attached.writing(SESSION, CAROL):
            assert attached.writer(SESSION) is None
        assert attached.writer(SESSION) is None  # carol left a moment ago: she may have typed it
        clock.now += attached.GRACE_SECONDS + 1
        assert attached.writer(SESSION) == BOB
        assert SESSION not in attached.LEFT
    with attached.writing(OTHER, CAROL):
        assert attached.writer(SESSION) == BOB  # bob left a moment ago, carol writes elsewhere
        assert attached.writer(OTHER) == CAROL


def test_a_writer_that_fails_is_counted_out_all_the_same(clock: Clock) -> None:
    with contextlib.suppress(RuntimeError), attached.writing(SESSION, BOB):
        raise RuntimeError("the connection broke")
    assert attached.WRITERS == {}
    assert attached.LEFT == {SESSION: {BOB: 1000.0}}


def test_an_ended_session_forgets_the_writers_who_left_it(clock: Clock) -> None:
    """Review 2 at 7096cef: `writer` alone empties `LEFT`, and an ended session never calls it again."""
    with attached.writing(SESSION, BOB):
        pass
    with attached.writing(OTHER, CAROL):
        attached.forget([SESSION, OTHER])
        assert attached.LEFT == {}  # bob left the ended session; carol still writes in the other
        assert attached.writer(OTHER) == CAROL


def test_only_a_connection_paired_with_write_counts_its_person(clock: Clock) -> None:
    with requests._writer(SESSION, "read", BOB):
        assert attached.writer(SESSION) is None
        assert attached.WRITERS == {}
    with requests._writer(SESSION, "write", BOB):
        assert attached.writer(SESSION) == BOB
