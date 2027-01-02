"""Fixtures of the central-executor suites (ADR-538 step P2): a migrated store (the kit lives in `kit.py`)."""

from __future__ import annotations

import pytest


@pytest.fixture
def store_dsn(migrated_dsn: str) -> str:
    return migrated_dsn
