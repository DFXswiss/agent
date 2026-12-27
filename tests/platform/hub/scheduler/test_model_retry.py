"""U-HUB-scheduler (model-access continuation, KOR-49, ADR-079 section 4, rule E-05): a main session that failed
`model_access_unavailable` gets the hub's next attempt once its owner stores a model credential - in the transaction
that stores the credential, or at once when the credential arrived while the start ran - which takes over the
undelivered prompts exactly as the capacity retry does; nothing else starts an attempt.

The subscriptions of both programs act alike and leave the same audit rows (owner order of 2026-12-27). `OPEN` holds
the kinds for which the hub makes no attempt yet; the pull request named there closes it."""

from __future__ import annotations

import secrets
from datetime import datetime
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.sessions import model_retry, recovery
from agent_hub.sessions.effects import Effects
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.scheduler.test_capacity_refusal import first_prompt, mains, pending
from tests.platform.hub.tasks.support import Desk, audit_rows, hints

REASON = "model_access_unavailable"
SUBSCRIPTIONS = ("claude_subscription", "openai_subscription")
OPEN = {"openai_subscription": "#3392"}
"""The kinds a failed start finds no attempt for yet (`model_retry.MODEL_KINDS`, `recovery.MODEL_KINDS`), with the pull
request that closes it."""


def _credential(desk: Desk, owner: str, kind: str, at: datetime) -> None:
    """A stored credential row of the owner (the record's content does not matter to the hub's continuation)."""
    desk.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,"
        " is_primary) VALUES (%s, %s, %s, 1, 1, '{}', %s, %s, %s, %s, true)"
        " ON CONFLICT (owner_id, kind) WHERE is_primary DO UPDATE SET updated_at = EXCLUDED.updated_at",
        uuid7(),
        owner,
        kind,
        b"ct",
        secrets.token_bytes(64),
        at,
        at,
    )


def _store(desk: Desk, owner: str, kind: str) -> int:
    """What `PUT /v1/me/credentials/{kind}` does after storing the record: the continuation, then the effects, whose
    signal has the scheduler's worker place the attempts right after the answer (ADR-2431), waited for here."""
    now = desk.hub.clock.advance(1)
    _credential(desk, owner, kind, now)
    effects = Effects()
    with desk.hub.pool.connection() as connection, connection.transaction():
        started = model_retry.after_credential(connection, UUID(owner), kind, now, effects)
    scheduler_signals.bind(desk.hub.app.state.hub)
    effects.flush()
    scheduler_signals.wait()
    return started


def _attempts(desk: Desk, first: str) -> list[tuple[str, tuple[Any, ...]]]:
    """The audit rows of every attempt after the session `first`: the action, then `(actor_kind, actor_id, target_id,
    detail)`."""
    actions = ("session.requested", "session.recovered")
    return [(action, row) for action in actions for row in audit_rows(desk, action) if row[2] != first]


def _requested(session: str, reason: str) -> tuple[str, tuple[Any, ...]]:
    detail = {"reason": reason, "model_access": None, "model_id": None}
    return "session.requested", ("hub", None, session, detail)


def _held_open(desk: Desk, task: str, first: str, kind: str) -> None:
    """The strict expected failure of a kind of `OPEN`: the task stays failed, without an attempt and without a row."""
    states = [(session, state) for session, state, _device, _reason in mains(desk, task)]
    task_state = (desk.task(task)["state"], desk.task(task)["state_reason"])
    found = (states, task_state, _attempts(desk, first))
    assert found == ([(first, "failed")], ("failed", REASON), []), (
        f"{OPEN[kind]}: the kind has its attempt now, remove it from OPEN; found {found}"
    )


def _failed(desk: Desk) -> tuple[str, str]:
    task, first = desk.started()
    desk.walk(first, "vm_assigning")
    desk.hub.clock.advance(1)
    desk.transition(first, "failed", REASON)
    assert (desk.task(task)["state"], desk.task(task)["state_reason"]) == ("failed", REASON)
    return task, first


@pytest.mark.parametrize("kind", ["claude_subscription", "anthropic_api_key"])
def test_a_stored_model_credential_continues_the_task(desk: Desk, published: MemoryPublisher, kind: str) -> None:
    task, first = _failed(desk)
    published.clear()
    assert _store(desk, desk.scene.writer.id, kind) == 1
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
    assert _store(desk, desk.scene.writer.id, kind) == 0  # the task is no longer failed: nothing more


def test_a_stored_login_of_the_second_program_continues_no_task_until_part_a_adds_it(desk: Desk) -> None:
    """The gap part A of the owner order of 2026-12-27 closes (`model_retry.MODEL_KINDS`): both programs' subscriptions
    act alike and leave the same audit rows. This test turns red then; that change removes it and adds the kind to
    `test_a_stored_model_credential_continues_the_task`, which holds the audit row of the next attempt."""
    task, _first = _failed(desk)
    started = _store(desk, desk.scene.writer.id, "openai_subscription")
    assert started == 0, "part A: the second program has this now, add its kind to the test above and remove this one"
    assert len(mains(desk, task)) == 1


def test_other_credentials_and_other_owners_start_nothing(desk: Desk) -> None:
    task, _first = _failed(desk)
    assert _store(desk, desk.scene.writer.id, "github") == 0
    assert _store(desk, desk.scene.reader.id, "claude_subscription") == 0
    assert len(mains(desk, task)) == 1


@pytest.mark.parametrize("kind", SUBSCRIPTIONS)
def test_a_credential_that_arrived_while_the_start_ran_continues_at_once(desk: Desk, kind: str) -> None:
    """`model_retry.planned`, with the audit row of its attempt."""
    task, first = desk.started()
    desk.walk(first, "vm_assigning")
    _credential(desk, desk.scene.writer.id, kind, desk.hub.clock.advance(1))
    desk.hub.clock.advance(1)
    desk.transition(first, "failed", REASON)
    if kind in OPEN:
        _held_open(desk, task, first, kind)
        return
    found = mains(desk, task)
    assert [(state, reason) for _, state, _, reason in found] == [("failed", None), ("requested", REASON)]
    assert desk.task(task)["state"] == "starting"
    assert _attempts(desk, first) == [_requested(found[1][0], REASON)]


@pytest.mark.parametrize("kind", SUBSCRIPTIONS)
def test_an_older_credential_gets_the_platforms_own_attempt(desk: Desk, kind: str) -> None:
    """A credential stored before the session started is the one the device could not use - a lost or unreadable
    model sign-in, the platform's own failure (HOT-51, ADR-371): not the attempt of ADR-079 (that one follows the
    owner's next write), but the platform's automatic next attempt, within its limit (no loop)."""
    _credential(desk, desk.scene.writer.id, kind, desk.hub.clock())
    desk.hub.clock.advance(1)
    task, first = desk.started()
    desk.walk(first, "vm_assigning")
    desk.hub.clock.advance(1)
    desk.transition(first, "failed", REASON)
    if kind in OPEN:
        _held_open(desk, task, first, kind)
        return
    assert (desk.task(task)["state"], desk.task(task)["state_reason"]) == ("scheduling", "recovering")
    assert desk.rows(
        "SELECT recovery_cause, (SELECT t.reason FROM hub.session_transition t WHERE t.session_id = s.id AND t.seq = 1)"
        " FROM hub.session s WHERE s.task_id = %s AND s.recovery_of = %s",
        task,
        first,
    ) == [(REASON, "platform_recovery")]
    attempt = mains(desk, task)[1][0]
    [(not_before,)] = desk.rows("SELECT not_before FROM hub.session WHERE id = %s", attempt)
    recovered = {
        "from_session": first,
        "cause": REASON,
        "attempt": 1,
        "attempts": recovery.MAX_ATTEMPTS,
        "not_before": format_time(not_before),
    }
    assert _attempts(desk, first) == [
        _requested(attempt, "platform_recovery"),
        ("session.recovered", ("hub", None, attempt, recovered)),
    ]


def test_a_failure_without_pending_prompts_or_a_closed_task_starts_nothing(desk: Desk) -> None:
    task, first = _failed(desk)
    # the prompt counts as delivered (a transition into `working`): nothing is pending, so there is no attempt
    desk.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)"
        " SELECT %s, max(seq) + 1, 'working', now(), now() FROM hub.session_transition WHERE session_id = %s",
        first,
        first,
    )
    assert _store(desk, desk.scene.writer.id, "claude_subscription") == 0
    desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task)
    assert _store(desk, desk.scene.writer.id, "anthropic_api_key") == 0
    assert len(mains(desk, task)) == 1
