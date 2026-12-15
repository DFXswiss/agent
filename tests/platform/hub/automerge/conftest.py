"""Fixtures of the auto-merge suites (ADR-695): those of the contexts suites (devices with real keys, the tasks desk,
the watch of linked pull requests)."""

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
