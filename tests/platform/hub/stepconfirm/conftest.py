"""Fixtures of the step confirmation suites (ADR-1750 gap G1): those of the contexts suites (devices with real keys,
the tasks desk), so a test has a user's local agent, the user's hosted orchestrator and an agent of a session."""

from __future__ import annotations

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
