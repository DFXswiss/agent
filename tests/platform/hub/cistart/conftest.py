"""Fixtures of the starts of heavy checks (`agent_hub.cistart`): those of the contexts suites (devices with real keys,
the tasks desk, the watch of linked pull requests), as the merge request suites take them."""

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
