"""Fixtures of the suites of a monitor's operations: those of the modes suites."""

from __future__ import annotations

from tests.platform.hub.images.occupancy_switch import central_images
from tests.platform.hub.modes.conftest import (
    desk,
    fleet,
    fresh_budget,
    fresh_chains,
    fresh_state,
    modes_test,
    op_signals,
    ops,
    outbox,
    published,
    world,
)

__all__ = [
    "central_images",
    "desk",
    "fleet",
    "fresh_budget",
    "fresh_chains",
    "fresh_state",
    "modes_test",
    "op_signals",
    "ops",
    "outbox",
    "published",
    "world",
]
