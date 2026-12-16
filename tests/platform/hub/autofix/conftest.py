"""Fixtures of the auto-fix suites (ADR-1088): those of the contexts suites (devices with real keys, the tasks desk,
the watch of linked pull requests) and the double of the central pull request state bound for each test (`pulls`)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from agent_hub.autofix import pulls as port
from tests.platform.hub.autofix.pulls_double import PullsDouble, bound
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

__all__ = [
    "checkpoints",
    "default_binding",
    "desk",
    "fleet",
    "fresh_chains",
    "fresh_state",
    "outbox",
    "published",
    "pulls",
    "task_signals",
    "world",
]


@pytest.fixture(autouse=True)
def default_binding() -> Iterator[None]:
    """Every test ends with ADR-1137's tables bound again, as at the hub's start (a test may unbind them)."""
    yield
    port.bind_default()


@pytest.fixture
def pulls() -> Iterator[PullsDouble]:
    """The double of the central pull request state, bound for the test."""
    with bound() as double:
        yield double
