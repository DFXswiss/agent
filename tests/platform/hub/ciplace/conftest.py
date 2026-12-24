"""Fixtures of the placement of CI checks (ML-20): those of the capacity suites (`tests/platform/hub/capacity`), whose
hub runs with every feature on but the one-core rule of every work VM."""

from __future__ import annotations

from tests.platform.hub.capacity.conftest import desk, fleet, fresh_state, published, switches, task_signals, world
from tests.platform.hub.images.occupancy_switch import central_images

__all__ = ["central_images", "desk", "fleet", "fresh_state", "published", "switches", "task_signals", "world"]
