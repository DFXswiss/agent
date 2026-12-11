"""The facts of a conversation that no longer fits (ADR-064 section 1a; `agent_hub.contexts.outbox.context_fact`).

The device only reports them - the audit `session.context_fact {fact}` its runner carries from the guest -; the hub
stores the push's receive time of each on the session row, from which `agent_hub.sessions.overflow` decides."""

from __future__ import annotations

from typing import Any

from agent_hub.contexts import outbox as handlers
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.tasks.support import audit_rows


def fact(checkpoints: Checkpoints, seq: int, session: str | None, value: str) -> Any:
    extra = {} if session is None else {"session_id": session}
    return checkpoints.outbox.audit(seq, handlers.CONTEXT_FACT, {"fact": value}, **extra)


def columns(checkpoints: Checkpoints, session: str) -> dict[str, bool]:
    names = list(handlers.FACT_COLUMNS.values())
    row = checkpoints.outbox.desk.rows(
        f"SELECT {', '.join(f'{name} IS NOT NULL' for name in names)} FROM hub.session WHERE id = %s", session
    )[0]
    return dict(zip(names, row, strict=True))


def test_each_fact_sets_its_column_with_the_receive_time(checkpoints: Checkpoints) -> None:
    outbox, desk = checkpoints.outbox, checkpoints.outbox.desk
    _task, session = outbox.session()
    assert not any(columns(checkpoints, session).values())
    for seq, value in enumerate(handlers.FACT_COLUMNS, start=1):
        assert outbox.statuses(fact(checkpoints, seq, session, value)) == [(seq, "ok", None)]
    assert all(columns(checkpoints, session).values())
    first, last = desk.rows("SELECT overflow_at, turn_failed_at FROM hub.session WHERE id = %s", session)[0]
    assert first <= last <= desk.hub.clock()  # the pushes' receive times, in their order, never the device's
    assert [row[3] for row in audit_rows(desk, handlers.CONTEXT_FACT)] == [
        {"fact": value} for value in handlers.FACT_COLUMNS
    ]


def test_a_fact_without_its_session_is_rejected(checkpoints: Checkpoints) -> None:
    """An unknown fact is refused by the contract (`fixtures/audit/session.context_fact/invalid`)."""
    outbox = checkpoints.outbox
    _task, own = outbox.session()
    found = outbox.statuses(fact(checkpoints, 1, None, "overflow"))
    assert found[0][1] == "rejected"
    assert not any(columns(checkpoints, own).values())
