"""Fixtures of this suite: those of the tasks suites (`tests/platform/hub/tasks/conftest.py`) and the operations of a
session with children (`ops`, `tests/platform/hub/operations/conftest.py`)."""

from __future__ import annotations

from tests.platform.hub.operations.conftest import ops, outbox
from tests.platform.hub.tasks.conftest import desk, fleet, fresh_state, published, task_signals, world

__all__ = ["desk", "fleet", "fresh_state", "ops", "outbox", "published", "task_signals", "world"]
