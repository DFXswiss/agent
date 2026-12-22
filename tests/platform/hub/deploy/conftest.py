"""Fixtures of the deploy suite (U-HUB-deploy): those of the credentials suite and the bench of `support.py`."""

from __future__ import annotations

import pytest

from tests.platform.hub.credentials.conftest import desk, fresh_state, published
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.deploy.support import Bench

__all__ = ["bench", "desk", "fresh_state", "published"]


@pytest.fixture
def bench(desk: Desk) -> Bench:
    return Bench(desk)
