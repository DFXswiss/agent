"""The orders of the summary, of the token use per hour and of who used how much: accept and return (ADR-1191 section 4,
ADR-2721 point 10, SUB-SUMMARY-ORDER, SUB-HOURS-ORDER, SUB-USAGE-ORDER).

`GET /v1/me/subscriptions/summary`, `GET /v1/me/subscriptions/usage/hours` and `GET /v1/orgs/{org}/usage/hours` read,
compute and encode no figure themselves. A request without a kept order leaves one here (`place`) and answers at once
with its ID and its state; one thread of this process makes the answers of all of them after it (`WORKERS`), and the
client fetches its own with a request that names the order (`find`). `GET /v1/me/subscriptions/usage` does the same for
a chosen span and for every request with `order`.

- **No figure is older than its request.** An order never takes the answer of one that was already being made when the
  request came: the work reads the database after the request placed its order. Requests of one user for the same
  figures share an order that has not begun, so the same work never runs twice for requests that wait together.
- **An order belongs to its user**, to the hub that took it and to what it was left for (`Scope`: the route and its
  organization): named by anybody else, on another route or for another organization it is as unknown as one that does
  not exist, and the request then leaves an order of its own. So a route that checks a right for an organization checks
  it for the figures it hands out, also when it only fetches them. An answer that depends on more than that is checked
  by its route before it is handed out, by what the order keeps `about` it (`agent_hub.subscriptions.routes._hours`).
- **The order of arrival.** Every order is worked off in it; none is refused and none has a time limit. A user with more
  than `WAITING` orders not begun yet - more than any client leaves - loses the oldest of them, and a request that still
  asks for that one leaves a new order.
- **One lock** holds the orders that wait and the one being made: the thread takes the next one, a request shares or
  drops one, and the stop finds the one being made under it. So an order whose work began is neither shared nor dropped,
  and nothing of a dropped one stays.
- **The answers** lie only in the memory of the process (exactly one hub process serves a database): `KEPT_SECONDS`
  after they were made and at most `KEPT` of them. What is no longer kept, also after a restart of the hub, is an
  unknown order: the client's next request leaves a new one.
- **A client that names no order** (one from before SUB-USAGE-ORDER) is told to repeat its request unchanged
  (`repeated`): the order is found by what it asks for, and its answer is given once, once it may leave (`durable`).
  The repetition belongs to the request that left the order, so it also takes an answer whose work began before it.
  Such an order is never shared with a client that names its orders.
- **A page of the hours from before SUB-HOURS-ORDER** names no order either, but repeats its read every minute with a
  new end (`unnamed`, PR-3672): its order is marked `PAGE` and found by the start and the minute of its span, and by an
  end at most `PAGE_KEPT_SECONDS` away from the one it was left for. Its answer is kept `PAGE_KEPT_SECONDS`, longer
  than such a page waits between two reads, at most `PAGE_KEPT` of them beside the others, and stays for every
  repetition while it is the newest made one; each repetition that takes it leaves the order of its own span for the
  next one.
- **No figure leaves before its read is on the disk** (ADR-063 section 3 as amended on 2026-12-28). The read that
  leaves or shares an order holds no figure, so its audit row commits without waiting for the disk
  (`agent_hub.http.readlog.Deferred`); the order counts such reads (`leaving`) and keeps, for each, what only its row
  is (`rows`, `agent_hub.http.readlog.Stored`). One thread of its own, outside every request (`_confirm_off`), finds
  in one transaction every such row that waits and commits that transaction with a record of its own and a commit
  that waits for the disk: when the commit returns, everything the transaction saw is on the disk, the rows that
  committed without waiting included. Only then it marks these rows as durable, in memory (`confirmed`). A request
  hands out the order's answer once every read that left or shared it is recorded and each of its rows is so marked
  (`durable`, from memory alone: no statement and no hand-over); until then the order answers like one being made. A
  crash of the database before the disk took a row loses it, and the database gives its position to another row: the
  thread then finds it missing and drops its order (`dropped`), so its answer never leaves and the next request leaves
  a new one with a read of its own. The rows of the reads that leave and share no order and commit without waiting
  (`unordered`: a fetch, a repetition told to repeat again while the answer waits, a request that takes a failure of
  the work with the status of that failure, `failed`) go to the same thread without an order: it confirms them too, so
  a lost one is forgotten. A failed transaction of the thread is tried again after `RETRY_SECONDS` for every row
  recorded less than `PENDING_SECONDS` ago, unless the hub stops. The rows of a client that names no order, also
  its `429` that asks for the repetition, record the result `ok` (`recording`): the hub accepted the read, and the
  order is durable only through such rows. A row that waits for the thread names its order by a weak reference and
  never holds its answer, and at most `PENDING_MOST` rows wait: the order of a row beyond is dropped, never handed out.
- **A failure of the work** is the answer of the one request that takes it (`taking`, in one step under the lock): the
  order is then no longer kept, so the next request leaves a new one, also one that came at the same time. A request
  that left or shared an order and whose read is not recorded (`recording`) drops it when no other request is still
  about to record a read for it and none has, so a lost order never holds up the next one.
- A hub that stops waits for the order being made (`_MAKING`, also one dropped meanwhile) and for a transaction of
  the flushing thread with its own rows, before its pool closes, and drops the others (`stop`)."""

from __future__ import annotations

import logging
import re
import secrets
import threading
import time
import weakref
from collections import OrderedDict, deque
from collections.abc import Callable, Hashable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from agent_hub.errors import HubError
from agent_hub.http import timing
from agent_hub.http.readlog import READ_WINDOW_SECONDS, Deferred, Stored, present

LOG = logging.getLogger("agent_hub.subscriptions")
OWNER = "me.subscriptions.summary"
"""The owner of the statements of a summary's order (`Scope.owner`)."""
WORKERS = 1
"""One: the interpreter runs one thread at a time, so more of them make the same answers no sooner and take more of it
from the requests beside them."""
KEPT_SECONDS = 60.0
KEPT = 64
PAGE_KEPT_SECONDS = 300.0
"""How long the answer of an order of a page of the hours that names no order is kept (`PAGE`, `unnamed`): such a page
reads every 60 s, a little later when its timer is late and once a minute when its tab is in the background, so an
answer kept only 60 s after it was made could be gone at the next read. It is also the farthest end of a repetition that
still takes it. Every other order's answer is kept `KEPT_SECONDS`."""
PAGE_KEPT = 64
"""The answers of such orders kept at most, beside the `KEPT` of all others."""
WAITING = 8
ORDER_RE = re.compile(r"^[A-Za-z0-9_-]{22}$")
FETCH = ("order",)
"""The `read_cursor` of the summary and of both routes of the hours (ADR-063 section 3): the name of an order says where
its reader stands and no filter. As a part of the read's key it made the first fetch of every order an audit row of its
own, whose commit that request waited for the disk with; now a fetch counts as a repeat of the read that left the
order."""
monotonic = time.monotonic
"""The clock of the expiry (a test sets its own)."""


@dataclass(frozen=True)
class Scope:
    """What an order is for: the read it answers, which also owns its statements (`task <owner>`,
    `agent_hub.http.timing`), and the organization whose figures it holds."""

    owner: str
    org: UUID | None = None


SUMMARY = Scope(OWNER)
USAGE = Scope("me.subscriptions.usage")
UNNAMED = "unnamed"
"""Marks what a request without an order asks for (`repeated`)."""
PAGE = "page"
"""Marks what a page of the hours that names no order asks for (`unnamed`): the only orders kept `PAGE_KEPT_SECONDS`."""


@dataclass(eq=False)
class Order:
    """One answer asked for: whose, by which hub (`context`), of which read (`scope`), for which figures (`asked`)."""

    id: str
    context: Any
    user: UUID
    scope: Scope
    asked: Hashable
    work: Callable[[], bytes] | None
    """What makes the answer; None once the thread took it."""
    about: Any = None
    """What the read that left the order keeps with it for the requests that fetch the answer (`place`)."""
    answer: Future[bytes] = field(default_factory=Future)
    ended: float | None = None
    leaving: int = 0
    """The requests that left or shared the order whose read is not recorded yet (`place` with `leaving`)."""
    recorded: bool = False
    """A request that left or shared it has its read recorded."""
    rows: list[Stored] = field(default_factory=list)
    """What the rows of those reads are, which committed without waiting for the disk."""
    confirmed: set[Stored] = field(default_factory=set)
    """The ones of `rows` the flushing thread found and committed with a commit that waited for the disk."""
    dropped: bool = False
    """It was dropped while a request may still hold it: a row of its reads was lost, or no read that left it was
    recorded. Its answer never leaves."""

    @property
    def page(self) -> bool:
        """Left by a page of the hours that names no order (`PAGE`, `unnamed`)."""
        return isinstance(self.asked, tuple) and bool(self.asked) and self.asked[0] == PAGE

    @property
    def waiting(self) -> bool:
        """Its work has not begun."""
        return not self.answer.running() and not self.answer.done()

    @property
    def state(self) -> str:
        return "waiting" if self.waiting else "working"


_worker = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="agent-hub-summary")
_LOCK = threading.Lock()
_ORDERS: OrderedDict[str, Order] = OrderedDict()
"""The orders this process keeps, oldest first: those that wait, the one being made and the answers."""
_WAITING: deque[Order] = deque()
"""The orders whose work has not begun, in the order of arrival."""
_busy = [False]
"""Whether the thread works the waiting orders off (`_work_off`): it is started for the first one."""
_MAKING: list[Order | None] = [None]
"""The order whose work runs (`_work_off`, one thread), apart from `_ORDERS`: an order dropped while it is made
(`_lose`) is no longer kept but still being made, and a stop of its hub waits for it all the same (`stop`, PR-3797
finding D)."""


def _drop(order: Order) -> None:
    """Under the lock: an order that waits, or one with its answer."""
    if order.waiting:
        _WAITING.remove(order)
        order.work = None
        order.answer.cancel()
    _ORDERS.pop(order.id, None)


def _lose(order: Order) -> None:
    """Under the lock: drop an order whose answer may never leave (`Order.dropped`), also one being made; nobody finds
    it any more."""
    order.dropped = True
    if _ORDERS.get(order.id) is order:
        _drop(order)


def _tidy() -> None:
    """Under the lock: drop the answers that are no longer kept (module docstring)."""
    clock = monotonic()
    for page, seconds, most in ((False, KEPT_SECONDS, KEPT), (True, PAGE_KEPT_SECONDS, PAGE_KEPT)):
        ended = [order for order in _ORDERS.values() if order.ended is not None and order.page is page]
        for position, order in enumerate(ended):
            late = order.ended is not None and clock - order.ended > seconds
            if late or position < len(ended) - most:
                _drop(order)


def _work_off() -> None:
    """The thread: make the answers in the order of arrival until none waits."""
    while True:
        with _LOCK:
            if not _WAITING:
                _busy[0] = False
                return
            order = _WAITING.popleft()
            order.answer.set_running_or_notify_cancel()
            work, order.work = order.work, None
            _MAKING[0] = order
        try:
            _make(order, work)
        finally:
            with _LOCK:
                _MAKING[0] = None


def _make(order: Order, work: Callable[[], bytes] | None) -> None:
    made, failure = b"", None
    try:
        assert work is not None
        made = work()
    except BaseException as error:  # the answer of the request that fetches it, whatever it is
        failure = error
    with _LOCK:
        order.ended = monotonic()
        _tidy()
    if failure is None:
        order.answer.set_result(made)
    else:
        order.answer.set_exception(failure)


def place(
    context: Any,
    user: UUID,
    asked: Hashable,
    work: Callable[[], bytes],
    *,
    scope: Scope = SUMMARY,
    about: Any = None,
    leaving: bool = False,
) -> Order:
    """The order of `user` for the figures `asked` of `scope`: one that waits already, else a new one, whose `work`
    makes the answer after this request and which keeps `about`. It never waits for an order. `leaving`: the request
    records its read with `recording` (module docstring, "No figure leaves before its read is on the disk")."""
    with _LOCK:
        _tidy()
        waiting = [order for order in _WAITING if order.context is context and order.user == user]
        for order in waiting:
            if (order.scope, order.asked) == (scope, asked):
                order.leaving += int(leaving)
                return order
        for order in waiting[: max(0, len(waiting) - WAITING + 1)]:
            _drop(order)
        # the thread carries no context: its statements count under the read's own name and not under this request
        owned = timing.owned("task", scope.owner, work)
        order = Order(secrets.token_urlsafe(16), context, user, scope, asked, owned, about, leaving=int(leaving))
        _ORDERS[order.id] = order
        _WAITING.append(order)
        if not _busy[0]:
            _busy[0] = True
            _worker.submit(_work_off)
    return order


def find(context: Any, user: UUID, name: str | None, *, scope: Scope = SUMMARY) -> Order | None:
    """The kept order `name` of `user` for `scope`, None for an unknown one; `400 request_invalid` for a malformed
    name."""
    if name is None:
        return None
    if ORDER_RE.fullmatch(name) is None:
        raise HubError("request_invalid", detail={"pointers": ["/order"]})
    with _LOCK:
        _tidy()
        order = _ORDERS.get(name)
    if order is None or order.context is not context or (order.user, order.scope) != (user, scope):
        return None
    return order


@dataclass(frozen=True)
class Repetition:
    """What a request of a client that names no order gets (`repeated`): the order whose made answer it takes, which is
    then no longer kept, or the order it left, or neither while the order of its request before is not made or may not
    leave yet."""

    taken: Order | None = None
    left: Order | None = None


def repeated(
    context: Any, user: UUID, asked: Hashable, leave: Callable[[], Callable[[], bytes]], *, scope: Scope
) -> Repetition:
    """For a client that repeats its request instead of naming an order: the made answer of the order its request
    before left once it may leave (`durable`), which is then no longer kept; until then that order stays kept. Without
    such an order a new one is left (`place` with `leaving`: the request records its read with `recording`). `leave`
    checks the request and gives the work of that new order. It is not called for a repetition, which was checked when
    its order was left: a span that ends now would grow with every repetition."""
    asked = (UNNAMED, asked)
    with _LOCK:
        _tidy()
        for order in _ORDERS.values():
            if order.context is context and (order.user, order.scope, order.asked) == (user, scope, asked):
                if not order.answer.done() or not _durable(order):
                    return Repetition()
                return Repetition(taken=_ORDERS.pop(order.id))
    return Repetition(left=place(context, user, asked, leave(), scope=scope, leaving=True))


def unnamed(
    context: Any, user: UUID, start: tuple[Any, ...], *, scope: Scope, fits: Callable[[Order], bool]
) -> list[Order]:
    """For a page of the hours that names no order (module docstring): the made answers of `user` for `scope` that a
    page left (`asked` begins with `PAGE` and `start`) and that `fits` the span of this request, the newest first; empty
    while there is none. They stay kept for further repetitions: the page may be open in several tabs, and each
    repetition that takes one leaves the order of its own span (`place` with `(PAGE, *start, ...)`). The newest one may
    still wait for the disk (`first_durable`), so the older ones are named as well."""
    with _LOCK:
        _tidy()
        made = [
            order
            for order in _ORDERS.values()
            if order.context is context
            and (order.user, order.scope) == (user, scope)
            and order.page
            and isinstance(order.asked, tuple)
            and order.asked[1 : 1 + len(start)] == start
            and order.answer.done()
            and order.ended is not None
        ]
    return [order for order in sorted(made, key=lambda order: order.ended or 0.0, reverse=True) if fits(order)]


def forget(order: Order) -> None:
    """Drop a made answer no request may take any more (its route found that it shows what the caller may no longer
    see)."""
    with _LOCK:
        if order.answer.done():
            _ORDERS.pop(order.id, None)


def taking(order: Order) -> bool:
    """Whether this request takes the made answer of `order`: its figures, while it is kept; its failure, only as the
    one request that takes the order out of the kept ones, in the same step under the lock, so the next request leaves
    a new one (module docstring). A request that may not take it is answered as for an unknown order."""
    if not order.answer.done():
        return False
    if order.answer.exception() is None:
        return True
    with _LOCK:
        if _ORDERS.get(order.id) is not order:
            return False
        del _ORDERS[order.id]
        return True


def handed(order: Order) -> bytes:
    """The made answer of `order` for the request that takes it (`taking`), raised when its work failed."""
    return order.answer.result()


def failed(order: Order) -> frozenset[int]:
    """The status of the failure of the made `order` when it is the hub's own (`HubError`), else none: the answer of the
    request that takes it holds no figure, so its read may commit without waiting for the disk (`unordered`). Any other
    failure is answered by the pipeline, which records no read for it."""
    error = order.answer.exception() if order.answer.done() else None
    return frozenset({error.status}) if isinstance(error, HubError) else frozenset()


def recording(order: Order, statuses: frozenset[int]) -> Deferred:
    """The read of a request that left or shared `order` (`place` with `leaving`), recorded without waiting for the disk
    when its answer has one of `statuses`, each the answer of an accepted read: its row records the result `ok`, also
    for the `429` that tells a client which names no order to repeat its request (`Deferred.accepted`), so an order is
    durable only through `ok` rows of its user, its route and its organization. What its row is joins the order's
    `rows`, and the flushing thread confirms it (`_confirm_off`). A request whose read is not recorded (its answer
    failed, or has another status) leaves none, and drops the order when no other request is about to record a read for
    it and none has (module docstring)."""

    def recorded(row: Stored | None) -> None:
        with _LOCK:
            order.leaving -= 1
            order.recorded = True
            if row is not None:
                order.rows.append(row)
                _want(order.context, row, order)

    def abandoned() -> None:
        with _LOCK:
            order.leaving -= 1
            if not order.leaving and not order.recorded:
                _lose(order)

    return Deferred(statuses, recorded, abandoned, accepted=statuses)


def unordered(context: Any, statuses: frozenset[int], failure: frozenset[int] = frozenset()) -> Deferred:
    """The read of a request that leaves and shares no order (it fetches one, or takes a failure: `failed`), recorded
    without waiting for the disk when its answer has one of `statuses`, the answers of an accepted read whose row
    records `ok` (`recording`), or the status of the failure it takes (`failure`), whose row keeps its result: the
    flushing thread confirms its row like those of an order, without one (`_confirm_off`), so a row a crash of the
    database lost is forgotten (`agent_hub.http.readlog.ReadLog.forget`) and the next read of its key stores a row of
    its own. No request waits for it."""

    def recorded(row: Stored | None) -> None:
        if row is not None:
            with _LOCK:
                _want(context, row, None)

    return Deferred(statuses | failure, recorded, accepted=statuses - failure)


SYNCHRONOUS = (
    "SELECT pg_catalog.set_config('synchronous_commit', 'on', true),"
    " pg_catalog.pg_logical_emit_message(true, 'agent_hub.flush', '')::text"
)
"""The record of the flushing thread's own (`_confirm`): it gives the transaction an ID, so its commit writes a record
of the commit and, with `synchronous_commit` on for this transaction alone, returns only once the log is on the disk up
to that record. Every row the transaction saw committed before, so its commit lies before that record in the log."""
RETRY_SECONDS = 0.5
"""The pause after a failed transaction of the flushing thread before it tries again (`_confirm_all`)."""
PENDING_SECONDS = READ_WINDOW_SECONDS
"""How long a row stays to be confirmed through failed transactions of the flushing thread, from the time its read was
recorded (`_confirm_all`): the time its window of the read log lasts, so at most this divided by `RETRY_SECONDS`
transactions (600). Later its window has ended, and forgetting it would no longer keep its repeats from being
written."""
sleep = time.sleep
"""The pause of the flushing thread (a test sets its own)."""
_flusher = ThreadPoolExecutor(max_workers=1, thread_name_prefix="agent-hub-flush")
Pending = tuple[Stored, weakref.ref[Order] | None, float]
"""A row that waits for the flushing thread, a weak reference to the order whose read it records (None for
`unordered`), and when it was recorded (`monotonic`). The reference holds neither the order nor its answer: an answer
no longer kept is freed also while confirming stalls, so the bounds of the kept answers (`KEPT`, `PAGE_KEPT`) bound the
memory (PR-3797 finding C). The flushing thread reaches an order only inside a call that returns before it pauses or
confirms again (`_lose_each`, `_settle`), so no local of it keeps one either (PR-4096)."""
PENDING_MOST = 1000
"""The rows that wait for the flushing thread at most, of all hubs together, beside the one transaction that runs: so
many as `agent_hub.audit.readwait.FOUND_BATCH`, so its statement by the primary keys (`agent_hub.http.readlog.present`)
stays short. A row beyond it is not taken (`_want`): its order is dropped (`_lose`) and never handed out, and the next
request leaves a new one; a row without an order is only not confirmed, and no repeat row names it unless the read log
finds it there (`agent_hub.http.readlog.ReadLog._lost`)."""
_PENDING: dict[int, tuple[Any, list[Pending]]] = {}
"""Per hub (`Order.context`, by its identity: a hub's context compares by value), the hub and the rows that wait for
the flushing thread (`_want`)."""
_STOPPING: set[int] = set()
"""The hubs whose stop runs (`stop`): a failed transaction of their rows is not tried again."""
_RUNNING: dict[int, threading.Event] = {}
"""Per hub, the end of the flushing thread's transaction with its rows while it runs (`stop` waits for it alone)."""
_flushing: list[Future[None] | None] = [None]
"""The run of `_confirm_off` while it goes."""


def _want(context: Any, row: Stored, order: Order | None) -> None:
    """Under the lock: have `row` of the hub `context` confirmed outside every request (`_confirm_off`), unless the hub
    stops (`stop`) or `PENDING_MOST` rows wait: then the row is not taken, and its order is dropped (`_lose`). Nothing
    here waits."""
    if id(context) in _STOPPING:
        return
    if _pending() >= PENDING_MOST:
        if order is not None:
            _lose(order)
        LOG.warning("subscription orders: %d read rows wait to be confirmed; a further one is not taken", PENDING_MOST)
        return
    _context, rows = _PENDING.setdefault(id(context), (context, []))
    rows.append((row, None if order is None else weakref.ref(order), monotonic()))
    if _flushing[0] is None:
        try:
            _flushing[0] = _flusher.submit(_confirm_off)
        except RuntimeError:  # the interpreter ends: nothing is handed out any more
            LOG.error("subscription orders: the flushing thread could not be started")


def _pending() -> int:
    """Under the lock: the rows that wait for the flushing thread (`PENDING_MOST`)."""
    return sum(len(rows) for _context, rows in _PENDING.values())


def _order(item: Pending) -> Order | None:
    """The order of a waiting row while it lives (`Pending`)."""
    reference = item[1]
    return None if reference is None else reference()


def _lose_each(items: Sequence[Pending]) -> None:
    """Under the lock: drop the order of each of `items` that still lives (`_lose`). The orders are reached here alone,
    so no reference to one, nor to its answer, outlives this call in the flushing thread (`Pending`, PR-4096)."""
    for item in items:
        order = _order(item)
        if order is not None:
            _lose(order)


def _settle(item: Pending, found: set[Stored]) -> None:
    """Under the lock: mark the row of `item` as durable when the transaction found it, else drop its order (`_lose`).
    The order is reached here alone, so no reference to it outlives this call (`Pending`, PR-4096)."""
    order = _order(item)
    if order is None:  # none, or one nobody holds any more: no request can hand out its answer
        return
    if item[0] in found:
        order.confirmed.add(item[0])
    else:
        _lose(order)


def _confirm(context: Any, rows: Sequence[Stored]) -> set[Stored]:
    """The flushing thread's transaction: the rows of `rows` that are there (`agent_hub.http.readlog.present`),
    committed with `SYNCHRONOUS`, so all of them are on the disk once it returns. Two statements, each answered at once;
    only the commit waits for the disk, and no request waits for it."""
    with context.pool.connection() as connection, connection.transaction():
        found = present(connection, rows)
        connection.execute(SYNCHRONOUS)
    return found


def _confirmed(context: Any, taken: Sequence[Pending], found: set[Stored]) -> None:
    """Mark the rows of `taken` the transaction found as durable; drop the order of each one it did not find
    (`_lose`), and have the read log forget it (`agent_hub.http.readlog.ReadLog.forget`)."""
    lost = [row for row, _order, _since in taken if row not in found]
    with _LOCK:
        for item in taken:
            _settle(item, found)
    if lost:
        LOG.error("subscription orders: %d read rows are lost (a crash of the database); forgotten", len(lost))
        context.read_log.forget(lost)


def _confirm_all() -> None:
    """The flushing thread (`_confirm_off`): one transaction per hub with rows waiting (`_confirm`), until none waits. A
    failed transaction is logged and tried again after `RETRY_SECONDS` with the rows recorded less than
    `PENDING_SECONDS` ago, those of an order no longer kept and those without one included, unless the hub stops; any
    other failure ends the run, logged, and the next row that waits starts a new one. The run is marked as ended
    (`_flushing`) on every way out, so a failure never leaves the thread marked as running; so is the transaction of a
    hub (`_RUNNING`)."""
    try:
        while True:
            with _LOCK:
                if not _PENDING:
                    _flushing[0] = None
                    return
                key, (context, taken) = _PENDING.popitem()
                ended = _RUNNING[key] = threading.Event()
            try:
                found = _confirm(context, [row for row, _order, _since in taken])
            except Exception:
                with _LOCK:
                    clock, stopping = monotonic(), key in _STOPPING
                    kept = [] if stopping else [item for item in taken if clock - item[2] < PENDING_SECONDS]
                    # the rows recorded meanwhile wait too: beyond `PENDING_MOST` the oldest are not tried again
                    over = max(0, _pending() + len(kept) - PENDING_MOST)
                    # in a call of its own: no local keeps a dropped order through the pause and the next try
                    _lose_each(kept[:over])
                    kept = kept[over:]
                    if kept:
                        _context, rows = _PENDING.setdefault(key, (context, []))
                        rows[:0] = kept
                _ended(key, ended)
                LOG.warning("subscription orders: confirming %d rows failed; %d tried again", len(taken), len(kept))
                sleep(RETRY_SECONDS)
                continue
            except BaseException:
                _ended(key, ended)
                raise
            try:
                _confirmed(context, taken, found)
            finally:
                _ended(key, ended)
    except BaseException:
        with _LOCK:
            _flushing[0] = None
        LOG.exception("subscription orders: the flushing thread ended by a failure")
        raise


def _ended(key: int, ended: threading.Event) -> None:
    """The flushing thread's transaction with the rows of the hub `key` has ended (`_RUNNING`)."""
    with _LOCK:
        if _RUNNING.get(key) is ended:
            del _RUNNING[key]
    ended.set()


_confirm_off = timing.owned("thread", "subscription_orders.flush", _confirm_all)
"""`_confirm_all` with its statements under its own name: the thread carries no context."""


def _durable(order: Order) -> bool:
    """Under the lock: `durable`."""
    if order.answer.done() and order.answer.exception() is not None:
        return True
    if order.dropped or order.leaving or not order.recorded:
        return False
    return all(row in order.confirmed for row in order.rows)


def durable(order: Order) -> bool:
    """Whether the order's answer may leave (module docstring), from memory alone: every request that left or shared it
    has its read recorded, at least one did, and the flushing thread confirmed each of their rows; a failed answer holds
    no figure and leaves at once. No statement, never a wait."""
    with _LOCK:
        return _durable(order)


def first_durable(found: Sequence[Order]) -> Order | None:
    """The first of `found` whose answer may leave (`durable`), None while none may."""
    return next((order for order in found if durable(order)), None)


def stop(context: Any) -> None:
    """Drop the orders of this hub and its rows that wait for the flushing thread, and wait for the order being made
    (`_MAKING`, also one dropped while it is made) and for a transaction of the thread with the rows of this hub
    (`_RUNNING`), not for its transactions of other hubs. The hub calls it in its stop, before its pool closes."""
    with _LOCK:
        _STOPPING.add(id(context))
        _PENDING.pop(id(context), None)
        running = _RUNNING.get(id(context))
        making = _MAKING[0]
        # the order being made, also one no longer kept (`_lose`): its work uses the pool
        made: list[Future[Any]] = [making.answer] if making is not None and making.context is context else []
        for order in [order for order in _ORDERS.values() if order.context is context]:
            if order.answer.running():
                made.append(order.answer)
                _ORDERS.pop(order.id)
            else:
                _drop(order)
    try:
        wait(made)
        if running is not None:
            running.wait()
    finally:
        with _LOCK:
            _STOPPING.discard(id(context))
            _PENDING.pop(id(context), None)
