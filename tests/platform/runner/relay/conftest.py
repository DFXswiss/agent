"""Fixtures of the central model relay suites (ADR-538 section 3a): a migrated runner store."""

from __future__ import annotations

import pytest


@pytest.fixture
def store_dsn(migrated_dsn: str) -> str:
    return migrated_dsn
