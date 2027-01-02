"""Fixtures of the storage suite (HOT-37, ADR-111)."""

from __future__ import annotations

import pytest

from tests.platform.hub.conftest import HubDatabase, HubHarness
from tests.platform.hub.storage.support import Store, copy_removed_samples


@pytest.fixture
def store(hub: HubHarness) -> Store:
    """Rows for the storage rules in the running test hub's database."""
    return Store(hub)


@pytest.fixture
def sample_copies(migrated_db: HubDatabase) -> None:
    """The removed raw samples are copied as before their copies ended (`support.copy_removed_samples`)."""
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        copy_removed_samples(owner)
