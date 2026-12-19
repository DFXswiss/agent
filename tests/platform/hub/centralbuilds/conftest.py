"""Fixtures of the central image builds (ADR-538 section 4c): the credentials desk with fresh caches and recorded
frames, as the central-executor suite takes it. The test hub of this package is a `prd` hub: the central builds of a
real repository run only there (ADR-1778), and `test_routes.py` names the other environments itself."""

from __future__ import annotations

import pytest

from agent_hub.features import FEATURES, Switches
from tests.platform.hub.credentials.conftest import desk, fresh_state, published

__all__ = ["desk", "fresh_state", "published"]


@pytest.fixture
def switches() -> Switches:
    """A `prd` hub with every feature on, as the test hub on `localhost` has them (`tests/platform/hub/conftest.py`)."""
    return Switches("prd", frozenset(FEATURES))
