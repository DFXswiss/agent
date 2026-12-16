"""Fixtures of the urgency suites (ADR-1148): those of the models suites (the outbox scene of the billing suites and the
model-access helper `keys`), with the hub configuration bound for the decisions (`agent_hub.scheduler.settings`)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from agent_hub.scheduler import settings
from tests.platform.hub.models.conftest import (
    bill,
    desk,
    fleet,
    fresh_billing,
    fresh_binding,
    fresh_budget,
    fresh_chains,
    fresh_state,
    hub_config,
    keys,
    meter,
    op_signals,
    ops,
    outbox,
    published,
    start_credit,
    world,
)
from tests.platform.hub.models.support import Keys

__all__ = [
    "bill",
    "bound",
    "desk",
    "fleet",
    "fresh_billing",
    "fresh_binding",
    "fresh_budget",
    "fresh_chains",
    "fresh_state",
    "hub_config",
    "keys",
    "meter",
    "op_signals",
    "ops",
    "outbox",
    "published",
    "start_credit",
    "world",
]


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The configuration of the scene's hub bound, as the running hub binds it (every feature on: the test file)."""
    settings.bind(keys.hub.config)
    yield
    settings.unbind()
