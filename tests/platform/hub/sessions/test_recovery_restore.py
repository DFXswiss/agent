"""U-HUB-sessions (`agent_hub.contexts.start_failures`): the platform's next attempt after a start that failed from a
checkpoint is not offered that checkpoint - on whichever device it is placed - and a checkpoint that failed two starts
is never offered again.

The incident: four starts of a task in a row restored the same checkpoint, on two VMs, and each failed
`sandbox_failed`; the hub's automatic attempts (ADR-371) offered the same checkpoint every time."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from agent_hub.contexts import start_failures
from agent_hub.device.access import device_view
from agent_hub.device.state import StateRequest
from agent_hub.sessions import recovery
from agent_hub.sessions.device_state import provide
from tests.platform.hub.failover.test_sweep import context_object
from tests.platform.hub.sessions.test_recovery import mains, online, place, placed
from tests.platform.hub.tasks.support import Desk


def entry(desk: Desk, session: str) -> dict[str, Any]:
    """The session's entry in the device state of the device it was placed on."""
    device = placed(desk, session).id
    with desk.hub.pool.connection() as connection:
        request = StateRequest(
            connection=connection,
            device_id=UUID(device),
            view=device_view(connection, device, desk.hub.config.platform_root_key),
            now=desk.hub.clock(),
            config=desk.hub.config,
        )
        listed = provide(request)
    return next(item for item in listed["sessions"] if item["session_id"] == session)


def placed_attempt(desk: Desk, task: str) -> str:
    """The newest attempt of the task, placed after its wait."""
    desk.hub.clock.advance(max(recovery.BACKOFF_SECONDS) + 1)
    online(desk)
    assert place(desk) == 1
    return str(mains(desk, task)[-1]["id"])


def fail_start(desk: Desk, session: str, reason: str = "sandbox_failed") -> None:
    device = placed(desk, session)
    desk.walk(session, "vm_assigning", device=device)
    desk.transition(session, "failed", reason, device=device)


def failures(desk: Desk, task: str) -> list[tuple[str, str]]:
    return [
        (str(row[0]), str(row[1]))
        for row in desk.rows(
            "SELECT session_id, object_id FROM hub.context_start_failure WHERE task_id = %s"
            " ORDER BY failed_at, session_id",
            task,
        )
    ]


def test_a_checkpoint_whose_start_failed_is_left_out_and_retired_after_two(desk: Desk) -> None:
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working")
    desk.hub.clock.advance(1)
    follow = desk.prompt_event(desk.scene.writer, task)
    desk.prompt(desk.scene.writer, task, follow)
    checkpoint = context_object(desk, task, first)
    desk.transition(first, "failed", "guest_unreachable")  # it worked: no start failure, nothing recorded
    assert failures(desk, task) == []
    # attempt 1 is offered the checkpoint and fails its start from it
    one = placed_attempt(desk, task)
    assert entry(desk, one)["context"]["object_id"] == checkpoint
    fail_start(desk, one)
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
    fail_start(desk, three, "agent_start_failed")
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
        # other failures, subagents and unknown sessions record nothing
        assert not start_failures.record(connection, session, "oom", desk.hub.clock())
        assert not start_failures.record(connection, "01930005-0000-7000-8000-000000000999", "sandbox_failed", None)


def test_a_start_failure_without_a_checkpoint_records_nothing(desk: Desk) -> None:
    task, first = desk.started()
    fail_start(desk, first)
    assert failures(desk, task) == []
    with desk.hub.pool.connection() as connection:
        assert start_failures.offered(connection, task, first, None) == (None, None)
