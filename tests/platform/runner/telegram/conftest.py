"""Fixtures of the Telegram bridge suites (ADR-706): a migrated store (the rig lives in `telegram/support.py`)."""

from __future__ import annotations

import pytest


@pytest.fixture
def store_dsn(migrated_dsn: str) -> str:
    return migrated_dsn
