"""Fixtures of the images suite (ADR-2020 D-2020-8, ML-05): the world and the fleet of one running hub, the bench of
two platform devices with their signed clients, and the placement's real scene
(`tests/platform/hub/images/support.py`)."""

from __future__ import annotations

import pytest

from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.images.support import Bench, Placing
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


@pytest.fixture
def placing(world: World) -> Placing:
    return Placing.build(world)
