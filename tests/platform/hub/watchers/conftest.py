"""Fixtures of the watchers suites (U-HUB-watchers; ADR-906 section 9, work package WM-16a): the board scene of the
notification suites (an org with `admin`, `writer`, `reader` and the workgroup `wg`), recorded frames, a bound
notification worker and the registries as the app discovers them."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from agent_hub import signals as hub_signals
from agent_hub.notifications import kinds, signals
from agent_hub.stream import publish
from agent_hub.tasks import fields, reader
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.events.support import Scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.whiteboards.support import Board


@pytest.fixture(autouse=True)
def discovered() -> Iterator[None]:
    """Every test starts and ends with the discovered registries and subscribers."""
    for registry in (kinds, fields, reader, hub_signals):
        registry.configure()
    yield
    for registry in (kinds, fields, reader, hub_signals):
        registry.configure()


@pytest.fixture
def scene(hub: HubHarness) -> Scene:
    return Scene.build(World(hub))


@pytest.fixture
def board(scene: Scene) -> Board:
    return Board.build(scene)


@pytest.fixture
def published() -> Iterator[publish.MemoryPublisher]:
    recorder = publish.MemoryPublisher()
    previous = publish.set_publisher(recorder)
    yield recorder
    publish.set_publisher(previous)


@pytest.fixture
def bound(hub: HubHarness) -> Iterator[None]:
    """The notification subscribers work with the running hub's context (unbound again afterwards)."""
    signals.bind(hub.app.state.hub)
    yield
    signals.wait()
    signals.bind(None)
