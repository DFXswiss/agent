"""`agent-hub restore --in <file> [--in <file> ...]`: restore org exports into an empty hub database (02 section 3).

One run restores one or more files of `agent_hub.backup.export` (the export of every org of a hub, 07-testing.md
section 5.6) in a single transaction, and only into an empty, migrated database. Steps, each refusing with its name
(`failed <step>[:<check>]`, never a value or a database message, pattern of `agent-hub migrate`):

1. `config`: the hub configuration (`AGENT_HUB_*`, as for the hub process) and the owner's connection string
   `AGENT_HUB_OWNER_DATABASE` of the same database (decision DR-01 3: restore inserts into the append-only tables,
   so it runs, like `migrate`, as the owner and never inside the hub process); a file that cannot be read is
   `file:read`;
2. `owner`, `lock`: the login role owns the database and is no superuser; the advisory lock of `migrate` and an
   `ACCESS EXCLUSIVE` lock on every hub table, so neither a migration nor a running hub writes meanwhile (the setting
   `agent_hub.restoring` then tells the trigger of the core pull requests' claims that no task changes meanwhile, so it
   takes no lock per task, migration `20261214231556_core_pull_claimed`);
3. `schema`: the tables of the target are those the export rules know, and the target's applied migrations equal
   those named by every file - or a file lacks `agent_hub.storage.history.ARCHIVES_RESTORED_BY` alone (a file written
   while the drop of #1133 stood, on DEV or STG: it simply has no archive rows, ADR-111 addendum 2026-12-14);
4. `file`: every file is in the writer's form (each line re-serialises to its own bytes; members, order and value
   forms as written; header, rows in table order, trailer), its `sha256` and row count match, its rows are consistent
   with its header (the org's log head, the platform-log and audit heads);
   a backup of the split form (`agent_hub.backup.export`) is its org files and their one hub-wide file: an org file of
   that form holds no hub-wide row and the hub-wide file nothing else (`file:part`), every such org file names the
   digest, row count, schema and heads of exactly that hub-wide file, which the run holds once (`file:hub_wide`,
   `file:duplicate_hub_wide`, `check_parts`), so the hub-wide rows are staged once however many org files there are,
   and the org files are exactly the orgs the hub-wide file lists (`file:org_missing`);
   self-contained files restore as before, also next to split ones;
5. `signature`: the trailer is signed by the configured hub key (`hub_key_id` equal to `AGENT_HUB_HUB_KEY_ID`);
6. `not_empty`: every hub table except `schema_version` and the tables a migration seeds (`TableRule.seeded`: the
   rollup cursor, the market prices of ADR-477, the start of the time matching of prompts and steps,
   `prompt_steps_by_time`, the platform and kind defaults of the device decisions, `device_decision`, ADR-820, and
   what the check names of a repository mean for every org, `core_branch_rule`, ADR-4679; the
   versions of the lists of topic types, `topic_type_list`, which the trigger of `topic_type` seeds while the restore
   inserts the lists; and `tables.EXCLUDED_SEEDED`, seeded tables no export carries: the relay's position of ADR-1937)
   is empty; the seeded rows are replaced by the exported ones, those of `EXCLUDED_SEEDED` stay as seeded;
7. `conflict`: no org appears twice (`file:duplicate_org`); no audited change and no unaudited deletion of a row
   several files hold lies between the exports (decision DR-01 5) - all files name the same platform-log and audit
   heads, and every file holds each row its export selects (its rule with the file's selection) that an older file or
   one of the same moment holds, since a row deleted between two exports is missing only from the newer file and the
   merge would bring it back (a row only one file selects has that file's state); the rows of all
   files are merged by primary key - identical rows are one row; for an append-only table two different rows with one
   key refuse the restore; for any other table the row of the newest export (`exported_at`) wins, so a row changed
   between the exports without an audit row has its newer value;
8. `verify`: the merged rows are checked before anything is inserted - the platform log (chain, signatures, P1-P4
   against the configured root key, stored hashes), every membership log (L1-L8 against the founder's registered
   key, stored hashes, the org's head), every event (canonical header, the extracted columns, the author's
   signature E4, `scope_seq` gapless per scope up to `scope_head` but for the terminal events `event_pruned`
   accounts for, `verify_events`; `event_pruned` also accounts for the browser events and the stored event contents
   of before 2026-12-14 the cleanup classes removed, ADR-111 addendum 2026-12-15 on event contents, and for the
   events the retention of ADR-3022 removed), the whole audit
   chain from `seq` 1 (from the signed anchor on without a gap and before it as the anchor sealed it, when the hub
   removed the legacy read rows, ADR-063 §6) and every checkpoint (signature by the hub key, hash of its audit row
   unless the anchor's removal took that row);
9. `insert`: the rows in the order of `agent_hub.backup.tables.RULES` (triggers stay enabled: rows are only
   inserted, append-only tables are never changed);
10. `projections`: every registered rebuilder runs on the restored rows and must not change a table (the projections
   in the files equal the projections of their logs and events, `agent_hub.backup.rebuild.compare`);
11. `counts`: the kept counts no file carries (`COUNTS`: audit rows, operations, figures of the sessions, open sessions)
    take in every restored row, so the restored hub answers from them at once and not only when its jobs have caught up
    (V54, ADR-1191); the restore holds the locks of their folds from step `lock` on.

After the commit `settle` vacuums and analyses the tables these reads use: PostgreSQL reads an index alone only where a
vacuum has marked the table's page.

The run prints `restored <rows>` and exits 0, or prints `failed <step>` and exits 1 (2 for a configuration error);
nothing is committed unless every step passed. Restore writes no audit row: the restored audit head equals the
exported one, which E2E-33 asserts; the hub's next audit row continues the chain.

Memory (HOT-36): the restore streams, so its memory depends neither on the size of an org nor on the number of files.
Step `file` reads each file line by line (the trailer first, from the end of the file), hashes every line as it goes
and copies each decoded row at once (`COPY`) into a staging table of the transaction (`pg_temp.restore_<table>`,
dropped at its end, without the target's constraints, so a value the target refuses still fails in step `insert`).
The database merges the staging rows by primary key (`conflict`, `insert`); `verify` reads the merged rows of the
large tables (events, audit) through server-side cursors in blocks bounded by bytes (`agent_hub.db.blocks`) and keeps
only the small logs (platform log, membership logs, identities, scope heads, checkpoints) in memory.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Any, BinaryIO, LiteralString, cast
from uuid import UUID

import psycopg
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from agent_core.record.connection import ConnectionString, ConnectionStringError, read_connection_string
from agent_core.signing import b64url_decode
from agent_hub.audit.anchor import AuditAnchor, anchor_valid, removed_by, verify_anchored
from agent_hub.audit.chain import AuditRow, StoredAudit
from agent_hub.audit.checkpoint import AuditCheckpoint, checkpoint_signature_valid
from agent_hub.backup import rebuild
from agent_hub.backup.export import (
    HEADER_ORDER,
    HUB_WIDE_FORMAT,
    HUB_WIDE_HEADER_ORDER,
    HUB_WIDE_REF_ORDER,
    NIL,
    SPLIT_HEADER_ORDER,
    TRAILER_ORDER,
    Selection,
    hub_wide_signed_text,
    line,
    select,
    signed_text,
)
from agent_hub.backup.tables import (
    EXCLUDED,
    EXCLUDED_SEEDED,
    FORMAT,
    HUB_WIDE,
    OWN_ORG_ROWS,
    RULE_BY_TABLE,
    RULES,
    UUID_TEXT,
    Table,
    TableRule,
    ValueInvalid,
    decode_row,
    encode_row,
    export_tables,
    schema_tables,
)
from agent_hub.config import HubConfig
from agent_hub.crypto import event as event_format
from agent_hub.crypto.encoding import b64u_encode, canonical
from agent_hub.crypto.errors import CryptoError
from agent_hub.db.blocks import blocks, size_sql
from agent_hub.db.migrate import MIGRATE_LOCK, OWNER_VARIABLE, WRITER_VARIABLE
from agent_hub.db.migration_files import stem_of
from agent_hub.log.entries import entry_hash
from agent_hub.log.platform import PlatformState, verify_platform_log
from agent_hub.log.verify import VerifiedLog, verify_log
from agent_hub.storage.history import ARCHIVES_RESTORED_BY

Connection = psycopg.Connection[Any]
Row = dict[str, Any]
Source = bytes | str | os.PathLike[str]
"""An export file: its bytes or its path (the CLI passes paths, so a file is never held as a whole)."""
LOCK_TIMEOUT_MS = 60000
COUNTS: tuple[tuple[str, LiteralString, str | None], ...] = (
    ("hub.audit_count_fold", "SELECT hub.audit_count_fold(2147483647)", None),
    ("hub.audit_count_fold", "SELECT hub.audit_count_close(true)", None),
    ("hub.operation_count_fold", "SELECT hub.operation_count_fold(2147483647)", "operation_count_delta"),
    ("hub.session_figure_fold", "SELECT hub.session_figure_fold(2147483647)", "session_figure_delta"),
    ("hub.session_open_fold", "SELECT hub.session_open_fold()", "session_open_delta"),
)
"""The folds of the kept counts, and the move of the audit's days that are over: the text of the advisory lock each
takes, one step over every waiting row (no request waits for it, unlike the steps of the jobs) and the table of the
changes it empties."""
SETTLED = (
    *("audit", "audit_count_open", "audit_count_closed", "audit_prefix_count", "operation", "operation_count"),
    *("session", "session_figure", "session_open_count"),
)
"""The tables `settle` vacuums."""
SESSION_STATEMENTS: tuple[LiteralString, ...] = (
    "SET ROLE NONE",
    "SET search_path = pg_catalog, pg_temp",
    "SET TIME ZONE 'UTC'",
)
_OWNER_CHECK = """
SELECT session_user OPERATOR(pg_catalog.=) r.rolname, r.rolsuper, d.datdba OPERATOR(pg_catalog.=) r.oid
FROM pg_catalog.pg_roles r
JOIN pg_catalog.pg_database d ON d.datname OPERATOR(pg_catalog.=) pg_catalog.current_database()
WHERE r.rolname OPERATOR(pg_catalog.=) %s
"""
HEAD_KEYS = ("seq", "hash")
TAIL_BLOCK = 64 * 1024
"""Bytes read per step while the trailer line is searched from the end of a file."""
READ_ROWS = 500
"""At most this many merged rows per block of a verifying read."""
READ_BYTES = 16 * 1024 * 1024
"""At most about this many stored bytes per block of a verifying read (a larger row alone)."""
SIZE_ROWS = 10_000
"""Row sizes read per fetch of the size cursor."""
FULL, ORG_PART, HUB_PART = "full", "org", "hub"
"""The kinds of file a restore reads: a self-contained org file, an org file of the split form and the hub-wide file
(`agent_hub.backup.export`)."""
_SHA256 = re.compile(r"[0-9a-f]{64}")
STAGING_FILE, STAGING_LINE, STAGING_STAMP = "restore_file", "restore_line", "restore_stamp"
"""The columns a staging table adds to its hub table: the file's position in the run, the line in the file, and the
file's `exported_at` (the newest export wins)."""


class RestoreFailed(Exception):
    """A step refused the restore; `step` is printed, never a value."""

    def __init__(self, step: str) -> None:
        super().__init__(step)
        self.step = step


def _file_invalid(check: str) -> RestoreFailed:
    return RestoreFailed(f"file:{check}")


def _verify_failed(check: str) -> RestoreFailed:
    return RestoreFailed(f"verify:{check}")


# --- staging ---------------------------------------------------------------------------------------------------------


def _quoted(name: str) -> str:
    return f'"{name}"'


def staging_name(table: str) -> str:
    """The staging table of a hub table (a temporary table of the restore's transaction)."""
    return f"pg_temp.restore_{table}"


def _key_expressions(table: Table) -> list[str]:
    """The primary key as sort expressions: text in byte order, like the keys of the encoded rows; a table without a
    primary key cannot be merged (`schema`)."""
    if not table.key:
        raise RestoreFailed("schema")
    types = {column.name: column.data_type for column in table.columns}
    return [f'{_quoted(name)} COLLATE "C"' if types[name] == "text" else _quoted(name) for name in table.key]


def merged_sql(table: Table) -> str:
    """The merged rows of a staging table (step `conflict`): per primary key the row of the newest file (`exported_at`,
    then the order of the files, then the line), in primary-key order; only the hub's columns."""
    keys = ", ".join(_key_expressions(table))
    columns = ", ".join(_quoted(name) for name in table.names)
    return (
        f"SELECT DISTINCT ON ({keys}) {columns} FROM {staging_name(table.name)}"
        f' ORDER BY {keys}, {STAGING_STAMP} COLLATE "C" DESC, {STAGING_FILE}, {STAGING_LINE}'
    )


def create_staging(connection: Connection, tables: Mapping[str, Table]) -> None:
    """One staging table per exported table: its columns without any constraint, plus the staging columns."""
    for rule in RULES:
        connection.execute(
            f"CREATE TEMPORARY TABLE restore_{rule.table} ON COMMIT DROP AS"
            f" SELECT *, 0::integer AS {STAGING_FILE}, 0::bigint AS {STAGING_LINE}, ''::text AS {STAGING_STAMP}"
            f" FROM hub.{tables[rule.table].name} WITH NO DATA"
        )


class _Copier:
    """The `COPY` into the staging table of the current table of one file (rows of a table are consecutive)."""

    def __init__(self, connection: Connection, file_index: int, stamp: str) -> None:
        self._connection = connection
        self._file = file_index
        self._stamp = stamp
        self._stack = contextlib.ExitStack()
        self._table: str | None = None
        self._copy: Any = None

    def write(self, table: Table, values: Sequence[object], line_number: int) -> None:
        if table.name != self._table:
            self.close()
            columns = ", ".join([*(_quoted(name) for name in table.names), STAGING_FILE, STAGING_LINE, STAGING_STAMP])
            cursor = self._stack.enter_context(self._connection.cursor())
            self._copy = self._stack.enter_context(
                cursor.copy(f"COPY {staging_name(table.name)} ({columns}) FROM STDIN")
            )
            self._table = table.name
        self._copy.write_row((*values, self._file, line_number, self._stamp))

    def close(self) -> None:
        self._stack.close()
        self._stack = contextlib.ExitStack()
        self._table = None
        self._copy = None

    def __enter__(self) -> _Copier:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        if kind is None:
            self.close()
        else:  # the COPY is cancelled; the error itself propagates
            self._stack.__exit__(kind, error, trace)


# --- reading one file ------------------------------------------------------------------------------------------------


@dataclass
class ExportFile:
    """What step `file` keeps of one file: header and trailer (its rows went to the staging tables), and its kind."""

    header: Row
    trailer: Row
    kind: str = FULL
    """`FULL`, `ORG_PART` or `HUB_PART`."""


def _refuse_constant(_name: str) -> object:
    raise ValueError("not JSON")


def _object(raw: bytes) -> Row:
    """One line as a JSON object in the writer's form; `file:line` otherwise (also for a member written twice)."""
    twice = False

    def pairs(items: list[tuple[str, Any]]) -> Row:
        nonlocal twice
        if len({name for name, _ in items}) != len(items):
            twice = True
        return dict(items)

    try:
        value = json.loads(raw.decode("ascii"), object_pairs_hook=pairs, parse_constant=_refuse_constant)
    except (ValueError, RecursionError):
        raise _file_invalid("line") from None
    if twice or not isinstance(value, dict) or line(value) != raw + b"\n":
        raise _file_invalid("line")
    return cast(Row, value)


def _head_valid(value: object, *, nullable: bool) -> bool:
    if value is None:
        return nullable
    return (
        isinstance(value, dict)
        and tuple(value) == HEAD_KEYS
        and isinstance(value["seq"], int)
        and not isinstance(value["seq"], bool)
        and isinstance(value["hash"], str)
    )


def _reference_valid(value: object) -> bool:
    """The header member `hub_wide` of an org file of the split form: `{"sha256","rows"}`."""
    return (
        isinstance(value, dict)
        and tuple(value) == HUB_WIDE_REF_ORDER
        and isinstance(value["sha256"], str)
        and _SHA256.fullmatch(value["sha256"]) is not None
        and isinstance(value["rows"], int)
        and not isinstance(value["rows"], bool)
    )


def _orgs_valid(value: object) -> bool:
    """The header member `orgs` of a hub-wide file: the IDs of the backup's organizations, a non-empty, sorted list of
    distinct UUID texts (a hub without any org has no split backup, `agent_hub.backup.export.OrgsMissing`)."""
    return (
        isinstance(value, list)
        and len(value) > 0
        and all(isinstance(item, str) and UUID_TEXT.fullmatch(item) is not None for item in value)
        and value == sorted(set(value))
    )


def _kind(value: Row) -> str:
    """The kind of file its header names; `file:header` for any other header."""
    members = tuple(value)
    if members == HEADER_ORDER and value["format"] == FORMAT:
        return FULL
    if members == SPLIT_HEADER_ORDER and value["format"] == FORMAT and _reference_valid(value["hub_wide"]):
        return ORG_PART
    if members == HUB_WIDE_HEADER_ORDER and value["format"] == HUB_WIDE_FORMAT and _orgs_valid(value["orgs"]):
        return HUB_PART
    raise _file_invalid("header")


def _header(value: Row) -> tuple[Row, str]:
    """The header and the kind of its file."""
    kind = _kind(value)
    texts = ("exported_at", "hub_key_id") if kind == HUB_PART else ("org_id", "exported_at", "hub_key_id")
    if not all(isinstance(value[name], str) for name in texts):
        raise _file_invalid("header")
    schema = value["schema"]
    if not isinstance(schema, list) or not all(isinstance(item, str) for item in schema):
        raise _file_invalid("header")
    if kind != HUB_PART and not _head_valid(value["log_head"], nullable=False):
        raise _file_invalid("header")
    if not _head_valid(value["platform_head"], nullable=True) or not _head_valid(value["audit_head"], nullable=True):
        raise _file_invalid("header")
    return value, kind


def _open(source: Source) -> BinaryIO:
    if isinstance(source, bytes):
        return io.BytesIO(source)
    try:
        return Path(source).open("rb")
    except OSError:
        raise _file_invalid("read") from None


def _trailer_start(stream: BinaryIO) -> tuple[int, int]:
    """The offset of the trailer line and the size of the file; `file:end` unless the file ends with a newline and has
    at least two lines."""
    size = stream.seek(0, io.SEEK_END)
    if size == 0:
        raise _file_invalid("end")
    stream.seek(size - 1)
    if stream.read(1) != b"\n":
        raise _file_invalid("end")
    position = size - 1
    while position > 0:
        start = max(0, position - TAIL_BLOCK)
        stream.seek(start)
        found = stream.read(position - start).rfind(b"\n")
        if found >= 0:
            return start + found + 1, size
        position = start
    raise _file_invalid("end")


class _Last:
    """The row with the highest `seq` of a table seen so far (`_last` of a stream)."""

    def __init__(self, seq: str, head: str) -> None:
        self.seq, self.head = seq, head
        self.row: Row | None = None

    def see(self, row: Row) -> None:
        if self.row is None or cast(int, row[self.seq]) > cast(int, self.row[self.seq]):
            self.row = row

    def value(self) -> Row | None:
        return None if self.row is None else {"seq": self.row[self.seq], "hash": self.row[self.head]}


def _last(rows: Sequence[Row], seq: str, head: str) -> Row | None:
    """The head `{"seq","hash"}` of the rows (the row with the highest `seq`), None without rows."""
    last = _Last(seq, head)
    for row in rows:
        last.see(row)
    return last.value()


class _Heads:
    """What the head check of step `file` needs of a file's rows: its org rows (at most two are kept) and the last
    rows of the platform log and the audit."""

    def __init__(self) -> None:
        self.orgs: list[Row] = []
        self.platform = _Last("seq", "entry_hash")
        self.audit = _Last("seq", "hash")

    def see(self, table: str, row: Row) -> None:
        if table == "org" and len(self.orgs) < 2:
            self.orgs.append(row)
        elif table == "platform_entry":
            self.platform.see(row)
        elif table == "audit":
            self.audit.see(row)

    def check(self, header: Row, kind: str = FULL) -> None:
        """The header's heads are those of the file's rows, and an org file holds its org. An org file of the split
        form holds no platform log and no audit: its heads are those of its hub-wide file (`check_parts`)."""
        if kind != HUB_PART:
            if [row["id"] for row in self.orgs] != [header["org_id"]]:
                raise _file_invalid("org")
            org = self.orgs[0]
            if {"seq": org["log_head_seq"], "hash": org["log_head_hash"]} != header["log_head"]:
                raise _file_invalid("heads")
        if kind == ORG_PART:
            return
        if self.platform.value() != header["platform_head"] or self.audit.value() != header["audit_head"]:
            raise _file_invalid("heads")


def _check_part(kind: str, table: str) -> None:
    """`file:part` for a hub-wide row in an org file of the split form, or any other row in the hub-wide file."""
    if kind != FULL and (table in HUB_WIDE) != (kind == HUB_PART):
        raise _file_invalid("part")


def _ends(stream: BinaryIO) -> tuple[bytes, Row, str, Row, int]:
    """The header line, header, kind and trailer of a file and where its trailer starts; `file:trailer` for a trailer
    of another form or format than its header names."""
    trailer_start, size = _trailer_start(stream)
    stream.seek(0)
    first = stream.readline()
    header, kind = _header(_object(first[:-1]))
    stream.seek(trailer_start)
    trailer = _object(stream.read(size - trailer_start)[:-1])
    if tuple(trailer) != TRAILER_ORDER or trailer["trailer"] != header["format"]:
        raise _file_invalid("trailer")
    return first, header, kind, trailer, trailer_start


def read_file(connection: Connection, source: Source, file_index: int, tables: Mapping[str, Table]) -> ExportFile:
    """Check the form of one file (step `file`) while its rows are copied into the staging tables; the signature is
    checked by `check_signature`. Holds one line at a time."""
    with _open(source) as stream:
        first, header, kind, trailer, trailer_start = _ends(stream)
        digest = hashlib.sha256(first)
        order = {rule.table: index for index, rule in enumerate(RULES)}
        heads = _Heads()
        position, count = 0, 0
        stream.seek(len(first))
        offset = len(first)
        with _Copier(connection, file_index, cast(str, header["exported_at"])) as copier:
            while offset < trailer_start:
                raw = stream.readline()
                offset += len(raw)
                digest.update(raw)
                value = _object(raw[:-1])
                if tuple(value) != ("table", "row") or value["table"] not in RULE_BY_TABLE:
                    raise _file_invalid("row")
                table = tables[value["table"]]
                _check_part(kind, table.name)
                row = value["row"]
                # by name, not by position (ADR-504 section 4): two databases with the same migrations can hold the
                # columns of a table in another order, and the file keeps the order of the exporting database
                if not isinstance(row, dict) or set(row) != set(table.names):
                    raise _file_invalid("row")
                index = order[table.name]
                if index < position:
                    raise _file_invalid("order")
                position = index
                try:
                    values = decode_row(table, row)
                except ValueInvalid:
                    raise _file_invalid("value") from None
                count += 1
                copier.write(table, values, count)
                heads.see(table.name, row)
    if trailer["rows"] != count or trailer["sha256"] != digest.hexdigest():
        raise _file_invalid("digest")
    heads.check(header, kind)
    return ExportFile(header=header, trailer=trailer, kind=kind)


def check_parts(files: Sequence[ExportFile]) -> None:
    """The files of the split form belong together (step `file`): at most one hub-wide file (`file:duplicate_hub_wide`,
    so its rows are staged once), and every org file of the split form names exactly that file - the digest and row
    count of its trailer - and the same hub key, schema and heads (`file:hub_wide`, also when the hub-wide file is
    missing). A hub-wide file no org file names is refused alike: the files are not one backup. Every org the hub-wide
    file lists is given (by its org file of the split form, or by a self-contained file of that org) and no org file of
    the split form is outside the list (`file:org_missing`), so a backup restores whole or not at all: a restore writes
    only into an empty database and could not be completed later."""
    hubs = [parsed for parsed in files if parsed.kind == HUB_PART]
    parts = [parsed for parsed in files if parsed.kind == ORG_PART]
    if len(hubs) > 1:
        raise _file_invalid("duplicate_hub_wide")
    if hubs and not parts:
        raise _file_invalid("hub_wide")
    for parsed in parts:
        if not hubs or not _belongs(parsed, hubs[0]):
            raise _file_invalid("hub_wide")
    if parts:
        listed = set(hubs[0].header["orgs"])
        split = {parsed.header["org_id"] for parsed in parts}
        given = split | {parsed.header["org_id"] for parsed in files if parsed.kind == FULL}
        if split - listed or listed - given:
            raise _file_invalid("org_missing")


def _belongs(part: ExportFile, hub: ExportFile) -> bool:
    reference = {"sha256": hub.trailer["sha256"], "rows": hub.trailer["rows"]}
    same = ("hub_key_id", "schema", "platform_head", "audit_head")
    return part.header["hub_wide"] == reference and all(part.header[name] == hub.header[name] for name in same)


def _signed(parsed: ExportFile) -> bytes:
    header, trailer = parsed.header, parsed.trailer
    if parsed.kind == HUB_PART:
        return hub_wide_signed_text(header["hub_key_id"], trailer["rows"], trailer["sha256"])
    return signed_text(header["hub_key_id"], header["org_id"], trailer["rows"], trailer["sha256"])


def check_signature(parsed: ExportFile, hub_key_id: str, public_key: bytes) -> None:
    """Step `signature`: the trailer is signed by the configured hub key."""
    trailer = parsed.trailer
    text = _signed(parsed)
    signature = b64url_decode(trailer["signature"])
    if parsed.header["hub_key_id"] != hub_key_id or signature is None or len(signature) != 64:
        raise RestoreFailed("signature")
    try:
        Ed25519PublicKey.from_public_bytes(public_key).verify(signature, text)
    except InvalidSignature:
        raise RestoreFailed("signature") from None


def check_signatures(files: Sequence[ExportFile], hub_key_id: str, public_key: bytes) -> None:
    """`check_signature` for every file."""
    for parsed in files:
        check_signature(parsed, hub_key_id, public_key)


# --- merging ---------------------------------------------------------------------------------------------------------


def _conflict_sql(table: Table, *, append_only: bool) -> str:
    """A query that returns a row when two staged rows of one key disagree in a way the merge refuses: the winning row
    (newest file first) differs from another row of its key that is append-only or comes from an export of the same
    moment."""
    keys = ", ".join(_key_expressions(table))
    order = f'{STAGING_STAMP} COLLATE "C" DESC, {STAGING_FILE}, {STAGING_LINE}'
    # `=`, so the database can hash-join; a key with NULL cannot be inserted anyway (step `insert`)
    same_key = " AND ".join(f"w.{_quoted(name)} = o.{_quoted(name)}" for name in table.key)
    winner = ", ".join(f"w.{_quoted(name)}" for name in table.names)
    other = ", ".join(f"o.{_quoted(name)}" for name in table.names)
    stamp = "TRUE" if append_only else f"w.{STAGING_STAMP} = o.{STAGING_STAMP}"
    return (
        f"WITH ranked AS (SELECT s.*, row_number() OVER (PARTITION BY {keys} ORDER BY {order}) AS restore_n,"
        f" count(*) OVER (PARTITION BY {keys}) AS restore_c FROM {staging_name(table.name)} s)"
        f" SELECT 1 FROM ranked w JOIN ranked o ON {same_key}"
        f" WHERE w.restore_c > 1 AND w.restore_n = 1 AND o.restore_n > 1"
        f" AND ({winner}) IS DISTINCT FROM ({other}) AND {stamp} LIMIT 1"
    )


SELECTIONS = "pg_temp.restore_selection"
"""One row per file: its position, its `exported_at` and the ID sets of its selection (`restore_<parameter>`)."""
_PARAMETER = re.compile(r"%\((\w+)\)s")
_HUB_TABLE = re.compile(r"\bhub\.(\w+)")


_SUBQUERY = re.compile(
    r"(\w+|\(\w+(?:, \w+)+\)) IN \(SELECT (\w+(?:, \w+)*) FROM hub\.(\w+)"
    r" WHERE ((?:[^()]|\((?:[^()]|\([^()]*\))*\))*)\)"
)
"""`<column> IN (SELECT id FROM hub.<table> WHERE <condition>)`, the condition with up to two levels of parentheses
(`ANY(%(users)s)`); a key of several columns as `(<column>, <column>) IN (SELECT <column>, <column> FROM ...)`."""
SUBSET = "pg_temp.restore_subset"
"""Per subquery of a compared rule: the keys it selects for each file (`restore_file` and the columns the subquery
selects, mostly `id`), filled once."""


@dataclass(frozen=True)
class _Selected:
    """A rule's condition for the file of the selection row `f` (`where`), and the subqueries it reads from `SUBSET`
    tables: per table index, the staged table and its condition for `f` (`subsets`) and the columns it selects
    (`keys`)."""

    where: str
    subsets: tuple[tuple[str, str], ...]
    keys: tuple[tuple[str, ...], ...]


def _for_file(condition: str) -> str:
    """`condition` with its parameters as the ID sets of the selection row `f` and its tables staged."""
    staged = _HUB_TABLE.sub(lambda found: staging_name(found.group(1)), condition)
    return _PARAMETER.sub(lambda found: f"f.restore_{found.group(1)}", staged)


def _selected_by(rule: TableRule) -> _Selected:
    """The rule's condition for the file of the selection row `f`. A subquery `<column> IN (SELECT id FROM hub.<t>
    WHERE ...)` becomes a test of `(file, column)` against a `SUBSET` table filled once for all files, so no part of
    the condition is run again per row and file; a key of several columns (a step gap's sample) alike, with all of
    them. A subquery inside a subquery's condition (a ceremony's pairing of an org's session) becomes such a table
    first, so the outer table's fill reads it instead of running it."""
    subsets: list[tuple[str, str]] = []
    keys: list[tuple[str, ...]] = []

    def subset(found: re.Match[str]) -> str:
        inner = _SUBQUERY.sub(subset, found.group(4))
        name = f"{SUBSET}_{len(subsets)}"
        subsets.append((found.group(3), _for_file(inner)))
        keys.append(tuple(found.group(2).split(", ")))
        tested = ", ".join(_quoted(column) for column in found.group(1).strip("()").split(", "))
        return f"(f.restore_file, {tested}) IN (SELECT restore_file, {found.group(2)} FROM {name})"

    where = _for_file(_SUBQUERY.sub(subset, rule.where))
    return _Selected(where=where, subsets=tuple(subsets), keys=tuple(keys))


def _fill_subsets(connection: Connection, selected: _Selected) -> None:
    """Fill the `SUBSET` tables of one rule: one join of the staged table with all selection rows, analysed."""
    for index, ((table, condition), key) in enumerate(zip(selected.subsets, selected.keys, strict=True)):
        name = f"restore_subset_{index}"
        columns = ", ".join(f"s.{column}" for column in key)
        connection.execute(f"DROP TABLE IF EXISTS pg_temp.{name}")
        connection.execute(
            f"CREATE TEMPORARY TABLE {name} ON COMMIT DROP AS SELECT DISTINCT f.restore_file, {columns}"
            f" FROM {staging_name(table)} s JOIN {SELECTIONS} f ON ({condition})"
        )
        connection.execute(f"ANALYZE pg_temp.{name}")


def _missing_sql(table: Table, selected: _Selected) -> str:
    """A query that returns a row when a file lacks a row its export would hold: per key the row of the oldest file
    that holds it (`exported_at`), a file not older than that one whose selection the rule selects it with, and no
    row of that key in that file. One pass over the keys of the table for all files. A file of the split form holds
    only its part: the hub-wide tables are compared across the files that carry them (self-contained and hub-wide
    files), every other table across the org files."""
    staging = staging_name(table.name)
    keys = ", ".join(_key_expressions(table))
    # `=`, so the database can hash the anti-join (as `_conflict_sql`)
    same_key = " AND ".join(f"h.{_quoted(name)} = k.{_quoted(name)}" for name in table.key)
    without = ORG_PART if table.name in HUB_WIDE else HUB_PART
    return (
        f'WITH k AS (SELECT DISTINCT ON ({keys}) * FROM {staging} ORDER BY {keys}, {STAGING_STAMP} COLLATE "C")'
        f' SELECT 1 FROM k JOIN {SELECTIONS} f ON f.restore_stamp COLLATE "C" >= k.{STAGING_STAMP} COLLATE "C"'
        f" WHERE f.restore_kind <> '{without}' AND ({selected.where})"
        f" AND NOT EXISTS (SELECT 1 FROM {staging} h WHERE h.{STAGING_FILE} = f.restore_file AND {same_key}) LIMIT 1"
    )


def _file_selection(connection: Connection, parsed: ExportFile, index: int) -> Selection:
    """The selection of the file's org as its export made it (`agent_hub.backup.export.select`), read from the rows
    the file holds."""

    def relation(name: str) -> str:
        return f"(SELECT * FROM {staging_name(name)} WHERE {STAGING_FILE} = {index:d}) AS {name}"

    return select(connection, UUID(parsed.header["org_id"]), relation)


def _store_selections(connection: Connection, files: Sequence[ExportFile]) -> None:
    """Fill `SELECTIONS`, once per file."""
    connection.execute(
        "CREATE TEMPORARY TABLE restore_selection (restore_file integer, restore_stamp text, restore_org uuid,"
        " restore_wgs uuid[], restore_users uuid[], restore_devices uuid[], restore_principals uuid[],"
        " restore_kind text) ON COMMIT DROP"
    )
    for index, parsed in enumerate(files):
        if parsed.kind == HUB_PART:  # no org: compared only for the hub-wide tables, which read no set
            params = Selection(org=NIL, wgs=[], users=[], devices=[]).params()
        else:
            params = _file_selection(connection, parsed, index).params()
        connection.execute(
            f"INSERT INTO {SELECTIONS} (restore_file, restore_stamp, restore_org, restore_wgs, restore_users,"
            " restore_devices, restore_principals, restore_kind)"
            " VALUES (%s, %s, %s, %s::uuid[], %s::uuid[], %s::uuid[], %s::uuid[], %s)",
            (
                index,
                parsed.header["exported_at"],
                params["org"],
                params["wgs"],
                params["users"],
                params["devices"],
                params["principals"],
                parsed.kind,
            ),
        )
    connection.execute(f"ANALYZE {SELECTIONS}")


def _check_one_state(connection: Connection, files: Sequence[ExportFile], tables: Mapping[str, Table]) -> None:
    """No audited change and no unaudited deletion of a row several files hold lies between the exports of the files
    (decision DR-01 5), else `conflict`:

    - equal platform-log and audit heads: every audited change (a revoked role, a deleted record, also of a row only
      one file holds) moves the audit head, so files around such a change disagree;
    - the rows more than one file would hold (hub-wide rows, rows of a principal of several orgs): a row a file
      selects but lacks while an older file (or one of the same moment) holds it was deleted between the exports
      without an audit row (an ended nonce, a removed push subscription), and the merge would bring it back. A row only
      newer files hold was added after the older export and stays. Rules of `OWN_ORG_ROWS` select a row in one file
      only and are not compared; the subqueries of the compared rules are filled once per rule (`_fill_subsets`).

    Not checked here: an unaudited change of a row several files hold keeps the newest export's row in the merge
    (`merged_sql`), its newer value; a row only one file selects has that file's state, also when it was changed or
    deleted without an audit row after that export."""
    if len(files) < 2:
        return  # one file is one state
    heads = {json.dumps([parsed.header["platform_head"], parsed.header["audit_head"]]) for parsed in files}
    if len(heads) > 1:
        raise RestoreFailed("conflict")
    _store_selections(connection, files)
    for rule in RULES:
        if rule.where in OWN_ORG_ROWS:
            continue  # in one file only: the head comparison covers its audited changes
        table = tables[rule.table]
        connection.execute(f"ANALYZE {staging_name(table.name)}")  # temporary tables get no automatic statistics
        selected = _selected_by(rule)
        _fill_subsets(connection, selected)
        if connection.execute(_missing_sql(table, selected)).fetchone() is not None:
            raise RestoreFailed("conflict")


def merge(connection: Connection, files: Sequence[ExportFile], tables: Mapping[str, Table]) -> None:
    """Step `conflict`: no org twice, no audited change and no unaudited deletion of a row several files hold between
    the files (`_check_one_state`), and no two staged rows of one key that the merge refuses (module docstring); the
    merged rows themselves are `merged_sql`."""
    orgs = [parsed.header["org_id"] for parsed in files if parsed.kind != HUB_PART]
    if len(set(orgs)) != len(orgs):
        raise RestoreFailed("file:duplicate_org")
    _check_one_state(connection, files, tables)
    for rule in RULES:
        table = tables[rule.table]
        keys = ", ".join(_key_expressions(table))
        repeated = f"SELECT 1 FROM {staging_name(table.name)} GROUP BY {keys} HAVING count(*) > 1 LIMIT 1"
        if connection.execute(repeated).fetchone() is None:
            continue  # every key once: nothing to merge (the cheap check reads only the keys)
        if connection.execute(_conflict_sql(table, append_only=rule.append_only)).fetchone() is not None:
            raise RestoreFailed("conflict")


def _sizes(cursor: psycopg.ServerCursor[Any]) -> Iterator[int]:
    while found := cursor.fetchmany(SIZE_ROWS):
        for (size,) in found:
            yield int(size)


def merged_rows(connection: Connection, table: Table) -> Iterator[Row]:
    """The merged rows of one table as encoded rows (the forms of the export file), in primary-key order, read in
    blocks bounded by bytes (`agent_hub.db.blocks`): a size cursor and a row cursor over the same ordered query."""
    query = merged_sql(table)
    size = size_sql([(_quoted(column.name), column.data_type) for column in table.columns])
    with (
        connection.cursor(name=f"restore_size_{table.name}") as sizes,
        connection.cursor(name=f"restore_{table.name}") as cursor,
    ):
        sizes.execute(f"SELECT {size} FROM ({query}) m")
        cursor.execute(query)
        for count in blocks(_sizes(sizes), max_rows=READ_ROWS, max_bytes=READ_BYTES):
            for record in cursor.fetchmany(count):
                yield encode_row(table, record)


# --- verification ----------------------------------------------------------------------------------------------------


def verify_platform(rows: Sequence[Row], root_key: bytes) -> PlatformState | None:
    """The platform log: stored hashes, `seq` of each row, the whole chain against the root key."""
    if not rows:
        return None
    entries = [json.loads(row["entry_text"]) for row in rows]
    for row, entry in zip(rows, entries, strict=True):
        body = entry.get("body") if isinstance(entry, dict) else None
        if not isinstance(body, dict) or body.get("seq") != row["seq"] or row["entry_hash"] != entry_hash(entry):
            raise _verify_failed("platform_log")
    try:
        return verify_platform_log(entries, b64u_encode(root_key)).state
    except CryptoError:
        raise _verify_failed("platform_log") from None


def verify_org(
    org: Row, rows: Sequence[Row], founders: Mapping[str, str], platform: PlatformState | None
) -> VerifiedLog:
    """One membership log: stored hashes and `seq`, L1-L8 against the founder's registered key, the org's head."""
    entries = [json.loads(row["entry_text"]) for row in rows]
    for row, entry in zip(rows, entries, strict=True):
        body = entry.get("body") if isinstance(entry, dict) else None
        if not isinstance(body, dict) or body.get("seq") != row["seq"] or row["entry_hash"] != entry_hash(entry):
            raise _verify_failed("membership_log")
    founder = founders.get(org["created_by"])
    if founder is None:
        raise _verify_failed("founder")
    try:
        log = verify_log(entries, founder, platform=platform)
    except CryptoError:
        raise _verify_failed("membership_log") from None
    if (log.head.seq, log.head.hash) != (org["log_head_seq"], org["log_head_hash"]):
        raise _verify_failed("org_head")
    return log


def _expected_columns(header: Mapping[str, Any], ct: bytes) -> dict[str, object]:
    scope = header["scope"]
    return {
        "id": header["id"],
        "scope": scope,
        "scope_id": header["scope_id"],
        "org_id": header["org"],
        "wg_id": header["scope_id"] if scope == "wg" else header["wg"] or None,
        "task_id": header["task"] or None,
        "session_id": header["session"] or None,
        "author_id": header["author"],
        "kind": header["kind"],
        "ref": header["ref"],
        "epoch": header["epoch"],
        "lh": header["lh"],
        "size": len(ct),
    }


def verify_event(row: Row, logs: Mapping[str, VerifiedLog]) -> None:
    """One event: canonical header, extracted columns, the author's signature at the org's log."""
    try:
        header = json.loads(row["header_text"])
        if not isinstance(header, dict) or canonical(header).decode("ascii") != row["header_text"]:
            raise _verify_failed("event_header")
        log = logs[str(header.get("org"))]
        author = log.state.principals[str(header.get("author"))]
        ct = cast(bytes, b64url_decode(row["ct"]))
        event = {"header": header, "ct": row["ct"], "sig": row["sig"]}
        event_format.verify_event(event, cast(bytes, b64url_decode(author.sig)))
    except (CryptoError, KeyError, ValueError, TypeError):
        raise _verify_failed("event") from None
    expected = _expected_columns(header, ct)
    if any(row[name] != value for name, value in expected.items()) or header["lh"] > log.head.seq:
        raise _verify_failed("event_columns")
    if row["author_kind"] != author.kind or row["ts"] != header["ts"][:-1] + "000Z":
        raise _verify_failed("event_columns")


def _xor_through(head: int) -> int:
    """The XOR of every integer from 1 to `head`."""
    return (head, 1, head + 1, 0)[head % 4]


def verify_events(
    rows: Iterable[Row], heads: Sequence[Row], logs: Mapping[str, VerifiedLog], pruned: Iterable[Row] = ()
) -> None:
    """Every event (in primary-key order), and `scope_seq` from 1 per scope up to the scope head without a gap but
    those the terminal cleanup accounted for (HOT-37, `hub.event_pruned`): per scope the kept events and the pruned
    count make up the head, and the XOR of the kept seqs and the pruned XOR is the XOR of 1 to the head. The
    event-contents cleanup (class `event-contents-2026-12`, ADR-111 addendum 2026-12-15 on event contents) and the
    browser cleanup account in the same rows, so their gaps are checked the same way. Holds one event and a few
    counters per scope."""
    counts: dict[str, int] = {}
    xors: dict[str, int] = {}
    last: dict[str, int] = {}
    for row in rows:
        verify_event(row, logs)
        scope_id, seq = row["scope_id"], row["scope_seq"]
        if seq <= last.get(scope_id, 0):
            raise _verify_failed("scope_seq")
        last[scope_id] = seq
        counts[scope_id] = counts.get(scope_id, 0) + 1
        xors[scope_id] = xors.get(scope_id, 0) ^ seq
    accounted: set[str] = set()
    for row in pruned:
        scope_id = row["scope_id"]
        accounted.add(scope_id)
        counts[scope_id] = counts.get(scope_id, 0) + row["events"]
        xors[scope_id] = xors.get(scope_id, 0) ^ row["seq_xor"]
    stored = {row["scope_id"]: row["seq"] for row in heads}
    for scope_id, count in counts.items():
        head, newest = stored.get(scope_id), last.get(scope_id, 0)
        if scope_id not in accounted and newest != count:
            raise _verify_failed("scope_seq")  # a gap nothing accounts for
        if head != count or newest > head:
            raise _verify_failed("scope_head")
        if xors[scope_id] != _xor_through(head):
            raise _verify_failed("scope_seq")
    if any(counts.get(scope_id, 0) != seq for scope_id, seq in stored.items()):
        raise _verify_failed("scope_head")


def _uuid(value: object) -> UUID | None:
    return None if value is None else UUID(cast(str, value))


def _time(value: object) -> datetime:
    return datetime.strptime(cast(str, value), "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)


def stored_audit(row: Row) -> StoredAudit:
    """An encoded audit row as the chain verifier reads it."""
    audit = AuditRow(
        at=_time(row["at"]),
        actor_kind=row["actor_kind"],
        action=row["action"],
        result=row["result"],
        actor_id=_uuid(row["actor_id"]),
        org_id=_uuid(row["org_id"]),
        wg_id=_uuid(row["wg_id"]),
        task_id=_uuid(row["task_id"]),
        session_id=_uuid(row["session_id"]),
        device_id=_uuid(row["device_id"]),
        target_kind=row["target_kind"],
        target_id=row["target_id"],
        detail=row["detail"],
        event_id=_uuid(row["event_id"]),
        agent_id=_uuid(row["agent_id"]),
        on_behalf_of=_uuid(row["on_behalf_of"]),
    )
    return StoredAudit(seq=row["seq"], row=audit, prev_hash=row["prev_hash"], hash=row["hash"])


def stored_anchor(row: Row) -> AuditAnchor:
    """An encoded row of `hub.audit_anchor` as the verifier reads it."""
    return AuditAnchor(
        seq=row["seq"],
        hash=row["hash"],
        kept=row["kept"],
        kept_digest=row["kept_digest"],
        removed=row["removed"],
        removed_first=row["removed_first"],
        removed_last=row["removed_last"],
        session_reads_before=_time(row["session_reads_before"]),
        device_reads_before=_time(row["device_reads_before"]),
        hub_key_id=row["hub_key_id"],
        published_at=_time(row["published_at"]),
        signature=cast(bytes, b64url_decode(row["signature"])),
    )


def verify_audit(
    rows: Iterable[Row],
    checkpoints: Sequence[Row],
    hub_key_id: str,
    public_key: bytes,
    anchors: Sequence[Row] = (),
) -> None:
    """The whole audit chain from `seq` 1 (rows in `seq` order, one at a time) - from the signed anchor on without a
    gap and before it as the anchor sealed it, when the audit has one (`agent_hub.audit.anchor.verify_anchored`, ADR-063
    addendum of 2026-12-15) - and every checkpoint against the hub key and the hash of its audit row (only the hashes
    at the checkpoints' `seq` are kept); a checkpoint whose row the anchor's removal took is checked by its signature
    alone."""
    if len(anchors) > 1:
        raise _verify_failed("audit_anchor")
    anchor = stored_anchor(anchors[0]) if anchors else None
    if anchor is not None and not anchor_valid(anchor, hub_key_id, public_key):
        raise _verify_failed("audit_anchor")
    wanted = {row["seq"] for row in checkpoints}
    hashes: dict[object, object] = {}

    def chain() -> Iterator[StoredAudit]:
        for row in rows:
            if row["seq"] in wanted:
                hashes[row["seq"]] = row["hash"]
            yield stored_audit(row)

    if not verify_anchored(chain(), anchor).ok:
        raise _verify_failed("audit_chain")
    for row in checkpoints:
        checkpoint = AuditCheckpoint(
            hub_key_id=row["hub_key_id"],
            seq=row["seq"],
            hash=row["hash"],
            published_at=_time(row["published_at"]),
            signature=cast(bytes, b64url_decode(row["signature"])),
        )
        stored = hashes.get(row["seq"])
        if (
            row["hub_key_id"] != hub_key_id
            or (stored != row["hash"] if stored is not None else not removed_by(anchor, row["seq"]))
            or not checkpoint_signature_valid(public_key, checkpoint)
        ):
            raise _verify_failed("checkpoint")


def verify(connection: Connection, tables: Mapping[str, Table], config: HubConfig) -> None:
    """Step `verify` over the merged rows (module docstring): the small logs are read whole, events and audit stream."""

    def rows(name: str) -> Iterator[Row]:
        return merged_rows(connection, tables[name])

    platform = verify_platform(list(rows("platform_entry")), config.platform_root_key)
    founders = {row["user_id"]: row["sig_pub"] for row in rows("user_identity")}
    entries: dict[str, list[Row]] = {}
    for row in rows("membership_entry"):
        entries.setdefault(row["org_id"], []).append(row)
    logs = {org["id"]: verify_org(org, entries.get(org["id"], []), founders, platform) for org in rows("org")}
    if set(entries) - set(logs):
        raise _verify_failed("membership_log")
    verify_events(rows("event"), list(rows("scope_head")), logs, list(rows("event_pruned")))
    signer = config.signer()
    verify_audit(
        rows("audit"), list(rows("audit_checkpoint")), signer.key_id, signer.public_key, list(rows("audit_anchor"))
    )


# --- the database ----------------------------------------------------------------------------------------------------


def owner_string(environ: Mapping[str, str]) -> ConnectionString:
    """The owner's connection string: another role of the database of `AGENT_HUB_DATABASE` (step `config`)."""
    try:
        owner = read_connection_string(environ, OWNER_VARIABLE)
        writer = read_connection_string(environ, WRITER_VARIABLE)
    except ConnectionStringError:
        raise RestoreFailed("config") from None
    same_database = (owner.host, owner.port, owner.database) == (writer.host, writer.port, writer.database)
    if owner.role == writer.role or not same_database:
        raise RestoreFailed("config")
    return owner


def _check_owner(connection: Connection, role: str) -> None:
    record = connection.execute(_OWNER_CHECK, (role,)).fetchone()
    if record is None or not record[0] or record[1] or not record[2]:
        raise RestoreFailed("owner")


def _lock(connection: Connection, lock_timeout_ms: int) -> None:
    connection.execute("SELECT pg_catalog.set_config('lock_timeout', %s, true)", (f"{lock_timeout_ms}ms",))
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (MIGRATE_LOCK,))
    for fold, _statement, _changes in COUNTS:  # before the tables, as the folds themselves take them
        connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(%s, 0))", (fold,))
    names = sorted(schema_tables(connection))
    connection.execute("LOCK TABLE " + ", ".join(f"hub.{name}" for name in names) + " IN ACCESS EXCLUSIVE MODE")
    # alone on the database now: the claims' trigger takes no lock per task (migration 20261214231556_core_pull_claimed)
    connection.execute("SELECT pg_catalog.set_config('agent_hub.restoring', 'on', true)")


def _check_schema(connection: Connection, files: Sequence[ExportFile]) -> None:
    """Every file names the target's applied migrations, by checksum in version order. A file may also lack
    `ARCHIVES_RESTORED_BY` alone: written while the drop of #1133 stood (DEV, STG), it holds no row of the six archives
    that migration creates again and is the target's schema otherwise (ADR-111 addendum 2026-12-14)."""
    rows = connection.execute("SELECT version, name, checksum FROM hub.schema_version ORDER BY version").fetchall()
    applied = [str(checksum) for _version, _name, checksum in rows]
    before = [
        str(checksum) for version, name, checksum in rows if stem_of(int(version), str(name)) != ARCHIVES_RESTORED_BY
    ]
    for parsed in files:
        schema = parsed.header["schema"]
        if schema == applied or (before != applied and schema == before):
            continue
        raise RestoreFailed("schema")


def _check_empty(connection: Connection) -> None:
    seeded = {rule.table for rule in RULES if rule.seeded} | EXCLUDED_SEEDED
    for name in sorted((set(RULE_BY_TABLE) | set(EXCLUDED)) - seeded - {"schema_version"}):
        record = connection.execute(f"SELECT EXISTS (SELECT 1 FROM hub.{name})").fetchone()
        if cast(tuple[bool], record)[0]:
            raise RestoreFailed("not_empty")


def identity_columns(connection: Connection, name: str) -> list[str]:
    """The columns of a hub table the database numbers itself (`GENERATED ALWAYS AS IDENTITY`: the order of removal of
    an archive, rule E-66)."""
    rows = connection.execute(
        "SELECT attname::text FROM pg_catalog.pg_attribute WHERE attrelid = %s::regclass AND attidentity = 'a'"
        " ORDER BY attnum",
        (f"hub.{name}",),
    ).fetchall()
    return [str(row[0]) for row in rows]


def sequence_columns(connection: Connection, name: str) -> list[str]:
    """The columns of a hub table whose values a sequence gives: the identity columns (`identity_columns`) and a
    `bigserial` column (the ID of `relay_key`). After the insert each sequence continues after the highest value."""
    rows = connection.execute(
        "SELECT attname::text FROM pg_catalog.pg_attribute WHERE attrelid = %s::regclass AND attnum > 0"
        " AND NOT attisdropped AND pg_catalog.pg_get_serial_sequence(%s, attname::text) IS NOT NULL ORDER BY attnum",
        (f"hub.{name}", f"hub.{name}"),
    ).fetchall()
    return [str(row[0]) for row in rows]


TURNS = {"covered_pull": ("generation", "hub.covered_turn")}
"""The tables with a column that keeps turns of a sequence of its own, which no column owns: the column and the
sequence. `covered_pull.generation` is compared with a later turn of `hub.covered_turn` (`agent_hub.pulls.covered`,
ADR-4518 section 5), so a sequence that began at 1 again would give marks and generations below the restored ones."""


def insert(connection: Connection, tables: Mapping[str, Table]) -> int:
    """Insert the merged rows in the order of `RULES`, each table in primary-key order, inside the database; the
    number of rows. A numbered column keeps the exported numbers, and its sequence continues after the highest; so
    does a sequence of turns a column keeps (`TURNS`)."""
    count = 0
    for rule in RULES:
        table = tables[rule.table]
        if rule.seeded:  # the seeded rows give way to exported ones, if the files hold any
            connection.execute(f"DELETE FROM hub.{table.name} WHERE EXISTS (SELECT 1 FROM {staging_name(table.name)})")
        columns = ", ".join(_quoted(name) for name in table.names)
        numbered = identity_columns(connection, table.name)
        overriding = " OVERRIDING SYSTEM VALUE" if numbered else ""
        cursor = connection.execute(
            f"INSERT INTO hub.{table.name} ({columns}){overriding} SELECT {columns} FROM ({merged_sql(table)}) m"
        )
        count += max(cursor.rowcount, 0)
        for column in sequence_columns(connection, table.name):
            connection.execute(
                f"SELECT pg_catalog.setval(pg_catalog.pg_get_serial_sequence(%s, %s), m) FROM"
                f" (SELECT max({_quoted(column)}) AS m FROM hub.{table.name}) AS highest WHERE m IS NOT NULL",
                (f"hub.{table.name}", column),
            )
        if table.name in TURNS:
            column, sequence = TURNS[table.name]
            connection.execute(
                f"SELECT pg_catalog.setval(%s::regclass, m) FROM"
                f" (SELECT max({_quoted(column)}) AS m FROM hub.{table.name}) AS highest WHERE m > 0",
                (sequence,),
            )
    return count


def fill_counts(connection: Connection) -> None:
    """Step `counts`: every fold of `COUNTS` once over all rows; the tables of the changes, empty then, give their pages
    back, so no read walks the rows the restore's triggers wrote there."""
    for _fold, statement, changes in COUNTS:
        connection.execute(statement)
        if changes is not None:
            connection.execute(f"TRUNCATE hub.{changes}")


def settle(connection: Connection) -> None:
    """Vacuum and analyse the tables of `SETTLED` (module docstring), outside of a transaction; `PARALLEL 0`, since a
    container's shared memory can be too small for a parallel vacuum."""
    for name in SETTLED:
        connection.execute(f"VACUUM (ANALYZE, PARALLEL 0) hub.{name}")


class _Steps:
    """The name of the running step, for the refusal of an unexpected error (never its message)."""

    def __init__(self) -> None:
        self.name = "owner"

    def run(self, name: str, action: Callable[[], Any]) -> Any:
        self.name = name
        return action()


def _read_files(connection: Connection, sources: Sequence[Source], tables: Mapping[str, Table]) -> list[ExportFile]:
    create_staging(connection, tables)
    files = [read_file(connection, source, index, tables) for index, source in enumerate(sources)]
    check_parts(files)
    return files


def restore(
    connection: Connection,
    owner_role: str,
    contents: Sequence[Source],
    config: HubConfig,
    *,
    lock_timeout_ms: int = LOCK_TIMEOUT_MS,
) -> int:
    """Steps `owner` to `counts` in one transaction of the owner's connection; the number of rows restored.
    `contents` are the export files, as bytes or as paths (streamed, module docstring)."""
    steps = _Steps()
    signer = config.signer()
    try:
        with connection.transaction():
            steps.run("owner", lambda: _check_owner(connection, owner_role))
            steps.run("lock", lambda: _lock(connection, lock_timeout_ms))
            tables = {table.name: table for table in steps.run("schema", lambda: export_tables(connection))}
            files = steps.run("file", lambda: _read_files(connection, contents, tables))
            steps.run("signature", lambda: check_signatures(files, signer.key_id, signer.public_key))
            steps.run("schema", lambda: _check_schema(connection, files))
            steps.run("not_empty", lambda: _check_empty(connection))
            steps.run("conflict", lambda: merge(connection, files, tables))
            steps.run("verify", lambda: verify(connection, tables, config))
            count = cast(int, steps.run("insert", lambda: insert(connection, tables)))
            result = steps.run(
                "projections", lambda: rebuild.compare(connection, config, rebuild.mutable_tables(connection))
            )
            if result.differences:
                raise RestoreFailed("projections")
            steps.run("counts", lambda: fill_counts(connection))
    except RestoreFailed:
        raise
    except psycopg.errors.LockNotAvailable:
        raise RestoreFailed("lock") from None
    except Exception:
        # Never the exception itself: a database message or a malformed value could be printed.
        raise RestoreFailed(steps.name) from None
    return count
