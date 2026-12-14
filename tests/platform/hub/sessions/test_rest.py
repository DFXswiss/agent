"""U-HUB-sessions (addendum of 2026-12-14 to ADR-076): a main session that fails `agent_exited` after its turn had ended
only rests - the task waits like an idle task and is not `failed`, and its next prompt starts a new main session
restored from the newest checkpoint (`tests/platform/hub/contexts/test_restore.py`) - while every other failure stays
as it was.

The case: task 01a27503 on 2026-12-14, an idle main session the runner paused `device_restart` at 15:21:48 when its VM
stopped, failed `agent_exited` at 15:24:15 (the guest's restart hook found its pane gone) and its idle subagent one
second later; the task showed `failed` (`blocked/session_failed`, `task.failed`) although the session only needed its
next prompt."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.sessions import recovery
from agent_hub.sessions.transitions import TransitionRefused
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk, audit_rows


def attention(desk: Desk, task: str) -> tuple[str, str]:
    [found] = desk.rows("SELECT category, reason FROM hub.task_attention WHERE task_id = %s", task)
    return found[0], found[1]


def task_states(desk: Desk, task: str) -> list[str]:
    found = desk.rows("SELECT state FROM hub.task_transition WHERE task_id = %s ORDER BY seq", task)
    return [row[0] for row in found]


def session_states(desk: Desk, session: str) -> list[str]:
    found = desk.rows("SELECT state FROM hub.session_transition WHERE session_id = %s ORDER BY seq", session)
    return [row[0] for row in found]


def mains(desk: Desk, task: str) -> list[str]:
    found = desk.rows("SELECT id FROM hub.session WHERE task_id = %s AND depth = 0 ORDER BY created_at, id", task)
    return [str(row[0]) for row in found]


def rests(desk: Desk, task: str, session: str) -> bool:
    with desk.hub.pool.connection() as connection:
        return recovery.rests(connection, UUID(task), UUID(session))


def idle(desk: Desk) -> tuple[str, str]:
    """A task whose main session ended its turn."""
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working", "idle")
    return task, first


def child_of(desk: Desk, parent: str) -> str:
    """A subagent of the main session on its device, idle."""
    child = new_id()
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth,"
        " state, agent_kind, created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, 1,"
        " 'vm_assigning', agent_kind, created_at FROM hub.session WHERE id = %s",
        child,
        parent,
    )
    desk.walk(child, "prompt_delivering", "working", "idle")
    return child


@pytest.mark.parametrize(
    ("before", "pause"),
    [
        ((), "device_restart"),  # the runner paused the session first, then the guest's report came (the case)
        (("report",), "device_restart"),  # the guest's report came first: the runner's pause is refused afterwards
        ((), "vm_lost"),  # the VM vanished instead of stopping
    ],
)
def test_an_idle_main_session_whose_agent_exited_leaves_the_task_waiting(
    desk: Desk, task_signals: list[dict[str, Any]], before: tuple[str, ...], pause: str
) -> None:
    """The task stays `idle` (attention `done/idle`, "result"), never `failed`, and no `task.failed` is sent; the
    session row keeps the device's report, `failed` with `agent_exited`; no attempt is made (ADR-371 unchanged)."""
    task, first = idle(desk)
    task_signals.clear()
    if before:
        desk.transition(first, "failed", "agent_exited")
        with pytest.raises(TransitionRefused):
            desk.transition(first, "suspended", pause)
    else:
        desk.transition(first, "suspended", pause)
        desk.transition(first, "failed", "agent_exited")
    session = desk.session(first)
    assert (session["state"], session["state_reason"]) == ("failed", "agent_exited")
    found = desk.task(task)
    assert (found["state"], found["state_reason"]) == ("idle", None)
    assert attention(desk, task) == ("done", "idle")
    assert "failed" not in task_states(desk, task)
    assert [signal for signal in task_signals if signal.get("state") == "failed"] == []
    assert desk.rows("SELECT 1 FROM hub.notification WHERE task_id = %s AND kind = 'task.failed'", task) == []
    assert mains(desk, task) == [first]
    assert audit_rows(desk, "session.recovered") == []


def test_the_idle_subagent_that_fails_with_it_keeps_the_task_waiting(desk: Desk) -> None:
    """The case: the idle subagent in the same VM fails `agent_exited` one second after its parent. A child has no
    checkpoint, so it fails at once as before (its row says so); the task still waits for its next prompt."""
    task, first = idle(desk)
    child = child_of(desk, first)
    desk.transition(first, "suspended", "device_restart")
    desk.transition(first, "failed", "agent_exited")
    desk.hub.clock.advance(1)
    desk.transition(child, "failed", "agent_exited")
    assert (desk.session(child)["state"], desk.session(child)["state_reason"]) == ("failed", "agent_exited")
    assert desk.task(task)["state"] == "idle"
    assert mains(desk, task) == [first]


@pytest.mark.parametrize("case", ["other_reason", "plain_pause", "model_retry", "stopped_by_user"])
def test_what_still_fails_the_task(desk: Desk, task_signals: list[dict[str, Any]], case: str) -> None:
    """Unchanged: another failure reason (here `model_access_unavailable` without a model credential), a failure after
    a pause that was no stop of the VM, a session the runner owes the continuation of a turn a model error ended
    (`retry_wait_until`), and a session a person stopped: the stop moved it to `stopping` at once, so the transition
    before its failure is `stopping` and no ended turn (`recovery.rests` needs no check of the stop itself). The task
    is `failed` and says so."""
    task, first = idle(desk)
    reason = "agent_exited"
    if case == "other_reason":
        reason = "model_access_unavailable"
    elif case == "plain_pause":
        desk.transition(first, "suspended")
    elif case == "model_retry":
        desk.execute(
            "UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", desk.hub.clock().replace(year=2099), first
        )
        desk.transition(first, "suspended", "device_restart")
    else:
        desk.hub.clock.advance(1)
        response = desk.scene.writer.browser.post(f"/v1/sessions/{first}/control", json={"action": "stop"})
        assert response.status_code == 200, response.text
    desk.transition(first, "failed", reason)
    if case == "stopped_by_user":
        assert session_states(desk, first)[-2:] == ["stopping", "failed"]
    assert desk.task(task)["state"] == "failed"
    assert attention(desk, task)[0] == "blocked"
    assert any(signal.get("state") == "failed" for signal in task_signals)
    assert rests(desk, task, first) is False


def test_a_stop_sent_to_a_session_that_already_rests_keeps_the_task_waiting(desk: Desk) -> None:
    """A person's stop of a session that had already failed moves nothing (the session is final) and only leaves its
    audit row `session.control`: the session still rests and the task still waits. The pull request watch reads that
    row as a person's stop, so a conflict notice then waits for a person
    (`tests/platform/hub/contexts/test_pr_watch.py`)."""
    task, first = idle(desk)
    desk.transition(first, "suspended", "device_restart")
    desk.transition(first, "failed", "agent_exited")
    desk.hub.clock.advance(1)
    response = desk.scene.writer.browser.post(f"/v1/sessions/{first}/control", json={"action": "stop"})
    assert response.status_code == 200, response.text
    assert len(audit_rows(desk, "session.control")) == 1
    assert session_states(desk, first)[-2:] == ["suspended", "failed"]
    assert rests(desk, task, first) is True
    assert desk.task(task)["state"] == "idle"


@pytest.mark.parametrize("case", ["mid_turn", "cut", "pending"])
def test_a_failure_with_something_open_is_recovered_as_before(desk: Desk, case: str) -> None:
    """ADR-371 unchanged: a turn the agent's exit broke off, a turn the platform cut off before the report (its
    addendum of 2026-12-04), and an idle session with an undelivered prompt get the hub's attempt; the failed session
    itself never rests."""
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working")
    if case == "cut":
        desk.transition(first, "idle", "device_restart")
        desk.transition(first, "suspended", "device_restart")
    elif case == "pending":
        desk.transition(first, "idle")
        desk.hub.clock.advance(1)
        assert desk.prompt(desk.scene.writer, task).json()["session_id"] == first
    desk.transition(first, "failed", "agent_exited")
    assert rests(desk, task, first) is False
    lost, attempt = mains(desk, task)
    assert lost == first
    assert desk.task(task)["state"] == "scheduling"
    [recovered] = audit_rows(desk, "session.recovered")
    assert recovered[2] == attempt
