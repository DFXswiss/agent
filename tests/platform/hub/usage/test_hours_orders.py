"""U-HUB-usage (SUB-HOURS-ORDER, ADR-2880 point 9, ADR-1191 section 4): `GET /v1/me/subscriptions/usage/hours` and `GET
/v1/orgs/{org}/usage/hours` read and encode no figure in the request. It leaves an order
(`agent_hub.subscriptions.orders`, the helper of the summary) and answers at once without figures; a request that names
the order gets them once they are made. The right is checked in both; an order is no way to the figures of another user,
organization or route; every reader ends with figures, also one whose order was dropped."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.subscriptions import hours, orders, tokens
from tests.platform.hub.models.test_subscription_orders import WAIT, _Held
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.usage.support import Meter
from tests.platform.hub.usage.test_workspace_hours import _row

ME = "/v1/me/subscriptions/usage/hours"
SUMMARY = "/v1/me/subscriptions/summary"


@pytest.fixture
def held() -> Iterator[_Held]:
    found = _Held()
    yield found
    found.free()


def _org(meter: Meter) -> str:
    return f"/v1/orgs/{meter.desk.org}/usage/hours"


def _since(meter: Meter, back: int = 3) -> dict[str, str]:
    return {"since": format_time(meter.hub.clock() - timedelta(hours=back))}


def _first(actor: Actor, path: str, **params: str) -> httpx.Response:
    """One request alone: the harness follows no order."""
    response: httpx.Response = actor.browser.get(path, params=params, extensions={"one_answer": True})
    return response


def _fetched(actor: Actor, path: str, order: str, **params: str) -> httpx.Response:
    """The answer of the order once it is made (or the refusal), asked for by its name alone."""
    until = time.monotonic() + WAIT
    while True:
        response = _first(actor, path, **params, order=order)
        if response.status_code != 200 or "order" not in response.json():
            return response
        assert response.json()["order"]["id"] == order
        assert time.monotonic() < until
        time.sleep(0.005)


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The threads the hours were read on."""
    found: list[str] = []
    for module in (hours, tokens):

        def spy(*args: Any, _real: Any = module.answer, **kwargs: Any) -> Any:
            found.append(threading.current_thread().name.split("_")[0])
            return _real(*args, **kwargs)

        monkeypatch.setattr(module, "answer", spy)
    return found


def test_the_request_reads_no_figure_and_the_order_gives_them(meter: Meter, held: _Held, reads: list[str]) -> None:
    writer, asked = meter.scene.writer, _since(meter)
    _row(meter, slot=meter.hub.clock() - timedelta(hours=1), person=writer, access="pool", tokens=50)
    meter.sum_hours()
    placed = {path: _first(writer, path, **asked).json() for path in (_org(meter), ME)}
    span = {"since": placed[ME]["since"], "until": format_time(meter.hub.clock()), "minute": 0}
    for path, fields in ((_org(meter), tokens.FIGURES), (ME, ("hours", "lines"))):
        order = placed[path]["order"]
        assert placed[path] == {**span, **dict.fromkeys(fields), "order": {"id": order["id"], "state": "waiting"}}
        # asked for again while it waits: the same order
        assert _first(writer, path, **asked, order=order["id"]).json() == placed[path]
        assert _first(writer, path, **asked).json() == placed[path]
    assert reads == []
    held.free()
    found = {path: _fetched(writer, path, placed[path]["order"]["id"], **asked).json() for path in placed}
    assert (found[_org(meter)]["total"], found[_org(meter)]["prepared"]) == (50, True)
    assert [hour["tokens"] for hour in found[ME]["hours"]] == [0, 0, 0, 0]
    assert reads == ["agent-hub-summary"] * 2
    # a kept answer is handed out again and nothing is read for it
    assert _first(writer, ME, **asked, order=placed[ME]["order"]["id"]).json() == found[ME]
    assert len(reads) == 2


def test_the_right_is_checked_when_the_answer_is_fetched_too(meter: Meter) -> None:
    """A member who left the organization after ordering gets nothing, whether the answer is there or not."""
    reader, asked = meter.scene.reader, _since(meter)
    order = _first(reader, _org(meter), **asked).json()["order"]["id"]
    assert _fetched(reader, _org(meter), order, **asked).status_code == 200
    meter.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND principal_id = %s",
        meter.desk.org,
        reader.id,
    )
    for further in ({}, {"order": order}):
        refused = _first(reader, _org(meter), **asked, **further)
        assert (refused.status_code, refused.json()) == (404, {"error": "not_found"})
    # nor through a route that asks for no membership
    own = _first(reader, ME, **asked, order=order).json()
    assert own["order"]["id"] != order


def test_an_order_names_no_figures_of_another_user_organization_or_route(meter: Meter) -> None:
    writer, admin, asked = meter.scene.writer, meter.scene.admin, _since(meter)
    paths = {_org(meter): asked, ME: asked, SUMMARY: {}}
    made = {path: _first(writer, path, **params).json()["order"]["id"] for path, params in paths.items()}
    for path, order in made.items():
        assert "order" not in _fetched(writer, path, order, **paths[path]).json()
    for path, params in paths.items():
        for other, order in made.items():
            answers = [_first(admin, path, **params, order=order)]
            if other != path:
                answers.append(_first(writer, path, **params, order=order))
            for answer in answers:
                assert answer.status_code == 200, answer.text
                assert answer.json()["order"]["id"] != order, (path, other)
    # the order of the workspace's figures is one of this organization only
    for org, known in ((UUID(meter.desk.org), True), (uuid4(), False)):
        scope = orders.Scope("org.usage.hours", org)
        found = orders.find(meter.hub.app.state.hub, UUID(writer.id), made[_org(meter)], scope=scope)
        assert (found is not None) is known


def test_the_figures_are_those_of_the_time_the_work_begins(meter: Meter, held: _Held) -> None:
    """Use recorded after the request is in its answer, whose span without `until` ends when the work begins; one with
    `until` ends where it was asked to."""
    writer, asked, now = meter.scene.writer, _since(meter), meter.hub.clock()
    closed = {**asked, "until": format_time(now)}
    opened, ended = (_first(writer, _org(meter), **params).json()["order"]["id"] for params in (asked, closed))
    meter.hub.clock.advance(600)
    _row(meter, slot=now.replace(minute=5, second=0, microsecond=0), person=writer, access="pool", tokens=70)
    held.free()
    found = _fetched(writer, _org(meter), opened, **asked).json()
    assert (found["until"], found["total"]) == (format_time(meter.hub.clock()), 70)
    found = _fetched(writer, _org(meter), ended, **closed).json()
    assert (found["until"], found["total"]) == (format_time(now), 0)


def test_more_readers_of_one_user_than_orders_wait_all_get_figures(meter: Meter, held: _Held) -> None:
    """Beyond `orders.WAITING` the oldest order goes; its reader is given a new one and goes on with that one."""
    writer, count = meter.scene.writer, orders.WAITING + 4
    first = [_first(writer, _org(meter), **_since(meter, back)).json() for back in range(1, count + 1)]
    assert len({answer["order"]["id"] for answer in first}) == count
    held.free()

    def read(back: int) -> dict[str, Any]:
        # the clients' way: with the order of the answer before, which is another one once the hub dropped the first
        order = first[back - 1]["order"]["id"]
        response = writer.browser.get(_org(meter), params={**_since(meter, back), "order": order})
        assert response.status_code == 200, response.text
        found: dict[str, Any] = response.json()
        return found

    with ThreadPoolExecutor(count) as pool:
        answers = list(pool.map(read, range(1, count + 1)))
    assert [len(answer["hours"]) for answer in answers] == [back + 1 for back in range(1, count + 1)]


def test_malformed_values_are_refused_at_once(meter: Meter, held: _Held) -> None:
    del held
    plain = {"contract": False, "one_answer": True}
    for path in (_org(meter), ME):
        for further, pointer in (
            ({"order": "a order"}, "/order"),
            ({"minute": "7"}, "/minute"),
            ({"since": ""}, "/since"),
        ):
            params = {**_since(meter), **further}
            answer = meter.scene.writer.browser.get(path, params=params, extensions=plain)
            assert (answer.status_code, answer.json()["detail"]) == (400, {"pointers": [pointer]}), (path, further)


@pytest.mark.parametrize("module", [hours, tokens])
def test_a_failure_of_the_work_is_the_answer_of_the_request_that_fetches_it(
    meter: Meter, monkeypatch: pytest.MonkeyPatch, module: Any
) -> None:
    writer, path, asked = meter.scene.writer, ME if module is hours else _org(meter), _since(meter)

    def failed(*_args: Any, **_kwargs: Any) -> Any:
        raise HubError("unavailable")

    monkeypatch.setattr(module, "answer", failed)
    order = _first(writer, path, **asked).json()["order"]["id"]
    assert _fetched(writer, path, order, **asked).json()["error"] == "unavailable"
    monkeypatch.undo()
    assert writer.browser.get(path, params=asked).json()["prepared"] is True


def test_an_order_the_hub_does_not_keep_ends_in_figures(meter: Meter) -> None:
    writer, asked, unknown = meter.scene.writer, _since(meter), "A" * 22
    for path in (_org(meter), ME):
        order = _first(writer, path, **asked, order=unknown).json()["order"]["id"]
        assert order != unknown
        assert _fetched(writer, path, order, **asked).json()["prepared"] is True
