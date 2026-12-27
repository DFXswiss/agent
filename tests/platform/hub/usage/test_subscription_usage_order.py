"""U-HUB-usage (SUB-USAGE-ORDER, ADR-103 section 9): `GET /v1/me/subscriptions/usage` with `order` reads no figure in
the request. `order=new` leaves an order and is answered at once, a request with its ID fetches the figures: those the
request without `order` answers, which stays as it was. The orders themselves (`agent_hub.subscriptions.orders`) are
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
def test_the_order_gives_the_figures_of_the_request_without_one(
    meter: Meter, used: list[str], held: _Held, monkeypatch: pytest.MonkeyPatch, period: str, narrow: str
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
    expected = _get(writer, params).json()
    assert expected["people"]
    monkeypatch.setattr(usage, "answer", answer)
    order = _placed(writer, params)
    # asked for again while it waits, by its ID or as a new one: the same order, and nothing is read
    assert (_placed(writer, params, order), _placed(writer, params)) == (order, order)
    assert threads == []
    held.free()
    assert _fetched(writer, params, order) == expected
    assert _fetched(writer, params, order) == expected
    assert threads == ["agent-hub-summary"]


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
