"""Fixtures of the automation suites (U-HUB-automation; ADR-906 section 8, work package WM-14): those of the tasks
suites, and the registries the suites read discovered anew for every test."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from agent_hub import signals as hub_signals
from agent_hub.notifications import kinds
from agent_hub.tasks import fields, query, reader
from agent_hub.workflows import conditions
from tests.platform.hub.tasks.conftest import desk, fresh_state, published, world

__all__ = ["desk", "discovered", "fresh_state", "published", "world"]


@pytest.fixture(autouse=True)
def discovered() -> Iterator[None]:
    """Every test starts and ends with the discovered task fields, per-reader fields, query fields, conditions,
    notification kinds and signal subscribers."""
    for registry in (fields, reader, query, conditions, kinds, hub_signals):
        registry.configure()
    yield
    for registry in (fields, reader, query, conditions, kinds, hub_signals):
        registry.configure()
