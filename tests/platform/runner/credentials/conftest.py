"""Fixtures of the RUN-09 suites: a migrated store (the kit lives in `credentials/kit.py`) and the test rig of
`reconcile/rig.py` for the suites that read the verified log (`test_still_acting.py`)."""

from __future__ import annotations

import pytest

from ..reconcile.rig import Rig


@pytest.fixture
def store_dsn(migrated_dsn: str) -> str:
    return migrated_dsn


@pytest.fixture
def rig(store_dsn: str) -> Rig:
    return Rig(store_dsn)
