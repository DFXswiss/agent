"""Fixtures of the start and re-run of workflows (`agent_hub.workflowruns`): those of the contexts suites, as the starts
of heavy checks take them, and the estate of `support.Estate` with its list of workflows (`support.LISTED`)."""

from __future__ import annotations

import pytest

from agent_hub.deliveryledger import sources
from agent_hub.workflowruns import catalog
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

from .support import HOOK, LISTED, Estate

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
def estate(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> Estate:
    """The estate; its hub expects one webhook, `HOOK`, since the test hub is configured for no App of its own."""
    monkeypatch.setattr(sources, "expected", lambda config: frozenset({HOOK}))
    monkeypatch.setattr(catalog, "WORKFLOWS", LISTED)
    return Estate(checkpoints)
