"""Fixtures of the central image builds (ADR-538 section 4c): the credentials desk with fresh caches and recorded
frames, as the central-executor suite takes it."""

from __future__ import annotations

from tests.platform.hub.credentials.conftest import desk, fresh_state, published

__all__ = ["desk", "fresh_state", "published"]
