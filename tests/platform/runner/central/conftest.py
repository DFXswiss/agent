"""Fixtures of the central-executor suites (ADR-538 step P2): a migrated store (the kit lives in `kit.py`)."""

from __future__ import annotations

import pytest

from agent_runner.store.migrate import migrate


@pytest.fixture
def store_dsn(runner_dsn: str) -> str:
    assert migrate(runner_dsn).status == "applied"
    return runner_dsn
