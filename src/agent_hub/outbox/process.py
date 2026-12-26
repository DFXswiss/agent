"""Processing of one outbox push (03-api.md section 6.1, ADR-013, ADR-030).

`process(connection, device, items, now=..., root_key=...)` runs in the caller's transaction and applies the rule set:

0. **Resends only.** The committed stream position and the receipts of the push's items at or below it are read first,
   in one statement without a lock (`seen`). A push of only such items (a late copy, ADR-050) is answered from them at
   once by the checks of rule 1 - `replayed`, or `409 origin_seq_conflict` - without a lock and without a write: the
   position never moves back, and every receipt is committed with its position.
1. **Order.** The device's `device_stream` row is created if missing and held `FOR UPDATE`, so two pushes of one
   device are processed one after the other (the second sees what the first stored). The items are taken in request
   order. The lock and the reads of the `runtime` items (rule 5) go out in one pipeline (`_position`), the lock first.
   An item with `origin_seq` ≤ the stream position is a resend: the same item text as its receipt (or as an
   earlier item of the same push) is `replayed`, another text is `409 origin_seq_conflict`; a resend whose receipt
   was pruned (ADR-030) is `replayed`. The next item must be position + 1; anything else is `409 origin_seq_gap` with
   `detail.expected` = stored position + 1. Both refusals end the push before any write, so a refused push changes
   nothing. Then the work VMs of the new `metrics` items without a newest row within the raw retention are locked
   without waiting (`claim_workvms`, WORKVM-CAP):
   the push ends before the first new item that names a work VM another push holds now, or that would take the push
   over 256 work VMs; it is answered as after a reseal (`acked_through` = the item before, no later result).
2. **The events first, in a transaction of their own** (`store_first`). Every append of a workgroup waits for the
   transaction that holds its scope head, so the `event` items among the new items (their `origin_seq`s, the device as
   author) are checked and stored in a short transaction that commits before any other item runs: no item ever waits
   for a lock - the audit lock above all, which the writers of every other scope hold - while the push holds a head.
   Events without an audit row of their own take their heads with the one statement that stores them; a call with
   another event waits for the audit lock first, before it takes a head. If the events are refused, the checks alone
   find the refused ones: the first event whose refusal is `epoch_stale` (E6) gets `status:"reseal"` and processing
   stops there (`acked_through` = the previous item, no later item is processed and none is answered); any other
   content refusal (as in rule 3) rejects that event. Resealing is only offered for E6: the checks of `append_events`
   stop at the first failing rule, and E7 comes after E6, so an event that also breaks E7 is rejected after its reseal.
   The receipts and the stream position are written with the items in the second transaction (`process` with the
   `EventPhase`). When that one fails, the events stay stored and are announced, nothing is acknowledged, and the
   runner's next push finds them by their ID (E9): stored once, answered `ok`.
2a. **One transaction, the scope heads last.** A push whose items take no lock another push waits for
   (`takes_heads_last`) needs one transaction: it only checks its events first (`check_events`: the organizations'
   rows, no scope head), runs its items and takes the heads in its last pipeline, with the statement that stores the
   events as well (`send_events`, rule 4): no work of the hub's process lies between that lock and the answer of the
   last statement (ADR-1191). The lock order: organization rows, the audit lock (only for a rejected item), scope
   heads, the common rows. When it cannot be kept after all - an event is refused or asks for a reseal, another call
   stored one of the events since the checks, a `usage` item wrote the limit of an access - the push is rolled back and
   run again by rule 2 (`EventsFirst`).
3. **Handlers in order.** Every other new item up to the stop runs its handler chain (`agent_hub.outbox.chains`) in
   its own savepoint, with the checked body of its kind (`agent_hub.outbox.bodies`); the bodies of all new items are
   checked before the push takes its first lock (`parse_all`, ADR-1191), and a chain of handlers that run no statement
   (`NO_STATEMENTS`: the base handler of `event`; `PushContext.quiet`: a `runtime` item that finds everything read
   already) runs without a savepoint. A content refusal (`HubError` with a
   status below 500, a body that breaks its contract, a value the database refuses as data, an audit row of the item
   that the audit chain refuses or a model refusal of one of its values - `DATA_REFUSALS`) rolls the savepoint back and
   acknowledges the item as `rejected` with the error code (`request_invalid` when the refusal is no `HubError`; a
   `session_transition` the state machine refused also names the hub's state of the session, `state`, and is logged
   with both states, HOT-44); the sequence continues. A single item's content never fails the whole push; a failure
   of the hub's own state (any other exception, also a plain `ValueError`) always does.
4. **Bookkeeping.** One `outbox.rejected` audit row per rejected item (all of them in one append, in the order of the
   items), then one receipt per stored item (`ok` or `rejected`, ADR-030) and `device_stream.last_origin_seq` = the
   last stored item, in one statement (`RECEIPTS`) - all in the same transaction.
5. **What the items wrote together.** What the `runtime` items read is read once per push with rule 1
   (`agent_hub.outbox.runtime`), and what the `runtime` and `usage` items add to counters
   (`ItemContext.together`) is written last, the rows of one key summed and in the order of their keys, the writers in
   one fixed order (ADR-1191). When the database refuses such a row as data, the push is rolled back and run once
   more with each item writing its own rows in its savepoint (`RowsRefused`), so rule 3 rejects the item at fault
   alone. The receipts, the audit rows and these rows go out in one pipeline (`_book`): almost none of their answers is
   read, so they cost one wait, not one each (two with a rejected item, whose audit row needs the chain's head).

`acked_through` is the stream position after the push. The returned `Outcome` holds the response, the effects to
send after the commit (`Outcome.flush`, which also queues the `session` frames of `usage` items on the notification
worker) and the work the items left for after it (`Outcome.follow`: writes, on a connection of their own each, because
this one may hold the lock of the audit chain from an item on). No item can rely on the push holding that lock,
so a handler that locks rows which a holder of the audit lock may wait for takes the audit lock itself first
(`agent_hub.outbox.handlers_operation`). Server-side failures (`5xx`
refusals, lost database connections) fail the whole push; the runner retries it.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

import psycopg
import pydantic

from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK, AuditRow, AuditRowInvalid, append_audits
from agent_hub.audit.eventbatch import BATCHED_KINDS
from agent_hub.errors import HubError
from agent_hub.events.store import Ready, StoredEvent, append_events, check_alone, check_events, send_events
from agent_hub.models import dfx
from agent_hub.monitoring.rollup import RAW_RETENTION
from agent_hub.outbox import handlers_event, handlers_session, runtime
from agent_hub.outbox.base import Connection, EventsFirst, ItemContext, PushContext
from agent_hub.outbox.bodies import METRICS_WORKVMS, EventBody, RawItem, RuntimeBody, UsageBody, parse
from agent_hub.outbox.chains import chains
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.transitions import TransitionRefused

if TYPE_CHECKING:
    from agent_hub.http.readlog import ReadLog

LOG = logging.getLogger("agent_hub.outbox")
RESEAL_CODE = "epoch_stale"
DATA_REFUSALS = (
    psycopg.errors.DataError,
    psycopg.errors.CheckViolation,
    UnicodeEncodeError,
    AuditRowInvalid,
    pydantic.ValidationError,
)
"""Refusals of the item's own content that make it a poison item, not a server failure: a value the database refuses
(out of range, impossible, not encodable), an audit row outside its form (`AuditRowInvalid`, e.g. a detail key of a
runner-supplied row that the plaintext guard refuses, HOT-41) and a model that refuses a value of the item
(`pydantic.ValidationError`). Such an item is `rejected` with `request_invalid` and its own `outbox.rejected` row; it
never blocks the items after it. Every other exception is a server failure that fails the push, which the runner
retries - also a plain `ValueError` from the hub's own state (e.g. a stored price list or log entry that does not
parse, an internal invariant): it says nothing about the item and must never reject it for good."""
REFUSED_CODE = "request_invalid"


def item_digest(item: RawItem) -> bytes:
    """SHA-256 of the canonical item text `{"body":…,"item_kind":…}` (sorted keys, no whitespace, `\\u` escapes for
    everything outside ASCII, so that even a lone surrogate of a malformed body has a digest; ADR-030)."""
    text = json.dumps(
        {"body": item.body, "item_kind": item.item_kind}, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )
    return hashlib.sha256(text.encode("ascii")).digest()


@dataclass(frozen=True)
class Planned:
    """One item of the push after the order check."""

    item: RawItem
    digest: bytes
    resend: bool

    @property
    def origin_seq(self) -> int:
        return self.item.origin_seq


@dataclass(frozen=True)
class Result:
    """One entry of `results`; `state` is the hub's state of the session of a refused `session_transition` (HOT-44)."""

    origin_seq: int
    status: str
    error: str | None = None
    state: str | None = None

    def json(self) -> dict[str, Any]:
        found: dict[str, Any] = {"origin_seq": self.origin_seq, "status": self.status}
        if self.error is not None:
            found["error"] = self.error
        if self.state is not None:
            found["state"] = self.state
        return found


@dataclass(frozen=True)
class Refusal:
    """The content refusal of one item: its code and, for a refused session transition, the hub's state."""

    code: str
    state: str | None = None


@dataclass
class Outcome:
    """The answer of a push and what to send after its commit."""

    acked_through: int
    results: list[Result]
    effects: Effects = field(default_factory=Effects)
    after: list[Callable[[], None]] = field(default_factory=list)
    notices: list[Any] = field(default_factory=list)
    """The notification rows of the stored items, published by the route after the commit (`publish_rows`)."""
    later: list[Callable[[Any], None]] = field(default_factory=list)
    """What the stored items left for after the commit, each call on a connection of its own (`ItemContext.later`):
    writes the answer waits for."""

    def answer(self) -> dict[str, Any]:
        """The response body of `POST /v1/device/outbox`."""
        return {"acked_through": self.acked_through, "results": [result.json() for result in self.results]}

    def flush(self) -> None:
        """Send the frames, hints and signals of the stored items (after the commit only)."""
        self.effects.flush()
        calls, self.after = self.after, []
        for call in calls:
            try:
                call()
            except Exception:  # the push is committed: a failing announcement never turns it into an error
                LOG.error("an outbox effect could not be sent", exc_info=True)

    def follow(self, context: Any) -> None:
        """Run what the stored items left for after the commit (`later`), in their order, each with the hub context
        of the route: the push is committed and holds no lock any more, so each call writes or reads on a connection of
        its own. A call that fails is logged and neither stops the others nor turns the committed push into an error."""
        calls, self.later = self.later, []
        for call in calls:
            try:
                call(context)
            except Exception:
                LOG.error("a write after an outbox push failed", exc_info=True)


SEEN = (
    "SELECT s.last_origin_seq, r.origin_seq, r.item_sha256 FROM hub.device_stream s LEFT JOIN hub.outbox_receipt r"
    " ON r.device_id = s.device_id AND r.origin_seq = ANY(%s::bigint[]) AND r.origin_seq <= s.last_origin_seq"
    " WHERE s.device_id = %s"
)
"""The committed stream position of the device and the receipts of the push's items at or below it, in one read
without a lock (`seen`)."""


@dataclass(frozen=True)
class Seen:
    """The committed stream position of the device (None: no `device_stream` row yet) and the receipt digests of the
    push's items at or below it."""

    last: int | None
    receipts: dict[int, bytes]


def seen(connection: Connection, device: UUID, items: Sequence[RawItem]) -> Seen:
    """`SEEN`: what the push's order check needs, read before any lock."""
    rows = connection.execute(SEEN, (sorted({item.origin_seq for item in items}), device)).fetchall()
    if not rows:
        return Seen(None, {})
    return Seen(int(rows[0][0]), {int(seq): bytes(digest) for _last, seq, digest in rows if seq is not None})


POSITION = "SELECT last_origin_seq FROM hub.device_stream WHERE device_id = %s FOR UPDATE"
"""The first lock of a push: its device's stream row, held to the commit (`_position`)."""


def _position(push: PushContext, parsed: dict[int, object], *, exists: bool) -> int:
    """The stream position of the device, its `device_stream` row created if missing (`exists` false) and held
    `FOR UPDATE`. What the `runtime` items among `parsed` read (`agent_hub.outbox.runtime`) goes out behind the lock in
    the same pipeline, so the push waits once for both (ADR-1191). The server runs the statements one after the other:
    the reads run once the lock is held, each with a snapshot of its own (READ COMMITTED), so they see what a push of
    the device that held the row before committed, as when they were sent after the lock's answer. They lock nothing:
    the stream row stays the first lock of every push."""
    connection = push.connection
    bodies = runtime.runtime_bodies(parsed)
    with connection.pipeline() if bodies else nullcontext():
        if not exists:
            connection.execute(
                "INSERT INTO hub.device_stream (device_id, last_origin_seq) VALUES (%s, 0)"
                " ON CONFLICT (device_id) DO NOTHING",
                (push.device,),
            )
        locking = connection.execute(POSITION, (push.device,))
        read = runtime.prepare_sent(push, bodies) if bodies else None
    # the answers are here: the block's end waited for all of them
    if read is not None:
        read()
    return int(cast(tuple[int], locking.fetchone())[0])


def plan(
    connection: Connection,
    device: UUID,
    items: Sequence[RawItem],
    last: int,
    receipts: dict[int, bytes] | None = None,
) -> list[Planned]:
    """The order check of rule 1 (module docstring); refusals before any write. `receipts` are the digests of the
    resends' receipts when the caller read them at this position (`seen`); None reads them here, only when the push
    holds a resend."""
    resent = sorted({item.origin_seq for item in items if item.origin_seq <= last})
    if receipts is None:
        receipts = (
            {
                int(seq): bytes(digest)
                for seq, digest in connection.execute(
                    "SELECT origin_seq, item_sha256 FROM hub.outbox_receipt WHERE device_id = %s"
                    " AND origin_seq = ANY(%s)",
                    (device, resent),
                )
            }
            if resent
            else {}
        )
    in_push: dict[int, bytes] = {}
    cursor = last
    planned: list[Planned] = []
    for item in items:
        digest = item_digest(item)
        seq = item.origin_seq
        if seq <= cursor:
            known = in_push.get(seq) if seq > last else receipts.get(seq)
            if known is not None and known != digest:
                raise HubError("origin_seq_conflict")
            planned.append(Planned(item, digest, resend=True))
        elif seq == cursor + 1:
            cursor = seq
            in_push[seq] = digest
            planned.append(Planned(item, digest, resend=False))
        else:
            raise HubError("origin_seq_gap", detail={"expected": last + 1})
    return planned


@dataclass
class EventPhase:
    """The outcome of rule 2: stored events, rejected event items and the item that needs a reseal."""

    stored: dict[int, StoredEvent] = field(default_factory=dict)
    rejected: dict[int, str] = field(default_factory=dict)
    reseal: int | None = None


def _content_refusal(error: HubError) -> str:
    """The code of a content refusal; a server-side refusal fails the push."""
    if error.status >= 500:
        raise error
    return error.code


WORKVM_CAP = METRICS_WORKVMS
"""The most distinct work VM IDs the `metrics` items of one push may name (task 01a298c9, owner decision of
2026-12-22): the push takes at most one lock per ID (`claim_workvms`), and the owner read of a `metrics` item probes
each one (`handlers_metrics.NEWEST_WORKVM`). At most 256 locks a push, and with the hub's 10 device connections at
most 2,560 of the database's shared lock table (64 per connection by default, 6,400 at 100 connections): the largest
value measured within 100 ms with that room left (#1912, figures in docs/platform/hub-call-inventory.md, V2)."""
CLAIM = (
    "SELECT id FROM unnest(%s::text[]) AS id"
    " WHERE NOT pg_try_advisory_xact_lock(hashtextextended('hub.workvm:' || id, 0))"
)
"""Try to lock each work VM ID a push may claim (none in `KNOWN`) without waiting (`claim_workvms`); returns the IDs
another push holds now. A key two IDs share only makes one of their pushes end early."""


def workvm_ids(item: RawItem) -> set[str]:
    """The work VM IDs a `metrics` item names, read from its raw body (the item's own checks come later; anything that
    is not a work VM ID of the contract's form is left out)."""
    if item.item_kind != "metrics":
        return set()
    samples = item.body.get("samples")
    if not isinstance(samples, list):
        return set()
    return {
        entity
        for sample in samples
        if isinstance(sample, dict)
        and sample.get("entity_kind") == "workvm"
        and isinstance(entity := sample.get("entity_id"), str)
        and entity.startswith("wvm-")
        and len(entity) == 12
    }


KNOWN = (
    "SELECT entity_id FROM hub.metric_latest WHERE entity_kind = 'workvm' AND entity_id = ANY(%s::text[]) AND ts >= %s"
)
"""The work VMs of a push with a newest row within the raw retention (`claim_workvms`), whose stored samples decide
their owner: one read by the primary key for at most 256 IDs."""


def claim_workvms(connection: Connection, now: datetime, planned: list[Planned]) -> list[Planned]:
    """Before any other step of the push: lock the work VM IDs its new `metrics` items name that it may claim (below),
    without waiting, in one statement. The push ends before the first new item that names an ID another push holds
    now, so no push ever waits for another at a work VM (no deadlock, no lock wait), and a push that goes on sees in
    its owner reads what an earlier push of another device committed (`handlers_metrics`). It also ends before the
    first new item whose IDs would take it over `WORKVM_CAP`; the first new item is always taken, and one that alone
    names more is refused by its body's model and locks nothing. A push that ends early is answered like one after a
    reseal: `acked_through` names the item before, and the runner pushes the rest from there. Only the work VMs a push
    may claim are locked: one with a newest row within the raw retention (`KNOWN`) has stored samples that decide its
    owner - another device's push drops its samples in the checks without a write, the owner's own pushes run one
    after the other (`device_stream`) - so it needs no lock, and a device that names another device's work VMs can
    never hold that device's pushes back. Returns the items to process."""
    ids: set[str] = set()
    taken: list[tuple[Planned, set[str]]] = []
    first = True
    for entry in planned:
        named: set[str] = set()
        if not entry.resend:
            named = workvm_ids(entry.item)
            if len(named) > WORKVM_CAP:
                named = set()  # the item itself is refused (`bodies.MetricsBody`): nothing of it is written
            if not first and len(ids | named) > WORKVM_CAP:
                break
            ids |= named
            first = False
        taken.append((entry, named))
    if ids:
        ids -= {row[0] for row in connection.execute(KNOWN, (sorted(ids), now - RAW_RETENTION))}
    held = {row[0] for row in connection.execute(CLAIM, (sorted(ids),))} if ids else set()
    found: list[Planned] = []
    for entry, named in taken:
        if named & held:
            break
        found.append(entry)
    return found


def _poison(device: UUID, origin_seq: int, item_kind: str, error: Exception) -> str:
    """The code of a content refusal that is no `HubError` (`DATA_REFUSALS`), logged with the class of the refusal
    only: its text may carry a value of the item."""
    LOG.warning(
        "outbox item refused for its content device_id=%s origin_seq=%d item_kind=%s refusal=%s",
        device,
        origin_seq,
        item_kind,
        type(error).__name__,
    )
    return REFUSED_CODE


@dataclass(frozen=True)
class Unparsed:
    """What the parse of an item's body raised (`parse_all`): raised again where the item is processed."""

    error: Exception


def parse_all(items: Sequence[RawItem]) -> dict[int, object]:
    """The checked body of every item, by `origin_seq` (the first of several with one), or `Unparsed` with what its
    parse raised, before the push locks anything: the models' work never runs under the device's stream row, the scope
    heads or the audit lock (ADR-1191). What a parse raised is raised again where the item is processed (`run_item`,
    `store_events`), so the item is answered as before, and an item the push never reaches (after a reseal, refused by
    the order check, stored by another push meanwhile) is answered by nothing."""
    found: dict[int, object] = {}
    for item in items:
        if item.origin_seq in found:
            continue  # a resend within the push: the order check compares it with the first
        try:
            found[item.origin_seq] = parse(item.item_kind, item.body)
        except Exception as error:  # raised again where the item is processed
            found[item.origin_seq] = Unparsed(error)
    return found


def body_of(parsed: object) -> object:
    """The checked body of `parse_all`, or what its parse raised, raised again."""
    if isinstance(parsed, Unparsed):
        raise parsed.error
    return parsed


Candidates = list[tuple[int, dict[str, Any]]]
"""The parsed `event` items of a push, each with its `origin_seq`, in request order."""


def _batched(event: dict[str, Any]) -> bool:
    """The event gets no audit row of its own (`BATCHED_KINDS`), as its unchecked header says: storing it takes no
    lock another scope's writer holds."""
    header = event.get("header")
    kind = header.get("kind") if isinstance(header, dict) else None
    return isinstance(kind, str) and kind in BATCHED_KINDS


def store_events(
    push: PushContext, new: Sequence[Planned], parsed: dict[int, object], *, single: bool = True
) -> EventPhase:
    """Rule 2 (module docstring): store the push's new events; `parsed` holds the checked bodies of `parse_all`.

    With `single`, events without an audit row of their own are stored by one statement (`send_events`) after their
    checks, so their scope heads are held for that statement and the commit alone; an event another call stored since
    the checks then raises `EventsFirst`, and the caller runs the transaction again without `single`. Otherwise all
    of them are stored in one `append_events` call. When an event is refused, the refused ones are found by the checks
    alone, before any head is locked (`_accepted`), and the others are stored together."""
    phase = EventPhase()
    candidates: Candidates = []
    for planned in new:
        if planned.item.item_kind != "event":
            continue
        try:
            body = cast(EventBody, body_of(parsed[planned.origin_seq]))
        except HubError as error:
            phase.rejected[planned.origin_seq] = error.code
            continue
        candidates.append((planned.origin_seq, body.event))
    if not candidates:
        return phase
    alone = single and all(_batched(event) for _seq, event in candidates)
    stored = _store_at_once(push, candidates) if alone else _store_together(push, candidates)
    if stored is None:
        candidates = _accepted(push, phase, candidates)
        stored = _store_together(push, candidates) if candidates else []
    if stored is None:  # refused only beside another event of the push, or under the locks
        _store_each(push, phase, candidates)
    else:
        phase.stored.update((seq, item) for (seq, _event), item in zip(candidates, stored, strict=True))
    return phase


def _store_at_once(push: PushContext, candidates: Candidates) -> list[StoredEvent] | None:
    """The events checked and then stored by one statement; None when a check refuses one of them."""
    try:
        ready = _checked(push, candidates)
    except EventsFirst as refused:
        if isinstance(refused.__cause__, HubError):
            return None
        raise  # a refusal of the database ended the transaction: the caller runs it again, in savepoints
    try:
        return send_events(push.connection, ready, now=push.now)()
    except DATA_REFUSALS as error:
        raise EventsFirst from error
    except psycopg.errors.UniqueViolation as error:
        if error.diag.table_name != "event":
            raise
        raise EventsFirst from error


def _store_together(push: PushContext, candidates: Candidates) -> list[StoredEvent] | None:
    """The events stored in one `append_events` call in a savepoint; None when the call refuses one of them."""
    try:
        with push.connection.transaction():
            return append_events(
                push.connection,
                [event for _seq, event in candidates],
                str(push.device),
                now=push.now,
                root_key=push.root_key,
                origin_seqs=[seq for seq, _event in candidates],
            )
    except HubError as error:
        _content_refusal(error)
    except DATA_REFUSALS:
        pass  # one of the events is refused for its content: the caller finds it
    return None


def _refuse(push: PushContext, phase: EventPhase, seq: int, error: Exception) -> bool:
    """Note the refusal of one event in `phase`; True when it asks for a reseal, where the event phase stops."""
    if not isinstance(error, HubError):
        phase.rejected[seq] = _poison(push.device, seq, "event", error)
        return False
    code = _content_refusal(error)
    if code == RESEAL_CODE:
        phase.reseal = seq
        return True
    phase.rejected[seq] = code
    return False


def _accepted(push: PushContext, phase: EventPhase, candidates: Candidates) -> Candidates:
    """The events that pass their checks, each checked on its own and up to the first that needs a reseal, without a
    scope head; the refused ones are noted in `phase`."""
    found: Candidates = []
    for seq, event in candidates:
        try:
            with push.connection.transaction():
                check_alone(push.connection, event, str(push.device), now=push.now, root_key=push.root_key)
        except (HubError, *DATA_REFUSALS) as error:
            if _refuse(push, phase, seq, error):
                break
        else:
            found.append((seq, event))
    return found


def _store_each(push: PushContext, phase: EventPhase, candidates: Candidates) -> None:
    """The events stored one by one in savepoints: for a refusal the checks of one event alone do not show (two events
    of the push that contradict each other, a run of a `ci.check` bound meanwhile). The heads stay held from the first
    stored event on, so the audit lock is taken before it when any of them needs it; the organizations' rows are held
    since `_accepted`."""
    if not all(_batched(event) for _seq, event in candidates):
        push.connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
    for seq, event in candidates:
        try:
            with push.connection.transaction():
                [phase.stored[seq]] = append_events(
                    push.connection,
                    [event],
                    str(push.device),
                    now=push.now,
                    root_key=push.root_key,
                    origin_seqs=[seq],
                )
        except (HubError, *DATA_REFUSALS) as error:
            if _refuse(push, phase, seq, error):
                break


def events_apart(items: Sequence[RawItem]) -> bool:
    """The push needs its events stored in a transaction of their own (rule 2), as its items show before any read: it
    holds an event and an item of a kind that rule 2a never takes, or an event with an audit row of its own."""
    events = [item.body.get("event") for item in items if item.item_kind == "event"]
    return bool(events) and (
        any(item.item_kind not in FREE_KINDS for item in items)
        or any(isinstance(event, dict) and not _batched(event) for event in events)
    )


def store_first(
    connection: Connection,
    device: UUID,
    items: Sequence[RawItem],
    *,
    now: datetime,
    root_key: bytes,
    single: bool = True,
) -> EventPhase:
    """Rule 2: the push's new events stored in the caller's transaction, which ends right after this call and before
    any item runs, so the push holds no scope head while its items wait for a lock. The order check of rule 1 comes
    first, under the device's stream row. Nothing is acknowledged here: the receipts are written with the items
    (`process` with the returned phase), and a push that fails in between is sent again and finds its events stored
    (E9, by ID)."""
    found = seen(connection, device, items)
    if found.last is not None and all(item.origin_seq <= found.last for item in items):
        return EventPhase()
    parsed = parse_all([item for item in items if item.item_kind == "event"])
    push = PushContext(connection=connection, device=device, now=now, root_key=root_key)
    last = _position(push, {}, exists=found.last is not None)
    planned = plan(connection, device, items, last, found.receipts if last == found.last else None)
    return store_events(push, [entry for entry in planned if not entry.resend], parsed, single=single)


NO_STATEMENTS = frozenset({handlers_event.handle})
"""Handlers that run no statement: the event handler only keeps the announcement for after the commit (its event was
stored by the event phase). A chain of only such handlers needs no savepoint, which would cost two statements per item
while the push holds the scope heads (ADR-1191)."""


def run_item(item: ItemContext, raw: RawItem, parsed: object | None = None) -> Refusal | None:
    """Rule 3 for one item: None when its chain applied, else its content refusal. A refused session transition is
    logged with the hub's and the reported state and the code (IDs and states only, HOT-44). `parsed` is the item's
    entry of `parse_all` (None parses its body here)."""
    try:
        body = parse(raw.item_kind, raw.body) if parsed is None else body_of(parsed)
        chain = chains()[raw.item_kind]
        silent = raw.origin_seq in item.push.quiet or NO_STATEMENTS.issuperset(chain)
        with nullcontext() if silent else item.connection.transaction():
            for handler in chain:
                handler(item, body)
    except TransitionRefused as error:
        code = _content_refusal(error)
        LOG.warning(
            "session transition refused device_id=%s origin_seq=%d from=%s to=%s code=%s",
            item.device,
            item.origin_seq,
            error.current,
            error.new,
            code,
        )
        return Refusal(code, error.current)
    except HubError as error:
        return Refusal(_content_refusal(error))
    except DATA_REFUSALS as error:
        return Refusal(_poison(item.device, item.origin_seq, raw.item_kind, error))
    return None


RECEIPTS = (
    "WITH receipts AS (INSERT INTO hub.outbox_receipt (device_id, origin_seq, item_kind, item_sha256, status, error,"
    " received_at) SELECT * FROM unnest(%s::uuid[], %s::bigint[], %s::text[], %s::bytea[], %s::text[], %s::text[],"
    " %s::timestamptz[]))"
    " UPDATE hub.device_stream SET last_origin_seq = %s WHERE device_id = %s"
)
"""The receipts of a push and its new stream position in one statement (ADR-1191)."""


def _audit_rejected(push: PushContext, rejected: Sequence[tuple[Planned, str]]) -> None:
    """The `outbox.rejected` rows of the push, in the order of its items, in one append (ADR-1191)."""
    append_audits(
        push.connection,
        [
            AuditRow(
                at=push.now,
                actor_kind="device",
                actor_id=push.device,
                action="outbox.rejected",
                result="rejected",
                device_id=push.device,
                target_kind="outbox_item",
                target_id=str(planned.origin_seq),
                detail={"origin_seq": planned.origin_seq, "item_kind": planned.item.item_kind, "code": code},
            )
            for planned, code in rejected
        ],
    )


def _keep(outcome: Outcome, item: ItemContext) -> None:
    """What an applied item leaves for after the commit; a refused item's is dropped with its context."""
    outcome.effects.extend(item.effects)
    outcome.after.extend(item.after)
    outcome.notices.extend(item.notices)
    outcome.later.extend(item.later)


def _leave_rows(item: ItemContext) -> None:
    """The rows an applied item leaves for the end of the push (`ItemContext.together`); a refused item's are dropped
    with its context."""
    for write, rows in item.batches.items():
        item.push.batches.setdefault(write, []).extend(rows)


FREE_KINDS = frozenset({"event", "metrics", "runtime", "usage"})
"""The kinds a push that takes its scope heads last may hold (`heads_last`)."""


def _free(push: PushContext, entry: Planned, body: object) -> bool:
    """The item takes no lock that pushes of other devices wait for before the end of the push (`heads_last`)."""
    if entry.item.item_kind not in FREE_KINDS:
        return False
    if isinstance(body, Unparsed):  # refused in its place, by nothing but its rejection; an event decides the order
        return entry.item.item_kind != "event"
    if isinstance(body, EventBody):
        return _batched(body.event)
    if isinstance(body, RuntimeBody):
        return entry.origin_seq in push.quiet
    if isinstance(body, UsageBody):
        # a platform device's access is charged at once; an org device's cost of platform access weighs on its key's row
        platform = push.platform_device()
        weighs = body.access_origin == dfx.PLATFORM and body.delta.cost_micro_usd != 0
        return body.access_origin == "own" or not (platform or weighs)
    return True


def takes_heads_last(push: PushContext, new: Sequence[Planned], parsed: dict[int, object]) -> bool:
    """Rule 2a: the push takes its scope heads after its items. Only a push whose items take no shared lock before its
    end: events of `BATCHED_KINDS` (no audit row of their own, no lock of a run), `metrics` items, `runtime` items that
    run no statement (`PushContext.quiet`) and `usage` items that book no charge and no cost of a device's key."""
    if not push.together or not NO_STATEMENTS.issuperset(chains()["event"]):
        return False
    return all(_free(push, entry, parsed[entry.origin_seq]) for entry in new)


def _checked(push: PushContext, candidates: Candidates) -> Ready:
    """The checks of the push's events without a scope head; `EventsFirst` when one of them is refused, which rule 2
    finds and decides between its rejection and a reseal."""
    try:
        return check_events(
            push.connection,
            [event for _seq, event in candidates],
            str(push.device),
            now=push.now,
            root_key=push.root_key,
            origin_seqs=[seq for seq, _event in candidates],
        )
    except HubError as error:
        _content_refusal(error)
        raise EventsFirst from error
    except DATA_REFUSALS as error:
        raise EventsFirst from error


def _check_first(push: PushContext, new: Sequence[Planned], parsed: dict[int, object]) -> tuple[list[int], Ready]:
    """Rule 2a: the checks of the push's events (`_checked`), their `origin_seq`s first."""
    events = [
        (entry.origin_seq, cast(EventBody, parsed[entry.origin_seq]).event)
        for entry in new
        if entry.item.item_kind == "event"
    ]
    return [seq for seq, _event in events], _checked(push, events)


class RowsRefused(Exception):
    """The database refused, as data, a row the items of the push left to be written together (`_book`), for example
    a counter that would overflow. The caller rolls the push back and processes it again with `together` False:
    each item then writes its own rows in its savepoint, so exactly the item at fault is rejected."""


def _write_together(push: PushContext) -> None:
    """The rows the stored items left for the end of the push (`ItemContext.together`), each writer once, in the order
    of the writers' names whatever the order of the items: every push locks the rows of two writers in one order."""
    for write in sorted(push.batches, key=lambda found: (found.__module__, found.__qualname__)):
        write(push, push.batches[write])


def _book(
    push: PushContext, receipts: tuple[Any, ...], rejected: Sequence[tuple[Planned, str]], ready: Ready | None = None
) -> list[StoredEvent]:
    """Rules 4 and 5: the `outbox.rejected` rows, the receipts with the stream position and the rows the items left for
    the end of the push, in this order in one pipeline (ADR-1191, as `agent_hub.tasks.completion.report`). The server
    runs the statements in the order they are sent, each with its own snapshot, so the locks are taken in the order of
    before; the block's end waits for all answers and raises the first failure, still inside the push's transaction. A
    refusal of data is one of the common rows' (`RowsRefused`) when the push has any. A push that leaves neither
    rejections nor common rows runs its one statement without a pipeline, which would only add a wait.

    With `ready` (rule 2a) the statement after the audit rows takes the scope heads and stores these events, which are
    returned: the heads are held while the server runs what stands behind it in the pipeline, and for the commit. The
    audit rows come before it, so the push never waits for the audit lock while it holds a head. A refusal of data, or
    an event another call stored since the checks, runs the push again with its events first (`EventsFirst`)."""
    read: Callable[[], list[StoredEvent]] = list
    try:
        with push.connection.pipeline() if ready or rejected or push.batches else nullcontext():
            # the audit lock before the scope heads: no other push of the workgroup waits behind this one for it
            _audit_rejected(push, rejected)
            if ready is not None:
                read = send_events(push.connection, ready, now=push.now)
            push.connection.execute(RECEIPTS, receipts)
            # the common rows after the audit lock, also when only a refused item takes it: every push that takes both
            # takes them in this order, and none waits for the audit lock while it holds a row another push writes
            _write_together(push)
    except DATA_REFUSALS as error:
        if ready is not None:
            raise EventsFirst from error
        if not push.batches:
            raise
        raise RowsRefused from error
    except psycopg.errors.UniqueViolation as error:
        if ready is None or error.diag.table_name != "event":
            raise
        raise EventsFirst from error
    return read()


@dataclass
class Handled:
    """What rule 3 left of a push: its answer, the applied items, the refused ones and the receipts of both."""

    outcome: Outcome
    kept: list[tuple[Planned, ItemContext]] = field(default_factory=list)
    rejected: list[tuple[Planned, str]] = field(default_factory=list)
    receipts: list[tuple[UUID, int, str, bytes, str, str | None, datetime]] = field(default_factory=list)


def _run_items(
    push: PushContext,
    planned: Sequence[Planned],
    parsed: dict[int, object],
    phase: EventPhase,
    *,
    last: int,
    checked: bool,
) -> Handled:
    """Rule 3: every item up to the stop, in its order. With `checked` (rule 2a) the events are stored later, and their
    handlers run then (`process`)."""
    outcome = Outcome(acked_through=last, results=[])
    handled = Handled(outcome)
    for entry in planned:
        seq = entry.origin_seq
        if entry.resend:
            outcome.results.append(Result(seq, "replayed"))
            continue
        if seq == phase.reseal:
            outcome.results.append(Result(seq, "reseal"))
            break
        code = phase.rejected.get(seq)
        refusal = None if code is None else Refusal(code)
        if refusal is None:
            stored = phase.stored.get(seq)
            item = ItemContext(push=push, origin_seq=seq, item_kind=entry.item.item_kind, stored=stored)
            if not (checked and entry.item.item_kind == "event"):
                refusal = run_item(item, entry.item, parsed[seq])
            if refusal is None:
                _leave_rows(item)
                handled.kept.append((entry, item))
        code = None if refusal is None else refusal.code
        if refusal is None:
            outcome.results.append(Result(seq, "ok"))
        else:
            outcome.results.append(Result(seq, "rejected", refusal.code, refusal.state))
            handled.rejected.append((entry, refusal.code))
        status = "ok" if code is None else "rejected"
        handled.receipts.append((push.device, seq, entry.item.item_kind, entry.digest, status, code, push.now))
        outcome.acked_through = seq
    return handled


def process(
    connection: Connection,
    device: UUID,
    items: Sequence[RawItem],
    *,
    now: datetime,
    root_key: bytes,
    online_seconds: int = 30,
    read_log: ReadLog | None = None,
    admin: bool = False,
    together: bool = True,
    phase: EventPhase | None = None,
) -> Outcome:
    """Apply one push in the caller's transaction (module docstring); `online_seconds` reaches the handlers through
    the push context (ADR-631), and so does the hub's `read_log` (the windows of read rows,
    `agent_hub.outbox.handlers_audit`), and `admin`, the switch `admin_private_accesses` (ADR-1907), to the `usage`
    items. `phase` is what `store_first` stored of the push's events in a transaction before (rule 2). Without it a
    push that holds new events stores them last (rule 2a), and raises `EventsFirst` when it cannot; with `together`
    (rule 5) it may raise `RowsRefused`. The caller answers each with a second run."""
    found = seen(connection, device, items)
    if found.last is not None and all(item.origin_seq <= found.last for item in items):
        # only resends of committed items (a late copy, ADR-050): answered from the committed receipts, without a lock
        # and without a write - the position never moves back, and a receipt is written with its position
        replayed = plan(connection, device, items, found.last, found.receipts)
        return Outcome(acked_through=found.last, results=[Result(entry.origin_seq, "replayed") for entry in replayed])
    push = PushContext(
        connection=connection,
        device=device,
        now=now,
        root_key=root_key,
        online_seconds=online_seconds,
        read_log=read_log,
        admin=admin,
        together=together,
    )
    # the models' checks of every body that may be new, before the push takes its first lock (ADR-1191)
    parsed = parse_all([item for item in items if found.last is None or item.origin_seq > found.last])
    last = _position(push, parsed, exists=found.last is not None)
    planned = plan(connection, device, items, last, found.receipts if last == found.last else None)
    planned = claim_workvms(connection, now, planned)
    new = [entry for entry in planned if not entry.resend]
    checked: tuple[list[int], Ready] | None = None
    if phase is None:
        phase = EventPhase()
        if any(entry.item.item_kind == "event" for entry in new):
            if not takes_heads_last(push, new, parsed):
                raise EventsFirst  # rule 2: no item of this push runs in a transaction that holds a scope head
            push.heads_last = True  # rule 2a
            checked = _check_first(push, new, parsed)
    # ADR-631 section 1: the rooms of the session transitions, before an item takes the audit lock
    handlers_session.prepare(push, [entry.item for entry in new])
    handled = _run_items(push, planned, parsed, phase, last=last, checked=checked is not None)
    outcome = handled.outcome
    if handled.receipts:
        columns = [list(column) for column in zip(*handled.receipts, strict=True)]
        seqs, ready = ([], None) if checked is None else checked
        stored = _book(push, (*columns, outcome.acked_through, device), handled.rejected, ready)
        phase.stored.update(zip(seqs, stored, strict=True))
    for entry, item in handled.kept:
        if checked is not None and entry.item.item_kind == "event":
            item.stored = phase.stored[entry.origin_seq]
            run_item(item, entry.item, parsed[entry.origin_seq])  # runs no statement (`takes_heads_last`)
        _keep(outcome, item)
    return outcome
