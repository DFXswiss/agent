"""U-HUB-sessions (ADR-371, `agent_hub.sessions.recovery`, "A chain of attempts"): an attempt after an attempt that
delivered nothing keeps the marks of the session it continues, so the device hands it the interrupted instruction.

The incident of 2026-12-04: the hub started sessions again after a failure (`platform_recovery`); an attempt that
followed an attempt whose start had failed got no `failover_of`, while the device still held the instruction as
accepted by the session before both. The device routed it nowhere, and the attempt waited in `prompt_delivering`."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from agent_hub.device.access import device_view
from agent_hub.device.state import StateRequest
from agent_hub.failover.device_state import provide
from agent_hub.sessions import recovery
from tests.platform.hub.failover.test_sweep import context_object
from tests.platform.hub.sessions.test_recovery import fail_again, mains, online, pending, place, placed, prompt_ids
from tests.platform.hub.tasks.support import Desk


def failovers(desk: Desk, session: str) -> list[dict[str, Any]]:
    """`failovers` of the device state of the device the session was placed on."""
    device = placed(desk, session).id
    with desk.hub.pool.connection() as connection:
        request = StateRequest(
            connection=connection,
            device_id=UUID(device),
            view=device_view(connection, device, desk.hub.config.platform_root_key),
            now=desk.hub.clock(),
            config=desk.hub.config,
        )
        return list(provide(request)["failovers"])


def restore_object(desk: Desk, session: str) -> str | None:
    [(found,)] = desk.rows("SELECT restore_object::text FROM hub.session WHERE id = %s", session)
    return None if found is None else str(found)


def interrupted(desk: Desk) -> tuple[str, str, str]:
    """A task whose first session went away while it worked on the instruction: `(task, first, checkpoint)`."""
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working")
    checkpoint = context_object(desk, task, first)
    desk.transition(first, "failed", "guest_unreachable")
    return task, first, checkpoint


def test_an_attempt_after_an_attempt_that_delivered_nothing_repeats_the_instruction(desk: Desk) -> None:
    task, first, checkpoint = interrupted(desk)
    one = mains(desk, task)[-1]
    assert (one["failover_of"], restore_object(desk, one["id"])) == (first, checkpoint)
    # attempt 1 fails its start before the instruction reached it (the runner restarted)
    fail_again(desk, one["id"], "device_shutdown")
    two = mains(desk, task)[-1]
    assert (two["recovery_of"], two["recovery_attempt"]) == (one["id"], 2)
    # it continues the session that accepted the instruction, from the same pinned checkpoint
    assert (two["failover_of"], restore_object(desk, two["id"])) == (first, checkpoint)
    assert pending(desk, task, two["id"]) == prompt_ids(desk, task)
    desk.hub.clock.advance(max(recovery.BACKOFF_SECONDS) + 1)
    online(desk)
    assert place(desk) == 1
    assert failovers(desk, two["id"]) == [{"session_id": two["id"], "from_session": first, "cancelled_runs": 0}]


def test_an_attempt_after_an_attempt_that_delivered_takes_no_marks(desk: Desk) -> None:
    """The attempt delivered the instruction, ended its turn and failed later with a new prompt waiting: that row is
    its own, nothing to continue (`failover_of` stays empty, the newest checkpoint is offered)."""
    task, _first, _checkpoint = interrupted(desk)
    one = mains(desk, task)[-1]["id"]
    desk.hub.clock.advance(max(recovery.BACKOFF_SECONDS) + 1)
    online(desk)
    assert place(desk) == 1
    device = placed(desk, one)
    desk.walk(one, "vm_assigning", "prompt_delivering", "working", "idle", device=device)
    desk.hub.clock.advance(1)
    follow = desk.prompt_event(desk.scene.writer, task)
    desk.prompt(desk.scene.writer, task, follow)
    desk.transition(one, "failed", "agent_exited", device=device)
    two = mains(desk, task)[-1]
    assert two["recovery_of"] == one
    assert (two["failover_of"], restore_object(desk, two["id"])) == (None, None)
    assert pending(desk, task, two["id"]) == prompt_ids(desk, task)[-1:]


def test_a_first_session_that_delivered_nothing_takes_no_marks(desk: Desk) -> None:
    task, first = desk.started()
    desk.transition(first, "failed", "agent_start_failed")
    attempt = mains(desk, task)[-1]
    assert attempt["recovery_of"] == first
    assert (attempt["failover_of"], restore_object(desk, attempt["id"])) == (None, None)
