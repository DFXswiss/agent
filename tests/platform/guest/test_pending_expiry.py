"""U-GST-journal: pending MCP calls expire (`guest.error pending_expired`) instead of growing until the VM ends
(02-data-model.md section 5 `pending`, contracts `guest/journal/record.json`; AUD-01 B-15, decisions/KOR-02.md)."""

from __future__ import annotations

import time
from typing import Any

import pytest

from agent_guest import control as control_module
from agent_guest.apisock import ApiClient
from agent_guest.config import GuestConfig
from agent_guest.control import ControlContext, ControlService
from agent_guest.journal import PENDING_SECONDS
from agent_guest.state import Session, StateError
from tests.platform.guest.conftest import SESSION_ID, FakeClock, make_session


def errors(context: ControlContext) -> list[tuple[str | None, dict[str, Any]]]:
    found, _ = context.journal.read(after=0, limit=1000)
    return [(record["session_id"], record["body"]) for record in found if record["kind"] == "guest.error"]


def rows(context: ControlContext) -> list[tuple[str, str]]:
    with context.journal.transaction() as db:
        return [(row[0], row[1]) for row in db.execute("SELECT id, state FROM pending ORDER BY id")]


def query(context: ControlContext) -> str:
    return context.pending.create(SESSION_ID, "query", {"tool": "list_tasks", "arguments": {}})


def test_unanswered_calls_expire_and_answered_ones_are_removed(
    context: ControlContext, session: Session, clock: FakeClock
) -> None:
    waiting, answered = query(context), query(context)
    context.pending.answer(answered, {"status": "ok", "result": {}})
    assert context.journal.prune_pending() == []  # young calls stay
    clock.advance(PENDING_SECONDS - 1)
    young = query(context)
    clock.advance(1)
    assert context.journal.prune_pending() == [waiting]
    assert rows(context) == [(young, "waiting")]
    assert errors(context) == [(SESSION_ID, {"code": "pending_expired"})]
    with pytest.raises(StateError, match="not_found"):  # the runner's late answer: refused, counted as delivered
        context.pending.answer(waiting, {"status": "ok", "result": {}})
    clock.advance(PENDING_SECONDS)
    assert context.journal.prune_pending() == [young]
    assert rows(context) == []


OPERATION = {
    "operation_id": "01a1ee56-5e00-7004-8f1b-340691d99f04",
    "type": "github.comment",
    "params": {"body": "hi"},
    "requested_at": "2026-11-21T10:00:00.000Z",
}
CALLS = {
    "query": {"tool": "list_tasks", "arguments": {}},
    "workvm": {"tool": "workvm_status", "arguments": {}},
}


@pytest.mark.parametrize("kind", sorted(CALLS))
def test_an_unanswered_call_ends_with_a_named_error_within_its_own_wait(
    api_client: ApiClient, context: ControlContext, session: Session, kind: str
) -> None:
    """2026-12-16 (bursts of `guest.error pending_expired` an hour after the calls): a read or work VM call that no
    answer reached within its tool's only wait (`final`) ends at that time limit with `guest.error pending_unanswered`
    and leaves no row behind; the runner's late answer is refused `not_found`. Red before: the row stayed `waiting`
    and ended only `PENDING_SECONDS` later as `pending_expired`."""
    pending_id = api_client.pending_create(SESSION_ID, kind, CALLS[kind])
    started = time.monotonic()
    assert api_client.pending_wait(pending_id, SESSION_ID, 0.2, final=True) is None
    assert 0.2 <= time.monotonic() - started < 5
    assert rows(context) == []
    assert errors(context) == [(SESSION_ID, {"code": "pending_unanswered"})]
    with pytest.raises(StateError, match="not_found"):  # the runner's late answer: refused, logged as late
        context.pending.answer(pending_id, {"status": "ok", "result": {}})
    assert context.journal.prune_pending() == []  # nothing left to expire an hour later


def test_a_wait_that_is_not_the_last_leaves_the_call_waiting(
    api_client: ApiClient, context: ControlContext, session: Session
) -> None:
    """A wait without `final` (a step of `request_operation`'s longer wait, a monitor's step) leaves the call as it
    was; and `final` never ends an operation request, whose answer may come after the tool's wait."""
    query_id = api_client.pending_create(SESSION_ID, "query", CALLS["query"])
    assert api_client.pending_wait(query_id, SESSION_ID, 0.05) is None
    operation_id = context.pending.create(SESSION_ID, "operation", OPERATION)
    assert context.pending.wait(operation_id, 0.05, SESSION_ID, final=True) is None
    assert sorted(rows(context)) == sorted([(query_id, "waiting"), (operation_id, "waiting")])
    assert errors(context) == []


def test_an_answer_that_arrives_at_the_end_of_the_wait_is_returned_not_ended(
    context: ControlContext, session: Session
) -> None:
    """The end of a final wait reads the row again in its own transaction: an answer stored meanwhile is returned."""
    pending_id = query(context)
    answer = {"status": "ok", "result": {"tasks": []}}
    context.pending.answer(pending_id, answer)
    assert context.pending.unanswered(pending_id, SESSION_ID) == answer
    assert errors(context) == []


def test_ending_an_unknown_or_foreign_call_is_refused(context: ControlContext, session: Session) -> None:
    """`unanswered` ends only a call of the session that asks: an unknown ID or another session's call is
    `not_found`, and nothing is ended or journaled."""
    pending_id = query(context)
    with pytest.raises(StateError, match="not_found"):
        context.pending.unanswered("01a1ee56-5e00-7004-8f1b-340691d9ffff", SESSION_ID)
    with pytest.raises(StateError, match="not_found"):
        context.pending.unanswered(pending_id, "01a1ee56-5e00-7004-8f1b-340691d9fffe")
    assert rows(context) == [(pending_id, "waiting")]
    assert errors(context) == []


def test_the_control_process_expires_at_start_and_in_its_prune_loop(
    guest_config: GuestConfig, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = ControlService(guest_config, clock, startup=())
    context = first.start()
    try:
        context.state.save_session(make_session())
        old = query(context)
    finally:
        first.stop()
    clock.advance(PENDING_SECONDS)
    monkeypatch.setattr(control_module, "PRUNE_SECONDS", 0.05)
    second = ControlService(guest_config, clock, startup=())
    context = second.start()
    try:
        assert errors(context) == [(SESSION_ID, {"code": "pending_expired"})]  # at start
        assert old not in [pending_id for pending_id, _ in rows(context)]
        query(context)
        clock.advance(PENDING_SECONDS)
        deadline = time.monotonic() + 30
        while rows(context) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert rows(context) == []  # in the loop
        assert errors(context) == [(SESSION_ID, {"code": "pending_expired"})] * 2
    finally:
        second.stop()
