"""Fixtures of the workflows suite (U-HUB-workflows; ADR-906 section 1): those of the tasks suites, and the
registries the suite reads discovered anew for every test."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from agent_hub.tasks import fields
from agent_hub.workflows import conditions
from tests.platform.hub.tasks.conftest import desk, fresh_state, published, world

__all__ = ["desk", "discovered", "fresh_state", "published", "world"]


@pytest.fixture(autouse=True)
def discovered() -> Iterator[None]:
    """Every test starts and ends with the discovered task fields and transition conditions."""
    fields.configure()
    conditions.configure()
    yield
    fields.configure()
    conditions.configure()
