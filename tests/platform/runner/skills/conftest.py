"""Fixtures of the skills suites (ADR-433): a migrated store."""

from __future__ import annotations

import pytest


@pytest.fixture
def store_dsn(migrated_dsn: str) -> str:
    return migrated_dsn
