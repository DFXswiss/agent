"""U-HUB-outbox-runtime (rule E-87, ADR-1191): the `runtime` items of a push read once per push and write their
consumption together at its end (`agent_hub.outbox.runtime`, `agent_hub.consumption.outbox.write`).

- The stored rows are those of before: the statements every item ran on its own until this change (`_one_by_one`, their
  text and their order kept here) and the push write the same `reservation_counter`, `cost_hour` and
  `unheld_cost_hour`, also for items that hit the same key, an interval over two hours and a price change.
- The statements under the scope head do not grow with the items.
- A refused item leaves nothing; a row the database refuses rejects its item alone.
- The rows are written after the audit lock is taken.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.billing.outbox import book_runtime
from agent_hub.consumption import outbox as consumption
from agent_hub.consumption import prices, unheld
from agent_hub.costs import record
from agent_hub.costs.periods import hour_of
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.events import store
from agent_hub.http import timing
from agent_hub.macbooking.outbox import mac_runtime
from agent_hub.outbox import process, routes, runtime
from agent_hub.outbox.bodies import RawItem, RuntimeBody
from agent_hub.outbox.chains import chains
from tests.platform.hub.events.support import Json
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import Outbox, item
from tests.platform.hub.outbox.test_early_items import Runtime, held

TABLES = {
    "reservation_counter": "session_id::text, vm_id, vm_kind, resource, price_id, quantity",
    "cost_hour": "hour, session_id::text, task_id::text, org_id::text, wg_id::text, source, model_id, price_id,"
    " quantity, value_micro_usd, spread",
    "unheld_cost_hour": "hour, device_id::text, bearer_kind, bearer_id, org_id::text, wg_id::text, vm_id, vm_kind,"
    " vm_class, resource, price_id, quantity",
}
LOCKED_STATEMENTS = 14
"""The most statements a push of events and `runtime` items runs from the lock of its scope heads to its commit,
whatever the number of the items (10 measured; before this change 15 for every item)."""


def _stored(connection: Any) -> dict[str, list[tuple[Any, ...]]]:
    return {
        table: connection.execute(f"SELECT {columns} FROM hub.{table} ORDER BY {columns}").fetchall()
        for table, columns in TABLES.items()
    }


PERIODS = (
    "(SELECT id, valid_from FROM hub.market_price WHERE resource = %(r)s AND valid_from <= %(s)s"
    " ORDER BY valid_from DESC LIMIT 1)"
    " UNION ALL (SELECT id, valid_from FROM hub.market_price WHERE resource = %(r)s AND valid_from > %(s)s"
    " AND valid_from < %(e)s ORDER BY valid_from)"
)
COUNTER = (
    "INSERT INTO hub.reservation_counter (session_id, vm_id, vm_kind, resource, price_id, quantity)"
    " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (session_id, vm_id, resource, price_id)"
    " DO UPDATE SET quantity = hub.reservation_counter.quantity + EXCLUDED.quantity"
)
UNHELD = (
    "INSERT INTO hub.unheld_cost_hour (hour, device_id, bearer_kind, bearer_id, org_id, wg_id, vm_id, vm_kind,"
    " vm_class, resource, price_id, quantity) VALUES (%s, %s, %s, %s, (SELECT org_id FROM hub.wg WHERE id = %s),"
    " %s, %s, %s, (SELECT vm_class FROM hub.device WHERE id = %s), %s, %s, %s)"
    " ON CONFLICT (hour, device_id, bearer_kind, bearer_id, vm_id, resource, price_id)"
    " DO UPDATE SET quantity = hub.unheld_cost_hour.quantity + EXCLUDED.quantity"
)


def _periods(connection: Any, resource: str, start: datetime, end: datetime) -> list[tuple[int, datetime, datetime]]:
    found: list[tuple[int, datetime, datetime]] = []
    current, since = 0, start
    for price_id, valid_from in connection.execute(PERIODS, {"r": resource, "s": start, "e": end}).fetchall():
        if valid_from > since:
            found.append((current, since, valid_from))
            since = valid_from
        current = int(price_id)
    return [*found, (current, since, end)]


def _one_by_one(connection: Any, device: str, vm_class: str | None, body: RuntimeBody) -> None:
    """What the handler of a `runtime` item wrote before this change, statement by statement."""
    start, end = parse_time(body.from_), parse_time(body.to)
    rows = [("held", 0, body.runtime_ms, start, end)]
    for resource, amount in consumption.capacity(body, vm_class).items():
        periods = _periods(connection, resource, start, end)
        for (price, share), (_id, begin, until) in zip(prices.shares(body.runtime_ms, periods), periods, strict=True):
            rows.append((resource, price, amount * share, begin, until))
    for resource, price, quantity, begin, until in rows:
        hours = record.hours(begin, until)
        parts = [
            (hour_of(at), part)
            for (_none, part), (_zero, at, _until) in zip(prices.shares(quantity, hours), hours, strict=True)
        ]
        if body.bearer_kind == "session" and quantity > 0:
            session = body.bearer_id
            connection.execute(COUNTER, (session, body.vm_id, body.vm_kind, resource, price, quantity))
            for hour, part in parts:
                record.add(connection, session, hour, resource, part, price_id=price)
        elif body.bearer_kind != "session":
            for hour, part in parts:
                if part > 0:
                    bearer = (body.bearer_kind, body.bearer_id, body.wg_id, body.wg_id)
                    vm = (body.vm_id, body.vm_kind, device)
                    connection.execute(UNHELD, (hour, device, *bearer, *vm, resource, price, part))


def _items(outbox: Outbox, sessions: list[str], begun: int = 0) -> list[Json]:
    """Items of every bearer and VM kind: two of one key, one key named with two VM kinds, an interval over a whole
    hour and a price change, and one of a single millisecond."""
    now = outbox.hub.clock()
    long: Json = {"from": format_time(now - timedelta(minutes=50)), "to": format_time(now), "runtime_ms": 1_234_567}
    short: Json = {"from": format_time(now - timedelta(seconds=5)), "to": format_time(now), "runtime_ms": 5_000}
    size: Json = {"cpus": 4, "memory_mib": 8192, "disk_gib": 60}
    first, second = ({"session_id": session} for session in sessions)
    workgroup = {"bearer_kind": "workgroup", "wg_id": outbox.desk.wg, "vm_id": "vm-0000d001", "vm_kind": "session"}
    pool = {"bearer_kind": "device", "device_id": outbox.device.id, "vm_id": "wvm-0000d002", "vm_kind": "work"}
    mac = {"vm_id": "mac-0000d003", "vm_kind": "mac", "size": "mac"}
    bodies: list[Json] = [
        {**long, **size, **first, "vm_id": "vm-0000d004", "vm_kind": "session"},
        {**short, **size, **second, "vm_id": "wvm-0000d005", "vm_kind": "work"},
        {**short, **size, **first, "vm_id": "vm-0000d004", "vm_kind": "session"},  # the key of the first item
        {**long, **size, **workgroup},
        {**short, "size": "large", **second, "vm_id": "wvm-0000d005", "vm_kind": "ci"},  # another kind, the same key
        {**short, **size, **workgroup},
        {**long, "cpus": 2, **pool},
        {**short, **second, **mac},
        {**long, "bearer_kind": "mac", "mac_id": mac["vm_id"], **mac},
        {**short, **size, **first, "vm_id": "vm-0000d004", "vm_kind": "session", "runtime_ms": 1},
    ]
    return [item(seq, "runtime", body) for seq, body in enumerate(bodies, start=begun + 1)]


@pytest.fixture
def priced(outbox: Outbox) -> Outbox:
    """Prices in force before every interval, a second one inside the long ones and one after them."""
    now = outbox.hub.clock()
    source = {"provider": "Example Cloud", "product": "VM", "region": "Test", "url": "https://cloud.example/pricing"}
    starts = [("vcpu", 120), ("vcpu", 20), ("memory", 120), ("memory", 49), ("mac", 30), ("vcpu", -60)]
    with outbox.hub.pool.connection() as connection, connection.transaction():
        for resource, minutes in starts:
            start = now - timedelta(minutes=minutes, microseconds=7)
            prices.add(connection, prices.checked(resource, "0.03", source, "2026-11-20", start), start)
    return outbox


def _sessions(outbox: Outbox) -> list[str]:
    return [outbox.session()[1] for _ in range(2)]


@pytest.mark.parametrize("vm_class", ["M6", "M5", None])
def test_a_push_stores_the_rows_its_items_stored_one_by_one(priced: Outbox, vm_class: str | None) -> None:
    outbox, device = priced, priced.device.id
    outbox.desk.execute("UPDATE hub.device SET vm_class = %s WHERE id = %s", vm_class, device)
    sessions = _sessions(outbox)
    for begun in (0, 10):  # into empty tables, then into the rows of the first push
        outbox.hub.clock.advance(0.3)
        items = _items(outbox, sessions, begun)
        wanted: list[dict[str, list[tuple[Any, ...]]]] = []
        for apart in (False, True):
            with outbox.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
                if apart:  # the push itself, a part of its own for each item
                    root = outbox.hub.config.platform_root_key
                    now = outbox.hub.clock()
                    for found in items:
                        raw = [RawItem.model_validate(found)]
                        process.process(connection, UUID(device), raw, now=now, root_key=root)
                else:
                    for found in items:
                        _one_by_one(connection, device, vm_class, RuntimeBody.model_validate(found["body"]))
                wanted.append(_stored(connection))
        response = outbox.push(*items, pace=False)
        assert {result["status"] for result in response.json()["results"]} == {"ok"}, response.text
        with outbox.hub.pool.connection() as connection:
            stored = _stored(connection)
        assert stored == wanted[0]
        assert stored == wanted[1]
        assert all(stored.values())
    assert len({row[0] for row in stored["cost_hour"]}) == 2  # two UTC hours
    assert len({row[4] for row in stored["reservation_counter"] if row[3] == "vcpu"}) == 2  # two prices


class Under:
    """The statements of the pushes after the call that locked their scope heads, and all of them in their order."""

    def __init__(self) -> None:
        self.all: list[str] = []
        self.locked: int | None = None

    def under(self) -> list[str]:
        assert self.locked is not None
        return self.all[self.locked :]


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch) -> Under:
    found = Under()
    lock_heads, done, original = store._lock_heads, timing.statement_done, process.process
    send_events = store.send_events

    def begun(*args: Any, **kwargs: Any) -> Any:
        found.all, found.locked = [], None
        return original(*args, **kwargs)

    def locked(*args: Any, **kwargs: Any) -> Any:
        found.locked = len(found.all)
        return lock_heads(*args, **kwargs)

    def sent(*args: Any, **kwargs: Any) -> Any:
        found.locked = len(found.all)
        return send_events(*args, **kwargs)

    def counted(query: Any, seconds: float, **options: Any) -> None:
        done(query, seconds, **options)
        if found.all[-1:] != ["COMMIT"]:  # what follows the commit holds no lock
            fixed = options.get("fixed")
            text = timing.command_shape(query).text if options.get("command") else timing.query_text(query)
            found.all.append(fixed.text if fixed is not None else text)

    monkeypatch.setattr(routes, "process", begun)
    monkeypatch.setattr(store, "_lock_heads", locked)
    monkeypatch.setattr(process, "send_events", sent)
    monkeypatch.setattr(timing, "statement_done", counted)
    return found


def test_the_statements_under_the_scope_head_do_not_grow_with_the_runtime_items(outbox: Outbox, ran: Under) -> None:
    sessions = _sessions(outbox)
    made, seq, found = Runtime(outbox), 0, {}
    outbox.ok(outbox.output(1, sessions[0]))
    seq = 1
    for vms in (1, 4, 40):
        items = [outbox.output(seq + 1, sessions[0])]
        items += [made(seq + 2 + vm, sessions[vm % 2], vm_id=f"vm-0000f0{vm:02x}", cpus=2) for vm in range(vms)]
        seq += len(items)
        assert {status for _seq, status, _error in outbox.statuses(*items)} == {"ok"}
        found[vms] = ran.under()
        for text in (consumption.UPSERT, record.UPSERT_RESERVED):
            assert found[vms].count(text) == 1
        assert unheld.UPSERT not in found[vms]
        # read once per push, before the scope head is taken
        assert runtime.SESSIONS not in found[vms]
        assert (ran.all.count(runtime.SESSIONS), ran.all.count(prices.MARKET)) == (1, 1)
    print(f"statements under the scope head with 1, 4 and 40 runtime items: {[len(found[vms]) for vms in found]}")
    assert found[1] == found[4] == found[40]
    assert len(found[40]) <= LOCKED_STATEMENTS, found[40]


def test_a_refused_item_leaves_no_row_and_the_audit_lock_comes_before_the_rows(outbox: Outbox, ran: Under) -> None:
    session, other = _sessions(outbox)
    made = Runtime(outbox)
    too_long = made(3, session, 5_000)
    too_long["body"]["runtime_ms"] = 5_001
    foreign = made(4, session)
    del foreign["body"]["session_id"]
    foreign["body"].update(bearer_kind="workgroup", wg_id=new_id())
    items = [made(1, session), made(2, new_id()), too_long, foreign, made(5, other)]
    assert outbox.statuses(*items) == [
        (1, "ok", None),
        (2, "rejected", "not_found"),
        (3, "rejected", "request_invalid"),
        (4, "rejected", "forbidden"),
        (5, "ok", None),
    ]
    assert (held(outbox, session), held(outbox, other)) == (5_000, 5_000)
    assert outbox.desk.rows("SELECT count(*) FROM hub.unheld_cost_hour") == [(0,)]
    assert [detail["code"] for detail in outbox.rejected_audit()] == ["not_found", "request_invalid", "forbidden"]
    audit = next(at for at, text in enumerate(ran.all) if "pg_advisory_xact_lock" in text)
    assert audit < ran.all.index(consumption.UPSERT) < ran.all.index(record.UPSERT_RESERVED)


def test_a_push_of_only_refused_runtime_items_writes_no_consumption(outbox: Outbox, ran: Under) -> None:
    impossible = Runtime(outbox)(1, new_id())
    assert outbox.statuses(impossible) == [(1, "rejected", "not_found")]
    assert consumption.UPSERT not in ran.all


def test_a_row_the_database_refuses_rejects_its_item_alone(outbox: Outbox, monkeypatch: pytest.MonkeyPatch) -> None:
    session, other = _sessions(outbox)
    full = 2**63 - 1 - 7_000  # room for one item of 5 s, not for two
    outbox.desk.execute(
        "INSERT INTO hub.reservation_counter (session_id, vm_id, vm_kind, resource, price_id, quantity)"
        " VALUES (%s, 'vm-0000e001', 'session', 'held', 0, %s)",
        session,
        full,
    )
    runs: list[tuple[bool, int | None, tuple[int, ...]]] = []
    original = process.process

    def counted(*args: Any, **kwargs: Any) -> Any:
        runs.append((kwargs["apart"], kwargs["limit"], kwargs["refused"]))
        return original(*args, **kwargs)

    monkeypatch.setattr(routes, "process", counted)
    made = Runtime(outbox)
    items = [made(1, session), outbox.output(2, session), made(3, session), made(4, other)]
    assert outbox.statuses(*items) == [
        (1, "ok", None),
        (2, "ok", None),
        (3, "rejected", "request_invalid"),
        (4, "ok", None),
    ]
    # four parts, each tried with all that is left first: the first item; the event; the item at fault, with the last
    # one, alone and then refused; the last one
    whole, apart = (False, None, ()), (True, None, ())
    assert runs == [whole, apart, whole, apart, whole, (False, 1, ()), (False, 1, (3,)), whole]
    assert (held(outbox, session), held(outbox, other)) == (full + 5_000, 5_000)
    # the refused item left nothing in the hour rows either
    hours = "SELECT sum(quantity) FROM hub.cost_hour WHERE session_id = %s AND source = 'held'"
    assert outbox.desk.rows(hours, session) == [(5_000,)]
    assert outbox.desk.rows("SELECT count(*) FROM hub.event WHERE origin_seq = 2") == [(1,)]
    # the next push takes all it can again
    assert outbox.statuses(made(5, other)) == [(5, "ok", None)]
    assert runs[8:] == [whole]


def test_a_failure_of_the_common_write_fails_the_push(outbox: Outbox, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a refusal of data runs the push again with fewer items; any other failure is the hub's, nothing stored."""
    _task, session = outbox.session()

    def lost(*_args: Any) -> None:
        raise psycopg.OperationalError("lost")

    with monkeypatch.context() as patch:
        patch.setattr(record, "add_reserved", lost)
        assert outbox.push(Runtime(outbox)(1, session)).status_code >= 500
    assert (outbox.position(), held(outbox, session)) == (0, 0)
    assert outbox.statuses(Runtime(outbox)(1, session)) == [(1, "ok", None)]


def test_the_handlers_of_a_runtime_item_are_the_ones_judged_to_need_no_savepoint() -> None:
    """`agent_hub.outbox.runtime._quiet` says which items run no statement of their own: it knows these handlers."""
    assert chains()["runtime"] == (book_runtime, consumption.record_reservation, mac_runtime)


def test_an_interval_with_an_impossible_date_is_left_to_its_item(outbox: Outbox) -> None:
    body = Runtime(outbox)(1, new_id())["body"]
    good = RuntimeBody.model_validate(body)
    assert runtime._interval(good) == (parse_time(body["from"]), parse_time(body["to"]))
    body["from"] = "2026-02-31T00:00:00.000Z"
    assert runtime._interval(RuntimeBody.model_validate(body)) == ()
    # no price is read for a push without a real interval; the item is refused for its unknown session
    assert outbox.statuses(item(1, "runtime", body)) == [(1, "rejected", "not_found")]


@pytest.mark.parametrize(
    ("field", "vm"),
    [("from", {}), ("to", {}), ("from", {"vm_id": "mac-0000e002", "vm_kind": "mac", "size": "mac"})],
    ids=["from", "to", "from of a Mac"],
)
def test_a_runtime_item_with_an_impossible_date_is_refused_alone(outbox: Outbox, field: str, vm: Json) -> None:
    """The form of the time is right and its date does not exist, which only the handler sees. Before, the error of a
    known session's item was none of the refusals, so the push failed, and every retry with it."""
    session = outbox.session()[1]
    made = Runtime(outbox)
    impossible = made(2, session, **vm)
    impossible["body"][field] = "2026-02-31T00:00:00.000Z"
    items = [made(1, session), impossible, made(3, session)]
    assert outbox.statuses(*items) == [(1, "ok", None), (2, "rejected", "request_invalid"), (3, "ok", None)]
    assert held(outbox, session) == 10_000
    assert outbox.rejected_audit() == [{"origin_seq": 2, "item_kind": "runtime", "code": "request_invalid"}]
    assert outbox.statuses(*items) == [(seq, "replayed", None) for seq in (1, 2, 3)]
    assert held(outbox, session) == 10_000
