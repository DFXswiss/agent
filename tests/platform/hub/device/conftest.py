"""Fixtures of the device suites (U-HUB-device-api): the world, the fleet, recorded frames and fresh caches."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from agent_hub.device import pull, state
from agent_hub.device import signals as device_signals
from agent_hub.events import read
from agent_hub.orgs import logs
from agent_hub.stream import publish
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World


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


@pytest.fixture(autouse=True)
def page_time(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """The time of a page of events (`agent_hub.events.read.PAGE_SECONDS`) stands still, so what a page holds never
    depends on how fast the machine is; a test of that time sets its own `PAGE_SECONDS`. The timing tests keep the real
    clock: they judge the hub as it runs."""
    if request.node.get_closest_marker("timing") is None:
        for module in (read, pull):
            monkeypatch.setattr(module, "clock", lambda: 0.0)


@pytest.fixture
def world(hub: HubHarness) -> World:
    return World(hub)


@pytest.fixture
def fleet(world: World) -> Fleet:
    return Fleet(world)


@pytest.fixture
def published() -> Iterator[publish.MemoryPublisher]:
    """A fresh in-process publisher that records every live frame."""
    recorder = publish.MemoryPublisher()
    previous = publish.set_publisher(recorder)
    yield recorder
    publish.set_publisher(previous)
