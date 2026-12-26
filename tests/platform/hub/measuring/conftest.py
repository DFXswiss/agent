"""Fixtures of the measuring runs: the credentials desk (a scene with an organization, its members and a stranger), and
the world and the devices the placement builds its own scene from (`test_place.py`)."""

from __future__ import annotations

from tests.platform.hub.credentials.conftest import desk, fresh_state, published
from tests.platform.hub.tasks.conftest import fleet, world

__all__ = ["desk", "fleet", "fresh_state", "published", "world"]
