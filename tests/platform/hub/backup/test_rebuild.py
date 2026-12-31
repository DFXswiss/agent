"""`rebuild-projections` (02-data-model.md section 1.3): every registered projection rebuilt from its sources equals
the incremental state, and a damaged projection is detected (`--check`) and repaired (rebuild)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_hub.backup import rebuild
from agent_hub.backup.tables import schema_tables
from agent_hub.config import HubConfig
from agent_hub.platform.projections import rebuild as rebuild_platform
from agent_hub.storage.history import KEEP_TABLES
from tests.platform.hub.backup.support import Estate
from tests.platform.hub.backup.support import table_rows as table_rows_text
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase, HubHarness

DamageFn = Callable[[Estate], str]


def run(estate: Estate, *, check: bool) -> rebuild.RebuildResult:
    with estate.hub.pool.connection() as connection:
        connection.autocommit = True
        return rebuild.rebuild(connection, estate.hub.config, check=check)


def test_every_registered_rebuilder_is_run(estate: Estate) -> None:
    names = set(rebuild.rebuilders())
    assert {"orgs", "platform", "whiteboards"} <= names
    result = run(estate, check=True)
    assert set(result.rebuilt) == names
    assert result.rebuilt["orgs"] == 2
    assert result.rebuilt["whiteboards"] == len(estate.rows("SELECT id FROM hub.whiteboard_entry"))
    assert result.rebuilt["platform"] == len(estate.rows("SELECT seq FROM hub.platform_entry"))


def test_rebuild_equals_incremental_for_every_projection(estate: Estate) -> None:
    platform = estate.platform
    platform.append("role_revoke", subject=estate.scene.writer.id, role="inviter")
    platform.append("org_platform_access", org=estate.org, granted=False)
    platform.append("device_decertify", device=estate.platform_device)
    result = run(estate, check=True)
    assert result.differences == ()
    assert result.report(check=True)["ok"] is True
    kept = estate.rows("SELECT count(*) FROM hub.row_history")
    repaired = run(estate, check=False)
    assert repaired.differences == ()
    # rule E-66: a rebuild only replaces projections with the same rows, so it keeps nothing and archives nothing
    assert estate.rows("SELECT count(*) FROM hub.row_history") == kept
    # the keep tables are append-only exports: the rebuild neither locks nor compares them (the writer may only read)
    assert set(KEEP_TABLES).isdisjoint(rebuild_tables(estate))


def _delete(table: str, where: str = "TRUE") -> DamageFn:
    def damage(estate: Estate) -> str:
        with estate.hub.pool.connection() as connection:
            connection.execute(f"DELETE FROM hub.{table} WHERE {where}")
        return table

    return damage


def _update(table: str, assignment: str) -> DamageFn:
    def damage(estate: Estate) -> str:
        with estate.hub.pool.connection() as connection:
            connection.execute(f"UPDATE hub.{table} SET {assignment}")
        return table

    return damage


DAMAGE = [
    ("org members", _delete("org_member", "role = 'member'")),
    ("workgroups", _update("wg", "archived_seq = created_seq + 100 WHERE NOT is_default")),
    # NA-08: without the `wg` rows the rows keyed by workgroup cannot be found through them any more
    ("missing workgroups", _delete("wg")),
    ("workgroups of another org", _update("wg", "org_id = gen_random_uuid() WHERE NOT is_default")),
    ("workgroup access", _update("wg_access", "access = 'read'")),
    ("workgroup devices", _delete("wg_device")),
    ("scope epochs", _delete("scope_epoch", "scope = 'wg'")),
    ("org head", _update("org", 'rotation_pending = \'[{"scope":"org","scope_id":"x"}]\'')),
    ("platform roles", _delete("platform_role")),
    ("platform access", _update("org", "platform_access = NOT platform_access")),
    ("platform devices", _update("device", "state = 'decertified' WHERE kind = 'platform'")),
    ("whiteboards", _delete("whiteboard_entry")),
]


@pytest.mark.parametrize("damage", [item[1] for item in DAMAGE], ids=[item[0] for item in DAMAGE])
def test_a_damaged_projection_is_found_and_repaired(estate: Estate, migrated_db: HubDatabase, damage: DamageFn) -> None:
    before = {name: table_rows_text(migrated_db, name) for name in rebuild_tables(estate)}
    table = damage(estate)
    assert run(estate, check=True).differences == (table,)
    assert table_rows_text(migrated_db, table) != before[table], "check rolls back"
    assert run(estate, check=False).differences == (table,)
    assert {name: table_rows_text(migrated_db, name) for name in before} == before
    assert run(estate, check=True).differences == ()


def rebuild_tables(estate: Estate) -> list[str]:
    with estate.hub.pool.connection() as connection:
        return rebuild.mutable_tables(connection)


def test_the_hub_may_lock_every_table_the_rebuild_locks(estate: Estate) -> None:
    """`LOCK TABLE ... IN EXCLUSIVE MODE` needs UPDATE, DELETE or TRUNCATE on the table: a table the writer may only
    read and insert is append-only and must say so in its rule (`TableRule.append_only`), else every rebuild is refused
    with `permission denied` (develop e7a9476e: `core_pull_intent`). The grants stay as their migrations made them."""
    with estate.hub.pool.connection() as connection:
        tables = rebuild.mutable_tables(connection)
        refused = [
            str(row[0])
            for row in connection.execute(
                "SELECT t.table_name FROM unnest(%s::text[]) AS t(table_name)"
                " WHERE NOT (has_table_privilege('hub.' || t.table_name, 'UPDATE')"
                " OR has_table_privilege('hub.' || t.table_name, 'DELETE')"
                " OR has_table_privilege('hub.' || t.table_name, 'TRUNCATE'))"
                " ORDER BY t.table_name",
                (tables,),
            ).fetchall()
        ]
    assert refused == []
    assert "core_pull_intent" not in tables


def test_the_rebuild_neither_locks_nor_digests_the_waiting_read_rows(estate: Estate) -> None:
    """`hub.audit_read_wait` is no projection and requests write it while the hub runs: a rebuild leaves it alone, so a
    read never waits for a rebuild (ADR-063 section 3 amendment of 2026-12-18), and a row chained meanwhile is no
    difference of the rebuild."""
    tables = rebuild_tables(estate)
    assert "audit_read_wait" not in tables
    assert "audit_piece_window" not in tables  # each accepted piece of an upload writes it
    assert set(schema_tables_of(estate)) >= rebuild.NOT_PROJECTED
    assert run(estate, check=True).differences == ()


FIGURE = "INSERT INTO hub.pr_link_figure (wg_id, person_id, age_hours, figure, links) VALUES (%s, %s, %s, 'open', %s)"


def test_a_rebuild_leaves_the_figures_of_the_linked_pull_requests(estate: Estate, migrated_db: HubDatabase) -> None:
    """The rebuild deletes and writes the rows of `hub.wg` again. `hub.pr_link_figure` is not projected, so nothing may
    follow that deletion: a foreign key with a cascade deleted the figures of every workgroup here."""
    workgroups = [row[0] for row in estate.rows("SELECT id FROM hub.wg ORDER BY id")]
    assert workgroups
    with estate.hub.pool.connection() as connection:
        for number, wg in enumerate(workgroups):
            for person in (UUID(int=0), uuid4()):
                connection.execute(FIGURE, (wg, person, 24, number + 1))
    before = table_rows_text(migrated_db, "pr_link_figure")
    assert len(before) == 2 * len(workgroups)
    assert "pr_link_figure" not in rebuild_tables(estate)
    assert run(estate, check=False).differences == ()
    assert table_rows_text(migrated_db, "pr_link_figure") == before


def test_a_figure_is_stored_while_a_rebuild_holds_the_workgroups(estate: Estate, migrated_db: HubDatabase) -> None:
    """The job stores figures under its own locks: waiting for the rebuild's lock of `hub.wg` there could close a circle
    of two waiting transactions."""
    wg = estate.rows("SELECT id FROM hub.wg LIMIT 1")[0][0]
    with migrated_db.connect(migrated_db.writer_role) as holder, holder.transaction():
        holder.execute("LOCK TABLE hub.wg IN EXCLUSIVE MODE")
        with estate.hub.pool.connection() as connection:
            connection.execute("SET LOCAL lock_timeout = '50ms'")
            connection.execute(FIGURE, (wg, uuid4(), 0, 1))


LEDGER_GAPS = "SELECT id, delivery_id, reason, closed_at, closed_by FROM hub.gh_delivery_gap ORDER BY id"


def test_a_rebuild_runs_with_rows_in_the_delivery_ledger(hub: HubHarness) -> None:
    """The ledger of ADR-2032 S1a (`20261222182000_github_delivery_ledger`) grants the writer on `hub.gh_delivery_gap`
    only SELECT, INSERT and an UPDATE of `closed_at` and `closed_by` (later migrations: of the asks and of `reason`
    too), which is no right to lock the table: the rebuild leaves the table out (`NOT_PROJECTED`), so it runs with rows
    in both of the ledger's tables instead of failing with `permission denied for table gh_delivery_gap`, and the column
    grant still holds. Independent of the filled hub of `Estate`, so no other seed decides it."""
    now = FIXED_NOW
    with hub.pool.connection() as connection:
        connection.execute(
            "INSERT INTO hub.gh_hook_health (hook, kind, created_at, updated_at, open_failed)"
            " VALUES ('app:1', 'app', %s, %s, 1)",
            (now, now),
        )
        connection.execute(
            "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, action, http_status, reason, delivered_at,"
            " listed_at, closed_at, closed_by) VALUES"
            " ('app:1', 'open-1', 'pull_request', 'opened', 500, 'failed', %(now)s, %(now)s, NULL, NULL),"
            " ('app:1', 'stored-1', 'push', NULL, 0, 'failed', %(now)s, %(now)s, NULL, NULL),"
            " ('app:1', 'settled-1', 'push', NULL, 400, 'request', %(now)s, %(now)s, %(now)s, 'settled')",
            {"now": now},
        )
        connection.execute(
            "UPDATE hub.gh_delivery_gap SET closed_at = %s, closed_by = 'stored' WHERE delivery_id = 'stored-1'", (now,)
        )
    with hub.pool.connection() as connection:
        gaps = connection.execute(LEDGER_GAPS).fetchall()
    assert len(gaps) == 3
    for check in (True, False):
        with hub.pool.connection() as connection:
            connection.autocommit = True
            assert rebuild.rebuild(connection, hub.config, check=check).differences == ()
    with hub.pool.connection() as connection:
        tables = rebuild.mutable_tables(connection)
        assert "gh_delivery_gap" not in tables
        assert "gh_hook_health" in tables
        assert connection.execute(LEDGER_GAPS).fetchall() == gaps
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute("UPDATE hub.gh_delivery_gap SET http_status = 401 WHERE delivery_id = 'open-1'")


def schema_tables_of(estate: Estate) -> list[str]:
    with estate.hub.pool.connection() as connection:
        return list(schema_tables(connection))


def test_a_rebuilder_gets_the_configuration_when_it_takes_one(hub_config: HubConfig) -> None:
    seen: list[tuple[Any, ...]] = []

    def with_config(connection: Any, config: HubConfig) -> int:
        seen.append((connection, config))
        return 1

    def without(connection: Any) -> int:
        seen.append((connection,))
        return 2

    marker = cast(psycopg.Connection[Any], object())
    assert rebuild.call(with_config, marker, hub_config) == 1
    assert rebuild.call(without, marker, hub_config) == 2
    assert seen == [(marker, hub_config), (marker,)]
    assert rebuild.rebuilders()["platform"] is rebuild_platform


def test_a_held_lock_makes_the_rebuild_give_up(
    estate: Estate, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    # a short wait of the test's own: the held lock ends the rebuild's LOCK TABLE after 50 ms, within the statement
    # budget of 100 ms, so the run proves the give-up and waits no longer than it must
    monkeypatch.setattr(rebuild, "LOCK_TIMEOUT_MS", 50)
    with migrated_db.connect(migrated_db.writer_role) as holder:
        holder.execute("LOCK TABLE hub.task IN ROW EXCLUSIVE MODE")
        with pytest.raises(psycopg.errors.LockNotAvailable):
            run(estate, check=True)
