"""Fixtures of the suites of a user's orchestrators: those of the contexts suites, and the orchestrators themselves."""

from __future__ import annotations

import pytest

from tests.platform.hub.automerge.support import hub_keys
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
from tests.platform.hub.orchestration.support import Crew

__all__ = [
    "checkpoints",
    "crew",
    "desk",
    "fleet",
    "fresh_chains",
    "fresh_state",
    "hub_keys",
    "outbox",
    "published",
    "task_signals",
    "world",
]


@pytest.fixture
def crew(checkpoints: Checkpoints) -> Crew:
    return Crew(checkpoints)
