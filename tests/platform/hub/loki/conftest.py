"""Fixtures of the production-logs suites (ADR-775): those of the operations suites, a double of the log store behind
the hub's client and the hub configured with a login at it."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace

import pytest

from agent_hub.config import LokiLogin
from agent_hub.loki import client
from tests.platform.hub.loki.support import PASSWORD, URL, USER, Logs, LogStore
from tests.platform.hub.operations.conftest import (
    desk,
    fleet,
    fresh_budget,
    fresh_chains,
    fresh_state,
    ops,
    outbox,
    published,
    world,
)
from tests.platform.hub.operations.support import Ops

__all__ = [
    "desk",
    "fleet",
    "fresh_budget",
    "fresh_chains",
    "fresh_state",
    "logs",
    "ops",
    "outbox",
    "published",
    "store",
    "world",
]


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> LogStore:
    """The log store double; the hub's client talks to it (`client.transport`)."""
    found = LogStore()
    monkeypatch.setattr(client, "transport", found.transport())
    return found


@pytest.fixture
def logs(ops: Ops, store: LogStore) -> Iterator[Logs]:
    """The scene with the hub's login at the log store configured."""
    state = ops.hub.app.state
    original = state.hub
    state.hub = replace(original, config=replace(original.config, loki=LokiLogin(URL, USER, PASSWORD)))
    yield Logs(ops, store)
    state.hub = original
