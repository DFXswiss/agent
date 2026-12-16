"""U-HUB-storage (visibility map of the routing's tables): the migrated schema vacuums `hub.audit` and
`hub.session_transition` after a fixed number of inserted rows instead of a fifth of the table (migration
`20261214231626_insert_vacuum_routing_tables`, ADR-111 addendum of 2026-12-14), and the change of the settings takes
only a SHARE UPDATE EXCLUSIVE lock, which blocks neither the readers nor the writers of the tables."""

from __future__ import annotations

from pathlib import Path

from agent_hub.db import migrate
from tests.platform.hub.conftest import HubDatabase

STEM = "20261214231626_insert_vacuum_routing_tables"
EXPECTED = {"autovacuum_vacuum_insert_scale_factor=0", "autovacuum_vacuum_insert_threshold=10000"}
TABLES = ("hub.audit", "hub.session_transition")


def test_audit_and_transitions_are_vacuumed_after_a_fixed_number_of_inserts(migrated_db: HubDatabase) -> None:
    with migrated_db.admin() as admin:
        for table in TABLES:
            row = admin.execute("SELECT reloptions FROM pg_class WHERE oid = %s::regclass", (table,)).fetchone()
            assert row is not None
            assert set(row[0] or []) == EXPECTED, table


def test_the_settings_block_no_reader_and_no_writer(migrated_db: HubDatabase) -> None:
    """The migration's statements, run again in an open transaction, hold only SHARE UPDATE EXCLUSIVE on both tables;
    meanwhile another session reads them and takes the lock of a writer (ROW EXCLUSIVE) without waiting."""
    text = Path(migrate.__file__).with_name("migrations").joinpath(f"{STEM}.sql").read_text(encoding="utf-8")
    with migrated_db.admin(autocommit=False) as changer, migrated_db.admin(autocommit=False) as other:
        changer.execute(text)
        modes = changer.execute(
            "SELECT DISTINCT mode FROM pg_locks WHERE pid = pg_backend_pid() AND locktype = 'relation'"
            " AND relation = ANY(ARRAY[%s::regclass, %s::regclass])",
            TABLES,
        ).fetchall()
        assert {row[0] for row in modes} == {"ShareUpdateExclusiveLock"}
        other.execute("SET lock_timeout = '1s'")
        for table in TABLES:
            other.execute(f"SELECT count(*) FROM {table}")
            other.execute(f"LOCK TABLE {table} IN ROW EXCLUSIVE MODE NOWAIT")
        other.rollback()
        changer.rollback()
