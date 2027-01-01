"""Fixtures of the ADR-904 S1b runner suites (`web.request`): a migrated store."""

from __future__ import annotations

import pytest


@pytest.fixture
def store_dsn(migrated_dsn: str) -> str:
    return migrated_dsn
