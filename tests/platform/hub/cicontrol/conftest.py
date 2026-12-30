"""Fixtures of the CI controller of the hub (`agent_hub.cicontrol`): those of the contexts suites (devices with real
keys, the tasks desk), as the suites of the starts of checks take them."""

from __future__ import annotations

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
    "outbox",
    "published",
    "task_signals",
    "world",
]
