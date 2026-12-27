"""U-HUB-db (LISTS-HUB-PARTS): `agent_hub.db.snapshot.read` answers from one snapshot and reads once more, and only
once, when the database refuses the transaction as not serializable."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub.db import snapshot
from tests.platform.hub.conftest import HubHarness

Connection = psycopg.Connection[Any]


def test_every_statement_sees_the_same_commits(hub: HubHarness) -> None:
    def work(connection: Connection) -> tuple[str, bool]:
        level = connection.execute("SHOW transaction_isolation").fetchall()[0][0]
        first = connection.execute("SELECT pg_current_snapshot()::text").fetchall()
        with hub.pool.connection() as other, other.transaction():
            other.execute("SELECT pg_current_xact_id()")
        return str(level), first == connection.execute("SELECT pg_current_snapshot()::text").fetchall()

    assert snapshot.read(hub.pool, work) == ("repeatable read", True)


@pytest.mark.parametrize(("refused", "calls"), [(0, 1), (1, 2), (2, 2)])
def test_a_refused_snapshot_is_read_once_more(hub: HubHarness, refused: int, calls: int) -> None:
    seen: list[int] = []

    def work(connection: Connection) -> str:
        seen.append(1)
        if len(seen) <= refused:
            raise psycopg.errors.SerializationFailure("could not serialize access due to concurrent update")
        return str(connection.execute("SELECT 'read'").fetchall()[0][0])

    if refused < 2:
        assert snapshot.read(hub.pool, work) == "read"
    else:
        with pytest.raises(psycopg.errors.SerializationFailure):
            snapshot.read(hub.pool, work)
    assert len(seen) == calls
