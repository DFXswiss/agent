"""Fixtures of the read routes of the core pull requests (ADR-1137 section 7): the credentials desk (a scene with an
organization, its members and a stranger) with fresh caches and recorded frames."""

from __future__ import annotations

from tests.platform.hub.credentials.conftest import desk, fresh_state, published

__all__ = ["desk", "fresh_state", "published"]
