"""The facts of a conversation that no longer fits (ADR-064 section 1a; `agent_hub.contexts.outbox.context_fact`).

The device only reports them - the audit `session.context_fact {fact, at}` its runner carries from the guest, `at` the
time of the guest's record -; the hub stores that time in each fact's column (so the facts keep the guest's order, also
when one push carries several) and its own receive time in `context_fact_received_at`, from which
`agent_hub.sessions.overflow` decides."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from agent_hub.contexts import outbox as handlers
from agent_hub.crypto.encoding import format_time
from agent_hub.sessions import overflow
from agent_hub.sessions.effects import Effects
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.tasks.support import audit_rows

FIRST = "2026-12-10T17:37:00.000Z"
LATER = "2026-12-10T17:37:02.879Z"
LAST = "2026-12-10T17:37:03.000Z"


def fact(checkpoints: Checkpoints, seq: int, session: str | None, value: str, at: str = LATER) -> Any:
    extra = {} if session is None else {"session_id": session}
    return checkpoints.outbox.audit(seq, handlers.CONTEXT_FACT, {"fact": value, "at": at}, **extra)


def stored(checkpoints: Checkpoints, session: str) -> dict[str, Any]:
    names = [*handlers.FACT_COLUMNS.values(), "context_fact_received_at"]
    row = checkpoints.outbox.desk.rows(f"SELECT {', '.join(names)} FROM hub.session WHERE id = %s", session)[0]
    return {name: None if value is None else format_time(value) for name, value in zip(names, row, strict=True)}


def test_every_fact_of_the_contract_has_its_column() -> None:
    """Each fact the runner may carry (`contracts/audit/session.context_fact.json`, among them `answered`) is stored in
    a column of its own, which `agent_hub.sessions.overflow` reads. Only a new conversation has none: it empties
    them."""
    schema = json.loads((Path(__file__).parents[4] / "contracts/audit/session.context_fact.json").read_text("utf-8"))
    assert {*handlers.FACT_COLUMNS, handlers.RENEWED} == set(schema["properties"]["fact"]["enum"])
    assert handlers.RENEWED not in handlers.FACT_COLUMNS
    assert handlers.FACT_COLUMNS["answered"] == "answered_at"
    assert len(set(handlers.FACT_COLUMNS.values())) == len(handlers.FACT_COLUMNS)


@pytest.mark.parametrize("renewed", [FIRST, LATER, LAST])
@pytest.mark.parametrize("again", [FIRST, LAST])
def test_a_new_conversation_ends_the_former_ones_overflow(checkpoints: Checkpoints, renewed: str, again: str) -> None:
    """A conversation that is too long, then a new one begun in the terminal and no further turn: the hub leaves the
    idle session alone. An overflow of the new conversation counts again. The order of the outbox decides, so neither
    changes when the guest's clock was set back before the new conversation or after it."""
    outbox, desk = checkpoints.outbox, checkpoints.outbox.desk
    _task, session = outbox.session()
    former = ["compaction_started", "compaction_finished", "answered", "turn_finished"]
    items = [fact(checkpoints, seq, session, value, FIRST) for seq, value in enumerate(former, start=1)]
    items += [fact(checkpoints, 5, session, "overflow"), fact(checkpoints, 6, session, "turn_failed")]
    due = f"SELECT {overflow.DUE_SQL} FROM hub.session s WHERE s.id = %s"
    desk.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", session)
    assert {status for _seq, status, _error in outbox.statuses(*items)} == {"ok"}
    assert desk.rows(due, desk.hub.clock(), session) == [(True,)]
    desk.hub.clock.advance(1)
    assert outbox.statuses(fact(checkpoints, 7, session, handlers.RENEWED, renewed)) == [(7, "ok", None)]
    assert desk.rows(due, desk.hub.clock(), session) != [(True,)]
    found = stored(checkpoints, session)
    assert found.pop("context_fact_received_at") == format_time(desk.hub.clock())
    assert set(found.values()) == {None}
    items = [fact(checkpoints, 8, session, "overflow", again), fact(checkpoints, 9, session, "turn_failed", again)]
    assert {status for _seq, status, _error in outbox.statuses(*items)} == {"ok"}
    assert desk.rows(due, desk.hub.clock(), session) == [(True,)]


@pytest.mark.parametrize("program", [None, "codex-app-server"])
@pytest.mark.parametrize("renewed", [None, FIRST, LAST])
@pytest.mark.parametrize("pushes", ["one", "two", "repeated"])
def test_a_suspended_session_is_left_whatever_its_guest_wrote_before(
    checkpoints: Checkpoints, program: str | None, renewed: str | None, pushes: str
) -> None:
    """The pause reaches the hub without a reason, as a pause for credit does when the guest's own record of it was
    read first. However long the grace is over, the session stays suspended, of either agent program: without a new
    conversation, with one the hub learns of only after the pause, also twice, and with one that is stamped before the
    overflow it follows because the guest's clock was set back."""
    outbox, desk = checkpoints.outbox, checkpoints.outbox.desk
    task, session = outbox.session()
    if program is not None:
        desk.execute(
            "INSERT INTO hub.session_combination (session_id, agent_program, provider_family, access_kind, model_id,"
            " created_at) VALUES (%s, %s, 'openai', 'subscription', 'model-1', %s)",
            session,
            program,
            desk.hub.clock(),
        )

    def ended() -> bool:
        with desk.hub.pool.connection() as connection, connection.transaction():
            return overflow.handle(connection, UUID(task), UUID(session), desk.hub.clock(), Effects())

    paused = [
        fact(checkpoints, 1, session, "overflow"),
        outbox.transition(2, session, "idle"),
        fact(checkpoints, 3, session, "turn_failed"),
        outbox.transition(4, session, "suspended"),
    ]
    rest = [] if renewed is None else [fact(checkpoints, seq, session, handlers.RENEWED, renewed) for seq in (5, 6)]
    if pushes == "one":
        assert {status for _seq, status, _error in outbox.statuses(*paused, *rest)} == {"ok"}
    else:
        assert {status for _seq, status, _error in outbox.statuses(*paused)} == {"ok"}
        if pushes == "repeated":
            assert {status for _seq, status, _error in outbox.statuses(*paused)} == {"replayed"}
        desk.hub.clock.advance(overflow.GRACE_SECONDS * 3)
        assert not ended()
        if rest:
            assert {status for _seq, status, _error in outbox.statuses(*rest)} == {"ok"}
    assert stored(checkpoints, session)["overflow_at"] == (LATER if renewed is None else None)
    desk.hub.clock.advance(overflow.GRACE_SECONDS * 3)
    assert not ended()
    found = desk.rows("SELECT state, state_reason FROM hub.session WHERE id = %s", session)
    assert found == [("suspended", None)]


def test_each_fact_stores_the_guests_time_and_the_receive_time(checkpoints: Checkpoints) -> None:
    outbox, desk = checkpoints.outbox, checkpoints.outbox.desk
    _task, session = outbox.session()
    assert set(stored(checkpoints, session).values()) == {None}
    for seq, value in enumerate(handlers.FACT_COLUMNS, start=1):
        assert outbox.statuses(fact(checkpoints, seq, session, value)) == [(seq, "ok", None)]
    found = stored(checkpoints, session)
    assert {found[column] for column in handlers.FACT_COLUMNS.values()} == {LATER}  # the guest's time
    assert found["context_fact_received_at"] == format_time(desk.hub.clock())  # the hub's
    assert [row[3] for row in audit_rows(desk, handlers.CONTEXT_FACT)] == [
        {"fact": value, "at": LATER} for value in handlers.FACT_COLUMNS
    ]
    # a report of an older time that arrives late never replaces the newer one
    outbox.statuses(fact(checkpoints, len(handlers.FACT_COLUMNS) + 1, session, "overflow", FIRST))
    assert stored(checkpoints, session)["overflow_at"] == LATER


def test_one_push_keeps_the_guests_order(checkpoints: Checkpoints) -> None:
    """An older `PostCompact` and a newer overflow with its failed turn in one push: by the receive time all three were
    equal, and the finished compaction hid the overflow for good; by the guest's time the overflow is the newer fact,
    and the session is due once the grace passed."""
    outbox, desk = checkpoints.outbox, checkpoints.outbox.desk
    _task, session = outbox.session()
    items = [
        fact(checkpoints, 1, session, "compaction_finished", FIRST),
        fact(checkpoints, 2, session, "overflow", LATER),
        fact(checkpoints, 3, session, "turn_failed", LAST),
    ]
    assert [status for _seq, status, _error in outbox.statuses(*items)] == ["ok", "ok", "ok"]
    desk.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", session)
    received = desk.hub.clock()  # the push's receive time; `DUE_SQL` takes `now - GRACE_SECONDS`
    due = f"SELECT {overflow.DUE_SQL} FROM hub.session s WHERE s.id = %s"
    assert desk.rows(due, received, session) == [(True,)]  # the grace has passed
    assert desk.rows(due, received - timedelta(seconds=1), session) == [(False,)]  # it counts on the hub's clock


def test_a_fact_without_its_session_is_rejected(checkpoints: Checkpoints) -> None:
    """An unknown fact or one without its time is refused by the contract (`fixtures/audit/session.context_fact`)."""
    outbox = checkpoints.outbox
    _task, own = outbox.session()
    found = outbox.statuses(fact(checkpoints, 1, None, "overflow"))
    assert found[0][1] == "rejected"
    assert set(stored(checkpoints, own).values()) == {None}
