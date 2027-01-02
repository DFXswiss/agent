"""Fixtures of the retention area tests (ADR-027 section 6)."""

from __future__ import annotations

import pytest


@pytest.fixture
def store_dsn(migrated_dsn: str) -> str:
    """A migrated runner store."""
    return migrated_dsn
