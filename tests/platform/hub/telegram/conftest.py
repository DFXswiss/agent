"""Fixtures of the Telegram suite (U-HUB-telegram): fresh module state and recorded frames as in the agent suites, the
world, the fleet and the owner of a hosted orchestrator (`tests/platform/hub/telegram/support.py`)."""

from __future__ import annotations

import pytest

from tests.platform.hub.agents.conftest import fresh_state, published
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World
from tests.platform.hub.telegram.support import Bot

__all__ = ["bot", "fleet", "fresh_state", "published", "world"]


@pytest.fixture
def world(hub: HubHarness) -> World:
    return World(hub)


@pytest.fixture
def fleet(world: World) -> Fleet:
    return Fleet(world)


@pytest.fixture
def bot(world: World, fleet: Fleet) -> Bot:
    return Bot.build(world, fleet)
