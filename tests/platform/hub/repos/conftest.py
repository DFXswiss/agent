"""Fixtures of the repository overview suite (ADR-1035): the credentials desk with fresh caches and recorded frames."""

from __future__ import annotations

from typing import Any

from tests.platform.hub.credentials.conftest import desk, fresh_state, published

Json = dict[str, Any]

__all__ = ["Json", "desk", "fresh_state", "published"]
