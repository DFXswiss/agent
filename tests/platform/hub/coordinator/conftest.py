"""Fixtures of the coordinator suites (ADR-1417): those of the modes suites, and `leads`.

The suites of the mode a person chooses run in a workgroup without the setting `hub.wg_hub_leads` (its default: the hub
leads no pull request), which changes the steps of every head; a suite of a hub that leads asks for `leads`."""

from __future__ import annotations

import pytest

from tests.platform.hub.coordinator.support import lead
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
def leads(request: pytest.FixtureRequest) -> None:
    """The scene's workgroup leads its pull requests, for a test that has the hub (`ops`); a module of a hub that leads
    names it with `pytestmark = pytest.mark.usefixtures("leads")`."""
    if "ops" in request.fixturenames:
        lead(request.getfixturevalue("ops").desk)
