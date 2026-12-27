"""U-HUB-subscriptions (the orders of the summary; ADR-2721 point 10, ADR-1191 section 4, SUB-SUMMARY-ORDER;
`agent_hub.subscriptions.orders`): `GET /v1/me/subscriptions/summary` reads, computes and encodes nothing in the
request. It leaves an order and answers at once; a request that names the order gets the figures once they are made.
No figure is older than the request that left its order, requests of one user that wait together share one, an order
belongs to its user, and what is no longer kept is ordered anew."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from agent_hub.errors import HubError
from agent_hub.http import timing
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
    return orders.place(context, user, asked, work or (lambda: asked.encode()))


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
    monkeypatch.undo()
    assert writer.browser.get(SUMMARY).json()["general"]["subscriptions"] == []


def test_the_cursor_of_an_older_client_is_ignored(keys: Keys) -> None:
    writer = keys.bill.meter.scene.writer
    answer = writer.browser.get(SUMMARY, params={"cursor": "A" * 22 + ".2"})
    assert answer.status_code == 200, answer.text
    assert "history_page" not in answer.json()
