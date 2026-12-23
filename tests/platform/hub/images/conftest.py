"""Fixtures of the images suite (ADR-2020 D-2020-8, ML-05): the world and the fleet of one running hub, with two
platform devices and their signed clients (`tests/platform/hub/images/support.py`)."""

from __future__ import annotations

import pytest

from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.images.support import Bench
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
