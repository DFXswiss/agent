"""Runner outbox (03-api.md section 6.1, 02-data-model.md section 4, 05-runner.md section 2.3).

`enqueue(conn, item_kind, body)` runs **inside the caller's transaction** of the state change the item describes, so
the item exists exactly when the change is committed. `origin_seq` is gapless: the writer takes
`pg_advisory_xact_lock(742180201)` (held until its commit or rollback) and inserts `MAX(origin_seq) + 1` (pattern of the
legacy `agent_cli.store` `origin_seq`), never below `pushed_origin_seq + 1` (a wiped store that adopted the hub's
position before it wrote any item continues there, DR-01). Only after a conflict it leaves a hole, under numbers the hub
may have given to other items (`adopt_after_loss`, `UNPROVEN`). A rolled-back writer releases the lock without leaving a
number behind. The insert sends `NOTIFY runner_outbox`, delivered after the commit, which wakes the push loop.

Writing at the end of the transaction (HOT-40, `deferred`): the outbox lock serializes every writer until its
commit, so a writer that took it early held it through everything its transaction did afterwards - a journal page
through hundreds of statements, each waiting for its turn in the daemon's event loop - and every other writer waited
behind it with a pooled connection. A transaction of the session area (`SessionEnv.transaction`) therefore only
checks and collects its items; right before its commit they are written in their order: the lock, one query for the
next number, one insert with the notification. No code of the transaction runs while it holds the lock. The order
within a transaction is kept, and transactions are numbered in the order they take the lock, as before. Code that
took the lock first to keep the lock order with row locks (`order_lock`) leaves that to the end in such a
transaction.

The body is stored as plaintext JSON sealed with the storage key (`crypto.storage.seal_local`, purpose `outbox`,
context `<origin_seq>:<item_kind>`). An `event` item stores the **draft** of a device-authored event: header fields
without `epoch`, `author`, `lh`, `salt`, `nonce`, plus the plaintext body. It is sealed at its first push attempt
(`sync.seal`) and the sealed event is stored in `sealed` and reused for every retry (04-crypto.md section 5.12).

A draft that names a task keeps its header in the clear but its body only sealed with the task's key
(`taskseal.wrap_draft`), and its stored sealed event is sealed with that key as well (`taskseal.wrap_event`); the
readers get them opened (`load_batch`, `first_held`, `event_drafts`), the renumbering paths move them as stored. Each
item of a task carries `task_tag` (`taskseal.tag`), by which the task's wipe waits until none of them is left -
acknowledged by the hub and pruned (`prune`), so a resend after `rewind` still opens - or held (ADR-776 section 2a):
after the wipe destroyed the task's key, neither the storage key nor a workgroup key opens what the outbox or its dead
row versions keep of the task.

`sync_state` keys: `pushed_origin_seq` (advanced only by the hub's `acked_through`, set by `adopt_hub_position`, moved
back by `rewind` and `realign` for an `origin_seq_gap`),
`hub_ws_last_connect`, `outbox_asked` (the number of the item the push loop asks the hub for, the first after that
position, `asked`; removed when the hub lost items), `outbox_narrowed` (the last number of a push of several items that
met a conflict, `narrowed`; removed when that is settled), `outbox_unproven` (the end of the open
range: the hub's position when the receipt of an item in conflict was missing, `unproven`; removed by `step_range`),
`outbox_aside` (the former numbers of the items of that range that were moved behind it),
`sync_fatal` (an `origin_seq_conflict` that is not a lost tail, `adopt_after_loss`, stops pushing until an operator
clears it), `outbox_numbering` (counted up by every renumbering that moved an item, `position`).

After a store wipe the numbering must continue at the hub's `last_origin_seq + 1`. Until `pushed_origin_seq` is known
the push loop sends nothing; `adopt_hub_position(conn, last_origin_seq)` (called with the value of
`GET /v1/device/state`, by the reconcile step of RUN-03 or by the push loop itself) renumbers the items written
meanwhile to follow the hub's position and records it.

Scope queues (KOR-08, ADR-047): an event the device cannot seal yet (no key of the needed epoch, no verified log head)
must not hold back the items of other scopes. The push loop moves it with every later item of its scope (`event` items
with the same `scope`/`scope_id`, and `operation_transition` items naming one of their IDs as `result_event_id`, which
the hub accepts only after the result event) into `runner.outbox_held` (`hold`) and renumbers the remaining later items
to close the gap. Only items the hub never stored are moved: the push walk stops at the first item it cannot seal, so
nothing at or behind it was ever sent, except after a `reseal` answer, which says that the hub stored nothing from
that item on. While a scope has a queue, `enqueue` appends its new items (and transitions naming a queued result) to the
queue without a number, so the order within a scope is kept. `release` gives the queue its numbers after the current
last item once the first item can be sealed; `discard` drops a queue whose scope the device may read no more (the
caller writes the audit, `sync.reconcile`). Every change of the queues runs under the outbox lock.

An item with a number keeps its body, with one exception: a combined item that a hub gone back to an older version
cannot read, and says it does not have, is divided (`divide`). Its first part takes the number, and the row keeps the
combined body in `sealed`, which no other item but an event uses. So the row itself says what the number held before,
across a restart and a renumbering. Once the hub acknowledged the first part, the others follow (`follow`); when the
hub has another body under the number, a push that was under way while the two hubs changed places stored the
combined item after all, and the row gets it back (`undivide`): none of the other parts was ever written then. How the
push loop tells the two apart: `agent_runner.sync.push`. A `usage` item with the prompt cache measurement is such an
item as well; it has one part, itself without the measurement, and none follows.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Collection, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from itertools import count
from typing import Any

from psycopg import AsyncConnection
from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

from agent_runner import taskseal
from agent_runner.crypto.storage import open_local, outbox_context, seal_local
from agent_runner.sync.codes import ITEM_KINDS
from agent_runner.sync.seal import check_draft

LOCK_ID = 742180201
CHANNEL = "runner_outbox"
PUSHED = "pushed_origin_seq"
WS_LAST_CONNECT = "hub_ws_last_connect"
FATAL = "sync_fatal"
CONFLICT = "origin_seq_conflict"
GAP = "origin_seq_gap"
ASKED = "outbox_asked"
"""The `sync_state` key with the combined item the push loop asks the hub for, `<origin_seq> <word>` (`asked`)."""
MET, SUSPECTED, UNMET = "first", "check", "back"
"""The words behind the number: the item met a conflict, one of several items did and it may be this one, or it met
none. The version before stored its question there: gone back to, it reads `first` as a conflict that is open, after
`check` it takes a conflict of the first part as the proof that the hub has the combined item, and after `back` it takes
`replayed` as the acknowledgement."""
NARROWED = "outbox_narrowed"
"""The `sync_state` key with the last number of a push of several items that met a conflict, until the push loop knows
which item it was (`narrowed`)."""
UNPROVEN = "outbox_unproven"
"""The `sync_state` key with the hub's position when the receipt of an item in conflict was missing: nothing tells
whether the hub has the items up to it, the open range. An item written later gets a number behind it (`_next_seq`), so
it is none of them. `step_range` removes the key with the stop that follows."""
ASIDE = "outbox_aside"
"""The `sync_state` key with the former numbers of the items moved behind the open range (`_move`), ascending, as they
stand there; gone with it."""
COUNTED = ("runtime", "usage", "run_usage")
"""The kinds the hub adds up. Each item names all it is charged by, so it needs no item before it, but for the first
`runtime` of a Mac (`_sort`)."""
FLOOR = [PUSHED, UNPROVEN]
"""The keys whose numbers no new item gets."""
NUMBERING = "outbox_numbering"
"""The `sync_state` key counted up by every renumbering that moved stored items (`position`)."""
EVENT = "event"
OPERATION_TRANSITION = "operation_transition"
SESSION_TRANSITION = "session_transition"
DRAFT_HEADER_KEYS = frozenset({"id", "org", "scope", "scope_id", "wg", "task", "session", "kind", "ref", "ts"})
_STATE_KEY_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")


@dataclass(frozen=True)
class StoredItem:
    """One outbox row with its opened body; `sealed` is the stored sealed event of an `event` item."""

    origin_seq: int
    item_kind: str
    body: dict[str, Any]
    sealed: dict[str, Any] | None

    @property
    def divided(self) -> bool:
        """The item is the first part of a combined one whose other parts are still to follow (`divide`)."""
        return self.item_kind != EVENT and self.sealed is not None


@dataclass(frozen=True)
class HeldItem:
    """The first item of a scope queue with its opened body and the lowest epoch it may be sealed with."""

    held_id: int
    item_kind: str
    body: dict[str, Any]
    min_epoch: int


def held_context(held_id: int, item_kind: str) -> str:
    """Storage context of `outbox_held.body_ct`: `held-<id>:<item_kind>` (never equal to a numbered item's context)."""
    return f"held-{held_id}:{item_kind}"


def event_scope(body: Mapping[str, Any]) -> tuple[str, str]:
    """`(scope, scope_id)` of an event draft."""
    header = body["header"]
    return str(header["scope"]), str(header["scope_id"])


def _result_event_id(body: Mapping[str, Any]) -> str | None:
    """The `result_event_id` of an `operation_transition` body when it is a UUID."""
    value = body.get("result_event_id")
    try:
        return str(uuid.UUID(value)) if isinstance(value, str) else None
    except ValueError:
        return None


def _goes_with(item_kind: str, body: Mapping[str, Any], scope: tuple[str, str], events: set[str]) -> str | None:
    """The event an item goes with when the events of `scope` leave their place, None when it stays: each event of the
    scope itself, which joins `events`, and the `operation_transition` items that name one of those as their result."""
    if item_kind == EVENT:
        if event_scope(body) != scope:
            return None
        events.add(str(body["header"]["id"]))
        return str(body["header"]["id"])
    result = _result_event_id(body) if item_kind == OPERATION_TRANSITION else None
    return result if result in events else None


def _json(body: Mapping[str, object]) -> bytes:
    return json.dumps(body, separators=(",", ":"), ensure_ascii=False, allow_nan=False, sort_keys=True).encode()


def check_item(item_kind: str, body: object) -> dict[str, Any]:
    """The body as a dict; ValueError for an unknown kind, a non-object body or a draft without the draft shape,
    `CryptoError` for a draft whose header or size could never be sealed (`seal.check_draft`)."""
    if item_kind not in ITEM_KINDS:
        raise ValueError(f"unknown outbox item kind: {item_kind!r}")
    if not isinstance(body, dict):
        raise ValueError("an outbox body must be a JSON object")
    if item_kind == EVENT:
        header, plain = body.get("header"), body.get("body")
        if set(body) != {"header", "body"} or not isinstance(header, dict) or not isinstance(plain, dict):
            raise ValueError("an event draft is {header, body}")
        if set(header) != DRAFT_HEADER_KEYS:
            raise ValueError("an event draft header has exactly the keys of DRAFT_HEADER_KEYS")
        check_draft(body)
    return body


def _wrapped(item_kind: str, body: dict[str, Any]) -> dict[str, Any]:
    """An event draft with its body sealed with its task's key (`taskseal.wrap_draft`); any other item as it is."""
    return taskseal.wrap_draft(body) if item_kind == EVENT else body


def _tag(item_kind: str, body: Mapping[str, Any]) -> bytes | None:
    """`task_tag` of an item: the digest of the task an event draft names (`taskseal.tag`), None otherwise."""
    task_id = taskseal.task_of(body.get("header")) if item_kind == EVENT else None
    return None if task_id is None else taskseal.tag(task_id)


def _plain(item_kind: str, body: dict[str, Any]) -> dict[str, Any]:
    """A stored body for a reader: an event draft with its plaintext body (`taskseal.unwrap_draft`); a draft whose
    task's key is gone (wiped) keeps its sealed body."""
    if item_kind != EVENT:
        return body
    opened = taskseal.unwrap_draft(body)
    return body if opened is None else opened


def _sealed_copy(sealed: Mapping[str, object] | None) -> Jsonb | None:
    """The push's sealed event as stored: sealed once more with its task's key (`taskseal.wrap_event`)."""
    return None if sealed is None else Jsonb(taskseal.wrap_event(dict(sealed)))


def event_draft(
    *,
    id: str,
    org: str,
    scope: str,
    scope_id: str,
    kind: str,
    ts: str,
    body: Mapping[str, object],
    wg: str = "",
    task: str = "",
    session: str = "",
    ref: str = "",
) -> dict[str, Any]:
    """The outbox body of an `event` item (the seal step adds `epoch`, `author` and `lh`)."""
    header = {
        "id": id,
        "org": org,
        "scope": scope,
        "scope_id": scope_id,
        "wg": wg,
        "task": task,
        "session": session,
        "kind": kind,
        "ref": ref,
        "ts": ts,
    }
    return {"header": header, "body": dict(body)}


async def _lock(conn: AsyncConnection[Any]) -> None:
    await conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_ID,))


async def _queue_of(conn: AsyncConnection[Any], item_kind: str, body: Mapping[str, Any]) -> tuple[str, str, str] | None:
    """`(scope, scope_id, event_id)` of the scope queue a new item has to join, None when it is numbered at once."""
    if item_kind == EVENT:
        scope, scope_id = event_scope(body)
        cur = await conn.execute(
            "SELECT 1 FROM runner.outbox_held WHERE scope = %s AND scope_id = %s LIMIT 1", (scope, scope_id)
        )
        return None if await cur.fetchone() is None else (scope, scope_id, str(body["header"]["id"]))
    result = _result_event_id(body) if item_kind == OPERATION_TRANSITION else None
    if result is None:
        return None
    cur = await conn.execute(
        "SELECT scope, scope_id::text FROM runner.outbox_held WHERE event_id = %s AND item_kind = %s LIMIT 1",
        (result, EVENT),
    )
    row = await cur.fetchone()
    return None if row is None else (str(row[0]), str(row[1]), result)


async def _insert_held(
    conn: AsyncConnection[Any],
    storage_key: bytes,
    queue: tuple[str, str, str],
    item_kind: str,
    raw: bytes,
    *,
    sealed: object = None,
    min_epoch: int = 1,
    created_at: datetime | None = None,
    task_tag: bytes | None = None,
) -> None:
    cur = await conn.execute("SELECT nextval(pg_get_serial_sequence('runner.outbox_held', 'id'))")
    row = await cur.fetchone()
    assert row is not None
    held_id = int(row[0])
    blob = seal_local(storage_key, "outbox", held_context(held_id, item_kind), raw)
    scope, scope_id, event_id = queue
    await conn.execute(
        "INSERT INTO runner.outbox_held (id, scope, scope_id, item_kind, event_id, body_ct, sealed, min_epoch,"
        " created_at, task_tag) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s, now()), %s)",
        (held_id, scope, scope_id, item_kind, event_id, blob, sealed, min_epoch, created_at, task_tag),
    )


async def _next_seq(conn: AsyncConnection[Any]) -> int:
    # Never below the adopted hub position: a wiped store adopts it while its outbox may still be empty (DR-01); nor
    # below the end of an open range (`UNPROVEN`).
    cur = await conn.execute(
        "SELECT GREATEST(COALESCE(MAX(origin_seq), 0),"
        " COALESCE((SELECT MAX(value::bigint) FROM runner.sync_state WHERE key = ANY(%s)), 0)) + 1 FROM runner.outbox",
        (FLOOR,),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def head(conn: AsyncConnection[Any]) -> int:
    """The position of the newest numbered item (0 for none): every item numbered so far lies at or below it, every
    later one above it. A `session_transition` is never held in a scope queue, so a transition written before lies at
    or below it (the claim of `agent_runner.loki.claims`, ADR-775 section 3). Read under the numbering lock, which a
    writer holds from its number until its commit: an item numbered in a transaction that has not committed yet is
    waited for, so it is counted, never numbered below a position read without it."""
    await _lock(conn)
    return await _next_seq(conn) - 1


PENDING = "_outbox_pending"
"""Attribute of a connection whose transaction writes its outbox items at its end (`deferred`): their list."""


def deferring(conn: Any) -> bool:
    """Whether the transaction on `conn` writes its outbox items at its end (`deferred`)."""
    return getattr(conn, PENDING, None) is not None


def mark(conn: Any) -> int:
    """The number of items the transaction on `conn` collected so far (0 when it does not collect)."""
    pending = getattr(conn, PENDING, None)
    return 0 if pending is None else len(pending)


def forget(conn: Any, kept: int) -> None:
    """Drop the items collected after `mark` returned `kept` (their savepoint was rolled back)."""
    pending = getattr(conn, PENDING, None)
    if pending is not None:
        del pending[kept:]


async def order_lock(conn: AsyncConnection[Any]) -> None:
    """Take the outbox lock now, before row locks, in a transaction that writes its items at once (the lock order of
    `sessions.records`); nothing in a transaction that writes them at its end: it takes the lock last (`deferred`)."""
    if not deferring(conn):
        await _lock(conn)


@asynccontextmanager
async def deferred(conn: AsyncConnection[Any], storage_key: bytes) -> AsyncIterator[None]:
    """The transaction on `conn` collects its outbox items and writes them at the end of this block, right before
    its commit (HOT-40): the outbox lock, which every writer holds until its commit, is then held only for those
    statements and the commit - never while the transaction does its other work or waits for anything. A block on
    a connection that already collects passes. Leaving the block with an exception writes nothing (the transaction
    rolls back)."""
    if deferring(conn):
        yield
        return
    setattr(conn, PENDING, [])
    try:
        yield
        items: list[tuple[str, dict[str, Any], bytes]] = getattr(conn, PENDING)
        setattr(conn, PENDING, None)
        if items:
            await write(conn, storage_key, items)
    finally:
        setattr(conn, PENDING, None)


async def write(conn: AsyncConnection[Any], storage_key: bytes, items: list[tuple[str, dict[str, Any], bytes]]) -> None:
    """Number and write collected items `(item_kind, body, raw)` in their order, under the outbox lock, in two round
    trips before the commit: the lock and the query for the next number and the scope queues go out together (one
    pipeline; the query runs after the lock was granted, with its own snapshot), then one insert with the
    notification. While a scope queue exists each item goes the way of `enqueue` (rare: an event that could not be
    sealed)."""
    async with conn.pipeline():
        await _lock(conn)
        cur = await conn.execute(
            "SELECT GREATEST(COALESCE(MAX(origin_seq), 0),"
            " COALESCE((SELECT MAX(value::bigint) FROM runner.sync_state WHERE key = ANY(%s)), 0)) + 1,"
            " EXISTS (SELECT 1 FROM runner.outbox_held) FROM runner.outbox",
            (FLOOR,),
        )
    row = await cur.fetchone()
    assert row is not None
    first, held = int(row[0]), bool(row[1])
    if held:
        for item_kind, checked, raw in items:
            await _append(conn, storage_key, item_kind, checked, raw)
        return
    numbers = list(range(first, first + len(items)))
    kinds = [item_kind for item_kind, _checked, _raw in items]
    blobs = [
        seal_local(storage_key, "outbox", outbox_context(seq, item_kind), raw)
        for seq, (item_kind, _checked, raw) in zip(numbers, items, strict=True)
    ]
    tags = [_tag(item_kind, checked) for item_kind, checked, _raw in items]
    await conn.execute(
        "WITH written AS (INSERT INTO runner.outbox (origin_seq, item_kind, body_ct, task_tag)"
        " SELECT * FROM unnest(%s::bigint[], %s::text[], %s::bytea[], %s::bytea[]) RETURNING 1)"
        " SELECT pg_notify(%s, '') FROM (SELECT count(*) FROM written) AS done",
        (numbers, kinds, blobs, tags, CHANNEL),
    )


async def enqueue(conn: AsyncConnection[Any], storage_key: bytes, item_kind: str, body: Mapping[str, object]) -> int:
    """Append one item in the caller's transaction; returns its `origin_seq`, or 0 (no number yet) when the item joined
    the queue of its scope (it is numbered when the queue is released, see the module docstring) or when the
    transaction writes its items at its end (`deferred`; the item is checked now).

    `conn` must be inside a transaction (`async with conn.transaction():`, or a non-autocommit connection that the
    caller commits); in autocommit mode outside a transaction block the advisory lock would end with the statement
    and two writers could take the same number, so that is refused with ValueError.
    """
    if conn.autocommit and conn.info.transaction_status != TransactionStatus.INTRANS:
        raise ValueError("enqueue needs an open transaction")
    checked = _wrapped(item_kind, check_item(item_kind, body))
    raw = _json(checked)
    pending = getattr(conn, PENDING, None)
    if pending is not None:
        pending.append((item_kind, checked, raw))
        return 0
    await _lock(conn)
    return await _append(conn, storage_key, item_kind, checked, raw)


async def _append(
    conn: AsyncConnection[Any], storage_key: bytes, item_kind: str, checked: dict[str, Any], raw: bytes
) -> int:
    """Number and write one checked item, or put it into its scope's queue; the caller holds the outbox lock."""
    queue = await _queue_of(conn, item_kind, checked)
    task_tag = _tag(item_kind, checked)
    if queue is not None:
        await _insert_held(conn, storage_key, queue, item_kind, raw, task_tag=task_tag)
        return 0
    seq = await _next_seq(conn)
    blob = seal_local(storage_key, "outbox", outbox_context(seq, item_kind), raw)
    await conn.execute(
        "INSERT INTO runner.outbox (origin_seq, item_kind, body_ct, task_tag) VALUES (%s, %s, %s, %s)",
        (seq, item_kind, blob, task_tag),
    )
    await conn.execute("SELECT pg_notify(%s, '')", (CHANNEL,))
    return seq


def open_item(storage_key: bytes, origin_seq: int, item_kind: str, blob: bytes) -> dict[str, Any]:
    """The plaintext body of a stored item (`decrypt_failed` when the row was tampered with)."""
    body = json.loads(open_local(storage_key, "outbox", outbox_context(origin_seq, item_kind), blob))
    assert isinstance(body, dict)
    return body


def open_plain(storage_key: bytes, origin_seq: int, item_kind: str, blob: bytes) -> dict[str, Any]:
    """`open_item` for a reader of the content: an event draft of a task with its body opened with the task's key as
    well (`taskseal.unwrap_draft`; still sealed once that key is gone). The renumbering paths keep `open_item`: they
    seal the stored form again as it is."""
    return _plain(item_kind, open_item(storage_key, origin_seq, item_kind, blob))


async def get_state(conn: AsyncConnection[Any], key: str) -> str | None:
    cur = await conn.execute("SELECT value FROM runner.sync_state WHERE key = %s", (key,))
    row = await cur.fetchone()
    return None if row is None else str(row[0])


async def set_state(conn: AsyncConnection[Any], key: str, value: str) -> None:
    if not _STATE_KEY_RE.fullmatch(key):
        raise ValueError("sync_state key must be lower snake case")
    await conn.execute(
        "INSERT INTO runner.sync_state (key, value) VALUES (%s, %s) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
        (key, value),
    )


async def delete_state(conn: AsyncConnection[Any], key: str) -> None:
    await conn.execute("DELETE FROM runner.sync_state WHERE key = %s", (key,))


async def pushed_origin_seq(conn: AsyncConnection[Any]) -> int | None:
    """The highest `origin_seq` the hub acknowledged; None while the hub's position is unknown (fresh store)."""
    value = await get_state(conn, PUSHED)
    return None if value is None else int(value)


async def asked(conn: AsyncConnection[Any], pushed: int) -> tuple[int, str] | None:
    """The number of the item an earlier process asked for (`agent_runner.sync.push`) and whether it met a conflict
    (`MET`, `SUSPECTED`, `UNMET`), None when that is settled: it holds only while the item is the first one after
    `pushed`, which moves past it with every answer that settles it. The version before stored one more word, for a
    conflict."""
    value = await get_state(conn, ASKED)
    if value is None:
        return None
    number, _, word = value.partition(" ")
    return (int(number), word if word in (SUSPECTED, UNMET) else MET) if int(number) == pushed + 1 else None


async def set_asked(conn: AsyncConnection[Any], origin_seq: int, met: str) -> None:
    await set_state(conn, ASKED, f"{origin_seq} {met}")


async def narrowed(conn: AsyncConnection[Any], pushed: int) -> int | None:
    """The last number of a push of several items that met a conflict, None when the hub acknowledged all of them."""
    value = await get_state(conn, NARROWED)
    return None if value is None or int(value) <= pushed else int(value)


async def set_narrowed(conn: AsyncConnection[Any], last: int | None) -> None:
    if last is None:
        await delete_state(conn, NARROWED)
    else:
        await set_state(conn, NARROWED, str(last))


async def unproven(conn: AsyncConnection[Any]) -> int:
    """The hub's position when the open range was found (`UNPROVEN`), 0 when none is open."""
    return int(await get_state(conn, UNPROVEN) or 0)


async def set_unproven(conn: AsyncConnection[Any], hub: int) -> None:
    await set_state(conn, UNPROVEN, str(hub))


async def aside(conn: AsyncConnection[Any]) -> list[int]:
    """The former numbers of the items moved behind the open range, ascending (`ASIDE`)."""
    return [int(number) for number in (await get_state(conn, ASIDE) or "").split()]


async def behind(conn: AsyncConnection[Any]) -> int:
    """How many items stand behind the open range."""
    cur = await conn.execute("SELECT count(*) FROM runner.outbox WHERE origin_seq > %s", (await unproven(conn),))
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def range_done(conn: AsyncConnection[Any], pushed: int) -> bool:
    """Whether a range is open and no item of it is left to push: then it is closed (`step_range`)."""
    hub = await unproven(conn)
    return hub > 0 and not await kinds(conn, pushed + 1, hub)


async def skip_hole(conn: AsyncConnection[Any], pushed: int) -> int:
    """`pushed_origin_seq` right before the next item of the open range: numbers without an item have nothing to push,
    as after `hold`. A hub that was restored below them asks for them (`_refill`)."""
    found = await conn.execute(
        "SELECT MIN(origin_seq) FROM runner.outbox WHERE origin_seq > %s AND origin_seq <= %s",
        (pushed, await unproven(conn)),
    )
    row = await found.fetchone()
    if row is None or row[0] is None:
        return pushed
    await acknowledge(conn, int(row[0]) - 1)
    return int(row[0]) - 1


async def step_range(
    conn: AsyncConnection[Any], storage_key: bytes, hub_last: int, *, foreign: bool = False
) -> tuple[bool, int]:
    """The one place that decides what becomes of an open range (`UNPROVEN`; the table in 05-runner.md section 2.3).
    `hub_last` is the hub's position now, `foreign` whether it has another item under the first number after
    `pushed_origin_seq`:

    - the hub is beyond the end of the range: nothing behind the range was sent yet, so the store lost what it knew
      later, also which number an item got. Every item up to `hub_last` counts as acknowledged, and none gets another
      number. The range is closed.
    - else with `foreign`: that item gets a number behind the range (`_set_aside`), and so do the later ones the hub
      does not have and that must not go before it (`_follow_aside`). The range stays open.
    - the hub is before the end: it was restored. The items go again from there, each under its own number but for those
      that must not go before one that moved, and a number without an item gets one that says so, a bounded part of them
      at a time (`_refill`). The range stays open.
    - else: the end of the range counts as pushed, since the hub has others under the numbers without an item. The
      range is closed.

    So an item has its own number or one behind the range, and a hub that is not beyond the range has none of the
    latter, whatever commits the store lost. Closed, the outbox stops for an operator in the same commit. Returns
    whether the range is closed, and the number the foreign item got or how many numbers were filled. Caller's
    transaction, under the outbox lock. `CryptoError` for a stored item that does not open."""
    await _lock(conn)
    hub = await unproven(conn)
    if hub_last <= hub and foreign:
        return False, await _set_aside(conn, storage_key, hub_last, hub)
    if hub_last < hub:
        await _follow_aside(conn, storage_key, hub_last, hub)
        return False, await _refill(conn, storage_key, hub_last, hub)
    await acknowledge(conn, hub_last)
    await forget_questions(conn)
    await set_state(conn, FATAL, CONFLICT)
    return True, 0


async def _set_aside(conn: AsyncConnection[Any], storage_key: bytes, hub_last: int, hub: int) -> int:
    """Move the first item after `pushed_origin_seq` behind the open range that ends at `hub`, and with it what must not
    go before it (`_follow_aside`). Returns its number."""
    first = (await pushed_origin_seq(conn) or 0) + 1
    place = await _move(conn, storage_key, hub, await _rows(conn, first, first))
    await _follow_aside(conn, storage_key, hub_last, hub)
    await set_state(conn, PUSHED, str(first))
    await settle(conn)
    return place


async def _follow_aside(conn: AsyncConnection[Any], storage_key: bytes, hub_last: int, hub: int) -> None:
    """Keep the order of the items moved behind the open range (`ASIDE`) and the later ones of their sort (`_sort`).
    Those the hub may have, up to its position `hub_last`, it only compares first (`follows`), so each of them that is
    foreign follows by itself. Those behind it the hub does not have: it would take them under their numbers, before the
    ones they have to follow. So they move as well."""
    since = await _since(conn, storage_key, hub)
    if not since:
        return
    rows = await _rows(conn, hub_last + 1, hub)
    following = [row for row in rows if _behind(since, row[0], row[1], open_item(storage_key, *row))]
    if following:
        await _move(conn, storage_key, hub, following)


async def follows(conn: AsyncConnection[Any], storage_key: bytes, item: StoredItem) -> bool:
    """Whether an item of the open range must not go before one that moved behind it. The hub, restored to right before
    the item, would store it at once, so it is only compared: one the hub does not have moves as well (`step_range`)."""
    since = await _since(conn, storage_key, await unproven(conn))
    return _behind(since, item.origin_seq, item.item_kind, item.body)


async def _since(conn: AsyncConnection[Any], storage_key: bytes, hub: int) -> dict[str, int]:
    """Sort (`_sort`) -> the former number of its first item behind the open range that ends at `hub`. Opens only the
    `runtime` items there and the first other report, since the push loop asks before each item of the range."""
    former = await aside(conn)
    if not former:
        return {}
    span = (hub + 1, hub + len(former))
    cur = await conn.execute(
        "SELECT origin_seq, item_kind, body_ct FROM runner.outbox WHERE origin_seq BETWEEN %s AND %s"
        " AND (item_kind = 'runtime' OR origin_seq = (SELECT MIN(origin_seq) FROM runner.outbox"
        " WHERE origin_seq BETWEEN %s AND %s AND item_kind <> ALL(%s))) ORDER BY origin_seq",
        (*span, *span, list(COUNTED)),
    )
    since: dict[str, int] = {}
    for seq, kind, blob in await cur.fetchall():
        if (sort := _sort(str(kind), open_item(storage_key, int(seq), str(kind), bytes(blob)))) is not None:
            since.setdefault(sort, former[int(seq) - hub - 1])
    return since


def _behind(since: Mapping[str, int], seq: int, item_kind: str, body: Mapping[str, Any]) -> bool:
    """Whether an item of the range has to follow one that moved (`since`). An audit that filled a number (`_refill`)
    follows nothing."""
    first = since.get(_sort(item_kind, body) or "")
    return first is not None and seq > first and body != lost_item()


def _sort(item_kind: str, body: Mapping[str, Any]) -> str | None:
    """Items of one sort keep their order, None for one whose order does not count. The hub adds up those of `COUNTED`,
    each for itself; only the first `runtime` of a Mac starts its booking or its minimum time. `usage` stays although a
    later one also replaces the context fill the hub shows: moving an item risks that it is charged twice. Any other
    item may need one before it, as an operation's end its result event, or replace what it says, as a later state of a
    session."""
    if item_kind == "runtime" and body.get("vm_kind") == "mac":
        return "mac"
    return None if item_kind in COUNTED else "report"


async def _rows(conn: AsyncConnection[Any], first: int, last: int) -> list[tuple[int, str, bytes]]:
    cur = await conn.execute(
        "SELECT origin_seq, item_kind, body_ct FROM runner.outbox WHERE origin_seq BETWEEN %s AND %s"
        " ORDER BY origin_seq",
        (first, last),
    )
    return [(int(seq), str(kind), bytes(blob)) for seq, kind, blob in await cur.fetchall()]


async def _move(
    conn: AsyncConnection[Any], storage_key: bytes, hub: int, rows: Sequence[tuple[int, str, bytes]]
) -> int:
    """Move `rows` of the open range that ends at `hub` right behind it, in front of everything written since, none of
    which was sent. All items moved so stand there in the order of their former numbers, which the store keeps
    (`ASIDE`). Returns the number of the first of `rows`."""
    former = await aside(conn)
    there = await _rows(conn, hub + 1, await last_origin_seq(conn))
    moved, later = there[: len(former)], there[len(former) :]
    order = sorted([*zip(former, moved, strict=True), *((row[0], row) for row in rows)], key=lambda one: one[0])
    targets = {row[0]: number for (_former, row), number in zip(order, count(hub + 1), strict=False)}
    # the highest first, each to a free number at or above its own; the ones of the range come last, into the gaps
    steps = [(row, row[0] + len(rows)) for row in reversed(later)]
    steps += [(row, targets[row[0]]) for row in [*reversed(moved), *rows]]
    for (seq, kind, blob), new_seq in steps:
        if new_seq != seq:
            raw = _json(open_item(storage_key, seq, kind, blob))
            await conn.execute(
                "UPDATE runner.outbox SET origin_seq = %s, body_ct = %s WHERE origin_seq = %s",
                (new_seq, seal_local(storage_key, "outbox", outbox_context(new_seq, kind), raw), seq),
            )
    await set_state(conn, ASIDE, " ".join(str(number) for number, _row in order))
    await _renumbered(conn)
    return targets[rows[0][0]]


async def _left(conn: AsyncConnection[Any], gone: Collection[int]) -> None:
    """Items with these numbers left the outbox: forget the ones among them that were moved (`ASIDE`)."""
    hub, former = await unproven(conn), await aside(conn)
    kept = [number for number, seq in zip(former, count(hub + 1), strict=False) if seq not in gone]
    if len(kept) < len(former):
        await set_state(conn, ASIDE, " ".join(map(str, kept)))


REFILL_BATCH = 5000
"""The numbers of an open range one transaction fills at most (`_refill`): it holds the outbox lock, and the range may
be as long as the hub is ahead of the store."""


async def _refill(conn: AsyncConnection[Any], storage_key: bytes, hub_last: int, hub: int) -> int:
    """The hub was restored to `hub_last`, inside the open range that ends at `hub`. It takes the next number only, and
    no item may take another one's, so each number without an item gets an audit `runner.alert` `LOST_ALERT`. Its body
    is always the same: written again after a lost commit, it is `replayed`. Only the next `REFILL_BATCH` numbers are
    filled. Once the hub has those, it asks for the first one behind them that has no item, or no item of the range is
    left: either way `step_range` comes here again with the hub's position then. Returns how many were written."""
    cur = await conn.execute(
        "SELECT n FROM generate_series(%s::bigint, %s::bigint) AS n"
        " WHERE NOT EXISTS (SELECT 1 FROM runner.outbox WHERE origin_seq = n) ORDER BY n",
        (hub_last + 1, min(hub, hub_last + REFILL_BATCH)),
    )
    missing = [int(row[0]) for row in await cur.fetchall()]
    raw = _json(check_item("audit", lost_item()))
    blobs = [seal_local(storage_key, "outbox", outbox_context(seq, "audit"), raw) for seq in missing]
    await conn.execute(
        "INSERT INTO runner.outbox (origin_seq, item_kind, body_ct)"
        " SELECT seq, 'audit', blob FROM unnest(%s::bigint[], %s::bytea[]) AS filled (seq, blob)",
        (missing, blobs),
    )
    await set_state(conn, PUSHED, str(hub_last))
    await settle(conn)
    return len(missing)


def lost_item() -> dict[str, Any]:
    """The body of the audit that stands for one number without an item (`_refill`), always the same."""
    return _alert(GAP, LOST_ALERT, 1)


def _alert(target_id: str, alert: str, value: int) -> dict[str, Any]:
    """The body of the audit `runner.alert` about the outbox."""
    return {
        "action": "runner.alert",
        "result": "failed",
        "target_kind": "outbox",
        "target_id": target_id,
        "detail": {"alert": alert, "value": value},
    }


async def kinds(conn: AsyncConnection[Any], first: int, last: int) -> list[tuple[str, int, int]]:
    """How many items of each kind have a number from `first` to `last`, and the highest of these numbers."""
    cur = await conn.execute(
        "SELECT item_kind, count(*), max(origin_seq) FROM runner.outbox WHERE origin_seq BETWEEN %s AND %s"
        " GROUP BY item_kind ORDER BY item_kind",
        (first, last),
    )
    return [(str(kind), int(count), int(highest)) for kind, count, highest in await cur.fetchall()]


async def settle(conn: AsyncConnection[Any]) -> None:
    """No question to the hub is open any more; what is known of the numbers stays (`UNPROVEN`)."""
    await delete_state(conn, ASKED)
    await delete_state(conn, NARROWED)


async def forget_questions(conn: AsyncConnection[Any]) -> None:
    """Nothing is open about an item any more: what the hub has under its number changed, or the number did."""
    await settle(conn)
    await delete_state(conn, UNPROVEN)
    await delete_state(conn, ASIDE)


async def sync_fatal(conn: AsyncConnection[Any]) -> str | None:
    """The fatal sync condition (`origin_seq_conflict`, ...) that stopped pushing, None when syncing is allowed."""
    return await get_state(conn, FATAL)


async def clear_fatal(conn: AsyncConnection[Any]) -> None:
    """Operator action after an investigated fatal condition (05-runner.md section 2.3)."""
    await delete_state(conn, FATAL)


async def last_origin_seq(conn: AsyncConnection[Any]) -> int:
    cur = await conn.execute("SELECT COALESCE(MAX(origin_seq), 0) FROM runner.outbox")
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def backlog(conn: AsyncConnection[Any]) -> int:
    """Number of numbered items not yet acknowledged by the hub (all items while the hub position is unknown).

    Items waiting in scope queues are not counted: the metrics area holds its samples back while the backlog is high
    (`metrics.outbox.BACKLOG_LIMIT`), and a waiting scope must not hold back the device's other items (ADR-047)."""
    pushed = await pushed_origin_seq(conn)
    cur = await conn.execute("SELECT count(*) FROM runner.outbox WHERE origin_seq > %s", (pushed or 0,))
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def adopt_hub_position(conn: AsyncConnection[Any], storage_key: bytes, hub_last: int) -> bool:
    """Record the hub's `last_origin_seq` while the local position is unknown (fresh or wiped store).

    Items written before the position was known are renumbered to follow `hub_last` (their bodies are re-sealed for
    the new context; none of them was pushed, so none is sealed). Returns True when the position was adopted, False
    when it was already known (the known position is authoritative; later values are ignored).
    """
    if isinstance(hub_last, bool) or not isinstance(hub_last, int) or hub_last < 0:
        raise ValueError("last_origin_seq must be a non-negative integer")
    async with conn.transaction():
        await _lock(conn)
        if await pushed_origin_seq(conn) is not None:
            return False
        cur = await conn.execute("SELECT origin_seq, item_kind, body_ct FROM runner.outbox ORDER BY origin_seq DESC")
        rows = await cur.fetchall()
        # Highest first, so a moved row never collides with one that has not moved yet.
        for seq, kind, blob in rows if hub_last > 0 else []:
            body = open_item(storage_key, seq, kind, bytes(blob))
            new_seq = seq + hub_last
            new_blob = seal_local(storage_key, "outbox", outbox_context(new_seq, kind), _json(body))
            await conn.execute(
                "UPDATE runner.outbox SET origin_seq = %s, body_ct = %s WHERE origin_seq = %s", (new_seq, new_blob, seq)
            )
        await set_state(conn, PUSHED, str(hub_last))
        if hub_last > 0 and rows:
            await _renumbered(conn)
    return True


async def load_batch(conn: AsyncConnection[Any], storage_key: bytes, after: int, limit: int) -> list[StoredItem]:
    """Up to `limit` items with `origin_seq > after`, ascending, bodies opened."""
    cur = await conn.execute(
        "SELECT origin_seq, item_kind, body_ct, sealed FROM runner.outbox WHERE origin_seq > %s "
        "ORDER BY origin_seq LIMIT %s",
        (after, limit),
    )
    items: list[StoredItem] = []
    for seq, kind, blob, sealed in await cur.fetchall():
        body = _plain(str(kind), open_item(storage_key, seq, kind, bytes(blob)))
        items.append(StoredItem(int(seq), str(kind), body, None if sealed is None else taskseal.unwrap_event(sealed)))
    return items


START_STEPS = ("vm_assigning", "vm_ready")
"""The steps of a start up to the one it waits for, in their order (`starting`); `STEPS` names all that go ahead."""


async def starting(
    conn: AsyncConnection[Any], storage_key: bytes, after: int, session_id: str, batch: int = 256
) -> list[StoredItem]:
    """The steps of a session's start (`START_STEPS`) the hub has not acknowledged, ascending, for the push ahead of the
    items before them (`sync.push.Pusher.start_ahead`, ADR-048); nothing while `vm_ready` is not among them. Nothing
    either while any other transition of the session waits after `after`: the order within a session is the outbox's,
    so such a start goes with the outbox alone. Every waiting transition is opened for that, a batch at a time."""
    found = [item async for item in _transitions(conn, storage_key, after, batch) if _session(item) == session_id]
    steps = tuple(item.body.get("state") for item in found)
    if steps not in (START_STEPS, START_STEPS[1:]) or any("resync" in item.body for item in found):
        return []
    return found


async def _transitions(
    conn: AsyncConnection[Any], storage_key: bytes, after: int, batch: int = 256
) -> AsyncGenerator[StoredItem]:
    """Every session transition after `after`, opened, ascending."""
    async for item in _waiting(conn, storage_key, after, (SESSION_TRANSITION,), batch):
        yield item


async def _waiting(
    conn: AsyncConnection[Any], storage_key: bytes, after: int, kinds: Sequence[str], batch: int = 256
) -> AsyncGenerator[StoredItem]:
    """Every item of `kinds` after `after`, opened, ascending; no kind of `kinds` is `event`."""
    async with conn.transaction(), conn.cursor(name="outbox_starting") as cur:
        await cur.execute(
            "SELECT origin_seq, item_kind, body_ct FROM runner.outbox WHERE origin_seq > %s AND item_kind = ANY(%s)"
            " ORDER BY origin_seq",
            (after, list(kinds)),
        )
        while rows := await cur.fetchmany(batch):
            for seq, kind, blob in rows:
                yield StoredItem(int(seq), str(kind), open_item(storage_key, int(seq), kind, bytes(blob)), None)


def _session(item: StoredItem) -> object:
    return item.body.get("session_id")


START_FAILED = "failed"
STEPS = (*START_STEPS, "sandbox_ready", "agent_starting", "prompt_delivering")
"""The steps of a start before its first turn or its failure (`START_FAILED`), in their order."""
PROMPT_ENDS = frozenset({"session.prompt_refused", "session.prompt_withdrawn"})
"""The audit actions that take a prompt out of the hub's queue of a task."""
BEFORE_FAILURE = ("audit", "child_prompt", "access_refused")
"""The kinds of the items the hub may need before the failure of a start (`_needed`)."""


def passing(waiting: Sequence[StoredItem], session_id: str, task_id: str | None) -> list[StoredItem]:
    """Which of the waiting items, ascending, go ahead of the outbox for the start of a session. This is the only place
    that decides it; the table of ADR-048 names every order of events, and `test_steps_ahead.py` covers each.

    - The steps of the start (`STEPS`) in their order, up to the first transition that is none.
    - Its failure behind them, unless the hub needs an item before it (`_needed`).
    - Never a turn, its end or what follows. The end stays in the outbox, because its readers need the outputs before
      it; a turn ahead of its end would read as work for as long as the end waits (KONZEPT E-106)."""
    found: list[StoredItem] = []
    place = -1
    needed = False
    for item in waiting:
        if item.item_kind != SESSION_TRANSITION:
            needed = needed or _needed(item, session_id, task_id)
            continue
        if _session(item) != session_id:
            continue
        state = item.body.get("state")
        if "resync" not in item.body and state == START_FAILED and not needed:
            return [*found, item]
        if "resync" in item.body or state not in STEPS or STEPS.index(str(state)) <= place:
            break
        place = STEPS.index(str(state))
        found.append(item)
    return found


def _needed(item: StoredItem, session_id: str, task_id: str | None) -> bool:
    """Whether the hub has to know the item before the failure of a start: a prompt of the task was withdrawn or
    refused, or an instruction of the session refused, since it hands the prompts of a failed start to the next session;
    or the device refused the ordered model access, by which it chooses the device of the next attempt. A withdrawal may
    name another session of the task, or none, hence the task."""
    if item.item_kind == "audit":
        return item.body.get("action") in PROMPT_ENDS and item.body.get("task_id") in (task_id, None)
    refused = item.item_kind == "access_refused" or item.body.get("step") == "refused"
    return refused and _session(item) == session_id


async def start_steps(conn: AsyncConnection[Any], storage_key: bytes, after: int, session_id: str) -> list[StoredItem]:
    """The items `passing` has go ahead, for `sync.push.Pusher.steps_ahead`. The other kinds are read only where a
    failure waits: they can be many, and only the failure depends on them."""
    waiting = [item async for item in _transitions(conn, storage_key, after) if _session(item) == session_id]
    if all(item.body.get("state") != START_FAILED for item in waiting):
        return passing(waiting, session_id, None)
    cur = await conn.execute("SELECT task_id::text FROM runner.session WHERE id = %s", (session_id,))
    row = await cur.fetchone()
    kinds = (SESSION_TRANSITION, *BEFORE_FAILURE)
    waiting = [item async for item in _waiting(conn, storage_key, after, kinds)]
    return passing(waiting, session_id, None if row is None else row[0])


async def begun(conn: AsyncConnection[Any], storage_key: bytes, after: int) -> list[str]:
    """The sessions with a step of `STEPS` among their waiting transitions: starts an earlier daemon made
    (`sync.starts`)."""
    found = {str(_session(item)): None async for item in _transitions(conn, storage_key, after) if _is_step(item)}
    return list(found)


def _is_step(item: StoredItem) -> bool:
    return item.body.get("state") in STEPS


async def session_states(conn: AsyncConnection[Any], session_ids: Sequence[str]) -> dict[str, str]:
    """The local states of sessions, which a transaction changes together with the transition it writes here."""
    cur = await conn.execute(
        "SELECT id::text, state FROM runner.session WHERE id = ANY(%s::uuid[])", (list(session_ids),)
    )
    return {str(row[0]): str(row[1]) for row in await cur.fetchall()}


async def store_sealed(conn: AsyncConnection[Any], origin_seq: int, sealed: Mapping[str, object]) -> None:
    """Store (or, after `reseal`, replace) the sealed event of an `event` item, sealed once more with its task's key
    (`taskseal.wrap_event`): the workgroup's key alone opens no local copy."""
    await conn.execute(
        "UPDATE runner.outbox SET sealed = %s WHERE origin_seq = %s AND item_kind = %s",
        (_sealed_copy(sealed), origin_seq, EVENT),
    )


async def acknowledge(conn: AsyncConnection[Any], acked_through: int) -> None:
    """Advance `pushed_origin_seq` to `acked_through` (never backwards) and stamp `pushed_at`."""
    pushed = await pushed_origin_seq(conn) or 0
    if acked_through <= pushed:
        return
    await conn.execute(
        "UPDATE runner.outbox SET pushed_at = now() WHERE origin_seq > %s AND origin_seq <= %s",
        (pushed, acked_through),
    )
    await set_state(conn, PUSHED, str(acked_through))


async def due(conn: AsyncConnection[Any]) -> bool:
    """Whether a push has anything to do: an item after `pushed_origin_seq`, a scope queue it may release, or a state it
    has to report (`sync_fatal`, a position not known yet)."""
    cur = await conn.execute(
        "WITH state AS (SELECT (SELECT value::bigint FROM runner.sync_state WHERE key = %s) AS pushed)"
        " SELECT pushed IS NULL OR EXISTS (SELECT 1 FROM runner.outbox WHERE origin_seq > pushed)"
        " OR EXISTS (SELECT 1 FROM runner.outbox_held)"
        " OR EXISTS (SELECT 1 FROM runner.sync_state WHERE key = ANY(%s)) FROM state",
        (PUSHED, [FATAL, UNPROVEN]),
    )
    row = await cur.fetchone()
    assert row is not None
    return bool(row[0])


async def rewind(conn: AsyncConnection[Any], expected: int) -> None:
    """`origin_seq_gap`: the hub expects `expected` next, so the next push starts there (under the outbox lock, so a
    concurrent `prune` sees the rewound position). What the hub held under a number may be gone: no question stands."""
    await _lock(conn)
    await forget_questions(conn)
    await set_state(conn, PUSHED, str(expected - 1))


LOST_ALERT = "outbox_items_lost"


async def realign(conn: AsyncConnection[Any], storage_key: bytes, expected: int) -> int | None:
    """`origin_seq_gap` for a number the outbox no longer holds (KOR-10, AUD-02 NA-02): a hub restored from an older
    export expects `expected`, but that item was pruned (acknowledged by the hub before the restore, older than
    `RETAIN_S`). It cannot be resent. The stored items from `expected` on, which the restored hub never saw, are
    renumbered without gaps from `expected` (ascending, each to a free number at or below its own; their sealed events
    are kept, the seal does not bind `origin_seq`), `pushed_origin_seq` becomes `expected - 1` and one audit
    `runner.alert` `{alert: "outbox_items_lost", value: <numbers in [expected, last] no longer stored>}` is appended
    behind them. Caller's transaction, under the outbox lock; returns the number of lost items, or None when there is
    nothing to realign (`expected` is stored or above the last item: a plain `rewind`). `CryptoError` for a stored
    item that does not open."""
    await _lock(conn)
    last = await last_origin_seq(conn)
    if not 1 <= expected <= last:
        return None
    cur = await conn.execute(
        "SELECT origin_seq, item_kind, body_ct FROM runner.outbox WHERE origin_seq >= %s ORDER BY origin_seq",
        (expected,),
    )
    rows = await cur.fetchall()
    if int(rows[0][0]) == expected:
        return None
    for new_seq, (seq, kind, blob) in enumerate(rows, start=expected):
        raw = _json(open_item(storage_key, seq, kind, bytes(blob)))
        await conn.execute(
            "UPDATE runner.outbox SET origin_seq = %s, body_ct = %s WHERE origin_seq = %s",
            (new_seq, seal_local(storage_key, "outbox", outbox_context(new_seq, kind), raw), seq),
        )
    await set_state(conn, PUSHED, str(expected - 1))
    await forget_questions(conn)
    await _renumbered(conn)
    lost = last - expected + 1 - len(rows)
    await enqueue(conn, storage_key, "audit", _alert(GAP, LOST_ALERT, lost))
    return lost


CONFLICT_ALERT = "outbox_conflict_recovered"


async def adopt_after_loss(conn: AsyncConnection[Any], storage_key: bytes, hub_last: int) -> int | None:
    """`origin_seq_conflict` after the store lost its newest commits in a power cut (HOT-25): the hub holds items up
    to `hub_last` that the store no longer has, and the store gave their numbers to new items. The items after
    `pushed_origin_seq` get the numbers from `hub_last + 1` on without a hole (`UNPROVEN` may have left one; bodies
    re-sealed for the new context; the sealed events are kept, the seal does not bind `origin_seq`), `pushed_origin_seq`
    becomes `hub_last` and one audit `runner.alert` `{alert: "outbox_conflict_recovered", value: <the hub's items the
    store lost>}` is appended behind them. Caller's transaction, under the outbox lock. Returns that number, or None
    when the store does not look like a lost tail (position unknown, `hub_last` not ahead of it, or the first item after
    it is not `pushed_origin_seq + 1`): then the conflict is real. `CryptoError` for a stored item that does not
    open."""
    await _lock(conn)
    pushed = await pushed_origin_seq(conn)
    if pushed is None or hub_last <= pushed:
        return None
    cur = await conn.execute(
        "SELECT origin_seq, item_kind, body_ct FROM runner.outbox WHERE origin_seq > %s ORDER BY origin_seq", (pushed,)
    )
    rows = await cur.fetchall()
    if not rows or int(rows[0][0]) != pushed + 1:
        return None
    shift = hub_last - pushed
    moves = [(int(seq), new_seq, kind, blob) for new_seq, (seq, kind, blob) in enumerate(rows, start=hub_last + 1)]
    # every target is free: behind a hole an item may move down, lowest first; then the ones before it up, highest first
    down = [move for move in moves if move[1] < move[0]]
    for seq, new_seq, kind, blob in [*down, *reversed(moves[: len(moves) - len(down)])]:
        raw = _json(open_item(storage_key, seq, kind, bytes(blob)))
        await conn.execute(
            "UPDATE runner.outbox SET origin_seq = %s, body_ct = %s WHERE origin_seq = %s",
            (new_seq, seal_local(storage_key, "outbox", outbox_context(new_seq, kind), raw), seq),
        )
    await set_state(conn, PUSHED, str(hub_last))
    await forget_questions(conn)
    await _renumbered(conn)  # the shift is at least 1: `hub_last > pushed` above
    await enqueue(conn, storage_key, "audit", _alert(CONFLICT, CONFLICT_ALERT, shift))
    return shift


async def divide(
    conn: AsyncConnection[Any],
    storage_key: bytes,
    item_kind: str,
    hub_last: int,
    parts_of: Callable[[dict[str, Any]], list[dict[str, Any]]],
    *,
    only: int | None = None,
) -> int:
    """Give each item of `item_kind` the hub does not have (above `hub_last` and `pushed_origin_seq`) that `parts_of`
    gives another form the body of its first part, and keep the combined one beside it (module docstring). No number
    is given to another item, so a position read before (`head`) still covers what it covered. Caller's transaction,
    under the outbox lock; returns the number of items divided. `CryptoError` for a stored item that does not open.
    With `only` just that item, of which the hub already has the first part: that settles the question about it
    (`asked`), and from now on the row says what is still to follow."""
    await _lock(conn)
    if only is not None:
        await delete_state(conn, ASKED)
    floor = max(await pushed_origin_seq(conn) or 0, hub_last)
    cur = await conn.execute(
        "SELECT origin_seq, body_ct FROM runner.outbox WHERE origin_seq > %s AND item_kind = %s"
        " AND origin_seq = COALESCE(%s::bigint, origin_seq) ORDER BY origin_seq",
        (floor, item_kind, only),
    )
    divided = 0
    for seq, blob in await cur.fetchall():
        combined = open_item(storage_key, seq, item_kind, bytes(blob))
        parts = parts_of(combined)
        if parts[0] != combined:
            await _set_body(conn, storage_key, (seq, item_kind), parts[0], combined)
            divided += 1
    return divided


async def _set_body(
    conn: AsyncConnection[Any],
    storage_key: bytes,
    item: tuple[int, str],
    body: Mapping[str, Any],
    combined: Mapping[str, Any] | None,
) -> None:
    """Give the item `(origin_seq, item_kind)` another body, with the combined one it is the first part of."""
    blob = seal_local(storage_key, "outbox", outbox_context(*item), _json(body))
    kept = None if combined is None else Jsonb(dict(combined))
    await conn.execute(
        "UPDATE runner.outbox SET body_ct = %s, sealed = %s WHERE origin_seq = %s", (blob, kept, item[0])
    )


async def _combined(conn: AsyncConnection[Any], origin_seq: int) -> tuple[str, dict[str, Any]] | None:
    """The kind and the combined body of a divided item, None when the item is none (any more)."""
    cur = await conn.execute(
        "SELECT item_kind, sealed FROM runner.outbox WHERE origin_seq = %s AND item_kind <> %s AND sealed IS NOT NULL",
        (origin_seq, EVENT),
    )
    row = await cur.fetchone()
    return None if row is None else (str(row[0]), dict(row[1]))


async def follow(
    conn: AsyncConnection[Any],
    storage_key: bytes,
    origin_seq: int,
    parts_of: Callable[[dict[str, Any]], list[dict[str, Any]]],
) -> int:
    """Write the other parts of a divided item behind the last item, once: the row forgets the combined body with it.
    In the transaction that stores the hub's acknowledgement of the first part; returns their number."""
    await _lock(conn)
    found = await _combined(conn, origin_seq)
    if found is None:
        return 0
    item_kind, combined = found
    others = [check_item(item_kind, part) for part in parts_of(combined)[1:]]
    await write(conn, storage_key, [(item_kind, part, _json(part)) for part in others])
    await conn.execute("UPDATE runner.outbox SET sealed = NULL WHERE origin_seq = %s", (origin_seq,))
    return len(others)


async def undivide(conn: AsyncConnection[Any], storage_key: bytes, origin_seq: int) -> None:
    """Give a divided item its combined body back (module docstring). Caller's transaction, under the outbox lock."""
    await _lock(conn)
    found = await _combined(conn, origin_seq)
    if found is not None:
        await _set_body(conn, storage_key, (origin_seq, found[0]), found[1], None)


async def written_within(conn: AsyncConnection[Any], origin_seq: int, seconds: float) -> bool:
    """Whether the item was written in the last `seconds`; False for one from the future, when the clock was set."""
    cur = await conn.execute(
        "SELECT 1 FROM runner.outbox WHERE origin_seq = %s AND created_at <= now()"
        " AND created_at > now() - make_interval(secs => %s)",
        (origin_seq, seconds),
    )
    return await cur.fetchone() is not None


async def stored(conn: AsyncConnection[Any], origin_seq: int) -> bool:
    cur = await conn.execute("SELECT 1 FROM runner.outbox WHERE origin_seq = %s", (origin_seq,))
    return await cur.fetchone() is not None


async def first_origin_seq(conn: AsyncConnection[Any]) -> int | None:
    """The lowest stored `origin_seq` (items below it were pruned or never existed); None for an empty outbox."""
    cur = await conn.execute("SELECT MIN(origin_seq) FROM runner.outbox")
    row = await cur.fetchone()
    return None if row is None or row[0] is None else int(row[0])


# -- recordings (E-46) ----------------------------------------------------------------------------------------------

RECORDING_KINDS = frozenset({"session.terminal"})
"""Event kinds of a screen or terminal recording that an older runner wrote into the outbox (E-46: text only)."""


def _recording(item_kind: str, body: Mapping[str, Any], kinds: frozenset[str]) -> bool:
    header = body.get("header") if item_kind == EVENT else None
    return isinstance(header, Mapping) and header.get("kind") in kinds


async def purge_recordings(
    conn: AsyncConnection[Any], storage_key: bytes, hub_last: int, kinds: frozenset[str] = RECORDING_KINDS
) -> int:
    """Delete the event items of `kinds` that the hub has not received (E-46); returns the number deleted.

    `hub_last` is the hub's `last_origin_seq` (`GET /v1/device/state`, read before the push of this process starts).
    Only items above both it and `pushed_origin_seq` are touched: the hub may hold an item it never acknowledged, and a
    changed item under a number the hub holds is an `origin_seq_conflict`. The remaining items above that floor are
    renumbered without gaps from `floor + 1` (ascending, each to a free number at or below its own; bodies re-sealed
    for the new context, sealed events kept: the seal does not bind `origin_seq`), so the numbering stays gapless.
    Queued items of a scope queue (`runner.outbox_held`) of `kinds` go as well. Items the hub already holds are pruned
    with the acknowledged items (`prune`) and deleted at the hub by its own purge. Nothing while the hub's position is
    unknown here. Caller's transaction, under the outbox lock."""
    await _lock(conn)
    pushed = await pushed_origin_seq(conn)
    if pushed is None:
        return 0
    removed = 0
    cur = await conn.execute(
        "SELECT id, item_kind, body_ct FROM runner.outbox_held WHERE item_kind = %s ORDER BY id", (EVENT,)
    )
    for held_id, kind, blob in await cur.fetchall():
        body = json.loads(open_local(storage_key, "outbox", held_context(int(held_id), kind), bytes(blob)))
        if _recording(kind, body, kinds):
            await conn.execute("DELETE FROM runner.outbox_held WHERE id = %s", (held_id,))
            removed += 1
    floor = max(pushed, hub_last, await unproven(conn))  # the items of an open range keep their numbers (`UNPROVEN`)
    cur = await conn.execute(
        "SELECT origin_seq, item_kind, body_ct FROM runner.outbox WHERE origin_seq > %s ORDER BY origin_seq", (floor,)
    )
    kept: list[tuple[int, str, bytes]] = []
    gone: list[int] = []
    for seq, kind, blob in await cur.fetchall():
        body = open_item(storage_key, int(seq), kind, bytes(blob))
        if _recording(kind, body, kinds):
            await conn.execute("DELETE FROM runner.outbox WHERE origin_seq = %s", (seq,))
            gone.append(int(seq))
        else:
            kept.append((int(seq), kind, _json(body)))
    removed += len(gone)
    await _left(conn, gone)
    numbered = bool(gone)  # a numbered item left: a number above the floor may be given again
    for new_seq, (seq, kind, raw) in enumerate(kept, start=floor + 1):
        if new_seq != seq:
            numbered = True  # also without a recording, when a conflict left a hole
            await conn.execute(
                "UPDATE runner.outbox SET origin_seq = %s, body_ct = %s WHERE origin_seq = %s",
                (new_seq, seal_local(storage_key, "outbox", outbox_context(new_seq, kind), raw), seq),
            )
    if numbered:
        await _renumbered(conn)
    return removed


# -- retention (KOR-03, AUD-01 B-19; ADR-038) --------------------------------------------------------------------

RETAIN_S = 3600
"""Acknowledged items stay this long: the final text of a subagent on this device is read from the event items of the
last hour (ADR-038; a child on another device from `runner.remote_child_event`, `subagents.remote`), and a recently
pushed item is still at hand for an operator."""
PRUNE_BATCH = 5000


async def prune(conn: AsyncConnection[Any], *, retain_s: float = RETAIN_S, batch: int = PRUNE_BATCH) -> int:
    """Delete items the hub acknowledged (`origin_seq <= pushed_origin_seq`) that are older than `retain_s`, at most
    `batch` per call; returns the number deleted. Nothing while the hub's position is unknown. The item with the
    highest `origin_seq` always stays, so the numbering (`MAX + 1`) never goes back. Only a prefix goes: nothing above
    the lowest item that is still younger than `retain_s` (`created_at` is the writer's transaction start and does not
    follow `origin_seq`), so it makes no hole and a hub restored below the stored items misses only the range under the
    lowest one, or under a hole a conflict left (`adopt_after_loss`, `UNPROVEN`; `realign`, KOR-10). Runs under the
    outbox lock in the caller's transaction, like `enqueue`."""
    await _lock(conn)
    pushed = await pushed_origin_seq(conn)
    if pushed is None:
        return 0
    cur = await conn.execute(
        "DELETE FROM runner.outbox WHERE origin_seq IN (SELECT origin_seq FROM runner.outbox WHERE origin_seq <= %s"
        " AND origin_seq < (SELECT MAX(origin_seq) FROM runner.outbox)"
        " AND origin_seq < (SELECT COALESCE(MIN(origin_seq), %s + 1) FROM runner.outbox"
        " WHERE created_at >= now() - make_interval(secs => %s))"
        " ORDER BY origin_seq LIMIT %s)",
        (pushed, pushed, retain_s, batch),
    )
    return cur.rowcount


# -- scope queues (KOR-08, ADR-047) -------------------------------------------------------------------------------


async def hold(
    conn: AsyncConnection[Any], storage_key: bytes, origin_seq: int, *, min_epoch: int = 1
) -> tuple[str, str, int]:
    """Move the event at `origin_seq` and every later item of its scope into the scope's queue and renumber the
    remaining later items to close the gap (caller's transaction); returns `(scope, scope_id, items moved)`.

    Only for an item the hub never stored (module docstring). `min_epoch` is the lowest epoch the event may be sealed
    with (one above the epoch the hub refused with `reseal`); its stored sealed bytes are dropped, the sealed bytes of
    the other moved items are kept (they were never stored either). The hub may have the items of an open range
    (`UNPROVEN`), so those keep their numbers and the moved ones leave a hole (`skip_hole`)."""
    await _lock(conn)
    cur = await conn.execute(
        "SELECT origin_seq, item_kind, body_ct, sealed, created_at FROM runner.outbox WHERE origin_seq >= %s"
        " ORDER BY origin_seq",
        (origin_seq,),
    )
    rows = await cur.fetchall()
    assert rows
    assert (int(rows[0][0]), rows[0][1]) == (origin_seq, EVENT)
    bodies = [open_item(storage_key, row[0], row[1], bytes(row[2])) for row in rows]
    scope = event_scope(bodies[0])
    events: set[str] = set()
    moved: list[int] = []
    staying: list[tuple[int, str, bytes]] = []
    for (seq, kind, _blob, sealed, created_at), body in zip(rows, bodies, strict=True):
        event_id = _goes_with(str(kind), body, scope, events)
        if event_id is None:
            staying.append((int(seq), str(kind), _json(body)))
            continue
        first = seq == origin_seq
        await _insert_held(
            conn,
            storage_key,
            (scope[0], scope[1], event_id),
            str(kind),
            _json(body),
            sealed=None if first or sealed is None else Jsonb(sealed),
            min_epoch=min_epoch if first else 1,
            created_at=created_at,
            task_tag=_tag(str(kind), body),
        )
        moved.append(int(seq))
    await conn.execute("DELETE FROM runner.outbox WHERE origin_seq = ANY(%s)", (moved,))
    # ascending, each to a number at or below its own: the target is free (moved away or vacated just before)
    hub = await unproven(conn)
    await _left(conn, moved)
    new_seq = max(origin_seq, hub + 1)
    for seq, kind, raw in staying:
        if seq <= hub:
            continue
        blob = seal_local(storage_key, "outbox", outbox_context(new_seq, kind), raw)
        await conn.execute(
            "UPDATE runner.outbox SET origin_seq = %s, body_ct = %s WHERE origin_seq = %s", (new_seq, blob, seq)
        )
        new_seq += 1
    # always: the event at `origin_seq` left the numbered items, so that number (or a later one) is given again
    await _renumbered(conn)
    return scope[0], scope[1], len(moved)


async def held_scopes(conn: AsyncConnection[Any]) -> list[tuple[str, str, int]]:
    """`(scope, scope_id, items)` of every scope queue, the oldest queue first."""
    cur = await conn.execute(
        "SELECT scope, scope_id::text, count(*) FROM runner.outbox_held GROUP BY scope, scope_id ORDER BY min(id)"
    )
    return [(str(a), str(b), int(c)) for a, b, c in await cur.fetchall()]


async def first_held(conn: AsyncConnection[Any], storage_key: bytes, scope: str, scope_id: str) -> HeldItem | None:
    """The oldest item of a scope queue, None when the queue is empty."""
    cur = await conn.execute(
        "SELECT id, item_kind, body_ct, min_epoch FROM runner.outbox_held WHERE scope = %s AND scope_id = %s"
        " ORDER BY id LIMIT 1",
        (scope, scope_id),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    held_id, kind = int(row[0]), str(row[1])
    body = _plain(kind, json.loads(open_local(storage_key, "outbox", held_context(held_id, kind), bytes(row[2]))))
    return HeldItem(held_id=held_id, item_kind=kind, body=body, min_epoch=int(row[3]))


async def release(
    conn: AsyncConnection[Any],
    storage_key: bytes,
    scope: str,
    scope_id: str,
    *,
    first: int,
    sealed: Mapping[str, object],
) -> int:
    """Number the items of a scope queue after the current last item, in their order (caller's transaction); `sealed`
    is stored for the queue's first item when it is still `first` (the item the caller sealed). Returns the number of
    items released."""
    await _lock(conn)
    cur = await conn.execute(
        "SELECT id, item_kind, body_ct, sealed, created_at, task_tag FROM runner.outbox_held"
        " WHERE scope = %s AND scope_id = %s ORDER BY id",
        (scope, scope_id),
    )
    rows = await cur.fetchall()
    seq = await _next_seq(conn)
    for offset, (held_id, kind, blob, stored, created_at, task_tag) in enumerate(rows):
        raw = open_local(storage_key, "outbox", held_context(int(held_id), kind), bytes(blob))
        new_blob = seal_local(storage_key, "outbox", outbox_context(seq + offset, kind), raw)
        chosen = _sealed_copy(sealed) if int(held_id) == first else (None if stored is None else Jsonb(stored))
        await conn.execute(
            "INSERT INTO runner.outbox (origin_seq, item_kind, body_ct, sealed, created_at, task_tag)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            (seq + offset, kind, new_blob, chosen, created_at, task_tag),
        )
    await conn.execute("DELETE FROM runner.outbox_held WHERE id = ANY(%s)", ([int(row[0]) for row in rows],))
    await conn.execute("SELECT pg_notify(%s, '')", (CHANNEL,))
    return len(rows)


async def discard(conn: AsyncConnection[Any], scope: str, scope_id: str) -> int:
    """Drop a scope queue (caller's transaction, which also writes the audit); returns the number of items."""
    await _lock(conn)
    cur = await conn.execute("DELETE FROM runner.outbox_held WHERE scope = %s AND scope_id = %s", (scope, scope_id))
    return cur.rowcount


async def position(conn: AsyncConnection[Any]) -> tuple[int, int]:
    """`(the highest origin_seq, the numbering)` - a reader that read every draft up to that number before it reads
    again (`event_drafts` with `after`) misses no draft committed since: an item gets its number under the outbox lock,
    which its writer holds until its commit, so every item committed later has a higher one. Only a renumbering moves an
    item below a number already given, or takes a number away so that it is given again (`adopt_hub_position`,
    `realign`, `adopt_after_loss`, `purge_recordings`, `hold`); each counts up the numbering (`NUMBERING`) when it did
    so - not when it moved nothing (a position of 0 adopted, no recording above the floor) -, and a
    reader whose numbering changed reads from its start again."""
    cur = await conn.execute(
        "SELECT COALESCE((SELECT MAX(origin_seq) FROM runner.outbox), 0),"
        " COALESCE((SELECT value::bigint FROM runner.sync_state WHERE key = %s), 0)",
        (NUMBERING,),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0]), int(row[1])


async def _renumbered(conn: AsyncConnection[Any]) -> None:
    """Count up the numbering (`position`): items changed their `origin_seq` (caller's transaction, outbox lock)."""
    await conn.execute(
        "INSERT INTO runner.sync_state (key, value) VALUES (%s, '1') ON CONFLICT (key) DO UPDATE"
        " SET value = (runner.sync_state.value::bigint + 1)::text",
        (NUMBERING,),
    )


async def event_drafts(
    conn: AsyncConnection[Any], storage_key: bytes, since: datetime, batch: int = 256, after: int | None = None
) -> AsyncGenerator[dict[str, Any]]:
    """Every event draft written since `since`, newest first: the drafts waiting in scope queues (newer than every
    numbered item, a released queue is numbered after the current last item), then the numbered ones - with `after`
    (a number of `position`) only the numbered ones above it, the queued ones all the same (their IDs do not follow the
    commits). One statement through a server-side cursor, so the rows come from one snapshot and a hold or release
    committed meanwhile can neither repeat nor hide a draft (readers of the local drafts: the final text of a subagent,
    ADR-038; the Telegram mirror)."""
    async with conn.transaction(), conn.cursor(name="outbox_event_drafts") as cur:
        await cur.execute(
            "SELECT 0 AS part, id AS n, body_ct FROM runner.outbox_held WHERE item_kind = %s AND created_at >= %s"
            " UNION ALL SELECT 1, origin_seq, body_ct FROM runner.outbox WHERE item_kind = %s AND created_at >= %s"
            " AND origin_seq > %s ORDER BY part, n DESC",
            (EVENT, since, EVENT, since, -1 if after is None else after),
        )
        while rows := await cur.fetchmany(batch):
            for part, number, blob in rows:
                context = held_context(int(number), EVENT) if part == 0 else outbox_context(int(number), EVENT)
                draft = taskseal.unwrap_draft(json.loads(open_local(storage_key, "outbox", context, bytes(blob))))
                if draft is not None:  # a draft of a wiped task opens no more
                    yield draft
