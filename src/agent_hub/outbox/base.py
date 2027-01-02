"""What an outbox item handler gets and may do (ADR-027 section 4, ADR-030).

A handler is `handler(item, body)`: `item` is the `ItemContext` of one outbox item inside the push transaction, `body`
the checked body of its kind (`agent_hub.outbox.bodies`). It applies the item's effect with `item.connection` and
raises `HubError` to refuse the item for a content reason (`400`/`403`/`404`/`409` codes: the item is acknowledged as
`rejected`, its savepoint is rolled back and the sequence continues). An audit row of the item that the audit chain
refuses (`AuditRowInvalid`), a model refusal of one of its values (`pydantic.ValidationError`) or a value the database
refuses as data is a content refusal as well (`request_invalid`, `agent_hub.outbox.process.DATA_REFUSALS`): one
item's content never blocks the device's outbox. A `5xx` refusal or any other exception - also a plain `ValueError`
from the hub's own state - fails the whole push, which the runner retries. Effects after the
commit are recorded, never sent directly: frames, hints and signals in `item.effects`
(`agent_hub.sessions.effects.Effects`), other calls in `item.after`, the notification rows it wrote in `item.notices`
(published after the commit with their recipients' unread counts, `agent_hub.notifications.rules.publish_rows`),
work that needs a connection of its own after the commit - a write, or reads kept out of the push's locks - in
`item.later`. A refused item's recorded effects are dropped with its savepoint.

A push runs in consecutive parts, each in one transaction (`agent_hub.outbox.process`, rule 2); what is said of a push
here holds for each part, a `PushContext` is one part's. Lock order inside it (`agent_hub.events.store`,
`agent_hub.sessions.taskstate`): a part takes its scope heads after its handlers ran, so none waits for a lock while the
push holds a head, and a part with events and items that write audit rows takes the audit lock before the first
handler; the handlers run in `origin_seq` order; a handler locks task rows before session rows
and writes its audit rows last. The rows
the items leave with `item.together` are written after everything else, so a push holds them only for its
commit and never waits for another lock while it does. A handler
whose effect locks the task rows of other sessions and then takes the lock of the audit chain again - a decision of the
model access made again (`agent_hub.models.outbox`) - does not do it in the push: the push may hold the lock
of the audit chain already (an earlier item), and every other writer of a session takes the task row first.
It keeps an open row of `hub.access_pending` instead, which the notification worker decides right after the answer
(`agent_hub.models.pending`). `item.later`, which the route runs after the commit
(`agent_hub.outbox.process.Outcome.follow`), carries the log counts of `agent_hub.outbox.handlers_audit`. The
`session` frames of a push's `usage` items are read once per push for all its sessions, after the commit and on the
notification worker (`agent_hub.usage.outbox.frame_later`): the push only queues them.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

import psycopg

from agent_hub.audit.agents import SessionActor
from agent_hub.audit.chain import AuditHeld, try_audit_lock, wait_audit_lock
from agent_hub.crypto.encoding import parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.device import row as device_rows
from agent_hub.device.access import DeviceView, device_view_read
from agent_hub.device.row import DeviceRow
from agent_hub.errors import HubError
from agent_hub.events.store import StoredEvent
from agent_hub.sessions.effects import Effects

if TYPE_CHECKING:
    from agent_hub.billing.charges import Known, TokenReads
    from agent_hub.clock import Clock
    from agent_hub.consumption.prices import Market
    from agent_hub.http.readlog import ReadLog
    from agent_hub.outbox.bodies import AuditBody

Connection = psycopg.Connection[Any]
Write = Callable[["PushContext", list[Any]], None]
"""A writer of rows the items of a push left for its end (`ItemContext.together`)."""
PLATFORM_KIND = "platform"
"""The `kind` of a platform device in `hub.device`."""
CLAIM = (
    "SELECT id FROM unnest(%s::text[]) AS id"
    " WHERE NOT pg_try_advisory_xact_lock(hashtextextended('hub.workvm:' || id, 0))"
)
"""Try to lock each of the work VM IDs for the transaction, without waiting; returns the IDs another push holds now.
A push takes the lock of every work VM it may claim before its first item (`agent_hub.outbox.process.claim_workvms`),
and a `metrics` item that of one it finds open only at its own read (`agent_hub.outbox.handlers_metrics.hold`). A key
two IDs share only makes one of their pushes end early."""


class WorkvmHeld(Exception):
    """A `metrics` item found a work VM it may claim open only at its own read, and another push holds the lock of that
    work VM now (`agent_hub.outbox.handlers_metrics.hold`). Whether that push stores a sample of the work VM shows only
    at its commit, so the item neither waits nor drops its samples: the caller rolls the part back and runs it again
    up to the item before `origin_seq`, where the push ends (`process(..., stop=origin_seq)`), answered as after a
    reseal. The runner pushes the item again, and it then reads what the other push committed."""

    def __init__(self, origin_seq: int) -> None:
        super().__init__()
        self.origin_seq = origin_seq


class EventsFirst(Exception):
    """A part of a push cannot store its events beside its items (`agent_hub.outbox.process`, rule 2a): an item wrote a
    row other pushes write, an event is refused, or another call stored one of its events meanwhile. The caller rolls
    the part back and runs it again shorter, its events and its other items apart (`process(..., apart=True)`)."""


class AuditFirst(Exception):
    """A part without events holds a row other pushes write (`PushContext.took_shared_row`) and would now wait for the
    audit lock, which another transaction holds that may wait for the row. The caller rolls the part back and runs it
    again with the audit lock before its first item (`process(..., audited=True)`), shorter when it holds an item whose
    own row comes before that lock (`agent_hub.outbox.process.own_rows`)."""


class SavepointsFirst(Exception):
    """A part that runs its items without a savepoint each (`PushContext.bare`) met an item that is refused for its
    content and may have written: what it wrote before its refusal cannot be undone alone. The caller rolls the part
    back and runs it again with a savepoint per item (`process(..., bare=False)`), which rejects exactly that item. An
    item that only read is refused in its place instead (`agent_hub.outbox.process`, rule 3)."""


class TurnFirst(Exception):
    """A push without a turn (`process(..., turn=False)`) has a refused item, whose audit row needs the audit lock, and
    another transaction holds that lock. Waiting here would hold a worker thread and a connection, so the part is rolled
    back, and the push gives both back and goes on with that part in its turn (`agent_hub.outbox.copies`)."""


@dataclass
class Owed:
    """A task whose derivation applied session transitions of a part left for later (`PushContext.owed`): the one state
    all of them reported (`working` is reported by one alone), and what each of them has to send
    (`agent_hub.sessions.taskstate.settle_all`, `recorded`).
    `turn`: the session whose turn ended with the last of them, None once anything of the task followed it, another
    transition or a step of an operation: only the derivation right after the end of its turn books a task without the
    device's proof (`turns_ended`, ADR-4681 section 8)."""

    state: str
    effects: list[Effects] = field(default_factory=list)
    turn: UUID | None = None


class PartsSpent(Exception):
    """A push that has run its parts with events or the audit lock (`agent_hub.outbox.process.PARTS`) met a part that
    is not quiet after all (`process(..., spent=True)`): it holds an event or an item that may take the audit lock, or
    one of its items is refused, whose audit row needs that lock. The caller rolls the part back and ends the push at
    the part before, as at the limit: the runner pushes the rest, whose first part this one is then."""


@dataclass(frozen=True)
class Reporter:
    """What the `audit` items of a session take from its row (`agent_hub.outbox.handlers_audit`)."""

    scope: tuple[UUID, UUID, UUID, UUID]
    """`(org_id, wg_id, task_id, session_id)`."""
    device: UUID | None
    actor: SessionActor


@dataclass
class PushContext:
    """What every item of one push shares: the transaction, the device, the receive time and the device's view."""

    connection: Connection
    device: UUID
    now: datetime
    root_key: bytes
    _view: DeviceView | None = None
    online_seconds: int = 30
    """`AGENT_HUB_DEVICE_ONLINE_SECONDS` (the room of a move counts online devices only)."""
    rooms: dict[tuple[str, str], Any] = field(default_factory=dict)
    """ADR-631 section 1: the rooms the push's session transitions need, computed before the push takes the audit lock
    (`agent_hub.outbox.handlers_session.prepare`), by kind and session."""
    read_log: ReadLog | None = None
    """The hub's read log (`agent_hub.http.readlog`): the read rows of `audit` items go through its windows
    (`agent_hub.outbox.handlers_audit`); without it (a push processed outside the route) every read is appended."""
    admin: bool = False
    """The switch `admin_private_accesses` (ADR-1907): whether the use of a session of an admin's private organization
    on a subscription of an organization its owner is an active admin of is kept (`agent_hub.subscriptions.outbox`)."""
    reads: set[tuple[Any, ...]] = field(default_factory=set)
    """The read keys (`agent_hub.http.readlog.read_key`) whose first row this push appended: an identical read later
    in the same push is counted in that row's window after the commit, not appended again."""
    audit_bodies: Sequence[AuditBody] = ()
    """The bodies of the part's new `audit` items, whose sessions and steps are read once for all of them."""
    turned: frozenset[UUID] = frozenset()
    """The sessions the part's new `session_transition` items name: a turn of them may begin in the part."""
    reporters: dict[UUID, Reporter] | None = None
    """The sessions of `audit_bodies`, read by the first of these items behind the audit lock, which every change of a
    membership and of a session's device holds; None until then."""
    open_reads: dict[tuple[UUID, str, str], list[tuple[Any, ...]]] | None = None
    """What the reads among `audit_bodies` prove as told (`agent_hub.notifications.steps.reads_open`), read by the first
    of them behind the audit lock, which every writer of a step's ping holds; None until then."""
    session_frames: dict[UUID, tuple[UUID, UUID]] = field(default_factory=dict)
    """The sessions whose `session` frame the push's `usage` items leave for after the commit, with their org and
    task (`agent_hub.usage.outbox.frame_later`): built once for all of them, however many items name a session."""
    sessions: dict[str, tuple[UUID, UUID, UUID, UUID]] = field(default_factory=dict)
    """`(org_id, wg_id, task_id, session_id)` of the sessions the push's `runtime` items name, by session ID
    (`agent_hub.outbox.runtime`): read once per push, as a session never changes them."""
    market: Market = field(default_factory=dict)
    """The market prices in force over the intervals of the push's `runtime` items (`agent_hub.outbox.runtime`)."""
    charging: Known | None = None
    """What the charges of the push's `quiet` `runtime` items need (`agent_hub.billing.charges`), read once per push on
    a platform device whose VMs are charged; None on every other device."""
    tokens: TokenReads | None = None
    """What the charges of the part's `usage` items read (`agent_hub.billing.charges`); None until the first of them."""
    quiet: set[int] = field(default_factory=set)
    """The `origin_seq`s of the items whose chain runs no statement of its own (`agent_hub.outbox.runtime`)."""
    batches: dict[Write, list[Any]] = field(default_factory=dict)
    """The rows of the stored items to write at the end of the push, by their writer (`ItemContext.together`)."""
    heads_last: bool = False
    """Whether the part holds events and takes its scope heads after its items (`agent_hub.outbox.process`, rule 2a)."""
    arriving: dict[str, tuple[int, str, str]] = field(default_factory=dict)
    """The new events of a part that stores them after its items (`agent_hub.outbox.process`, rule 2a), all checked: by
    ID the `origin_seq`, the kind and the `ref`. An item that names an event before it in the queue finds it here while
    it is not stored yet; when it cannot be stored after all, the part is rolled back with the item."""
    clock: Clock | None = None
    """The hub's clock, for a session transition that judges which devices are online under its locks
    (`agent_hub.sessions.transitions.apply`): `now` is from before the push waited for any lock."""
    ahead: bool = False
    """The push brings the steps of a start before older items of its device (`agent_hub.outbox.ahead`)."""
    audited: bool = False
    """Whether the part surely holds the audit lock: taken before its first item when it runs again with the lock
    first (`agent_hub.outbox.process`, rule 2c), before its first item that may need it in a part with events and
    reports (rule 2a, `before_report`), or without waiting, behind a shared row (`behind_shared_row`) or for the audit
    row of a refused item (`before_refusal`)."""
    locked_at: float | None = None
    """When `before_report` or `before_step` had the audit lock (`time.perf_counter`), None while neither took it."""
    claimed: frozenset[str] = frozenset()
    """The work VM IDs whose lock the part took before its first item (`agent_hub.outbox.process.claim_workvms`): a
    `metrics` item takes the lock of every other work VM it may claim itself, before it writes
    (`agent_hub.outbox.handlers_metrics.hold`)."""
    shared: bool = False
    """Whether the part may hold a row that pushes of other devices write as well (`took_shared_row`)."""
    reports: bool = False
    """Whether the part holds events and items that take locks behind the audit lock (`agent_hub.outbox.process`,
    `REPORTS`, rule 2a): it takes that lock before the first item that may need it (`before_report`)."""
    bare: bool = False
    """Whether the part runs its items without a savepoint each (`agent_hub.outbox.process`, rule 3): a savepoint costs
    two statements per item while the part holds the audit lock the pushes of all devices wait for, and it is needed
    only for an item that is refused after it may have written, which ends such a part (`SavepointsFirst`)."""
    turn: bool = True
    """Whether the part may wait for the audit lock: its push has its turn (`agent_hub.audit.turns`). One without takes
    the lock only without waiting (`before_refusal`)."""
    settling: bool = False
    """Whether the caller settles the tasks the session transitions of the part leave (`ItemContext.owes`); without it
    each transition derives its task itself (`agent_hub.outbox.ahead`)."""
    tasks: dict[UUID, UUID] = field(default_factory=dict)
    """The task of each session of the pushing device that a transition of the part names, by session
    (`agent_hub.outbox.handlers_session.prepare`): a session never changes its task."""
    step_tasks: dict[str, UUID] = field(default_factory=dict)
    """The task of each operation the part reports a step of behind a session transition, by operation
    (`agent_hub.outbox.handlers_operation.tasks_of`): an operation never changes its task."""
    members: dict[tuple[UUID, UUID | None], UUID | None] = field(default_factory=dict)
    """The person each organization and `triggered_by` of the part's operation steps stands for
    (`agent_hub.operations.steps.on_behalf_of`), read once behind the audit lock, which every change of a membership
    holds."""
    owed: dict[UUID, Owed] = field(default_factory=dict)
    """The tasks the applied transitions of the part left to be derived (`agent_hub.outbox.process`, rule 3b)."""
    spent: bool = False
    """Whether the push has run its parts with events or the audit lock (`agent_hub.outbox.process.PARTS`): this part
    is stored only if it stays quiet, so where it would take the audit lock it ends instead (`PartsSpent`)."""
    _device_row: DeviceRow | None = None
    _device_read: bool = False

    def before_report(self) -> None:
        """What comes next may need the audit lock in a part with events that takes it for its `REPORTS` (`reports`):
        the part takes it here, waiting, unless it has it. So the measurements ahead of the first such item - `metrics`,
        `job_memory`, `usage`, the `runtime` of a VM - run before the lock, which the whole hub waits for: they hold
        nothing but rows of the pushing device, which no holder of the audit lock waits for (`_free`), so the order of
        the locks stays organization rows, audit lock, rows of the reports, scope heads. The rows of a work VM are the
        pushing device's only while no other device may claim the ID: a `metrics` item writes them behind the lock of
        the work VM, taken without waiting, and by the owner it read behind that lock, unless its own stored samples
        settle the owner (`agent_hub.outbox.handlers_metrics.hold`), so no push of another device ever waits for
        them."""
        if self.reports:
            self.before_step()

    def before_step(self) -> None:
        """What comes next takes the audit lock as its first lock (a step of an operation or a session): the part takes
        it here, outside the item's savepoint and after `behind_shared_row`, unless it has it. So the part surely holds
        it from here to its commit, and the time it holds it is known (`agent_hub.outbox.holds`)."""
        if not self.audited:
            wait_audit_lock(self.connection)
            self.audited, self.locked_at = True, time.perf_counter()

    def took_shared_row(self) -> None:
        """A handler wrote a row that pushes of other devices write as well, before the end of the push: a part that
        takes its scope heads last must not wait for them while it holds that row, so it ends here and runs again with
        its events apart (`EventsFirst`). A part without an event goes on, but must not wait for the audit lock behind
        that row any more (`behind_shared_row`)."""
        self.shared = True
        if self.heads_last:
            raise EventsFirst

    def behind_shared_row(self) -> None:
        """What comes next may wait for the audit lock, which a part must not do while it holds a shared row. So the
        part takes the lock here without waiting, or has it already from an earlier item, and goes on; only while
        another transaction holds it the part ends and runs again with the lock first (`AuditFirst`), a push without a
        turn in its turn (`TurnFirst`)."""
        if self.shared:
            self._lock_at_once(AuditFirst if self.turn else TurnFirst)

    def before_refusal(self) -> None:
        """What comes next waits for the audit lock for the audit row of a refused item, which nothing announced before
        the push began: a push without a turn takes the lock here without waiting, or ends the part (`TurnFirst`). A
        push that has `spent` its parts with the audit lock ends the part instead (`PartsSpent`)."""
        if self.spent:
            raise PartsSpent
        if not self.turn:
            self._lock_at_once(TurnFirst)

    def _lock_at_once(self, otherwise: type[AuditFirst | TurnFirst]) -> None:
        """The audit lock without waiting, unless the part has it; `otherwise` while another transaction holds it, and
        `PartsSpent` before the try in a push that has `spent` its parts with the audit lock."""
        if self.audited:
            return
        if self.spent:
            raise PartsSpent
        try:
            try_audit_lock(self.connection)
        except AuditHeld as held:
            raise otherwise from held
        self.audited = True

    def view(self) -> DeviceView:
        """What the device may read (`agent_hub.device.access`), loaded once per push from the verified logs, in one
        statement."""
        if self._view is None:
            self._view = device_view_read(self.connection, self.device, self.root_key)
        return self._view

    def device_row(self) -> DeviceRow | None:
        """The pushing device's row of `hub.device` (`agent_hub.device.row`), read once per push: its kind does not
        change while the push holds the device's stream row (ADR-1191, read once)."""
        if not self._device_read:
            self._device_row = device_rows.of(self.connection, self.device)
            self._device_read = True
        return self._device_row

    def device_row_sent(self) -> Callable[[], None]:
        """`device_row` with its answer read by the returned call, for a statement that goes out in a pipeline."""
        asked = device_rows.sent(self.connection, self.device)

        def read() -> None:
            self._device_row, self._device_read = asked(), True

        return read

    def platform_device(self) -> bool:
        """The pushing device is a platform device (`device_row`)."""
        row = self.device_row()
        return row is not None and row.kind == PLATFORM_KIND


@dataclass
class ItemContext:
    """One outbox item while its handlers run (module docstring)."""

    push: PushContext
    origin_seq: int
    item_kind: str
    stored: StoredEvent | None = None
    """For an `event` item: the stored (or found again) event of the push's event phase."""
    effects: Effects = field(default_factory=Effects)
    after: list[Callable[[], None]] = field(default_factory=list)
    notices: list[Any] = field(default_factory=list)
    """Notification rows (`agent_hub.notifications.rules.Notification`) the item wrote."""
    later: list[Callable[[Any], None]] = field(default_factory=list)
    """Work the item leaves for after the commit of its push, on a connection of its own: each call gets the hub
    context of the route (its pool and configuration). For a write that must lock task rows after the push took the
    lock of the audit chain (module docstring): it cannot be made inside the push. The answer waits for it, so reads
    nobody waits for go to the notification worker instead (`agent_hub.usage.outbox.frame_later`)."""
    measuring: list[UUID] | None = None
    """The central executors that take the measurement (`agent_hub.central.store.measuring`), read once per item by
    the first handler of its chain that needs them (`agent_hub.usage.binding.measuring`); None until then. The usage
    area's and the models area's handler of a `quota` item judge it with the same list (rule E-87: read once)."""
    dropped: bool = False
    """The first handler of the item's chain kept nothing of it, for example a measurement of a login that was replaced
    (`agent_hub.usage.outbox.handle_quota`): the ones after it do nothing either, so this is decided once per item."""
    sessions: dict[str, SessionFacts] = field(default_factory=dict)
    """The session rows the handlers of the item read (`session_facts`), by the session ID of the body: the handlers
    of one `usage` item read the row once (rule E-87, ADR-1191)."""
    persons: dict[tuple[UUID | None, str | None], str | None] = field(default_factory=dict)
    """The attribution of the item's `triggered_by` per task (`agent_hub.billing.outbox.attributed`), computed once
    for the handlers of the item that need it."""
    batches: dict[Write, list[Any]] = field(default_factory=dict)
    """The rows the item leaves for the end of its push (`together`); a refused item's are dropped with it."""
    settles: list[UUID] = field(default_factory=list)
    """The tasks whose state and attention record follow a reported operation step of the item, or the end of a waiting
    prompt without a turn (its confirmed withdrawal, its refusal by the guest): settled once for all items of the part,
    after the last one (`agent_hub.outbox.process`, rule 3b); a refused item's are dropped."""
    owes: tuple[UUID, str, UUID | None] | None = None
    """The task the item's session transition left to be derived, with the reported state and the session when its turn
    ended with it (`PushContext.owed`); a refused item's is dropped with it."""
    ended: tuple[str, UUID, UUID, UUID] | None = None
    """The type, the session, the task and the organization of the operation a reported step ended with this item
    (`agent_hub.outbox.handlers_operation`), for the handlers after it; None when it ended none."""
    taken: bool = False
    """The hub took what the item reports before, in another push: the step of a start that came ahead of the queue
    (`agent_hub.outbox.ahead`). It changed nothing now."""
    unwritten: bool = False
    """The handler only read so far: a refusal (`HubError`) raised now leaves nothing to undo
    (`agent_hub.outbox.process`, rule 3). A handler sets it for its checks and clears it before its first write."""

    @property
    def status(self) -> str:
        """The answer of an item that was not refused: `replayed` for one the hub took before (`taken`)."""
        return "replayed" if self.taken else "ok"

    def together(self, write: Write, rows: list[Any]) -> None:
        """Leave `rows` to be written by `write` with those of the push's other items, once, as the last writes of the
        push (`agent_hub.outbox.process`, ADR-1191): for additive rows no handler of the push reads. `write` sums the
        rows of one key, writes in the order of the keys and reads no answer: the statements go out in one pipeline
        (`agent_hub.outbox.process`)."""
        self.batches.setdefault(write, []).extend(rows)

    @property
    def connection(self) -> Connection:
        return self.push.connection

    @property
    def device(self) -> UUID:
        return self.push.device

    @property
    def now(self) -> datetime:
        return self.push.now

    def view(self) -> DeviceView:
        return self.push.view()


Handler = Callable[[ItemContext, Any], None]


def moment(text: str) -> datetime:
    """A contract time of a body as a datetime (`request_invalid` for an impossible date such as 02-31)."""
    try:
        return parse_time(text)
    except CryptoError:
        raise HubError("request_invalid") from None


def session_on_device(item: ItemContext, session_id: str | UUID) -> tuple[UUID, UUID, UUID, UUID]:
    """`device:session`: `(org_id, wg_id, task_id, session_id)` of a session that runs on the pushing device.

    An unknown session is `404 not_found`, a session of another device (or without device) `403 forbidden`.
    """
    row = item.connection.execute(
        "SELECT org_id, wg_id, task_id, id, device_id FROM hub.session WHERE id = %s", (str(session_id),)
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    on_device(item, row[4])
    return row[0], row[1], row[2], row[3]


SESSION_FACTS = (
    "SELECT org_id, wg_id, task_id, id, device_id, owner_id, model_access, model_id, created_at"
    " FROM hub.session WHERE id = %s"
)


@dataclass(frozen=True)
class SessionFacts:
    """The columns of a session row the handlers of a `usage` item read (`session_facts`)."""

    org_id: UUID
    wg_id: UUID
    task_id: UUID
    id: UUID
    device_id: UUID | None
    owner_id: UUID
    model_access: str | None
    model_id: str | None
    created_at: datetime


def session_facts(item: ItemContext, session_id: str | UUID) -> SessionFacts:
    """The row of a session that runs on the pushing device (the rule of `session_on_device`: `404 not_found`,
    `403 forbidden`), read once per item: the handlers of a `usage` item - its base handler and the extensions of the
    billing, models and subscriptions areas - share it (rule E-87, ADR-1191). None of them changes these columns, so
    the row read by the first stays the row of the item; an item of another kind reads its own."""
    key = str(session_id)
    facts = item.sessions.get(key)
    if facts is None:
        row = item.connection.execute(SESSION_FACTS, (key,)).fetchone()
        if row is None:
            raise HubError("not_found")
        facts = SessionFacts(*row)
        item.sessions[key] = facts
    on_device(item, facts.device_id)
    return facts


def on_device(item: ItemContext, device: UUID | None) -> None:
    """The rule of `session_on_device` over the session's device as read: another device's session, or one without a
    device, is `403 forbidden`."""
    if device != item.device:
        raise HubError("forbidden")
