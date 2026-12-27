"""U-HUB-usage (SUB-USAGE-ORDER, ADR-103 section 9): `GET /v1/me/subscriptions/usage` with `order` reads no figure in
the request. `order=new` leaves an order and is answered at once, a request with its ID fetches the figures. A client
from before it asks for a chosen span without `order`: it is told to repeat its request and then gets the same figures.
The orders themselves (`agent_hub.subscriptions.orders`) are
tested in `tests/platform/hub/models/test_subscription_orders.py`."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import httpx
import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.subscriptions import usage
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.test_subscription_orders import SUMMARY, WAIT, _Held
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.usage.support import Meter
from tests.platform.hub.usage.test_subscription_usage_timing import ROUTE, _records, _use

NOTHING = {"subscriptions": None, "people": None, "people_total": None}


@pytest.fixture
def held() -> Iterator[_Held]:
    found = _Held()
    yield found
    found.free()


@pytest.fixture
def used(meter: Meter, migrated_db: HubDatabase) -> list[str]:
    """Two subscriptions of the writer, each used by the writer and the reader."""
    writer, reader = meter.scene.writer, meter.scene.reader
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection, connection.transaction():
        records = _records(meter, connection, writer, 2)
        _use(meter, connection, [(record, person.id, 1) for record in records for person in (writer, reader)], 3)
    return records


def _get(actor: Actor, params: dict[str, str], *, contract: bool = True) -> httpx.Response:
    extensions = {} if contract else {"contract": False}
    response: httpx.Response = actor.browser.get(ROUTE, params=params, extensions=extensions)
    return response


def _repeat(actor: Actor, params: dict[str, str]) -> dict[str, Any] | None:
    """One request without an order: the figures, None when the hub asks to repeat it."""
    response = actor.browser.get(ROUTE, params=params, extensions={"one_answer": True})
    if response.status_code == 200:
        found: dict[str, Any] = response.json()
        return found
    assert (response.status_code, response.json()["error"]) == (429, "rate_limited"), response.text
    assert response.headers["retry-after"] == "1"
    return None


def _placed(actor: Actor, params: dict[str, str], order: str = "new") -> str:
    """The order an answer without figures names."""
    body = _get(actor, {**params, "order": order}).json()
    assert body == {"period": params["period"], **NOTHING, "order": body["order"]}
    return str(body["order"]["id"])


def _fetched(actor: Actor, params: dict[str, str], order: str) -> dict[str, Any]:
    until = time.monotonic() + WAIT
    while True:
        response = _get(actor, {**params, "order": order})
        assert response.status_code == 200, response.text
        found: dict[str, Any] = response.json()
        if "order" not in found:
            return found
        assert found["order"]["id"] == order
        assert time.monotonic() < until
        time.sleep(0.005)


@pytest.mark.parametrize("narrow", ["", "subscription", "task", "session"])
@pytest.mark.parametrize("period", ["range", "week"])
def test_a_request_with_and_one_without_an_order_get_the_same_figures_and_a_span_is_never_read_inside_it(
    meter: Meter, used: list[str], held: _Held, monkeypatch: pytest.MonkeyPatch, *, period: str, narrow: str
) -> None:
    writer, real, threads = meter.scene.writer, usage.answer, []

    def answer(*args: Any, **kwargs: Any) -> dict[str, Any]:
        threads.append(threading.current_thread().name.split("_")[0])
        return real(*args, **kwargs)

    [(session, task)] = meter.rows(
        "SELECT u.session_id::text, s.task_id::text FROM hub.subscription_usage u"
        " JOIN hub.session s ON s.id = u.session_id ORDER BY 1 LIMIT 1"
    )
    params = {"period": period}
    if period == "range":
        params["since"] = format_time(meter.hub.clock() - timedelta(days=60))
    if narrow:
        params[narrow] = {"subscription": used[0], "task": task, "session": session}[narrow]
    monkeypatch.setattr(usage, "answer", answer)
    order = _placed(writer, params)
    # asked for again while it waits, by its ID or as a new one: the same order, and nothing is read
    assert (_placed(writer, params, order), _placed(writer, params)) == (order, order)
    assert threads == []
    if period == "range":
        assert [_repeat(writer, params) for _ in range(3)] == [None] * 3
    assert threads == []
    held.free()
    ordered = _fetched(writer, params, order)
    assert ordered["people"]
    assert _fetched(writer, params, order) == ordered
    assert _get(writer, params).json() == ordered
    # the span by one order each, the running window inside the request
    made = "agent-hub-summary"
    assert (threads[0], len(threads)) == (made, 2)
    assert (threads[1] == made) == (period == "range")


def test_the_answer_of_a_request_without_an_order_is_given_once(meter: Meter, used: list[str]) -> None:
    """The next request for the same span asks for its own time, and nobody gets the answer of somebody else."""
    writer, stranger = meter.scene.writer, meter.scene.stranger
    params = {"period": "range", "since": format_time(meter.hub.clock() - timedelta(days=60))}
    first = _get(writer, params).json()
    meter.hub.clock.advance(600)
    second = _get(writer, params).json()
    assert second["until"] == format_time(meter.hub.clock()) != first["until"]
    assert _repeat(writer, params) is None
    assert _get(stranger, params).json()["subscriptions"] == []
    assert len(_get(writer, params).json()["subscriptions"]) == 2


def test_a_span_without_an_end_ends_when_its_work_begins(meter: Meter, used: list[str], held: _Held) -> None:
    writer, asked = meter.scene.writer, meter.hub.clock()
    opened = {"period": "range", "since": format_time(asked - timedelta(days=60))}
    closed = {**opened, "until": format_time(asked)}
    first, second = _placed(writer, opened), _placed(writer, closed)
    meter.hub.clock.advance(600)
    now = meter.hub.clock()
    held.free()
    ends = [_fetched(writer, params, order)["until"] for params, order in ((opened, first), (closed, second))]
    assert ends == [format_time(now), format_time(asked)]


@pytest.mark.parametrize("named", [True, False])
def test_a_span_of_almost_the_longest_length_is_fetched_although_the_clock_goes_on(
    meter: Meter, used: list[str], held: _Held, *, named: bool
) -> None:
    """Half a second below 92 days when its order is left: asked for again seconds later it is no longer refused for its
    length, and its figures end 92 days after its start. A new request for it is refused."""
    writer, since = meter.scene.writer, meter.hub.clock() - timedelta(days=92) + timedelta(milliseconds=500)
    params = {"period": "range", "since": format_time(since)}
    order = _placed(writer, params) if named else None
    if order is None:
        assert _repeat(writer, params) is None
    meter.hub.clock.advance(5)
    if order is not None:
        assert _placed(writer, params, order) == order
    else:
        assert _repeat(writer, params) is None
    held.free()
    found = _fetched(writer, params, order) if order is not None else _get(writer, params).json()
    assert (found["since"], found["until"]) == (format_time(since), format_time(since + timedelta(days=92)))
    assert len(found["subscriptions"]) == 2
    refused = _get(writer, {**params, "order": "new"} if named else params)
    assert (refused.status_code, refused.json()["detail"]) == (400, {"pointers": ["/since"]})


def test_an_order_answers_only_the_parameters_it_was_left_for(meter: Meter, used: list[str]) -> None:
    writer = meter.scene.writer
    params = {"period": "range", "since": format_time(meter.hub.clock() - timedelta(days=60))}
    order = _placed(writer, params)
    assert len(_fetched(writer, params, order)["subscriptions"]) == 2
    one = {**params, "subscription": used[0]}
    own = _placed(writer, one, order)
    assert own != order
    assert [entry["subscription_id"] for entry in _fetched(writer, one, own)["subscriptions"]] == [used[0]]
    refused = _get(writer, {"period": "month", "order": order}, contract=False)
    assert (refused.status_code, refused.json()["detail"]) == (400, {"pointers": ["/period"]})


def test_an_order_of_somebody_else_or_of_another_read_is_unknown(meter: Meter, used: list[str]) -> None:
    writer, stranger = meter.scene.writer, meter.scene.stranger
    params = {"period": "range", "since": format_time(meter.hub.clock() - timedelta(days=60))}
    order = _placed(writer, params)
    assert len(_fetched(writer, params, order)["subscriptions"]) == 2
    own = _placed(stranger, params, order)
    assert own != order
    assert _fetched(stranger, params, own)["subscriptions"] == []
    # the orders of the summary and of the use are apart, in both directions
    alone = {"extensions": {"one_answer": True}}
    summary = writer.browser.get(SUMMARY, **alone).json()["order"]["id"]
    assert _placed(writer, params, summary) != summary
    assert writer.browser.get(SUMMARY, params={"order": order}, **alone).json()["order"]["id"] != order


def test_a_malformed_request_leaves_no_order(meter: Meter, held: _Held) -> None:
    writer = meter.scene.writer
    since = format_time(meter.hub.clock() - timedelta(days=60))
    refused = [
        ({"period": "range", "since": since, "order": name}, "/order") for name in ("", "x", "NEW", "A" * 21, "A" * 23)
    ]
    refused.append(({"period": "month", "order": "new"}, "/period"))
    refused.append(({"period": "range", "since": since, "task": "x", "order": "new"}, "/task"))
    refused.append(({"period": "range", "since": "2020-01-01T00:00:00.000Z", "order": "new"}, "/since"))
    for params, pointer in refused:
        response = _get(writer, params, contract=False)
        assert (response.status_code, response.json()["detail"]) == (400, {"pointers": [pointer]}), params
