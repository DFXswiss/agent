"""Fixtures of the coordinator suites (ADR-1417): those of the modes suites."""

from __future__ import annotations

import pytest

from agent_hub.features import HUB_LEADS_PULLS, Switches
from tests.platform import feature_switches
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


@pytest.fixture
def switches() -> Switches | None:
    """The suites of the mode a person chooses run with `hub_leads_pulls` off, which changes the steps of every head;
    `test_leads.py` tests the switch."""
    return feature_switches.without(HUB_LEADS_PULLS)
