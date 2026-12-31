"""U-HUB-tasks (state machine): every pair of session states and the derived task state of 02-data-model.md
section 2.4.1."""

from __future__ import annotations

import json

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
    resync_step,
    step,
    task_state,
)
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


@pytest.mark.parametrize(
    ("closed", "working", "session", "reason", "expected"),
    [
        (True, True, main("working"), None, ("closed", None)),
        (False, True, main("idle"), None, ("working", None)),
        (False, True, main("failed", "oom"), None, ("working", None)),
        (False, False, None, "device_offline", ("scheduling", "device_offline")),
        (False, False, main("requested", placed=False), "capacity_exhausted", ("scheduling", "capacity_exhausted")),
        (False, False, main("requested"), "device_offline", ("starting", None)),
        (False, False, main("prompt_delivering"), None, ("starting", None)),
        (False, False, main("resuming"), None, ("starting", None)),
        (False, False, main("idle"), None, ("idle", None)),
        (False, False, main("suspended"), None, ("idle", None)),
        (False, False, main("stopping"), None, ("idle", None)),
        (False, False, main("stopped"), None, ("idle", None)),
        (False, False, main("failed", "vm_start_failed"), None, ("failed", "vm_start_failed")),
    ],
)
def test_task_derivation(
    closed: bool, working: bool, session: MainSession | None, reason: str | None, expected: tuple[str, str | None]
) -> None:
    assert task_state(closed=closed, any_working=working, main=session, scheduling_reason=reason) == expected


@pytest.mark.parametrize("stop", sorted(MODEL_STOP_REASONS))
def test_a_stop_by_the_model_provider_is_the_reason_of_an_idle_task_only(stop: str) -> None:
    """ADR-4581: the stop that holds a live session is the reason of a task that is `idle`, never of one that works,
    starts, failed or is closed; anything else than a reason of the closed list is no reason."""

    def derived(working: bool, session: MainSession | None, found: str | None = stop) -> tuple[str, str | None]:
        return task_state(closed=False, any_working=working, main=session, scheduling_reason=None, model_stop=found)

    assert derived(False, main("idle", stop)) == ("idle", stop)
    assert derived(False, main("suspended")) == ("idle", stop)
    assert derived(False, main("stopped")) == ("idle", stop)  # the stop holds a subagent that still lives
    assert derived(True, main("idle", stop)) == ("working", None)
    assert derived(False, main("resuming")) == ("starting", None)
    assert derived(False, main("failed", "oom")) == ("failed", "oom")
    assert derived(False, main("idle"), "idle_timeout") == ("idle", None)
    assert derived(False, main("idle"), None) == ("idle", None)
    assert task_state(closed=True, any_working=False, main=main("idle"), scheduling_reason=None, model_stop=stop) == (
        "closed",
        None,
    )


def test_the_stops_of_hub_and_runner_and_the_contract_are_the_same() -> None:
    """The runner names the reason of the `idle` transition, the hub reads it and the contract lists it."""
    common = json.loads((CONTRACTS / "common.json").read_text(encoding="utf-8"))["$defs"]
    assert set(common["model_stop_reason"]["enum"]) == MODEL_STOP_REASONS
    assert runner_journal.MODEL_STOPS == MODEL_STOPS
    assert set(MODEL_STOPS) < STOP_ERRORS
    assert not MODEL_STOP_REASONS & set(common["session_failure_reason"]["enum"])
