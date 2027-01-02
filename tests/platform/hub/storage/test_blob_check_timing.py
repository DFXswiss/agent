"""U-HUB-storage (the statements of the two passes of ADR-5846 at volume): the rows `WORK storage.blob_sweep` and
`WORK storage.blob_check` of the response times (`docs/platform/measurements/measured-work.csv`), judged there alone
(ADR-3753). The tests hold that each statement reads through an index."""

from __future__ import annotations

import time
from typing import Any

import psycopg
import pytest

from agent_hub.storage import blob_check, blobs
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.measured import measured
from tests.platform.hub.storage.support import Store

OBJECTS = 5000
PIECES = 128
"""The pieces of a checkpoint of 32 MiB, the largest the hub takes, as the runner cuts it (256 KiB each)."""
READS = 5


def fill(store: Store, database: HubDatabase) -> None:
    """`OBJECTS` checkpoints of `PIECES` pieces of the store, and the archived pieces of as many removed ones."""
    first = store.checkpoint(store.session(store.task()), size=10)
    with database.admin() as admin:
        admin.execute(
            "INSERT INTO hub.context_object (id, org_id, wg_id, task_id, session_id, author_id, state, chunks, size,"
            " created_at, updated_at, kind) SELECT gen_random_uuid(), o.org_id, o.wg_id, o.task_id, o.session_id,"
            " o.author_id, 'uploading', %s, %s, o.created_at, o.updated_at, o.kind"
            " FROM hub.context_object o, generate_series(1, %s) WHERE o.id = %s",
            (PIECES, PIECES * 100, OBJECTS, first),
        )
        piece = "n, sha256(int4send(n)), 100, 'store' FROM generate_series(0, %s) n"
        admin.execute(
            "INSERT INTO hub.context_chunk (object_id, chunk_index, sha256, size, place)"
            f" SELECT o.id, {piece}, hub.context_object o WHERE o.id <> %s",
            (PIECES - 1, first),
        )
        admin.execute(
            "INSERT INTO hub.context_chunk_removed (object_id, chunk_index, sha256, size, place)"
            f" SELECT o.id, {piece}, (SELECT gen_random_uuid() AS id FROM generate_series(1, %s)) o",
            (PIECES - 1, OBJECTS),
        )
        admin.execute("ANALYZE hub.context_chunk")
        admin.execute("ANALYZE hub.context_chunk_removed")


def slowest(connection: psycopg.Connection[Any], statement: str, params: Any, rows: int) -> float:
    """The slowest of `READS` runs of a statement that answers `rows` rows and reads no table whole."""
    plan = "\n".join(str(line) for (line,) in connection.execute(f"EXPLAIN {statement}", params))
    print(f"\n{plan}")
    assert "Seq Scan" not in plan
    spent = []
    for _ in range(READS):
        started = time.perf_counter()
        found = connection.execute(statement, params).fetchall()
        spent.append(time.perf_counter() - started)
        assert len(found) == rows
    return max(spent)


@pytest.mark.timing
def test_the_rows_of_a_pass_of_the_sweep_are_measured_at_volume(store: Store, migrated_db: HubDatabase) -> None:
    """The statement of a whole pass: the rows of `NAMES` names, half of them live and half archived."""
    fill(store, migrated_db)
    half = blob_check.NAMES // 2
    with store.hub.pool.connection() as connection:
        names = [
            str(name)
            for table in ("context_chunk", "context_chunk_removed")
            for (name,) in connection.execute(
                f"SELECT DISTINCT object_id FROM hub.{table} WHERE place = 'store' LIMIT %s", (half,)
            )
        ]
        assert len(names) == blob_check.NAMES
        spent = slowest(connection, blobs.CONTEXT.referenced, {"names": names}, blob_check.NAMES * PIECES)
    measured("storage.blob_sweep", spent, f"{blob_check.NAMES} names of {PIECES} pieces, the slowest of {READS}")


@pytest.mark.timing
def test_a_page_of_the_check_is_measured_at_volume(store: Store, migrated_db: HubDatabase) -> None:
    """A page from the first row and one from the middle of the table."""
    fill(store, migrated_db)
    with store.hub.pool.connection() as connection:
        spent = max(
            slowest(connection, blobs.CONTEXT.page, (*after, blob_check.ROWS), blob_check.ROWS)
            for after in (blobs.CONTEXT.first, ("80000000-0000-4000-8000-000000000000", 5))
        )
    measured("storage.blob_check", spent, f"{blob_check.ROWS} of {OBJECTS * PIECES} rows, the slowest of {2 * READS}")
