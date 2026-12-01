"""Fixtures of the storage suite (HOT-37, ADR-111)."""

from __future__ import annotations

import pytest

from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.storage.support import Store


@pytest.fixture
def store(hub: HubHarness) -> Store:
    """Rows for the storage rules in the running test hub's database."""
    return Store(hub)
