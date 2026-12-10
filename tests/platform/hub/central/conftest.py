"""Fixtures of the central-executor suite (ADR-538 step P1): the credentials desk with fresh caches and recorded
frames."""

from __future__ import annotations

from tests.platform.hub.credentials.conftest import desk, fresh_state, published

__all__ = ["desk", "fresh_state", "published"]
