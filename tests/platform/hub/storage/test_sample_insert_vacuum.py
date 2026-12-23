"""U-HUB-storage (visibility map of the samples of the course of net free): the migrated schema vacuums
`hub.subscription_sample` and `hub.operator_sample` after a fixed number of inserted rows instead of a fifth of the
table (migration `20261223042341_sample_insert_vacuum`, as `20261214231626_insert_vacuum_routing_tables`), so the
index-only scans of the job `subscriptions.prepare_courses` (its discovery and the samples stored since its last pass)
read few pages of the table for visibility; the change of
the settings takes only a SHARE UPDATE EXCLUSIVE lock, which blocks neither the readers nor the writers."""

from __future__ import annotations

from pathlib import Path

from agent_hub.db import migrate
from tests.platform.hub.conftest import HubDatabase

STEM = "20261223042341_sample_insert_vacuum"
EXPECTED = {
    "hub.subscription_sample": {"autovacuum_vacuum_insert_scale_factor=0", "autovacuum_vacuum_insert_threshold=10000"},
    "hub.operator_sample": {"autovacuum_vacuum_insert_scale_factor=0", "autovacuum_vacuum_insert_threshold=1000"},
}


def test_the_samples_are_vacuumed_after_a_fixed_number_of_inserts(migrated_db: HubDatabase) -> None:
    with migrated_db.admin() as admin:
        for table, expected in EXPECTED.items():
            row = admin.execute("SELECT reloptions FROM pg_class WHERE oid = %s::regclass", (table,)).fetchone()
            assert row is not None
            assert set(row[0] or []) == expected, table


def test_the_settings_block_no_reader_and_no_writer(migrated_db: HubDatabase) -> None:
    """The migration's statements, run again in an open transaction, hold only SHARE UPDATE EXCLUSIVE on both tables;
    meanwhile another session reads them and takes the lock of a writer (ROW EXCLUSIVE) without waiting."""
    text = Path(migrate.__file__).with_name("migrations").joinpath(f"{STEM}.sql").read_text(encoding="utf-8")
    tables = tuple(EXPECTED)
    with migrated_db.admin(autocommit=False) as changer, migrated_db.admin(autocommit=False) as other:
        changer.execute(text)
        modes = changer.execute(
            "SELECT DISTINCT mode FROM pg_locks WHERE pid = pg_backend_pid() AND locktype = 'relation'"
            " AND relation = ANY(ARRAY[%s::regclass, %s::regclass])",
            tables,
        ).fetchall()
        assert {row[0] for row in modes} == {"ShareUpdateExclusiveLock"}
        other.execute("SET lock_timeout = '1s'")
        for table in tables:
            other.execute(f"SELECT count(*) FROM {table}")
            other.execute(f"LOCK TABLE {table} IN ROW EXCLUSIVE MODE NOWAIT")
        other.rollback()
        changer.rollback()
