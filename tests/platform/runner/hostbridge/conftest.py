"""Fixtures of the laptop-bridge runner suites (`host.exec`, `host.file`, ADR-904 stage S4a): a migrated store."""

from __future__ import annotations

import pytest

from agent_runner.store.migrate import migrate


@pytest.fixture
def store_dsn(runner_dsn: str) -> str:
    assert migrate(runner_dsn).status == "applied"
    return runner_dsn
