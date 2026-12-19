"""Fixtures of the release gate suites (ADR-1821): those of the merge request suites, and the fail-closed mailbox seam
and relying party restored after every test."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from agent_hub.release import gate, targets
from tests.platform.hub.merging.conftest import (
    checkpoints,
    desk,
    fail_closed,
    fleet,
    fresh_chains,
    fresh_state,
    hub_keys,
    outbox,
    published,
    task_signals,
    world,
)


@pytest.fixture(autouse=True)
def no_mailbox() -> Iterator[None]:
    """Every test starts with no mailbox (`targets.Unbuilt`) and no known relying party, and ends with the shipped
    source (`targets.built`, chosen again on first use)."""
    targets.configure(targets.Unbuilt())
    gate.forget()
    yield
    targets.configure()
    gate.forget()


__all__ = [
    "checkpoints",
    "desk",
    "fail_closed",
    "fleet",
    "fresh_chains",
    "fresh_state",
    "hub_keys",
    "no_mailbox",
    "outbox",
    "published",
    "task_signals",
    "world",
]
