"""Fixtures of the cost monitoring suites (U-HUB-costs, ADR-1010): those of the billing suites - an org with `admin`,
`writer`, `reader`, `stranger` and two online org devices, whose `usage` and `runtime` items run through the real
outbox - with a hub that honours the feature mark `switched_off` (`tests/platform/hub/conftest.py`)."""

from __future__ import annotations

import dataclasses

import pytest

from agent_hub.config import HubConfig, load_config
from agent_hub.features import Switches
from tests.platform.hub.billing.conftest import (
    bill,
    desk,
    fleet,
    fresh_billing,
    fresh_binding,
    fresh_budget,
    fresh_chains,
    fresh_state,
    meter,
    op_signals,
    ops,
    outbox,
    published,
    world,
)
from tests.platform.hub.conftest import HubDatabase, hub_environ

__all__ = [
    "bill",
    "desk",
    "fleet",
    "fresh_billing",
    "fresh_binding",
    "fresh_budget",
    "fresh_chains",
    "fresh_state",
    "hub_config",
    "meter",
    "op_signals",
    "ops",
    "outbox",
    "published",
    "world",
]


@pytest.fixture
def hub_config(migrated_db: HubDatabase, switches: Switches | None) -> HubConfig:
    """The billing suites' hub (no platform budget) with the features of the test's mark."""
    config = load_config(hub_environ(migrated_db, AGENT_HUB_PLATFORM_BUDGET_USD_PER_ORG_DAY=""))
    return config if switches is None else dataclasses.replace(config, features=switches)
