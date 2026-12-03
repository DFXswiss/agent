"""Fixtures of the profile suites (05-runner.md section 5.6): a migrated store and the test rig of
`reconcile/rig.py` (a real PostgreSQL store, the hub double with a signed platform log)."""

from __future__ import annotations

import pytest

from agent_runner.store.migrate import migrate

from ..reconcile.rig import Rig


@pytest.fixture
def store_dsn(runner_dsn: str) -> str:
    assert migrate(runner_dsn).status == "applied"
    return runner_dsn


@pytest.fixture
def rig(store_dsn: str) -> Rig:
    return Rig(store_dsn)
