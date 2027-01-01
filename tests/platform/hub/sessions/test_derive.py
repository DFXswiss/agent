"""U-HUB-tasks (state machine): every pair of session states and the derived task state of 02-data-model.md
section 2.4.1."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from agent_guest.policy import STOP_ERRORS
from agent_hub.sessions.derive import (
    ALLOWED,
    MODEL_STOP_REASONS,
    MODEL_STOPS,
    REFUSED,
    SAME,
    STARTUP,
    STATES,
    MainSession,
    TaskState,
    resync_step,
    stands_still,
    step,
    task_state,
)
from agent_hub.sessions.work import Parts, Wait
from agent_runner.sessions import journal as runner_journal
from tests.platform.contracts.harness import CONTRACTS


def expected_step(current: str, new: str) -> str:
    """HOT-44: the runner's rules (`agent_runner.sessions.records.allowed`) - one table for hub and runner."""
    if new == current:
        return SAME
    if current in ("stopped", "failed"):
        return REFUSED
    if current == "stopping":
        return ALLOWED if new in ("stopped", "failed") else REFUSED
    if new in STARTUP:
        return ALLOWED if current in STARTUP and STARTUP.index(new) > STARTUP.index(current) else REFUSED
    return ALLOWED


@pytest.mark.parametrize("current", STATES)
@pytest.mark.parametrize("new", STATES)
def test_every_pair_of_states(current: str, new: str) -> None:
    assert step(current, new) == expected_step(current, new)


@pytest.mark.parametrize(
    ("current", "new", "result"),
    [
        ("requested", "vm_assigning", ALLOWED),
        ("requested", "agent_starting", ALLOWED),
        ("vm_ready", "vm_assigning", REFUSED),
        ("prompt_delivering", "working", ALLOWED),
        # HOT-44: what the runner reports and the hub refused with `request_invalid` before
        ("prompt_delivering", "idle", ALLOWED),  # an agent that comes up without a turn
        ("working", "suspended", ALLOWED),  # a credit or model quota pause interrupts a running turn
        ("working", "resuming", ALLOWED),
        ("idle", "resuming", ALLOWED),
        ("suspended", "working", ALLOWED),
        ("suspended", "idle", ALLOWED),
        ("resuming", "idle", ALLOWED),  # a resumed agent without a prompt
        ("agent_starting", "suspended", ALLOWED),
        ("working", "agent_starting", REFUSED),  # never back into the start chain
        ("resuming", "sandbox_ready", REFUSED),
        ("stopping", "working", REFUSED),
        ("stopping", "idle", REFUSED),
        ("stopping", "stopped", ALLOWED),
        ("stopped", "failed", REFUSED),
        ("failed", "stopped", REFUSED),
        ("working", "working", SAME),
        ("working", "dancing", REFUSED),
    ],
)
def test_named_transitions(current: str, new: str, result: str) -> None:
    assert step(current, new) == result


@pytest.mark.parametrize("current", STATES)
@pytest.mark.parametrize("new", STATES)
def test_a_resync_takes_the_full_state_unless_the_session_ends(current: str, new: str) -> None:
    """HOT-44: the runner's full current state after a refused transition is taken from every state that has not
    begun to end; `stopping` (often set by the hub itself) and the final states keep their rules."""
    if current in ("stopping", "stopped", "failed"):
        assert resync_step(current, new) == step(current, new)
    else:
        assert resync_step(current, new) == (SAME if new == current else ALLOWED)
    assert resync_step(current, "dancing") == REFUSED
    assert resync_step("dancing", new) == REFUSED


def main(state: str, reason: str | None = None, placed: bool = True) -> MainSession:
    return MainSession(state=state, state_reason=reason, placed=placed)


AWAY = datetime(2026, 12, 31, 10, 0, tzinfo=UTC)
BEGUN = datetime(2026, 12, 31, 11, 0, tzinfo=UTC)
NOTHING = Parts()
WORKS = Parts(works=True)
WAITS = Parts(waits=(Wait("test_vm", BEGUN), Wait("checks", BEGUN)))
SILENT = Parts(waits=(Wait("device_silent", AWAY), Wait("test_vm", BEGUN)))
MIXED = Parts(works=True, waits=(Wait("device_silent", AWAY), Wait("test_vm", BEGUN)))
PENDING = TaskState("pending", "test_vm", BEGUN)
UNKNOWN = TaskState("unknown", "device_silent", AWAY)


@pytest.mark.parametrize(
    ("closed", "parts", "session", "reason", "expected"),
    [
        (True, WORKS, main("working"), None, TaskState("closed")),
        (True, WAITS, main("idle"), None, TaskState("closed")),
        (False, WORKS, main("idle"), None, TaskState("working")),
        (False, WORKS, main("failed", "oom"), None, TaskState("working")),
        # a part that works comes first, whatever else waits or is unknown
        (False, MIXED, main("idle"), None, TaskState("working")),
        (False, MIXED, main("requested", placed=False), "no_device", TaskState("working")),
        (False, NOTHING, None, "device_offline", TaskState("scheduling", "device_offline")),
        (
            False,
            WAITS,
            main("requested", placed=False),
            "capacity_exhausted",
            TaskState("scheduling", "capacity_exhausted"),
        ),
        (
            False,
            SILENT,
            MainSession("working", None, True, interrupted=True),
            None,
            TaskState("scheduling", "device_failed"),
        ),
        (False, WAITS, main("requested"), "device_offline", TaskState("starting")),
        (False, WAITS, main("prompt_delivering"), None, TaskState("starting")),
        (False, SILENT, main("resuming"), None, TaskState("starting")),
        # nothing works: a silent device before a wait, both before the end and the rest of the main session
        *(
            (False, parts, main(state), None, expected)
            for parts, expected in ((SILENT, UNKNOWN), (WAITS, PENDING))
            for state in ("working", "idle", "suspended", "stopping", "stopped", "failed")
        ),
        (False, NOTHING, main("idle"), None, TaskState("idle")),
        (False, NOTHING, main("suspended"), None, TaskState("idle")),
        (False, NOTHING, main("stopping"), None, TaskState("idle")),
        (False, NOTHING, main("stopped"), None, TaskState("idle")),
        (False, NOTHING, main("failed", "vm_start_failed"), None, TaskState("failed", "vm_start_failed")),
    ],
)
def test_task_derivation(
    closed: bool, parts: Parts, session: MainSession | None, reason: str | None, expected: TaskState
) -> None:
    assert task_state(closed=closed, parts=parts, main=session, scheduling_reason=reason) == expected


@pytest.mark.parametrize("stop", sorted(MODEL_STOP_REASONS))
def test_a_stop_by_the_model_provider_is_the_reason_of_an_idle_task_only(stop: str) -> None:
    """ADR-4581: the stop that holds a live session is the reason of a task that is `idle`, with its time, never of one
    that works, waits, starts, failed or is closed; anything else than a reason of the closed list is no reason."""

    def derived(parts: Parts, session: MainSession | None, found: str | None = stop) -> TaskState:
        held = None if found is None else (found, BEGUN)
        return task_state(closed=False, parts=parts, main=session, scheduling_reason=None, model_stop=held)

    stopped = TaskState("idle", stop, BEGUN)
    assert derived(NOTHING, main("idle", stop)) == stopped
    assert derived(NOTHING, main("suspended")) == stopped
    assert derived(NOTHING, main("stopped")) == stopped  # the stop holds a subagent that still lives
    assert derived(WORKS, main("idle", stop)) == TaskState("working")
    assert derived(WAITS, main("idle", stop)) == PENDING
    # the continuation of the refused turn is a wait like any other, named when nothing else waits; the hub's own
    # continuation finds the task in that state as well (`stands_still`)
    continued = Parts(waits=(Wait("model_retry", BEGUN, BEGUN + timedelta(minutes=10)),))
    retrying = TaskState("pending", "model_retry", BEGUN)
    assert derived(continued, main("idle", stop)) == retrying
    assert derived(continued, main("idle"), None) == retrying
    assert derived(continued, main("failed", "oom")) == retrying  # a subagent's turn goes on
    assert stands_still("pending", "model_retry")
    assert stands_still("idle", stop)
    assert not stands_still("pending", "quota_wait")
    assert not stands_still("working", None)
    beside = Parts(waits=(*continued.waits, *WAITS.waits))
    assert derived(beside, main("idle", stop)) == PENDING
    assert derived(NOTHING, main("resuming")) == TaskState("starting")
    assert derived(NOTHING, main("failed", "oom")) == TaskState("failed", "oom")
    assert derived(NOTHING, main("idle"), "idle_timeout") == TaskState("idle")
    assert derived(NOTHING, main("idle"), None) == TaskState("idle")
    closed = task_state(closed=True, parts=NOTHING, main=main("idle"), scheduling_reason=None, model_stop=(stop, BEGUN))
    assert closed == TaskState("closed")


def test_the_stops_of_hub_and_runner_and_the_contract_are_the_same() -> None:
    """The runner names the reason of the `idle` transition, the hub reads it and the contract lists it."""
    common = json.loads((CONTRACTS / "common.json").read_text(encoding="utf-8"))["$defs"]
    assert set(common["model_stop_reason"]["enum"]) == MODEL_STOP_REASONS
    assert runner_journal.MODEL_STOPS == MODEL_STOPS
    assert set(MODEL_STOPS) < STOP_ERRORS
    assert not MODEL_STOP_REASONS & set(common["session_failure_reason"]["enum"])
