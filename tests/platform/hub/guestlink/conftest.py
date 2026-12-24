"""Fixtures of the guest link suite (ML-06, first part): the world and the fleet of one running hub, with a platform
device, its signed client and an unsigned client for the guest (`tests/platform/hub/guestlink/support.py`)."""

from __future__ import annotations

import pytest

from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.guestlink.support import Bench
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
