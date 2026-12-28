"""U-HUB-usage (SUB-HOURS-ORDER, ADR-2880 point 9, ADR-1191 section 4): `GET /v1/me/subscriptions/usage/hours` and `GET
/v1/orgs/{org}/usage/hours` read and encode no figure in the request. It leaves an order
(`agent_hub.subscriptions.orders`, the helper of the summary) and answers at once without figures; a request that names
the order gets them once they are made. The right is checked in both; an order is no way to the figures of another user,
organization or route; every reader ends with figures, also one whose order was dropped. An answer is handed out only
while the caller may still see all it shows, and a fetch goes by the span its order was checked with."""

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

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.http import readlog, timing
from agent_hub.subscriptions import hours, orders, tokens
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.feed_reads import feed_reads
from tests.platform.hub.models.test_subscription_orders import WAIT, _Held
from tests.platform.hub.orgs.support import Actor, insert_platform_entries
from tests.platform.hub.usage.support import Meter
from tests.platform.hub.usage.test_subscription_hours import _use as _used
from tests.platform.hub.usage.test_subscription_shared import _platform
from tests.platform.hub.usage.test_subscription_usage import _record, _use
from tests.platform.hub.usage.test_workspace_hours import _row

ME = "/v1/me/subscriptions/usage/hours"
SUMMARY = "/v1/me/subscriptions/summary"
USAGE = "/v1/me/subscriptions/usage"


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


def test_a_fetch_repeats_the_read_that_left_its_order(meter: Meter) -> None:
    """ADR-063 section 3: whatever its order is called, a fetch is counted with the read that left the order and stores
    no audit row in the request; another span is another read."""
    writer, hours_read = meter.scene.writer, "read.me.subscriptions.usage.hours"
    for path, action, asked in (
        (ME, hours_read, _since(meter)),
        (_org(meter), "read.org.usage.hours", _since(meter)),
        (SUMMARY, "read.me.subscriptions.summary", {}),
    ):
        named = [_first(writer, path, **asked).json()["order"]["id"]]
        assert _fetched(writer, path, named[0], **asked).status_code == 200
        named.append(_first(writer, path, **asked).json()["order"]["id"])
        assert _fetched(writer, path, named[1], **asked).status_code == 200
        assert named[0] != named[1]
        firsts, repeats = feed_reads(meter.hub, writer.id, action)
        assert (firsts, len(repeats)) == (1, 1)
        assert repeats[0] >= 3
    _first(writer, ME, **_since(meter, 5))
    assert feed_reads(meter.hub, writer.id, hours_read)[0] == 2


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


LEFT = "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND principal_id = %s"


def _withdraw(meter: Meter, change: str, record: str) -> None:
    """What `change` names, as the hub keeps it afterwards."""
    org, writer, reader = meter.desk.org, meter.scene.writer.id, meter.scene.reader.id
    # a release that names neither the pool nor an organization is no row (`store.set_use`)
    released = "DELETE FROM hub.subscription_use WHERE credential_id = %s"
    statement, *values = {
        "membership": (LEFT, org, writer),
        "owner": (LEFT, org, reader),
        "sharing": (released, record),
        "pool": (released, record),
        "record": ("UPDATE hub.credential SET owner_id = %s WHERE id = %s", reader, record),
    }[change]
    meter.execute(str(statement), *values)


def _sums(answer: dict[str, Any]) -> dict[str, int]:
    return {line["category"]: sum(line["tokens"]) for line in answer["lines"]}


@pytest.mark.parametrize("made", [True, False], ids=["made", "waiting"])
@pytest.mark.parametrize("change", ["membership", "owner", "sharing", "pool", "grant", "record"])
def test_figures_the_caller_may_no_longer_see_are_not_handed_out(
    meter: Meter, held: _Held, change: str, made: bool
) -> None:
    """Between the order and its fetch the caller leaves the organization, the owner of a shared subscription does, its
    release ends, the operator's pool is no longer released or granted, or the caller's own subscription goes to
    somebody else: the answer made before is not handed out but ordered anew, without the use of the others. The
    workspace's figures count every session whatever it ran on, so only the membership decides there."""
    writer, reader, admin, org = meter.scene.writer, meter.scene.reader, meter.scene.admin, meter.desk.org
    slot, asked = meter.hub.clock() - timedelta(hours=1), _since(meter)
    pooled = change in ("pool", "grant")
    owner = writer if change == "record" else admin if pooled else reader
    record = _record(meter, owner, primary=False)
    if change != "record":
        _use(meter, record, owner, pool=pooled, orgs=None if pooled else [org])
    log = _platform(meter, operator=admin)
    for person, tokens_ in ((reader, 100), (writer, 7)):
        _used(meter, record, owner=owner, person=person, slot=slot, tokens=tokens_)
    _row(meter, slot=slot, person=reader, access="shared", tokens=100)
    meter.sum_hours()
    if made:
        held.free()
    mine, whole = (_first(writer, path, **asked).json()["order"]["id"] for path in (ME, _org(meter)))
    if made:
        assert _sums(_fetched(writer, ME, mine, **asked).json()) == {"workspace": 107}
        assert _fetched(writer, _org(meter), whole, **asked).json()["total"] == 100
    if change == "grant":
        log.add("org_operator_subscriptions", org=org, granted=False)
        insert_platform_entries(meter.hub.pool, log.entries[-1:], meter.hub.clock(), first=len(log.entries) - 1)
    else:
        _withdraw(meter, change, record)
    held.free()
    if made:
        again = _first(writer, ME, **asked, order=mine).json()
        assert (again["hours"], again["lines"]) == (None, None)
        assert again["order"]["id"] != mine
        mine = again["order"]["id"]
    assert _sums(_fetched(writer, ME, mine, **asked).json()) == {"other": 7}
    fetched = _fetched(writer, _org(meter), whole, **asked)
    if change == "membership":
        assert (fetched.status_code, fetched.json()) == (404, {"error": "not_found"})
    else:
        assert fetched.json()["total"] == 100


def test_an_answer_stays_while_everything_it_shows_may_be_seen(meter: Meter, reads: list[str]) -> None:
    """One more shared subscription, or a release for a further organization, takes nothing from the answer: it is
    handed out as it was made, and nothing is read for it again."""
    writer, reader, asked = meter.scene.writer, meter.scene.reader, _since(meter)
    record = _record(meter, reader, primary=False)
    _use(meter, record, reader, orgs=[meter.desk.org])
    _record(meter, writer, primary=True)
    order = _first(writer, ME, **asked).json()["order"]["id"]
    found = _fetched(writer, ME, order, **asked).json()
    _use(meter, _record(meter, reader, primary=False), reader, orgs=[meter.desk.org])
    meter.execute(
        "UPDATE hub.subscription_use SET orgs = orgs || to_jsonb(%s::text) WHERE credential_id = %s",
        str(uuid4()),
        record,
    )
    assert _first(writer, ME, **asked, order=order).json() == found
    assert len(reads) == 1


def test_the_longest_span_stays_valid_while_its_answer_is_made(meter: Meter, held: _Held) -> None:
    """A span without an end of exactly 92 days is one the hub takes; a moment later the same start is too long ago.
    A fetch goes by the span as it was checked at the order; a request that leaves a new order is checked."""
    writer, asked = meter.scene.writer, {"since": format_time(meter.hub.clock() - timedelta(days=92))}
    placed = {path: _first(writer, path, **asked).json() for path in (_org(meter), ME)}
    meter.hub.clock.advance(7)
    for path, answer in placed.items():
        assert _first(writer, path, **asked, order=answer["order"]["id"]).json() == answer
    held.free()
    for path, answer in placed.items():
        order = answer["order"]["id"]
        found = _fetched(writer, path, order, **asked)
        assert found.status_code == 200, found.text
        assert (found.json()["since"], found.json()["until"]) == (answer["since"], format_time(meter.hub.clock()))
        for further in ({}, {"order": "A" * 22}):
            refused = _first(writer, path, **asked, **further)
            assert (refused.status_code, refused.json()["detail"]) == (400, {"pointers": ["/since"]})


def test_the_longest_span_stays_valid_when_its_answer_is_ordered_anew(meter: Meter) -> None:
    """The answer over 92 days shows a use whose release ended: the order that replaces it keeps the span the hub
    checked, although the same start is too long ago for a request that asks for it now."""
    writer, reader = meter.scene.writer, meter.scene.reader
    asked = {"since": format_time(meter.hub.clock() - timedelta(days=92))}
    record = _record(meter, reader, primary=False)
    _use(meter, record, reader, orgs=[meter.desk.org])
    _used(meter, record, owner=reader, person=reader, slot=meter.hub.clock() - timedelta(hours=1), tokens=100)
    meter.sum_hours()
    placed = _first(writer, ME, **asked).json()
    order = placed["order"]["id"]
    assert _sums(_fetched(writer, ME, order, **asked).json()) == {"workspace": 100}
    meter.hub.clock.advance(7)
    _withdraw(meter, "sharing", record)
    again = _first(writer, ME, **asked, order=order)
    assert again.status_code == 200, again.text
    assert (again.json()["since"], again.json()["lines"]) == (placed["since"], None)
    assert again.json()["order"]["id"] != order
    found = _fetched(writer, ME, again.json()["order"]["id"], **asked)
    assert found.status_code == 200, found.text
    assert _sums(found.json()) == {}
    assert _first(writer, ME, **asked).status_code == 400


def test_an_order_is_one_for_its_span_alone(meter: Meter) -> None:
    """Named with other parameters it is unknown: they are checked, and the request leaves an order of its own."""
    writer, asked = meter.scene.writer, _since(meter)
    for path in (_org(meter), ME):
        order = _first(writer, path, **asked).json()["order"]["id"]
        assert "order" not in _fetched(writer, path, order, **asked).json()
        other = _first(writer, path, **{**asked, "minute": "30"}, order=order).json()
        assert (other["minute"], other["hours"]) == (30, None)
        assert other["order"]["id"] != order
        plain = {"contract": False, "one_answer": True}
        for further, pointer in (({"minute": "7"}, "/minute"), ({"since": ""}, "/since")):
            params = {**asked, **further, "order": order}
            answer = writer.browser.get(path, params=params, extensions=plain)
            assert (answer.status_code, answer.json()["detail"]) == (400, {"pointers": [pointer]})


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
            ({"partial": "false"}, "/partial"),
            ({"partial": ""}, "/partial"),
            ({"partial": "TRUE"}, "/partial"),
        ):
            params = {**_since(meter), **further}
            answer = meter.scene.writer.browser.get(path, params=params, extensions=plain)
            assert (answer.status_code, answer.json()["detail"]) == (400, {"pointers": [pointer]}), (path, further)
        # also when the request fetches an order
        order = _first(meter.scene.writer, path, **_since(meter)).json()["order"]["id"]
        params = {**_since(meter), "order": order, "partial": "false"}
        answer = meter.scene.writer.browser.get(path, params=params, extensions=plain)
        assert (answer.status_code, answer.json()["detail"]) == (400, {"pointers": ["/partial"]})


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
    # handed out once: the next request that names the order leaves a new one (PR-3672)
    again = _first(writer, path, **asked, order=order).json()
    assert again["order"]["id"] != order
    monkeypatch.undo()
    assert writer.browser.get(path, params=asked).json()["prepared"] is True


@pytest.mark.parametrize("module", [hours, tokens])
def test_a_failed_answer_of_a_page_that_names_no_order_is_handed_out_once(
    meter: Meter, monkeypatch: pytest.MonkeyPatch, module: Any
) -> None:
    """PR-3672: the repetition that takes a failed answer gets the failure and leaves no order; the next read of the
    page leaves a new one and gets its bars with its repetition, at once and not only once the failure is no longer
    kept."""
    writer, path = meter.scene.writer, ME if module is hours else _org(meter)
    asked = {**_since(meter), "until": format_time(meter.hub.clock()), "minute": "0", "partial": "true"}

    def failed(*_args: Any, **_kwargs: Any) -> Any:
        raise HubError("unavailable")

    monkeypatch.setattr(module, "answer", failed)
    taken = _repeated(writer, path, **asked)
    assert (taken.status_code, taken.json()) == (503, {"error": "unavailable"})
    monkeypatch.undo()
    meter.hub.clock.advance(60)
    later = {**asked, "until": format_time(meter.hub.clock())}
    assert _first(writer, path, **later).status_code == 429
    assert _figures(_repeated(writer, path, **later), ("hours",))["until"] == later["until"]


def _repeated(actor: Actor, path: str, **params: str) -> httpx.Response:
    """The request of a page that names no order, repeated unchanged while the hub tells it to (`429`)."""
    until = time.monotonic() + WAIT
    while True:
        response = _first(actor, path, **params)
        if response.status_code != 429:
            return response
        assert response.headers["retry-after"] == "1"
        assert time.monotonic() < until
        time.sleep(0.005)


def _figures(response: httpx.Response, fields: tuple[str, ...]) -> dict[str, Any]:
    """An answer that holds every figure and names no order."""
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    assert "order" not in found
    assert all(found[name] is not None for name in fields), found
    return found


def test_a_page_that_names_no_order_gets_its_figures(meter: Meter, monkeypatch: pytest.MonkeyPatch) -> None:
    """PR-3672: a page from before SUB-HOURS-ORDER asks with `partial` and without `order`, and reads null figures as a
    malformed answer, which it shows as `unavailable` (the likeliest cause, inferred and not proven, of the error the
    owner saw on 2026-12-28). It is never answered with null figures: it is told to repeat
    its read until they are made, and its next read a minute later, with a new end, takes them at once. A span whose end
    lies further away is another read, and so is a read after the answer is no longer kept."""
    writer = meter.scene.writer
    _row(meter, slot=meter.hub.clock() - timedelta(hours=1), person=writer, access="pool", tokens=50)
    meter.sum_hours()
    for path, fields in ((_org(meter), ("total", "hours")), (ME, ("hours", "lines"))):
        start = meter.hub.clock()
        hour = (start - timedelta(hours=3)).replace(minute=0, second=0, microsecond=0)
        asked = {**_since(meter), "until": format_time(start), "minute": "0", "partial": "true"}
        told = _first(writer, path, **asked)
        assert (told.status_code, told.json(), told.headers["retry-after"]) == (429, {"error": "rate_limited"}, "1")
        found = _figures(_repeated(writer, path, **asked), fields)
        assert (found["since"], found["until"]) == (format_time(hour), asked["until"])
        if path == ME:
            assert [hour["tokens"] for hour in found["hours"]] == [0, 0, 0, 0]
        else:
            assert found["total"] == 50
        # the next read of the page, a minute later
        meter.hub.clock.advance(60)
        later = _first(writer, path, **{**asked, "until": format_time(meter.hub.clock())})
        assert _figures(later, fields)["until"] == asked["until"]
        # and the one after it, which takes the answer of the read before or the one before that
        meter.hub.clock.advance(60)
        third = _first(writer, path, **{**asked, "until": format_time(meter.hub.clock())})
        assert _figures(third, fields)["until"] in (asked["until"], format_time(start + timedelta(seconds=60)))
        # an end ten minutes before the first one is another span
        other = _first(writer, path, **{**asked, "until": format_time(start - timedelta(minutes=10))})
        assert other.status_code == 429
        # without an order and without `partial` the request is the first one of a current client, as before
        current = _first(writer, path, **{name: value for name, value in asked.items() if name != "partial"}).json()
        assert current["hours"] is None
        assert current["order"]["state"] in ("waiting", "working")
    # once no answer is kept any more, the page is told to repeat again
    kept = orders.monotonic
    monkeypatch.setattr(orders, "monotonic", lambda: kept() + orders.PAGE_KEPT_SECONDS + 1)
    asked = {**_since(meter), "until": format_time(meter.hub.clock()), "minute": "0", "partial": "true"}
    assert _first(writer, ME, **asked).status_code == 429


def test_a_page_that_names_no_order_is_checked_as_a_fetch(meter: Meter) -> None:
    """The membership is checked before such a page takes an answer, as at a fetch."""
    reader = meter.scene.reader
    asked = {**_since(meter), "until": format_time(meter.hub.clock()), "minute": "0", "partial": "true"}
    assert _repeated(reader, _org(meter), **asked).status_code == 200
    meter.execute(LEFT, meter.desk.org, reader.id)
    refused = _first(reader, _org(meter), **asked)
    assert (refused.status_code, refused.json()) == (404, {"error": "not_found"})


@pytest.fixture
def flusher() -> Iterator[threading.Event]:
    """The flushing thread of the orders held until the event is set (`orders._flusher`, one thread): what it is given
    waits behind it."""
    gate = threading.Event()
    held = orders._flusher.submit(gate.wait, WAIT)
    yield gate
    gate.set()
    held.result(WAIT)


SCOPES = {
    ME: (orders.Scope("me.subscriptions.usage.hours"), "read.me.subscriptions.usage.hours"),
    "org": (None, "read.org.usage.hours"),
    SUMMARY: (orders.SUMMARY, "read.me.subscriptions.summary"),
    USAGE: (orders.USAGE, "read.me.subscriptions.usage"),
}
"""The ordered reads: their scope (the workspace's names its organization) and the action of their audit row."""


def _path_scope(meter: Meter, path: str) -> tuple[str, orders.Scope, dict[str, str]]:
    """The route, the scope of its orders and the parameters of every request of `path` but the order (`SCOPES`)."""
    if path == "org":
        return _org(meter), orders.Scope("org.usage.hours", UUID(meter.desk.org)), _since(meter)
    scope, _action = SCOPES[path]
    assert scope is not None
    if path == USAGE:
        return path, scope, {"period": "range", **_since(meter, 24 * 60)}
    return path, scope, {} if path == SUMMARY else _since(meter)


def _start(path: str, asked: dict[str, str]) -> dict[str, str]:
    """The parameters of the first request of an order: `GET /v1/me/subscriptions/usage` orders a span with `new`."""
    return {**asked, "order": "new"} if path == USAGE else asked


def test_no_figure_leaves_before_the_reads_of_its_order_are_on_the_disk(
    meter: Meter, monkeypatch: pytest.MonkeyPatch, flusher: threading.Event
) -> None:
    """ADR-063 section 3, amendment of 2026-12-28: the first request of an order commits its audit row without waiting
    for the disk, and the made answer is handed out only once the flushing thread found that row and committed with a
    commit that waits for the disk. While it has not, the answer is that of an order being made, also for the summary
    and for a page or an agent tool that names no order (PR-3672, Review 1 run 3: the agent tool's made answer stays
    kept until it may leave), and the fetch runs no statement for it."""
    writer, hub = meter.scene.writer, meter.hub.app.state.hub
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    placed = {}
    for name in SCOPES:
        path, scope, asked = _path_scope(meter, name)
        order = _first(writer, path, **_start(path, asked)).json()["order"]["id"]
        made = orders.find(hub, UUID(writer.id), order, scope=scope)
        assert made is not None
        made.answer.result(WAIT)
        again = _first(writer, path, **asked, order=order).json()
        assert again["order"] == {"id": order, "state": "working"}, path
        placed[path] = (asked, order)
    shapes = {entry.shape.digest for entry in found.snapshot().statements}
    assert timing.shape_of(readlog.NO_WAIT).digest in shapes
    assert timing.shape_of(readlog.PRESENT).digest not in shapes
    told = {**_since(meter), "until": format_time(meter.hub.clock()), "minute": "0", "partial": "true"}
    assert _first(writer, ME, **told).status_code == 429
    tool = {"period": "range", **_since(meter, 48)}
    assert _first(writer, USAGE, **tool).status_code == 429
    [left] = [
        order
        for order in orders._ORDERS.values()
        if order.context is hub and isinstance(order.asked, tuple) and order.asked[0] == orders.UNNAMED
    ]
    left.answer.result(WAIT)
    assert _first(writer, USAGE, **tool).status_code == 429
    assert orders.find(hub, UUID(writer.id), left.id, scope=orders.USAGE) is left
    flusher.set()
    for path, (asked, order) in placed.items():
        answer = _fetched(writer, path, order, **asked)
        assert answer.status_code == 200, path
        assert "order" not in answer.json(), path
    assert _repeated(writer, ME, **told).status_code == 200
    assert _figures(_repeated(writer, USAGE, **tool), ("subscriptions", "people"))["period"] == "range"


def test_the_read_rows_are_confirmed_on_the_disk_outside_the_requests(meter: Meter) -> None:
    """The flushing thread finds the row of the read that left an order and commits that with a commit that waits for
    the disk, without a fetch, so the figures leave as soon as the disk takes them; no request runs its statements."""
    writer, hub = meter.scene.writer, meter.hub.app.state.hub
    found = timing.Timings()
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(timing, "TIMINGS", found)
        order = _first(writer, ME, **_since(meter)).json()["order"]["id"]
        made = orders.find(hub, UUID(writer.id), order, scope=orders.Scope("me.subscriptions.usage.hours"))
        assert made is not None
        until = time.monotonic() + WAIT
        while not (made.rows and set(made.rows) <= made.confirmed):
            assert time.monotonic() < until, "the read row was not confirmed"
            time.sleep(0.005)
    for statement in (readlog.PRESENT, orders.SYNCHRONOUS):
        digest = timing.shape_of(statement).digest
        owners = {entry.owner for entry in found.snapshot().statements if entry.shape.digest == digest}
        assert owners == {"thread subscription_orders.flush"}, statement


def _crash(meter: Meter, database: HubDatabase, action: str) -> None:
    """A double of a crash of the database between the commit of a read's row, which did not wait for the disk, and the
    disk (PR-3672, Review 1): the test database serves every test of its worker and is not stopped, so the row and all
    committed after it are deleted, the waiting rows' IDs are handed out again, and a new row takes the lost row's
    place in the chain and moves the log on, as after the database's recovery."""
    actor = meter.scene.writer.id
    with database.admin() as admin:
        ((seq,),) = admin.execute(
            "SELECT max(seq) FROM hub.audit WHERE action = %s AND actor_id = %s", (action, actor)
        ).fetchall()
        ((waiting,),) = admin.execute(
            "SELECT min(id) FROM hub.audit_read_wait WHERE action = %s AND actor_id = %s", (action, actor)
        ).fetchall()
        assert seq is not None or waiting is not None
        admin.execute("ALTER TABLE hub.audit DISABLE TRIGGER audit_no_change")
        admin.execute("ALTER TABLE hub.audit_read_wait DISABLE TRIGGER audit_read_wait_kept")
        try:
            if waiting is not None:
                admin.execute("DELETE FROM hub.audit_read_wait WHERE id >= %s", (waiting,))
                admin.execute(
                    "SELECT setval(pg_get_serial_sequence('hub.audit_read_wait', 'id'), %s, false)", (waiting,)
                )
            if seq is not None:
                admin.execute("UPDATE hub.audit_read_wait SET chained_seq = NULL WHERE chained_seq >= %s", (seq,))
                admin.execute("DELETE FROM hub.audit WHERE seq >= %s", (seq,))
        finally:
            admin.execute("ALTER TABLE hub.audit ENABLE ALWAYS TRIGGER audit_no_change")
            admin.execute("ALTER TABLE hub.audit_read_wait ENABLE ALWAYS TRIGGER audit_read_wait_kept")
    other = AuditRow(
        at=meter.hub.clock().replace(microsecond=0),
        actor_kind="user",
        actor_id=UUID(meter.scene.admin.id),
        action=action,
        result="ok",
    )
    with meter.hub.pool.connection() as connection, connection.transaction():
        stored = append_audit(connection, other)
    assert seq is None or stored.seq == seq


@pytest.mark.parametrize("name", list(SCOPES))
def test_no_figure_leaves_when_a_crash_of_the_database_lost_the_read_row(
    meter: Meter, migrated_db: HubDatabase, flusher: threading.Event, name: str
) -> None:
    """PR-3672, Review 1: the database crashes after the read that left an order committed its row without waiting for
    the disk and before the disk took it, while the hub lives on; the database gives the row's place to another row and
    its log passes the lost row's end. The figures never leave for that order, before and after the flushing thread
    looked; the next request leaves a new order with a read of its own and gets them."""
    writer, hub = meter.scene.writer, meter.hub.app.state.hub
    path, scope, asked = _path_scope(meter, name)
    order = _first(writer, path, **_start(path, asked)).json()["order"]["id"]
    made = orders.find(hub, UUID(writer.id), order, scope=scope)
    assert made is not None
    made.answer.result(WAIT)
    _crash(meter, migrated_db, SCOPES[name][1])
    # the database's writer of the log has passed the lost row by now, also on an idle hub
    until = time.monotonic() + 1.0
    while time.monotonic() < until:
        held = _first(writer, path, **asked, order=order).json()
        assert held.get("order") == {"id": order, "state": "working"}, held
        time.sleep(0.05)
    flusher.set()
    until = time.monotonic() + WAIT
    while (again := _first(writer, path, **asked, order=order).json()).get("order", {}).get("id") == order:
        assert time.monotonic() < until, "the order of the lost row stays"
        time.sleep(0.005)
    assert "order" in again, again
    answer = _fetched(writer, path, again["order"]["id"], **asked)
    assert answer.status_code == 200, answer.text
    assert "order" not in answer.json()


def _rows(database: HubDatabase, action: str, actor: str) -> int:
    """The rows of `action` by `actor`, in the chain or waiting for their place."""
    with database.admin() as admin:
        ((count,),) = admin.execute(
            "SELECT (SELECT count(*) FROM hub.audit WHERE action = %s AND actor_id = %s)"
            " + (SELECT count(*) FROM hub.audit_read_wait WHERE action = %s AND actor_id = %s AND chained_seq IS NULL)",
            (action, actor, action, actor),
        ).fetchall()
    return int(count)


@pytest.mark.parametrize("name", list(SCOPES))
def test_a_lost_row_of_a_read_that_leaves_no_order_is_forgotten(
    meter: Meter, migrated_db: HubDatabase, flusher: threading.Event, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """PR-3672, Review 1 run 2: a fetch whose window of the read log has ended stores a row of its own; it leaves no
    order, and its row commits without waiting for the disk. The database loses that row in a crash. The flushing thread
    confirms such rows too, without an order, finds it missing and has the read log forget it, so the next fetch stores
    a row of its own instead of counting as a repeat of the lost one."""
    writer, hub = meter.scene.writer, meter.hub.app.state.hub
    path, scope, asked = _path_scope(meter, name)
    action = SCOPES[name][1]
    order = _first(writer, path, **_start(path, asked)).json()["order"]["id"]
    made = orders.find(hub, UUID(writer.id), order, scope=scope)
    assert made is not None
    made.answer.result(WAIT)
    # the window of the first request ends: the fetch is the first row of a window of its own
    real = hub.read_log._monotonic
    monkeypatch.setattr(hub.read_log, "_monotonic", lambda: real() + hub.read_log.window + 1)
    before = _rows(migrated_db, action, writer.id)
    fetched = _first(writer, path, **asked, order=order)
    assert fetched.json().get("order") == {"id": order, "state": "working"}
    assert _rows(migrated_db, action, writer.id) == before + 1
    _crash(meter, migrated_db, action)
    flusher.set()
    until = time.monotonic() + WAIT
    while orders._flushing[0] is not None:
        assert time.monotonic() < until, "the flushing thread stays busy"
        time.sleep(0.005)
    before = _rows(migrated_db, action, writer.id)
    assert _first(writer, path, **asked, order=order).status_code == 200
    assert _rows(migrated_db, action, writer.id) == before + 1


def _results(database: HubDatabase, action: str, actor: str) -> list[str]:
    """The results of the rows of `action` by `actor`, in the chain or waiting for their place."""
    with database.admin() as admin:
        found = admin.execute(
            "SELECT result FROM hub.audit WHERE action = %s AND actor_id = %s"
            " UNION ALL SELECT result FROM hub.audit_read_wait WHERE action = %s AND actor_id = %s"
            " AND chained_seq IS NULL",
            (action, actor, action, actor),
        ).fetchall()
    return sorted(result for (result,) in found)


@pytest.mark.parametrize("name", [ME, USAGE])
def test_the_read_of_a_client_told_to_repeat_is_recorded_as_accepted(
    meter: Meter, migrated_db: HubDatabase, flusher: threading.Event, name: str
) -> None:
    """PR-3797 finding A: a page of the hours and an agent tool of `GET /v1/me/subscriptions/usage` name no order; the
    request that leaves the order is answered `429` to repeat it, and that row is the one the flushing thread makes
    durable. It records the accepted read (`ok`), never `rejected`, so the figures handed out later stand on a durable
    `ok` row. The database loses that row in a crash: no figure leaves for its order, and the repetition that gets them
    stands on an `ok` row of its own, also when nothing after it reaches the disk."""
    writer, action = meter.scene.writer, SCOPES[name][1]
    path, _scope, asked = _path_scope(meter, name)
    if name == ME:
        asked = {**_since(meter), "until": format_time(meter.hub.clock()), "minute": "0", "partial": "true"}
    told = _first(writer, path, **asked)
    assert (told.status_code, told.json()) == (429, {"error": "rate_limited"})
    assert _results(migrated_db, action, writer.id) == ["ok"]
    _crash(meter, migrated_db, action)
    until = time.monotonic() + 0.5
    while time.monotonic() < until:  # nothing confirmed the lost row: no figure leaves
        assert _first(writer, path, **asked).status_code == 429
        time.sleep(0.05)
    flusher.set()
    answer = _repeated(writer, path, **asked)
    assert answer.status_code == 200, answer.text
    assert "order" not in answer.json()
    results = _results(migrated_db, action, writer.id)
    assert results, results
    assert set(results) == {"ok"}, results


@pytest.mark.parametrize("name", list(SCOPES))
def test_a_failure_of_the_work_is_handed_out_once_and_its_read_waits_for_no_disk(
    meter: Meter, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """PR-3672, Review 1 run 3: the request that takes the failure of an order's work gets it with its own status, and
    its read commits without waiting for the disk (the pipeline records it so: `lazy`); it holds no figure. The next
    request that names the order leaves a new one."""
    writer, hub = meter.scene.writer, meter.hub.app.state.hub
    path, scope, asked = _path_scope(meter, name)
    real = orders.place

    def failing(context: Any, user: UUID, asked: Any, _work: Any, **kwargs: Any) -> orders.Order:
        def failed() -> bytes:
            raise HubError("unavailable")

        return real(context, user, asked, failed, **kwargs)

    monkeypatch.setattr(orders, "place", failing)
    order = _first(writer, path, **_start(path, asked)).json()["order"]["id"]
    made = orders.find(hub, UUID(writer.id), order, scope=scope)
    assert made is not None
    with pytest.raises(HubError):
        made.answer.result(WAIT)
    recorded: list[tuple[str, bool]] = []

    def spying(real_: Any) -> Any:
        def spy(row: AuditRow, query: str = "", *, lazy: bool = False) -> Any:
            recorded.append((row.result, lazy))
            return real_(row, query, lazy=lazy)

        return spy

    for method in ("admit", "repeated"):  # the pipeline's record of the read (`_admit_read`)
        monkeypatch.setattr(hub.read_log, method, spying(getattr(hub.read_log, method)))
    taken = _first(writer, path, **asked, order=order)
    assert (taken.status_code, taken.json()) == (503, {"error": "unavailable"})
    assert ("failed", True) in recorded, recorded
    assert ("failed", False) not in recorded, recorded
    again = _first(writer, path, **asked, order=order).json()
    assert again["order"]["id"] != order


def test_an_order_the_hub_does_not_keep_ends_in_figures(meter: Meter) -> None:
    writer, asked, unknown = meter.scene.writer, _since(meter), "A" * 22
    for path in (_org(meter), ME):
        order = _first(writer, path, **asked, order=unknown).json()["order"]["id"]
        assert order != unknown
        assert _fetched(writer, path, order, **asked).json()["prepared"] is True
