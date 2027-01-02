"""The hash-chained audit and read log (02-data-model.md section 2.9).

`append_audit` gives every row the next `seq` without a gap under the transaction advisory lock AUDIT_LOCK and the
hash

    hash = sha256_hex("agent-audit-v1\\n" ‖ seq ‖ "\\n" ‖ canonical(row without hash fields) ‖ "\\n"
                      ‖ (prev_hash or "-"))

where "row without hash fields" is the audit row as the API returns it (`contracts/api/org-audit.response.json`:
`seq`, `at` with milliseconds, the IDs as lower-case text or null, `detail`, ...) and canonical() is the canonical
JSON of 04-crypto.md section 1. `detail` holds metadata only: a flat object of printable-ASCII strings (at most 256
characters), integers, booleans and nulls, and it fits the detail schema of its action (`contracts/audit/<action>.json`,
`agent_hub.audit.details`). `verify_chain` recomputes every hash and link of a range.

A row written while the request of an agent is processed (ADR-056) carries the agent's ID in `agent_id`: the request
pipeline sets `ACTING_AGENT` for the request, and `append_audit` fills it into a row that names no agent itself. The
hashed row JSON contains the key `agent_id` only when it is set, so the hashes of rows written before (and of every
row without an agent) are unchanged.

What a session does is attributed to its agent (ADR-095 section 4, KOR-52): `actor_kind` `main_agent` or `subagent`
with the session as `actor_id`, and `on_behalf_of` the person whose instruction it followed. Like `agent_id`, the key
`on_behalf_of` is part of the hashed row only when it is set, so every row written before keeps its hash; any other
actor kind with a person is refused.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from contextvars import Context, ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.pq import PipelineStatus, TransactionStatus
from psycopg.types.json import Jsonb

from agent_core.signing import sha256_hex
from agent_hub.audit.actions import AUDIT_ACTIONS
from agent_hub.audit.details import detail_violation
from agent_hub.audit.recorder import note
from agent_hub.crypto.encoding import MAX_SAFE_INTEGER, canonical, format_time, is_printable_ascii
from agent_hub.crypto.errors import CryptoError
from agent_hub.db.blocks import blocks, size_sql

AUDIT_LOCK = 742180101
HASH_LABEL = "agent-audit-v1"
NO_PREVIOUS = "-"
READ_BATCH = 1000
READ_BYTES = 8 * 1024 * 1024
"""About the most stored bytes `read_audit` holds per batch."""

ACTOR_KINDS = frozenset({"user", "device", "session", "hub", "operator", "anonymous", "main_agent", "subagent"})
RESULTS = frozenset({"ok", "denied", "rejected", "duplicate", "failed"})
AGENT_ACTORS = frozenset({"main_agent", "subagent"})
"""The actor kinds that act on behalf of a person (`on_behalf_of`, ADR-095 section 4)."""
ID_FIELDS = (
    "actor_id",
    "org_id",
    "wg_id",
    "task_id",
    "session_id",
    "device_id",
    "event_id",
    "agent_id",
    "on_behalf_of",
)
ACTING_AGENT: ContextVar[UUID | None] = ContextVar("agent_hub_acting_agent", default=None)
"""The agent whose request is being processed (set by the request pipeline, ADR-056)."""
_HELD: ContextVar[tuple[psycopg.Connection[Any], list[AuditRow]] | None] = ContextVar("audit_held", default=None)
"""The connection of the open `held` block and the rows `hold` keeps for it (prepared, `_prepared`)."""
_WITHOUT: ContextVar[psycopg.Connection[Any] | None] = ContextVar("audit_without_lock", default=None)
"""The connection of the open `without_audit_lock` block."""
MAX_DETAIL_KEYS = 32
MAX_DETAIL_TEXT = 256
REFUSED = "denied"
"""The result of a row that records a refusal."""
Check = Callable[[psycopg.Connection[Any]], None]
_RECHECK: ContextVar[Check | None] = ContextVar("audit_recheck", default=None)
"""The check of the open `rechecked` block. A copied context keeps it after the block's end (`rechecked`)."""

_TARGET_KIND_RE = re.compile(r"[a-z_]{1,32}")
_TARGET_ID_RE = re.compile(r"[ -~]{1,128}")
_DETAIL_KEY_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
# Detail keys that would name confidential plaintext (00-overview.md section 3, 04-crypto.md section 7) are refused on
# top of the per-action detail schemas of contracts/audit/ (`agent_hub.audit.details`), as a second guard that holds
# even if a schema were widened by mistake.
_DETAIL_PLAINTEXT_RE = re.compile(
    r"(^|_)(title|name|description|prompt|answer|body|text|content|message|comment|query|url|email|token|secret|"
    r"password|credential|path|file|repo|branch|output|input)(_|$)"
)
UUID_VERSION = 7

DetailValue = str | int | bool | None

_COLUMNS = (
    "seq, at, actor_id, actor_kind, action, result, org_id, wg_id, task_id, session_id, device_id, target_kind,"
    " target_id, detail, event_id, prev_hash, hash, agent_id, on_behalf_of"
)
_SIZE = size_sql(
    [
        ("actor_kind", "text"),
        ("action", "text"),
        ("result", "text"),
        ("target_kind", "text"),
        ("target_id", "text"),
        ("detail", "jsonb"),
        ("prev_hash", "text"),
        ("hash", "text"),
    ]
)
"""The size of a stored audit row (`agent_hub.db.blocks.size_sql`; the other columns have a fixed size)."""


class AuditIsolationError(RuntimeError):
    """`append_audit` needs READ COMMITTED: a snapshot taken before the lock would read a stale head."""


class AuditRowInvalid(ValueError):
    """An audit row breaks the form of section 2.9; the message names the field, never its value."""


@dataclass(frozen=True)
class AuditRow:
    """One audit row before it is appended (no `seq` and no hash fields yet)."""

    at: datetime
    actor_kind: str
    action: str
    result: str
    actor_id: UUID | None = None
    org_id: UUID | None = None
    wg_id: UUID | None = None
    task_id: UUID | None = None
    session_id: UUID | None = None
    device_id: UUID | None = None
    target_kind: str | None = None
    target_id: str | None = None
    detail: Mapping[str, DetailValue] = field(default_factory=dict)
    event_id: UUID | None = None
    agent_id: UUID | None = None
    on_behalf_of: UUID | None = None
    """The person a `main_agent`/`subagent` actor acted for (ADR-095 section 4)."""


@dataclass(frozen=True)
class StoredAudit:
    """An appended audit row with its position and hash fields."""

    seq: int
    row: AuditRow
    prev_hash: str | None
    hash: str


@dataclass(frozen=True)
class ChainCheck:
    """Result of a verification: `broken_seq` is the first row that does not verify, None when all do.

    `head_seq`/`head_hash` describe the last verified row of the range (0/None for an empty range).
    """

    ok: bool
    head_seq: int
    head_hash: str | None
    broken_seq: int | None


def to_millis(moment: datetime) -> datetime:
    """`moment` in UTC, truncated to whole milliseconds (the precision of `at`); naive times are refused."""
    if moment.tzinfo is None:
        raise AuditRowInvalid("at must carry a time zone")
    utc = moment.astimezone(UTC)
    return utc.replace(microsecond=utc.microsecond - utc.microsecond % 1000)


def _detail_value_valid(value: object) -> bool:
    if value is None or isinstance(value, bool):
        return True
    if isinstance(value, int):
        return -MAX_SAFE_INTEGER <= value <= MAX_SAFE_INTEGER
    return isinstance(value, str) and len(value) <= MAX_DETAIL_TEXT and is_printable_ascii(value)


def detail_key_allowed(key: object) -> bool:
    """A detail key of the form of section 2.9 that names no confidential plaintext (`_DETAIL_PLAINTEXT_RE`): the key
    rule of `validate_row`, also checked against every contract detail schema (HOT-41)."""
    return (
        isinstance(key, str) and _DETAIL_KEY_RE.fullmatch(key) is not None and _DETAIL_PLAINTEXT_RE.search(key) is None
    )


def validate_row(row: AuditRow) -> None:
    """Refuse a row outside the form of section 2.9 and the audit row contract (metadata only)."""
    if row.actor_kind not in ACTOR_KINDS:
        raise AuditRowInvalid("actor_kind")
    if row.action not in AUDIT_ACTIONS:
        raise AuditRowInvalid("action")
    if row.result not in RESULTS:
        raise AuditRowInvalid("result")
    if row.on_behalf_of is not None and row.actor_kind not in AGENT_ACTORS:
        raise AuditRowInvalid("on_behalf_of")
    for name in ID_FIELDS:
        value = getattr(row, name)
        if value is not None and (not isinstance(value, UUID) or value.version != UUID_VERSION):
            raise AuditRowInvalid(name)
    if row.target_kind is not None and _TARGET_KIND_RE.fullmatch(row.target_kind) is None:
        raise AuditRowInvalid("target_kind")
    if row.target_id is not None and _TARGET_ID_RE.fullmatch(row.target_id) is None:
        raise AuditRowInvalid("target_id")
    if not isinstance(row.detail, Mapping) or len(row.detail) > MAX_DETAIL_KEYS:
        raise AuditRowInvalid("detail")
    for key, value in row.detail.items():
        if not detail_key_allowed(key) or not _detail_value_valid(value):
            raise AuditRowInvalid("detail")
    violation = detail_violation(row.action, row.detail)
    if violation is not None:
        raise AuditRowInvalid(f"detail.{violation} of {row.action}")
    to_millis(row.at)


def _id_text(value: UUID | None) -> str | None:
    return None if value is None else str(value)


def row_json(seq: int, row: AuditRow) -> dict[str, Any]:
    """The audit row without its hash fields, as the API returns it and as the hash covers it (`agent_id` and
    `on_behalf_of` only when set)."""
    found: dict[str, Any] = {
        "seq": seq,
        "at": format_time(to_millis(row.at)),
        "actor_id": _id_text(row.actor_id),
        "actor_kind": row.actor_kind,
        "action": row.action,
        "result": row.result,
        "org_id": _id_text(row.org_id),
        "wg_id": _id_text(row.wg_id),
        "task_id": _id_text(row.task_id),
        "session_id": _id_text(row.session_id),
        "device_id": _id_text(row.device_id),
        "target_kind": row.target_kind,
        "target_id": row.target_id,
        "detail": dict(row.detail),
        "event_id": _id_text(row.event_id),
    }
    if row.agent_id is not None:
        found["agent_id"] = str(row.agent_id)
    if row.on_behalf_of is not None:
        found["on_behalf_of"] = str(row.on_behalf_of)
    return found


def hash_text(seq: int, row: AuditRow, prev_hash: str | None) -> bytes:
    """The bytes the hash of a row covers."""
    return b"\n".join(
        [
            HASH_LABEL.encode("ascii"),
            str(seq).encode("ascii"),
            canonical(row_json(seq, row)),
            (prev_hash or NO_PREVIOUS).encode("ascii"),
        ]
    )


def audit_hash(seq: int, row: AuditRow, prev_hash: str | None) -> str:
    """The hash of section 2.9 (lower-case hex SHA-256)."""
    return sha256_hex(hash_text(seq, row, prev_hash))


def _prepared_hash(seq: int, row: AuditRow, prev_hash: str | None) -> str:
    """`audit_hash` of a row `_prepared` checked, without the second check of `canonical`: `validate_row` already
    holds every string of the row JSON to printable ASCII (the fixed actor kinds, actions and results, the patterns of
    `target_kind`, `target_id` and the detail keys, the checked detail texts, the IDs and the time as text) and every
    value to a string, an integer of the safe range, a boolean or null, so `canonical` would encode exactly these bytes
    (its checks pass). Only `seq` is checked here; outside the safe range it takes `audit_hash`, which refuses it.
    ADR-1191: a page that closes 50 tasks hashes about 120 rows."""
    if not -MAX_SAFE_INTEGER <= seq <= MAX_SAFE_INTEGER:
        return audit_hash(seq, row, prev_hash)
    encoded = json.dumps(row_json(seq, row), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return sha256_hex(
        b"\n".join(
            [
                HASH_LABEL.encode("ascii"),
                str(seq).encode("ascii"),
                encoded.encode("ascii"),
                (prev_hash or NO_PREVIOUS).encode("ascii"),
            ]
        )
    )


def _prepared(row: AuditRow) -> AuditRow:
    """The row as it is stored: the acting agent filled in where it names none, checked, `at` in milliseconds."""
    acted = row if row.agent_id is not None else replace(row, agent_id=ACTING_AGENT.get())
    validate_row(acted)
    return replace(acted, at=to_millis(acted.at), detail=dict(acted.detail))


@contextmanager
def rechecked(check: Check | None) -> Iterator[None]:
    """A block in which every `append_audits` runs `check` on its connection once it holds the audit lock: what the
    check raises rolls the caller's transaction back. The lock is held until the commit, so what every change of the
    checked state also does under the lock cannot change between the check and the commit. The request pipeline sets it
    for the route of an orchestrator's write (`agent_hub.orchestration.gate`); None: no check inside the block.

    Rows that all record a refusal (`REFUSED`) are appended without the check: the write they name did not happen,
    and its own refusal stands. So a route that records one in a second transaction, after the write's was rolled
    back, needs nothing for it, and a transaction that changes something appends a row of another result.

    A worker thread started inside the block (`asyncio.to_thread`) runs in a copy of the context, and that copy keeps
    the check for as long as the worker runs: a cancelled request leaves its worker running, whose transaction may
    still commit. Work that is no part of the write drops the check with `detached`."""
    token = _RECHECK.set(check)
    try:
        yield
    finally:
        _RECHECK.reset(token)


def detached(context: Context) -> Context:
    """`context`, a copy of a request's context, without the check of an open `rechecked` block: for a task that
    outlives the request and is no part of its write (`agent_hub.http.timing.owned_context`)."""
    context.run(_RECHECK.set, None)
    return context


@contextmanager
def held(connection: psycopg.Connection[Any]) -> Iterator[None]:
    """A block of one transaction on `connection` in which `hold` keeps a row instead of appending it: the kept rows
    join the next append on that connection, before its own rows - so every row keeps its place in the chain -, and
    whatever is still kept at the end of the block is appended then. A request that appends a row early and another
    one last (`agent_hub.tasks.fields.put_fields`: the task's `task.fields` row and the spread row of a move) so takes
    one lock, one read of the chain's head and one insert instead of two each (ADR-1191). Nothing is appended when
    the block ends by an exception: its transaction is rolled back anyway."""
    token = _HELD.set((connection, []))
    try:
        yield
        kept = cast(tuple[psycopg.Connection[Any], list[AuditRow]], _HELD.get())[1]
        if kept:
            append_audits(connection, [])
    finally:
        _HELD.reset(token)


@contextmanager
def held_within(connection: psycopg.Connection[Any]) -> Iterator[None]:
    """A savepoint inside `held` (enter it before the savepoint, `with held_within(c), c.transaction():`): the rows kept
    before it are appended first, so a rollback of the savepoint never takes them along, and the rows kept inside it are
    dropped when it ends by an exception, as the savepoint's own statements are rolled back - a row is never appended
    for work that was undone. Outside `held`, or on another connection, it does nothing."""
    found = _HELD.get()
    if found is None or found[0] is not connection:
        yield
        return
    if found[1]:
        append_audits(connection, [])
    try:
        yield
    except BaseException:
        found[1].clear()
        raise


def hold(connection: psycopg.Connection[Any], row: AuditRow) -> None:
    """Keep `row` for the next append on `connection` inside `held`, checked now; outside such a block append it at
    once (`append_audit`)."""
    found = _HELD.get()
    if found is None or found[0] is not connection:
        append_audit(connection, row)
        return
    found[1].append(_prepared(row))


def append_held(connection: psycopg.Connection[Any]) -> None:
    """Append the rows `hold` kept for `connection` now, before work that reads the chain: a kept row is in no
    statement's sight until it is appended. Without a kept row it runs no statement."""
    found = _HELD.get()
    if found is not None and found[0] is connection and found[1]:
        append_audits(connection, [])


def _take_held(connection: psycopg.Connection[Any]) -> list[AuditRow]:
    """The rows `hold` kept for `connection` (already prepared), taken out of the block's keeping."""
    found = _HELD.get()
    if found is None or found[0] is not connection or not found[1]:
        return []
    kept = list(found[1])
    found[1].clear()
    return kept


def append_audit(connection: psycopg.Connection[Any], row: AuditRow) -> StoredAudit:
    """Append one row inside the connection's transaction (a new one when none is open).

    The advisory lock AUDIT_LOCK is held until the outermost transaction ends, so concurrent writers get gapless,
    strictly ordered `seq` values and each row links to the hash of its predecessor.
    """
    return append_audits(connection, [row])[0]


def append_audits(connection: psycopg.Connection[Any], rows: Sequence[AuditRow]) -> list[StoredAudit]:
    """Append rows in their order inside the connection's transaction, as `append_audit` appends each, with one lock,
    one read of the chain's head and one insert for all of them (ADR-1191: a request that audits many rows answers
    within its maximum). Inside an open transaction the rows join it as they are - no savepoint around them: every
    failure here raises and so ends the caller's transaction, which a savepoint's two round trips per append would not
    change -, and outside one they are appended in a transaction of their own. The check of the isolation level and the
    lock are one statement: the head is read in the next one, after the lock is held; both are sent before the first
    answer is read. The hashes are those of `audit_hash` (`_prepared_hash`). Rows `hold` kept for the connection
    (`held`) are appended first, before `rows`; the answer names `rows` alone.

    `rows` are checked before the kept rows are taken, so a row that breaks the form leaves them kept."""
    own = [_prepared(row) for row in rows]
    early = _take_held(connection)
    found = _append(connection, [*early, *own], wait=True)
    assert found is not None  # a waiting append always gets the lock
    return found[len(early) :]


def prepare(row: AuditRow) -> AuditRow:
    """`row` as `append_audits` stores it, checked: the acting agent of this context filled in where it names none and
    `at` in milliseconds. For a row stored now and appended later, in another context
    (`agent_hub.audit.readwait`)."""
    return _prepared(row)


def try_append_audits(connection: psycopg.Connection[Any], rows: Sequence[AuditRow]) -> list[StoredAudit] | None:
    """`append_audits` without waiting for the audit lock: None, with nothing appended, while another transaction holds
    it (`pg_try_advisory_xact_lock`; a transaction that holds it already gets it again). Used where the caller has a
    durable way to store the rows that does not wait (the read log, `agent_hub.audit.readwait`), so no request waits
    for a writer of the chain (ADR-1191). Not inside a `held` block: its kept rows would need the lock."""
    found = _HELD.get()
    if found is not None and found[0] is connection and found[1]:
        raise RuntimeError("try_append_audits inside a held block with kept rows")
    return _append(connection, [_prepared(row) for row in rows], wait=False)


WAIT_AUDIT_LOCK = "SELECT pg_catalog.pg_advisory_xact_lock(%s)"
"""The global audit lock for the transaction, waited for: taken by a writer right before it locks a task's row
(`agent_hub.sessions.taskstate.lock_tasks_sent`, the one lock order of that module's docstring); a transaction that
holds it already gets it again at once."""
TRY_AUDIT_LOCK = "SELECT pg_catalog.pg_try_advisory_xact_lock(%s)"
"""The global audit lock without waiting (`try_audit_lock`): answers at once, also while another holds it."""


class AuditHeld(Exception):
    """Another transaction holds the global audit lock (`try_audit_lock`): the caller's step is rolled back and done
    later (the jobs `autofix.sweep` and `capacity.rebalance`)."""


class AuditNeeded(Exception):
    """A transaction of `without_audit_lock` came to work that belongs under the global audit lock (an audit row to
    append, an end of a session): its transaction is rolled back whole, so no row is lost and none is appended without
    the lock. The caller either never comes to such work or does the step again with the lock as its first one
    (`brief_audit_lock`)."""


@contextmanager
def without_audit_lock(connection: psycopg.Connection[Any]) -> Iterator[None]:
    """A block of one transaction on `connection` that takes the global audit lock nowhere (the judgement of a work
    start, `agent_hub.capacity.starts`, and the placements of a waiting session, `agent_hub.scheduler.reschedule`, and
    of a CI check, `agent_hub.ciplace.jobs`).
    `wait_audit_lock` and `try_audit_lock` of the functions it shares with writers that hold the lock answer at once and
    take nothing; what the lock guarded there is guarded by the locks the caller names (`agent_hub.scheduler.occupancy`,
    "Lock order"). An append raises `AuditNeeded` instead of waiting for the lock."""
    token = _WITHOUT.set(connection)
    try:
        yield
    finally:
        _WITHOUT.reset(token)


def is_without_audit_lock(connection: psycopg.Connection[Any]) -> bool:
    """Whether `connection` is inside a block of `without_audit_lock`."""
    return _WITHOUT.get() is connection


def need_audit_lock(connection: psycopg.Connection[Any]) -> None:
    """Raise `AuditNeeded` inside `without_audit_lock`, before the first write of a step that belongs under the lock."""
    if is_without_audit_lock(connection):
        raise AuditNeeded


BEFORE_LOCK: ContextVar[Callable[[bool], None] | None] = ContextVar("audit_before_lock", default=None)
"""What a writer does right before it waits for the lock (`agent_hub.audit.turns.next_writer`), called with False when
it got the lock with a try."""


def _before_lock(*, waits: bool) -> None:
    before = BEFORE_LOCK.get()
    if before is not None:
        before(waits)


def wait_audit_lock(connection: psycopg.Connection[Any]) -> None:
    """Take the global audit lock (`AUDIT_LOCK`) for the transaction, waiting for it; nothing inside
    `without_audit_lock`. A transaction that holds it already gets it again at once."""
    if not is_without_audit_lock(connection):
        _before_lock(waits=True)
        connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))


BRIEF_WAIT_MS = 80
"""The longest wait of a statement of `brief_audit_lock`'s transaction for a lock, below the maximum every statement
keeps (ADR-1191)."""
BRIEF_WAIT = "SELECT pg_catalog.set_config('lock_timeout', %s, true)"
"""The bound of every lock wait for the rest of the transaction."""


def brief_audit_lock(connection: psycopg.Connection[Any], wait_ms: int = BRIEF_WAIT_MS) -> None:
    """Take the global audit lock for the transaction, waiting in its queue for at most `wait_ms`, else raise
    `AuditHeld` (the caller rolls back). For a job's step that must get its turn while the lock is busy, where a try
    finds it held nearly every time. Only as the first lock of a transaction, before any row, so the wait closes no
    circle. The bound stays for the later locks of the transaction (`psycopg.errors.LockNotAvailable`)."""
    connection.execute(BRIEF_WAIT, (f"{wait_ms}ms",))
    try:
        connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
    except psycopg.errors.LockNotAvailable as held_by_another:
        raise AuditHeld from held_by_another


def try_audit_lock(connection: psycopg.Connection[Any]) -> None:
    """Take the global audit lock (`AUDIT_LOCK`) for the transaction without waiting, else raise `AuditHeld` (ADR-1191:
    a job waits for no lock another transaction holds; every writer of the chain holds it until its commit). A
    transaction that holds it already gets it again at once. Taken right before a step's first audit row or its reads
    under the lock, so the step holds it only from there to its commit (section 3). Nothing inside
    `without_audit_lock`."""
    if is_without_audit_lock(connection):
        return
    taken = connection.execute(TRY_AUDIT_LOCK, (AUDIT_LOCK,)).fetchone()
    if not cast(tuple[bool], taken)[0]:
        raise AuditHeld
    _before_lock(waits=False)


_LOCK_WAITING = "SELECT pg_catalog.current_setting('transaction_isolation'), pg_catalog.pg_advisory_xact_lock(%s)"
_LOCK_TRYING = "SELECT pg_catalog.current_setting('transaction_isolation'), pg_catalog.pg_try_advisory_xact_lock(%s)"


def _append(
    connection: psycopg.Connection[Any], stored_rows: Sequence[AuditRow], *, wait: bool
) -> list[StoredAudit] | None:
    """Append prepared rows under the audit lock (`append_audits`); without `wait` None when the lock is held by
    another transaction (`try_append_audits`). Inside `without_audit_lock` nothing is appended: `AuditNeeded`, or
    without `wait` None, as while the lock is held."""
    if not stored_rows:
        return []
    if is_without_audit_lock(connection):
        if wait:
            raise AuditNeeded
        return None
    if wait:
        _before_lock(waits=True)
    found: list[StoredAudit] = []
    # psycopg's own test whether `transaction()` would open a savepoint rather than a transaction
    inside = connection.info.transaction_status != TransactionStatus.IDLE
    with nullcontext() if inside else connection.transaction():
        # both statements go out before either answer is read: the server runs them in order, so the head is read
        # after the lock is held, and in a pipeline that is one wait, not two;
        # without `wait` a head read while another transaction holds the lock is read and dropped
        piped = connection.info.pipeline_status != PipelineStatus.OFF
        with nullcontext() if piped else connection.pipeline():
            locking = connection.execute(_LOCK_WAITING if wait else _LOCK_TRYING, (AUDIT_LOCK,))
            reading = connection.execute("SELECT seq, hash FROM hub.audit ORDER BY seq DESC LIMIT 1")
        locked = cast(tuple[Any, ...], locking.fetchone())
        if locked[0] != "read committed":
            raise AuditIsolationError("append_audit needs READ COMMITTED")
        head = reading.fetchone()
        if not wait:
            if locked[1] is not True:
                return None
            _before_lock(waits=False)
        writes = any(row.result != REFUSED for row in stored_rows)
        check = _RECHECK.get() if wait and writes else None
        if check is not None:
            check(connection)
        seq, prev_hash = (0, None) if head is None else (int(head[0]), str(head[1]))
        for stored_row in stored_rows:
            seq += 1
            digest = _prepared_hash(seq, stored_row, prev_hash)
            found.append(StoredAudit(seq=seq, row=stored_row, prev_hash=prev_hash, hash=digest))
            prev_hash = digest
        values = [_values(stored) for stored in found]
        connection.execute(_INSERT, tuple(list(column) for column in zip(*values, strict=True)))
    for stored in found:
        note(stored.seq, stored.hash, stored.row.result)
    return found


_TYPES = (
    "bigint, timestamptz, uuid, text, text, text, uuid, uuid, uuid, uuid, uuid, text, text, jsonb, uuid, text, text,"
    " uuid, uuid"
)
"""The types of `_COLUMNS`, in their order."""
_INSERT = (
    f"INSERT INTO hub.audit ({_COLUMNS}) SELECT * FROM unnest("
    + ", ".join(f"%b::{kind.strip()}[]" for kind in _TYPES.split(","))
    + ") AS k ORDER BY 1"
)
"""The rows of one append in one statement, in the order of their `seq` (ADR-1191). The arrays go in psycopg's binary
format (`%b`): its text format quotes every element with a regular expression in Python, which cost a page that closes
50 tasks (about 150 rows of 19 columns) several milliseconds."""


def _values(stored: StoredAudit) -> tuple[Any, ...]:
    """The values of `_INSERT` for an appended row."""
    row = stored.row
    return (
        stored.seq,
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
        stored.prev_hash,
        stored.hash,
        row.agent_id,
        row.on_behalf_of,
    )


def _stored(record: Sequence[Any]) -> StoredAudit:
    row = AuditRow(
        at=cast(datetime, record[1]),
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
        agent_id=record[17],
        on_behalf_of=record[18],
    )
    return StoredAudit(seq=int(record[0]), row=row, prev_hash=record[15], hash=record[16])


def read_audit(
    connection: psycopg.Connection[Any], from_seq: int = 1, to_seq: int | None = None
) -> Iterator[StoredAudit]:
    """The stored rows with `from_seq <= seq <= to_seq` (to the head when None), ascending, read in batches of at most
    `READ_BATCH` rows and about `READ_BYTES` stored bytes (`agent_hub.db.blocks`; a larger row alone): the sizes of the
    next rows are read first, then the rows of the first block. So reading the whole chain needs memory for one batch,
    whatever the length of the chain or the size of a row (HOT-27)."""
    last = from_seq - 1
    while True:
        sizes = connection.execute(
            f"SELECT seq, {_SIZE} FROM hub.audit WHERE seq > %s AND (%s::bigint IS NULL OR seq <= %s)"
            " ORDER BY seq LIMIT %s",
            (last, to_seq, to_seq, READ_BATCH),
        ).fetchall()
        if not sizes:
            return
        count = next(blocks((int(size) for _seq, size in sizes), max_rows=READ_BATCH, max_bytes=READ_BYTES))
        through = int(sizes[count - 1][0])
        records = connection.execute(
            f"SELECT {_COLUMNS} FROM hub.audit WHERE seq > %s AND seq <= %s ORDER BY seq", (last, through)
        ).fetchall()
        for record in records:
            yield _stored(record)
        last = through


def verify_rows(
    rows: Iterator[StoredAudit] | Sequence[StoredAudit], first_seq: int, prev_hash: str | None
) -> ChainCheck:
    """Verify consecutive rows starting at `first_seq`, whose predecessor has the hash `prev_hash`.

    Every row must have the next `seq`, link to the hash of its predecessor (none for seq 1) and carry the hash
    recomputed from its fields. Works on any copy of the rows (export, backup, a list).
    """
    expected_seq = first_seq
    head_seq, head_hash = first_seq - 1, prev_hash
    for stored in rows:
        if not row_verifies(stored, expected_seq, head_hash):
            return ChainCheck(ok=False, head_seq=head_seq, head_hash=head_hash, broken_seq=expected_seq)
        head_seq, head_hash = stored.seq, stored.hash
        expected_seq += 1
    return ChainCheck(ok=True, head_seq=head_seq, head_hash=head_hash, broken_seq=None)


def row_verifies(stored: StoredAudit, seq: int, prev_hash: str | None) -> bool:
    """The check of one row, the same for every verification (`verify_rows`, the stored verification of
    `agent_hub.audit.verification`): it has the `seq` expected next, links to `prev_hash` (the hash of the verified row
    before it, none for seq 1) and carries the hash recomputed from its fields."""
    return stored.seq == seq and stored.prev_hash == prev_hash and stored.hash == _hash_or_none(stored)


def _hash_or_none(stored: StoredAudit) -> str | None:
    """The recomputed hash of a stored row; None when a tampered row cannot even be hashed (float, non-ASCII, ...)."""
    try:
        return audit_hash(stored.seq, stored.row, stored.prev_hash)
    except (ValueError, TypeError, CryptoError):
        return None


def verify_chain(connection: psycopg.Connection[Any], from_seq: int = 1, to_seq: int | None = None) -> ChainCheck:
    """Verify the stored rows `from_seq..to_seq` (to the head when None) against their predecessor."""
    if from_seq < 1:
        raise ValueError("from_seq starts at 1")
    prev_hash: str | None = None
    if from_seq > 1:
        anchor = connection.execute("SELECT hash FROM hub.audit WHERE seq = %s", (from_seq - 1,)).fetchone()
        if anchor is None:
            return ChainCheck(ok=False, head_seq=from_seq - 1, head_hash=None, broken_seq=from_seq - 1)
        prev_hash = str(anchor[0])
    check = verify_rows(read_audit(connection, from_seq, to_seq), from_seq, prev_hash)
    if check.ok and to_seq is not None and check.head_seq < to_seq:
        # Rows the caller expects are missing (a cut-off tail).
        return replace(check, ok=False, broken_seq=check.head_seq + 1)
    return check
