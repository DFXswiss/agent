"""Fixtures of the launcher suite (ADR-2020 section 4, ML-03): the world and the fleet of one running hub, with a
platform device and its signed client (`tests/platform/hub/launcher/support.py`)."""

from __future__ import annotations

import pytest

from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.launcher.support import Bench
from tests.platform.hub.orgs.support import World


@pytest.fixture
def world(hub: HubHarness) -> World:
    return World(hub)


@pytest.fixture
def fleet(world: World) -> Fleet:
    return Fleet(world)


@pytest.fixture
def bench(world: World, fleet: Fleet) -> Bench:
    return Bench.build(world, fleet)
