"""U-HUB-subscriptions (the orders of the summary; ADR-2721 point 10, ADR-1191 section 4, SUB-SUMMARY-ORDER;
`agent_hub.subscriptions.orders`): `GET /v1/me/subscriptions/summary` reads, computes and encodes nothing in the
request. It leaves an order and answers at once; a request that names the order gets the figures once they are made.
No figure is older than the request that left its order, requests of one user that wait together share one, an order
belongs to its user, and what is no longer kept is ordered anew."""

from __future__ import annotations

import gc
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.errors import HubError
from agent_hub.http import readlog, timing
from agent_hub.subscriptions import orders, summary
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_subscription_summary import _record
from tests.platform.hub.orgs.support import Actor, new_id

SUMMARY = "/v1/me/subscriptions/summary"
WAIT = 20.0
USER, OTHER = uuid4(), uuid4()


class _Hub:
    """The context of a hub (`orders.place`): only its identity counts."""


@pytest.fixture
def hub_context() -> Iterator[_Hub]:
    found = _Hub()
    yield found
    orders.stop(found)


class _Held:
    """The thread of the orders held by a piece of work of another hub until `free`."""

    def __init__(self) -> None:
        self.context, self.begun, self.released = _Hub(), threading.Event(), threading.Event()
        orders.place(self.context, USER, "held", self._work)
        assert self.begun.wait(WAIT)

    def _work(self) -> bytes:
        self.begun.set()
        assert self.released.wait(WAIT)
        return b"held"

    def free(self) -> None:
        self.released.set()
        orders.stop(self.context)


@pytest.fixture
def held() -> Iterator[_Held]:
    found = _Held()
    yield found
    found.free()


def _place(context: Any, asked: str, user: UUID = USER, work: Callable[[], bytes] | None = None) -> orders.Order:
    return orders.place(context, user, asked, work or asked.encode)


# --- the orders themselves ---


def test_waiting_requests_for_the_same_figures_share_one_order(hub_context: _Hub, held: _Held) -> None:
    made: list[str] = []

    def work() -> bytes:
        made.append("made")
        return b"figures"

    first = _place(hub_context, "a", work=work)
    assert first.state == "waiting"
    assert [_place(hub_context, "a", work=work) for _ in range(9)] == [first] * 9
    # other figures, another user and another hub: an order of their own
    others = [_place(hub_context, "b"), _place(hub_context, "a", OTHER), _place(_Hub(), "a")]
    assert len({first.id, *(order.id for order in others)}) == 4
    held.free()
    assert first.answer.result(WAIT) == b"figures"
    assert made == ["made"]
    assert [order.answer.result(WAIT) for order in others] == [b"b", b"a", b"a"]


def test_a_request_never_gets_an_answer_whose_work_began_before_it(hub_context: _Hub) -> None:
    begun, go = threading.Event(), threading.Event()

    def work() -> bytes:
        begun.set()
        assert go.wait(WAIT)
        return b"before"

    first = _place(hub_context, "a", work=work)
    assert begun.wait(WAIT)
    assert first.state == "working"
    second = _place(hub_context, "a", work=lambda: b"after")
    go.set()
    assert (first.answer.result(WAIT), second.answer.result(WAIT)) == (b"before", b"after")
    # nor one that is made already
    assert _place(hub_context, "a", work=lambda: b"later").answer.result(WAIT) == b"later"


def test_the_work_runs_in_the_order_of_arrival_on_one_thread_under_its_own_owner(
    hub_context: _Hub, held: _Held
) -> None:
    seen: list[tuple[str, str]] = []

    def work(name: str) -> Callable[[], bytes]:
        def run() -> bytes:
            owner = timing.CURRENT.get()
            assert owner is not None
            seen.append((name, f"{owner.kind} {owner.route}"))
            return b""

        return run

    placed = [_place(hub_context, str(n), uuid4(), work(str(n))) for n in range(20)]
    held.free()
    for order in placed:
        order.answer.result(WAIT)
    assert seen == [(str(n), f"task {orders.OWNER}") for n in range(20)]
    orders.place(hub_context, USER, "a", work("hours"), scope=orders.Scope("hours", uuid4())).answer.result(WAIT)
    assert seen[-1] == ("hours", "task hours")


def test_an_order_is_found_by_its_user_in_its_hub_only(hub_context: _Hub) -> None:
    order = _place(hub_context, "a")
    assert orders.find(hub_context, USER, order.id) is order
    assert orders.find(hub_context, OTHER, order.id) is None
    assert orders.find(_Hub(), USER, order.id) is None
    assert orders.find(hub_context, USER, "A" * 22) is None
    assert orders.find(hub_context, USER, None) is None
    for name in ("", "x", "A" * 21, "A" * 23, "A" * 21 + "."):
        with pytest.raises(HubError) as refused:
            orders.find(hub_context, USER, name)
        assert refused.value.code == "request_invalid"


def test_an_order_is_found_for_its_own_read_and_organization_only(hub_context: _Hub, held: _Held) -> None:
    """The orders of the summary and of the token use per hour share the thread and the limits, never an answer: the
    same words asked of another read or for another organization are an order of their own."""
    scopes = [orders.SUMMARY, orders.Scope("hours"), *(orders.Scope("org.hours", uuid4()) for _ in range(2))]
    placed = [
        orders.place(hub_context, USER, "a", f"{number}".encode, scope=scope) for number, scope in enumerate(scopes)
    ]
    assert len({order.id for order in placed}) == len(scopes)
    for order, own in zip(placed, scopes, strict=True):
        assert orders.place(hub_context, USER, "a", "".encode, scope=own) is order
        for scope in scopes:
            found = orders.find(hub_context, USER, order.id, scope=scope)
            assert found is (order if scope == own else None)
    # one limit for all of them: the oldest goes, whichever read left it
    for number in range(orders.WAITING - len(scopes) + 1):
        _place(hub_context, f"further {number}")
    assert [order.answer.cancelled() for order in placed] == [True, False, False, False]
    held.free()
    assert [order.answer.result(WAIT) for order in placed[1:]] == [b"1", b"2", b"3"]


def test_an_order_belongs_to_the_read_it_was_left_for(hub_context: _Hub, held: _Held) -> None:
    """`Scope`: the same figures of another read are another order, found under its own scope only; its statements count
    under the name of that read."""
    seen: list[str] = []

    def work() -> bytes:
        owner = timing.CURRENT.get()
        assert owner is not None
        seen.append(f"{owner.kind} {owner.route}")
        return b""

    scopes = (orders.SUMMARY, orders.USAGE)
    placed = {scope: orders.place(hub_context, USER, "a", work, scope=scope) for scope in scopes}
    assert orders.place(hub_context, USER, "a", work, scope=orders.USAGE) is placed[orders.USAGE]
    for scope, order in placed.items():
        assert [orders.find(hub_context, USER, order.id, scope=other) is order for other in placed] == [
            other == scope for other in placed
        ]
    held.free()
    for order in placed.values():
        order.answer.result(WAIT)
    assert seen == ["task me.subscriptions.summary", "task me.subscriptions.usage"]


def test_an_answer_is_kept_for_a_while_and_only_so_many(hub_context: _Hub, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [1000.0]
    monkeypatch.setattr(orders, "monotonic", lambda: clock[0])
    old = _place(hub_context, "old")
    old.answer.result(WAIT)
    _ended(old)
    clock[0] += orders.KEPT_SECONDS
    assert orders.find(hub_context, USER, old.id) is old
    clock[0] += 0.1
    assert orders.find(hub_context, USER, old.id) is None
    monkeypatch.setattr(orders, "KEPT", 3)
    kept = [_place(hub_context, str(n)) for n in range(5)]
    for order in kept:
        order.answer.result(WAIT)
        _ended(order)
    assert [orders.find(hub_context, USER, order.id) is order for order in kept] == [False, False, True, True, True]


def test_only_the_answers_of_a_page_of_the_hours_are_kept_longer(
    hub_context: _Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR-3672: an answer a client that names no order repeats its request for (`repeated`, SUB-USAGE-ORDER) is kept
    `KEPT_SECONDS` and counts among the `KEPT`, as every other one; only those of a page of the hours (`PAGE`) are kept
    `PAGE_KEPT_SECONDS`, at most `PAGE_KEPT` of them beside the others."""
    clock = [1000.0]
    monkeypatch.setattr(orders, "monotonic", lambda: clock[0])

    def left(asked: str) -> orders.Order:
        assert orders.repeated(hub_context, USER, asked, lambda: asked.encode, scope=orders.USAGE).left is not None
        [order] = [order for order in orders._ORDERS.values() if order.asked == (orders.UNNAMED, asked)]
        order.answer.result(WAIT)
        _ended(order)
        return order

    page = orders.place(hub_context, USER, (orders.PAGE, "since", None, "until"), lambda: b"page")
    page.answer.result(WAIT)
    _ended(page)
    old = left("old")
    clock[0] += orders.KEPT_SECONDS + 0.1
    # no longer kept: the repetition leaves a new order
    assert orders.repeated(hub_context, USER, "old", lambda: "again".encode, scope=orders.USAGE).left is not None
    assert old.id not in orders._ORDERS
    assert page.id in orders._ORDERS
    clock[0] += orders.PAGE_KEPT_SECONDS
    assert orders.find(hub_context, USER, page.id) is None
    monkeypatch.setattr(orders, "KEPT", 3)
    kept = [left(str(n)) for n in range(5)]
    assert [order.id in orders._ORDERS for order in kept] == [False, False, True, True, True]


def test_the_flushing_thread_tries_again_and_is_never_left_marked_as_running(
    hub_context: _Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR-3672: a failed transaction of the flushing thread is tried again after a pause; a failure of any other kind
    ends the run, and the next row starts a new one."""
    paused: list[float] = []
    calls: list[int] = []
    monkeypatch.setattr(orders, "sleep", paused.append)

    def confirm(_context: Any, rows: Any) -> set[Any]:
        calls.append(len(rows))
        if len(calls) == 1:
            raise RuntimeError("the database is away")
        return set(rows)

    monkeypatch.setattr(orders, "_confirm", confirm)
    order = orders.place(hub_context, USER, "a", lambda: b"a", leaving=True)
    order.answer.result(WAIT)
    orders.recording(order, frozenset({200})).recorded(readlog.Stored(seq=1, hash="a"))
    _settled_flush()
    assert (orders.durable(order), calls, paused) == (True, [1, 1], [orders.RETRY_SECONDS])

    real = orders._confirmed

    def broken(*_args: Any) -> None:
        raise RuntimeError("a defect")

    monkeypatch.setattr(orders, "_confirmed", broken)
    again = orders.place(hub_context, USER, "b", lambda: b"b", leaving=True)
    again.answer.result(WAIT)
    orders.recording(again, frozenset({200})).recorded(readlog.Stored(seq=2, hash="b"))
    _settled_flush()
    assert not orders.durable(again)
    monkeypatch.setattr(orders, "_confirmed", real)
    later = orders.place(hub_context, USER, "c", lambda: b"c", leaving=True)
    orders.recording(later, frozenset({200})).recorded(readlog.Stored(seq=3, hash="c"))
    _settled_flush()
    assert orders.durable(later)


def test_rows_without_a_kept_order_are_confirmed_and_tried_again_for_a_bounded_time(
    hub_context: _Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR-3672, Review 1 run 2: the row of a read that leaves no order (`unordered`) goes to the flushing thread too,
    and so does the row of an order no longer kept; a failed transaction is tried again for each of them while it was
    recorded less than `PENDING_SECONDS` ago, and a lost one is forgotten by the read log."""
    clock = [1000.0]
    monkeypatch.setattr(orders, "monotonic", lambda: clock[0])
    paused: list[float] = []

    def pause(seconds: float) -> None:
        paused.append(seconds)
        clock[0] += 100.0

    monkeypatch.setattr(orders, "sleep", pause)
    tried: list[list[Any]] = []

    def failing(_context: Any, rows: Any) -> set[Any]:
        tried.append(list(rows))
        raise RuntimeError("the database is away")

    monkeypatch.setattr(orders, "_confirm", failing)
    row = readlog.Stored(seq=1, hash="a")
    orders.unordered(hub_context, frozenset({200})).recorded(row)
    _settled_flush()
    # tried at 0, 100, 200 and 300 s after it was recorded; not again after the last failure
    assert (tried, paused) == ([[row]] * 4, [orders.RETRY_SECONDS] * 4)
    assert orders.PENDING_SECONDS == readlog.READ_WINDOW_SECONDS == 300.0

    forgotten: list[list[Any]] = []

    class _Log:
        def forget(self, lost: Any) -> None:
            forgotten.append(list(lost))

    hub_context.read_log = _Log()  # type: ignore[attr-defined]
    monkeypatch.setattr(orders, "_confirm", lambda _context, _rows: set())
    dropped = orders.place(hub_context, USER, "a", lambda: b"a", leaving=True)
    dropped.answer.result(WAIT)
    orders.forget(dropped)
    lost = readlog.Stored(seq=2, hash="b")
    orders.recording(dropped, frozenset({200})).recorded(lost)
    orders.unordered(hub_context, frozenset({200})).recorded(row)
    _settled_flush()
    assert [found for batch in forgotten for found in batch] == [lost, row]
    assert dropped.dropped


def _settled_flush() -> None:
    """Wait until the flushing thread has no run (`orders._flushing`)."""
    until = time.monotonic() + WAIT
    while orders._flushing[0] is not None:
        assert time.monotonic() < until, "the flushing thread stays marked as running"
        time.sleep(0.001)


def test_an_order_whose_reads_were_not_recorded_is_dropped(hub_context: _Hub, held: _Held) -> None:
    """PR-3672: a request that left an order and whose read is not recorded drops it, unless another request is about to
    record a read for it or has; the next request leaves a new one."""
    alone = orders.place(hub_context, USER, "a", lambda: b"a", leaving=True)
    orders.recording(alone, frozenset({200})).settle()
    assert (alone.dropped, orders.find(hub_context, USER, alone.id)) == (True, None)
    shared = orders.place(hub_context, USER, "b", lambda: b"b", leaving=True)
    assert orders.place(hub_context, USER, "b", lambda: b"b", leaving=True) is shared
    orders.recording(shared, frozenset({200})).settle()
    assert orders.find(hub_context, USER, shared.id) is shared
    orders.recording(shared, frozenset({200})).recorded(None)
    assert orders.find(hub_context, USER, shared.id) is shared
    held.free()
    assert orders.durable(shared)
    assert shared.answer.result(WAIT) == b"b"


def test_a_failed_answer_is_handed_out_once(hub_context: _Hub) -> None:
    """PR-3672, Review 1 run 3: of requests that take a failed answer at the same time, one alone gets it (`taking`,
    one step under the lock); the others are answered as for an order no longer kept. Its status is that of the
    failure when the hub raised it (`failed`); made figures are taken by every request while they are kept."""

    def failed() -> bytes:
        raise HubError("unavailable")

    order = _place(hub_context, "a", work=failed)
    with pytest.raises(HubError):
        order.answer.result(WAIT)
    assert orders.failed(order) == frozenset({503})
    with ThreadPoolExecutor(max_workers=8) as pool:
        taken = list(pool.map(lambda _n: orders.taking(order), range(32)))
    assert taken.count(True) == 1
    with pytest.raises(HubError):
        orders.handed(order)
    assert orders.find(hub_context, USER, order.id) is None

    def broken() -> bytes:
        raise RuntimeError("a defect")

    other = _place(hub_context, "b", work=broken)
    with pytest.raises(RuntimeError):
        other.answer.result(WAIT)
    assert orders.failed(other) == frozenset()
    made = _place(hub_context, "c")
    made.answer.result(WAIT)
    assert (orders.taking(made), orders.taking(made), orders.failed(made)) == (True, True, frozenset())
    assert orders.find(hub_context, USER, made.id) is made


def test_a_repetition_takes_an_answer_only_once_it_may_leave(hub_context: _Hub) -> None:
    """PR-3672, Review 1 run 3: a client that names no order (`repeated`, SUB-USAGE-ORDER) leaves an order whose read it
    records; a made answer stays kept while its read is not confirmed, and the repetition after that takes it once."""
    left = orders.repeated(hub_context, USER, "span", lambda: lambda: b"figures", scope=orders.USAGE).left
    assert left is not None
    assert left.answer.result(WAIT) == b"figures"
    assert orders.repeated(hub_context, USER, "span", lambda: lambda: b"other", scope=orders.USAGE) == (
        orders.Repetition()
    )
    assert orders.find(hub_context, USER, left.id, scope=orders.USAGE) is left
    orders.recording(left, frozenset({429})).recorded(None)
    taken = orders.repeated(hub_context, USER, "span", lambda: lambda: b"other", scope=orders.USAGE)
    assert taken == orders.Repetition(taken=left)
    assert orders.find(hub_context, USER, left.id, scope=orders.USAGE) is None


def test_a_flushing_thread_that_cannot_start_is_logged(
    hub_context: _Hub, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """`_want` when the interpreter ends: the thread is not marked as running, and the next row tries to start it."""

    class _Gone:
        def submit(self, *_args: Any) -> Any:
            raise RuntimeError("cannot schedule new futures after interpreter shutdown")

    monkeypatch.setattr(orders, "_flusher", _Gone())
    orders.unordered(hub_context, frozenset({200})).recorded(readlog.Stored(seq=1, hash="a"))
    assert orders._flushing[0] is None
    assert "the flushing thread could not be started" in caplog.text


def test_a_stop_waits_only_for_a_transaction_of_its_own_hub_and_tries_none_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR-3672, Review 1 run 3: the flushing thread serves every hub of the process; a hub's stop waits for the thread's
    transaction with its own rows, not for one of another hub, and a transaction of a stopping hub that fails is not
    tried again."""
    first, second = _Hub(), _Hub()
    begun, go, tried = threading.Event(), threading.Event(), []

    def confirm(context: Any, rows: Any) -> set[Any]:
        tried.append(context)
        begun.set()
        assert go.wait(WAIT)
        raise RuntimeError("the pool is closing")

    monkeypatch.setattr(orders, "_confirm", confirm)
    monkeypatch.setattr(orders, "sleep", lambda _seconds: None)
    orders.unordered(first, frozenset({200})).recorded(readlog.Stored(seq=1, hash="a"))
    assert begun.wait(WAIT)
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            pool.submit(orders.stop, second).result(5.0)  # the running transaction is the first hub's
            stopping = pool.submit(orders.stop, first)
            time.sleep(0.05)
            assert not stopping.done()
        finally:
            go.set()
        stopping.result(WAIT)
    _settled_flush()
    assert tried == [first]


def _ended(order: orders.Order) -> None:
    """Wait for the time of the end, which the thread notes right after the answer is there."""
    until = time.monotonic() + WAIT
    while order.ended is None:
        assert time.monotonic() < until
        time.sleep(0.001)


def test_a_user_with_too_many_waiting_orders_loses_the_oldest_and_nobody_else_one(
    hub_context: _Hub, held: _Held
) -> None:
    other = _place(hub_context, "other", OTHER)
    placed = [_place(hub_context, str(n)) for n in range(orders.WAITING + 2)]
    found = [orders.find(hub_context, USER, order.id) is order for order in placed]
    assert found == [False, False, *([True] * orders.WAITING)]
    assert all(order.answer.cancelled() for order in placed[:2])
    held.free()
    assert [order.answer.result(WAIT) for order in placed[2:]] == [b"%d" % n for n in range(2, orders.WAITING + 2)]
    assert other.answer.result(WAIT) == b"other"


def test_nothing_of_a_dropped_order_stays(hub_context: _Hub, held: _Held) -> None:
    """While the thread is held a user asks for ever other figures: only the orders kept for them hold their work."""

    class Work:
        def __call__(self) -> bytes:
            return b""

    seen: list[weakref.ref[Work]] = []
    for number in range(200):
        work = Work()
        seen.append(weakref.ref(work))
        _place(hub_context, str(number), work=work)
        del work
    gc.collect()
    assert [ref() is not None for ref in seen] == [False] * (200 - orders.WAITING) + [True] * orders.WAITING
    held.free()


def test_the_answers_are_trimmed_when_they_are_made(
    hub_context: _Hub, held: _Held, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a further request, too."""
    monkeypatch.setattr(orders, "KEPT", 3)
    placed = [_place(hub_context, "a", uuid4()) for _ in range(6)]
    held.free()
    for order in placed:
        order.answer.result(WAIT)
    assert [order.id in orders._ORDERS for order in placed] == [False] * 3 + [True] * 3


def test_an_order_being_made_is_not_dropped_and_the_stop_waits_for_it() -> None:
    """Its user leaves more orders than are kept while it is made: the oldest waiting one goes, never this one."""
    context, begun, go = _Hub(), threading.Event(), threading.Event()

    def work() -> bytes:
        begun.set()
        assert go.wait(WAIT)
        return b"made"

    running = _place(context, "running", work=work)
    assert begun.wait(WAIT)
    waiting = [_place(context, str(number)) for number in range(orders.WAITING + 3)]
    assert orders.find(context, USER, running.id) is running
    assert [order.answer.cancelled() for order in waiting] == [True] * 3 + [False] * orders.WAITING
    with ThreadPoolExecutor(1) as pool:
        stopping = pool.submit(orders.stop, context)
        time.sleep(0.05)
        assert not stopping.done()
        go.set()
        stopping.result(WAIT)
    assert running.answer.result(0) == b"made"
    assert all(order.answer.cancelled() for order in waiting)


def test_many_requests_and_stops_at_once_lose_no_order() -> None:
    """Sharing, dropping, taking and stopping at the same time: every order ends, made or dropped, and after the stop of
    its hub no work of it runs."""
    hubs = [_Hub() for _ in range(4)]
    stopped: set[int] = set()
    late: list[int] = []

    def ask(number: int) -> list[orders.Order]:
        hub = hubs[number]

        def work() -> bytes:
            if number in stopped:
                late.append(number)
            return b""

        found = [_place(hub, str(turn % 13), work=work) for turn in range(400)]
        orders.stop(hub)
        stopped.add(number)
        return found

    with ThreadPoolExecutor(len(hubs)) as pool:
        placed = [order for orders_of in pool.map(ask, range(len(hubs))) for order in orders_of]
    assert all(order.answer.done() for order in placed)
    assert late == []
    assert not any(order.context in hubs for order in orders._ORDERS.values())


def test_a_stopping_hub_waits_for_the_order_being_made_and_drops_its_others() -> None:
    context, begun, go = _Hub(), threading.Event(), threading.Event()
    ended: list[str] = []

    def work() -> bytes:
        begun.set()
        assert go.wait(WAIT)
        ended.append("ended")
        return b""

    running, waiting = _place(context, "a", work=work), _place(context, "b")
    assert begun.wait(WAIT)
    with ThreadPoolExecutor(1) as pool:
        stopping = pool.submit(orders.stop, context)
        time.sleep(0.05)
        assert not stopping.done()
        go.set()
        stopping.result(WAIT)
    assert ended == ["ended"]
    assert waiting.answer.cancelled()
    assert orders.find(context, USER, running.id) is None


@pytest.mark.parametrize("left", ["place", "repeated"])
def test_a_stop_waits_for_an_order_dropped_while_it_is_made(left: str) -> None:
    """PR-3797 finding D: the request that left an order whose work runs is not recorded, so it drops the order
    (`_lose`); the order is no longer kept, but its work still uses the pool, and the stop of its hub waits for it. So
    also for the order of a client of `GET /v1/me/subscriptions/usage` that names no order (`repeated`)."""
    context, begun, go = _Hub(), threading.Event(), threading.Event()

    def work() -> bytes:
        begun.set()
        assert go.wait(WAIT)
        return b"made"

    if left == "place":
        running = orders.place(context, USER, "a", work, leaving=True)
    else:
        found = orders.repeated(context, USER, "span", lambda: work, scope=orders.USAGE).left
        assert found is not None
        running = found
    assert begun.wait(WAIT)
    orders.recording(running, frozenset({200, 429})).settle()
    assert running.dropped
    assert orders.find(context, USER, running.id, scope=running.scope) is None
    with ThreadPoolExecutor(1) as pool:
        stopping = pool.submit(orders.stop, context)
        time.sleep(0.05)
        assert not stopping.done()
        go.set()
        stopping.result(WAIT)
    assert running.answer.result(0) == b"made"
    assert not orders.durable(running)


@pytest.fixture
def gate() -> Iterator[threading.Event]:
    """The flushing thread held until the event is set (`orders._flusher`, one thread): what it is given waits."""
    found = threading.Event()
    held = orders._flusher.submit(found.wait, WAIT)
    yield found
    found.set()
    held.result(WAIT)


def test_a_waiting_row_holds_no_answer_and_their_number_is_bounded(
    hub_context: _Hub, monkeypatch: pytest.MonkeyPatch, gate: threading.Event
) -> None:
    """PR-3797 finding C: while confirming stalls, a row that waits for the flushing thread holds neither its order nor
    the answer, so an answer no longer kept is freed. At most `PENDING_MOST` rows wait: the order of a row beyond is
    dropped and never handed out, and a row without an order is not taken."""
    monkeypatch.setattr(orders, "_confirm", lambda _context, rows: set(rows))
    monkeypatch.setattr(orders, "PENDING_MOST", 3)

    def left(asked: str, seq: int) -> orders.Order:
        order = orders.place(hub_context, USER, asked, lambda: asked.encode() * 1000, leaving=True)
        order.answer.result(WAIT)
        orders.recording(order, frozenset({200})).recorded(readlog.Stored(seq=seq, hash=asked))
        return order

    evicted = left("evicted", 1)
    # the answer lies in the order's `Future`: once that is freed, so is the answer
    freed = weakref.ref(evicted.answer), weakref.ref(evicted)
    orders.forget(evicted)  # no longer kept, as by `KEPT` or `KEPT_SECONDS`
    del evicted
    until = time.monotonic() + WAIT
    while any(reference() is not None for reference in freed):  # the thread lets go of it after the answer is set
        assert time.monotonic() < until, "an answer no longer kept is held by its waiting row"
        gc.collect()
        time.sleep(0.001)
    kept = [left(asked, seq) for seq, asked in ((2, "b"), (3, "c"))]
    beyond = left("d", 4)
    assert beyond.dropped
    # so is the order of a client of `GET /v1/me/subscriptions/usage` that names no order (`repeated`)
    usage = orders.repeated(hub_context, USER, "span", lambda: lambda: b"usage", scope=orders.USAGE).left
    assert usage is not None
    orders.recording(usage, frozenset({200, 429})).recorded(readlog.Stored(seq=6, hash="u"))
    assert usage.dropped
    assert orders.repeated(hub_context, USER, "span", lambda: lambda: b"again", scope=orders.USAGE).left is not usage
    orders.unordered(hub_context, frozenset({200})).recorded(readlog.Stored(seq=5, hash="e"))
    assert sum(len(rows) for _context, rows in orders._PENDING.values()) == 3
    gate.set()
    _settled_flush()
    assert [orders.durable(order) for order in (*kept, beyond)] == [True, True, False]
    assert orders.find(hub_context, USER, beyond.id) is None


def _dropped_later(context: _Hub) -> list[orders.Order]:
    """An order with its answer whose read is recorded and which is then no longer kept, in a list: its holder, as a
    request that still runs, until the list is emptied; else only its waiting row knows it."""
    order = orders.place(context, USER, "dropped", lambda: b"dropped" * 1000, leaving=True)
    order.answer.result(WAIT)
    orders.recording(order, frozenset({200})).recorded(readlog.Stored(seq=1, hash="dropped"))
    orders.forget(order)  # no longer kept, as by `KEPT` or `KEPT_SECONDS`
    return [order]


def _freed(references: tuple[weakref.ref[Any], ...], when: str) -> None:
    until = time.monotonic() + WAIT
    while any(reference() is not None for reference in references):
        assert time.monotonic() < until, f"a dropped order or its answer is held {when}"
        gc.collect()
        time.sleep(0.001)


def test_an_order_dropped_after_a_failed_confirmation_is_freed_at_once(
    hub_context: _Hub, monkeypatch: pytest.MonkeyPatch, gate: threading.Event
) -> None:
    """PR-4096 (to-do of Review 2 of PR-3797): a failed transaction whose rows and those recorded meanwhile exceed
    `PENDING_MOST` drops the orders of the oldest (`_confirm_all`); no local of the flushing thread keeps such an order,
    nor its answer, alive through the pause before the next try or while that next transaction stalls."""
    monkeypatch.setattr(orders, "PENDING_MOST", 2)
    paused, pause_ends, confirming, confirm_ends = (threading.Event() for _ in range(4))
    calls: list[int] = []

    def confirm(context: Any, rows: Any) -> set[Any]:
        calls.append(len(rows))
        if len(calls) == 1:
            for seq in (2, 3):  # recorded meanwhile: with the failed row one more than `PENDING_MOST`
                orders.unordered(context, frozenset({200})).recorded(readlog.Stored(seq=seq, hash=str(seq)))
            raise RuntimeError("the database is away")
        confirming.set()
        assert confirm_ends.wait(WAIT)
        return set(rows)

    def pause(_seconds: float) -> None:
        paused.set()
        assert pause_ends.wait(WAIT)

    monkeypatch.setattr(orders, "_confirm", confirm)
    monkeypatch.setattr(orders, "sleep", pause)
    holder = _dropped_later(hub_context)
    freed = weakref.ref(holder[0].answer), weakref.ref(holder[0])
    try:
        gate.set()
        assert paused.wait(WAIT)
        # dropped by the failed transaction while its holder still ran; now the holder ends
        assert holder[0].dropped
        holder.clear()
        _freed(freed, "through the pause before the next try")
        pause_ends.set()
        assert confirming.wait(WAIT)
        _freed(freed, "while the next confirmation stalls")
    finally:
        pause_ends.set()
        confirm_ends.set()
    _settled_flush()
    # the failed row was dropped, not tried again; the two recorded meanwhile were confirmed
    assert calls == [1, 2]


def test_an_overflow_after_a_failed_confirmation_drops_a_live_order_behind_rows_without_one(
    hub_context: _Hub, monkeypatch: pytest.MonkeyPatch, gate: threading.Event
) -> None:
    """PR-4096 (to-do of Review 2): in a failed transaction a row without an order (`unordered`) and the row of an order
    already freed stand before the row of a live order, all three beyond `PENDING_MOST` with the rows recorded meanwhile
    (`_lose_each`): the live order is dropped, and exactly the rows within the bound are tried again."""
    monkeypatch.setattr(orders, "PENDING_MOST", 4)
    monkeypatch.setattr(orders, "sleep", lambda _seconds: None)
    meanwhile = [readlog.Stored(seq=seq, hash=str(seq)) for seq in (5, 6, 7)]
    tried: list[list[Any]] = []

    def confirm(context: Any, rows: Any) -> set[Any]:
        tried.append(list(rows))
        if len(tried) == 1:  # with the four failed rows three beyond `PENDING_MOST`
            for row in meanwhile:
                orders.unordered(context, frozenset({200})).recorded(row)
            raise RuntimeError("the database is away")
        return set(rows)

    monkeypatch.setattr(orders, "_confirm", confirm)

    def left(asked: str, seq: int) -> tuple[orders.Order, readlog.Stored]:
        order = orders.place(hub_context, USER, asked, asked.encode, leaving=True)
        order.answer.result(WAIT)
        row = readlog.Stored(seq=seq, hash=asked)
        orders.recording(order, frozenset({200})).recorded(row)
        return order, row

    unordered = readlog.Stored(seq=1, hash="unordered")
    orders.unordered(hub_context, frozenset({200})).recorded(unordered)
    holder, freed_row = left("freed", 2)
    orders.forget(holder)  # no longer kept, and nobody holds it: its row waits with a dead reference
    freed = (weakref.ref(holder),)
    del holder
    _freed(freed, "by its waiting row")
    (live, live_row), (survivor, survivor_row) = left("live", 3), left("survivor", 4)
    gate.set()
    _settled_flush()
    assert tried == [[unordered, freed_row, live_row, survivor_row], [survivor_row, *meanwhile]]
    assert live.dropped
    assert orders.find(hub_context, USER, live.id) is None
    assert (orders.durable(live), orders.durable(survivor)) == (False, True)


class _Ended(BaseException):
    """A failure that is no `Exception`, as `KeyboardInterrupt` or `SystemExit`, but the test's own: pytest goes on."""


def test_a_failure_that_is_no_exception_ends_the_run_and_marks_its_transaction_as_ended(
    hub_context: _Hub, monkeypatch: pytest.MonkeyPatch, gate: threading.Event, caplog: pytest.LogCaptureFixture
) -> None:
    """PR-4096 (to-do of Review 2): `_confirm` raises a `BaseException` that is no `Exception` (`_confirm_all`): the
    transaction's event in `_RUNNING` is set and removed, the run is marked as ended (`_flushing`), a stop of the hub
    does not wait, nothing is tried again, and the next recorded row starts a new run that confirms it."""
    paused: list[float] = []
    monkeypatch.setattr(orders, "sleep", paused.append)
    running: list[threading.Event] = []
    calls: list[int] = []

    def confirm(context: Any, rows: Any) -> set[Any]:
        calls.append(len(rows))
        if len(calls) == 1:
            running.append(orders._RUNNING[id(context)])
            raise _Ended
        return set(rows)

    monkeypatch.setattr(orders, "_confirm", confirm)
    orders.unordered(hub_context, frozenset({200})).recorded(readlog.Stored(seq=1, hash="a"))
    try:
        gate.set()
        _settled_flush()
        [ended] = running
        assert ended.is_set()
        assert id(hub_context) not in orders._RUNNING
        stopping = threading.Thread(target=orders.stop, args=(hub_context,), daemon=True)
        stopping.start()
        stopping.join(WAIT)
        assert not stopping.is_alive(), "the stop waits for a transaction that ended"
    finally:
        # also after a defect: no event left behind that a later stop waits for
        for ended in running:
            with orders._LOCK:
                if orders._RUNNING.get(id(hub_context)) is ended:
                    del orders._RUNNING[id(hub_context)]
            ended.set()
    order = orders.place(hub_context, USER, "b", lambda: b"b", leaving=True)
    order.answer.result(WAIT)
    orders.recording(order, frozenset({200})).recorded(readlog.Stored(seq=2, hash="b"))
    _settled_flush()
    assert orders.durable(order)
    # the first run logs its end after it is marked as ended: the one thread runs the second only after that
    assert "the flushing thread ended by a failure" in caplog.text
    assert (calls, paused) == ([1, 1], [])


# --- the route ---


def _first(actor: Actor, **params: str) -> httpx.Response:
    """One request alone: the harness follows no order."""
    response: httpx.Response = actor.browser.get(SUMMARY, params=params, extensions={"one_answer": True})
    return response


def _fetched(actor: Actor, order: str, **params: str) -> dict[str, Any]:
    until = time.monotonic() + WAIT
    while True:
        response = _first(actor, **params, order=order)
        assert response.status_code == 200, response.text
        found: dict[str, Any] = response.json()
        if "order" not in found:
            return found
        assert found["order"]["id"] == order
        assert time.monotonic() < until
        time.sleep(0.005)


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The threads the summary was read, computed and encoded on."""
    found: list[str] = []
    for name in ("read", "compute"):
        real = getattr(summary, name)

        def spy(*args: Any, _real: Any = real, **kwargs: Any) -> Any:
            found.append(threading.current_thread().name.split("_")[0])
            return _real(*args, **kwargs)

        monkeypatch.setattr(summary, name, spy)
    return found


def test_the_request_makes_no_figure_and_the_order_gives_them(keys: Keys, held: _Held, reads: list[str]) -> None:
    writer = keys.bill.meter.scene.writer
    placed = _first(writer).json()
    order = placed["order"]
    assert placed == {"at": placed["at"], "general": None, "fable": None, "order": {**order, "state": "waiting"}}
    # asked for again while it waits: the same order; nothing was read for either request
    assert _first(writer, order=order["id"]).json()["order"] == order
    assert _first(writer).json()["order"] == order
    assert reads == []
    held.free()
    answer = _fetched(writer, order["id"])
    assert answer["general"]["subscriptions"] == []
    assert reads == ["agent-hub-summary"] * 2
    # the kept answer is handed out again and nothing is made for it
    assert _first(writer, order=order["id"]).json() == answer
    assert len(reads) == 2


@pytest.mark.parametrize("fails", [False, True])
def test_the_request_that_leaves_an_order_names_it_also_when_its_answer_is_there_at_once(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    writer = keys.bill.meter.scene.writer
    place = orders.place

    def at_once(context: Any, user: UUID, asked: Any, work: Callable[[], bytes], **named: Any) -> orders.Order:
        def run() -> bytes:
            if fails:
                raise HubError("unavailable")
            return work()

        order = place(context, user, asked, run, **named)
        wait([order.answer], WAIT)
        return order

    monkeypatch.setattr(orders, "place", at_once)
    placed = _first(writer)
    assert placed.status_code == 200, placed.text
    order = placed.json()["order"]
    assert (placed.json()["general"], order["state"]) == (None, "working")
    if fails:
        # a failure holds no figure, so it leaves at once (PR-3672)
        assert _first(writer, order=order["id"]).status_code == 503
    else:
        # the figures leave once the read of the request that left the order is on the disk (ADR-063 section 3)
        assert _fetched(writer, order["id"])["general"]["subscriptions"] == []


def test_the_figures_are_never_older_than_the_request(keys: Keys, held: _Held) -> None:
    """A record stored after an earlier read and before the request is in its answer, also when that request shares the
    waiting order of the earlier one."""
    writer = keys.bill.meter.scene.writer
    earlier = _first(writer).json()["order"]["id"]
    record = new_id()
    _record(keys.bill.meter, writer, record)
    assert _first(writer).json()["order"]["id"] == earlier
    held.free()
    assert [item["key"] for item in _fetched(writer, earlier)["general"]["subscriptions"]] == [record]
    second = new_id()
    _record(keys.bill.meter, writer, second)
    later = _first(writer).json()["order"]["id"]
    assert later != earlier
    assert {item["key"] for item in _fetched(writer, later)["general"]["subscriptions"]} == {record, second}


def test_the_figures_are_those_of_the_time_the_work_begins(keys: Keys, held: _Held) -> None:
    """An order that waited ten minutes: its answer is of the time it was made, and a span without `until` ends then;
    one with `until` ends where it was asked to."""
    writer = keys.bill.meter.scene.writer
    asked = keys.hub.clock()
    span = {"since": format_time(asked - timedelta(hours=1)), "step": "300"}
    closed = {**span, "until": format_time(asked)}
    opened, ended = (_first(writer, **params).json()["order"]["id"] for params in (span, closed))
    keys.hub.clock.advance(600)
    now = keys.hub.clock()
    held.free()
    answers = _fetched(writer, opened, **span), _fetched(writer, ended, **closed)
    assert [answer["at"] for answer in answers] == [format_time(now)] * 2
    until = [parse_time(answer["general"]["history"]["until"]) for answer in answers]
    assert now <= until[0] < now + timedelta(seconds=300)
    assert asked <= until[1] < asked + timedelta(seconds=300)


def test_an_unknown_order_and_one_of_another_user_start_the_callers_own(keys: Keys) -> None:
    writer, stranger = keys.bill.meter.scene.writer, keys.bill.meter.scene.stranger
    _record(keys.bill.meter, writer, new_id())
    order = _first(writer).json()["order"]["id"]
    assert len(_fetched(writer, order)["general"]["subscriptions"]) == 1
    for name in (order, "A" * 22):
        own = _first(stranger, order=name).json()["order"]["id"]
        assert own != name
        assert _fetched(stranger, own)["general"]["subscriptions"] == []


def test_a_malformed_order_and_a_malformed_query_are_refused_at_once(keys: Keys) -> None:
    browser = keys.bill.meter.scene.writer.browser
    plain = {"contract": False, "one_answer": True}
    for params, pointer in (({"order": "a order"}, "/order"), ({"variant": "both"}, "/variant")):
        answer = browser.get(SUMMARY, params=params, extensions=plain)
        assert answer.status_code == 400
        assert answer.json()["detail"]["pointers"] == [pointer]


def test_a_failure_of_the_work_is_the_answer_of_the_request_that_fetches_it(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = keys.bill.meter.scene.writer

    def failed(*_args: Any, **_kwargs: Any) -> Any:
        raise HubError("unavailable")

    monkeypatch.setattr(summary, "read", failed)
    order = _first(writer).json()["order"]["id"]
    until = time.monotonic() + WAIT
    while (answer := _first(writer, order=order)).status_code == 200:
        assert time.monotonic() < until
        time.sleep(0.005)
    assert answer.json()["error"] == "unavailable"
    # handed out once: the next request that names the order leaves a new one (PR-3672)
    again = _first(writer, order=order)
    assert again.status_code == 200, again.text
    assert again.json()["order"]["id"] != order
    monkeypatch.undo()
    assert writer.browser.get(SUMMARY).json()["general"]["subscriptions"] == []


def test_the_cursor_of_an_older_client_is_ignored(keys: Keys) -> None:
    writer = keys.bill.meter.scene.writer
    answer = writer.browser.get(SUMMARY, params={"cursor": "A" * 22 + ".2"})
    assert answer.status_code == 200, answer.text
    assert "history_page" not in answer.json()
