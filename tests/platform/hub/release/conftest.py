"""Fixtures of the release gate suites (ADR-1821): those of the merge request suites, and the trusted configuration
and relying party restored after every test."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from agent_hub.release import gate, trust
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
def no_trust() -> Iterator[None]:
    """Every test starts and ends with no trusted configuration in memory and no known relying party."""
    gate.forget()
    trust.install(None)
    yield
    gate.forget()
    trust.install(None)


@pytest.fixture
def two_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """The gate with a threshold of two distinct keys: how a request collects several approvals. The live threshold is
    one (`test_release_one_approval.py`); two are to return by a later decision (ADR-758)."""
    monkeypatch.setattr(gate, "REQUIRED", 2)


__all__ = [
    "checkpoints",
    "desk",
    "fail_closed",
    "fleet",
    "fresh_chains",
    "fresh_state",
    "hub_keys",
    "no_trust",
    "outbox",
    "published",
    "task_signals",
    "two_keys",
    "world",
]
