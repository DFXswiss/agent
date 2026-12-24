"""Fixtures of this suite: those of the tasks suites (`tests/platform/hub/tasks/conftest.py`) and the estate of the
occupancy scenes of the task routes (`tests/platform/hub/scheduler/occupancy_calls.py`)."""

from __future__ import annotations

from tests.platform.hub.images.occupancy_switch import central_images
from tests.platform.hub.scheduler.occupancy_calls import scheduler_estate
from tests.platform.hub.tasks.conftest import desk, fleet, fresh_state, published, task_signals, world

__all__ = ["central_images", "desk", "fleet", "fresh_state", "published", "scheduler_estate", "task_signals", "world"]
