"""Fixtures of the DBG-01 runner suites (`dfx.debug`): a migrated store."""

from __future__ import annotations

import pytest


@pytest.fixture
def store_dsn(migrated_dsn: str) -> str:
    return migrated_dsn
