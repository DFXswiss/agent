"""The fixtures of the tests of the covered repositories (ADR-4518)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub import github_access
from agent_hub.db.pool import open_pool
from agent_hub.pulls.covered import repos
from agent_hub.records import outside
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.pulls.covered.support import World


@pytest.fixture
def pool(migrated_db: HubDatabase) -> Iterator[Any]:
    opened = open_pool(parse_connection_string(migrated_db.writer_url), min_size=1, max_size=2)
    try:
        yield opened
    finally:
        opened.close()


@pytest.fixture
def world(writer: psycopg.Connection[Any], pool: Any, monkeypatch: pytest.MonkeyPatch) -> World:
    found = World(writer, pool)
    monkeypatch.setattr(github_access, "scope_of", lambda context: found.scope)
    monkeypatch.setattr(repos, "facts_of", lambda: found.facts)
    monkeypatch.setattr(repos, "ADDED_AT", {})  # a hub process that added no row yet
    monkeypatch.setattr(outside, "kept", lambda: True)  # the hub keeps records outside the core repositories
    return found
