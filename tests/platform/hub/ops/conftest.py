"""Fixtures of the suites of the operations page (ADR-4753): the monitoring scene, the frames the hub publishes and the
network of the probe of the operations sources, in which no test reaches a real address."""

from __future__ import annotations

from tests.platform.hub.monitoring.conftest import desk, fleet, fresh_state, published, watch, world
from tests.platform.hub.opssources.conftest import network

__all__ = ["desk", "fleet", "fresh_state", "network", "published", "watch", "world"]
