"""Append-only tables (02-data-model.md section 1.2): UPDATE, DELETE and TRUNCATE fail on every [AO] table.

The owner holds every privilege, so for the owner the trigger `hub.refuse_change()` is what refuses; the writer
additionally lacks the UPDATE, DELETE and TRUNCATE privileges. `ENABLE ALWAYS` keeps the triggers active under
`session_replication_role = replica`.

The row each test inserts into an [AO] table is that table's `append_only_sample`, and the triggers a table has beside
those its flags and the row history derive are its `triggers`, both in its file `tests/platform/hub/schema/<table>.json`
(`tests/platform/hub/schema_tables.py`): a pull request that adds an [AO] table or a trigger changes that table's file,
not a list shared by every table.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest
from psycopg import sql
from psycopg.types.json import Jsonb

from agent_hub.storage.history import ARCHIVED, HISTORY
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.schema_tables import APPEND_ONLY, KEEP_TABLES, OWNER_WRITTEN, SAMPLES, TRIGGERS

NOW = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
HASH = "a" * 64


def _value(value: Any) -> Any:
    """A value of a sample row of the table files (`schema_tables.SAMPLE_FORMS`) as the insert takes it: a fresh UUID,
    the fixed time `NOW` or its day, bytes, `jsonb`, or the JSON value itself."""
    if not isinstance(value, dict):
        return value
    ((form, given),) = value.items()
    if form == "uuid":
        return uuid.uuid4()
    if form == "time":
        return NOW
    if form == "date":
        return NOW.date()
    if form == "bytes":
        return bytes.fromhex(given)
    if form == "jsonb":
        return Jsonb(given)
    raise AssertionError(f"no sample form {form!r} (schema_tables.SAMPLE_FORMS)")


def _row(table: str) -> dict[str, Any]:
    """One valid row of an [AO] table: `append_only_sample` of its file `tests/platform/hub/schema/<table>.json`."""
    return {column: _value(value) for column, value in SAMPLES[table].items()}


def _release_request(connection: psycopg.Connection[Any]) -> uuid.UUID:
    """A release request row: what a release approval refers to (ADR-1821, foreign key)."""
    request = uuid.uuid4()
    connection.execute(
        "INSERT INTO hub.release_request (id, request_id, org_id, wg_id, number, base, head, tree, target, seq, text,"
        " proposal_sig, issued, not_after, state, created_by, created_at, updated_at) VALUES (%s, %s, %s, %s, 1, %s,"
        " %s, %s, %s, 1, 't', 's', %s, %s, 'open', %s, %s, %s)",
        (
            request,
            HASH,
            uuid.uuid4(),
            uuid.uuid4(),
            "b" * 40,
            "c" * 40,
            "d" * 40,
            uuid.uuid4(),
            NOW,
            NOW,
            uuid.uuid4(),
            NOW,
            NOW,
        ),
    )
    return request


def _core_repo(connection: psycopg.Connection[Any]) -> uuid.UUID:
    """A core repository row: what a change or task link of a core pull request refers to (ADR-1137, foreign key)."""
    repo = uuid.uuid4()
    connection.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, 'dfxswiss/agent', %s)",
        (repo, uuid.uuid4(), NOW),
    )
    return repo


def _milestone(connection: psycopg.Connection[Any]) -> uuid.UUID:
    """A milestone row: what a transition refers to (ADR-1049, foreign key)."""
    milestone = uuid.uuid4()
    connection.execute(
        "INSERT INTO hub.milestone (id, org_id, responsible_id, target_day, target_zone, due_at, created_at,"
        " created_by, updated_at, updated_by) VALUES (%s, %s, %s, '2026-12-31', 'UTC', %s, %s, %s, %s, %s)",
        (milestone, uuid.uuid4(), uuid.uuid4(), NOW, NOW, uuid.uuid4(), NOW, uuid.uuid4()),
    )
    return milestone


def _device(connection: psycopg.Connection[Any]) -> uuid.UUID:
    """A device row: what a load measurement refers to (the one [AO] table with a foreign key)."""
    device = uuid.uuid4()
    connection.execute("INSERT INTO hub.principal (id, kind, created_at) VALUES (%s, 'device', %s)", (device, NOW))
    connection.execute(
        "INSERT INTO hub.device (id, kind, kem_pub, sig_pub, owner_org, state, enrolled_at, agent_version, os, arch,"
        " updated_at) VALUES (%s, 'org', %s, %s, %s, 'active', %s, '0.1.0', 'macos', 'arm64', %s)",
        (device, bytes(32), device.bytes * 2, uuid.uuid4(), NOW, NOW),
    )
    return device


def _insert(connection: psycopg.Connection[Any], table: str) -> None:
    row = _row(table)
    if table == "device_load":
        row["device_id"] = _device(connection)
    if table == "milestone_transition":
        row["milestone_id"] = _milestone(connection)
    if table in ("core_pull_change", "core_pull_task", "core_pull_revert", "pull_record"):
        row["repo_id"] = _core_repo(connection)
    if table in ("pull_finding", "pull_record_comparison"):
        record = _row("pull_record")
        record["repo_id"] = _core_repo(connection)
        connection.execute(
            sql.SQL("INSERT INTO hub.pull_record ({}) VALUES ({})").format(
                sql.SQL(", ").join(sql.Identifier(column) for column in record),
                sql.SQL(", ").join(sql.Placeholder() for _ in record),
            ),
            list(record.values()),
        )
        row["record_id"] = record["id"]
        if table == "pull_record_comparison":
            row["repo_id"] = record["repo_id"]
    if table in ("release_approval", "release_approval_again", "release_exception"):
        row["release_id"] = _release_request(connection)
    if table == "core_pull_open_person":
        snapshot = _row("core_pull_open_snapshot")
        connection.execute(
            sql.SQL("INSERT INTO hub.core_pull_open_snapshot ({}) VALUES ({})").format(
                sql.SQL(", ").join(sql.Identifier(column) for column in snapshot),
                sql.SQL(", ").join(sql.Placeholder() for _ in snapshot),
            ),
            list(snapshot.values()),
        )
        row["snapshot_id"] = snapshot["id"]
    if table == "core_pull_open_point":
        slot = _row("core_pull_open_slot")
        connection.execute(
            "INSERT INTO hub.core_pull_open_slot (org_id, slot, state, state_aged) VALUES (%s, %s, %s, %s)",
            [slot[column] for column in ("org_id", "slot", "state", "state_aged")],
        )
        row |= {"org_id": slot["org_id"], "slot": slot["slot"]}
    connection.execute(
        sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
            sql.Identifier("hub", table),
            sql.SQL(", ").join(sql.Identifier(column) for column in row),
            sql.SQL(", ").join(sql.Placeholder() for _ in row),
        ),
        list(row.values()),
    )


TRUNCATED_WITH = {
    "core_pull_open_slot": ("core_pull_open_point",),
    "core_pull_open_snapshot": ("core_pull_open_person",),
    "org_unique_name": ("org_current_name",),
    "pull_record": ("pull_finding", "task_todo_item", "core_review", "pull_record_comparison", "release_review_run"),
}
"""An append-only table others reference: PostgreSQL refuses its TRUNCATE for the foreign key before any trigger runs,
so the TRUNCATE names the referencing tables too, after it - the table's own truncate guard fires first."""


def _changes(table: str) -> list[sql.Composed]:
    first = next(iter(_row(table)))
    name = sql.Identifier("hub", table)
    truncated = [name, *(sql.Identifier("hub", other) for other in TRUNCATED_WITH.get(table, ()))]
    return [
        sql.SQL("UPDATE {} SET {} = {}").format(name, sql.Identifier(first), sql.Identifier(first)),
        sql.SQL("DELETE FROM {}").format(name),
        sql.SQL("TRUNCATE {}").format(sql.SQL(", ").join(truncated)),
    ]


ROW_GUARDS = {"audit": "refuse_audit_change"}
"""The append-only tables whose row trigger runs a guard of their own instead of `hub.refuse_change()`: `hub.audit`
(migration 20261215135608_audit_anchor, ADR-063 section 6). Every other append-only table, and every TRUNCATE trigger,
keeps `hub.refuse_change()`."""


def test_every_append_only_table_has_both_triggers_enabled_always(owner: psycopg.Connection[Any]) -> None:
    rows = owner.execute(
        "SELECT c.relname, t.tgname, t.tgenabled, t.tgtype, p.proname FROM pg_trigger t"
        " JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
        " JOIN pg_proc p ON p.oid = t.tgfoid WHERE n.nspname = 'hub' AND NOT t.tgisinternal ORDER BY 1, 2"
    ).fetchall()
    expected = []
    for table in sorted(APPEND_ONLY):
        # tgtype bits: 1 row, 2 before, 8 delete, 16 update, 32 truncate.
        expected.append((table, f"{table}_no_change", "A", 1 | 2 | 8 | 16, ROW_GUARDS.get(table, "refuse_change")))
        expected.append((table, f"{table}_no_truncate", "A", 2 | 32, "refuse_change"))
    # the triggers a table file names beside these and those below (`triggers` of
    # tests/platform/hub/schema/<table>.json, the words of tgtype in `schema_tables.TRIGGER_BITS`, why each exists in
    # the file's notes)
    for table, trigger in TRIGGERS:
        expected.append((table, trigger.name, trigger.enabled, trigger.tgtype, trigger.function))
    # one trigger of the same name on both tables of a re-run, which no table file can name (its triggers carry the
    # table's name): before an insert only (4 = insert) it refuses an idempotency key the other table holds, and it
    # changes or removes no row (migration 20261228190500_workflow_run_outside, ADR-3800)
    for table in ("workflow_run_outside", "workflow_run_request"):
        expected.append((table, "workflow_run_key", "O", 1 | 2 | 4, "workflow_run_key"))
    # rule E-66: the keep tables are append-only as well (migrations 20261210092540_row_history,
    # 20261210092541_removed_archives); the history of a deleted or overwritten row after the change
    # (`agent_hub.storage.history`, 0 = after) ...
    for table in KEEP_TABLES:
        expected.append((table, f"{table}_no_change", "A", 1 | 2 | 8 | 16, "refuse_change"))
        expected.append((table, f"{table}_no_truncate", "A", 2 | 32, "refuse_change"))
    for table, triggers in HISTORY.items():
        for kept in triggers:
            before = 2 if kept.timing == "BEFORE" else 0
            kind = 1 | before | (8 if kept.covers_delete() else 0) | (16 if kept.covers_update() else 0)
            expected.append((table, f"{table}_{kept.suffix}", "O", kind, "keep_row"))
    # ... and the move of a deleted row of a bulk table into its archive
    for table in ARCHIVED:
        expected.append((table, f"{table}_removed", "O", 1 | 8, f"{table}_removed"))
    assert sorted(rows) == sorted(expected)


@pytest.mark.parametrize("table", APPEND_ONLY)
def test_owner_cannot_change_append_only_rows(owner: psycopg.Connection[Any], table: str) -> None:
    _insert(owner, table)
    for statement in _changes(table):
        with pytest.raises(psycopg.errors.RaiseException, match="append-only rows are never changed or removed"):
            owner.execute(statement)
    count = owner.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier("hub", table))).fetchone()
    assert count == (1,)


@pytest.mark.parametrize("table", APPEND_ONLY)
def test_writer_inserts_but_cannot_change_append_only_rows(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], table: str
) -> None:
    if table in OWNER_WRITTEN:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            _insert(writer, table)
        writer.rollback()
        _insert(owner, table)
    else:
        _insert(writer, table)
    for statement in _changes(table):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            writer.execute(statement)


@pytest.mark.parametrize("table", APPEND_ONLY)
def test_triggers_fire_in_replica_mode(migrated_db: HubDatabase, table: str) -> None:
    with migrated_db.admin() as admin:
        _insert(admin, table)
        admin.execute("SET session_replication_role = replica")
        for statement in _changes(table):
            with pytest.raises(psycopg.errors.RaiseException):
                admin.execute(statement)


PIECES = (
    "INSERT INTO hub.audit_piece_window (route, object_id, actor_id, actor_kind, org_id, wg_id, opened_at, last_at,"
    " positions, requests, repeated) VALUES ('r', gen_random_uuid(), gen_random_uuid(), 'device', gen_random_uuid(),"
    " gen_random_uuid(), now(), now(), '{[0,3)}', 4, '{\"1\": 1}') RETURNING id"
)
"""A window of accepted pieces whose audit row is not written yet (migration 20261225101500_audit_piece_window)."""


@pytest.mark.parametrize("replica", [False, True])
def test_a_window_of_pieces_only_gains_pieces_until_its_row_is_written(
    migrated_db: HubDatabase, *, replica: bool
) -> None:
    """The guard of `hub.audit_piece_window` (`hub.audit_piece_window_kept`, enabled always), for the owner as well and
    under `session_replication_role = replica`: no delete, no truncate, no other object or actor, no position less, no
    later first and no earlier last request, no piece in an ended window and no change of a written one."""
    change = "UPDATE hub.audit_piece_window SET {} WHERE id = %s"

    def refused(admin: psycopg.Connection[Any], *changes: str) -> None:
        for text in changes:
            with pytest.raises(psycopg.errors.RaiseException):
                admin.execute(change.format(text), (row,))
        with pytest.raises(psycopg.errors.RaiseException):
            admin.execute("DELETE FROM hub.audit_piece_window WHERE id = %s", (row,))
        with pytest.raises(psycopg.errors.RaiseException):
            admin.execute("TRUNCATE hub.audit_piece_window")

    with migrated_db.admin() as admin:
        if replica:
            admin.execute("SET session_replication_role = replica")
        found = admin.execute(PIECES).fetchone()
        assert found is not None
        row = found[0]
        refused(admin, "positions = '{[0,2)}'", "requests = 3", "object_id = gen_random_uuid()", "actor_kind = 'user'")
        refused(admin, "opened_at = opened_at + interval '1 s'", "last_at = last_at - interval '1 s'")
        admin.execute(change.format("positions = '{[0,3),[5,6)}', requests = 5"), (row,))
        earlier, later = "opened_at = opened_at - interval '1 s'", "last_at = last_at + interval '1 s'"
        admin.execute(change.format(f"{earlier}, {later}"), (row,))
        with pytest.raises(psycopg.errors.CheckViolation):
            admin.execute(change.format("written_at = now()"), (row,))
        admin.execute(change.format("ended_at = now()"), (row,))
        refused(admin, "positions = '{[0,9)}'", "requests = 6", "repeated = '{}'", "ended_at = NULL", earlier, later)
        admin.execute(change.format("written_at = now()"), (row,))
        refused(admin, "written_at = NULL", "last_at = now()")


WAITING_ROW = (
    "INSERT INTO hub.audit_read_wait (at, actor_kind, action, result, detail)"
    " VALUES (now(), 'user', 'read.me', 'ok', '{}'::jsonb) RETURNING id"
)
"""A read's first row that waits for its place in the chain (migration 20261218173012_audit_read_wait)."""


@pytest.mark.parametrize("replica", [False, True])
def test_a_waiting_read_row_changes_only_its_chain_place_once(migrated_db: HubDatabase, *, replica: bool) -> None:
    """The guard of `hub.audit_read_wait` (`hub.audit_read_wait_kept`, enabled always): for the owner, who holds every
    privilege, also under `session_replication_role = replica`, the database refuses a delete, a truncate, a change of
    any other column and every change of the chain place but the first setting; that one setting passes."""
    with migrated_db.admin() as admin:
        if replica:
            admin.execute("SET session_replication_role = replica")
        found = admin.execute(WAITING_ROW).fetchone()
        assert found is not None
        row = found[0]
        refused_before = (
            ("DELETE FROM hub.audit_read_wait WHERE id = %s", (row,)),
            ("TRUNCATE hub.audit_read_wait", None),
            ("UPDATE hub.audit_read_wait SET action = 'read.org' WHERE id = %s", (row,)),
            ("UPDATE hub.audit_read_wait SET chained_seq = 7, detail = '{\"x\": 1}'::jsonb WHERE id = %s", (row,)),
        )
        for statement, params in refused_before:
            with pytest.raises(psycopg.errors.RaiseException):
                admin.execute(statement, params)
        admin.execute("UPDATE hub.audit_read_wait SET chained_seq = 7 WHERE id = %s", (row,))
        for statement, params in (
            ("UPDATE hub.audit_read_wait SET chained_seq = 8 WHERE id = %s", (row,)),
            ("UPDATE hub.audit_read_wait SET chained_seq = NULL WHERE id = %s", (row,)),
            ("DELETE FROM hub.audit_read_wait WHERE id = %s", (row,)),
        ):
            with pytest.raises(psycopg.errors.RaiseException):
                admin.execute(statement, params)
        assert admin.execute("SELECT chained_seq FROM hub.audit_read_wait WHERE id = %s", (row,)).fetchone() == (7,)
