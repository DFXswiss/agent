"""U-HUB-storage (checkpoint chunks): the migrated schema vacuums `hub.context_chunk` and its TOAST table after a fixed
number of dead rows instead of a share of the table (migration 0107_context_chunk_autovacuum, ADR-111 addendum of
2026-12-08), so the space of pruned checkpoints is reused once vacuum cleans the TOAST index (at about 2 % dead pages)
instead of after a fifth of the table."""

from __future__ import annotations

from tests.platform.hub.storage.support import Store

EXPECTED_TABLE = {"autovacuum_vacuum_scale_factor=0", "autovacuum_vacuum_threshold=100"}
EXPECTED_TOAST = {"autovacuum_vacuum_scale_factor=0", "autovacuum_vacuum_threshold=100000"}


def test_context_chunk_and_its_toast_have_fixed_vacuum_thresholds(store: Store) -> None:
    # the TOAST table is read through the catalog join: naming it needs rights on the schema pg_toast
    table, toast = store.rows(
        "SELECT c.reloptions, t.reloptions FROM pg_catalog.pg_class c JOIN pg_catalog.pg_class t"
        " ON t.oid = c.reltoastrelid WHERE c.oid = 'hub.context_chunk'::regclass"
    )[0]
    assert set(table or []) == EXPECTED_TABLE
    assert set(toast or []) == EXPECTED_TOAST


def test_no_other_hub_table_carries_storage_parameters(store: Store) -> None:
    """Only the checkpoint chunks and their archive (migration 20261226200100_bounded_retention) turn over gigabytes,
    and only the routing's insert-only tables need their visibility map current (migration
    20261214231626_insert_vacuum_routing_tables; `hub.event`, whose prompts the routing reads from the index alone,
    migration 20261215234412_prompt_route_start, ADR-1191), and the step tables of the course of "net free", whose
    covering keys the read takes alone while samples keep arriving (migration 20261224091001_subscription_step), and
    their packed rows, which each sample updates in place (migration 20261226203500_subscription_course, ADR-3046), and
    the kept counts of the audit and of the operations, which the lists' reads take from the index alone while a job
    keeps writing them (migrations 20261226113000_audit_counts and 20261226160742_operation_counts), and the waiting
    read rows, which go a day after they were chained (migration 20270101210100_audit_read_wait_retention); every other
    table keeps the server's defaults."""
    rows = store.rows(
        "SELECT c.relname, c.reloptions FROM pg_catalog.pg_class c WHERE c.relnamespace = 'hub'::regnamespace"
        " AND c.reloptions IS NOT NULL ORDER BY 1"
    )
    assert [row[0] for row in rows] == [
        "audit",
        "audit_count_closed",
        "audit_count_open",
        "audit_prefix_count",
        "audit_read_wait",
        "context_chunk",
        "context_chunk_removed",
        "event",
        "operation_count",
        "operator_course",
        "operator_step",
        "session_transition",
        "subscription_course",
        "subscription_step",
    ]
    options = {row[0]: set(row[1]) for row in rows}
    assert options["event"] == {"autovacuum_vacuum_insert_scale_factor=0", "autovacuum_vacuum_insert_threshold=10000"}
    assert (
        options["subscription_step"]
        == options["operator_step"]
        == {
            "autovacuum_vacuum_scale_factor=0",
            "autovacuum_vacuum_threshold=1000",
            "autovacuum_vacuum_insert_scale_factor=0",
            "autovacuum_vacuum_insert_threshold=1000",
            "autovacuum_analyze_scale_factor=0",
            "autovacuum_analyze_threshold=50000",
        }
    )
    assert (
        options["subscription_course"]
        == options["operator_course"]
        == {
            "autovacuum_vacuum_scale_factor=0",
            "autovacuum_vacuum_threshold=1000",
            "autovacuum_vacuum_insert_scale_factor=0",
            "autovacuum_vacuum_insert_threshold=1000",
            "autovacuum_analyze_scale_factor=0",
            "autovacuum_analyze_threshold=1000",
        }
    )
    toasts = store.rows(
        "SELECT c.relname, t.reloptions FROM pg_catalog.pg_class c"
        " JOIN pg_catalog.pg_class t ON t.oid = c.reltoastrelid"
        " WHERE c.oid IN ('hub.subscription_course'::regclass, 'hub.operator_course'::regclass) ORDER BY 1"
    )
    assert [(row[0], set(row[1] or [])) for row in toasts] == [
        (name, {"autovacuum_vacuum_scale_factor=0", "autovacuum_vacuum_threshold=5000"})
        for name in ("operator_course", "subscription_course")
    ]
