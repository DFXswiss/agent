"""Fixtures of this suite: those of the tasks suites (`tests/platform/hub/tasks/conftest.py`) and the operations helper
with its outbox (`tests/platform/hub/operations/conftest.py`), which creates the subagents of
`test_replaced_start.py`."""

from __future__ import annotations

from tests.platform.hub.operations.conftest import fresh_budget, fresh_chains, ops, outbox
from tests.platform.hub.tasks.conftest import desk, fleet, fresh_state, published, task_signals, world

__all__ = [
    "desk",
    "fleet",
    "fresh_budget",
    "fresh_chains",
    "fresh_state",
    "ops",
    "outbox",
    "published",
    "task_signals",
    "world",
]
