"""Fixtures of the suites of the operations page (ADR-4753): the monitoring scene, the frames the hub publishes and the
network of the probe of the operations sources, in which no test reaches a real address."""

from __future__ import annotations

import pytest

from agent_hub.ops import jobs
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.monitoring.conftest import desk, fleet, fresh_state, published, watch, world
from tests.platform.hub.opssources.conftest import network

__all__ = ["desk", "fleet", "fresh_state", "network", "published", "watch", "world"]


@pytest.fixture(autouse=True)
def first_passes(hub: HubHarness, monkeypatch: pytest.MonkeyPatch) -> None:
    """What a process knows of its events and passes (`agent_hub.ops.told`, `agent_hub.ops.watch`) begins anew with
    every test and is timed by the hub's clock."""
    monkeypatch.setattr("agent_hub.ops.told.clock", lambda: hub.clock().timestamp())
    for found in jobs.WATCHES.values():
        found.reset()
