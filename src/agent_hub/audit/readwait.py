"""The reads that wait for their place in the audit chain (ADR-063 section 3, amendment of 2026-12-18; ADR-1191).

The first read of a read-log key is recorded before its answer leaves the hub (`agent_hub.http.readlog`). It is
appended to the chain at once when the global audit lock is free (`agent_hub.audit.chain.try_append_audits`). While
another transaction holds that lock - a writer of the chain may hold it until its commit, in production up to 3.6 s
on 2026-12-18 - the read does not wait for it: its prepared row (`chain.prepare`, the acting agent and the placement
already filled in) is stored in `hub.audit_read_wait` in the read's own transaction, which commits before the answer
leaves. So no read leaves without a committed record, and no read waits for a writer of the chain.

`chain` appends waiting rows to the chain under the audit lock, oldest `id` first, at most `BATCH` per pass, and sets
each row's `chained_seq` once (the hub never deletes a row of the table, E-66). The read log's sweeper runs
`chain_all` without `wait` every `agent_hub.http.readlog.SWEEP_SECONDS` in every hub process: pass after pass while the
lock is free, each taking it only when a row waits (`_WAITING`, a read of the waiting rows by an index) and then with
`pg_try_advisory_xact_lock`, so no request and no pass of a regular sweep waits for it, and the backlog does not grow
while the lock is free (the sweep's `audit.repeat` rows are appended the same way, `agent_hub.http.readlog`). The
read log's final flush at a stop and a sweep with more waiting windows than the read log's bound run `chain_all` with
`wait=True` instead: passes that go on until every row that waited when they began is appended (`upto`), so they end
also while new reads keep waiting - background work, never a request (`agent_hub.http.readlog`). Such a pass first
tries the lock again after short pauses of its thread (`Attempts`), in a transaction of its own each time, so a writer
of the chain that asks for the lock meanwhile gets it before the pass. A try alone can starve: PostgreSQL hands a
released advisory lock straight to a transaction that waits for it, so while writers queue back to back no try ever
finds it free. After `QUEUE_AFTER_MISSES` misses each attempt therefore takes its place in the queue for at most
`QUEUE_LOCK_TIMEOUT_MS` (`lock`, a `lock_timeout` of the transaction; a statement far below 100 ms, ADR-1191 sections
2 and 3) and tries again when that ends, so the pass gets its turn in the queue's order, and a writer that comes while
it waits waits at most that long plus the pass's one bounded batch. Because the rows are read after the lock is held,
two processes never append the same row. A row stored by a process that stopped is appended by any other or the next
one.

A pass reads only the rows whose action this release knows (`_READ_ACTIONS`), and checks each again before it appends
it (`validate_row`, the check of every append). A row of an action this release does not know - stored by a newer
release, before a rollback - stays waiting for a release that knows it; a row whose form this release does not accept
is logged, stays waiting and is left out of this process's later passes (`_skipped`), so neither holds up the rows
after it and nothing is marked for good.

A chained row is the very row the read would have appended at once (`at` the time of the read, the same IDs and
detail); only its place in the chain is later, after rows of writers that committed meanwhile.

`status` is what `GET /v1/orgs/{org}/audit/verify` tells of these rows (`agent_hub.audit.verification`): how many wait
and since when.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator, Sequence
from typing import Any, LiteralString

import psycopg
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from agent_hub.audit.actions import AUDIT_ACTIONS
from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, AuditRowInvalid, append_audits, validate_row
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction

LOG = logging.getLogger("agent_hub.readlog")
Connection = psycopg.Connection[Any]
BATCH = 200
"""Rows appended per pass at most, so the pass's statements stay short (ADR-1191); the rest follow in the next."""
FOUND_BATCH = 1000
"""Ids `chained` asks for per statement (`_FOUND`, by the primary key)."""
RETRY_FIRST_SECONDS = 0.002
RETRY_MAX_SECONDS = 0.05
"""The pauses of a pass that must go on while another transaction holds the audit lock (`delays`): the first one,
doubled after each miss up to the last. Each try is a `pg_try_advisory_xact_lock` that answers at once."""
QUEUE_AFTER_MISSES = 8
"""Misses of the lock (about 0.2 s of tries) after which each attempt waits in the lock's queue (`Attempts.queue`)."""
QUEUE_LOCK_TIMEOUT_MS = 20
"""The longest an attempt waits in the lock's queue (`lock`); then it ends with `LockNotAvailable` and tries again."""
_QUEUE_TIMEOUT: LiteralString = "SET LOCAL lock_timeout = '20ms'"
"""`QUEUE_LOCK_TIMEOUT_MS` as the statement that sets it for the transaction."""
_DEFAULT_TIMEOUT: LiteralString = "SET LOCAL lock_timeout TO DEFAULT"
_TRY: LiteralString = "SELECT pg_catalog.pg_try_advisory_xact_lock(%s)"
_WAIT: LiteralString = "SELECT pg_catalog.pg_advisory_xact_lock(%s)"
LockNotAvailable = psycopg.errors.LockNotAvailable
"""What an attempt in the queue raises when its time there ended (`lock`); its transaction is rolled back."""
_READ_ACTIONS = sorted(action for action in AUDIT_ACTIONS if action.startswith("read."))
"""The read actions this release knows: the only ones its passes read."""
_skipped: set[int] = set()
"""The waiting rows of a known action whose form this process does not accept (module docstring)."""
_skipped_lock = threading.Lock()

_COLUMNS: LiteralString = (
    "at, actor_id, actor_kind, action, result, org_id, wg_id, task_id, session_id, device_id, target_kind,"
    " target_id, detail, event_id, agent_id, on_behalf_of"
)
_STORE: LiteralString = (
    f"INSERT INTO hub.audit_read_wait ({_COLUMNS}) VALUES"
    " (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id"
)
_CHAINABLE: LiteralString = (
    "chained_seq IS NULL AND action = ANY(%(actions)s) AND id <> ALL(%(skipped)s::bigint[]) AND id <= %(upto)s"
)
_NEWEST: LiteralString = "SELECT max(id) FROM hub.audit_read_wait WHERE chained_seq IS NULL"
UNBOUNDED = 2**63 - 1
"""The `upto` of a single pass: every waiting row."""
_WAITING: LiteralString = f"SELECT EXISTS (SELECT 1 FROM hub.audit_read_wait WHERE {_CHAINABLE})"
_OPEN: LiteralString = f"SELECT id, {_COLUMNS} FROM hub.audit_read_wait WHERE {_CHAINABLE} ORDER BY id LIMIT %(batch)s"
_CHAINED: LiteralString = (
    "UPDATE hub.audit_read_wait w SET chained_seq = c.seq FROM unnest(%s::bigint[], %s::bigint[]) AS c(id, seq)"
    " WHERE w.id = c.id AND w.chained_seq IS NULL"
)
_FOUND: LiteralString = (
    "SELECT id, chained_seq FROM hub.audit_read_wait WHERE id = ANY(%s::bigint[]) AND chained_seq IS NOT NULL"
)
STATUS_LIMIT = 10_000
"""Waiting rows `status` counts at most: its statement reads at most one more, so its work does not grow with the
backlog (ADR-1191); `more` tells that more wait."""
_STATUS: LiteralString = (
    "SELECT count(*), min(at) FROM (SELECT at FROM hub.audit_read_wait WHERE chained_seq IS NULL"
    " ORDER BY id LIMIT %s) AS w"
)


def store(connection: Connection, row: AuditRow) -> int:
    """Store a prepared row (`agent_hub.audit.chain.prepare`) in the caller's transaction; its `id`."""
    found = connection.execute(
        _STORE,
        (
            row.at,
            row.actor_id,
            row.actor_kind,
            row.action,
            row.result,
            row.org_id,
            row.wg_id,
            row.task_id,
            row.session_id,
            row.device_id,
            row.target_kind,
            row.target_id,
            Jsonb(dict(row.detail)),
            row.event_id,
            row.agent_id,
            row.on_behalf_of,
        ),
    ).fetchone()
    assert found is not None
    return int(found[0])


def _row(record: Sequence[Any]) -> AuditRow:
    return AuditRow(
        at=record[1],
        actor_id=record[2],
        actor_kind=record[3],
        action=record[4],
        result=record[5],
        org_id=record[6],
        wg_id=record[7],
        task_id=record[8],
        session_id=record[9],
        device_id=record[10],
        target_kind=record[11],
        target_id=record[12],
        detail=record[13],
        event_id=record[14],
        agent_id=record[15],
        on_behalf_of=record[16],
    )


def _accepted(record: Sequence[Any]) -> AuditRow | None:
    """The row of a record, or None when this release does not accept its form (`validate_row`): it is logged and left
    out of this process's later passes."""
    row = _row(record)
    try:
        validate_row(row)
    except AuditRowInvalid as exc:
        LOG.error(
            "read log: the waiting first row %d does not pass this release's check (%s); it waits", record[0], exc
        )
        with _skipped_lock:
            _skipped.add(int(record[0]))
        return None
    return row


def _params(batch: int, upto: int) -> dict[str, Any]:
    with _skipped_lock:
        skipped = sorted(_skipped)
    return {"actions": _READ_ACTIONS, "skipped": skipped, "batch": batch, "upto": upto}


def delays() -> Iterator[float]:
    """The pauses between two tries of the audit lock (`RETRY_FIRST_SECONDS` doubled up to `RETRY_MAX_SECONDS`)."""
    delay = RETRY_FIRST_SECONDS
    while True:
        yield delay
        delay = min(delay * 2, RETRY_MAX_SECONDS)


def pause(seconds: float) -> None:
    """The pause of this thread before the next try of the audit lock (a module function, so a test can count it)."""
    time.sleep(seconds)


class Attempts:
    """The attempts of work that must get the audit lock (module docstring): `queue` once `QUEUE_AFTER_MISSES` tries
    missed it, `missed` counts a miss and pauses."""

    def __init__(self) -> None:
        self.misses = 0
        self._pauses = delays()

    @property
    def queue(self) -> bool:
        return self.misses >= QUEUE_AFTER_MISSES

    def missed(self) -> None:
        self.misses += 1
        pause(next(self._pauses))


def lock(connection: Connection, *, queue: bool) -> bool:
    """Take the audit lock in the caller's transaction: without `queue` only when it is free at once (False
    otherwise); with `queue` by waiting at most `QUEUE_LOCK_TIMEOUT_MS` in its queue (`LockNotAvailable` when that
    ends, which ends the transaction), the transaction's `lock_timeout` set back to its default afterwards."""
    if not queue:
        taken = connection.execute(_TRY, (AUDIT_LOCK,)).fetchone()
        return taken is not None and taken[0] is True
    connection.execute(_QUEUE_TIMEOUT)
    connection.execute(_WAIT, (AUDIT_LOCK,))
    connection.execute(_DEFAULT_TIMEOUT)
    return True


def chain(
    pool: ConnectionPool[Connection], *, wait: bool = False, batch: int = BATCH, upto: int = UNBOUNDED
) -> dict[int, int]:
    """One pass (module docstring) over the waiting rows up to the `id` `upto`: the `id` of every row it appended with
    its chain `seq`; empty when no such row this release can append waits, or, without `wait`, while another
    transaction holds the audit lock (the rows wait for the next pass). With `wait` an attempt that misses the lock is
    followed by another in a new transaction (`Attempts`: tries after pauses, then bounded waits in the lock's queue)
    until one gets it."""
    attempts = Attempts()
    while True:
        try:
            found = _pass(pool, batch=batch, upto=upto, queue=wait and attempts.queue)
        except LockNotAvailable:
            found = None
        if found is not None:
            return found
        if not wait:
            return {}
        attempts.missed()


def _pass(pool: ConnectionPool[Connection], *, batch: int, upto: int, queue: bool) -> dict[int, int] | None:
    """One attempt of a pass (`chain`): None, with nothing appended, while another transaction holds the audit lock
    (`lock` without `queue`); with `queue` it raises `LockNotAvailable` when its wait in the queue ended."""
    with transaction(pool) as connection:
        waiting = connection.execute(_WAITING, _params(batch, upto)).fetchone()
        if waiting is None or not waiting[0]:
            return {}
        if not lock(connection, queue=queue):
            return None
        # read after the lock is held: a row another process appended meanwhile is no longer open
        records = connection.execute(_OPEN, _params(batch, upto)).fetchall()
        appended = [(int(record[0]), row) for record in records if (row := _accepted(record)) is not None]
        if not appended:
            return {}
        stored = append_audits(connection, [row for _ident, row in appended])  # the lock is held: no wait
        ids, seqs = [ident for ident, _row in appended], [item.seq for item in stored]
        connection.execute(_CHAINED, (ids, seqs))
        return dict(zip(ids, seqs, strict=True))


def chain_all(pool: ConnectionPool[Connection], *, wait: bool, batch: int = BATCH) -> dict[int, int]:
    """Passes over the rows that waited when it began (`upto`, the newest of them) until one neither appends a row nor
    leaves a new one out (`_skipped`; with `wait` each tries again until it gets the lock, `chain`): every such row
    this release can append is appended, whatever the backlog and however many rows it cannot, and the passes end also
    while new reads keep waiting."""
    with transaction(pool) as connection:
        newest = connection.execute(_NEWEST).fetchone()
    if newest is None or newest[0] is None:
        return {}
    found: dict[int, int] = {}
    while True:
        with _skipped_lock:
            left_out = len(_skipped)
        passed = chain(pool, wait=wait, batch=batch, upto=int(newest[0]))
        found.update(passed)
        with _skipped_lock:
            more = len(_skipped) > left_out
        if not passed and not more:
            return found


def chained(pool: ConnectionPool[Connection], ids: Sequence[int]) -> dict[int, int]:
    """The chain `seq` of those of `ids` that some pass appended (any process), read `FOUND_BATCH` ids per statement,
    so each statement stays short however many windows of the read log wait (ADR-1191)."""
    found: dict[int, int] = {}
    for start in range(0, len(ids), FOUND_BATCH):
        with transaction(pool) as connection:
            rows = connection.execute(_FOUND, (list(ids[start : start + FOUND_BATCH]),)).fetchall()
        found.update({int(row[0]): int(row[1]) for row in rows})
    return found


def status(connection: Connection) -> dict[str, Any]:
    """`{waiting, more, oldest_at}`: the rows that wait for their place now, counted up to `STATUS_LIMIT` (`more`:
    more wait), and the read time of the oldest of them by `id` (null when none waits); in the caller's transaction,
    reading at most `STATUS_LIMIT` + 1 waiting rows by an index (`audit_read_wait_open`), never the chained rows."""
    found = connection.execute(_STATUS, (STATUS_LIMIT + 1,)).fetchone()
    assert found is not None
    counted = int(found[0])
    return {
        "waiting": min(counted, STATUS_LIMIT),
        "more": counted > STATUS_LIMIT,
        "oldest_at": None if found[1] is None else format_time(found[1]),
    }
