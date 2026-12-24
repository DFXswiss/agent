"""Fixtures of the notice suites (ADR-1316 P4, #2335): a migrated store, as in the modes suites whose doubles
`test_early_stop_hand_over.py` reuses (`tests/platform/runner/modes/conftest.py`)."""

from __future__ import annotations

import pytest

from agent_runner.store.migrate import migrate


@pytest.fixture
def store_dsn(runner_dsn: str) -> str:
    assert migrate(runner_dsn).status == "applied"
    return runner_dsn
