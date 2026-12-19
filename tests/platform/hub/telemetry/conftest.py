"""Fixtures of this suite: those of the platform suites (`tests/platform/hub/platform/conftest.py`), and the hub's pool
at the size the hub runs with.

The hub of the other suites has a pool of 4 connections (`tests/platform/hub/conftest.py`, `hub_pool`), so at most 4
reports would be in flight at once and the slots beyond them, and the slot of the process with every slot taken, would
never be reached through the route (Review 2 of #1733). Here the pool has the default size of
`agent_hub.db.pool.open_pool`, the size the hub opens for its requests."""

from __future__ import annotations

import inspect
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_core.record.connection import parse_connection_string
from agent_hub.db.pool import open_pool
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.platform.conftest import fresh_cache, plat

__all__ = ["HUB_POOL", "fresh_cache", "hub_pool", "plat"]

HUB_POOL = int(inspect.signature(open_pool).parameters["max_size"].default)
"""The connections of the hub's pool (`open_pool`'s default)."""


@pytest.fixture
def hub_pool(migrated_db: HubDatabase) -> Iterator[ConnectionPool[psycopg.Connection[Any]]]:
    """A writer pool on the migrated test database at the size of the hub's own pool."""
    pool = open_pool(parse_connection_string(migrated_db.writer_url), min_size=1)
    assert pool.max_size == HUB_POOL == 10
    try:
        yield pool
    finally:
        pool.close()
