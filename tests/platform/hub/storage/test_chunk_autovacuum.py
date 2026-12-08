"""U-HUB-storage (checkpoint chunks): the migrated schema vacuums `hub.context_chunk` and its TOAST table after a fixed
number of dead rows instead of a share of the table (migration 0080_context_chunk_autovacuum, ADR-111 addendum of
2026-12-08), so the space of pruned checkpoints is reused before the file grows."""

from __future__ import annotations

from tests.platform.hub.storage.support import Store

EXPECTED_TABLE = {"autovacuum_vacuum_scale_factor=0", "autovacuum_vacuum_threshold=100"}
EXPECTED_TOAST = {"autovacuum_vacuum_scale_factor=0", "autovacuum_vacuum_threshold=100000"}


def options(store: Store, relation: str) -> set[str]:
    rows = store.rows("SELECT reloptions FROM pg_catalog.pg_class WHERE oid = %s::regclass", relation)
    return set(rows[0][0] or [])


def test_context_chunk_and_its_toast_have_fixed_vacuum_thresholds(store: Store) -> None:
    assert options(store, "hub.context_chunk") == EXPECTED_TABLE
    toast = store.rows(
        "SELECT reltoastrelid::regclass::text FROM pg_catalog.pg_class WHERE oid = 'hub.context_chunk'::regclass"
    )[0][0]
    assert options(store, toast) == EXPECTED_TOAST


def test_no_other_hub_table_carries_storage_parameters(store: Store) -> None:
    """Only the checkpoint chunks turn over gigabytes; every other table keeps the server's defaults."""
    rows = store.rows(
        "SELECT c.relname FROM pg_catalog.pg_class c WHERE c.relnamespace = 'hub'::regnamespace"
        " AND c.reloptions IS NOT NULL ORDER BY 1"
    )
    assert [row[0] for row in rows] == ["context_chunk"]
