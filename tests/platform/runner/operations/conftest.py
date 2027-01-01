"""Fixtures of the operation suites (RUN-07): a migrated store and the test rig of `reconcile/rig.py`."""

from __future__ import annotations

import pytest

from ..reconcile.rig import Rig


@pytest.fixture
def store_dsn(migrated_dsn: str) -> str:
    return migrated_dsn


@pytest.fixture
def rig(store_dsn: str) -> Rig:
    return Rig(store_dsn)
