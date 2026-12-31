"""The fixtures of the tests of the red branches (ADR-4679)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub.db.pool import open_pool
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.pulls.redbranch.support import World


@pytest.fixture
def pool(migrated_db: HubDatabase) -> Iterator[Any]:
    opened = open_pool(parse_connection_string(migrated_db.writer_url), min_size=1, max_size=2)
    try:
        yield opened
    finally:
        opened.close()


@pytest.fixture
def world(writer: psycopg.Connection[Any]) -> World:
    return World(writer)
