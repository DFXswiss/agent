"""Fixtures of the glance suites: those of the operations suites (a scene with a writer, a reader, a stranger and a
device, a task with its main session, the published frames)."""

from __future__ import annotations

from tests.platform.hub.operations.conftest import (
    desk,
    fleet,
    fresh_budget,
    fresh_chains,
    fresh_state,
    op_signals,
    ops,
    outbox,
    published,
    world,
)

__all__ = [
    "desk",
    "fleet",
    "fresh_budget",
    "fresh_chains",
    "fresh_state",
    "op_signals",
    "ops",
    "outbox",
    "published",
    "world",
]
