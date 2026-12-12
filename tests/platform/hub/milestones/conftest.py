"""Fixtures of the milestones suites (ADR-1049): the board and fresh module state."""

from __future__ import annotations

import pytest

from agent_hub.orgs import logs
from agent_hub.platform import log as platform_log
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.milestones.support import Board
from tests.platform.hub.orgs.support import World


@pytest.fixture(autouse=True)
def fresh_logs() -> None:
    for cache in (logs.ORG_LOGS, logs.PLATFORM_LOGS, platform_log.CACHE):
        cache.clear()


@pytest.fixture
def world(hub: HubHarness) -> World:
    return World(hub)


@pytest.fixture
def board(world: World) -> Board:
    return Board.build(world)
