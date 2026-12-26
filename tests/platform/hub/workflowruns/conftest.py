"""Fixtures of the start and re-run of workflows (`agent_hub.workflowruns`): those of the contexts suites, as the starts
of heavy checks take them, and the estate of `support.Estate`."""

from __future__ import annotations

import pytest

from tests.platform.hub.contexts.conftest import (
    checkpoints,
    desk,
    fleet,
    fresh_chains,
    fresh_state,
    outbox,
    published,
    task_signals,
    world,
)
from tests.platform.hub.contexts.support import Checkpoints

from .support import Estate

__all__ = [
    "checkpoints",
    "desk",
    "fleet",
    "fresh_chains",
    "fresh_state",
    "outbox",
    "published",
    "task_signals",
    "world",
]


@pytest.fixture
def estate(checkpoints: Checkpoints) -> Estate:
    return Estate(checkpoints)
