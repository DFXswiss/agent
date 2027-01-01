"""Fixtures of the CFP-01 runner suites (`cloudflare.pages_deploy`, `cloudflare.pages_rollback`): a migrated store."""

from __future__ import annotations

import pytest


@pytest.fixture
def store_dsn(migrated_dsn: str) -> str:
    return migrated_dsn
