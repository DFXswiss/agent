"""`agent-hub export --org <id>`: the JSON Lines file `agent-hub-export-v1` of one org (02-data-model.md section 3).

The file is written in the writer's form of `agent_core.record.export`: one compact JSON object per line (`,` and `:`
without spaces, ASCII only, members in a fixed order), every line ending in `\\n`:

1. the header `{"format","org_id","exported_at","hub_key_id","schema","log_head","platform_head","audit_head"}` -
   `schema` lists the checksums of the applied migrations in version order, the heads are `{"seq","hash"}` (the
   org's membership log; the platform log and the audit chain, null while empty) and name the state of the hub-wide
   chains the file carries ("platform-log reference");
2. one line `{"table","row"}` per row, tables in the order of `agent_hub.backup.tables.RULES`, rows by primary key,
   `row` members in column order, values in the forms of `agent_hub.backup.tables`;
3. the trailer `{"trailer","rows","sha256","signature"}`: `trailer` is the format name, `sha256` the lower-case hex
   SHA-256 of every byte before the trailer, `signature` the hub key's Ed25519 signature (b64u) of
   `agent-hub-export-v1\\n<hub key id>\\n<org id>\\n<rows>\\n<sha256>`. `agent-hub restore` refuses a file whose
   bytes or signature do not verify, so no line can be changed, added or removed unnoticed (decision DR-01 2).

Split form (one backup of every org, `write_split`): the tables every export selects completely
(`agent_hub.backup.tables.HUB_WIDE`, the audit chain above all) are written once, into the hub-wide file
`hub-wide.jsonl` of format `agent-hub-export-hub-wide-v1`: the header
`{"format","exported_at","hub_key_id","schema","platform_head","audit_head","orgs"}` (`orgs`: the sorted IDs of the
orgs the backup holds, so the restore refuses a set without one of them), the rows of those tables in the same
line form, and the trailer `{"trailer","rows","sha256","signature"}` (`trailer` its format name, the signature over
`agent-hub-export-hub-wide-v1\\n<hub key id>\\n<rows>\\n<sha256>`). Each org file `org-<id>.jsonl` of the
split form holds every line of its self-contained form but the rows of those tables, and its header ends with the
member `hub_wide` `{"sha256","rows"}`: the digest and row count of the trailer of its hub-wide file, covered by its own
digest and signature. All files of one split backup are written in ONE snapshot transaction, so their schema and heads
agree by construction while the hub keeps writing; the restore refuses an org file of the split form without exactly
its hub-wide file (`agent_hub.backup.restore`), and a hub-wide file no org file names, so a hub without any org has no
split backup (`OrgsMissing`). `write_export` writes the self-contained form.

The rows are read in one `REPEATABLE READ, READ ONLY` transaction of the writer role: the file (or every file of a
split backup) is one consistent snapshot while the hub keeps running. Before its first read the transaction takes an
`ACCESS SHARE` lock on every exported table (`_snapshot`), so a table rewrite cannot empty a table the snapshot has not
read yet. Those locks let every insert, update and delete of the hub pass; a statement that needs an `ACCESS EXCLUSIVE`
lock (a migration's `ALTER TABLE`, `TRUNCATE`, `DROP`) waits for the end of the export - `agent-hub migrate` for at
most its lock timeout of 60 s, then it fails with `failed lock` - and the hub's queries on that table queue behind the
waiting statement meanwhile, so no release runs while an export runs. In the other direction the export waits for a
statement that holds such a lock already at most `LOCK_TIMEOUT_MS` per table lock; a lock the export does not get in
that time (`LockNotAvailable`), or a deadlock with a statement that holds a later table and then waits for an earlier
one the export holds (`DeadlockDetected`, after the database's `deadlock_timeout`; the database ends either side), ends
the export with nothing written (the CLI's `failed lock`). The snapshot holds back the vacuum of rows
deleted or updated after it began, for as long as it runs. The hub stores only ciphertext and the metadata of
04-crypto.md section 7 (02-data-model.md section 1.1), and the export copies stored values unchanged, so the file holds
no plaintext.

Memory (HOT-27): the export streams. Each table is read with two server-side cursors over the same ordered query in the
snapshot: one returns only the stored size of each row, the other the rows, fetched in blocks of at most `FETCH_ROWS`
rows and about `FETCH_BYTES` stored bytes (`agent_hub.db.blocks`; a larger row is fetched alone). Each line is written
and hashed as soon as it is formed, and the ID sets that select the rows hold only the org's workgroups and principals
(the task, session and operation rows are selected by subqueries). So the memory of an export depends neither on the
size of the org nor on the number of large rows, only on `FETCH_BYTES` and the largest single row. The bytes of the
file do not depend on the blocks.

Bytes outside the database (ADR-5846): a row of `STORED` whose `place` is `store` keeps its bytes in the hub's store
(`agent_hub.storage.blobs`), not in its column. The export stays self-contained: it reads those bytes from the store,
checks them against the row's SHA-256 and size, and writes the row as one whose bytes lie in its column (`place`
`column`), one row at a time. So a file holds every byte its rows name, whatever the store directory holds later, and
`agent-hub restore` needs no store: the restored rows keep their bytes in the column and are read from there. Bytes
that are missing or differ end the export (`blobs.StoreError`, the CLI's `failed store`), as do such rows in a process
without a store; the snapshot keeps the rows, and the sweep keeps a file for a day after its row went, so an export
that runs shorter than that finds every file of its snapshot.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType
from typing import Any, BinaryIO
from uuid import UUID

import psycopg

from agent_core.signing import HubSigner
from agent_hub.backup.tables import (
    FORMAT,
    HUB_WIDE,
    RULE_BY_TABLE,
    RULES,
    Table,
    ValueUnwritable,
    encode_row,
    export_tables,
    format_timestamp,
)
from agent_hub.db.blocks import blocks, size_sql
from agent_hub.db.migrate import LOCK_TIMEOUT_MS
from agent_hub.storage import blobs

Connection = psycopg.Connection[Any]
FETCH_ROWS = 500
"""At most this many rows per block (rows of a few hundred bytes)."""
FETCH_BYTES = 16 * 1024 * 1024
"""At most about this many stored bytes per block (module docstring)."""
SIZE_ROWS = 10_000
"""Row sizes read per fetch of the size cursor (one number each)."""
STORED = MappingProxyType({"context_chunk": blobs.CONTEXT.name, "context_chunk_removed": blobs.CONTEXT.name})
"""The tables whose rows may keep their bytes in the hub's store, with the store's kind (module docstring): each has
the columns `object_id`, `chunk_index`, `ct`, `sha256`, `size` and `place`."""
HEADER_ORDER = (
    "format",
    "org_id",
    "exported_at",
    "hub_key_id",
    "schema",
    "log_head",
    "platform_head",
    "audit_head",
)
TRAILER_ORDER = ("trailer", "rows", "sha256", "signature")
HUB_WIDE_FORMAT = "agent-hub-export-hub-wide-v1"
"""The format of the hub-wide file of a split backup (module docstring)."""
HUB_WIDE_NAME = "hub-wide.jsonl"
"""The name of the hub-wide file of a split backup (`write_split`)."""
HUB_WIDE_HEADER_ORDER = ("format", "exported_at", "hub_key_id", "schema", "platform_head", "audit_head", "orgs")
SPLIT_HEADER_ORDER = (*HEADER_ORDER, "hub_wide")
"""The header of an org file of the split form: the self-contained header and the reference to its hub-wide file."""
HUB_WIDE_REF_ORDER = ("sha256", "rows")
NIL = UUID(int=0)
# LOCK_TIMEOUT_MS (imported from `agent_hub.db.migrate`, a migration's lock timeout; `agent_hub.backup.restore` keeps
# its own of the same 60 s): how long the export waits for each table lock of `_snapshot` before it gives up
# (`LockNotAvailable`). A nightly run so waits out a short maintenance statement that holds an `ACCESS EXCLUSIVE` lock
# as long as a migration waits for its own locks, while a forgotten session or a long `VACUUM FULL` of `storage-reclaim`
# ends the backup with a refusal instead of an endless wait. The database counts it per lock, so each busy table counts.


class OrgUnknown(LookupError):
    """No org with this ID exists."""


class OrgsMissing(OrgUnknown):
    """A split backup of a hub without any org (`write_split`): refused, because the rows the rules select by a platform
    scope or kind (the platform devices with their principals, the platform invitations, the hub's request nonces,
    `row_history` of kind `hub`) are written only into org files, so a hub-wide file alone is no whole backup."""


@dataclass(frozen=True)
class HubWideRef:
    """What an org file of the split form names of its hub-wide file: the digest and row count of its trailer."""

    sha256: str
    rows: int

    def member(self) -> dict[str, object]:
        """The header member `hub_wide` of the org file."""
        return {"sha256": self.sha256, "rows": self.rows}


def line(value: dict[str, Any]) -> bytes:
    """One line in the writer's form."""
    return json.dumps(value, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii") + b"\n"


def signed_text(hub_key_id: str, org_id: str, rows: int, digest: str) -> bytes:
    """The text the trailer signature covers."""
    return "\n".join([FORMAT, hub_key_id, org_id, str(rows), digest]).encode("ascii")


def hub_wide_signed_text(hub_key_id: str, rows: int, digest: str) -> bytes:
    """The text the trailer signature of a hub-wide file covers."""
    return "\n".join([HUB_WIDE_FORMAT, hub_key_id, str(rows), digest]).encode("ascii")


@dataclass(frozen=True)
class Selection:
    """The ID sets that select the rows of one org (`agent_hub.backup.tables.RULES`): its workgroups and principals,
    which grow with its members, not with its work (tasks, sessions and operations are selected by subqueries)."""

    org: UUID
    wgs: list[UUID]
    users: list[UUID]
    devices: list[UUID]

    def params(self) -> dict[str, object]:
        return {
            "org": self.org,
            "wgs": self.wgs,
            "users": self.users,
            "devices": self.devices,
            "principals": sorted(set(self.users) | set(self.devices)),
        }


def _ids(connection: Connection, query: str, org: UUID) -> list[UUID]:
    return sorted({row[0] for row in connection.execute(query, {"org": org}) if row[0] is not None})


def hub_table(name: str) -> str:
    """The hub table `name` (the relation `select` reads by default)."""
    return f"hub.{name}"


def select(connection: Connection, org: UUID, relation: Callable[[str], str] = hub_table) -> Selection:
    """The ID sets of the org: its workgroups; its users (members at any time and users
    registered through one of its invitations) and devices (members at any time, devices it owns, every platform
    device: the platform log certifies them hub-wide). Users are never selected for a platform role alone, so no
    user's identity rows reach the export of an org they do not belong to (decision DR-01 1). `relation` names the
    relation of a table: the hub's own, or for the restore the rows of one file (`agent_hub.backup.restore`)."""
    users = _ids(
        connection,
        f"SELECT principal_id FROM {relation('org_member')} WHERE org_id = %(org)s AND kind = 'user'"
        f" UNION SELECT registered_user FROM {relation('invite')} WHERE org_id = %(org)s",
        org,
    )
    devices = _ids(
        connection,
        f"SELECT principal_id FROM {relation('org_member')} WHERE org_id = %(org)s AND kind = 'device'"
        f" UNION SELECT id FROM {relation('device')} WHERE kind = 'platform' OR owner_org = %(org)s",
        org,
    )
    return Selection(
        org=org,
        wgs=_ids(connection, f"SELECT id FROM {relation('wg')} WHERE org_id = %(org)s", org),
        users=users,
        devices=devices,
    )


def _head(record: tuple[Any, ...] | None) -> dict[str, object] | None:
    return None if record is None else {"seq": int(record[0]), "hash": str(record[1])}


def header(connection: Connection, org: UUID, hub_key_id: str, now: datetime) -> dict[str, object]:
    """The header line of the org's export; OrgUnknown for an unknown org."""
    found = connection.execute("SELECT log_head_seq, log_head_hash FROM hub.org WHERE id = %s", (org,)).fetchone()
    if found is None:
        raise OrgUnknown("unknown org")
    values: dict[str, object] = {
        "format": FORMAT,
        "org_id": str(org),
        "exported_at": format_timestamp(now),
        "hub_key_id": hub_key_id,
        "log_head": _head(found),
        **_hub_state(connection),
    }
    return {name: values[name] for name in HEADER_ORDER}


def _hub_state(connection: Connection) -> dict[str, object]:
    """The applied migrations and the heads of the platform log and the audit chain (null while empty)."""
    schema = [row[0] for row in connection.execute("SELECT checksum FROM hub.schema_version ORDER BY version")]
    platform = connection.execute("SELECT seq, entry_hash FROM hub.platform_entry ORDER BY seq DESC LIMIT 1")
    audit = connection.execute("SELECT seq, hash FROM hub.audit ORDER BY seq DESC LIMIT 1")
    return {"schema": schema, "platform_head": _head(platform.fetchone()), "audit_head": _head(audit.fetchone())}


def hub_wide_header(connection: Connection, hub_key_id: str, now: datetime, orgs: Sequence[UUID]) -> dict[str, object]:
    """The header line of the hub-wide file; `orgs` are the orgs of the backup."""
    values: dict[str, object] = {
        "format": HUB_WIDE_FORMAT,
        "exported_at": format_timestamp(now),
        "hub_key_id": hub_key_id,
        **_hub_state(connection),
        "orgs": sorted(str(org) for org in orgs),
    }
    return {name: values[name] for name in HUB_WIDE_HEADER_ORDER}


def _sizes(cursor: psycopg.ServerCursor[Any]) -> Iterator[int]:
    while found := cursor.fetchmany(SIZE_ROWS):
        for (size,) in found:
            yield int(size)


def _inline(table: Table, kind: str, record: Sequence[Any], store: blobs.Store | None) -> Sequence[Any]:
    """A row of `STORED` as one whose bytes lie in its column (module docstring); unchanged when they do already."""
    at = {column.name: position for position, column in enumerate(table.columns)}
    if record[at["place"]] != blobs.STORE:
        return record
    if store is None:
        raise blobs.NotConfigured(f"{blobs.VARIABLE} is not set")
    data = store.get(kind, str(record[at["object_id"]]), int(record[at["chunk_index"]]))
    changed = list(record)
    changed[at["ct"]] = blobs.checked(data, bytes(record[at["sha256"]]), record[at["size"]])
    changed[at["place"]] = blobs.COLUMN
    return changed


def rows(
    connection: Connection, table: Table, selection: Selection, now: datetime, store: blobs.Store | None = None
) -> Iterator[dict[str, object]]:
    """The org's rows of one table in primary-key order, read in blocks bounded by bytes (module docstring); `now` is
    the export time (`%(now)s` of a column expression of the rule). Runs inside the snapshot of `write_export`: both
    cursors see the same rows in the same (unique) key order. `store` holds the bytes of the rows of `STORED`."""
    kind = STORED.get(table.name)
    rule = RULE_BY_TABLE[table.name]
    expressions = [rule.columns.get(column.name, f'"{column.name}"') for column in table.columns]
    size = size_sql(
        [(expression, column.data_type) for expression, column in zip(expressions, table.columns, strict=True)]
    )
    order = ", ".join(f'"{name}"' for name in table.key)
    source = f"FROM hub.{table.name} WHERE {rule.where} ORDER BY {order}"
    params = {**selection.params(), "now": now}
    with (
        connection.cursor(name=f"export_size_{table.name}") as sizes,
        connection.cursor(name=f"export_{table.name}") as cursor,
    ):
        sizes.execute(f"SELECT {size} {source}", params)
        cursor.execute(f"SELECT {', '.join(expressions)} {source}", params)
        for count in blocks(_sizes(sizes), max_rows=FETCH_ROWS, max_bytes=FETCH_BYTES):
            for record in cursor.fetchmany(count):
                yield encode_row(table, record if kind is None else _inline(table, kind, record, store))


class _Body:
    """The lines before the trailer: written to `out` and hashed as they are formed, counted when they are rows."""

    def __init__(self, out: BinaryIO, store: blobs.Store | None = None) -> None:
        self._out = out
        self._store = store
        self._digest = hashlib.sha256()
        self.rows = 0

    def emit(self, value: dict[str, Any]) -> None:
        data = line(value)
        self._digest.update(data)
        self._out.write(data)

    def table(self, connection: Connection, table: Table, selection: Selection, now: datetime) -> None:
        for row in rows(connection, table, selection, now, self._store):
            self.emit({"table": table.name, "row": row})
            self.rows += 1

    def sha256(self) -> str:
        return self._digest.hexdigest()


SNAPSHOT = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"


def _org_file(
    connection: Connection,
    org: UUID,
    tables: Sequence[Table] | None,
    signer: HubSigner,
    *,
    out: BinaryIO,
    now: datetime,
    hub_wide: HubWideRef | None,
    store: blobs.Store | None = None,
) -> int:
    """The org's file inside the caller's snapshot: self-contained, or with `hub_wide` without the rows of `HUB_WIDE`
    and with the reference to that hub-wide file of the same snapshot. `tables` None: read after the header, so an
    unknown org is OrgUnknown before `export_tables` compares the names of the schema's tables with the rules (a
    table without a rule is ValueUnwritable there); a rule table the schema lacks was refused before, by the `LOCK`
    of `_snapshot` (ValueUnwritable)."""
    body = _Body(out, store)
    first = header(connection, org, signer.key_id, now)
    if hub_wide is not None:
        first["hub_wide"] = hub_wide.member()
    body.emit(first)
    selection = select(connection, org)
    for table in tables if tables is not None else export_tables(connection):
        if hub_wide is None or table.name not in HUB_WIDE:
            body.table(connection, table, selection, now)
    sha256 = body.sha256()
    signature = signer.sign(signed_text(signer.key_id, str(org), body.rows, sha256))
    out.write(line({"trailer": FORMAT, "rows": body.rows, "sha256": sha256, "signature": signature}))
    return body.rows


def _hub_wide_file(
    connection: Connection,
    tables: Sequence[Table],
    signer: HubSigner,
    out: BinaryIO,
    now: datetime,
    *,
    orgs: Sequence[UUID],
    store: blobs.Store | None = None,
) -> HubWideRef:
    """The hub-wide file inside the caller's snapshot, naming the `orgs` of the backup; the reference its org files
    carry (it covers the list: the digest and the signature cover the header)."""
    body = _Body(out, store)
    body.emit(hub_wide_header(connection, signer.key_id, now, orgs))
    nobody = Selection(org=NIL, wgs=[], users=[], devices=[])  # `ALL_ROWS` reads none of its sets
    for table in tables:
        if table.name in HUB_WIDE:
            body.table(connection, table, nobody, now)
    sha256 = body.sha256()
    signature = signer.sign(hub_wide_signed_text(signer.key_id, body.rows, sha256))
    out.write(line({"trailer": HUB_WIDE_FORMAT, "rows": body.rows, "sha256": sha256, "signature": signature}))
    return HubWideRef(sha256=sha256, rows=body.rows)


def _snapshot(connection: Connection) -> None:
    """Open the snapshot of the caller's transaction: `REPEATABLE READ, READ ONLY`, and before its first read an
    `ACCESS SHARE` lock on every table of the rules. A table rewrite (`ALTER ... TYPE`, a column with a volatile
    default, `TRUNCATE`) is not MVCC-safe: committed after the snapshot began on a table it has not read yet, the
    snapshot would see that table empty. With the locks such a statement waits for the end of the export (a migration
    gives up after its lock timeout); one that holds its lock already makes the export wait, at most `LOCK_TIMEOUT_MS`
    per lock (`LockNotAvailable`, module docstring). `SET` and `LOCK` take no snapshot (a `SELECT set_config(...)` would
    take it), so the snapshot begins after every lock is held. A table of the rules the schema lacks is
    ValueUnwritable, as in `export_tables`."""
    connection.execute(SNAPSHOT)
    connection.execute(f"SET LOCAL lock_timeout = {int(LOCK_TIMEOUT_MS)}")
    names = ", ".join(f"hub.{rule.table}" for rule in RULES)
    try:
        connection.execute(f"LOCK TABLE {names} IN ACCESS SHARE MODE")
    except psycopg.errors.UndefinedTable:
        raise ValueUnwritable("the hub schema and the export rules name different tables") from None


def write_export(
    connection: Connection,
    org: UUID,
    signer: HubSigner,
    out: BinaryIO,
    now: datetime,
    *,
    store: blobs.Store | None = None,
) -> int:
    """Write the self-contained export of `org` to `out`; the number of rows. Runs its own snapshot transaction, with
    every exported table locked against rewrites (`_snapshot`). `store` is the hub's store of large bytes (module
    docstring)."""
    with connection.transaction():
        _snapshot(connection)
        return _org_file(connection, org, None, signer, out=out, now=now, hub_wide=None, store=store)


def org_file_name(org: UUID) -> str:
    """The name of an org file of a split backup."""
    return f"org-{org}.jsonl"


Opener = Callable[[str], AbstractContextManager[BinaryIO]]
"""Opens the file of the given name of a split backup for writing (`agent_hub.backup.cli` writes into a private
directory that becomes the backup only when every file is complete)."""


def write_split(
    connection: Connection,
    orgs: Sequence[UUID],
    signer: HubSigner,
    open_file: Opener,
    now: datetime,
    *,
    store: blobs.Store | None = None,
) -> dict[str, int]:
    """Write one split backup (module docstring): `HUB_WIDE_NAME` and the file of every org of `orgs` (every org of
    the snapshot when empty, by ID), all in ONE `REPEATABLE READ, READ ONLY` transaction, so the heads of every file
    agree by construction and rows written meanwhile belong to no file. The rows per file name, in writing order;
    OrgUnknown for a named org the snapshot does not hold, OrgsMissing (before any file is opened) when no org is named
    and the snapshot holds none. The hub-wide file lists the chosen orgs (fixed before it is opened), so the restore
    refuses a set of files without one of them."""
    written: dict[str, int] = {}
    with connection.transaction():
        _snapshot(connection)
        tables = export_tables(connection)
        chosen = list(orgs) or [row[0] for row in connection.execute("SELECT id FROM hub.org ORDER BY id")]
        if not chosen:
            raise OrgsMissing("no org")
        with open_file(HUB_WIDE_NAME) as out:
            reference = _hub_wide_file(connection, tables, signer, out, now, orgs=chosen, store=store)
        written[HUB_WIDE_NAME] = reference.rows
        for org in chosen:
            with open_file(org_file_name(org)) as out:
                written[org_file_name(org)] = _org_file(
                    connection, org, tables, signer, out=out, now=now, hub_wide=reference, store=store
                )
    return written
