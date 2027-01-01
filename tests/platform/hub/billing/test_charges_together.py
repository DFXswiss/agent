"""U-HUB-billing-together (ADR-1191): the runtime charges of a push are read for once and written in one statement
(`agent_hub.billing.charges`).

- The stored rows are those the items booked one by one, over two prices, two exchange rates and every kind of person.
- The statements of a push do not grow with its charged items, and these share a part with events.
- A push holds no row of a person's sum while it waits for the audit lock.
- Two devices that charge the same persons at once never wait for each other in a circle.
- Without an exchange rate a charge is stored in dollars alone.
- A charge the key refuses adds to no sum, also among good ones.
- The tokens of `usage` items are charged in the same statement, as their items charged them one by one, and share a
  part with events and reports, at most `process.USAGE_MOST` of them; two devices that do so for the same persons
  never wait for each other in a circle.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK
from agent_hub.billing import charges
from agent_hub.crypto.encoding import format_time
from agent_hub.http import timing
from agent_hub.outbox import process, runtime
from agent_hub.outbox.bodies import MAX_ITEMS, RawItem
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.billing.support import FLASH, Bill, package_list, price_list
from tests.platform.hub.events.support import Json
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import item, usage_body
from tests.platform.hub.outbox.test_push_end import WHOLE, Sent, sent

__all__ = ["sent"]

STORED = {
    "charge": "SELECT org_id::text, wg_id::text, task_id::text, session_id::text, device_id::text, origin_seq, part,"
    " kind, at, amount_micro_usd, price_version, quantity::text, fx_n, fx_day, chf_per_usd_e8, amount_micro_chf,"
    " triggered_by::text FROM hub.charge ORDER BY origin_seq, part",
    "pending": "SELECT c.origin_seq, p.org_id::text, p.amount_micro_usd FROM hub.charge_pending p"
    " JOIN hub.charge c ON c.id = p.charge_id ORDER BY 1, c.part",
    "daily": "SELECT t::text FROM hub.charge_daily t ORDER BY 1",
    "person": "SELECT t::text FROM hub.charge_person_daily t ORDER BY 1",
    "figures": "SELECT session_id::text, sum(charged_micro_usd) FROM hub.session_figure_delta GROUP BY 1 ORDER BY 1",
}


def _stored(connection: Any) -> dict[str, list[tuple[Any, ...]]]:
    return {name: connection.execute(query).fetchall() for name, query in STORED.items()}


def _held(bill: Bill, seq: int, session: str, ago: timedelta = timedelta(0), **fields: Any) -> Json:
    """A `runtime` item of 5 s that ended `ago`, as a runner of the VM packages sends it."""
    end = bill.hub.clock() - ago
    body: Json = {
        "session_id": session,
        "vm_id": "vm-0000c001",
        "vm_kind": "session",
        "cpus": 2,
        "memory_mib": 4096,
        "disk_gib": 30,
        "from": format_time(end - timedelta(seconds=5)),
        "to": format_time(end),
        "runtime_ms": 5000,
        "triggered_by": None,
    }
    return item(seq, "runtime", {**body, **fields})


def test_a_push_stores_the_charges_its_items_booked_one_by_one(bill: Bill, monkeypatch: pytest.MonkeyPatch) -> None:
    outbox, scene = bill.meter.outbox, bill.scene
    bill.platform()
    task, first = bill.meter.session("platform")
    _other, second = bill.meter.session("platform")
    scene.append(scene.writer, scene.prompt(scene.writer, task))
    now = bill.hub.clock()
    bill.add_prices(price_list(), now - timedelta(days=2), version=1)
    change = now - timedelta(minutes=2)
    bill.add_prices(price_list(), change, version=2)
    bill.add_prices(package_list(), change, version=3)  # begins with version 2: the higher one is in force
    bill.set_rate((now - timedelta(days=2)).date().isoformat(), 88_120_000)
    bill.set_rate(now.date().isoformat(), 91_000_000)
    writer, stranger = scene.writer.id, scene.stranger.id
    items = [
        _held(bill, 1, second),
        _held(bill, 2, first, triggered_by=writer),
        _held(bill, 3, first, triggered_by=stranger),  # wrote no prompt
        _held(bill, 4, second, triggered_by=writer),  # wrote none of this task
        _held(bill, 5, first, timedelta(minutes=5), triggered_by=writer),  # the first price
        _held(bill, 6, first, timedelta(minutes=2)),  # ends as the second one begins: the first
        _held(bill, 7, second, timedelta(days=1), vm_kind="work", vm_id="wvm-0000c002"),  # the first exchange rate
        _held(bill, 8, second, timedelta(days=3)),  # before the first price: free
        _held(bill, 9, first, triggered_by=writer, runtime_ms=1),
        item(10, "runtime", {**_held(bill, 10, first)["body"], "runtime_ms": 5001}),  # longer than its interval
        _held(bill, 11, first, timedelta(minutes=2, seconds=-2), triggered_by=writer),  # 2 s at the new price
    ]
    root = bill.hub.config.platform_root_key
    with (
        monkeypatch.context() as patch,
        bill.hub.pool.connection() as connection,
        connection.transaction(force_rollback=True),
    ):
        patch.setattr(runtime, "_quiet", lambda _push, _body: False)  # every item books its own charge, as before
        for found in items:
            raw = [RawItem.model_validate(found)]
            process.process(connection, UUID(bill.device.id), raw, now=now, root_key=root)
        wanted = _stored(connection)
    answers = outbox.push(*items, pace=False).json()["results"]
    assert [answer["status"] for answer in answers] == ["ok"] * 9 + ["rejected", "ok"]
    with bill.hub.pool.connection() as connection:
        stored = _stored(connection)
    assert stored == wanted
    versions = {(row[5], row[6]): row[10] for row in stored["charge"]}
    whole = {(1, 0): 3, (2, 0): 3, (3, 0): 3, (4, 0): 3, (5, 0): 1, (6, 0): 1, (7, 0): 1, (9, 0): 3}
    assert versions == {**whole, (11, 0): 1, (11, 2): 3}
    parts = [(row[8], json.loads(row[11])["runtime_ms"]) for row in stored["charge"] if row[5] == 11]
    assert parts == [(change, 3000), (change + timedelta(seconds=2), 2000)]
    assert [row[5] for row in stored["charge"] if row[16] is not None] == [2, 5, 9, 11, 11]
    assert len({row[12] for row in stored["charge"]}) == 2  # two exchange rates, and none is missing
    assert all(row[15] is not None for row in stored["charge"])


def test_the_statements_of_a_push_do_not_grow_with_its_charged_items(bill: Bill, sent: Sent) -> None:
    outbox = bill.meter.outbox
    bill.platform()
    bill.add_prices()
    sessions = [bill.meter.session("platform")[1] for _ in range(5)]
    outbox.ok(outbox.output(1, sessions[0]), _held(bill, 2, sessions[0]))
    seq, found = 2, {}
    for vms in (1, 10, 50):
        items = [outbox.output(seq + 1, sessions[0])]
        items += [
            _held(bill, seq + 2 + vm, sessions[vm % 5], vm_id=f"vm-0000c1{vm:02x}", triggered_by=bill.scene.writer.id)
            for vm in range(vms)
        ]
        items.append(outbox.output(seq + 2 + vms, sessions[0]))  # an event behind them ends no part
        seq += len(items)
        sent.runs.clear()
        assert {status for _seq, status, _error in outbox.statuses(*items)} == {"ok"}
        assert sent.runs == [WHOLE]
        assert sent.all.count(charges.WRITE) == 1
        assert not [text for text in sent.all if "SAVEPOINT" in text.upper()]
        found[vms] = len(sent.all)
    print(f"statements of a push with 1, 10 and 50 charged runtime items: {found}")
    assert len(set(found.values())) == 1, found
    assert len(bill.charges()) == 1 + 1 + 10 + 50


def test_a_push_holds_no_persons_row_while_it_waits_for_the_audit_lock(bill: Bill) -> None:
    """A charge of tokens is booked by its item, but its share of the person's sum waits for the end of the push: a push
    of another device that holds the audit lock may write the same row."""
    outbox, session = bill.meter.outbox, bill.meter.session("platform")[1]
    bill.platform()
    bill.add_prices()

    def tokens(seq: int) -> Json:
        body = {**usage_body(session, input_tokens=1000), "model": FLASH, "access_origin": "platform"}
        return item(seq, "usage", body)

    outbox.ok(tokens(1))
    [(once, counted)] = bill.rows("SELECT amount_micro_usd, quantity FROM hub.charge_person_daily")
    alert = outbox.audit(4, "runner.alert", {"alert": "vm_budget_exceeded", "value": 2}, target_kind="device")
    pool = bill.hub.pool
    with ThreadPoolExecutor(1) as pushing:
        with pool.connection() as other, other.transaction():
            other.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
            answer = pushing.submit(outbox.statuses, tokens(2), _held(bill, 3, session), alert, tokens(5))
            until_waiting(pool, what="the push (for the audit lock)")
            free = other.execute("SELECT 1 FROM hub.charge_person_daily FOR UPDATE SKIP LOCKED").fetchall()
        assert [status for _seq, status, _error in answer.result(30)] == ["ok"] * 4
    assert free == [(1,)], "the push holds the person's row while it waits for the audit lock"
    held = [row[1] for row in bill.charges() if row[0] == "runtime"]
    rows = bill.rows("SELECT kind, amount_micro_usd, quantity FROM hub.charge_person_daily ORDER BY kind")
    assert rows == [("runtime", sum(held), 5000), ("tokens", 3 * once, 3 * counted)]


PERSON_SUMS = "SELECT user_id::text, kind, quantity FROM hub.charge_person_daily ORDER BY 1, 2"


def test_two_devices_charge_the_same_persons_in_opposite_order(bill: Bill) -> None:
    """Both pushes wait for the first person's row: each locks the rows in the order of their key, whatever the order
    of its items, so none waits for the other in a circle, and no sum loses a share."""
    outbox, scene = bill.meter.outbox, bill.scene
    devices = (bill.device, scene.other_device)
    bill.add_prices()
    nobody = str(UUID(int=0))  # the row of what no person asked for
    persons = [nobody, scene.writer.id]

    def items(session: str, order: list[str], first: int) -> list[Json]:
        named = [None if person == nobody else person for person in order]
        return [_held(bill, seq, session, triggered_by=one) for seq, one in enumerate(named, first)]

    pushes = []
    for device, order in zip(devices, (persons, persons[::-1]), strict=True):
        bill.platform(device)
        task, session = bill.meter.session("platform", device)
        scene.append(scene.writer, scene.prompt(scene.writer, task))
        outbox.ok(*items(session, order, 1), device=device)
        pushes.append((device, items(session, order, 3)))
    assert bill.rows(PERSON_SUMS) == [(person, "runtime", 10_000) for person in persons]
    pool = bill.hub.pool
    with ThreadPoolExecutor(2) as pushing:
        with pool.connection() as other, other.transaction():
            other.execute("SELECT 1 FROM hub.charge_person_daily WHERE user_id = %s FOR UPDATE", (persons[0],))
            answers = [pushing.submit(outbox.statuses, *found, device=device) for device, found in pushes]
            until_waiting(pool, 2, what="both pushes (for the first person's row)")
        assert [status for answer in answers for _seq, status, _error in answer.result(30)] == ["ok"] * 4
    assert bill.rows(PERSON_SUMS) == [(person, "runtime", 20_000) for person in persons]
    assert bill.rows("SELECT sum(amount_micro_usd) FROM hub.charge_person_daily") == [(bill.pending(),)]


def test_a_push_without_an_exchange_rate_is_charged_in_dollars(bill: Bill) -> None:
    outbox = bill.meter.outbox
    bill.platform()
    bill.add_prices()
    session = bill.meter.session("platform")[1]
    outbox.ok(_held(bill, 1, session), _held(bill, 2, session))
    rows = bill.rows("SELECT amount_micro_usd > 0, fx_n, fx_day, chf_per_usd_e8, amount_micro_chf FROM hub.charge")
    assert rows == [(True, None, None, None, None)] * 2
    [(daily,)] = bill.rows("SELECT amount_micro_usd FROM hub.charge_daily")
    assert daily == bill.pending() == sum(row[1] for row in bill.charges())


def test_a_refused_charge_among_good_ones_leaves_their_common_sums_right(bill: Bill) -> None:
    """The charges before and behind the refused one share its rows of the day and of the person, and so does an item
    the hub rejects."""
    outbox = bill.meter.outbox
    bill.platform()
    bill.add_prices()
    session = bill.meter.session("platform")[1]
    bill.execute(TAKEN, new_id(), bill.device.id, 2, bill.hub.clock(), session)
    broken = _held(bill, 3, session)
    broken["body"]["runtime_ms"] = 5001  # longer than its interval
    answers = outbox.push(_held(bill, 1, session), _held(bill, 2, session), broken, _held(bill, 4, session))
    assert [answer["status"] for answer in answers.json()["results"]] == ["ok", "ok", "rejected", "ok"]
    assert bill.rows("SELECT origin_seq FROM hub.charge ORDER BY 1") == [(1,), (2,), (4,)]
    good = bill.pending()
    assert bill.rows("SELECT amount_micro_usd, quantity FROM hub.charge_daily") == [(good, 10_000)]
    assert bill.rows("SELECT amount_micro_usd, quantity FROM hub.charge_person_daily") == [(good, 10_000)]


TAKEN = (
    "INSERT INTO hub.charge (id, org_id, wg_id, task_id, session_id, device_id, origin_seq, kind, at,"
    " amount_micro_usd, price_version, quantity) SELECT %s, org_id, wg_id, task_id, id, %s, %s, 'runtime', %s, 1, 1,"
    " '{}' FROM hub.session WHERE id = %s"
)
"""A stored charge that holds the key of an item the device sends again."""


def test_a_charge_the_key_refuses_adds_to_no_sum(bill: Bill) -> None:
    outbox = bill.meter.outbox
    bill.platform()
    bill.add_prices()
    session = bill.meter.session("platform")[1]
    bill.execute(TAKEN, new_id(), bill.device.id, 1, bill.hub.clock(), session)
    outbox.ok(_held(bill, 1, session), _held(bill, 2, session))
    [(amount, held)] = bill.rows("SELECT amount_micro_usd, quantity FROM hub.charge_daily")
    assert (len(bill.charges()), held) == (2, 5000)
    assert bill.pending() == amount == bill.charges()[-1][1]
    assert bill.rows("SELECT amount_micro_usd, quantity FROM hub.charge_person_daily") == [(amount, 5000)]


ALERT = {"alert": "vm_budget_exceeded", "value": 2}


def _tokens(bill: Bill, seq: int, session: str, ago: timedelta = timedelta(0), **fields: Any) -> Json:
    """A `usage` item of platform access whose request ended `ago`."""
    body = {**usage_body(session, input_tokens=1000 + seq), "model": FLASH, "access_origin": "platform"}
    return item(seq, "usage", {**body, "at": format_time(bill.hub.clock() - ago), **fields})


def test_a_push_stores_the_tokens_its_items_charged_one_by_one(bill: Bill) -> None:
    """Over two prices, two exchange rates, a time before the first price and every kind of person, beside charges of
    runtime, whose rows of the day and of the person are others."""
    outbox, scene = bill.meter.outbox, bill.scene
    bill.platform()
    task, first = bill.meter.session("platform")
    _other, second = bill.meter.session("platform")
    created = bill.hub.clock() - timedelta(days=4)
    bill.execute("UPDATE hub.session SET created_at = %s", created)
    scene.append(scene.writer, scene.prompt(scene.writer, task))
    now = bill.hub.clock()
    bill.add_prices(price_list(), now - timedelta(days=2), version=1)
    dearer = price_list()
    dearer["tokens"]["factors"] = dict.fromkeys(dearer["tokens"]["factors"], 3)
    bill.add_prices(dearer, now - timedelta(minutes=2), version=2)
    bill.set_rate((now - timedelta(days=2)).date().isoformat(), 88_120_000)
    bill.set_rate(now.date().isoformat(), 91_000_000)
    writer, stranger = scene.writer.id, scene.stranger.id
    items = [
        _tokens(bill, 1, second),
        _tokens(bill, 2, first, triggered_by=writer),
        _tokens(bill, 3, first, triggered_by=stranger),  # wrote no prompt
        _tokens(bill, 4, second, triggered_by=writer),  # wrote none of this task
        _tokens(bill, 5, first, timedelta(minutes=5), triggered_by=writer),  # the first price, read again for it
        _held(bill, 6, first, triggered_by=writer),
        _tokens(bill, 7, first, timedelta(days=1)),  # the first exchange rate
        _tokens(bill, 8, second, timedelta(days=3)),  # before the first price: free
        _tokens(bill, 9, first, access_origin="own"),
        _tokens(bill, 10, first, timedelta(minutes=2), triggered_by=writer),  # as the second price begins
    ]
    root = bill.hub.config.platform_root_key
    with bill.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        for found in items:
            raw = [RawItem.model_validate(found)]
            process.process(connection, UUID(bill.device.id), raw, now=now, root_key=root)
        wanted = _stored(connection)
    outbox.ok(*items)
    with bill.hub.pool.connection() as connection:
        stored = _stored(connection)
    assert stored == wanted
    versions = {row[5]: row[10] for row in stored["charge"]}
    assert versions == {1: 2, 2: 2, 3: 2, 4: 2, 5: 1, 6: 2, 7: 1, 10: 2}
    assert [row[5] for row in stored["charge"] if row[16] is not None] == [2, 5, 6, 10]
    assert len({row[12] for row in stored["charge"]}) == 2  # two exchange rates, and none is missing
    counted = bill.rows("SELECT kind, sum(quantity)::bigint FROM hub.charge_daily GROUP BY 1 ORDER BY 1")
    persons = bill.rows("SELECT kind, sum(quantity)::bigint FROM hub.charge_person_daily GROUP BY 1 ORDER BY 1")
    tokens = [json.loads(row[11]) for row in stored["charge"] if row[7] == "tokens"]
    names = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
    assert counted == persons == [("runtime", 5000), ("tokens", sum(one[name] for one in tokens for name in names))]


def test_charged_tokens_share_a_part_with_events_and_reports(
    bill: Bill, sent: Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A push that alternates between events, reports and charged tokens is one part, and what the charges read is
    read once: the statements grow only by those every `usage` item has."""
    outbox = bill.meter.outbox
    timer = Timer(outbox.hub.app.middleware_stack)
    monkeypatch.setattr(outbox.hub.app, "middleware_stack", timer)
    bill.platform()
    bill.add_prices()
    session = bill.meter.session("platform")[1]
    outbox.ok(outbox.output(1, session), _tokens(bill, 2, session))
    seq, found = 2, {}
    for origin in ("own", "platform"):
        for pairs in (10, 30):
            items = [outbox.audit(seq + 1, "runner.alert", ALERT, target_kind="device")]
            seq += 1
            for _ in range(pairs):
                items += [
                    outbox.output(seq + 1, session),
                    _tokens(bill, seq + 2, session, access_origin=origin, triggered_by=bill.scene.writer.id),
                ]
                seq += 2
            sent.runs.clear()
            timer.seen.clear()
            assert {status for _seq, status, _error in outbox.statuses(*items)} == {"ok"}
            took = max(timer.seen) * 1000
            assert sent.runs == [WHOLE]
            assert sent.all.count(charges.WRITE) == (origin == "platform")
            found[origin, pairs] = len(sent.all)
            print(f"{origin}: {pairs} events and {pairs} usage items: {len(sent.all)} statements, {took:.1f} ms")
    own, charged = (found[origin, 30] - found[origin, 10] for origin in ("own", "platform"))
    assert charged == own, found
    assert len([row for row in bill.charges() if row[0] == "tokens"]) == 1 + 10 + 30


@pytest.mark.parametrize("origin", ["own", "platform"])
def test_a_push_at_the_item_limit_runs_a_bounded_number_of_statements(
    bill: Bill, monkeypatch: pytest.MonkeyPatch, origin: str
) -> None:
    """Half events, half `usage` items, as many as a request holds: a part takes `USAGE_MOST` of the latter, the push
    ends after its `PARTS`, and the next pushes store the rest, each item once."""
    outbox = bill.meter.outbox
    timer = Timer(outbox.hub.app.middleware_stack)
    monkeypatch.setattr(outbox.hub.app, "middleware_stack", timer)
    bill.platform()
    bill.add_prices()
    session = bill.meter.session("platform")[1]
    writer = bill.scene.writer.id
    items = []
    for seq in range(1, MAX_ITEMS, 2):
        usage = _tokens(bill, seq + 1, session, access_origin=origin, triggered_by=writer)
        items += [outbox.output(seq, session), usage]
    statements, done = 0, timing.statement_done

    def counted(*args: Any, **options: Any) -> None:
        nonlocal statements
        statements += 1
        done(*args, **options)

    monkeypatch.setattr(timing, "statement_done", counted)
    most = process.PARTS * process.USAGE_MOST
    stored, left = [], items
    while left:
        statements = 0
        timer.seen.clear()
        answer = outbox.ok(*left)
        assert {result["status"] for result in answer["results"]} == {"ok"}
        stored.append(len(answer["results"]))
        took = max(timer.seen) * 1000
        print(f"{origin}: {stored[-1]} of {len(left)} items, {statements} statements, {took:.1f} ms")
        # the parts, the try of one more that is rolled back, and five statements per event with its `usage` item
        assert most < statements <= (process.PARTS + 1) * 40 + 5 * most
        left = [one for one in left if one["origin_seq"] > answer["acked_through"]]
    # a part ends at the `usage` item over the bound, so the first one holds an event more
    assert stored == [2 * most + 1, MAX_ITEMS - 2 * most - 1]
    charged = [row[0] for row in bill.charges()]
    assert charged == ["tokens"] * (MAX_ITEMS // 2 if origin == "platform" else 0)


@pytest.mark.parametrize("events", [False, True], ids=["tokens alone", "beside events"])
def test_two_devices_charge_tokens_of_the_same_persons(bill: Bill, events: bool) -> None:
    """Neither push waits for the other in a circle, whatever the order of its items: both wait for the first person's
    row, or, beside events of one workgroup, one for that row and the other for the scope head the first holds."""
    outbox, scene = bill.meter.outbox, bill.scene
    devices = (bill.device, scene.other_device)
    bill.add_prices()
    nobody = str(UUID(int=0))
    persons = [nobody, scene.writer.id]
    pushes = []
    for device, order in zip(devices, (persons, persons[::-1]), strict=True):
        bill.platform(device)
        task, session = bill.meter.session("platform", device)
        scene.append(scene.writer, scene.prompt(scene.writer, task))
        named = [None if person == nobody else person for person in order]
        outbox.ok(*(_tokens(bill, seq, session, triggered_by=one) for seq, one in enumerate(named, 1)), device=device)
        items = [
            _tokens(bill, 3, session, triggered_by=named[0]),
            _held(bill, 4, session, triggered_by=named[1]),
            _tokens(bill, 5, session, triggered_by=named[1]),
        ]
        if events:
            items.append(outbox.output(6, session, device))
        pushes.append((device, items))
    before = bill.pending()
    pool = bill.hub.pool
    with ThreadPoolExecutor(2) as pushing:
        with pool.connection() as other, other.transaction():
            other.execute("SELECT 1 FROM hub.charge_person_daily WHERE user_id = %s FOR UPDATE", (persons[0],))
            answers = [pushing.submit(outbox.statuses, *found, device=device) for device, found in pushes]
            until_waiting(pool, 2, what="both pushes (for the row or the scope head)")
        assert [status for answer in answers for _seq, status, _error in answer.result(30)] == ["ok"] * (6 + 2 * events)
    assert bill.pending() > before
    assert bill.rows("SELECT sum(amount_micro_usd) FROM hub.charge_person_daily") == [(bill.pending(),)]
    assert bill.rows("SELECT sum(amount_micro_usd) FROM hub.charge_daily") == [(bill.pending(),)]
