"""Fixtures of the suites of the operations page (ADR-4753): the monitoring scene, the frames the hub publishes and the
network of the probe of the operations sources, in which no test reaches a real address."""

from __future__ import annotations

import pytest

from agent_hub.ops import jobs, store
from tests.platform.hub.monitoring.conftest import desk, fleet, fresh_state, published, watch, world
from tests.platform.hub.opssources.conftest import network

__all__ = ["desk", "fleet", "fresh_state", "network", "published", "watch", "world"]


@pytest.fixture(autouse=True)
def one_clock(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """The writers take the time of the test's hub, not PostgreSQL's."""
    if "hub" in request.fixturenames:
        hub = request.getfixturevalue("hub")
        monkeypatch.setattr(store, "clock", lambda _connection: hub.clock())


@pytest.fixture(autouse=True)
def first_passes() -> None:
    """What a process knows of its passes (`agent_hub.ops.watch`) begins anew with every test."""
    for found in jobs.WATCHES.values():
        found.reset()
