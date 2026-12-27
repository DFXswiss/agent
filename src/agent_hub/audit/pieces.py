"""The audit of the accepted pieces of an object (ADR-063 section 1, amendment of 2026-12-25; ADR-1191).

An upload sends its object in pieces, one request each (`agent_hub.audit.readwait.PIECE_ROUTES`: a checkpoint of a
session, a file attached to a prompt). Their audit is one row `request.write` per object, actor and window that names
every accepted position, not one row per position.

**Where the positions are until then**: in `hub.audit_piece_window` (migration `20261225101500_audit_piece_window`), one
row per open window. `record` adds a piece in the very transaction that stores it, with one statement and without the
global audit lock, so a piece is recorded exactly when it is stored and nothing of it is only in a process's memory. The
route then declares its audit deferred (`agent_hub.audit.recorder.deferred`) and the write log adds no row of its own.
A refused piece is not here: its transaction is rolled back, and the write log writes it a row of its own with its
position (`agent_hub.http.writelog`).

**Who writes the row, and when**:

* the commit of the object, in its own transaction, before its own row (`due_at_commit`);
* else a sweep of the read log (`agent_hub.http.readlog`, every 5 s in every hub process, `write_ended`), once the
  window is `window` seconds old (300) - an upload that is never committed, or an identical piece sent again after the
  commit. The sweep takes the audit lock only when it is free; while another transaction holds it, the row is stored in
  `hub.audit_read_wait` in the same transaction that marks the window written, and a later pass appends it.

A window whose positions form `MAX_PARTS` separate ranges, or that has as many repeated positions, ends early: its row
is written by the next sweep and the next piece opens another window, so the texts of a row always fit an audit detail.

**An object ID that comes again**: the sender chooses the ID, and once an object is removed (a pruned checkpoint, an
expired upload) the hub takes another one under the same ID. The first piece of an object (`record` with `first`) ends
every window an earlier object of its ID left open, so a row never names pieces of two objects, one's session for the
other's pieces, or other content as a repeat. The next commit under the ID or the next sweep writes the ended window.

**A stop of the hub** between a piece and its row loses nothing: the window is committed, and the next sweep of any hub
process writes it once it is over. A stop writes no row early, because nothing has to be saved from memory.

**A sweep that fails** leaves the windows that are over unwritten. `GET /v1/orgs/{org}/audit/verify` counts them in
`reads_waiting` beside the rows of `hub.audit_read_wait` (`unwritten`), so it never says that nothing waits meanwhile.

The row: `at` the time of the earliest request, whatever order they were stored in, the actor, device and agent of the
pieces, the object as target, its organization and workgroup and, for a checkpoint, task and session, and the detail
`{method, route, status, code, pieces, positions, requests, until, repeated?}`: how many different positions, which
(`0-15,17`), how many requests, the time of the latest one, and per position sent again how often (`3x2`: position 3
came two more times).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, LiteralString
from uuid import UUID

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.audit import readwait, recorder
from agent_hub.audit.chain import ACTING_AGENT, AuditRow, DetailValue, prepare, try_append_audits
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction

Connection = psycopg.Connection[Any]
CHECKPOINT = "/v1/device/contexts/{object}/chunks/{index}"
ATTACHMENT = "/v1/workgroups/{wg}/attachments/{object}/chunks/{index}"
MAX_PARTS = 16
"""The separate ranges and the repeated positions of a window at most: 16 of `999998-999999` and 16 of `999999x9999999`
fit the 256 characters of a detail text (`agent_hub.audit.chain.MAX_DETAIL_TEXT`)."""
BATCH = readwait.BATCH
"""Windows written per transaction at most, so the audit lock is held for one short insert (ADR-1191)."""

_RECORD: LiteralString = (
    "INSERT INTO hub.audit_piece_window AS w (route, object_id, actor_id, actor_kind, org_id, wg_id, task_id,"
    " session_id, device_id, agent_id, opened_at, last_at, positions, requests, repeated)"
    " VALUES (%(route)s, %(object_id)s, %(actor_id)s, %(actor_kind)s, %(org_id)s, %(wg_id)s, %(task_id)s,"
    " %(session_id)s, %(device_id)s, %(agent_id)s, %(at)s, %(at)s,"
    " int4multirange(int4range(%(index)s, %(index)s, '[]'))::text, 1, '{}'::jsonb)"
    " ON CONFLICT (object_id, route, actor_id, agent_id) WHERE ended_at IS NULL DO UPDATE SET"
    " opened_at = least(w.opened_at, excluded.opened_at), last_at = greatest(w.last_at, excluded.last_at),"
    " requests = w.requests + 1,"
    " positions = (w.positions::int4multirange + excluded.positions::int4multirange)::text,"
    " repeated = CASE WHEN w.positions::int4multirange @> %(index)s::int THEN w.repeated || jsonb_build_object("
    "%(index)s::text, coalesce((w.repeated->>%(index)s::text)::int, 0) + 1) ELSE w.repeated END,"
    " ended_at = CASE WHEN (SELECT count(*) FROM unnest(w.positions::int4multirange"
    " + excluded.positions::int4multirange)) >= %(parts)s"
    " OR (w.positions::int4multirange @> %(index)s::int AND NOT w.repeated ? %(index)s::text"
    " AND (SELECT count(*) FROM jsonb_object_keys(w.repeated)) + 1 >= %(parts)s) THEN excluded.last_at END"
)
"""The piece joins the open window of its object and actor or opens it, in one statement; two pieces of one window at
once wait for each other's transaction only, as they do for the row of their object. A request's time is taken before
that wait, so the one that is stored first need not be the earlier one: the window keeps the earliest and the latest."""
_END_EARLIER: LiteralString = (
    "UPDATE hub.audit_piece_window SET ended_at = %s WHERE object_id = %s AND route = %s AND ended_at IS NULL"
)
"""At most one open window per actor and agent of the earlier object, found by the unique index of the open windows."""
_COLUMNS: LiteralString = (
    "id, route, object_id, actor_id, actor_kind, org_id, wg_id, task_id, session_id, device_id, agent_id, opened_at,"
    " last_at, requests, repeated, ARRAY(SELECT lower(r) FROM unnest(positions::int4multirange) r ORDER BY r),"
    " ARRAY(SELECT upper(r) - 1 FROM unnest(positions::int4multirange) r ORDER BY r)"
)
_OF_OBJECT: LiteralString = (
    f"SELECT {_COLUMNS} FROM hub.audit_piece_window WHERE object_id = %s AND route = %s AND written_at IS NULL"
    " AND agent_id IS NOT DISTINCT FROM %s FOR UPDATE"
)
_IS_OVER: LiteralString = "written_at IS NULL AND (ended_at IS NOT NULL OR opened_at <= %s)"
"""A window that is over and whose row is not written: what a sweep takes (`_OVER`) and `unwritten` counts."""
_OVER: LiteralString = f"SELECT {_COLUMNS} FROM hub.audit_piece_window WHERE {_IS_OVER} LIMIT %s FOR UPDATE SKIP LOCKED"
"""The windows that are over. One another transaction holds (a piece, the commit, another process's sweep) is left to
the next sweep, so nothing waits here."""
_UNWRITTEN: LiteralString = (
    f"SELECT count(*), min(opened_at) FROM (SELECT opened_at FROM hub.audit_piece_window WHERE {_IS_OVER} LIMIT %s) w"
)
_WRITTEN: LiteralString = (
    "UPDATE hub.audit_piece_window SET ended_at = coalesce(ended_at, %(now)s), written_at = %(now)s"
    " WHERE id = ANY(%(ids)s)"
)


@dataclass(frozen=True)
class Upload:
    """The object a piece belongs to and who sends it."""

    route: str
    object_id: UUID
    actor_kind: str
    actor_id: UUID
    org_id: UUID
    wg_id: UUID
    task_id: UUID | None = None
    session_id: UUID | None = None
    device_id: UUID | None = None


def record(connection: Connection, upload: Upload, index: int, at: datetime, *, first: bool = False) -> None:
    """Record the accepted piece `index` in the transaction that stores it (module docstring), also one stored before
    (a repeat). Called last in that transaction: a piece refused after it would be rolled back with it. `first`: the
    object held no piece before this one, so a window open under its ID is an earlier object's and ends here. The caller
    holds the row of the object, so no other piece is first at the same time."""
    if first:
        connection.execute(_END_EARLIER, (at, upload.object_id, upload.route))
    connection.execute(
        _RECORD,
        {
            "route": upload.route,
            "object_id": upload.object_id,
            "actor_id": upload.actor_id,
            "actor_kind": upload.actor_kind,
            "org_id": upload.org_id,
            "wg_id": upload.wg_id,
            "task_id": upload.task_id,
            "session_id": upload.session_id,
            "device_id": upload.device_id,
            "agent_id": ACTING_AGENT.get(),
            "at": at,
            "index": index,
            "parts": MAX_PARTS,
        },
    )
    recorder.deferred()


def ranges(first: Sequence[int], last: Sequence[int]) -> str:
    """The positions of a window as text: `0-15,17`."""
    return ",".join(str(low) if low == high else f"{low}-{high}" for low, high in zip(first, last, strict=True))


def _repeated(counts: Mapping[str, int]) -> str:
    """The positions sent again and how often, by position: `3x2,7x1`."""
    return ",".join(f"{index}x{counts[index]}" for index in sorted(counts, key=int))


def _row(record: Sequence[Any]) -> AuditRow:
    """The audit row of a window (module docstring)."""
    first, last, repeated = record[15], record[16], record[14]
    detail: dict[str, DetailValue] = {
        "method": "PUT",
        "route": record[1],
        "status": 200,
        "code": "ok",
        "pieces": sum(high - low + 1 for low, high in zip(first, last, strict=True)),
        "positions": ranges(first, last),
        "requests": int(record[13]),
        "until": format_time(record[12]),
    }
    if repeated:
        detail["repeated"] = _repeated(repeated)
    return AuditRow(
        at=record[11],
        actor_kind=record[4],
        actor_id=record[3],
        action="request.write",
        result="ok",
        org_id=record[5],
        wg_id=record[6],
        task_id=record[7],
        session_id=record[8],
        device_id=record[9],
        agent_id=record[10],
        target_kind="object",
        target_id=str(record[2]),
        detail=detail,
    )


def _take(connection: Connection, records: Sequence[Sequence[Any]], now: datetime) -> list[AuditRow]:
    """Mark the windows `records` written and answer their audit rows, the oldest window first."""
    if not records:
        return []
    ordered = sorted(records, key=lambda record: int(record[0]))
    connection.execute(_WRITTEN, {"now": now, "ids": [record[0] for record in ordered]})
    return [_row(record) for record in ordered]


def due_at_commit(connection: Connection, route: str, object_id: UUID, now: datetime) -> list[AuditRow]:
    """The audit rows of the windows of an object that is committed now, which the caller appends in the same
    transaction right before its own row (`append_audits`): the windows are marked written here, so either both commit
    or neither. The caller holds the row of the object, for which every piece waits, so no piece of it is under way.
    That holds for the pieces of `route` alone: a checkpoint and an attachment may have the same ID.
    The windows of another agent than the acting one are left to the sweep: `append_audits` names the acting agent in a
    row that names none (`agent_hub.audit.chain`)."""
    return _take(connection, connection.execute(_OF_OBJECT, (object_id, route, ACTING_AGENT.get())).fetchall(), now)


def unwritten(connection: Connection, opened_by: datetime | None, limit: int) -> tuple[int, datetime | None]:
    """How many windows are over and have no audit row yet, counted up to `limit`, and the time of the earliest request
    of those counted, which their row will name as `at` (None without one): those that ended early and those opened at
    or before `opened_by` (None: the former alone). A sweep that fails leaves them so; an open window is not over.
    With more of them than `limit` an earlier request may lie beyond those counted: no index orders the windows by
    `opened_at`, so the earliest of all would need a read of every one of them."""
    found = connection.execute(_UNWRITTEN, (opened_by, limit)).fetchone()
    assert found is not None
    return int(found[0]), found[1]


def write_ended(pool: ConnectionPool[Connection], *, now: datetime, window: float) -> int:
    """Write the audit rows of the windows that are over at `now` (`window` seconds old, or ended early), at most
    `BATCH` per transaction: appended to the chain while the audit lock is free, else stored in `hub.audit_read_wait`
    to wait for their place; the number written. The window is marked in the same transaction, so its row is written
    exactly once, by one process. Nothing here waits for a lock."""
    written = 0
    while True:
        with transaction(pool) as connection:
            records = connection.execute(_OVER, (now - timedelta(seconds=window), BATCH)).fetchall()
            rows = _take(connection, records, now)
            if rows and try_append_audits(connection, rows) is None:
                for row in rows:
                    readwait.store(connection, prepare(row))
        written += len(rows)
        if len(rows) < BATCH:
            return written
