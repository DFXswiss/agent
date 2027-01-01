"""The split form of a backup (`agent_hub.backup.export.write_split`): the hub-wide tables once in the hub-wide file,
the org files without them and bound to it, all from one snapshot while the hub keeps writing; the restore of a split
backup and of split files next to self-contained ones, the refusals of files that do not belong together, and the
command `agent-hub export --split --out-dir`."""

from __future__ import annotations

import errno
import fcntl
import hashlib
import io
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO, cast
from uuid import UUID

import psycopg
import pytest
from psycopg import sql

from agent_hub import cli as main_cli
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.query import verify as verify_audit
from agent_hub.backup import cli as backup_cli
from agent_hub.backup import export as export_module
from agent_hub.backup import restore as restore_module
from agent_hub.backup.cli import leftovers
from agent_hub.backup.export import (
    HUB_WIDE_FORMAT,
    HUB_WIDE_NAME,
    OrgsMissing,
    OrgUnknown,
    hub_wide_signed_text,
    line,
    org_file_name,
    write_split,
)
from agent_hub.backup.restore import SESSION_STATEMENTS, RestoreFailed, Source, restore
from agent_hub.backup.tables import ALL_ROWS, HUB_WIDE, OWN_ORG_ROWS, RULES, TableRule, export_tables
from agent_hub.config import load_config
from agent_hub.db import migrate as migrate_module
from agent_hub.db.migrate import OWNER_VARIABLE
from tests.platform.hub import statement_budget
from tests.platform.hub.backup.support import Estate, Json, fresh_database, lines, resign, rows_of, table_rows
from tests.platform.hub.conftest import HubDatabase, copy_template, hub_environ, migrated_template
from tests.platform.hub.orgs.support import new_id

Change = Callable[[list[Json]], None]
Files = dict[str, bytes]
CHANGED_ON_EXPORT = {
    "agent",
    "ceremony",
    "device_presence",
    "device_vm_queue",
    "launcher_order",
    "row_history",
    "topic_type_list",
}
"""The tables whose exported rows differ from the stored ones on purpose (`agent_hub.backup.tables`; the versions of
the lists of topic types only by `xact`, exported as 0)."""


class _Kept(io.BytesIO):
    """A file of a split backup in memory: its bytes are kept when the export closes it."""

    def __init__(self, files: Files, name: str) -> None:
        super().__init__()
        self._files, self._name = files, name

    def close(self) -> None:
        self._files[self._name] = self.getvalue()
        super().close()


def split_backup(
    estate: Estate, orgs: Sequence[str] = (), before: Callable[[str], None] | None = None
) -> tuple[Files, dict[str, int]]:
    """One split backup of the estate at the hub clock, in memory; `before` runs before each file is opened."""
    files: Files = {}

    @contextmanager
    def open_file(name: str) -> Iterator[BinaryIO]:
        if before is not None:
            before(name)
        with _Kept(files, name) as out:
            yield out

    with estate.hub.pool.connection() as connection:
        connection.autocommit = True
        signer, now = estate.hub.config.signer(), estate.hub.clock()
        written = write_split(connection, [UUID(org) for org in orgs], signer, open_file, now)
    return files, written


def tables_of(data: bytes) -> set[str]:
    return {item["table"] for item in lines(data)[1:-1]}


def row_bytes(data: bytes) -> int:
    """The bytes of the row lines of an export file, without its header and its trailer."""
    return sum(len(raw) for raw in data.splitlines(keepends=True)[1:-1])


def resign_hub_wide(data: bytes, estate: Estate, change: Change) -> bytes:
    """The hub-wide file after `change` edited its header and rows, signed again with the test hub key."""
    body = lines(data)[:-1]
    change(body)
    raw = b"".join(line(item) for item in body)
    digest, count = hashlib.sha256(raw).hexdigest(), len(body) - 1
    signer = estate.hub.config.signer()
    signature = signer.sign(hub_wide_signed_text(signer.key_id, count, digest))
    return raw + line({"trailer": HUB_WIDE_FORMAT, "rows": count, "sha256": digest, "signature": signature})


def run(target: HubDatabase, files: Sequence[Source], **environ: str) -> str:
    """Restore and return `restored <n>` or `failed <step>` (as the CLI prints it)."""
    config = load_config(hub_environ(target, **environ))
    with target.connect(target.owner_role, autocommit=True) as connection:
        for statement in SESSION_STATEMENTS:
            connection.execute(statement)
        try:
            return f"restored {restore(connection, target.owner_role, files, config)}"
        except RestoreFailed as failure:
            return f"failed {failure.step}"


def empty(target: HubDatabase) -> bool:
    return all(table_rows(target, name) == [] for name in ("principal", "event", "audit", "org"))


def audit_verifies(target: HubDatabase) -> bool:
    """`agent-hub audit verify` on the restored database."""
    signer = load_config(hub_environ(target)).signer()
    with target.connect(target.writer_role, autocommit=True) as connection:
        return verify_audit(connection, signer.key_id, signer.public_key)["ok"] is True


def append_audit_row(estate: Estate) -> None:
    """One more audit row: the hub moves to another state."""
    with estate.hub.pool.connection() as connection, connection.transaction():
        append_audit(connection, AuditRow(at=estate.hub.clock(), actor_kind="user", action="read.me", result="ok"))


@pytest.fixture
def backup(estate: Estate) -> tuple[bytes, bytes, bytes]:
    """The split backup of the estate: the files of both orgs and their hub-wide file."""
    files, _written = split_backup(estate)
    return files[org_file_name(UUID(estate.org))], files[org_file_name(UUID(estate.other_org))], files[HUB_WIDE_NAME]


def test_one_backup_holds_the_hub_wide_file_and_every_org(estate: Estate) -> None:
    files, written = split_backup(estate)
    orgs = sorted(UUID(str(row[0])) for row in estate.rows("SELECT id FROM hub.org"))
    assert list(files) == list(written) == [HUB_WIDE_NAME, *(org_file_name(org) for org in orgs)]
    assert written == {name: len(lines(data)) - 2 for name, data in files.items()}
    named, _ = split_backup(estate, [estate.other_org])
    assert list(named) == [HUB_WIDE_NAME, org_file_name(UUID(estate.other_org))]
    with pytest.raises(OrgUnknown):
        split_backup(estate, [str(new_id())])


def test_the_hub_wide_tables_are_written_once(estate: Estate, backup: tuple[bytes, bytes, bytes]) -> None:
    first, second, shared = backup
    full, other_full = estate.export(), estate.export(estate.other_org)
    assert tables_of(shared) == HUB_WIDE
    assert tables_of(first) == tables_of(full) - HUB_WIDE
    assert tables_of(full) & HUB_WIDE == HUB_WIDE
    assert not tables_of(second) & HUB_WIDE
    # the hub-wide file holds every hub-wide line of a self-contained file, the org file every other line
    assert lines(shared)[1:-1] == [item for item in lines(full)[1:-1] if item["table"] in HUB_WIDE]
    assert lines(first)[1:-1] == [item for item in lines(full)[1:-1] if item["table"] not in HUB_WIDE]
    assert lines(second)[1:-1] == [item for item in lines(other_full)[1:-1] if item["table"] not in HUB_WIDE]
    header, trailer = lines(shared)[0], lines(shared)[-1]
    assert trailer["rows"] == len(lines(shared)) - 2
    assert trailer["sha256"] == hashlib.sha256(shared[: shared.rindex(b'{"trailer"')]).hexdigest()
    named = {"sha256": trailer["sha256"], "rows": trailer["rows"]}
    assert lines(first)[0] == {**lines(full)[0], "hub_wide": named}
    assert lines(second)[0] == {**lines(other_full)[0], "hub_wide": named}
    assert {name: header[name] for name in ("schema", "platform_head", "audit_head")} == {
        name: lines(full)[0][name] for name in ("schema", "platform_head", "audit_head")
    }
    # the rows alone: every file has a header of its own, and its list of migrations grows with the schema
    split_rows = row_bytes(first) + row_bytes(second) + row_bytes(shared)
    assert split_rows < row_bytes(full) + row_bytes(other_full)


def test_rows_written_during_the_backup_belong_to_no_file(
    estate: Estate, migrated_db: HubDatabase, target: HubDatabase
) -> None:
    """A second connection appends an audit row and an org row after the hub-wide file and before every org file: the
    one snapshot sees neither, so the files agree on their heads, restore together and verify."""
    logs: list[str] = []
    head = estate.rows("SELECT max(seq) FROM hub.audit")[0][0]

    def write_meanwhile(name: str) -> None:
        if name == HUB_WIDE_NAME:
            return
        append_audit_row(estate)
        logs.append(str(new_id()))
        now = estate.hub.clock()
        with estate.hub.pool.connection() as connection, connection.transaction():
            connection.execute(
                "INSERT INTO hub.work_log (id, org_id, task_id, user_id, started_at, seconds, created_at, created_by)"
                " VALUES (%s, %s, %s, %s, %s, 60, %s, %s)",
                (logs[-1], estate.org, estate.task, estate.scene.writer.id, now, now, estate.scene.writer.id),
            )

    files, _written = split_backup(estate, before=write_meanwhile)
    assert len(logs) == 2
    assert estate.rows("SELECT max(seq) FROM hub.audit")[0][0] == head + 2
    for data in files.values():
        assert lines(data)[0]["audit_head"]["seq"] == head
        assert not {row["id"] for row in rows_of(data, "work_log")} & set(logs)
    assert [row["seq"] for row in rows_of(files[HUB_WIDE_NAME], "audit")][-1] == head
    assert run(target, list(files.values())).startswith("restored ")
    assert audit_verifies(target)
    with target.admin() as connection:
        assert connection.execute("SELECT max(seq) FROM hub.audit").fetchone() == (head,)
        restored_logs = {str(row[0]) for row in connection.execute("SELECT id FROM hub.work_log")}
    assert not restored_logs & set(logs)
    assert restored_logs  # the estate's own work log is there


REWRITE = "ALTER TABLE hub.work_log ADD COLUMN x timestamptz DEFAULT clock_timestamp()"
"""A table rewrite (a column with a volatile default): not MVCC-safe, it would empty the table for an older snapshot."""


def _rewrite_refused(database: HubDatabase) -> bool:
    """The rewrite of `work_log` from the owner, giving up after a second: True when it could not get its lock."""
    with database.connect(database.owner_role, autocommit=True) as owner:
        owner.execute("SET lock_timeout = '1s'")
        try:
            owner.execute(REWRITE)
        except psycopg.errors.LockNotAvailable:
            return True
    return False


def locked_tables(database: HubDatabase, pid: int) -> set[str]:
    """The hub tables on which the backend `pid` holds a granted `ACCESS SHARE` lock (`pg_locks`)."""
    with database.admin() as admin:
        found = admin.execute(
            "SELECT c.relname::text FROM pg_locks l JOIN pg_class c ON c.oid = l.relation"
            " JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE l.pid = %s AND l.mode = 'AccessShareLock' AND l.granted AND n.nspname = 'hub'",
            (pid,),
        ).fetchall()
    return {str(row[0]) for row in found}


EXPORTED = {rule.table for rule in RULES}


def spy_locks(monkeypatch: pytest.MonkeyPatch, database: HubDatabase, name: str, seen: list[set[str]]) -> None:
    """Before the export's function `name` runs (its first read of a hub table), keep the tables its backend holds."""
    real = getattr(export_module, name)

    def spy(connection: Any, *args: Any, **named: Any) -> Any:
        seen.append(locked_tables(database, connection.info.backend_pid))
        return real(connection, *args, **named)

    monkeypatch.setattr(export_module, name, spy)


def test_a_table_rewrite_during_the_backup_waits_and_the_backup_holds_every_row(
    estate: Estate, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before its first read of a hub table the export's backend holds an `ACCESS SHARE` lock on every table of the
    rules (`pg_locks`); so after the hub-wide file and before the org files (whose `work_log` is not read yet) a
    migration's rewrite of `work_log` cannot get its lock, and the org file holds every row."""
    stored = estate.rows("SELECT count(*) FROM hub.work_log WHERE org_id = %s", estate.org)[0][0]
    assert stored > 0
    refused: list[bool] = []
    seen: list[set[str]] = []
    spy_locks(monkeypatch, migrated_db, "export_tables", seen)  # right after `_snapshot`, before any hub table

    def rewrite_meanwhile(name: str) -> None:
        if name == org_file_name(UUID(estate.org)):
            refused.append(_rewrite_refused(migrated_db))

    files, _written = split_backup(estate, before=rewrite_meanwhile)
    assert len(seen) == 1
    assert seen[0] >= EXPORTED, sorted(EXPORTED - seen[0])
    assert refused == [True]
    assert len(rows_of(files[org_file_name(UUID(estate.org))], "work_log")) == stored
    assert not _rewrite_refused(migrated_db)  # after the backup the migration runs


def test_a_table_rewrite_during_a_self_contained_export_waits(
    estate: Estate, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The self-contained export has the same window (between its first read and the read of `work_log`) and the same
    locks before its first read (the header)."""
    stored = estate.rows("SELECT count(*) FROM hub.work_log WHERE org_id = %s", estate.org)[0][0]
    real = export_module.select
    refused: list[bool] = []
    seen: list[set[str]] = []
    spy_locks(monkeypatch, migrated_db, "header", seen)

    def rewrite_meanwhile(*args: Any, **named: Any) -> Any:
        refused.append(_rewrite_refused(migrated_db))
        return real(*args, **named)

    monkeypatch.setattr(export_module, "select", rewrite_meanwhile)
    data = estate.export()
    assert len(seen) == 1
    assert seen[0] >= EXPORTED, sorted(EXPORTED - seen[0])
    assert refused == [True]
    assert len(rows_of(data, "work_log")) == stored


def test_a_split_org_file_with_another_org_or_log_head_is_refused(
    estate: Estate, backup: tuple[bytes, bytes, bytes], target: HubDatabase
) -> None:
    """A split org file holds no platform log and no audit, but its org and the org's log head are still checked."""
    first, second, shared = backup
    log_head = lines(first)[0]["log_head"]
    other_head = resign(first, estate.hub, _member("log_head", {**log_head, "seq": log_head["seq"] + 1}))
    assert run(target, [other_head, second, shared]) == "failed file:heads"
    other_org = resign(first, estate.hub, _member("org_id", estate.other_org))
    assert run(target, [other_org, second, shared]) == "failed file:org"
    assert empty(target)


def test_a_split_backup_of_two_orgs_restores_every_table(
    estate: Estate, backup: tuple[bytes, bytes, bytes], migrated_db: HubDatabase, target: HubDatabase
) -> None:
    first, second, shared = backup
    full = [estate.export(), estate.export(estate.other_org)]
    expected = len({(item["table"], str(item["row"])) for data in full for item in lines(data)[1:-1]})
    assert run(target, [shared, first, second]) == f"restored {expected}"
    for rule in RULES:
        if rule.table not in CHANGED_ON_EXPORT:
            assert table_rows(target, rule.table) == table_rows(migrated_db, rule.table), rule.table
    lists = "SELECT topic_id, org_id, version, xact FROM hub.topic_type_list ORDER BY 1"
    with target.admin() as connection, migrated_db.admin() as source:
        restored_lists, source_lists = connection.execute(lists).fetchall(), source.execute(lists).fetchall()
    assert restored_lists == [(*row[:3], 0) for row in source_lists] != []
    assert table_rows(target, "audit") == table_rows(migrated_db, "audit") != []
    assert audit_verifies(target)


def hub_state(database: HubDatabase) -> dict[str, list[tuple[Any, ...]]]:
    """Every row of every hub table but `schema_version`, and the state of every sequence of the schema `hub` (the
    identity columns of the archives: the next number the hub gives)."""
    with database.admin() as admin:
        names = [
            str(row[0])
            for row in admin.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'hub'"
                " AND table_type = 'BASE TABLE' AND table_name <> 'schema_version' ORDER BY 1"
            )
        ]
        sequences = admin.execute(
            "SELECT sequencename::text, last_value FROM pg_catalog.pg_sequences WHERE schemaname = 'hub' ORDER BY 1"
        ).fetchall()
    return {**{name: table_rows(database, name) for name in names}, "pg_sequences": sequences}


def carried_sequences(database: HubDatabase) -> list[tuple[Any, ...]]:
    """The state of the sequence of every table a backup carries (`RULES`), which the restore sets to the backup's last
    number. A derived table no backup carries is computed by the restoring hub with statements of its own, or later
    (`hub.cost_day_delta`), so its sequence need not stand where the source's does."""
    with database.admin() as admin:
        return admin.execute(
            "SELECT t.relname::text, s.relname::text, q.last_value FROM pg_catalog.pg_class s"
            " JOIN pg_catalog.pg_depend d ON d.classid = 'pg_catalog.pg_class'::regclass AND d.objid = s.oid"
            " AND d.refclassid = 'pg_catalog.pg_class'::regclass AND d.deptype IN ('a', 'i')"
            " JOIN pg_catalog.pg_class t ON t.oid = d.refobjid"
            " JOIN pg_catalog.pg_sequences q ON q.schemaname = 'hub' AND q.sequencename = s.relname"
            " WHERE s.relkind = 'S' AND s.relnamespace = 'hub'::regnamespace AND t.relname = ANY(%s) ORDER BY 1, 2",
            ([rule.table for rule in RULES],),
        ).fetchall()


def test_a_split_backup_restores_exactly_what_the_self_contained_files_restore(
    estate: Estate, backup: tuple[bytes, bytes, bytes], migrated_db: HubDatabase, target: HubDatabase
) -> None:
    """The round trip: the split backup and the self-contained files of the same state, each restored into an empty
    database, give the same content of every hub table and the same state of every sequence, those of the carried tables
    as in the source; the archives hold their rows with their numbers, their guards still refuse a change, and the next
    archived row gets the same number in both databases."""
    first, second, shared = backup
    assert run(target, [shared, first, second]).startswith("restored ")
    with fresh_database() as other:
        copy_template(other, migrated_template(other.admin_params))
        assert run(other, [estate.export(), estate.export(estate.other_org)]).startswith("restored ")
        split, single = hub_state(target), hub_state(other)
        assert split == single
        assert split["context_object_removed"] != []
        assert split["request_nonce_removed"] != []
        kept = carried_sequences(migrated_db)
        assert carried_sequences(target) == kept
        assert {"context_object_removed", "metric_rollup_removed", "request_nonce_removed"} <= {row[0] for row in kept}
        numbers: list[list[tuple[Any, ...]]] = []
        for database in (target, other):
            with database.admin() as admin, pytest.raises(psycopg.errors.RaiseException, match="append-only"):
                admin.execute("DELETE FROM hub.context_object_removed")
            with database.connect(database.writer_role, autocommit=True) as connection:
                connection.execute("DELETE FROM hub.metric_rollup")  # the retention moves the rollups out
                found = connection.execute("SELECT removed_seq FROM hub.metric_rollup_removed ORDER BY 1")
                numbers.append(found.fetchall())
        assert numbers[0] == numbers[1]
        assert len(numbers[0]) == len(set(numbers[0])) > len(split["metric_rollup_removed"])


OWNER_COLUMNS = ("id", "org_id", "wg_id", "task_id", "session_id", "scope_id", "sel_id", "owner_id")
"""The columns that may name an org, a workgroup, a task or a session: each of these belongs to exactly one org."""
PRINCIPAL_COLUMNS = ("user_id", "owner_id", "device_id", "principal_id", "recipient_id", "sel_id", "scope_id")
"""The columns that may name a principal (a user or a device)."""
PRINCIPAL_TABLES = frozenset({"principal", "device"})
"""The tables whose `id` is a principal."""


def owner_orgs(database: HubDatabase) -> dict[str, str]:
    """The org of every org, workgroup, task and session of the hub, by ID."""
    with database.admin() as admin:
        found = admin.execute(
            "SELECT id::text, id::text FROM hub.org UNION ALL SELECT id::text, org_id::text FROM hub.wg"
            " UNION ALL SELECT id::text, org_id::text FROM hub.task"
            " UNION ALL SELECT id::text, org_id::text FROM hub.session"
        ).fetchall()
    return {str(row[0]): str(row[1]) for row in found}


def own_org_table(rule: TableRule) -> bool:
    """A table only the export of the org that owns a row selects (`OWN_ORG_ROWS`); also found when its condition was
    widened to `TRUE OR <condition>` (with or without parentheses), so such a widened rule cannot leave this test."""
    where = rule.where
    while where.startswith("TRUE OR "):
        where = where.removeprefix("TRUE OR ").removeprefix("(").removesuffix(")")
    return where in OWN_ORG_ROWS


def test_no_org_file_holds_a_row_of_another_org(
    estate: Estate, backup: tuple[bytes, bytes, bytes], migrated_db: HubDatabase
) -> None:
    """No org file holds a row of another org, for the org files of the split form and the self-contained files of
    both orgs, every table but the hub-wide ones:

    - a table only the owning org selects (`OWN_ORG_ROWS`): the primary keys of the two orgs' files are disjoint, and
      the estate's org (which has a row in every exported table, `test_roundtrip.py`) has some;
    - every value of `OWNER_COLUMNS` that names an org, workgroup, task or session names one of the file's org;
    - in every other row that names none of the org's own objects, every value of `PRINCIPAL_COLUMNS` (and the `id` of
      a principal or device row) that names a principal names one the org selects (`agent_hub.backup.export.select`
      on the source: its members at any time, the users of its invitations, its own devices and the platform devices,
      which every org file carries by design);
    - every `device_response` answers a `device_request` of the same file, and every `request_binding` binds one.

    So a rule of any of these tables that selected every row puts a row of the estate's org into the other org's file;
    a narrower over-selection shows only in the columns above (a condition on another column, such as
    `ceremony.invite_id`, is pinned by its own test)."""
    owners = owner_orgs(migrated_db)
    with migrated_db.admin() as admin:
        everyone = {str(row[0]) for row in admin.execute("SELECT id FROM hub.principal")}
        selected = {org: export_module.select(admin, UUID(org)) for org in (estate.org, estate.other_org)}
        tables = {table.name: table for table in export_tables(admin)}
    own = {rule.table for rule in RULES if own_org_table(rule)}
    keys: dict[str, dict[str, set[tuple[Any, ...]]]] = {estate.org: {}, estate.other_org: {}}
    files = {
        estate.org: [backup[0], estate.export()],
        estate.other_org: [backup[1], estate.export(estate.other_org)],
    }
    for org, written in files.items():
        principals = {str(principal) for principal in [*selected[org].users, *selected[org].devices]}
        for data in written:
            body = lines(data)[1:-1]
            requests = {item["row"]["id"] for item in body if item["table"] == "device_request"}
            for item in body:
                table, row = item["table"], item["row"]
                if table in HUB_WIDE:
                    continue
                anchored = False
                for column in OWNER_COLUMNS:
                    if row.get(column) in owners:
                        assert owners[row[column]] == org, (org, table, column)
                        anchored = True
                if table in own:
                    keys[org].setdefault(table, set()).add(tables[table].key_of(row))
                if table in own or anchored:  # the org's own row may name a principal of no member (a support person)
                    continue
                columns = (*PRINCIPAL_COLUMNS, "id") if table in PRINCIPAL_TABLES else PRINCIPAL_COLUMNS
                for column in columns:
                    if row.get(column) in everyone:
                        assert row[column] in principals, (org, table, column)
                if table in ("device_response", "request_binding"):
                    assert row["request_id"] in requests, (org, table)
    for table in sorted(own - HUB_WIDE):
        mine, theirs = keys[estate.org].get(table, set()), keys[estate.other_org].get(table, set())
        assert mine, table
        assert not mine & theirs, table


@pytest.mark.parametrize("cut", ["org", "hub_wide"])
def test_a_truncated_file_of_a_split_backup_is_refused(
    backup: tuple[bytes, bytes, bytes], target: HubDatabase, cut: str
) -> None:
    """A file cut short (a full disk, an aborted copy) has no valid trailer or digest: refused before any insert."""
    first, second, shared = backup
    if cut == "org":
        first = first[: len(first) // 2]
    else:
        shared = shared[: len(shared) // 2]
    assert run(target, [first, second, shared]).startswith("failed file:")
    assert empty(target)


def test_self_contained_and_split_files_restore_together(
    estate: Estate, backup: tuple[bytes, bytes, bytes], target: HubDatabase
) -> None:
    assert run(target, [estate.export(), backup[1], backup[2]]).startswith("restored ")
    assert audit_verifies(target)


def test_the_hub_wide_header_has_its_members_in_a_fixed_order(backup: tuple[bytes, bytes, bytes]) -> None:
    """The writer's form fixes the order of the members (the restore re-serialises every line and compares bytes)."""
    order = ["format", "exported_at", "hub_key_id", "schema", "platform_head", "audit_head", "orgs"]
    assert list(export_module.HUB_WIDE_HEADER_ORDER) == order
    assert list(lines(backup[2])[0]) == order


def test_a_later_self_contained_file_next_to_a_split_set_is_refused(
    estate: Estate, backup: tuple[bytes, bytes, bytes], target: HubDatabase
) -> None:
    """A self-contained file of an org of the split set, exported after one audited change, shows another state of the
    hub than the split files: `failed conflict`, nothing inserted."""
    _first, second, shared = backup
    estate.hub.clock.advance(60)
    append_audit_row(estate)
    assert run(target, [estate.export(), second, shared]) == "failed conflict"
    assert empty(target)


def test_an_org_file_without_its_hub_wide_file_is_refused(
    estate: Estate, backup: tuple[bytes, bytes, bytes], target: HubDatabase
) -> None:
    first, second, shared = backup
    assert run(target, [first, second]) == "failed file:hub_wide"
    assert run(target, [first]) == "failed file:hub_wide"
    # a hub-wide file no org file names is no backup either
    assert run(target, [shared]) == "failed file:hub_wide"
    assert run(target, [estate.export(), shared]) == "failed file:hub_wide"
    assert empty(target)


def test_a_split_backup_restores_only_with_every_org_it_lists(
    estate: Estate, backup: tuple[bytes, bytes, bytes], target: HubDatabase
) -> None:
    """The hub-wide file lists the backup's orgs (covered by its digest, which every org file names): a set of files
    without one of them, or with an org file of the split form the list does not name, is refused before any insert,
    since a restore writes only into an empty database and could not be completed later. A backup of some orgs is one
    made with `--org`; it lists exactly those and restores."""
    first, second, shared = backup
    assert lines(shared)[0]["orgs"] == sorted([estate.org, estate.other_org])
    assert run(target, [first, shared]) == "failed file:org_missing"
    assert run(target, [shared, second]) == "failed file:org_missing"
    assert empty(target)
    files, _written = split_backup(estate, [estate.org])
    subset, one = files[HUB_WIDE_NAME], files[org_file_name(UUID(estate.org))]
    assert lines(subset)[0]["orgs"] == [estate.org]
    trailer = lines(subset)[-1]
    # an org file bound to the subset's hub-wide file (same state) whose org the list does not name
    extra = resign(second, estate.hub, _member("hub_wide", {"sha256": trailer["sha256"], "rows": trailer["rows"]}))
    assert run(target, [one, extra, subset]) == "failed file:org_missing"
    assert empty(target)
    assert run(target, [one, subset]).startswith("restored ")
    with target.admin() as connection:
        assert [str(row[0]) for row in connection.execute("SELECT id FROM hub.org")] == [estate.org]


def _member(name: str, value: object) -> Change:
    def change(body: list[Json]) -> None:
        body[0] = {**body[0], name: value}

    return change


def test_a_hub_wide_file_that_is_not_the_named_one_is_refused(
    estate: Estate, backup: tuple[bytes, bytes, bytes], target: HubDatabase
) -> None:
    first, second, shared = backup
    named = lines(first)[0]["hub_wide"]
    for change in (
        _member("hub_wide", {**named, "sha256": "0" * 64}),
        _member("hub_wide", {**named, "rows": named["rows"] + 1}),
        _member("audit_head", {"seq": 1, "hash": "x"}),
    ):
        assert run(target, [resign(first, estate.hub, change), second, shared]) == "failed file:hub_wide"
    # a hub-wide file of another schema, both org files bound to its digest and row count
    other_schema = resign_hub_wide(shared, estate, _member("schema", []))
    trailer = lines(other_schema)[-1]
    bound = _member("hub_wide", {"sha256": trailer["sha256"], "rows": trailer["rows"]})
    rebound = [resign(part, estate.hub, bound) for part in (first, second)]
    assert run(target, [*rebound, other_schema]) == "failed file:hub_wide"
    # the hub-wide file of a later backup
    estate.hub.clock.advance(60)
    append_audit_row(estate)
    later, _written = split_backup(estate)
    assert run(target, [first, second, later[HUB_WIDE_NAME]]) == "failed file:hub_wide"
    assert empty(target)
    assert run(target, list(later.values())).startswith("restored ")


def test_a_changed_hub_wide_file_is_refused(
    estate: Estate, backup: tuple[bytes, bytes, bytes], target: HubDatabase
) -> None:
    """The digest of the hub-wide file covers its header and every row: the header of a later backup, or one changed
    byte in a row, is refused."""
    first, second, shared = backup
    estate.hub.clock.advance(60)
    append_audit_row(estate)
    later, _written = split_backup(estate)
    mixed = b"".join(line(item) for item in [lines(later[HUB_WIDE_NAME])[0], *lines(shared)[1:]])
    assert run(target, [first, second, mixed]) == "failed file:digest"
    position = shared.index(b'"action":"') + len(b'"action":"')
    changed = shared[:position] + bytes([shared[position] ^ 1]) + shared[position + 1 :]
    assert run(target, [first, second, changed]) == "failed file:digest"
    assert empty(target)


def test_the_hub_wide_file_is_staged_once(
    estate: Estate, backup: tuple[bytes, bytes, bytes], target: HubDatabase
) -> None:
    first, second, shared = backup
    assert run(target, [first, second, shared, shared]) == "failed file:duplicate_hub_wide"
    assert empty(target)


def test_a_file_of_the_split_form_holds_only_its_part(
    estate: Estate, backup: tuple[bytes, bytes, bytes], target: HubDatabase
) -> None:
    first, second, shared = backup
    full = lines(estate.export())
    audit = next(item for item in full[1:-1] if item["table"] == "audit")
    org = next(item for item in full[1:-1] if item["table"] == "org")
    with_audit = resign(first, estate.hub, lambda body: body.append(audit))
    assert run(target, [with_audit, second, shared]) == "failed file:part"
    with_org = resign_hub_wide(shared, estate, lambda body: body.insert(1, org))
    assert run(target, [first, second, with_org]) == "failed file:part"
    other_head = resign_hub_wide(shared, estate, _member("audit_head", {"seq": 1, "hash": "x"}))
    assert run(target, [first, second, other_head]) == "failed file:heads"
    assert empty(target)


def test_a_hub_wide_file_of_another_key_is_refused(backup: tuple[bytes, bytes, bytes], target: HubDatabase) -> None:
    assert run(target, list(backup), AGENT_HUB_HUB_KEY_ID="hub-other") == "failed signature"
    shared = lines(backup[2])
    forged = b"".join(line(item) for item in shared[:-1]) + line({**shared[-1], "signature": "A" * 86})
    assert run(target, [backup[0], backup[1], forged]) == "failed signature"


@pytest.mark.parametrize(
    "named",
    [
        None,
        {"rows": 1, "sha256": "a" * 64},
        {"sha256": 1, "rows": 1},
        {"sha256": "A" * 64, "rows": 1},
        {"sha256": "a" * 64, "rows": "1"},
        {"sha256": "a" * 64, "rows": True},
    ],
)
def test_a_reference_of_another_form_is_refused(backup: tuple[bytes, bytes, bytes], named: object) -> None:
    with pytest.raises(RestoreFailed, match="file:header"):
        restore_module._header({**lines(backup[0])[0], "hub_wide": named})


ORG_A, ORG_B = "01930028-0000-7000-8000-00000000000a", "01930028-0000-7000-8000-00000000000b"


@pytest.mark.parametrize(
    "orgs",
    [None, ORG_A, [], [ORG_A, ORG_A], [ORG_B, ORG_A], ["not-an-id"], [ORG_A.upper()], [1]],
)
def test_an_org_list_of_another_form_is_refused(backup: tuple[bytes, bytes, bytes], orgs: object) -> None:
    """The `orgs` of a hub-wide header: a non-empty, sorted list of distinct UUID texts (a hub without any org has no
    split backup, so an empty list is no backup either)."""
    header = lines(backup[2])[0]
    assert restore_module._header({**header, "orgs": [ORG_A, ORG_B]})[1] == restore_module.HUB_PART
    with pytest.raises(RestoreFailed, match="file:header"):
        restore_module._header({**header, "orgs": orgs})


def test_a_hub_wide_header_or_trailer_of_another_form_is_refused(
    backup: tuple[bytes, bytes, bytes], target: HubDatabase
) -> None:
    header = lines(backup[2])[0]
    assert restore_module._header(header) == (header, restore_module.HUB_PART)
    for changed in ({**header, "exported_at": 1}, {**header, "format": "agent-hub-export-v1"}, {**header, "x": 1}):
        with pytest.raises(RestoreFailed, match="file:header"):
            restore_module._header(changed)
    shared = lines(backup[2])
    other_format = b"".join(line(item) for item in shared[:-1]) + line({**shared[-1], "trailer": "agent-hub-export-v1"})
    assert run(target, [backup[0], backup[1], other_format]) == "failed file:trailer"


# --- the command -----------------------------------------------------------------------------------------------------


def use(monkeypatch: pytest.MonkeyPatch, environ: dict[str, str]) -> None:
    for name in list(os.environ):
        if name.startswith("AGENT_HUB_") and not name.startswith("AGENT_HUB_TEST_"):
            monkeypatch.delenv(name)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)


@pytest.fixture
def source_env(estate: Estate, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backup_cli, "CLOCK", [estate.hub.clock])
    use(monkeypatch, hub_environ(migrated_db))


def test_the_export_command_parses_the_split_form() -> None:
    parser = main_cli.build_parser()
    chosen = parser.parse_args(["export", "--split", "--out-dir", "d", "--org", "a", "--org", "b"])
    assert (chosen.split, chosen.out_dir, chosen.org, chosen.out) == (True, "d", ["a", "b"], None)
    assert parser.parse_args(["export", "--org", "x"]).org == ["x"]


@pytest.mark.usefixtures("source_env")
def test_the_command_writes_one_split_backup_and_restore_reads_it(
    estate: Estate,
    target: HubDatabase,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = tmp_path / "exports"
    assert main_cli.main(["export", "--split", "--out-dir", str(out)]) == 0
    files, written = split_backup(estate)
    assert capsys.readouterr().out.splitlines() == [f"exported {name} {count}" for name, count in written.items()]
    assert sorted(path.name for path in out.iterdir()) == sorted(files)
    assert {path.name: path.read_bytes() for path in out.iterdir()} == files
    assert stat_mode(out) == 0o700
    assert {stat_mode(path) for path in out.iterdir()} == {0o600}
    assert [path.name for path in tmp_path.iterdir()] == ["exports"]
    one = tmp_path / "one"
    assert main_cli.main(["export", "--split", "--out-dir", str(one), "--org", estate.org]) == 0
    assert sorted(path.name for path in one.iterdir()) == sorted([HUB_WIDE_NAME, org_file_name(UUID(estate.org))])
    capsys.readouterr()
    use(monkeypatch, {**hub_environ(target), OWNER_VARIABLE: target.owner_url})
    assert main_cli.main(["restore", *(item for path in out.iterdir() for item in ("--in", str(path)))]) == 0
    assert capsys.readouterr().out.startswith("restored ")
    assert audit_verifies(target)


def stat_mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


@pytest.mark.usefixtures("source_env")
def test_the_command_refuses_wrong_arguments_and_an_existing_directory(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    existing = tmp_path / "existing"
    existing.mkdir()  # empty: a rename would replace it
    calls = (
        ["export", "--split"],
        ["export", "--out-dir", str(tmp_path / "a"), "--org", estate.org],
        ["export", "--split", "--out-dir", str(tmp_path / "b"), "--out", str(tmp_path / "c")],
        ["export", "--split", "--out-dir", str(tmp_path / "d"), "--org", "not-an-id"],
        ["export", "--split", "--out-dir", str(tmp_path / "e"), "--org", str(new_id())],
        ["export", "--split", "--out-dir", str(existing)],
        ["export"],
        ["export", "--org", estate.org, "--org", estate.other_org],
        ["export", "--split", "--out-dir", str(tmp_path / "f"), "--org", estate.org, "--org", estate.org],
        ["export", "--org", estate.org, "--clean-leftovers"],
    )
    for argv in calls:
        assert main_cli.main(argv) == 1, argv
    assert capsys.readouterr().err.splitlines() == [
        "failed out_dir",
        "failed out_dir",
        "failed out_dir",
        "failed org",
        "failed org",
        "failed out_exists",
        "failed org",
        "failed org",
        "failed org",
        "failed out_dir",
    ]
    assert [path.name for path in tmp_path.iterdir()] == ["existing"]
    assert list(existing.iterdir()) == []


@pytest.mark.usefixtures("source_env")
def test_an_interrupted_backup_leaves_no_directory_that_looks_complete(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failure after the hub-wide file (here: the disk while the second org file is written) removes the partial
    directory; nothing of the name of the backup exists."""
    real = export_module._org_file
    seen: list[UUID] = []

    def failing(connection: Any, org: UUID, *rest: Any, **named: Any) -> int:
        seen.append(org)
        if len(seen) == 2:
            raise OSError("no space left on device")
        return real(connection, org, *rest, **named)

    monkeypatch.setattr(export_module, "_org_file", failing)
    out = tmp_path / "exports"
    assert main_cli.main(["export", "--split", "--out-dir", str(out)]) == 1
    assert capsys.readouterr().err == "failed write\n"
    assert list(tmp_path.iterdir()) == []


@pytest.mark.usefixtures("source_env")
def test_a_directory_created_during_the_backup_is_kept(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "exports"
    real_rename = os.rename

    def racing_rename(source: Path, destination: Path) -> None:
        if Path(destination) == out:  # not the rename of `.creating` to `.partial`
            Path(destination).mkdir()
            (Path(destination) / "other").write_bytes(b"other")
        real_rename(source, destination)

    monkeypatch.setattr(os, "rename", racing_rename)
    assert main_cli.main(["export", "--split", "--out-dir", str(out)]) == 1
    assert capsys.readouterr().err == "failed out_exists\n"
    assert [path.name for path in tmp_path.iterdir()] == ["exports"]
    assert [path.name for path in out.iterdir()] == ["other"]


@pytest.mark.usefixtures("source_env")
def test_a_leftover_of_a_killed_backup_is_refused_or_cleaned_on_request(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A killed run leaves its hidden partial directory; the next run into the same parent directory refuses it (it can
    be a whole uncompressed backup) unless `--clean-leftovers` removes it, also when the killed run had another
    `--out-dir` name (a nightly backup takes a new name each night). Only names of the form of `_write_dir` are taken;
    the partial file of the `--out` form, which holds no lock, is never refused or removed."""
    out = tmp_path / "exports"
    same = tmp_path / ".exports.0123456789abcdef.partial"
    yesterday = tmp_path / ".backup-2026-12-14.fedcba9876543210.partial"
    for leftover in (same, yesterday):
        leftover.mkdir()
        (leftover / HUB_WIDE_NAME).write_bytes(b"half")
    kept = [
        tmp_path / ".exports.0123456789abcdeX.partial",  # not the pattern
        tmp_path / ".other.0123456789abcde.partial",  # 15 hex digits
        tmp_path / "exports.0123456789abcdef.partial",  # not hidden
        tmp_path / ".other.0123456789abcdef.part",  # another suffix
    ]
    for path in kept:
        path.mkdir()
    file_partial = tmp_path / ".org.jsonl.fedcba9876543210.partial"  # the `--out` form: a file without a lock
    file_partial.write_bytes(b"a file, not a directory")
    assert main_cli.main(["export", "--split", "--out-dir", str(out)]) == 1
    assert capsys.readouterr().err == f"failed leftover {yesterday}\n"  # the first of the sorted names
    yesterday.rename(tmp_path / "moved")  # the leftover under the same name alone is refused as well
    assert main_cli.main(["export", "--split", "--out-dir", str(out)]) == 1
    assert capsys.readouterr().err == f"failed leftover {same}\n"
    (tmp_path / "moved").rename(yesterday)
    assert same.is_dir()
    assert not out.exists()
    assert main_cli.main(["export", "--split", "--out-dir", str(out), "--clean-leftovers"]) == 0
    capsys.readouterr()
    assert not same.exists()
    assert not yesterday.exists()
    assert all(path.is_dir() for path in kept)
    assert file_partial.is_file()
    assert sorted(path.name for path in out.iterdir()) == sorted(split_backup(estate)[0])


def waits_for_lock(database: HubDatabase, table: str) -> bool:
    """Some backend waits for a lock on `hub.<table>` (`pg_locks`)."""
    with database.admin() as admin:
        found = admin.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE NOT granted AND relation = %s::regclass)", (f"hub.{table}",)
        ).fetchone()
    return bool(found and found[0])


def wait_until(condition: Callable[[], bool], seconds: float = 60.0) -> None:
    """Until `condition` holds, read every 5 ms: a test that releases a lock once the export waits for it keeps that
    wait short (a 50 ms step added up to 50 ms to a hub statement, `tests/platform/hub/statement_budget.py`)."""
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "the condition did not hold in time"
        time.sleep(0.005)


STOP_AT_SNAPSHOT = """
import sys

from agent_hub.backup import export
from agent_hub.cli import main

real = export._snapshot
stopped = []


def _snapshot(connection):
    if not stopped:  # the first snapshot: the run holds the lock of its partial directory
        stopped.append(True)
        print("running", flush=True)
        sys.stdin.readline()
    return real(connection)


export._snapshot = _snapshot
sys.exit(main(sys.argv[1:]))
"""
"""`agent-hub` that stops where its snapshot takes its table locks (`agent_hub.backup.export._snapshot`), holding the
lock of its partial directory, until a line arrives on stdin: a running backup that waits in no statement. Holding a
table lock in the test instead made the export's `LOCK TABLE` wait as long as the test ran (337 ms on a runner, #1644),
a hub statement over the budget (`tests/platform/hub/statement_budget.py`)."""


def running_export(*argv: str) -> subprocess.Popen[bytes]:
    """`agent-hub export …` of `STOP_AT_SNAPSHOT` in a process of its own (the hub of `source_env`), returned once it
    stopped at its snapshot."""
    process = subprocess.Popen(
        [sys.executable, "-c", STOP_AT_SNAPSHOT, "export", *argv],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert process.stdout is not None
    assert process.stdout.readline() == b"running\n"
    return process


@pytest.mark.usefixtures("source_env")
def test_a_running_backup_is_neither_removed_nor_called_a_leftover(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Two processes for one `--out-dir`: run A stops where its snapshot locks its tables (`running_export`), holding
    the lock of its partial directory; run B refuses with `failed running <A's directory>`, with and without
    `--clean-leftovers` and also under another `--out-dir` name in the same parent directory (one call per parent
    directory), removes nothing and leaves nothing; A then completes its backup."""
    out = tmp_path / "exports"
    first = running_export("--split", "--out-dir", str(out))
    try:
        running = leftovers(out)[0]
        assert main_cli.main(["export", "--split", "--out-dir", str(out)]) == 1
        assert main_cli.main(["export", "--split", "--out-dir", str(out), "--clean-leftovers"]) == 1
        other = str(tmp_path / "other")
        assert main_cli.main(["export", "--split", "--out-dir", other, "--clean-leftovers"]) == 1
        assert capsys.readouterr().err.splitlines() == [f"failed running {running}"] * 3
        assert leftovers(out) == [running]
        assert [path.name for path in tmp_path.iterdir()] == [running.name]
    finally:
        stdout, stderr = first.communicate(b"\n", timeout=120)
    # every slow statement of the export process fails the test with its line (priority 1, no line is left out)
    statement_budget.fail_on_slow_statements(stderr)
    assert (first.returncode, stderr) == (0, b"")
    assert len(stdout.splitlines()) == len(split_backup(estate)[0])
    assert [path.name for path in tmp_path.iterdir()] == ["exports"]


@pytest.mark.usefixtures("source_env")
def test_a_run_refused_for_a_running_backup_removes_no_leftover(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A dead leftover sorted before the directory of a running backup stays when a run with `--clean-leftovers`
    refuses with `failed running <path>`: every directory is checked before any is removed."""
    out = tmp_path / "exports"
    dead = tmp_path / ".backup-2026-12-14.0123456789abcdef.partial"  # sorted before `.exports.<hex>.partial`
    first = running_export("--split", "--out-dir", str(out))
    try:
        (running,) = leftovers(out)
        dead.mkdir()  # after the running backup looked for leftovers
        (dead / HUB_WIDE_NAME).write_bytes(b"half")
        assert main_cli.main(["export", "--split", "--out-dir", str(out), "--clean-leftovers"]) == 1
        assert capsys.readouterr().err == f"failed running {running}\n"
        assert leftovers(out) == [dead, running]
        assert (dead / HUB_WIDE_NAME).read_bytes() == b"half"
    finally:
        _stdout, stderr = first.communicate(b"\n", timeout=120)
    statement_budget.fail_on_slow_statements(stderr)
    assert (first.returncode, stderr) == (0, b"")
    assert sorted(path.name for path in tmp_path.iterdir()) == sorted([dead.name, "exports"])


STOP_BEFORE_LOCK = """
import fcntl
import sys

from agent_hub.cli import main

real = fcntl.flock
stopped = []


def flock(descriptor, operation):
    if not stopped and operation == fcntl.LOCK_EX:  # the first lock: the run's own directory
        stopped.append(True)
        print("stopped", flush=True)
        sys.stdin.readline()
    return real(descriptor, operation)


fcntl.flock = flock
sys.exit(main(sys.argv[1:]))
"""
"""`agent-hub` that stops right before it takes the lock of its own directory, until a line arrives on stdin."""


def aged(path: Path) -> None:
    """Make the directory `path` older than `CREATING_STALE_SECONDS`."""
    old = time.time() - backup_cli.CREATING_STALE_SECONDS - 60
    os.utime(path, (old, old))


@pytest.mark.usefixtures("source_env")
def test_a_starting_run_is_neither_called_a_leftover_nor_removed(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The probe of the gap: run B stops in a process of its own after it created its directory and before it locks
    it. Run A, without and with `--clean-leftovers`, neither refuses nor removes B's directory and completes. Only
    once B's directory is older than `CREATING_STALE_SECONDS` is it a leftover (refused, removed with the flag); B,
    resumed, then finds it gone and ends with `failed partial_gone` without having written anything."""
    out = tmp_path / "exports"
    starting = subprocess.Popen(
        [sys.executable, "-c", STOP_BEFORE_LOCK, "export", "--split", "--out-dir", str(out)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert starting.stdout is not None
    try:
        assert starting.stdout.readline() == b"stopped\n"
        (waiting,) = leftovers(out)
        for flag in ([], ["--clean-leftovers"]):
            assert main_cli.main(["export", "--split", "--out-dir", str(out), *flag]) == 0
            assert sorted(path.name for path in out.iterdir()) == sorted(split_backup(estate)[0])
            shutil.rmtree(out)
            assert leftovers(out) == [waiting]
        assert capsys.readouterr().err == ""
        assert waiting.name.endswith(".creating")
        aged(waiting)
        assert main_cli.main(["export", "--split", "--out-dir", str(out)]) == 1
        assert capsys.readouterr().err == f"failed leftover {waiting}\n"
        assert main_cli.main(["export", "--split", "--out-dir", str(out), "--clean-leftovers"]) == 0
        assert not waiting.exists()
    finally:
        _stdout, stderr = starting.communicate(b"\n", timeout=120)
    assert (starting.returncode, stderr) == (1, b"failed partial_gone\n")
    assert [path.name for path in tmp_path.iterdir()] == ["exports"]


@pytest.mark.usefixtures("source_env")
def test_a_creating_directory_whose_lock_is_held_is_passed_over(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A `.creating` directory whose run holds its lock (between its lock and its rename) is passed over, even when it
    is old, and never removed."""
    held = tmp_path / ".exports.0123456789abcdef.creating"
    held.mkdir()
    aged(held)
    descriptor = os.open(held, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        assert main_cli.main(["export", "--split", "--out-dir", str(tmp_path / "exports"), "--clean-leftovers"]) == 0
    finally:
        os.close(descriptor)
    assert capsys.readouterr().err == ""
    assert sorted(path.name for path in tmp_path.iterdir()) == sorted([held.name, "exports"])


@pytest.mark.usefixtures("source_env")
def test_a_directory_removed_before_its_run_opens_it_is_partial_gone(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    real_mkdir = os.mkdir

    def removed_at_once(path: Path, mode: int = 0o777) -> None:
        real_mkdir(path, mode)
        if str(path).endswith(".creating"):
            os.rmdir(path)

    monkeypatch.setattr(os, "mkdir", removed_at_once)
    assert main_cli.main(["export", "--split", "--out-dir", str(tmp_path / "exports")]) == 1
    assert capsys.readouterr().err == "failed partial_gone\n"
    assert list(tmp_path.iterdir()) == []


@pytest.mark.usefixtures("source_env")
@pytest.mark.parametrize("split", [True, False])
def test_a_rewrite_committed_while_the_export_waits_in_its_lock_leaves_every_row(
    estate: Estate, migrated_db: HubDatabase, tmp_path: Path, capsys: pytest.CaptureFixture[str], split: bool
) -> None:
    """A session holds an uncommitted rewrite of `work_log`; the export waits in its `LOCK`; the session commits. The
    export's snapshot begins only after its locks (`SET` and `LOCK` take none), so it sees the rewritten rows: every
    row of the org is in the file. A snapshot taken before the `LOCK` would see the table empty."""
    stored = estate.rows("SELECT count(*) FROM hub.work_log WHERE org_id = %s", estate.org)[0][0]
    assert stored > 0
    session = migrated_db.admin(autocommit=False)
    session.execute("ALTER TABLE hub.work_log ALTER COLUMN seconds TYPE integer USING seconds + 0")
    committed: list[bool] = []

    def commit_while_the_export_waits() -> None:
        wait_until(lambda: waits_for_lock(migrated_db, "work_log"))
        session.commit()
        committed.append(True)

    thread = threading.Thread(target=commit_while_the_export_waits)
    thread.start()
    try:
        if split:
            argv = ["export", "--split", "--out-dir", str(tmp_path / "exports")]
        else:
            argv = ["export", "--org", estate.org, "--out", str(tmp_path / "org.jsonl")]
        assert main_cli.main(argv) == 0
    finally:
        thread.join(timeout=120)
        session.rollback()
        session.close()
    assert committed == [True]
    capsys.readouterr()
    written = tmp_path / "exports" / org_file_name(UUID(estate.org)) if split else tmp_path / "org.jsonl"
    assert len(rows_of(written.read_bytes(), "work_log")) == stored


@pytest.mark.usefixtures("source_env")
def test_the_self_contained_file_is_on_the_disk_before_its_name_appears(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`fsync` of the complete partial file, then the link to its name, then `fsync` of the directory."""
    root = os.path.realpath(tmp_path)
    events: list[tuple[str, ...]] = []
    real_fsync, real_link = os.fsync, os.link

    def fsync(descriptor: int) -> None:
        path = os.readlink(f"/proc/self/fd/{descriptor}")
        if path.startswith(root):
            events.append(("fsync", path))
        real_fsync(descriptor)

    def link(source: Path, destination: Path) -> None:
        events.append(("link", os.path.realpath(source), os.path.realpath(destination)))
        real_link(source, destination)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "link", link)
    target = tmp_path / "org.jsonl"
    assert main_cli.main(["export", "--org", estate.org, "--out", str(target)]) == 0
    assert capsys.readouterr().out.startswith("exported ")
    partial = next(event[1] for event in events if event[0] == "link")
    assert events == [("fsync", partial), ("link", partial, os.path.realpath(target)), ("fsync", root)]
    assert [path.name for path in tmp_path.iterdir()] == ["org.jsonl"]


@pytest.mark.usefixtures("source_env")
def test_a_partial_directory_another_process_removed_is_no_existing_directory(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another process removes the complete partial directory just before its rename: `failed partial_gone`, not
    `failed out_exists`, and nothing of the backup's name exists."""
    real_rename = os.rename

    out = tmp_path / "exports"

    def removed_first(source: Path, destination: Path) -> None:
        if Path(destination) == out:  # the complete partial directory, not `.creating`
            subprocess.run(["rm", "-r", str(source)], check=True)
        real_rename(source, destination)

    monkeypatch.setattr(os, "rename", removed_first)
    assert main_cli.main(["export", "--split", "--out-dir", str(out)]) == 1
    assert capsys.readouterr().err == "failed partial_gone\n"
    assert list(tmp_path.iterdir()) == []


@pytest.mark.usefixtures("source_env")
def test_another_rename_error_is_a_failed_write(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "exports"
    real_rename = os.rename

    def cross_device(source: Path, destination: Path) -> None:
        if Path(destination) == out:
            raise OSError(errno.EXDEV, "cross-device link")
        real_rename(source, destination)

    monkeypatch.setattr(os, "rename", cross_device)
    assert main_cli.main(["export", "--split", "--out-dir", str(out)]) == 1
    assert capsys.readouterr().err == "failed write\n"
    assert list(tmp_path.iterdir()) == []


@pytest.mark.usefixtures("source_env")
def test_a_symbolic_link_named_like_a_leftover_is_neither_followed_nor_removed(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "keep").write_bytes(b"keep")
    link = tmp_path / ".exports.0123456789abcdef.partial"
    link.symlink_to(elsewhere, target_is_directory=True)
    out = tmp_path / "exports"
    assert leftovers(out) == []
    assert main_cli.main(["export", "--split", "--out-dir", str(out), "--clean-leftovers"]) == 0
    assert capsys.readouterr().err == ""
    assert link.is_symlink()
    assert (elsewhere / "keep").read_bytes() == b"keep"
    assert sorted(path.name for path in tmp_path.iterdir()) == sorted([link.name, "elsewhere", "exports"])


@pytest.mark.usefixtures("source_env")
def test_a_leftover_that_is_gone_before_its_lock_is_skipped(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A partial directory listed but removed before this run locks it (its run ended meanwhile) is no refusal."""
    out = tmp_path / "exports"
    real = backup_cli.leftovers
    gone = tmp_path / ".exports.0123456789abcdef.partial"
    monkeypatch.setattr(backup_cli, "leftovers", lambda target: [gone, *real(target)])
    assert main_cli.main(["export", "--split", "--out-dir", str(out)]) == 0
    assert capsys.readouterr().err == ""
    assert [path.name for path in tmp_path.iterdir()] == ["exports"]


@pytest.mark.usefixtures("source_env")
@pytest.mark.parametrize("suffix", [".creating", ".partial"])
def test_a_leftover_removed_between_its_open_and_its_lock_is_skipped(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, suffix: str
) -> None:
    """Another run removes a leftover after this run opened it and before this run got its lock: no refusal, and the
    descriptor is closed."""
    gone = tmp_path / f".exports.0123456789abcdef{suffix}"
    gone.mkdir()
    aged(gone)
    real_lock, real_close = backup_cli._lock_dir, os.close
    opened: list[int] = []
    closed: list[int] = []

    def removed_meanwhile(path: Path) -> int | None:
        descriptor = real_lock(path)
        if path == gone and descriptor is not None:
            os.rmdir(path)
            opened.append(descriptor)
        return descriptor

    def close(descriptor: int) -> None:
        closed.append(descriptor)
        real_close(descriptor)

    monkeypatch.setattr(backup_cli, "_lock_dir", removed_meanwhile)
    monkeypatch.setattr(os, "close", close)
    out = tmp_path / "exports"
    assert main_cli.main(["export", "--split", "--out-dir", str(out), "--clean-leftovers"]) == 0
    assert capsys.readouterr().err == ""
    assert [path.name for path in tmp_path.iterdir()] == ["exports"]
    assert len(opened) == 1
    assert opened[0] in closed


@pytest.mark.usefixtures("source_env")
@pytest.mark.parametrize("suffix", [".creating", ".partial"])
def test_a_directory_named_like_a_leftover_is_refused(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str], suffix: str
) -> None:
    """A backup under a leftover's name would be removed by the next run with `--clean-leftovers`: refused, nothing is
    created."""
    out = tmp_path / f".night.0123456789abcdef{suffix}"
    assert main_cli.main(["export", "--split", "--out-dir", str(out)]) == 1
    assert capsys.readouterr().err == "failed out_dir\n"
    assert list(tmp_path.iterdir()) == []


@pytest.mark.usefixtures("source_env")
def test_every_file_and_the_directory_are_on_the_disk_before_the_name_appears(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`fsync` of each complete file, then of the partial directory, then the rename, then `fsync` of the directory
    that holds the new name: a crash of the host never leaves `<dir>` with files that are not on the disk."""
    root = os.path.realpath(tmp_path)
    events: list[tuple[str, ...]] = []
    real_fsync, real_rename = os.fsync, os.rename

    def fsync(descriptor: int) -> None:
        path = os.readlink(f"/proc/self/fd/{descriptor}")
        if path.startswith(root):
            events.append(("fsync", path))
        real_fsync(descriptor)

    def rename(source: Path, destination: Path) -> None:
        events.append(("rename", os.path.realpath(source), os.path.realpath(destination)))
        real_rename(source, destination)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "rename", rename)
    out = tmp_path / "exports"
    assert main_cli.main(["export", "--split", "--out-dir", str(out)]) == 0
    names = [item.split()[1] for item in capsys.readouterr().out.splitlines()]
    assert len(names) == len(split_backup(estate)[0])
    creating = next(event[1] for event in events if event[0] == "rename")
    partial = creating.removesuffix(".creating") + ".partial"
    assert creating.endswith(".creating")
    assert events == [
        ("rename", creating, partial),  # the lock is taken before (`test_a_starting_run_...`)
        *(("fsync", f"{partial}/{name}") for name in names),
        ("fsync", partial),
        ("rename", partial, os.path.realpath(out)),
        ("fsync", root),
    ]


@pytest.mark.usefixtures("source_env")
@pytest.mark.parametrize("split", [True, False])
def test_a_failed_fsync_of_the_new_name_leaves_nothing(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, split: bool
) -> None:
    """The rename (or link) to the new name succeeded and the `fsync` of the directory that holds it fails: `failed
    write`, exit code 1, and nothing is left: the file is unlinked, the directory renamed back to its partial name and
    removed, as on every other failure."""
    target = tmp_path / ("exports" if split else "org.jsonl")
    named: list[bool] = []

    def failing(path: Path) -> None:
        named.append(target.exists())
        raise OSError(errno.EIO, "input/output error")

    monkeypatch.setattr(backup_cli, "_sync_dir", failing)
    if split:
        argv = ["export", "--split", "--out-dir", str(target)]
    else:
        argv = ["export", "--org", estate.org, "--out", str(target)]
    assert main_cli.main(argv) == 1
    assert capsys.readouterr().err == "failed write\n"
    assert named == [True]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.usefixtures("source_env")
def test_a_refused_removal_after_a_failed_fsync_of_the_new_name_leaves_no_part_of_a_backup_under_it(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The `fsync` of the new name fails and the disk refuses every removal of a file after the first: `<dir>` was
    renamed back to its partial name before the removal, so no `<dir>` stays, only one `.partial` directory with a
    free lock, which the next run reports as a leftover."""
    target = tmp_path / "exports"
    root = os.path.realpath(tmp_path)
    removed: list[str] = []
    real_unlink, real_sync = os.unlink, backup_cli._sync_dir

    def failing(path: Path) -> None:
        raise OSError(errno.EIO, "input/output error")

    def unlink(path: str, *, dir_fd: int | None = None) -> None:
        full = os.path.join(os.readlink(f"/proc/self/fd/{dir_fd}"), path) if dir_fd is not None else os.fspath(path)
        if full.startswith(root + os.sep) and full.endswith(".jsonl"):
            removed.append(full)
            if len(removed) > 1:
                raise OSError(errno.EROFS, "read-only file system")
        real_unlink(path, dir_fd=dir_fd)

    monkeypatch.setattr(backup_cli, "_sync_dir", failing)
    monkeypatch.setattr(os, "unlink", unlink)
    assert main_cli.main(["export", "--split", "--out-dir", str(target)]) == 1
    assert capsys.readouterr().err == "failed write\n"
    left = leftovers(target)
    assert [path.suffix for path in left] == [".partial"]
    assert [path.name for path in tmp_path.iterdir()] == [left[0].name]
    monkeypatch.setattr(os, "unlink", real_unlink)
    monkeypatch.setattr(backup_cli, "_sync_dir", real_sync)
    assert len(removed) == len(split_backup(estate)[0]) > 1
    assert main_cli.main(["export", "--split", "--out-dir", str(tmp_path / "next")]) == 1
    assert capsys.readouterr().err == f"failed leftover {left[0]}\n"


@pytest.mark.usefixtures("source_env")
def test_a_refused_rename_back_after_a_failed_fsync_of_the_new_name_leaves_the_complete_backup(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The `fsync` of the new name fails and the disk refuses the rename back to the partial name: the complete
    `<dir>` stays with every file, the run ends with the error of the `fsync` (`failed write`, exit code 1)."""
    target = tmp_path / "exports"
    errors: list[int | None] = []
    real_rename, real_write_dir = os.rename, backup_cli._write_dir

    def failing(path: Path) -> None:
        raise OSError(errno.EIO, "input/output error")

    def rename(source: Path, destination: Path) -> None:
        if Path(source) == target:
            raise OSError(errno.EROFS, "read-only file system")
        real_rename(source, destination)

    def write_dir(*args: Any, **kwargs: Any) -> dict[str, int]:
        try:
            return real_write_dir(*args, **kwargs)
        except OSError as error:
            errors.append(error.errno)
            raise

    monkeypatch.setattr(backup_cli, "_sync_dir", failing)
    monkeypatch.setattr(os, "rename", rename)
    monkeypatch.setattr(backup_cli, "_write_dir", write_dir)
    assert main_cli.main(["export", "--split", "--out-dir", str(target)]) == 1
    assert capsys.readouterr().err == "failed write\n"
    assert errors == [errno.EIO]
    assert [path.name for path in tmp_path.iterdir()] == ["exports"]
    assert sorted(path.name for path in target.iterdir()) == sorted(split_backup(estate)[0])


@pytest.mark.usefixtures("source_env")
def test_a_missing_parent_directory_is_a_failed_write(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """`--out-dir` (and `--out`) below a directory that does not exist: `failed write`, nothing is created."""
    missing = tmp_path / "missing" / "x"
    assert leftovers(missing) == []
    assert main_cli.main(["export", "--split", "--out-dir", str(missing)]) == 1
    assert main_cli.main(["export", "--org", str(new_id()), "--out", str(missing)]) == 1
    assert capsys.readouterr().err.splitlines() == ["failed write", "failed write"]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.usefixtures("source_env")
def test_a_rule_table_the_schema_lacks_is_refused_before_any_read(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The `LOCK` of `_snapshot` names a table of the rules the schema lacks: `failed value_unwritable` for both
    forms, nothing left behind."""
    monkeypatch.setattr(export_module, "RULES", (*RULES, TableRule("not_in_the_schema", ALL_ROWS)))
    assert main_cli.main(["export", "--split", "--out-dir", str(tmp_path / "exports")]) == 1
    assert main_cli.main(["export", "--org", estate.org, "--out", str(tmp_path / "org.jsonl")]) == 1
    assert capsys.readouterr().err.splitlines() == ["failed value_unwritable", "failed value_unwritable"]
    assert list(tmp_path.iterdir()) == []


def hold_exclusively(database: HubDatabase, table: str, seconds: float) -> tuple[psycopg.Connection[Any], Any]:
    """A session that holds `hub.<table>` in `ACCESS EXCLUSIVE` mode and lets it go after `seconds` at the latest."""
    holder = database.admin(autocommit=False)
    holder.execute(f"LOCK TABLE hub.{table} IN ACCESS EXCLUSIVE MODE")
    timer = threading.Timer(seconds, holder.rollback)
    timer.start()
    return holder, timer


@pytest.mark.usefixtures("source_env")
def test_a_busy_table_ends_the_export_after_its_lock_timeout(
    estate: Estate,
    migrated_db: HubDatabase,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The export waits for a table another session holds exclusively at most `LOCK_TIMEOUT_MS` (here 50 ms, within the
    statement budget that its LOCK TABLE counts against; the holder lets go after 30 s, so an export without
    the timeout would complete instead): `failed lock` for both forms,
    nothing left behind. The export's transaction sets it, 60 s by default, and only the transaction: the connection
    has its former timeout afterwards."""
    assert vars(export_module)["LOCK_TIMEOUT_MS"] == migrate_module.LOCK_TIMEOUT_MS == 60_000  # the migration's
    seen: list[str] = []
    real = export_module.select

    def timeout(connection: Any) -> str:
        return str(cast(tuple[str], connection.execute("SHOW lock_timeout").fetchone())[0])

    def timeout_seen(connection: Any, *args: Any, **named: Any) -> Any:
        seen.append(timeout(connection))
        return real(connection, *args, **named)

    monkeypatch.setattr(export_module, "select", timeout_seen)
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection:
        before = timeout(connection)
        signer, now = estate.hub.config.signer(), estate.hub.clock()
        export_module.write_export(connection, UUID(estate.org), signer, io.BytesIO(), now)
        assert (seen, timeout(connection)) == (["1min"], before)
    assert before != "1min"
    monkeypatch.setattr(export_module, "LOCK_TIMEOUT_MS", 50)
    holder, timer = hold_exclusively(migrated_db, "work_log", 30)
    try:
        started = time.monotonic()
        assert main_cli.main(["export", "--split", "--out-dir", str(tmp_path / "exports")]) == 1
        assert main_cli.main(["export", "--org", estate.org, "--out", str(tmp_path / "org.jsonl")]) == 1
        assert time.monotonic() - started < 20
    finally:
        timer.cancel()
        holder.rollback()
        holder.close()
    assert capsys.readouterr().err.splitlines() == ["failed lock", "failed lock"]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.usefixtures("source_env")
@pytest.mark.parametrize("split", [True, False])
def test_a_deadlock_with_a_migration_ends_the_export_with_failed_lock(
    estate: Estate,
    migrated_db: HubDatabase,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    split: bool,
) -> None:
    """A migration holds the last table of the rules, the export waits for it holding the earlier ones, and the
    migration then asks for the first: the deadlock detector ends the export after `deadlock_timeout` (the migration's
    is set higher, so the export's check runs first) with `failed lock`, nothing left behind, and the migration goes
    on. The export's `deadlock_timeout` is 50 ms (a setting of the test's database, which only a superuser may set), so
    its waiting LOCK TABLE ends within the statement budget instead of the server's default of 1 s."""
    first, last = RULES[0].table, RULES[-1].table
    with migrated_db.admin() as admin:
        admin.execute(
            sql.SQL("ALTER DATABASE {} SET deadlock_timeout = '50ms'").format(sql.Identifier(migrated_db.name))
        )
    migration = migrated_db.admin(autocommit=False)
    migration.execute("SET LOCAL deadlock_timeout = '30s'")
    migration.execute(f"LOCK TABLE hub.{last} IN ACCESS EXCLUSIVE MODE")
    took: list[bool] = []

    def migrate() -> None:
        wait_until(lambda: waits_for_lock(migrated_db, last))
        migration.execute(f"LOCK TABLE hub.{first} IN ACCESS EXCLUSIVE MODE")
        took.append(True)

    thread = threading.Thread(target=migrate)
    thread.start()
    try:
        if split:
            argv = ["export", "--split", "--out-dir", str(tmp_path / "exports")]
        else:
            argv = ["export", "--org", estate.org, "--out", str(tmp_path / "org.jsonl")]
        assert main_cli.main(argv) == 1
    finally:
        thread.join(timeout=60)
        migration.rollback()
        migration.close()
    assert took == [True]
    assert capsys.readouterr().err == "failed lock\n"
    assert list(tmp_path.iterdir()) == []


def test_a_hub_without_any_org_has_no_split_backup(
    migrated_db: HubDatabase, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hub-wide file alone is no whole backup (the platform devices, invitations and nonces go only into org files,
    and restore refuses a hub-wide file no org file names): a hub without any org is `failed org` before any file is
    opened, and nothing is left behind."""
    use(monkeypatch, hub_environ(migrated_db))
    with migrated_db.admin() as admin:
        assert admin.execute("SELECT count(*) FROM hub.org").fetchone() == (0,)
    assert main_cli.main(["export", "--split", "--out-dir", str(tmp_path / "exports")]) == 1
    assert capsys.readouterr().err == "failed org\n"
    assert list(tmp_path.iterdir()) == []
    opened: list[str] = []

    def open_file(name: str) -> io.BytesIO:
        opened.append(name)
        return io.BytesIO()

    config = load_config(hub_environ(migrated_db))
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection, pytest.raises(OrgsMissing):
        write_split(connection, [], config.signer(), open_file, datetime.now(UTC))
    assert opened == []


def _terminate_on_select(monkeypatch: pytest.MonkeyPatch, database: HubDatabase) -> None:
    """The export's own database connection is ended (`pg_terminate_backend`) while it selects an org's rows."""
    real = export_module.select

    def terminated(connection: Any, *args: Any, **named: Any) -> Any:
        with database.admin() as admin:
            admin.execute("SELECT pg_terminate_backend(%s)", (connection.info.backend_pid,))
        return real(connection, *args, **named)

    monkeypatch.setattr(export_module, "select", terminated)


@pytest.mark.usefixtures("source_env")
def test_a_lost_database_connection_is_refused_without_a_traceback(
    estate: Estate,
    migrated_db: HubDatabase,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _terminate_on_select(monkeypatch, migrated_db)
    assert main_cli.main(["export", "--split", "--out-dir", str(tmp_path / "exports")]) == 1
    assert main_cli.main(["export", "--org", estate.org, "--out", str(tmp_path / "org.jsonl")]) == 1
    captured = capsys.readouterr()
    assert captured.err.splitlines() == ["failed database", "failed database"]
    assert "Traceback" not in captured.out + captured.err
    assert list(tmp_path.iterdir()) == []
