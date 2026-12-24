"""Fixtures of the credentials suite (U-HUB-credentials): the desk, recorded frames, fresh caches and the bound
configuration of the access decisions; and the estates of the login scenes of the occupancy
(`tests/platform/hub/credentials/occupancy_logins.py`) with the fixtures of V48's and M54's own measurements they build
on (`volume` and `first`)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from agent_hub.device import signals as device_signals
from agent_hub.device import state
from agent_hub.orgs import logs
from agent_hub.scheduler import settings
from agent_hub.stream import publish
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.credentials.occupancy_logins import device_estate, owner_estate
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.credentials.test_own_login_store_timing import volume
from tests.platform.hub.credentials.test_program_login_store_timing import first
from tests.platform.hub.images.occupancy_switch import central_images
from tests.platform.hub.orgs.support import World

__all__ = [
    "bound",
    "central_images",
    "desk",
    "device_estate",
    "first",
    "fresh_state",
    "owner_estate",
    "published",
    "volume",
]


@pytest.fixture(autouse=True)
def fresh_state() -> Iterator[None]:
    """No cached logs, discovered sections and no bound hub context from another test."""
    for cache in (logs.ORG_LOGS, logs.PLATFORM_LOGS):
        cache.clear()
    device_signals._context.clear()
    state.configure()
    yield
    device_signals.wait()
    device_signals._context.clear()
    state.configure()


@pytest.fixture
def published() -> Iterator[publish.MemoryPublisher]:
    """A fresh in-process publisher that records every live frame."""
    recorder = publish.MemoryPublisher()
    previous = publish.set_publisher(recorder)
    yield recorder
    publish.set_publisher(previous)


@pytest.fixture
def bound(desk: Desk) -> Iterator[None]:
    """The configuration the access decisions of placed sessions need, bound (the timing tests of the second program's
    login, `login_timing.py`)."""
    settings.bind(desk.hub.config)
    yield
    settings.unbind()


@pytest.fixture
def desk(hub: HubHarness, published: publish.MemoryPublisher) -> Desk:
    """The desk; the frames of building its scene are dropped."""
    built = Desk.build(World(hub))
    published.clear()
    return built
