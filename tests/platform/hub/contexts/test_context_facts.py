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
    a column `agent_hub.sessions.overflow` reads, of its own but for a new conversation: it leaves the overflow behind
    as a finished compaction does. Only the two that prove what the runner has read have none (`PROOFS`)."""
    schema = json.loads((Path(__file__).parents[4] / "contracts/audit/session.context_fact.json").read_text("utf-8"))
    assert {*handlers.FACT_COLUMNS, *handlers.PROOFS} == set(schema["properties"]["fact"]["enum"])
    assert not handlers.PROOFS & set(handlers.FACT_COLUMNS)
    assert handlers.FACT_COLUMNS["answered"] == "answered_at"
    assert len(set(handlers.FACT_COLUMNS.values())) == len(handlers.FACT_COLUMNS) - 1
    assert handlers.FACT_COLUMNS["conversation_renewed"] == handlers.FACT_COLUMNS["compaction_finished"]


def test_a_new_conversation_ends_the_former_ones_overflow(checkpoints: Checkpoints) -> None:
    """A conversation that is too long, then a new one begun in the terminal and no further turn: the hub leaves the
    session alone, also when the facts come in one push. An overflow of the new conversation counts again."""
    outbox, desk = checkpoints.outbox, checkpoints.outbox.desk
    _task, session = outbox.session()
    items = [
        fact(checkpoints, 1, session, "overflow", FIRST),
        fact(checkpoints, 2, session, "turn_failed", FIRST),
        fact(checkpoints, 3, session, "conversation_renewed", LATER),
    ]
    due = f"SELECT {overflow.DUE_SQL} FROM hub.session s WHERE s.id = %s"
    desk.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", session)
    assert [status for _seq, status, _error in outbox.statuses(*items[:2])] == ["ok", "ok"]
    assert desk.rows(due, desk.hub.clock(), session) == [(True,)]
    assert [status for _seq, status, _error in outbox.statuses(items[2])] == ["ok"]
    assert desk.rows(due, desk.hub.clock(), session) == [(False,)]
    again = [fact(checkpoints, 4, session, "overflow", LAST), fact(checkpoints, 5, session, "turn_failed", LAST)]
    assert [status for _seq, status, _error in outbox.statuses(*again)] == ["ok", "ok"]
    assert desk.rows(due, desk.hub.clock(), session) == [(True,)]


@pytest.mark.parametrize("program", [None, "codex-app-server"])
@pytest.mark.parametrize("renewed", [False, True])
@pytest.mark.parametrize("pushes", ["one", "two", "repeated"])
def test_a_pass_between_the_suspension_and_what_the_guest_wrote_before_it_ends_nothing(
    checkpoints: Checkpoints, program: str | None, renewed: bool, pushes: str
) -> None:
    """The runner reports its pause before it reads the guest's journal. A pass of the job that runs before the rest
    arrives leaves the session alone, however long the grace is over. Then a new conversation ends the overflow, twice
    without harm, and without one the proof that the journal is read ends the session - of either agent program, and
    the same when a push is repeated or brings everything at once."""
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
        fact(checkpoints, 1, session, "overflow", FIRST),
        fact(checkpoints, 2, session, handlers.RENEWAL_WATCHED, FIRST),
        outbox.transition(3, session, "idle"),
        fact(checkpoints, 4, session, "turn_failed", FIRST),
        outbox.transition(5, session, "suspended"),
    ]
    values = [("conversation_renewed", LATER)] * 2 if renewed else []
    values += [(handlers.SUSPENSION_READ, LAST)]
    rest = [fact(checkpoints, seq, session, value, at) for seq, (value, at) in enumerate(values, start=6)]
    if pushes == "one":
        assert {status for _seq, status, _error in outbox.statuses(*paused, *rest)} == {"ok"}
    else:
        assert {status for _seq, status, _error in outbox.statuses(*paused)} == {"ok"}
        if pushes == "repeated":
            assert {status for _seq, status, _error in outbox.statuses(*paused)} == {"replayed"}
        desk.hub.clock.advance(overflow.GRACE_SECONDS * 3)
        assert not ended()
        assert desk.rows("SELECT state FROM hub.session WHERE id = %s", session) == [("suspended",)]
        assert {status for _seq, status, _error in outbox.statuses(*rest)} == {"ok"}
    assert stored(checkpoints, session)["compaction_finished_at"] == (LATER if renewed else None)
    desk.hub.clock.advance(overflow.GRACE_SECONDS)
    assert ended() is not renewed
    found = desk.rows("SELECT state, state_reason FROM hub.session WHERE id = %s", session)
    assert found == [("suspended", None) if renewed else ("failed", "context_overflow")]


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


def test_the_mark_of_an_overflow_proves_it_by_its_audit_row_alone(checkpoints: Checkpoints) -> None:
    """`renewal_watched` changes no column and no grace; its stored row proves exactly the overflow of its time. An
    overflow without one - of an older runner, or after an older hub rejected the mark - stays unproven, and so does a
    newer overflow after a proven one. `suspension_read` changes none either."""
    outbox, desk = checkpoints.outbox, checkpoints.outbox.desk
    _task, session = outbox.session()

    def proven() -> bool:
        with desk.hub.pool.connection() as connection:
            return overflow._proven(connection, [UUID(session)]) == {UUID(session)}

    assert [status for _seq, status, _error in outbox.statuses(fact(checkpoints, 1, session, "overflow", FIRST))] == [
        "ok"
    ]
    before = stored(checkpoints, session)
    outbox.ok(outbox.transition(2, session, "idle"), outbox.transition(3, session, "suspended"))
    assert outbox.statuses(fact(checkpoints, 4, session, handlers.SUSPENSION_READ, FIRST)) == [(4, "ok", None)]
    assert stored(checkpoints, session) == before
    assert not proven()
    desk.hub.clock.advance(1)
    assert outbox.statuses(fact(checkpoints, 5, session, handlers.RENEWAL_WATCHED, FIRST)) == [(5, "ok", None)]
    assert stored(checkpoints, session) == before
    assert proven()
    outbox.statuses(fact(checkpoints, 6, session, "overflow", LATER))
    assert not proven()
    outbox.statuses(fact(checkpoints, 7, session, handlers.RENEWAL_WATCHED, LATER))
    assert proven()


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
