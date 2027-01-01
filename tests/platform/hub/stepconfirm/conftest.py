"""Fixtures of the step confirmation suites (ADR-1750 gap G1): those of the contexts suites (devices with real keys,
the tasks desk), so a test has a user's local agent, the user's hosted orchestrator and an agent of a session."""

from __future__ import annotations

import pytest

from agent_hub.agents import scope
from tests.platform.hub.automerge.support import hub_keys
from tests.platform.hub.contexts.conftest import (
    checkpoints,
    desk,
    fleet,
    fresh_chains,
    fresh_state,
    outbox,
    published,
    task_signals,
    world,
)

__all__ = [
    "checkpoints",
    "desk",
    "fleet",
    "fresh_chains",
    "fresh_state",
    "hub_keys",
    "outbox",
    "published",
    "task_signals",
    "world",
]


@pytest.fixture(autouse=True)
def gated_revoke(monkeypatch: pytest.MonkeyPatch) -> None:
    """The revoke of an agent behind the gate again, as the sample step of these suites (`test_step_confirmation`): it
    needs neither a body nor a ceremony of its own, and the gate decides every step alike."""
    gated = {**scope.ORCHESTRATOR_EXCEPTIONS, ("DELETE", "/v1/me/agents/{agent_id}"): "the sample step of these suites"}
    monkeypatch.setattr(scope, "ORCHESTRATOR_EXCEPTIONS", gated)
