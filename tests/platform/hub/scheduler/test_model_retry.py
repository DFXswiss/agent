"""U-HUB-scheduler (model-access continuation, KOR-49, ADR-079 section 4, rule E-05): a main session that failed for
want of a model access gets the hub's next attempt once its owner stores the credential that serves it, of either agent
program - in the transaction that stores the credential, or at once when the credential arrived while the start ran -
which takes over the undelivered prompts exactly as the capacity retry does; nothing else starts an attempt: no
credential of another kind, no other failure of a pinned combination, no change that is no login.

The credentials of both programs act alike and leave the same audit rows (owner order of 2026-12-27)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.sessions import model_retry, recovery
from agent_hub.sessions.effects import Effects
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.scheduler.access_cases import (
    CASES,
    FIRST,
    FIRST_PINNED,
    PROGRAMS,
    SECOND,
    Case,
    lacking,
    started,
    stored,
)
from tests.platform.hub.scheduler.test_capacity_refusal import first_prompt, mains, pending
from tests.platform.hub.tasks.support import Desk, audit_rows, hints

REASON = "model_access_unavailable"
"""The reason of the attempt's first transition, for a task of either program."""
every_case = pytest.mark.parametrize("case", CASES.values(), ids=CASES)
both_programs = pytest.mark.parametrize("case", PROGRAMS.values(), ids=PROGRAMS)


def _store(desk: Desk, owner: str, kind: str) -> int:
    """What `PUT /v1/me/credentials/{kind}` does after storing the record: the continuation, then the effects, whose
    signal has the scheduler's worker place the attempts right after the answer (ADR-2431), waited for here."""
    now = desk.hub.clock.advance(1)
    stored(desk, owner, kind, now)
    effects = Effects()
    with desk.hub.pool.connection() as connection, connection.transaction():
        created = model_retry.after_credential(connection, UUID(owner), kind, now, effects)
    scheduler_signals.bind(desk.hub.app.state.hub)
    effects.flush()
    scheduler_signals.wait()
    return created


def _attempts(desk: Desk, first: str) -> list[tuple[str, tuple[Any, ...]]]:
    """The audit rows of every attempt after the session `first`: the action, then `(actor_kind, actor_id, target_id,
    detail)`."""
    actions = ("session.requested", "session.recovered")
    return [(action, row) for action in actions for row in audit_rows(desk, action) if row[2] != first]


def _requested(session: str, reason: str) -> tuple[str, tuple[Any, ...]]:
    detail = {"reason": reason, "model_access": None, "model_id": None}
    return "session.requested", ("hub", None, session, detail)


def _failed(desk: Desk, case: Case, detail: str = "credential") -> tuple[str, str]:
    task, first = started(desk, case)
    [(device,)] = desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", first)
    on = desk.scene.device if device == desk.scene.device.id else desk.scene.other_device
    desk.walk(first, "vm_assigning", device=on)
    lacking(desk, case, first, detail=detail)
    desk.hub.clock.advance(1)
    desk.transition(first, "failed", case.reason, device=on)
    assert (desk.task(task)["state"], desk.task(task)["state_reason"]) == ("failed", case.reason)
    return task, first


@every_case
def test_a_stored_model_credential_continues_the_task(desk: Desk, published: MemoryPublisher, case: Case) -> None:
    task, first = _failed(desk, case)
    published.clear()
    assert _store(desk, desk.scene.writer.id, case.kind) == 1
    found = mains(desk, task)
    assert [(state, reason) for _, state, _, reason in found] == [("failed", None), ("requested", REASON)]
    second = found[1][0]
    assert desk.rows(
        "SELECT result, target_kind, target_id, detail->>'reason' FROM hub.audit WHERE action = 'session.requested'"
        " AND session_id = %s",
        second,
    ) == [("ok", "session", str(second), REASON)]
    assert pending(desk, task) == {first: [first_prompt(desk, task)], second: [first_prompt(desk, task)]}
    assert hints(published, kind="session.start") == [{"type": "session.start", "session_id": second}]
    assert desk.task(task)["state"] == "starting"
    assert _store(desk, desk.scene.writer.id, case.kind) == 0  # the task is no longer failed: nothing more


@both_programs
def test_other_credentials_and_other_owners_start_nothing(desk: Desk, case: Case) -> None:
    task, _first = _failed(desk, case)
    assert _store(desk, desk.scene.writer.id, "github") == 0
    assert _store(desk, desk.scene.reader.id, case.kind) == 0
    assert len(mains(desk, task)) == 1


@pytest.mark.parametrize("in_request", [3, 0], ids=["in the request", "on the worker"])
@pytest.mark.parametrize(
    ("kind", "served"),
    [
        ("claude_subscription", [FIRST, FIRST_PINNED]),
        ("anthropic_api_key", [FIRST]),
        ("openai_subscription", [SECOND]),
        ("openai_api_key", []),
    ],
)
def test_a_login_continues_only_the_tasks_it_serves(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, kind: str, served: list[Case], in_request: int
) -> None:
    """A task that is not pinned, one pinned to the first and one to the second program's subscription wait: the stored
    kind continues those it gives an access, in the request and on the worker alike, and no other gets an attempt."""
    monkeypatch.setattr(model_retry, "IN_REQUEST", in_request)
    tasks = {case: _failed(desk, case)[0] for case in (FIRST, FIRST_PINNED, SECOND)}
    _store(desk, desk.scene.writer.id, kind)
    assert [case for case, task in tasks.items() if len(mains(desk, task)) == 2] == served
    assert desk.rows("SELECT count(*) FROM hub.model_retry_due WHERE done_at IS NULL") == [(0,)]


def test_a_task_that_is_not_pinned_follows_its_owners_preference(desk: Desk) -> None:
    task, _first = _failed(desk, FIRST)
    writer = desk.scene.writer.id
    desk.execute(
        "INSERT INTO hub.user_settings (user_id, model_access, updated_at) VALUES (%s, 'subscription', %s)"
        " ON CONFLICT (user_id) DO UPDATE SET model_access = EXCLUDED.model_access",
        writer,
        desk.hub.clock(),
    )
    assert _store(desk, writer, "anthropic_api_key") == 0
    assert len(mains(desk, task)) == 1
    assert _store(desk, writer, "claude_subscription") == 1


@pytest.mark.parametrize("detail", ["device_runtime", "relay", "feature_off", "subagents", "profile", "restore"])
def test_a_combination_that_misses_something_else_is_not_continued(desk: Desk, detail: str) -> None:
    task, _first = _failed(desk, SECOND, detail)
    assert _store(desk, desk.scene.writer.id, SECOND.kind) == 0
    assert len(mains(desk, task)) == 1


def test_the_writes_of_both_programs_share_one_mark(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The mark names each written kind with its time: the login of one program neither ends what the login of the
    other left nor continues an attempt of the other that failed again since its own login."""
    monkeypatch.setattr(scheduler_signals, "model_retry", lambda _owner: None)  # the worker never runs
    writer, context = desk.scene.writer.id, desk.hub.app.state.hub
    second, _session = _failed(desk, SECOND)
    monkeypatch.setattr(model_retry, "IN_REQUEST", 0)
    assert _store(desk, writer, SECOND.kind) == 0
    # a login of the first program that finds nothing of its own leaves the mark of the second open
    monkeypatch.setattr(model_retry, "IN_REQUEST", 2)
    assert _store(desk, writer, FIRST.kind) == 0
    assert desk.rows("SELECT done_at, ARRAY(SELECT jsonb_object_keys(kinds)) FROM hub.model_retry_due") == [
        (None, [SECOND.kind])
    ]
    first, _session = _failed(desk, FIRST)
    monkeypatch.setattr(model_retry, "IN_REQUEST", 0)
    # the owner's API key was stored before this task: written again it joins the open mark
    assert _store(desk, writer, FIRST.kind) == 0
    assert desk.rows("SELECT ARRAY(SELECT jsonb_object_keys(kinds) ORDER BY 1) FROM hub.model_retry_due") == [
        ([FIRST.kind, SECOND.kind],)
    ]
    assert model_retry.continue_later(context, UUID(writer)) == 2
    assert [len(mains(desk, task)) for task in (first, second)] == [2, 2]
    # done: the next write starts a mark of its own kind only
    third, _session = _failed(desk, SECOND)
    assert _store(desk, writer, FIRST.kind) == 0
    assert desk.rows("SELECT ARRAY(SELECT jsonb_object_keys(kinds)) FROM hub.model_retry_due") == [([FIRST.kind],)]
    assert model_retry.continue_later(context, UUID(writer)) == 0
    assert len(mains(desk, third)) == 1


def test_a_mark_without_kinds_is_one_of_the_first_program(desk: Desk) -> None:
    """A mark a hub from before the column wrote: the first program's kinds at its time."""
    tasks = [_failed(desk, case)[0] for case in (FIRST, SECOND)]
    writer = desk.scene.writer.id
    desk.execute(
        "INSERT INTO hub.model_retry_due (owner_id, written_at) VALUES (%s, %s)", writer, desk.hub.clock.advance(1)
    )
    assert model_retry.continue_later(desk.hub.app.state.hub, UUID(writer)) == 1
    assert [len(mains(desk, task)) for task in tasks] == [2, 1]


@pytest.mark.parametrize("written", ["its own", "the other program's"])
@both_programs
def test_a_credential_that_arrived_while_the_start_ran_continues_at_once(desk: Desk, case: Case, written: str) -> None:
    """`model_retry.planned`, with the audit row of its attempt."""
    task, first = started(desk, case)
    [(device,)] = desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", first)
    on = desk.scene.device if device == desk.scene.device.id else desk.scene.other_device
    desk.walk(first, "vm_assigning", device=on)
    kind = case.kind if written == "its own" else (SECOND if case is FIRST else FIRST).kind
    stored(desk, desk.scene.writer.id, kind, desk.hub.clock.advance(1))
    lacking(desk, case, first)
    desk.hub.clock.advance(1)
    desk.transition(first, "failed", case.reason, device=on)
    rows = mains(desk, task)
    found = [(state, reason) for _, state, _, reason in rows]
    if written == "its own":
        assert found == [("failed", None), ("requested", REASON)]
        assert desk.task(task)["state"] == "starting"
        assert _attempts(desk, first) == [_requested(rows[1][0], REASON)]
    else:
        assert found == [("failed", None)]
        assert _attempts(desk, first) == []


@both_programs
def test_an_older_credential_gets_the_platforms_own_attempt(desk: Desk, case: Case) -> None:
    """A credential stored before the session started is the one the device could not use - a lost or unreadable
    model sign-in, the platform's own failure (HOT-51, ADR-371): not the attempt of ADR-079 (that one follows the
    owner's next write), but the platform's automatic next attempt, within its limit (no loop)."""
    stored(desk, desk.scene.writer.id, case.kind, desk.hub.clock())
    desk.hub.clock.advance(1)
    task, first = started(desk, case)
    [(device,)] = desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", first)
    on = desk.scene.device if device == desk.scene.device.id else desk.scene.other_device
    desk.walk(first, "vm_assigning", device=on)
    lacking(desk, case, first)
    desk.hub.clock.advance(1)
    desk.transition(first, "failed", case.reason, device=on)
    assert (desk.task(task)["state"], desk.task(task)["state_reason"]) == ("scheduling", "recovering")
    assert desk.rows(
        "SELECT recovery_cause, (SELECT t.reason FROM hub.session_transition t WHERE t.session_id = s.id AND t.seq = 1)"
        " FROM hub.session s WHERE s.task_id = %s AND s.recovery_of = %s",
        task,
        first,
    ) == [(case.reason, "platform_recovery")]
    attempt = mains(desk, task)[1][0]
    [(not_before,)] = desk.rows("SELECT not_before FROM hub.session WHERE id = %s", attempt)
    recovered = {
        "from_session": first,
        "cause": case.reason,
        "attempt": 1,
        "attempts": recovery.MAX_ATTEMPTS,
        "not_before": format_time(not_before),
    }
    assert _attempts(desk, first) == [
        _requested(attempt, "platform_recovery"),
        ("session.recovered", ("hub", None, attempt, recovered)),
    ]


@both_programs
def test_a_failure_without_pending_prompts_or_a_closed_task_starts_nothing(desk: Desk, case: Case) -> None:
    task, first = _failed(desk, case)
    # the prompt counts as delivered (a transition into `working`): nothing is pending, so there is no attempt
    desk.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)"
        " SELECT %s, max(seq) + 1, 'working', now(), now() FROM hub.session_transition WHERE session_id = %s",
        first,
        first,
    )
    assert _store(desk, desk.scene.writer.id, case.kind) == 0
    desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task)
    assert _store(desk, desk.scene.writer.id, case.kind) == 0
    assert len(mains(desk, task)) == 1
