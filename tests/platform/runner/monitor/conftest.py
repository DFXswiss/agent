"""Fixtures of the ADR-940 P2 runner suites (a monitor's operations, runs and wakes): a migrated store."""

from __future__ import annotations

import pytest


@pytest.fixture
def store_dsn(migrated_dsn: str) -> str:
    return migrated_dsn
