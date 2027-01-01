"""Fixtures of the RUN-12 quota suites: a migrated store (the kit lives in `model/kit.py`)."""

from __future__ import annotations

import pytest


@pytest.fixture
def store_dsn(migrated_dsn: str) -> str:
    return migrated_dsn
