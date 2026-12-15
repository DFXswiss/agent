"""Fixtures of the boards suite (U-HUB-boards; ADR-906 section 3, work package WM-05): those of the tasks suites, and
the registries the suite reads discovered anew for every test."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from agent_hub.tasks import fields, query, reader
from agent_hub.workflows import conditions
from tests.platform.hub.tasks.conftest import desk, fresh_state, published, world

__all__ = ["desk", "discovered", "fresh_state", "published", "world"]


@pytest.fixture(autouse=True)
def discovered() -> Iterator[None]:
    """Every test starts and ends with the discovered task fields, per-reader fields, query fields and conditions."""
    for registry in (fields, reader, query, conditions):
        registry.configure()
    yield
    for registry in (fields, reader, query, conditions):
        registry.configure()
