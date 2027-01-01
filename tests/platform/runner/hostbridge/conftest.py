"""Fixtures of the laptop-bridge runner suites (`host.exec`, `host.file`, ADR-904 stage S4a): a migrated store."""

from __future__ import annotations

import pytest


@pytest.fixture
def store_dsn(migrated_dsn: str) -> str:
    return migrated_dsn
