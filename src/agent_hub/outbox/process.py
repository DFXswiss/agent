"""Processing of one outbox push (03-api.md section 6.1, ADR-013, ADR-030).

`process(connection, device, items, now=..., root_key=...)` runs in the caller's transaction and applies the rule set
to the first part of the push (rule 2); the route calls it again for the next part, in a transaction of its own:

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
   `detail.expected` = stored position + 1. The first part checks the whole push, so both refusals end it before any
   write and a refused push changes nothing. Then the work VMs of the part's new `metrics` items without a newest row
   within the raw retention are locked without waiting (`claim_workvms`, WORKVM-CAP):
   the push ends before the first new item that names a work VM another push holds now, or that would take the part
   over 256 work VMs; it is answered as after a reseal (`acked_through` = the item before, no later result).
   A `metrics` item that finds a work VM open only at its own read locks it itself, and while another push holds it
   the part is rolled back and the push ends before that item the same way (`WorkvmHeld`, `stop`): no sample is
   acknowledged that another push may turn out not to store.
2. **Consecutive parts, each complete in one transaction** (`part_of`). Every append of a workgroup waits for the
   transaction that holds its scope head, so no item may wait for a lock - the audit lock above all, which the writers
   of every other scope hold - while the push holds a head. A part that holds events and items therefore takes the
   heads last (rule 2a), and the push ends a transaction where an event meets an item that cannot stand before them.
   What a device reports of its operations and sessions - events, steps, transitions, audit rows, instructions of
   children on another device (`child_prompt`) - alternates all the time and shares a part (`JOINING_KINDS`,
   `REPORTS`, at most `REPORTS_MOST` of these, and fewer while they hold the audit lock too long,
   `agent_hub.outbox.holds`): a part for each change of the kind stored a few items a push, and a busy device fell
   minutes behind. `usage` items share it too (rule 2a), at most `USAGE_MOST` of them.
   Each part is a small push of its own, in request order: it holds the device's
   stream row, claims its work VMs, stores its events, runs its items and
   writes its receipts and the stream position, and commits all of that together. So an event is stored exactly when
   its receipt is (a second push of the device finds both, whatever it carries), and nothing behind the item a push
   ends at is stored. The route runs at most `PARTS` parts a push that hold an event or took or waited for the
   audit lock, and beside them at most `QUIET_PARTS` quiet ones (`Outcome.quiet`: measurements and `usage` items
   alone, none refused, the audit lock never taken), then answers what they stored: `acked_through` =
   the last stored item, no later result, as after a reseal, and the runner pushes the rest from there. A quiet
   part holds nothing the whole hub waits for, so it does not spend the parts that do: a `usage` item that books a
   cost of a device's key stands between the events around it in a part of its own, and while it counted like them
   a push stored two such items and ended, so a busy device fell hours behind. Once the `PARTS`
   are spent a part is stored only if it is quiet (`spent`, `PartsSpent`); another one is rolled back and ends the
   push. A failure of
   the first part fails the push; one of a later part ends it at the part before, and the runner's next push
   meets the failure as its first part. A part never acknowledges an item behind it, also when another push of the
   device stored that `origin_seq` meanwhile: only the part that takes the item compares its text with the receipt.
   What is left to wait for under a head are the common rows of rule 5, which pushes of other devices may write too.
2a. **A part with events takes the scope heads last.** It only checks its events first (`check_events`: the
   organizations' rows, no scope head), runs its items and takes the heads in its last pipeline, with the statement
   that stores the events as well (`send_events`, rule 4): no work of the hub's process lies between that lock and the
   answer of the last statement but the audit rows of its events (ADR-1191), which name the seqs. Its items take no
   lock another push waits for, or only behind the audit lock (`_free`): a part with such `REPORTS` takes that lock
   before its first item that may need it (`audits`, `PushContext.before_report`), and its `usage` and `job_memory`
   items run before the lock the whole hub waits for, also those behind a report (`_measure_first`): they read and
   write nothing a report of the part changes, except behind a transition of their own session, where they keep their
   place. Every item is answered and its rows are left in the order of the queue all the same. A part that runs again
   with a savepoint per item (rule 3) runs its items in their order. An item that names an event before it in the
   part finds it in `PushContext.arriving`. The lock order is the one of a registration
   (`agent_hub.operations.register`): organization rows, the audit lock (for `REPORTS`, a rejected item or an event
   with an audit row of its own), the rows of the items, scope heads, the common rows. When it cannot be kept after all
   - an event is refused or asks for a reseal, another call stored one of the events since the checks, a `usage` item
   wrote the limit of an access - the part is rolled back and run again shorter (`EventsFirst`, `apart`): the leading
   events alone, or the leading items without an event.
   **An event of a session never shares a part with a transition before it that ended the session** (`_ends`): whether
   the device may still write it (E7) is judged by the session as the queue left it, and the checks of a part run
   before its items. Behind that transition the event begins the next part.
2b. **A part of nothing but events** that cannot do that (one outside `JOINING_KINDS` or a refused one) stores them
   in one call (`store_events`), behind the audit lock when an audit row is to come. If the events are
   refused, the checks alone find the refused ones, before any head is locked: the first event whose refusal is
   `epoch_stale` (E6) gets `status:"reseal"` and processing stops there (`acked_through` = the
   previous item, no later item is processed and none is answered); any other content refusal (as in rule 3) rejects
   that event. Resealing is only offered for E6: the checks of `append_events` stop at the first failing rule, and
   E7 comes after E6, so an event that also breaks E7 is rejected after its reseal.
2c. **No wait for the audit lock behind a shared row.** An item of a part without events may write the limit of an
   access, which other pushes write behind the audit lock (rule 2a). Before an item that may take that lock (`audits`)
   and before a rejection such a part takes the lock without waiting (`behind_shared_row`), which also succeeds when an
   earlier item took it; so it does before it books a rejection that stood before the item with the limit. While
   another transaction holds the lock, the part is rolled back and runs again with it before its first item
   (`AuditFirst`, `audited`), unless another push stored its items meanwhile and only events are left (rule 2b). It
   happens only behind an item that reported such a write (`took_shared_row`; `access_refused` reports it also when its
   refusal keeps no limit), so a part of measurements alone takes no lock of the hub.
   **Such a rerun holds no item that takes the audit lock behind a row of its own** (`own_rows`), as the row of a VM:
   its other writers hold that row when they take the lock. The rerun ends before the first of them, or takes that one
   alone and without the lock ahead, in the order of a first run. So several of them before the item with the limit may
   cost the push one part each, while the lock is held again at each; it still runs at most `PARTS` such parts.
2d. **No wait for the audit lock without a turn.** A push whose items may append an audit row (`audits`) waits for its
   turn before it takes a thread and a connection (`agent_hub.audit.turns`). That an item of any other push is refused
   shows only while it runs: such a push takes the lock for the row `outbox.rejected` without waiting. While another
   transaction holds it, the part is rolled back (`before_refusal`, `TurnFirst`), and the push gives its thread and
   its connection back and goes on with that part in its turn, with what the part's runs before found (its limit, its
   refused item, its one rerun after a deadlock). The lock order stays: also this try comes behind the rows of the
   organizations and before the scope heads.
3. **Handlers in order.** Every other new item up to the stop runs its handler chain (`agent_hub.outbox.chains`) in
   its own savepoint, with the checked body of its kind (`agent_hub.outbox.bodies`); the bodies of all new items are
   checked before the push takes its first lock (`parse_all`, ADR-1191), and a chain of handlers that run no statement
   (`NO_STATEMENTS`: the base handler of `event`; `PushContext.quiet`: a `runtime` item that finds everything read
   already) runs without a savepoint. A content refusal (`HubError` with a
   status below 500, a body that breaks its contract, a value the database refuses as data, an audit row of the item
   that the audit chain refuses or a model refusal of one of its values - `DATA_REFUSALS`) rolls the savepoint back and
   acknowledges the item as `rejected` with the error code (`request_invalid` when the refusal is no `HubError`; a
   `session_transition` the state machine refused also names the hub's state of the session, `state`, and is logged
   with both states, HOT-44); the sequence continues. The step of a start the hub took before, ahead of the queue
   (`agent_hub.outbox.ahead`), is acknowledged `replayed` with its receipt and changes nothing but a missing or former
   VM of the session (`agent_hub.outbox.handlers_session`). A single item's
   content never fails the whole push; a failure of the hub's own state (any other exception, also a plain
   `ValueError`) always does. The route runs a part first without these savepoints (`bare`): each costs two
   statements while the part holds the audit lock that the pushes of all devices wait for, and it is needed only for
   an item that is refused. Such an item ends the part (`SavepointsFirst`), which is rolled back and runs again with
   a savepoint per item, so it is answered, logged and audited as before. An item that wrote nothing is refused in its
   place, since there is nothing to undo: one whose chain runs no statement, a `session_transition` the state machine
   refused (`agent_hub.sessions.transitions.TransitionRefused`) and a `metrics` item whose samples are not the device's
   (`ItemContext.unwritten`). A device whose queue is late reports many steps of sessions the hub ended meanwhile, and
   each of them ran its part twice under the lock the whole hub waits for. The rows such an item locked stay locked to
   the part's commit, as those of an item that is taken.
3a. **Kinds that are no longer kept.** A new `event` item of a kind of `UNLOGGED_KINDS` (work VMs are not logged,
   ADR-3022) is acknowledged `ok` with its receipt and leaves nothing else: it is neither checked nor stored, no
   handler runs, no scope head is taken for it and it ends no part. A runner from before that rule still sends such
   items; refusing them would write an audit row each and keep the push from rule 2a.
3b. **Tasks once.** The tasks of the operation steps and of the session transitions the part applied, and of the waiting
   prompts it withdrew or the guest refused (ADR-4783), are settled after its last item, each once and all together
   (`ItemContext.settles` and `PushContext.owed`, `agent_hub.sessions.taskstate.settle_all`): behind the audit lock
   those items took, before the scope heads. Settled per step they were most of the statements of a part, and the whole
   hub waits for that lock.
   **No state a transition brought is skipped** (`_settles_first`): before a transition that takes a session of such a
   task to another state than the transitions that left it, or to `working`, before a step of an operation of such a
   task, and before an item whose handler may read the derived task, the tasks left so far are settled. So a task whose
   turn ended, or whose working session is held, is at rest or waits before its accepted operation or another session of
   it puts it to work again; a turn that began and ended within one part still ends for the people who wait for it, and
   a task its agent reported done is booked before its next turn.
3c. **Audit rows together.** In a part without savepoints that holds the audit lock, the rows of its `audit` items, of
   its operation steps and of its transitions that leave their task to the part (rule 3b) are kept
   (`agent_hub.audit.chain.held`, `agent_hub.outbox.handlers_audit`) and appended in one append after its last item,
   before the tasks are settled: one lock statement, one read of the chain's head and one insert for all of them
   instead of three statements per item under the lock the whole hub waits for (ADR-1191). A kept row joins an earlier
   append of the part on the same connection, before that one's rows, so every row keeps its place in the chain. The
   kept rows are appended before every other item (`_reads_no_chain`), before tasks are settled ahead of an item (rule
   3b) and before a delivered ping is marked: what such an item
   reads of the chain (the refused prompts a failed session leaves, `agent_hub.sessions.prompts`) holds the rows of
   the items before it, as if each had appended its own. The first such row of a part that does not hold the lock yet
   is appended alone and takes it, as before. When the database refuses a kept row as data, the part runs again with
   savepoints (`SavepointsFirst`), where every row is appended by its own item.
4. **Bookkeeping.** One `outbox.rejected` audit row per rejected item (all of them in one append, in the order of the
   items), then one receipt per stored item (`ok` or `rejected`, ADR-030) and `device_stream.last_origin_seq` = the
   last stored item, in one statement (`RECEIPTS`) - all in the same transaction.
5. **What the items wrote together.** What the `runtime` items read is read once per push with rule 1
   (`agent_hub.outbox.runtime`), and what the `runtime` and `usage` items add to counters
   (`ItemContext.together`) is written last, the rows of one key summed and in the order of their keys, the writers in
   one fixed order (ADR-1191). When the database refuses such a row as data, the part is rolled back and run again
   with half of its new items (`RowsRefused`, `limit`) until it stores or holds one new item alone: that one is at
   fault, and the part runs once more and rejects it without its handlers (`refused`). The items behind it follow in
   the next part. So these rows stay the last writes of every run, behind the audit lock. The receipts, the audit
   rows and these rows go out in one pipeline (`_book`): almost none of their answers is read, so they cost one wait,
   not one each (two with a rejected item, whose audit row needs the chain's head).

`acked_through` is the stream position after the part, at most the part's last item (rule 2); only a push that is one
part names a position beyond its items (a late copy). The returned `Outcome` holds the response, the effects to
send after the commit (`Outcome.flush`, which also queues the `session` frames of `usage` items on the notification
worker) and the work the items left for after it (`Outcome.follow`: writes, on a connection of their own each, because
this one may hold the lock of the audit chain from an item on). No item can rely on the push holding that lock,
so a handler that locks rows which a holder of the audit lock may wait for takes the audit lock itself first
(`agent_hub.outbox.handlers_operation`). Server-side failures (`5xx`
refusals, lost database connections) fail the part; the runner retries what is not acknowledged.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable, Collection, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

import psycopg
import pydantic

from agent_hub.audit.chain import (
    AuditRow,
    AuditRowInvalid,
    append_audits,
    append_held,
    held,
    wait_audit_lock,
)
from agent_hub.audit.eventbatch import BATCHED_KINDS
from agent_hub.errors import HubError
from agent_hub.events.store import (
    Ready,
    StoredEvent,
    append_events,
    check_alone,
    check_events,
    first_events,
    send_events,
)
from agent_hub.models import dfx
from agent_hub.monitoring.rollup import RAW_RETENTION
from agent_hub.outbox import base, handlers_audit, handlers_event, handlers_operation, handlers_session, runtime
from agent_hub.outbox.base import Connection, EventsFirst, ItemContext, Owed, PartsSpent, PushContext, SavepointsFirst
from agent_hub.outbox.bodies import (
    METRICS_WORKVMS,
    AuditBody,
    EventBody,
    OperationTransitionBody,
    RawItem,
    RuntimeBody,
    SessionTransitionBody,
    UsageBody,
    parse,
)
from agent_hub.outbox.chains import chains
from agent_hub.outbox.holds import Pace
from agent_hub.sessions.derive import FINAL
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, settle_all
from agent_hub.sessions.transitions import TransitionRefused

if TYPE_CHECKING:
    from agent_hub.clock import Clock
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
    following: int | None = None
    """Where the next part of the push begins (the index of its first item); None when the push ends here: every item is
    answered, an event asks for a reseal or a work VM is held by another push."""
    reads: set[tuple[Any, ...]] = field(default_factory=set)
    """The read keys whose first row the push appended so far (`PushContext.reads`), for its next part."""
    quiet: bool = False
    """The part held no event and neither took nor waited for the audit lock (rule 2): none of its new items may
    take it (`audits`), none was refused and no rule took it ahead or behind a shared row. Such a part spends none
    of the push's `PARTS` (`QUIET_PARTS`). A part answered from the receipts alone is not counted as one."""
    held: tuple[int, float] | None = None
    """The reports of a part that took the audit lock for them, and when it had the lock (`time.perf_counter`): the
    route tells `PACE` after the commit. None for every other part, and not joined."""

    @property
    def stores(self) -> bool:
        """An item was stored, with its receipt (rule 4). A part may commit without one: another push holds the work VM
        of its first new item, its first event asks for a reseal, or it holds nothing but resends (the step of a start
        the hub took ahead of the queue counts as one, `agent_hub.outbox.ahead`)."""
        return any(result.status in ("ok", "rejected") for result in self.results)

    def join(self, part: Outcome) -> None:
        """Add the next part of the push, whose transaction committed."""
        self.acked_through, self.following, self.reads = part.acked_through, part.following, part.reads
        self.results.extend(part.results)
        self.effects.extend(part.effects)
        self.after.extend(part.after)
        self.notices.extend(part.notices)
        self.later.extend(part.later)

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
    """The outcome of rule 2b: stored events, rejected event items and the item that needs a reseal."""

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
CLAIM = base.CLAIM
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


def claim_workvms(push: PushContext, planned: list[Planned]) -> list[Planned]:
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
    never hold that device's pushes back. `now` is from before the push waited, and the rollup may have pruned the
    samples behind such a newest row since: the item that finds its work VM open at its own read takes the lock
    itself before it writes (`handlers_metrics.hold`), so it skips the IDs locked here (`PushContext.claimed`).
    A lock taken here is no claim yet: the push may still drop its samples of that work VM in its checks, be refused
    or be rolled back. So a push that meets it never takes it for a stored sample: it ends before its item, here or
    at the item's own lock (`WorkvmHeld`), and reads what was committed with its next push.
    Returns the items to process."""
    connection, now = push.connection, push.now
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
    push.claimed = frozenset(ids - held)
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
"""The parsed `event` items of a part, each with its `origin_seq`, in request order."""


UNLOGGED_KINDS = frozenset({"workvm.run", "workvm.state"})
"""The event kinds a push may still carry but the hub no longer keeps (rule 3a, ADR-3022). Their stored events stay and
stay readable, so the kinds stay in the kind matrix (`agent_hub.log.events`)."""


def _kind(event: object) -> str | None:
    """The kind an event's unchecked header names; None for a header without one."""
    header = event.get("header") if isinstance(event, dict) else None
    kind = header.get("kind") if isinstance(header, dict) else None
    return kind if isinstance(kind, str) else None


JOINING_KINDS = BATCHED_KINDS | {
    "session.status",
    "session.error",
    "test.run",
    "browser.action",
    "browser.state",
    "mac.state",
}
"""The event kinds a part may store beside its items (rule 2a): what a device reports of its sessions and operations.
Those outside `BATCHED_KINDS` get an audit row of their own, so their part takes the audit lock before the scope heads
(`agent_hub.events.store.send_events`): before its first item that may need it (`PushContext.before_report`), or
before its first item at all when it runs again with the lock first (rule 2c).
Every other kind stands only beside events (rule 2b): a `ci.check` is checked
again under the lock of its run, and a handler may read a `prompt` or a `task.*` event, which has to be stored then."""


def _joins(event: object) -> bool:
    """The event may be stored after the items of its part (`JOINING_KINDS`), as its unchecked header says."""
    return _kind(event) in JOINING_KINDS


def _unlogged(body: object) -> bool:
    """The checked body is an event the hub no longer keeps (rule 3a)."""
    return isinstance(body, EventBody) and _kind(body.event) in UNLOGGED_KINDS


PARTS = 4
"""The most parts one push runs that hold an event or took or waited for the audit lock (rule 2). A part costs about
ten statements, so the time of a push that alternates between events and items that may wait stays bounded; what is
left comes with the runner's next push. Eight parts took up to 130.3 ms in an idle test VM, over the 100 ms a request
had then."""
QUIET_PARTS = 4
"""The most quiet parts one push runs beside its `PARTS` (`Outcome.quiet`, rule 2), so a push runs at most
`PARTS + QUIET_PARTS` parts. A quiet part holds no scope head and never the audit lock, the one lock every writer
of the hub waits for, so it is not what `PARTS` bounds; it is bounded all the same, by a number of its own, because
each part is a transaction of about ten statements and the request has one maximum. Four, because a push that
alternates between events and `usage` items that book a charge then stores as many of these as it may store parts
with events: counted among the `PARTS` they ended a push after two of them, and a device with more than two per
push fell hours behind. A quiet part beyond them counts among the `PARTS`, as every part did before."""
REPORTS = frozenset({"audit", "child_prompt", "operation_transition", "session_transition"})
"""The items that share a part with events although they take locks (rule 2a): a part with events takes the audit lock
before its first item when it holds one of them, and the scope heads last. A part without an event takes no lock ahead:
there each handler takes its own, and the answer of an instruction (`child_prompt`, `accepted` or `refused`) takes the
instruction's row without the audit lock. The next attempt of a refused child writes that row behind the audit lock
(`agent_hub.sessions.child_retry`); a routed instruction takes the audit lock before the child's task and session."""
REPORTS_MOST = 16
"""The most `REPORTS` of a part with events: the part holds the audit lock, which is one for the whole hub, for their
statements. `PACE` takes fewer while they hold it too long."""
STEPS = frozenset({"operation_transition", "session_transition"})
"""The `REPORTS` whose handlers run many statements behind the audit lock each: also a part without an event holds at
most as many as `PACE` says. The rows of `audit` items are appended together (rule 3c)."""
PACE = Pace(REPORTS_MOST)
"""How many reports the next part of any push may hold (`agent_hub.outbox.holds`)."""
USAGE_MOST = 32
"""The most `usage` items of a part with events. Each runs four or five statements of its own, behind the audit lock
when a transition of its session stands before it (`_measure_first`), so without a bound a push of 249 events and 249
of them ran 1275 statements in one part. With it a push stores at most `PARTS` times as many beside its events,
whatever the runner sends."""


def audits(item: RawItem) -> bool:
    """The item may append an audit row of its own or wait for the audit lock, as its unchecked body says. Only the
    measurements surely do not - `metrics`, `job_memory`, `usage` and the `runtime` of a VM; a dedicated Mac's may start
    a booking - and the events whose audit row is written for a batch of them later (`BATCHED_KINDS`) or that are not
    kept."""
    if item.item_kind == "event":
        return _kind(item.body.get("event")) not in BATCHED_KINDS | UNLOGGED_KINDS
    if item.item_kind == "runtime":
        return item.body.get("vm_kind") == "mac"
    return item.item_kind not in ("job_memory", "metrics", "usage")


LOCK_FREE = frozenset({"central_channel", "dfx_key_state", "operator_quota", "relay_key", "run_usage"})
"""The kinds outside `REPORTS` whose handlers never take the audit lock: they add a row or write the device's own one,
which its stream row serialises, or write nothing (`agent_hub.models.outbox`), or write the rows a `usage` item writes
(`run_usage`, `agent_hub.central.runs`). They may share a part with any item that takes the lock first (`own_rows`)."""


def own_rows(item: RawItem) -> bool:
    """The item may take the audit lock behind a row whose other writers hold it when they take that lock: the VM's
    (`vm_state`, `agent_hub.vmswitch.service`), the owner's principal (`access_observation`,
    `agent_hub.credentials.records.lock_owner`) or a record's (`quota`). So says every kind that may audit but the
    `REPORTS`, whose rows come behind the lock, and the `LOCK_FREE` ones. A part that runs again with the lock first
    never holds one (rule 2c)."""
    return item.item_kind not in REPORTS | LOCK_FREE | {"event"} and audits(item)


def _ends(item: RawItem) -> str | None:
    """The session a `session_transition` ends, as its unchecked body says; None for every other item."""
    state, session = item.body.get("state"), item.body.get("session_id")
    if item.item_kind != "session_transition" or not isinstance(state, str) or state not in FINAL:
        return None
    return session if isinstance(session, str) else None


def _session(event: object) -> str | None:
    """The session an event's unchecked header names; None for a header without one."""
    header = event.get("header") if isinstance(event, dict) else None
    session = header.get("session") if isinstance(header, dict) else None
    return session if isinstance(session, str) else None


def part_of(
    items: Sequence[RawItem],
    last: int,
    free: Callable[[RawItem], bool],
    unlogged: Callable[[RawItem], bool],
    most: int = REPORTS_MOST,
) -> int:
    """How many of `items` the first part of the push takes (rule 2): up to the first that cannot share a transaction
    with those before it. An event outside `JOINING_KINDS` stands only beside events; every other event also beside
    items that are `free` to share a part with events, of which at most `most` are `REPORTS` and at most
    `USAGE_MOST` are `usage` items, and never behind the end of its session (`_ends`). Without an event too a part holds
    at most `most` `STEPS`. A resend (at or below `last`) and an `unlogged` event (rule 3a) take no lock at all."""
    events = alone = others = False
    reports = steps = usages = 0
    ended: set[str] = set()
    unasked: list[RawItem] = []  # `free` may read the device's row: asked only where an event meets an item
    for at, item in enumerate(items):
        if item.origin_seq <= last or unlogged(item):
            continue
        if item.item_kind == "event":
            own = not _joins(item.body.get("event"))
            if (own and others) or not all(free(before) for before in unasked):
                return at
            if reports > most or usages > USAGE_MOST:
                return at
            if ended and _session(item.body.get("event")) in ended:
                return at
            events, alone = True, alone or own
            unasked.clear()
        else:
            reports += item.item_kind in REPORTS
            steps += item.item_kind in STEPS
            usages += item.item_kind == "usage"
            if alone or steps > most or (events and (reports > most or usages > USAGE_MOST or not free(item))):
                return at
            others = True
            if (session := _ends(item)) is not None:
                ended.add(session)
            if not events:
                unasked.append(item)
    return len(items)


def store_events(push: PushContext, new: Sequence[Planned], parsed: dict[int, object]) -> EventPhase:
    """Rule 2b (module docstring): store the events of a part that holds nothing else; `parsed` holds the checked
    bodies of `parse_all`.

    All of them are stored in one `append_events` call. When an event is refused, the refused ones are found by the
    checks alone, before any head is locked (`_accepted`), and the others are stored together. The audit rows of the
    refused events follow while the part holds the heads, so the audit lock then comes before the heads."""
    phase = EventPhase()
    candidates: Candidates = []
    for planned in new:
        try:
            body = cast(EventBody, body_of(parsed[planned.origin_seq]))
        except HubError as error:
            phase.rejected[planned.origin_seq] = error.code
            continue
        candidates.append((planned.origin_seq, body.event))
    stored = _store_together(push, phase, candidates)
    if stored is None:
        candidates = _accepted(push, phase, candidates)
        stored = _store_together(push, phase, candidates)
    if stored is None:  # refused only beside another event of the part, or under the locks
        _store_each(push, phase, candidates)
    else:
        phase.stored.update((seq, item) for (seq, _event), item in zip(candidates, stored, strict=True))
    return phase


def _store_together(push: PushContext, phase: EventPhase, candidates: Candidates) -> list[StoredEvent] | None:
    """The events stored in one `append_events` call in a savepoint; None when the call refuses one of them. A push
    without a turn takes the audit lock for the rows of the refused ones (rule 2d) where the call would wait for it:
    behind the organizations' rows, which their writers hold before they take it, and before the scope heads."""
    if not candidates:
        return []
    audited = push.audited
    try:
        with push.connection.transaction():
            return append_events(
                push.connection,
                [event for _seq, event in candidates],
                str(push.device),
                now=push.now,
                root_key=push.root_key,
                origin_seqs=[seq for seq, _event in candidates],
                audits=bool(phase.rejected),
                before_audit=push.before_refusal if phase.rejected else None,
            )
    except HubError as error:
        _content_refusal(error)
    except DATA_REFUSALS:
        pass  # one of the events is refused for its content: the caller finds it
    push.audited = audited  # the end of the savepoint gave back a lock it took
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
    of the part that contradict each other, a run of a `ci.check` bound meanwhile). The heads stay held from the first
    stored event on, so the audit lock is taken before it: one of the events will be refused, with an audit row. The
    organizations' rows are held since `_accepted`."""
    push.before_refusal()
    wait_audit_lock(push.connection)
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


NO_STATEMENTS = frozenset({handlers_event.handle})
"""Handlers that run no statement: the event handler only keeps the announcement for after the commit (its event was
stored by its part). A chain of only such handlers needs no savepoint, which would cost two statements per item
(ADR-1191)."""


def run_item(item: ItemContext, raw: RawItem, parsed: object | None = None) -> Refusal | None:
    """Rule 3 for one item: None when its chain applied, else its content refusal. A refused session transition is
    logged with the hub's and the reported state and the code (IDs and states only, HOT-44). `parsed` is the item's
    entry of `parse_all` (None parses its body here). In a part that runs its items without a savepoint each
    (`PushContext.bare`) a refusal of an item that may have written is `SavepointsFirst` instead: nothing is logged or
    answered for it before the part has run again."""
    silent = True
    try:
        body = parse(raw.item_kind, raw.body) if parsed is None else body_of(parsed)
        chain = chains()[raw.item_kind]
        silent = raw.origin_seq in item.push.quiet or NO_STATEMENTS.issuperset(chain)
        with nullcontext() if silent or item.push.bare else item.connection.transaction():
            for handler in chain:
                handler(item, body)
    except TransitionRefused as error:
        code = _content_refusal(error)  # raised before the step wrote anything: refused in its place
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
        code = _content_refusal(error)
        _undone(item, silent or item.unwritten, error)
        return Refusal(code)
    except DATA_REFUSALS as error:
        _undone(item, silent, error)
        return Refusal(_poison(item.device, item.origin_seq, raw.item_kind, error))
    return None


def _undone(item: ItemContext, silent: bool, error: Exception) -> None:
    """`SavepointsFirst` for a content refusal of an item that may have written outside a savepoint
    (`PushContext.bare`): only a rollback of the whole part undoes what the item wrote, and a statement the database
    refused has ended the transaction. A `silent` item left nothing and is refused in its place."""
    if item.push.bare and not silent:
        raise SavepointsFirst from error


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


def keep(outcome: Outcome, item: ItemContext) -> None:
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


def _leave_task(item: ItemContext) -> None:
    """The task an applied session transition leaves to be derived (`ItemContext.owes`, rule 3b). A step of an operation
    of such a task (`ItemContext.settles`) is no end of a turn: what it lets be booked needs the device's proof."""
    owed = item.push.owed
    if item.owes is not None:
        task, state, turn = item.owes
        left = owed.setdefault(task, Owed(state))
        left.effects.append(item.effects)
        left.turn = turn
    for task in item.settles:
        if task in owed:
            owed[task].turn = None


READS_NO_TASK = frozenset({"event", "job_memory", "metrics", "operation_transition", "runtime", "usage"})
"""The kinds whose handlers read nothing a session's transition changes only through the derivation of its task: its
state, its waits and its attention record (`_settles_first`). The end of an operation asks whether its task is closed,
which the derivation of a task with a running operation never does. The step of an operation changes what its own task
is derived from, so `_settles_first` asks for that one all the same."""


def _settles_first(push: PushContext, item: RawItem) -> bool:
    """The tasks the transitions so far left are settled before this item (rule 3b): a transition of a session of one of
    them to another state or to `working`, a step of an operation of one of them, or an item whose handler may read the
    derived task - of the audit rows every one but a session's read of the platform. A session left `working` is no
    exception for the step or for another session that begins to work: one that is held or interrupted waits all the
    same, and one without an access rests (`agent_hub.sessions.work`)."""
    if not push.owed:
        return False
    if item.item_kind == "operation_transition":
        return push.step_tasks.get(str(item.body.get("operation_id"))) in push.owed
    if item.item_kind in READS_NO_TASK:
        return False
    if item.item_kind == "audit":
        return not str(item.body.get("action")).startswith(handlers_audit.READ_PREFIX)
    if item.item_kind != "session_transition":
        return True
    session = handlers_session.session_of(item)
    left = None if session is None else push.owed.get(push.tasks.get(session, session))
    return left is not None and (left.state != item.body.get("state") or left.state == "working")


def _reads_no_chain(item: RawItem) -> bool:
    """The item's handler reads no row of the audit chain that an item before it in the part may have kept (rule 3c): an
    `audit` item, which appends the kept rows itself before it marks a ping, the step of an operation and a transition
    that does not end its session. The end of one asks the chain for its refused prompts
    (`agent_hub.sessions.prompts`)."""
    return item.item_kind in STEPS | {"audit"} and _ends(item) is None


FREE_KINDS = frozenset({"event", "job_memory", "metrics", "runtime", "usage"}) | REPORTS
"""The kinds that may share a part with an event (`_free`)."""


def _free(push: PushContext, item: RawItem, body: object) -> bool:
    """The item may share its part with events (rule 2a). It takes no lock other writers wait for before the end of the
    part - a `metrics` item, a `job_memory` item (it adds a row of the pushing device alone), a `runtime` item that
    runs no statement (`PushContext.quiet`) and a `usage` item that books no cost of a device's key (its charge on a
    platform device is written at the end of the part, `agent_hub.billing.charges`) -
    or only locks behind the audit lock, which the part takes before the first of them (`REPORTS`)."""
    if item.item_kind not in FREE_KINDS:
        return False
    if isinstance(body, Unparsed):  # refused in its place, by nothing but its rejection
        return True
    if isinstance(body, RuntimeBody):
        return item.origin_seq in push.quiet
    if isinstance(body, UsageBody):
        # an org device's cost of platform access weighs on its key's row; a platform device has no such key
        weighs = body.access_origin == dfx.PLATFORM and body.delta.cost_micro_usd != 0
        return not weighs or push.platform_device()
    return True


def _checked(push: PushContext, candidates: Candidates) -> Ready:
    """The checks of the part's events without a scope head; `EventsFirst` when one of them is refused, which rule 2b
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
    """Rule 2a: the checks of the part's events (`_checked`), their `origin_seq`s first."""
    events = [(entry.origin_seq, cast(EventBody, parsed[entry.origin_seq]).event) for entry in new]
    return [seq for seq, _event in events], _checked(push, events)


def _arriving(new: Sequence[Planned], parsed: dict[int, object]) -> dict[str, tuple[int, str, str]]:
    """`PushContext.arriving` of the part's checked events; of two with one ID the first."""
    found: dict[str, tuple[int, str, str]] = {}
    for entry in new:
        header = cast(EventBody, parsed[entry.origin_seq]).event["header"]
        found.setdefault(header["id"], (entry.origin_seq, header["kind"], header["ref"]))
    return found


def _take_events(
    push: PushContext, new: Sequence[Planned], parsed: dict[int, object], phase: EventPhase, *, mixes: bool
) -> tuple[EventPhase, tuple[list[int], Ready] | None]:
    """The events among the part's `new` items: checked alone, to be stored behind the items (rule 2a: the second
    value), or stored here when the part holds nothing else (rule 2b: the phase). `EventsFirst` for a refused event
    beside other items."""
    events = [entry for entry in new if entry.item.item_kind == "event"]
    if not events:
        return phase, None
    bodies = [parsed[entry.origin_seq] for entry in events]
    if mixes and all(isinstance(body, EventBody) and _joins(body.event) for body in bodies):
        push.heads_last = True
        checked = _check_first(push, events, parsed)
        push.arriving = _arriving(events, parsed)
        return phase, checked
    if len(events) < len(new):
        raise EventsFirst
    return store_events(push, events, parsed), None


class RowsRefused(Exception):
    """The database refused, as data, a row the items of the push left to be written together (`_book`), for example
    a counter that would overflow. `origin_seqs` are the new items of the part. The caller rolls the part back and
    runs it again: with at most half as many new items (`limit`), or, when it held one alone, with that one `refused`.
    Exactly the item at fault is rejected, and every run writes the common rows last (rule 5)."""

    def __init__(self, origin_seqs: Sequence[int]) -> None:
        super().__init__()
        self.origin_seqs = tuple(origin_seqs)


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
    an event another call stored since the checks, runs the part again, shorter (`EventsFirst`)."""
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
        _device, seqs, kinds, *_rest = receipts
        if len(seqs) == 1:  # the item at fault, rejected by the next run
            _poison(push.device, seqs[0], kinds[0], error)
        raise RowsRefused(seqs) from error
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
    cut: int | None = None
    """Where among the part's items it ended because its time was up (`_time_is_up`); None when it ran them all."""


MEASURED = frozenset({"job_memory", "usage"})
"""The items `_measure_first` runs ahead of the reports of their part: each names one session and reads of what a report
may change that session's row alone (`agent_hub.outbox.base.session_facts`: its device, model access and model)."""


def _measure_first(
    push: PushContext, planned: Sequence[Planned], parsed: dict[int, object], phase: EventPhase
) -> dict[int, ItemContext]:
    """Rule 2a: the `MEASURED` items of a part that takes the audit lock for its reports, run before it takes it, by
    `origin_seq`. The whole hub waits for that lock, and a report at the head of a part held it for the up to
    `USAGE_MOST` `usage` items behind it, four or five statements each. An item behind a `session_transition` of its own
    session stays in its place, and so does one whose body is refused. Only for a part without savepoints: there a
    refused item ends the run (`SavepointsFirst`), and the next one takes the items in their order."""
    found: dict[int, ItemContext] = {}
    if not (push.bare and push.reports) or push.audited:
        return found
    changed: set[str] = set()
    for entry in planned:
        kind, seq = entry.item.item_kind, entry.origin_seq
        if entry.resend or seq in phase.rejected:
            continue
        session = str(entry.item.body.get("session_id")).lower()
        if kind == "session_transition":
            changed.add(session)
        elif kind in MEASURED and session not in changed and not isinstance(parsed[seq], Unparsed):
            item = ItemContext(push=push, origin_seq=seq, item_kind=kind, stored=None)
            refusal = run_item(item, entry.item, parsed[seq])
            assert refusal is None  # a refusal of an item that runs statements is `SavepointsFirst` here
            found[seq] = item
    return found


def _time_is_up(push: PushContext, handled: Handled, measured: Collection[int], item: RawItem) -> bool:
    """The part has held the audit lock for `PACE.items_seconds` with at least one item to store, so it ends before
    `item`, a step: what is behind it comes with the next part, in which the other writers of the hub had their turn.
    Never before an item `_measure_first` ran ahead: what that one wrote is stored with this part."""
    return (
        push.locked_at is not None
        and item.item_kind in REPORTS
        and bool(handled.receipts)
        and time.perf_counter() - push.locked_at >= PACE.items_seconds
        and all(seq < item.origin_seq for seq in measured)
    )


def _stored_events(
    checked: tuple[list[int], Ready] | None, handled: Handled, planned: Sequence[Planned]
) -> tuple[list[int], Ready | None]:
    """The checked events of the part that it stores, their `origin_seq`s first: those before the item it ended at."""
    if checked is None:
        return [], None
    seqs, ready = checked
    if handled.cut is None:
        return seqs, ready
    kept = [seq for seq in seqs if seq < planned[handled.cut].origin_seq]
    return kept, first_events(ready, len(kept))


def _run_in_place(push: PushContext, handled: Handled, raw: RawItem, item: ItemContext, body: object) -> Refusal | None:
    """The handlers of an item in its place among the part's items, behind the locks and the appends it needs first."""
    if audits(raw):
        push.before_report()
        push.behind_shared_row()
    if raw.item_kind in STEPS:
        push.before_step()
    settles = _settles_first(push, raw)
    if settles or not _reads_no_chain(raw):
        append_held(push.connection)  # rule 3c: its handler, or what settles a task, may read the chain
    if settles:
        handled.kept[-1][1].effects.extend(_settle(push, ()))  # sent behind what the items so far send
    shared = push.shared
    refusal = run_item(item, raw, body)
    if refusal is not None:
        push.shared = shared  # the end of its savepoint gave back the rows it wrote
    return refusal


def _run_items(
    push: PushContext,
    planned: Sequence[Planned],
    parsed: dict[int, object],
    phase: EventPhase,
    *,
    last: int,
    checked: bool,
    unlogged: Collection[int] = (),
) -> Handled:
    """Rule 3: every item up to the stop, in its order, but for those `_measure_first` ran ahead of the lock. With
    `checked` (rule 2a) the events are stored later, and their handlers run then (`process`). The items of `unlogged`
    (rule 3a) get their answer and receipt alone."""
    outcome = Outcome(acked_through=last, results=[])
    handled = Handled(outcome)
    measured = _measure_first(push, planned, parsed, phase)
    for at, entry in enumerate(planned):
        seq = entry.origin_seq
        if entry.resend:
            outcome.results.append(Result(seq, "replayed"))
            continue
        if _time_is_up(push, handled, measured, entry.item):
            handled.cut = at
            break
        if seq == phase.reseal:
            outcome.results.append(Result(seq, "reseal"))
            break
        code = phase.rejected.get(seq)
        refusal = None if code is None else Refusal(code)
        answer = "ok"
        if refusal is None and seq not in unlogged:
            stored = phase.stored.get(seq)
            ran = measured.get(seq)
            item = ran or ItemContext(push=push, origin_seq=seq, item_kind=entry.item.item_kind, stored=stored)
            if ran is None and not (checked and entry.item.item_kind == "event"):
                refusal = _run_in_place(push, handled, entry.item, item, parsed[seq])
            if refusal is None:
                _leave_rows(item)
                _leave_task(item)
                handled.kept.append((entry, item))
                answer = item.status
        code = None if refusal is None else refusal.code
        if refusal is None:
            outcome.results.append(Result(seq, answer))
        else:
            push.behind_shared_row()  # its `outbox.rejected` row
            outcome.results.append(Result(seq, "rejected", refusal.code, refusal.state))
            handled.rejected.append((entry, refusal.code))
        status = "ok" if code is None else "rejected"
        handled.receipts.append((push.device, seq, entry.item.item_kind, entry.digest, status, code, push.now))
        outcome.acked_through = seq
    push.before_report()  # no report ran its handlers: the lock still before the tasks, the audit rows and the heads
    return handled


def _with_rows(push: PushContext, run: Callable[[], Handled]) -> Handled:
    """Rule 3c: `run()`, the items of the part, with the audit rows they keep appended in one append at its end, before
    the tasks are settled. Only a part without savepoints keeps rows. A kept row the database refuses as data ends the
    part (`SavepointsFirst`): with savepoints every row is appended by its own item, which is then refused alone."""
    if not push.bare:
        return run()
    try:
        with held(push.connection):
            return run()
    except DATA_REFUSALS as error:
        raise SavepointsFirst from error


def _settle(push: PushContext, kept: Sequence[tuple[Planned, ItemContext]]) -> Effects:
    """Rule 3b: the tasks the items of `kept` name (`ItemContext.settles`) and those the session transitions left since
    the last call settled, each once; what to send of them after the commit."""
    effects = Effects()
    owed, push.owed = push.owed, {}
    tasks = {task for _entry, item in kept for task in item.settles} | owed.keys()
    settle_all(
        push.connection,
        sorted(tasks),
        push.now,
        Actor("device", push.device),
        effects,
        touched=owed.keys(),
        recorded=[sent for left in owed.values() for sent in left.effects],
        turns_ended={left.turn for left in owed.values() if left.turn is not None},
    )
    return effects


def _shortened(planned: Sequence[Planned], limit: int) -> int:
    """How many of `planned` a part of at most `limit` new items takes: up to the first new item over it."""
    taken = 0
    for at, entry in enumerate(planned):
        if not entry.resend:
            if taken == limit:
                return at
            taken += 1
    return len(planned)


def _without_own_rows(planned: Sequence[Planned]) -> int:
    """How many of `planned` a part takes that runs again with the audit lock first (rule 2c): up to the first new item
    with `own_rows`, or only that one when it is the first new item."""
    begun = False
    for at, entry in enumerate(planned):
        if entry.resend:
            continue
        if own_rows(entry.item):
            return at if begun else at + 1
        begun = True
    return len(planned)


def _before(planned: Sequence[Planned], stop: int | None) -> list[Planned]:
    """The items of `planned` before the new item `stop`, where the push ends (`WorkvmHeld`); all of them without one,
    and when another push of the device stored that item meanwhile, which makes it a resend."""
    for at, entry in enumerate(planned):
        if stop is not None and not entry.resend and entry.origin_seq == stop:
            return list(planned[:at])
    return list(planned)


def _taken(planned: Sequence[Planned], limit: int | None, *, audited: bool) -> int:
    """How many of `planned` the part takes after what its earlier runs found (`process`: `limit`, `audited`)."""
    size = len(planned) if limit is None else _shortened(planned, limit)
    return _without_own_rows(planned[:size]) if audited else size


def loud(item: RawItem) -> bool:
    """The item keeps its part from being quiet (`Outcome.quiet`), as its unchecked body says: an event the hub keeps,
    or an item that may take the audit lock (`audits`)."""
    if item.item_kind == "event":
        return _kind(item.body.get("event")) not in UNLOGGED_KINDS
    return audits(item)


def _quiet(new: Sequence[Planned], *, spent: bool) -> bool:
    """Whether none of the part's `new` items keeps it from being quiet (`loud`). A part that is not raises
    `PartsSpent` when the push has `spent` its `PARTS`, before it takes any lock but the device's stream row and its
    work VMs, which the rollback gives back."""
    quiet = not any(loud(entry.item) for entry in new)
    if spent and not quiet:
        raise PartsSpent
    return quiet


def _prepare(push: PushContext, new: Sequence[Planned], parsed: dict[int, object]) -> None:
    """Before an item takes the audit lock: the rooms of the session transitions (ADR-631 section 1), the tasks of the
    operation steps behind one (`_settles_first`), and what the first `audit` item of the part reads for all of them
    (`agent_hub.outbox.handlers_audit`)."""
    handlers_session.prepare(push, [entry.item for entry in new])
    bodies = [parsed[entry.origin_seq] for entry in new]
    moved = False
    stepped: set[str] = set()
    for body in bodies:
        if isinstance(body, SessionTransitionBody):
            moved = True
        elif moved and isinstance(body, OperationTransitionBody):
            stepped.add(body.operation_id)
    if stepped:
        push.step_tasks = handlers_operation.tasks_of(push.connection, stepped)
    push.audit_bodies = [body for body in bodies if isinstance(body, AuditBody)]
    push.turned = frozenset(UUID(body.session_id) for body in bodies if isinstance(body, SessionTransitionBody))


def _reached(items: Sequence[RawItem]) -> int:
    """The last `origin_seq` of the items a push compared or took so far: the most it may acknowledge (rule 2)."""
    return max(item.origin_seq for item in items)


def _keep_all(handled: Handled, parsed: dict[int, object], phase: EventPhase, *, checked: bool) -> None:
    """What the applied items send after the commit, in their order; with `checked` (rule 2a) the handlers of the events
    run here, behind their storing."""
    for entry, item in handled.kept:
        if checked and entry.item.item_kind == "event":
            item.stored = phase.stored[entry.origin_seq]
            run_item(item, entry.item, parsed[entry.origin_seq])  # runs no statement (`NO_STATEMENTS`)
        keep(handled.outcome, item)


def _told(push: PushContext, handled: Handled, settled: Effects, *, quiet: bool) -> None:
    """What the outcome of the part says beside its items: the frames of the tasks it settled, what it read, whether it
    was quiet, and with how many reports it holds the audit lock since when (`PACE`)."""
    outcome = handled.outcome
    outcome.effects.extend(settled)
    outcome.reads, outcome.quiet = push.reads, quiet and not handled.rejected and not push.audited
    if push.locked_at is not None:
        outcome.held = (sum(receipt[2] in REPORTS for receipt in handled.receipts), push.locked_at)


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
    apart: bool = False,
    audited: bool = False,
    bare: bool = False,
    turn: bool = True,
    limit: int | None = None,
    refused: Collection[int] = (),
    before: Outcome | None = None,
    clock: Clock | None = None,
    spent: bool = False,
    stop: int | None = None,
) -> Outcome:
    """Apply the next part of a push (rule 2) in the caller's transaction (module docstring): the first, or the one
    behind `before`, what the parts so far left; `Outcome.following` says where the next one begins. `online_seconds`
    reaches the handlers through the push context (ADR-631), and so does the hub's `read_log` (the windows of read rows,
    `agent_hub.outbox.handlers_audit`), and `admin`, the switch `admin_private_accesses` (ADR-1907), to the `usage`
    items. It may raise `RowsRefused` (rule 5) and, without `apart`, `EventsFirst`: the caller rolls the part back and
    runs it again shorter. With `apart` no event shares its part with another item. Without `audited` it may raise
    `AuditFirst` (rule 2c), only for a part without events, and the caller runs it again with it, which may make it
    shorter (`own_rows`); one item alone never raises it, so no part runs again without end. Without `turn` it may
    raise `TurnFirst` (rule 2d): the caller goes on with the part in the turn of the push. With `bare` the items run
    without a savepoint each and a refused one raises `SavepointsFirst` (rule 3): the caller rolls the part back and
    runs it again without `bare`. `limit` is the most new items the part takes (a resend does not count), and an item
    of `refused` is rejected without its handlers: the database refused the rows it left when it was the only new item
    of the part. `clock`: `PushContext.clock`. With `spent` the push has run its `PARTS` and the part is stored only
    if it is quiet (`Outcome.quiet`): `PartsSpent` before its first item when it holds an event or an item that may
    take the audit lock, and before the audit row of a refused item (`PushContext.spent`); the caller rolls it back
    and ends the push. It may raise `WorkvmHeld` (rule 1) from a `metrics` item whose work VM another push holds: the
    caller rolls the part back and runs it again with `stop`, the `origin_seq` of that item, before which the part
    and the push then end; an item before it may raise it again, never the same one, so no part runs again without
    end."""
    begun = 0 if before is None or before.following is None else before.following
    rest = items[begun:]
    found = seen(connection, device, rest)
    if found.last is not None and all(item.origin_seq <= found.last for item in rest):
        # only resends of committed items (a late copy, ADR-050): answered from the committed receipts, without a lock
        # and without a write - the position never moves back, and a receipt is written with its position
        replayed = plan(connection, device, rest, found.last, found.receipts)
        # a push of nothing but resends names the stream position (HOT-25); one that stored items names its own last
        acked = found.last if before is None else min(found.last, _reached(items))
        return Outcome(acked_through=acked, results=[Result(entry.origin_seq, "replayed") for entry in replayed])
    push = PushContext(
        connection=connection,
        device=device,
        now=now,
        root_key=root_key,
        online_seconds=online_seconds,
        read_log=read_log,
        admin=admin,
        bare=bare,
        turn=turn,
        reads=set() if before is None else set(before.reads),
        clock=clock,
        settling=True,
        spent=spent,
    )
    mixes = not apart and NO_STATEMENTS.issuperset(chains()["event"])
    most = PACE.reports()  # once for both looks at the part: another push may change it in between
    size = part_of(
        rest,
        found.last or 0,
        lambda item: mixes and item.item_kind in FREE_KINDS,
        lambda item: item.item_kind == "event" and _kind(item.body.get("event")) in UNLOGGED_KINDS,
        most,
    )
    # the models' checks of every body that may be new, before the push takes its first lock (ADR-1191)
    parsed = parse_all([item for item in rest[:size] if found.last is None or item.origin_seq > found.last])
    last = _position(push, parsed, exists=found.last is not None)
    # the first part checks the order of the whole push: a refused push stores nothing
    ordered = rest if begun == 0 else rest[:size]
    planned = plan(connection, device, ordered, last, found.receipts if last == found.last else None)
    # what the checked bodies and the device's row say of each item may end the part earlier than its kinds do
    size = part_of(
        rest[:size],
        last,
        lambda item: mixes and _free(push, item, parsed[item.origin_seq]),
        lambda item: _unlogged(parsed[item.origin_seq]),
        most,
    )
    size = _taken(planned[:size], limit, audited=audited)
    # a part that ends before a held work VM (`stop`) is shorter than `size`, so no part follows it
    planned = claim_workvms(push, _before(planned[:size], stop))
    fresh = [entry for entry in planned if not entry.resend]
    unlogged = {entry.origin_seq for entry in fresh if _unlogged(parsed[entry.origin_seq])}  # rule 3a
    new = [entry for entry in fresh if entry.origin_seq not in unlogged]
    quiet = _quiet(new, spent=spent)
    phase = EventPhase(rejected=dict.fromkeys(refused, REFUSED_CODE))  # never an event: an event leaves no rows
    phase, checked = _take_events(push, new, parsed, phase, mixes=mixes)
    _prepare(push, new, parsed)
    kinds = {entry.item.item_kind for entry in new}
    first = audited and kinds != {"event"} and not any(own_rows(entry.item) for entry in new)
    # a part with events and `REPORTS` takes the lock before its first item that may need it, not before the
    # measurements ahead of that item (rule 2a, `PushContext.before_report`): the whole hub waits for it
    push.reports = checked is not None and not kinds.isdisjoint(REPORTS)
    if first:
        # before the first item: whatever the items lock is behind the audit lock, the scope heads last. A part run
        # again `audited` may hold nothing but events by now, as another push stored the items before them: these may
        # have taken their heads already (rule 2b), behind the audit lock where they need it
        push.before_step()
    handled = _with_rows(
        push,
        lambda: _run_items(push, planned, parsed, phase, last=last, checked=checked is not None, unlogged=unlogged),
    )
    outcome = handled.outcome
    if handled.rejected:
        # `_book` waits for the audit lock: an item behind the refused one may have written a shared row (rule 2c)
        push.before_refusal()
        push.behind_shared_row()
    settled = _settle(push, handled.kept)
    if handled.receipts:
        seqs, ready = _stored_events(checked, handled, planned)
        columns = (list(column) for column in zip(*handled.receipts, strict=True))
        stored = _book(push, (*columns, outcome.acked_through, device), handled.rejected, ready)
        phase.stored.update(zip(seqs, stored, strict=True))
    _keep_all(handled, parsed, phase, checked=checked is not None)
    _told(push, handled, settled, quiet=quiet)
    size = size if handled.cut is None else handled.cut
    if handled.cut is not None or (phase.reseal is None and len(planned) == size < len(rest)):
        outcome.following = begun + size
    if before is not None or outcome.following is not None:
        # another push of the device may have moved the position past this part: what lies behind it is not compared yet
        outcome.acked_through = min(outcome.acked_through, _reached(items[: begun + size]))
    return outcome
