"""Fixtures of the CFP-01 runner suites (`cloudflare.pages_deploy`, `cloudflare.pages_rollback`): a migrated store."""

from __future__ import annotations

import pytest

from agent_runner.store.migrate import migrate


@pytest.fixture
def store_dsn(runner_dsn: str) -> str:
    assert migrate(runner_dsn).status == "applied"
    return runner_dsn
