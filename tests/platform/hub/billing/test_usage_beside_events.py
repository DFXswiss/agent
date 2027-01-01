"""U-HUB-billing-usage-beside-events (ADR-1191): a `usage` item of a platform device that books a token charge shares
its part with events (`agent_hub.outbox.process._free`, rule 2a).

The charge is rows of its own and the day's row of the pushing device, which only that device's pushes write
(`agent_hub.billing.outbox.book`); its share of the person's sum, the one row pushes of other devices write too, waits
for the end of the part (`agent_hub.billing.charges.Share`). While such an item stood in a part of its own, a push that
alternated between events and charged requests ended after four items (`process.PARTS`), and a busy device fell hours
behind.

- A push that alternates between events and charged `usage` items is stored in one part, in the order of the request,
  each item charged once; sent again it is answered `replayed` and charges nothing.
- An item that ends the limit of an access still ends a part with events: the part runs again with both apart, and the
  item is charged once.
- Two devices of one workgroup that charge the same persons beside events at the same time, in opposite orders, never
  wait for each other in a circle: no part runs again, and no sum loses or doubles a share.
- A part with events holds at most `process.CHARGED_MOST` charged items; the one over it begins the next part.
- The figures of a push that grows to the item limit of a request: its parts, the items it stores, its statements and
  the hub's own time, with the rule of before beside them.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import UUID

import pytest

from agent_hub.http import timing
from agent_hub.models import limits
from agent_hub.outbox import process, routes
from agent_hub.outbox.bodies import MAX_ITEMS, UsageBody
from tests.platform.hub.billing.support import FLASH, Bill
from tests.platform.hub.events.support import Json
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.outbox.support import item, usage_body
from tests.platform.hub.outbox.test_usage_push_statements import PER_ITEM

ROUTE = "/v1/device/outbox"
NOBODY = str(UUID(int=0))
"""The person of what nobody asked for (`agent_hub.billing.outbox.UNATTRIBUTED`)."""
PAIRS = 12
"""The events of a push like production's median one, each with a charged `usage` item behind it (24 items)."""
PERSON = 2
"""The statements that find the person of an item that names one (`agent_hub.billing.outbox.attributed`)."""
BOOKED = 5
"""The statements of one token charge (`agent_hub.billing.outbox.book`): the price list, the exchange rate, the charge,
the day's sum and the pending charge. They run behind the audit lock when a report stands before the item in its
part."""
OUTPUTS = "SELECT id::text FROM hub.event WHERE scope_id = %s AND kind = 'session.output' ORDER BY scope_seq"
CHARGES = "SELECT device_id::text, origin_seq, amount_micro_usd, triggered_by::text FROM hub.charge ORDER BY 1, 2"
PERSON_SUMS = "SELECT user_id::text, kind, amount_micro_usd FROM hub.charge_person_daily ORDER BY 1, 2"
DAY_SUMS = "SELECT device_id::text, amount_micro_usd FROM hub.charge_daily ORDER BY 1"
LOCKS = {
    "head": "SELECT 1 FROM hub.scope_head WHERE scope_id = %s FOR UPDATE",
    "person": "SELECT 1 FROM hub.charge_person_daily WHERE user_id = %s FOR UPDATE",
}
"""What the two pushes wait for: the workgroup's scope head, which each takes behind its charges, or the row of the
first person's sum, which each takes last."""


class Parts:
    """The runs of `process` since `mixed` was cleared: for each whether its events might share the part with other
    items (False: run again with them apart)."""

    def __init__(self) -> None:
        self.mixed: list[bool] = []


@pytest.fixture
def parts(monkeypatch: pytest.MonkeyPatch) -> Parts:
    found, original = Parts(), process.process

    def run(*args: Any, **kwargs: Any) -> Any:
        found.mixed.append(not kwargs["apart"])
        return original(*args, **kwargs)

    monkeypatch.setattr(routes, "process", run)
    return found


class Requests(logging.Handler):
    """The hub's own lines of the pushes it answered (`agent_hub.http.timing`), each as its fields."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.found: list[dict[str, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        line = record.getMessage()
        if line.startswith("hub.request ") and f" route={ROUTE} " in line:
            fields = (field.partition("=") for field in line.split()[1:])
            self.found.append({name: value for name, _equals, value in fields})


@pytest.fixture
def requests() -> Iterator[Requests]:
    found, logger = Requests(), timing.LOG
    level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(found)
    yield found
    logger.removeHandler(found)
    logger.setLevel(level)


def _tokens(seq: int, session: str, person: str | None = None, origin: str = "platform", **fields: Any) -> Json:
    """A `usage` item of a request through the access `origin`, made for `person`."""
    body = {**usage_body(session, input_tokens=1000), "model": FLASH, "access_origin": origin, "triggered_by": person}
    return item(seq, "usage", {**body, **fields})


def _alternating(
    bill: Bill, session: str, first: int, pairs: int, person: str | None, *, device: Actor | None = None, **fields: Any
) -> list[Json]:
    """`pairs` events of the session, each with a `usage` item behind it, from the `origin_seq` `first` on."""
    outbox, found = bill.meter.outbox, []
    for seq in range(first, first + 2 * pairs, 2):
        found += [outbox.output(seq, session, device), _tokens(seq + 1, session, person, **fields)]
    return found


def _scene(bill: Bill) -> tuple[str, str]:
    """A platform device with prices in force and a session of a task its writer wrote a prompt of; the session and
    the writer."""
    scene = bill.scene
    bill.platform()
    bill.add_prices()
    task, session = bill.meter.session("platform")
    scene.append(scene.writer, scene.prompt(scene.writer, task))
    return session, scene.writer.id


def test_a_push_of_events_and_charged_usage_is_one_part_in_the_order_of_the_request(bill: Bill, parts: Parts) -> None:
    outbox, device = bill.meter.outbox, bill.device.id
    session, writer = _scene(bill)
    outbox.ok(_tokens(1, session, writer))
    [(_device, _seq, once, _person)] = bill.rows(CHARGES)
    assert once > 0
    items = _alternating(bill, session, 2, PAIRS, writer)
    last = items[-1]["origin_seq"]
    parts.mixed.clear()
    answer = outbox.ok(*items)
    assert [(result["origin_seq"], result["status"]) for result in answer["results"]] == [
        (seq, "ok") for seq in range(2, last + 1)
    ]
    assert (answer["acked_through"], outbox.position()) == (last, last)
    assert parts.mixed == [True]  # one part: no charged item ends it
    sent = [one["body"]["event"]["header"]["id"] for one in items if one["item_kind"] == "event"]
    assert [row[0] for row in bill.rows(OUTPUTS, bill.meter.desk.wg)] == sent
    charged = [(device, 1, once, writer)] + [(device, seq, once, writer) for seq in range(3, last + 1, 2)]
    total = once * (PAIRS + 1)
    stored = (bill.rows(CHARGES), bill.rows(DAY_SUMS), bill.rows(PERSON_SUMS), bill.pending())
    assert stored == (charged, [(device, total)], [(writer, "tokens", total)], total)
    assert bill.rows("SELECT requests FROM hub.usage_counter WHERE session_id = %s", session) == [(PAIRS + 1,)]
    parts.mixed.clear()
    again = outbox.ok(*items)
    assert {result["status"] for result in again["results"]} == {"replayed"}
    assert (again["acked_through"], parts.mixed) == (last, [True])
    assert (bill.rows(CHARGES), bill.rows(DAY_SUMS), bill.rows(PERSON_SUMS), bill.pending()) == stored


def test_a_charged_item_that_ends_the_limit_of_an_access_runs_apart_and_is_charged_once(
    bill: Bill, parts: Parts, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The limit of an access is a row other pushes write behind the audit lock: a part that takes its scope heads last
    must not hold it (`PushContext.took_shared_row`). The charge booked before it is rolled back with the part."""
    outbox = bill.meter.outbox
    session, writer = _scene(bill)
    monkeypatch.setattr(limits, "worked", lambda *_args, **_kwargs: new_id())  # it ended the block of an access
    items = [outbox.output(1, session), _tokens(2, session, writer, at=outbox.now())]
    assert [status for _seq, status, _error in outbox.statuses(*items)] == ["ok", "ok"]
    assert parts.mixed == [True, False, True]  # together, then the event alone and the item behind it
    [(device, seq, once, person)] = bill.rows(CHARGES)
    assert (device, seq, person) == (bill.device.id, 2, writer)
    assert (bill.rows(PERSON_SUMS), bill.rows(DAY_SUMS), bill.pending()) == (
        [(writer, "tokens", once)],
        [(device, once)],
        once,
    )


@pytest.mark.parametrize("held", sorted(LOCKS))
def test_two_devices_charge_the_same_persons_beside_events_at_once(bill: Bill, parts: Parts, held: str) -> None:
    """Both devices serve the workgroup, so their pushes take the same scope head and the rows of the same persons, one
    in the order nobody, writer and one the other way round. Each holds its charges, whose rows are its own, while it
    waits; none runs again as a deadlock's victim."""
    outbox, scene = bill.meter.outbox, bill.scene
    devices = (bill.device, scene.other_device)
    bill.add_prices()
    writer = scene.writer.id
    orders = ([None, writer], [writer, None])
    pushes = []
    for device, order in zip(devices, orders, strict=True):
        bill.platform(device)
        task, session = bill.meter.session("platform", device)
        scene.append(scene.writer, scene.prompt(scene.writer, task))

        def items(first: int, device: Actor = device, session: str = session, order: list[Any] = order) -> list[Json]:
            found = [_alternating(bill, session, first + 2 * at, 1, one, device=device) for at, one in enumerate(order)]
            return [one for pair in found for one in pair]

        outbox.ok(*items(1), device=device)
        pushes.append((device, items(5)))
    [once] = {row[2] for row in bill.rows(CHARGES)}
    assert bill.rows(PERSON_SUMS) == [(person, "tokens", 2 * once) for person in (NOBODY, writer)]
    key = {"head": bill.meter.desk.wg, "person": NOBODY}[held]
    pool = bill.hub.pool
    parts.mixed.clear()
    with ThreadPoolExecutor(2) as pushing:
        with pool.connection() as other, other.transaction():
            assert other.execute(LOCKS[held], (key,)).fetchall() == [(1,)]
            answers = [pushing.submit(outbox.statuses, *found, device=device) for device, found in pushes]
            until_waiting(pool, 2, what=f"both pushes (behind the {held})")
        assert [status for answer in answers for _seq, status, _error in answer.result(30)] == ["ok"] * 8
    assert parts.mixed == [True, True]  # each push one part, run once
    charged = sorted(
        (device.id, seq, once, person)
        for device, order in zip(devices, orders, strict=True)
        for seq, person in zip((2, 4, 6, 8), order * 2, strict=True)
    )
    assert bill.rows(CHARGES) == charged
    assert bill.rows(PERSON_SUMS) == [(person, "tokens", 4 * once) for person in (NOBODY, writer)]
    assert bill.rows(DAY_SUMS) == sorted((device.id, 4 * once) for device in devices)
    assert bill.pending() == 8 * once


FREE = process._free


def _apart(push: Any, raw: Any, body: object) -> bool:
    """`process._free` by the rule of before: a `usage` item of a platform device that used another access than the
    person's own stands in a part without events."""
    if isinstance(body, UsageBody) and body.access_origin != "own" and push.platform_device():
        return False
    return FREE(push, raw, body)


Push = tuple[int, int, int, float, float, str]
"""A push as the hub answered it: its parts, the items it stored, its statements, the hub's own time and the time of
its statements in ms, and whether it stayed within the maximum of the endpoint (`ok` or `over`)."""


def _pushed(bill: Bill, parts: Parts, requests: Requests, items: list[Json], *, whole: bool = True) -> list[Push]:
    """The pushes a device needs for `items`, each sent with what the hub has not acknowledged yet, as a runner sends
    them; without `whole` the first push alone."""
    outbox, found, left = bill.meter.outbox, [], items
    while left:
        parts.mixed.clear()
        requests.found.clear()
        answer = outbox.ok(*left)
        [line] = requests.found
        stored = sum(result["status"] == "ok" for result in answer["results"])
        times = (float(line["ms"]), float(line["db_ms"]), line["budget"])
        found.append((len(parts.mixed), stored, int(line["statements"]), *times))
        left = [one for one in left if one["origin_seq"] > answer["acked_through"]] if whole else []
    return found


def test_the_figures_of_a_push_of_events_and_charged_usage_up_to_the_item_limit(
    bill: Bill, parts: Parts, requests: Requests, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A request holds at most `MAX_ITEMS` items: half of them events, half charged requests of one person is the
    most this rule could add to one part. Unbounded, that part took 2277 statements and 961.9 ms in a test VM, over the
    500 ms of the endpoint; `CHARGED_MOST` bounds the charged items of a part, so the statements of one push stay
    bounded whatever it carries, and a charged item adds a fixed few."""
    outbox = bill.meter.outbox
    session, writer = _scene(bill)
    outbox.ok(outbox.output(1, session), _tokens(2, session, writer))  # the device's stream row and the sums' rows
    seq = 3
    found: dict[str, list[Push]] = {}

    def measured(name: str, pairs: int, *, whole: bool = True, **fields: Any) -> None:
        nonlocal seq
        items = _alternating(bill, session, seq, pairs, writer, **fields)
        found[name] = _pushed(bill, parts, requests, items, whole=whole)
        seq += len(items)

    measured("own", PAIRS, origin="own")
    measured("after", PAIRS)
    measured("after, item limit", MAX_ITEMS // 2)
    monkeypatch.setattr(process, "_free", _apart)
    measured("before", PAIRS)
    measured("before, item limit, first push", MAX_ITEMS // 2, whole=False)  # the rest is never sent: the last push
    for name, pushes in found.items():
        print(f"{name}: pushes={len(pushes)} (parts, items stored, statements, ms, db_ms, budget) {pushes}")
    ran, most = process.PARTS, process.CHARGED_MOST
    assert [push[:2] for push in found["after"]] == [(1, 2 * PAIRS)]
    # a part ends with the event before the charged item over the bound, so the first one holds an event more
    full = ran * 2 * most
    stored = [full + 1, full, full, MAX_ITEMS - 3 * full - 1]
    assert [push[:2] for push in found["after, item limit"]] == [(ran, count) for count in stored]
    assert [push[:2] for push in found["before"]] == [(ran, ran)] * (2 * PAIRS // ran)
    assert [push[:2] for push in found["before, item limit, first push"]] == [(ran, ran)]
    [own], [small] = found["own"], found["after"]
    # what a charge adds to an item that is free, and the one statement of their shares of the person's sum
    assert small[2] - own[2] == BOOKED * PAIRS + 1, (own, small)
    # a part of `most` pairs: that of `PAIRS` pairs and each further charged item, with the one that begins it
    bound = ran * (small[2] + (most - PAIRS + 1) * (PER_ITEM + PERSON + BOOKED))
    assert max(push[2] for push in found["after, item limit"]) <= bound, (bound, found["after, item limit"])


def test_a_part_with_events_holds_no_more_charged_items_than_its_bound(bill: Bill, parts: Parts) -> None:
    """The charged item over `CHARGED_MOST` begins the next part of the same push, and every item is charged once."""
    outbox = bill.meter.outbox
    session, writer = _scene(bill)
    pairs = process.CHARGED_MOST + 2
    items = _alternating(bill, session, 1, pairs, writer)
    assert [status for _seq, status, _error in outbox.statuses(*items)] == ["ok"] * (2 * pairs)
    assert (parts.mixed, outbox.position()) == ([True, True], 2 * pairs)
    assert [row[1] for row in bill.rows(CHARGES)] == list(range(2, 2 * pairs + 1, 2))
    [(_person, _kind, total)] = bill.rows(PERSON_SUMS)
    assert total == bill.pending() == sum(row[2] for row in bill.rows(CHARGES))
