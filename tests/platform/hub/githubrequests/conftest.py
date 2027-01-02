"""Fixtures of the suites of the general GitHub request (ADR-5867): those of the release gate suites."""

from __future__ import annotations

from tests.platform.hub.release.conftest import (
    checkpoints,
    desk,
    fail_closed,
    fleet,
    fresh_chains,
    fresh_state,
    hub_keys,
    no_trust,
    outbox,
    published,
    task_signals,
    world,
)

__all__ = [
    "checkpoints",
    "desk",
    "fail_closed",
    "fleet",
    "fresh_chains",
    "fresh_state",
    "hub_keys",
    "no_trust",
    "outbox",
    "published",
    "task_signals",
    "world",
]
