"""U-HUB-outbox-quiet-parts (ADR-1191): a part of a push that holds no event and never took the audit lock spends none
of the parts a push may run with them (`agent_hub.outbox.process`, rule 2, `PARTS` and `QUIET_PARTS`).

A `usage` item that books a cost of a device's key (an org device on platform access) stands in a part of its own
between the events around it. Counted like every other part, two of them ended a push: events, usage, events, usage are
four parts. On a platform device its charge is written at the end of the part, so it shares one with the events.

- A push that alternates between events and such items stores `PARTS` parts of each kind in one request, in request
  order, and charges every item once; its copy is answered from the receipts and charges nothing.
- The parts that may take the audit lock stay at most `PARTS` a push.
- After them a part is stored only if it is quiet: an event ends the push, and so does an item that is refused, whose
  audit row needs the audit lock; nothing of that part is stored.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.outbox import parts, process, routes
from agent_hub.outbox.bodies import RawItem
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.billing.conftest import fresh_billing, hub_config, start_credit
from tests.platform.hub.billing.support import FLASH, price_list
from tests.platform.hub.events.support import Json
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import Outbox, new_vm
from tests.platform.hub.outbox.test_usage_push_statements import Statements, statements

__all__ = ["fresh_billing", "hub_config", "start_credit", "statements"]

STORED = {
    "usage_counter": "SELECT t::text FROM hub.usage_counter t ORDER BY 1",
    "usage_model_counter": "SELECT t::text FROM hub.usage_model_counter t ORDER BY 1",
    "usage_daily": "SELECT t::text FROM hub.usage_daily t ORDER BY 1",
    "cost_hour": "SELECT t::text FROM hub.cost_hour t ORDER BY 1",
    "key_cost": "SELECT t::text FROM hub.dfx_key_cost t ORDER BY 1",
    "charge": "SELECT session_id::text, origin_seq, part, kind, at, amount_micro_usd, price_version, quantity::text"
    " FROM hub.charge ORDER BY origin_seq, part",
    "pending": "SELECT org_id::text, sum(amount_micro_usd)::bigint FROM hub.charge_pending GROUP BY 1 ORDER BY 1",
    "charge_daily": "SELECT t::text FROM hub.charge_daily t ORDER BY 1",
    "charge_person": "SELECT t::text FROM hub.charge_person_daily t ORDER BY 1",
}
"""What the `usage` items of a push leave: the counters, the cost of a device's key and the charges with their sums."""
PAIRS = process.PARTS
"""An event and a charging `usage` item, in turn: as many of each as a push may run parts of its kind."""
ROUNDS = 10
"""How often the measurement pushes its eight items, before and after."""


@pytest.fixture(autouse=True)
def pushes(monkeypatch: pytest.MonkeyPatch) -> parts.Pushes:
    """The figures from zero on, as after a start of the hub."""
    found = parts.Pushes()
    monkeypatch.setattr(parts, "PUSHES", found)
    return found


def counted(pushes: parts.Pushes) -> tuple[dict[int, int], int]:
    """The numbers of parts that occurred with their pushes, and the pushes that ended at the limit."""
    counts, limited = pushes.snapshot()
    return {number: count for number, count in counts.items() if count}, limited


def _stored(connection: Any) -> dict[str, list[tuple[Any, ...]]]:
    return {name: connection.execute(query).fetchall() for name, query in STORED.items()}


def _platform(outbox: Outbox) -> None:
    """The pushing device as a platform device, whose sessions' platform access is charged at once, and a price."""
    outbox.desk.execute("UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s", outbox.device.id)
    document = price_list()
    outbox.desk.execute(
        "INSERT INTO hub.price_list (version, valid_from, document, created_at) VALUES (1, %s, %s, %s)",
        datetime.fromisoformat(document["valid_from"]),
        Jsonb(document),
        outbox.hub.clock(),
    )


def _charging(outbox: Outbox, seq: int, session: str) -> Json:
    """A `usage` item of platform access with a cost: on an org device it weighs on the device's key, on a platform
    device it is charged; only the former shares no part with an event (`process._free`)."""
    found = outbox.usage(seq, session)
    found["body"].update(access_origin="platform", model=FLASH)
    return found


def _alternating(outbox: Outbox, session: str, count: int, first: int = 1) -> list[Json]:
    """`count` items from the `origin_seq` `first` on: an event and a charging `usage` item, in turn."""
    return [
        _charging(outbox, seq, session) if (seq - first) % 2 else outbox.output(seq, session)
        for seq in range(first, first + count)
    ]


def _one_by_one(outbox: Outbox, items: list[Json]) -> dict[str, list[tuple[Any, ...]]]:
    """What the items leave when each is a push of its own (`STORED`); rolled back."""
    root = outbox.hub.config.platform_root_key
    with outbox.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        for found in items:
            raw = [RawItem.model_validate(found)]
            done = process.process(connection, UUID(outbox.device.id), raw, now=outbox.hub.clock(), root_key=root)
            assert [result.status for result in done.results] == ["ok"]
        return _stored(connection)


def _now(outbox: Outbox) -> dict[str, list[tuple[Any, ...]]]:
    with outbox.hub.pool.connection() as connection:
        return _stored(connection)


@pytest.mark.parametrize("platform", [False, True], ids=["org device", "platform device"])
def test_a_push_stores_the_charging_usage_between_its_events_in_one_request(
    outbox: Outbox, pushes: parts.Pushes, platform: bool
) -> None:
    """Eight parts on an org device: before, the push ended after the second `usage` item, with four. One part on a
    platform device."""
    ran = 1 if platform else process.PARTS + process.QUIET_PARTS
    session = outbox.session()[1]
    if platform:
        _platform(outbox)
    items = _alternating(outbox, session, 2 * PAIRS)
    wanted = _one_by_one(outbox, items)
    assert wanted["usage_counter"]
    assert len(wanted["charge"]) == (PAIRS if platform else 0)  # an org device's cost waits for its key's spend
    before = _now(outbox)
    assert before != wanted
    assert not before["charge"]

    response = outbox.push(*items, pace=False)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["acked_through"] == 2 * PAIRS
    assert [(one["origin_seq"], one["status"]) for one in body["results"]] == [
        (seq, "ok") for seq in range(1, 2 * PAIRS + 1)
    ]
    kinds = ["event", "usage"] * PAIRS
    assert outbox.receipts() == [(seq, kind, "ok", None) for seq, kind in enumerate(kinds, start=1)]
    assert outbox.position() == 2 * PAIRS
    stored = _now(outbox)
    assert stored == wanted  # every item charged once, as a push of its own charges it
    if platform:
        amounts = [row[5] for row in stored["charge"]]
        assert [row[1] for row in stored["charge"]] == list(range(2, 2 * PAIRS + 1, 2))
        assert len(set(amounts)) == 1
        assert amounts[0] > 0
    assert counted(pushes) == ({ran: 1}, 0)

    again = outbox.push(*items, pace=False)
    assert again.status_code == 200, again.text
    assert again.json()["acked_through"] == 2 * PAIRS
    assert [one["status"] for one in again.json()["results"]] == ["replayed"] * 2 * PAIRS
    assert _now(outbox) == wanted
    assert len(outbox.receipts()) == 2 * PAIRS
    assert counted(pushes) == ({1: 2} if platform else {1: 1, ran: 1}, 0)


def test_the_parts_that_may_take_the_audit_lock_stay_at_most_four(outbox: Outbox, pushes: parts.Pushes) -> None:
    """An event and the report of a VM, in turn: no part of the push is quiet, so it ends after `PARTS`."""
    session = outbox.session()[1]
    count = 2 * process.PARTS + 2
    items = [outbox.output(seq, session) if seq % 2 else outbox.vm(seq, new_vm()) for seq in range(1, count + 1)]
    assert outbox.ok(*items)["acked_through"] == process.PARTS
    assert outbox.position() == len(outbox.receipts()) == process.PARTS
    assert counted(pushes) == ({process.PARTS: 1}, 1)
    assert outbox.statuses(*items[process.PARTS :]) == [
        (seq, "ok", None) for seq in range(process.PARTS + 1, 2 * process.PARTS + 1)
    ]
    assert counted(pushes) == ({process.PARTS: 2}, 2)
    assert outbox.statuses(*items[2 * process.PARTS :]) == [(count - 1, "ok", None), (count, "ok", None)]
    assert counted(pushes) == ({2: 1, process.PARTS: 2}, 2)


def test_an_event_behind_the_spent_parts_ends_the_push(outbox: Outbox, pushes: parts.Pushes) -> None:
    """The ninth item is an event: the push has run its `PARTS` with events, so it ends at its limit."""
    session = outbox.session()[1]
    items = _alternating(outbox, session, 2 * PAIRS + 2)
    assert outbox.ok(*items)["acked_through"] == 2 * PAIRS
    assert counted(pushes) == ({2 * PAIRS: 1}, 1)
    assert outbox.statuses(*items[2 * PAIRS :]) == [(2 * PAIRS + 1, "ok", None), (2 * PAIRS + 2, "ok", None)]
    assert counted(pushes) == ({2: 1, 2 * PAIRS: 1}, 1)


def test_the_figures_of_a_push_of_eight_parts(
    outbox: Outbox, statements: Statements, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The requests, their time at the hub and their statements for eight items that take a part each, `ROUNDS` times:
    before (no quiet part beside the `PARTS`: two pushes of four parts) and after (one push of eight). Printed
    (`pytest -s`) for docs/platform/hub-call-inventory; the time is held by the row of the endpoint."""
    timer = Timer(outbox.hub.app.middleware_stack)
    monkeypatch.setattr(outbox.hub.app, "middleware_stack", timer)
    session = outbox.session()[1]
    outbox.ok(*_alternating(outbox, session, 2))  # the device's stream row and the first rows of the counters
    seq = 3
    figures: dict[str, tuple[list[list[int]], list[int]]] = {}
    for name, quiet in (("before", 0), ("after", process.QUIET_PARTS)):
        monkeypatch.setattr(routes, "QUIET_PARTS", quiet)
        pushes: list[list[int]] = []
        times: list[list[float]] = []
        counts: list[int] = []
        for _ in range(ROUNDS):
            rest = _alternating(outbox, session, 2 * PAIRS, seq)
            seq += 2 * PAIRS
            timer.seen.clear()
            statements.shapes.clear()
            statements.on = True
            stored: list[int] = []
            while rest:
                body = outbox.ok(*rest)
                stored.append(len(body["results"]))
                rest = [found for found in rest if found["origin_seq"] > body["acked_through"]]
            statements.on = False
            pushes.append(stored)
            times.append([round(seconds * 1000, 1) for seconds in timer.seen])
            counts.append(len(statements.shapes))
        figures[name] = (pushes, counts)
        slowest = max(max(one) for one in times)
        whole = sorted(sum(one) for one in times)
        print(
            f"\nquiet-parts {name}: pushes for eight items {pushes[0]}, statements {sorted(set(counts))},"
            f" slowest request {slowest} ms, all requests of eight items: median {whole[ROUNDS // 2]:.1f} ms,"
            f" slowest {whole[-1]:.1f} ms; every request ms {times}"
        )
    assert figures["before"][0] == [[process.PARTS, process.PARTS]] * ROUNDS
    assert figures["after"][0] == [[2 * PAIRS]] * ROUNDS
    middle = {name: sorted(counts)[ROUNDS // 2] for name, (_pushes, counts) in figures.items()}
    assert middle["after"] <= middle["before"], middle  # one push asks no more than the two did


def test_a_refused_item_behind_the_spent_parts_ends_the_push_before_it(outbox: Outbox, pushes: parts.Pushes) -> None:
    """The last `usage` item names no session of the device: its `outbox.rejected` row needs the audit lock, and the
    push has run its `PARTS` with events. Its part is rolled back, and the next push rejects the item, once."""
    session = outbox.session()[1]
    items = _alternating(outbox, session, 2 * PAIRS)
    items[-1] = _charging(outbox, 2 * PAIRS, new_id())
    body = outbox.ok(*items)
    assert (body["acked_through"], len(body["results"])) == (2 * PAIRS - 1, 2 * PAIRS - 1)
    assert outbox.position() == len(outbox.receipts()) == 2 * PAIRS - 1
    assert outbox.rejected_audit() == []
    assert counted(pushes) == ({2 * PAIRS - 1: 1}, 1)
    assert outbox.statuses(items[-1]) == [(2 * PAIRS, "rejected", "not_found")]
    assert len(outbox.rejected_audit()) == 1
    assert outbox.receipts()[-1] == (2 * PAIRS, "usage", "rejected", "not_found")
