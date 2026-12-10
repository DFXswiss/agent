"""Fixtures of the Telegram bridge suites (ADR-706): a migrated store (the rig lives in `telegram/support.py`)."""

from __future__ import annotations

import pytest

from agent_runner.store.migrate import migrate


@pytest.fixture
def store_dsn(runner_dsn: str) -> str:
    assert migrate(runner_dsn).status == "applied"
    return runner_dsn
