"""HOT-44: one table of session transitions for hub and runner.

The hub refused transitions the runner reports (`runner.sync item_rejected item_kind=session_transition
error=request_invalid`): `agent_hub.sessions.derive.step` and `agent_runner.sessions.records.allowed` were two
independent rule sets, and the table of `contracts/enums/session-states.json` was a third one that neither read. These
tests compare all three for every pair of states, so a change on one side fails here until the others follow.
"""

from __future__ import annotations

import itertools

import pytest

from agent_hub.sessions import derive
from agent_runner.sessions import records
from tests.platform.contracts.harness import CONTRACTS, load_json

STATES: list[str] = load_json(CONTRACTS / "enums" / "session-states.json")["states"]
CONTRACT: dict[str, list[str]] = load_json(CONTRACTS / "enums" / "session-states.json")["transitions"]
PAIRS = [(current, new) for current, new in itertools.product(STATES, STATES) if current != new]


def test_both_sides_know_the_same_states() -> None:
    assert list(derive.STATES) == STATES
    assert set(records.STATES) == set(STATES)
    assert tuple(records.START_CHAIN) == derive.STARTUP
    assert records.FINAL == derive.FINAL


def test_the_hub_table_is_the_contract() -> None:
    assert {state: list(targets) for state, targets in derive.TRANSITIONS.items()} == CONTRACT


@pytest.mark.parametrize(("current", "new"), PAIRS)
def test_hub_and_runner_allow_the_same_transitions(current: str, new: str) -> None:
    """A transition the runner writes into its outbox is one the hub stores, and the other way round."""
    runner = records.allowed(current, new)
    hub = derive.step(current, new) == derive.ALLOWED
    contract = new in CONTRACT[current]
    assert runner == hub == contract, f"{current} -> {new}: runner {runner}, hub {hub}, contract {contract}"


@pytest.mark.parametrize("state", STATES)
def test_a_repeated_state_is_no_transition_on_both_sides(state: str) -> None:
    assert not records.allowed(state, state)
    assert derive.step(state, state) == derive.SAME


@pytest.mark.parametrize(
    ("current", "new"),
    [
        # billing.pause._pause and model.fallback.suspend: a credit or model quota pause interrupts a running turn
        ("working", "suspended"),
        # a guest `session.state` record the runner's journal loop takes (`records.advance` accepts any live state)
        ("resuming", "idle"),
        ("prompt_delivering", "idle"),
        ("suspended", "working"),
        ("idle", "resuming"),
    ],
)
def test_the_transitions_the_hub_refused_on_the_old_stand(current: str, new: str) -> None:
    """The runner writes these into its outbox; the hub of release 40 refused each with `request_invalid`."""
    assert records.allowed(current, new)
    assert derive.step(current, new) == derive.ALLOWED
