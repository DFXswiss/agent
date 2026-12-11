"""U-HUB-sessions (`agent_hub.contexts.start_failures`): the platform's next attempt after a start that failed from a
checkpoint is not offered that checkpoint - on whichever device it is placed - and a checkpoint that failed two starts
is never offered again. Only what the runner reports it had restored (`restored_object`) counts. A checkpoint of a
session whose conversation overflowed the model's context window (`context_overflow`) is offered to no start.

The incident: four starts of a task in a row restored the same checkpoint, on two VMs, and each failed
`sandbox_failed`; the hub's automatic attempts (ADR-371) offered the same checkpoint every time."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pydantic
import pytest

from agent_hub.contexts import start_failures
from agent_hub.device.access import device_view
from agent_hub.device.state import StateRequest
from agent_hub.outbox.bodies import SessionTransitionBody
from agent_hub.sessions import recovery
from agent_hub.sessions.device_state import provide
from tests.platform.hub.failover.test_sweep import context_object
from tests.platform.hub.sessions.test_recovery import mains, online, place, placed
from tests.platform.hub.tasks.support import Desk


def state(desk: Desk, session: str) -> dict[str, Any]:
    """The device state sections of the device the session was placed on."""
    device = placed(desk, session).id
    with desk.hub.pool.connection() as connection:
        request = StateRequest(
            connection=connection,
            device_id=UUID(device),
            view=device_view(connection, device, desk.hub.config.platform_root_key),
            now=desk.hub.clock(),
            config=desk.hub.config,
        )
        return dict(provide(request))


def entry(desk: Desk, session: str) -> dict[str, Any]:
    """The session's entry in the device state of the device it was placed on."""
    return next(item for item in state(desk, session)["sessions"] if item["session_id"] == session)


def placed_attempt(desk: Desk, task: str) -> str:
    """The newest attempt of the task, placed after its wait."""
    desk.hub.clock.advance(max(recovery.BACKOFF_SECONDS) + 1)
    online(desk)
    assert place(desk) == 1
    return str(mains(desk, task)[-1]["id"])


def fail_start(desk: Desk, session: str, reason: str = "sandbox_failed", restored: str | None = None) -> None:
    """The start fails; `restored`: the checkpoint the runner reports it had restored."""
    device = placed(desk, session)
    desk.walk(session, "vm_assigning", device=device)
    desk.transition(session, "failed", reason, device=device, restored_object=restored)


def failures(desk: Desk, task: str) -> list[tuple[str, str]]:
    return [
        (str(row[0]), str(row[1]))
        for row in desk.rows(
            "SELECT session_id, object_id FROM hub.context_start_failure WHERE task_id = %s"
            " ORDER BY failed_at, session_id",
            task,
        )
    ]


def working_task(desk: Desk) -> tuple[str, str, str]:
    """A task whose first session worked, saved a checkpoint and then went away while it worked."""
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working")
    desk.hub.clock.advance(1)
    follow = desk.prompt_event(desk.scene.writer, task)
    desk.prompt(desk.scene.writer, task, follow)
    checkpoint = context_object(desk, task, first)
    desk.transition(first, "failed", "guest_unreachable")
    return task, first, checkpoint


def test_no_checkpoint_of_a_session_served_across_families_is_offered_again(desk: Desk) -> None:
    """ADR-791: a main session that failed `model_not_allowed` carries a model of the other provider family in its
    conversation. No main session is offered its checkpoint any more: the next one (a person's prompt; no automatic
    attempt) gets `context_refused` with the reason `model_family`, and so does the one after it when that one ended
    without a checkpoint of its own; a later checkpoint of a later session is offered as usual."""
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working")
    checkpoint = context_object(desk, task, first)
    desk.walk(first, "idle")
    desk.transition(first, "failed", "model_not_allowed", model_access="subscription")
    refused = {"object_id": checkpoint, "reason": start_failures.MODEL_FAMILY}
    desk.hub.clock.advance(1)
    online(desk)
    second = desk.prompt(desk.scene.writer, task).json()["session_id"]
    found = entry(desk, second)
    assert "context" not in found
    assert found["context_refused"] == refused
    assert failures(desk, task) == []
    desk.transition(second, "stopped", device=placed(desk, second))
    desk.hub.clock.advance(1)
    third = desk.prompt(desk.scene.writer, task).json()["session_id"]
    assert entry(desk, third)["context_refused"] == refused
    desk.walk(third, "vm_assigning", "prompt_delivering", "working", device=placed(desk, third))
    later = context_object(desk, task, third)
    assert entry(desk, third)["context"]["object_id"] == later


def test_a_session_whose_conversation_overflowed_is_started_again_with_a_new_one(desk: Desk) -> None:
    """ADR-064 section 1a (2026-12-10): a main session whose conversation no longer fit the model's context window,
    even after compaction, fails `context_overflow`. The platform starts it again by itself (a cause of ADR-371) with
    its unfinished instruction, and that attempt - like every later start - is offered none of the failed session's
    checkpoints: `context_refused` with the reason `context_overflow`, so the runner starts a new conversation instead
    of restoring the same too-long one again. A later checkpoint of a later session is offered as usual."""
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working")
    checkpoint = context_object(desk, task, first)
    desk.transition(first, "failed", start_failures.CONTEXT_OVERFLOW)
    with desk.hub.pool.connection() as connection:
        assert start_failures.overflowed(connection, first) is True
    attempt = placed_attempt(desk, task)
    found = entry(desk, attempt)
    assert "context" not in found
    assert found["context_refused"] == {"object_id": checkpoint, "reason": start_failures.CONTEXT_OVERFLOW}
    assert found["overflowed_sessions"] == [first]
    assert failures(desk, task) == []
    desk.walk(attempt, "vm_assigning", "prompt_delivering", "working", device=placed(desk, attempt))
    later = context_object(desk, task, attempt)
    found = entry(desk, attempt)
    assert found["context"]["object_id"] == later
    assert "context_refused" not in found
    assert found["overflowed_sessions"] == [first]  # still named while a checkpoint of another session is offered


def test_overflowed_sessions_are_named_without_any_checkpoint(desk: Desk) -> None:
    """Review finding: the overflowed session left no checkpoint at the hub (its upload was still pending), so the
    attempt's entry names neither `context` nor `context_refused` - but it names the session in `overflowed_sessions`,
    so the runner restores none of its cached checkpoints. A subagent's entry and a task without such a session name
    none."""
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working")
    with desk.hub.pool.connection() as connection:
        assert start_failures.overflowed_sessions(connection, task) == []
    assert "overflowed_sessions" not in entry(desk, first)
    desk.transition(first, "failed", start_failures.CONTEXT_OVERFLOW)
    attempt = placed_attempt(desk, task)
    found = entry(desk, attempt)
    assert "context" not in found
    assert "context_refused" not in found
    assert found["overflowed_sessions"] == [first]
    child = "01900000-0000-7000-8000-00000000c0f2"
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " agent_kind, created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, 1, 'requested',"
        " agent_kind, created_at FROM hub.session WHERE id = %s",
        child,
        attempt,
    )
    assert "overflowed_sessions" not in entry(desk, child)


def test_only_a_session_that_failed_for_its_conversation_counts_as_overflowed(desk: Desk) -> None:
    _task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working")
    with desk.hub.pool.connection() as connection:
        assert start_failures.overflowed(connection, first) is False  # working
        assert start_failures.overflowed(connection, str(uuid4())) is False  # unknown
    desk.transition(first, "failed", "guest_unreachable")
    with desk.hub.pool.connection() as connection:
        assert start_failures.overflowed(connection, first) is False
    assert start_failures.CONTEXT_OVERFLOW in recovery.CAUSES


def test_an_offered_checkpoint_names_the_family_of_its_conversation(desk: Desk) -> None:
    """ADR-791: the checkpoint of a session bound to DFX access is offered with `family` `openrouter`, so a runner
    whose next session is bound to the other family starts a new conversation; one of a session from before the
    binding names the family of the access it reported, and a session that reported none names no family."""
    task, first = desk.started()
    desk.walk(first, "vm_assigning")
    desk.transition(first, "prompt_delivering", model_access="platform", model_id="deepseek/deepseek-v4.1-flash-1017")
    desk.walk(first, "working")
    checkpoint = context_object(desk, task, first)
    desk.walk(first, "idle", "stopping", "stopped")
    desk.hub.clock.advance(1)
    online(desk)
    second = desk.prompt(desk.scene.writer, task).json()["session_id"]
    assert entry(desk, second)["context"] == {**entry(desk, second)["context"], "object_id": checkpoint}
    assert entry(desk, second)["context"]["family"] == "openrouter"
    # a session from before the binding (none stored): the family of the access it reported; none reported, none
    with desk.hub.pool.connection() as connection:
        catalog = desk.hub.config.model_catalog
        assert start_failures.conversation(connection, catalog, second) == (None, False)
        connection.execute("UPDATE hub.session SET model_access = 'platform' WHERE id = %s", (second,))
        assert start_failures.conversation(connection, catalog, second) == ("openrouter", False)
        assert start_failures.conversation(connection, catalog, str(uuid4())) == (None, False)


def test_a_conversation_that_crossed_families_before_the_binding_is_not_offered(desk: Desk) -> None:
    """A session that ended before the binding existed reported the access `subscription` and ran a model of DFX
    access: its checkpoint is refused with the reason `model_family`, as a crossed conversation."""
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working")
    checkpoint = context_object(desk, task, first)
    desk.walk(first, "idle", "stopping", "stopped")
    desk.execute(
        "UPDATE hub.session SET model_access = 'subscription', model_id = 'deepseek/deepseek-v4.1-flash-1017'"
        " WHERE id = %s",
        first,
    )
    desk.hub.clock.advance(1)
    online(desk)
    second = desk.prompt(desk.scene.writer, task).json()["session_id"]
    assert entry(desk, second)["context_refused"] == {"object_id": checkpoint, "reason": start_failures.MODEL_FAMILY}


def test_a_conversation_the_migration_bound_across_families_is_not_offered(desk: Desk) -> None:
    """Migration `0101_session_model_binding` bound a live session that already ran across families to the family of
    its access (`claude`) and its model of DFX access. However it ended afterwards - here a person stopped it -, its
    checkpoint is refused with the reason `model_family`; one bound to the family's default is offered."""
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working")
    checkpoint = context_object(desk, task, first)
    desk.walk(first, "idle", "stopping", "stopped")
    desk.execute(
        "UPDATE hub.session SET bound_family = 'claude', bound_model_id = 'deepseek/deepseek-v4.1-flash-1017'"
        " WHERE id = %s",
        first,
    )
    desk.hub.clock.advance(1)
    online(desk)
    second = desk.prompt(desk.scene.writer, task).json()["session_id"]
    assert entry(desk, second)["context_refused"] == {"object_id": checkpoint, "reason": start_failures.MODEL_FAMILY}
    with desk.hub.pool.connection() as connection:
        catalog = desk.hub.config.model_catalog
        assert start_failures.conversation(connection, catalog, first) == ("claude", True)
        connection.execute(
            "UPDATE hub.session SET bound_family = 'openrouter', bound_model_id = NULL WHERE id = %s", (second,)
        )
        assert start_failures.conversation(connection, catalog, second) == ("openrouter", False)


def test_a_checkpoint_whose_start_failed_is_left_out_and_retired_after_two(desk: Desk) -> None:
    task, _first, checkpoint = working_task(desk)
    assert failures(desk, task) == []
    # attempt 1 is offered the checkpoint, restores it and fails its start
    one = placed_attempt(desk, task)
    assert entry(desk, one)["context"]["object_id"] == checkpoint
    assert state(desk, one)["restore_reports"] is True
    fail_start(desk, one, restored=checkpoint)
    assert failures(desk, task) == [(one, checkpoint)]
    # attempt 2 - on whichever device - is not offered it; the runner is told which one it must not restore
    two = placed_attempt(desk, task)
    found = entry(desk, two)
    assert "context" not in found
    assert found["context_refused"] == {"object_id": checkpoint}
    fail_start(desk, two)  # it failed without the checkpoint: nothing recorded, the checkpoint may be innocent
    assert failures(desk, task) == [(one, checkpoint)]
    # attempt 3 may try it once more; it fails from it again
    three = placed_attempt(desk, task)
    assert entry(desk, three)["context"]["object_id"] == checkpoint
    fail_start(desk, three, "agent_start_failed", restored=checkpoint)
    assert failures(desk, task) == [(one, checkpoint), (three, checkpoint)]
    # from now on never again: a person writes, the new session is not offered it either
    desk.hub.clock.advance(1)
    online(desk)
    session = desk.prompt(desk.scene.writer, task).json()["session_id"]
    found = entry(desk, session)
    assert "context" not in found
    assert found["context_refused"] == {"object_id": checkpoint}
    with desk.hub.pool.connection() as connection:
        assert start_failures.failures(connection, task, checkpoint) == start_failures.FAILURES_MAX


def test_only_a_reported_restore_counts(desk: Desk) -> None:
    """A start that took the emergency path, restored nothing or failed for another reason never retires the
    checkpoint the hub offered it."""
    task, _first, checkpoint = working_task(desk)
    one = placed_attempt(desk, task)
    fail_start(desk, one)  # offered, but the runner reports no restore
    assert failures(desk, task) == []
    two = placed_attempt(desk, task)
    assert entry(desk, two)["context"]["object_id"] == checkpoint
    with desk.hub.pool.connection() as connection:
        assert not start_failures.record(connection, two, "oom", checkpoint, desk.hub.clock())
        assert not start_failures.record(
            connection, "01930005-0000-7000-8000-000000000999", "sandbox_failed", checkpoint, desk.hub.clock()
        )


def test_a_capacity_refusal_in_between_keeps_the_checkpoint_left_out(desk: Desk) -> None:
    """A device refuses the attempt for lack of capacity: it never got to its restore, so the hub's next attempt after
    it is still not offered the checkpoint."""
    task, _first, checkpoint = working_task(desk)
    one = placed_attempt(desk, task)
    fail_start(desk, one, restored=checkpoint)
    two = placed_attempt(desk, task)
    assert entry(desk, two)["context_refused"] == {"object_id": checkpoint}
    desk.transition(two, "failed", "capacity_exhausted", device=placed(desk, two))
    desk.hub.clock.advance(max(recovery.BACKOFF_SECONDS) + 1)
    online(desk)
    place(desk)  # the hub's attempt after a capacity refusal may be placed at once
    newest = mains(desk, task)[-1]
    again = str(newest["id"])
    assert again != two
    assert newest["device_id"] is not None
    found = entry(desk, again)
    assert "context" not in found
    assert found["context_refused"] == {"object_id": checkpoint}


def test_a_resumed_session_that_fails_from_its_restore_is_recorded(desk: Desk) -> None:
    """A session that worked, was paused and moved to another VM restores its checkpoint there; when that start fails,
    the runner names the checkpoint and the next attempt goes without it."""
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working")
    desk.hub.clock.advance(1)
    follow = desk.prompt_event(desk.scene.writer, task)
    desk.prompt(desk.scene.writer, task, follow)
    checkpoint = context_object(desk, task, first)
    desk.transition(first, "failed", "sandbox_failed", restored_object=checkpoint)
    assert failures(desk, task) == [(first, checkpoint)]
    attempt = placed_attempt(desk, task)
    assert entry(desk, attempt)["context_refused"] == {"object_id": checkpoint}


def test_only_a_failed_transition_names_a_restored_checkpoint() -> None:
    base = {"session_id": "01930028-0000-7000-8000-000000000028", "at": "2026-12-02T14:43:12.000Z"}
    found = SessionTransitionBody.model_validate(
        {**base, "state": "failed", "reason": "sandbox_failed", "restored_object": base["session_id"]}
    )
    assert found.restored_object == base["session_id"]
    for wrong in (
        {**base, "state": "agent_starting", "reason": None, "restored_object": base["session_id"]},
        {**base, "state": "failed", "reason": "sandbox_failed", "restored_object": None},
    ):
        with pytest.raises(pydantic.ValidationError):
            SessionTransitionBody.model_validate(wrong)


def test_a_start_failure_without_a_checkpoint_records_nothing(desk: Desk) -> None:
    task, first = desk.started()
    fail_start(desk, first)
    assert failures(desk, task) == []
    with desk.hub.pool.connection() as connection:
        assert start_failures.offered(connection, desk.hub.config.model_catalog, task, first, None) == (None, None)
