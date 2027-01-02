"""U-HUB-storage (the migration `20270102141400_context_bytes_outside` on a database that holds pieces, ADR-5846):
catalog changes only - no table gets a new file, no row changes -, the statements of the hub before it still run, and
the check refuses every row whose place, bytes and size do not fit together."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

from agent_hub.db.migrate import load_migrations, run_migrate
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.storage.test_narrowed_archives import directory, files

MIGRATION = "20270102141400_context_bytes_outside"
TABLES = ("context_chunk", "context_chunk_removed")
BEFORE = "INSERT INTO hub.context_chunk (object_id, chunk_index, ct, sha256) VALUES (%s, %s, %s, sha256(%s))"
"""How the hub before this migration stores a piece."""


def test_the_migration_keeps_every_stored_piece_as_it_is(hub_db: HubDatabase, tmp_path: Path) -> None:
    before = directory(tmp_path / "before", leave_out={MIGRATION})
    assert run_migrate(hub_db.migrate_env(), directory=before)[1] == 0
    kept, gone, ct = uuid4(), uuid4(), b"sealed"
    with hub_db.admin() as admin:
        admin.execute("SET session_replication_role = replica")  # pieces alone, without their objects
        admin.execute(BEFORE, (kept, 0, ct, ct))
        admin.execute(
            "INSERT INTO hub.context_chunk_removed (object_id, chunk_index, ct, sha256) VALUES (%s, 0, %s, sha256(%s))",
            (gone, ct, ct),
        )
        nodes = {name: node for name, node in files(admin).items() if name in TABLES}
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.admin() as admin:
        assert {name: node for name, node in files(admin).items() if name in TABLES} == nodes
        rows = "SELECT object_id, ct, size, place FROM hub."
        assert admin.execute(f"{rows}context_chunk").fetchall() == [(kept, ct, None, "column")]
        assert admin.execute(f"{rows}context_chunk_removed").fetchall() == [(gone, ct, None, None)]
        admin.execute("SET session_replication_role = replica")
        admin.execute(BEFORE, (kept, 1, ct, ct))
        for place, data, size in (("store", ct, 6), ("store", None, None), ("store", None, 0), ("column", None, 6)):
            with pytest.raises(psycopg.errors.CheckViolation, match="context_chunk_place"):
                admin.execute(
                    "INSERT INTO hub.context_chunk (object_id, chunk_index, ct, sha256, size, place)"
                    " VALUES (%s, 2, %s, sha256('x'), %s, %s)",
                    (kept, data, size, place),
                )
        admin.execute("SET session_replication_role = origin")
        admin.execute("DELETE FROM hub.context_chunk WHERE object_id = %s AND chunk_index = 0", (kept,))
        assert admin.execute(f"{rows}context_chunk_removed WHERE object_id = %s", (kept,)).fetchall() == [
            (kept, ct, None, "column")
        ]
    assert run_migrate(hub_db.migrate_env()) == (f"unchanged {len(load_migrations())}", 0)
