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
  (`repeated`): the order is found by what it asks for, and its answer is given once. The repetition belongs to the
  request that left the order, so it also takes an answer whose work began before it. Such an order is never shared
  with a client that names its orders.
- **A page of the hours from before SUB-HOURS-ORDER** names no order either, but repeats its read every minute with a
  new end (`unnamed`, PR-3672): its order is found by the start and the minute of its span, and by an end at most
  `UNNAMED_KEPT_SECONDS` away from the one it was left for. Its answer is kept `UNNAMED_KEPT_SECONDS`, longer than such
  a page waits between two reads, and stays for every repetition while it is the newest made one; each repetition that
  takes it leaves the order of its own span for the next one.
- **No figure leaves before its read is on the disk** (ADR-063 section 3 as amended on 2026-12-28). The read that
  leaves or shares an order holds no figure, so its audit row commits without waiting for the disk
  (`agent_hub.http.readlog.Deferred`); the order counts such reads (`leaving`) and keeps, for each, the position in the
  write-ahead log after its row (`marks`). A request hands out the order's answer only once every such read is recorded
  and the log is on the disk up to the last of these positions (`durable`, one short read, never a wait); until then
  the order answers like one being made. One thread of its own has the log written to the disk past such rows right
  after they are recorded (`_flush_off`), with a commit that waits for the disk outside every request, so the figures
  leave as soon as the disk takes them and not only when the database's writer of the log comes by.
- A failure of the work is the answer of the request that fetches it.
- A hub that stops waits for the order being made, before its pool closes, and drops the others (`stop`)."""

from __future__ import annotations

import logging
import re
import secrets
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Hashable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from agent_hub.errors import HubError
from agent_hub.http import timing
from agent_hub.http.readlog import Deferred, wal_position

LOG = logging.getLogger("agent_hub.subscriptions")
OWNER = "me.subscriptions.summary"
"""The owner of the statements of a summary's order (`Scope.owner`)."""
WORKERS = 1
"""One: the interpreter runs one thread at a time, so more of them make the same answers no sooner and take more of it
from the requests beside them."""
KEPT_SECONDS = 60.0
KEPT = 64
UNNAMED_KEPT_SECONDS = 300.0
"""How long the answer of an order of a page that names no order is kept (`unnamed`): such a page reads every 60 s, a
little later when its timer is late and once a minute when its tab is in the background, so an answer kept only 60 s
after it was made could be gone at the next read. It is also the farthest end of a repetition that still takes it."""
UNNAMED_KEPT = 64
"""The answers of such orders kept at most, beside the `KEPT` of the clients that name their orders."""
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
    marks: list[int] = field(default_factory=list)
    """The positions in the write-ahead log after the rows of those reads committed without waiting for the disk."""
    flushed: int = 0
    """The position up to which the log was found on the disk (`durable`)."""

    @property
    def unnamed(self) -> bool:
        """Left by a client that names no order (`repeated`, `unnamed`)."""
        return isinstance(self.asked, tuple) and bool(self.asked) and self.asked[0] == UNNAMED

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


def _drop(order: Order) -> None:
    """Under the lock: an order that waits, or one with its answer."""
    if order.waiting:
        _WAITING.remove(order)
        order.work = None
        order.answer.cancel()
    _ORDERS.pop(order.id, None)


def _tidy() -> None:
    """Under the lock: drop the answers that are no longer kept (module docstring)."""
    clock = monotonic()
    for unnamed, seconds, most in ((False, KEPT_SECONDS, KEPT), (True, UNNAMED_KEPT_SECONDS, UNNAMED_KEPT)):
        ended = [order for order in _ORDERS.values() if order.ended is not None and order.unnamed is unnamed]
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
        _make(order, work)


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


def repeated(
    context: Any, user: UUID, asked: Hashable, leave: Callable[[], Callable[[], bytes]], *, scope: Scope
) -> Future[bytes] | None:
    """For a client that repeats its request instead of naming an order: the made answer of the order its request
    before left, which is then no longer kept; None while that order is not made, or once a new one is left
    (`place`). `leave` checks the request and gives the work of that new order. It is not called for a repetition,
    which was checked when its order was left: a span that ends now would grow with every repetition."""
    asked = (UNNAMED, asked)
    with _LOCK:
        _tidy()
        for order in _ORDERS.values():
            if order.context is context and (order.user, order.scope, order.asked) == (user, scope, asked):
                if not order.answer.done():
                    return None
                return _ORDERS.pop(order.id).answer
    place(context, user, asked, leave(), scope=scope)
    return None


def unnamed(
    context: Any, user: UUID, start: tuple[Any, ...], *, scope: Scope, fits: Callable[[Order], bool]
) -> list[Order]:
    """For a page of the hours that names no order (module docstring): the made answers of `user` for `scope` that a
    request without an order left (`asked` begins with `UNNAMED` and `start`) and that `fits` the span of this request,
    the newest first; empty while there is none. They stay kept for further repetitions: the page may be open in several
    tabs, and each repetition that takes one leaves the order of its own span (`place` with `(UNNAMED, *start, ...)`).
    The newest one may still wait for the disk (`first_durable`), so the older ones are named as well."""
    with _LOCK:
        _tidy()
        made = [
            order
            for order in _ORDERS.values()
            if order.context is context
            and (order.user, order.scope) == (user, scope)
            and order.unnamed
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


def recording(order: Order, statuses: frozenset[int]) -> Deferred:
    """The read of a request that left or shared `order` (`place` with `leaving`), recorded without waiting for the disk
    when its answer has one of `statuses`: the position after its row joins the order's `marks`. A request whose read is
    not recorded (its answer failed, or has another status) leaves none."""

    def recorded(mark: int | None) -> None:
        with _LOCK:
            order.leaving -= 1
            order.recorded = True
            if mark is not None:
                order.marks.append(mark)
        if mark is not None:
            try:
                _want_flush(order.context, mark)
            except Exception:  # the read is recorded; the fetch then finds the log on the disk by itself
                LOG.warning("subscription orders: the flush of the log could not be started")

    def abandoned() -> None:
        with _LOCK:
            order.leaving -= 1

    return Deferred(statuses, recorded, abandoned)


FLUSHED = "SELECT pg_catalog.pg_current_wal_flush_lsn()::text"
"""The position up to which the write-ahead log is on the disk."""
FLUSH = "SELECT pg_catalog.pg_logical_emit_message(true, 'agent_hub.flush', '')::text"
"""A record that changes nothing, committed with a commit that waits for the disk (`_flush_off`): the log is on the disk
past the position it names once the commit returns."""
_flusher = ThreadPoolExecutor(max_workers=1, thread_name_prefix="agent-hub-flush")
_WANTED: dict[int, tuple[Any, int]] = {}
"""Per hub (`Order.context`, by its identity: a hub's context compares by value), the hub and the farthest position of
a read row that waits for the disk (`_want_flush`)."""
_FLUSHED_AT: dict[int, int] = {}
"""Per hub, by its identity, the position up to which `_flush_off` found the log on the disk (`stop` drops it)."""
_flushing: list[Future[None] | None] = [None]
"""The run of `_flush_off` while it goes."""


def _want_flush(context: Any, mark: int) -> None:
    """Have the log written to the disk past `mark` outside every request (`_flush_off`), so the order's answer leaves
    as soon as the disk takes it and not only when the database's own writer of the log comes by, a few hundred ms
    later. Nothing here waits."""
    with _LOCK:
        if mark <= _FLUSHED_AT.get(id(context), 0):
            return
        _context, wanted = _WANTED.get(id(context), (context, 0))
        _WANTED[id(context)] = (context, max(wanted, mark))
        if _flushing[0] is not None:
            return
        _flushing[0] = _flusher.submit(_flush_off)


def _flush_all() -> None:
    """The flushing thread (`_flush_off`): one commit that waits for the disk per hub with rows waiting (`FLUSH`),
    until none waits. It is the only statement of the orders that waits for the disk, and no request waits for it: a
    fetch that comes before it is done finds the order `working` (ADR-063 section 3, amendment of 2026-12-28). A
    failure is logged; the fetch then finds the log on the disk by itself (`first_durable`)."""
    while True:
        with _LOCK:
            if not _WANTED:
                _flushing[0] = None
                return
            key, (context, _mark) = _WANTED.popitem()
        try:
            with context.pool.connection() as connection, connection.transaction():
                ((text,),) = connection.execute(FLUSH).fetchall()
        except Exception:
            LOG.warning("subscription orders: writing the log to the disk failed; the fetch finds it there by itself")
            continue
        with _LOCK:
            _FLUSHED_AT[key] = max(_FLUSHED_AT.get(key, 0), wal_position(text))


_flush_off = timing.owned("thread", "subscription_orders.flush", _flush_all)
"""`_flush_all` with its statements under its own name: the thread carries no context."""


def durable(connection: Any, order: Order) -> bool:
    """Whether the order's answer may leave (module docstring): every request that left or shared it has its read
    recorded, at least one did, and the log is on the disk past each of their rows. One short read while that is not
    known yet, none afterwards; never a wait for the disk."""
    return first_durable(connection, (order,)) is order


def known(found: Sequence[Order]) -> tuple[Order | None, bool]:
    """Without a statement: the first of `found` whose answer may leave as far as this process knows (`durable`), and
    whether a read of the log's position on the disk could still decide for an order before it (`first_durable`). The
    flushing thread has mostly found the log on the disk before the fetch comes, so a route asks the database, in a
    hand-over to a worker thread, only when this says so."""
    for order in found:
        if order.answer.done() and order.answer.exception() is not None:
            return order, False
        with _LOCK:
            if order.leaving or not order.recorded:
                continue
            if max(order.marks, default=0) <= max(order.flushed, _FLUSHED_AT.get(id(order.context), 0)):
                return order, False
        return None, True
    return None, False


def first_durable(connection: Any, found: Sequence[Order]) -> Order | None:
    """The first of `found` whose answer may leave (`durable`), None while none may. A failed answer holds no figure and
    leaves at once. At most one short read for all of them; never a wait for the disk."""
    taken, asking = known(found)
    if not asking:
        return taken
    flushed: int | None = None
    for order in found:
        if order.answer.done() and order.answer.exception() is not None:
            return order
        with _LOCK:
            if order.leaving or not order.recorded:
                continue
            wanted = max(order.marks, default=0)
            if wanted <= max(order.flushed, _FLUSHED_AT.get(id(order.context), 0)):
                return order
        if flushed is None:
            ((text,),) = connection.execute(FLUSHED).fetchall()
            flushed = wal_position(text)
        with _LOCK:
            order.flushed = max(order.flushed, flushed)
        if flushed >= wanted:
            return order
    return None


def stop(context: Any) -> None:
    """Drop the orders of this hub and wait for the one being made and for a flush of the log (`_flush_off`). The hub
    calls it in its stop, before its pool closes."""
    with _LOCK:
        _WANTED.pop(id(context), None)
        _FLUSHED_AT.pop(id(context), None)
        flushing = _flushing[0]
        made: list[Future[Any]] = [] if flushing is None else [flushing]
        for order in [order for order in _ORDERS.values() if order.context is context]:
            if order.answer.running():
                made.append(order.answer)
                _ORDERS.pop(order.id)
            else:
                _drop(order)
    wait(made)
    with _LOCK:
        _FLUSHED_AT.pop(id(context), None)
