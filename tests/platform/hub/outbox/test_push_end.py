"""U-HUB-outbox-push-end (ADR-1191): the end of a push goes out in one pipeline (`agent_hub.outbox.process._book`) -
the receipts with the stream position, the audit rows of the rejected items and the rows the `usage` and `runtime` items
left for it (`ItemContext.together`).

- The stored rows are those the items wrote one by one, also for items of one key.
- Each row is written once, in one order of the writers whatever the order of the items, and the end waits
  for the server once.
- What the server refuses inside the pipeline is answered as before: a value it refuses as data rejects the item at
  fault alone, a deadlock runs the push once more, any other failure fails the push and stores nothing.
- A `usage` or `run_usage` item whose date does not exist is refused alone.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.billing.outbox import measured
from agent_hub.central import runs
from agent_hub.consumption import outbox as consumption
from agent_hub.costs import record
from agent_hub.errors import HubError
from agent_hub.http import timing
from agent_hub.models import limits
from agent_hub.outbox import process, routes
from agent_hub.outbox.base import session_facts
from agent_hub.outbox.bodies import ITEM_KINDS, RawItem
from agent_hub.subscriptions import tokens
from agent_hub.usage import outbox as usage
from tests.platform.hub.events.support import Json
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import DELTA, NOT_CONTRACT, Outbox, item, new_vm
from tests.platform.hub.outbox.test_early_items import Runtime, held, metrics

TABLES = ("usage_counter", "usage_model_counter", "cost_hour", "usage_daily", "token_usage", "reservation_counter")
WRITES = (consumption.UPSERT, record.UPSERT_RESERVED, tokens.UPSERT, usage.UPSERT_COUNTER, usage.UPSERT_MODEL_COUNTER,
          record.UPSERT, usage.UPSERT_DAILY)  # fmt: skip
"""The statements of the common rows in the order a push runs them: by their writers' names, each writer's own order."""
FULL = 2**63 - 1 - 5
"""A counter with room for five more."""
WHOLE: tuple[int | None, tuple[int, ...]] = (None, ())
"""A run of `process` that takes what it can (`Sent.runs`)."""
HOLD_AUDIT = "SELECT pg_advisory_xact_lock(%s)"
COUNTERS_FREE = "SELECT 1 FROM hub.usage_counter WHERE session_id = ANY(%s::uuid[]) FOR UPDATE NOWAIT"


def _stored(connection: Any) -> dict[str, list[str]]:
    return {
        table: [row[0] for row in connection.execute(f"SELECT t::text FROM hub.{table} t ORDER BY 1").fetchall()]
        for table in TABLES
    }


def _used(outbox: Outbox, seq: int, session: str, model: str | None = None, **fields: Any) -> Json:
    """A `usage` item that names a model and further fields of the body."""
    found = outbox.usage(seq, session, requests=seq, input_tokens=100 * seq, cost_micro_usd=7 * seq)
    found["body"].update(fields if model is None else {"model": model, **fields})
    return found


class Sent:
    """The statements of the pushes by their text, in the order they were sent, and the runs of `process`: the most new
    items of each and the items it rejects."""

    def __init__(self) -> None:
        self.all: list[str] = []
        self.runs: list[tuple[int | None, tuple[int, ...]]] = []

    def common(self) -> list[str]:
        """The common rows' statements in their order, each repetition once."""
        found = [text for text in self.all if text in WRITES]
        return [text for at, text in enumerate(found) if at == 0 or found[at - 1] != text]


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> Sent:
    found, done, original = Sent(), timing.statement_done, process.process

    def counted(query: Any, seconds: float, **options: Any) -> None:
        done(query, seconds, **options)
        owner = timing.CURRENT.get()
        if owner is not None and owner.route == "/v1/device/outbox":
            fixed = options.get("fixed")
            found.all.append(fixed.text if fixed is not None else str(query))

    def run(*args: Any, **kwargs: Any) -> Any:
        found.all.clear()
        found.runs.append((kwargs["limit"], kwargs["refused"]))
        return original(*args, **kwargs)

    monkeypatch.setattr(timing, "statement_done", counted)
    monkeypatch.setattr(routes, "process", run)
    return found


def test_a_push_stores_the_rows_its_usage_items_stored_one_by_one(outbox: Outbox) -> None:
    first, second = (outbox.session()[1] for _ in range(2))
    for begun in (0, 6):  # into empty tables, then into the rows of the first push
        outbox.hub.clock.advance(0.3)
        at = outbox.now(-3000)  # another slot, often another hour
        items = [
            _used(outbox, begun + 1, second),
            _used(outbox, begun + 2, first, "m-2"),
            _used(outbox, begun + 3, first, "m-1", context_used_tokens=5, last_provider="other"),
            _used(outbox, begun + 4, first, "m-2", at=at),
            _used(outbox, begun + 5, second, cost_basis="list_price", context_used_tokens=9),
            _used(outbox, begun + 6, first, "m-2", cost_basis="list_price"),  # the key and the latest values of `first`
        ]
        with outbox.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
            raw = [RawItem.model_validate(found) for found in items]
            root = outbox.hub.config.platform_root_key
            for one in raw:  # a part of its own for each item
                process.process(connection, UUID(outbox.device.id), [one], now=outbox.hub.clock(), root_key=root)
            wanted = _stored(connection)
        response = outbox.push(*items, pace=False)
        assert {result["status"] for result in response.json()["results"]} == {"ok"}, response.text
        with outbox.hub.pool.connection() as connection:
            stored = _stored(connection)
        assert stored == wanted
        assert all(rows for table, rows in stored.items() if table != "reservation_counter")
    counters = outbox.desk.rows("SELECT context_used_tokens, requests FROM hub.usage_counter ORDER BY 1")
    assert counters == [(9, 1 + 5 + 7 + 11), (1000, 2 + 3 + 4 + 6 + 8 + 9 + 10 + 12)]


def test_the_end_of_a_push_waits_once_and_writes_each_row_once_in_one_order(outbox: Outbox, sent: Sent) -> None:
    session = outbox.session()[1]
    made = Runtime(outbox)
    outbox.ok(outbox.usage(1, session))
    orders = []
    for seq, kinds in ((2, "uurru"), (7, "rruuu")):  # the same items, the kinds in another order
        items = [outbox.usage(seq + at, session) if kind == "u" else made(seq + at, session)
                 for at, kind in enumerate(kinds)]  # fmt: skip
        outbox.ok(*items)
        orders.append(sent.common())
        for text in WRITES:
            assert sent.all.count(text) <= 1, text  # three items of one key are one row
        end = sent.all[sent.all.index(process.RECEIPTS) :]
        assert end.count(timing.PIPELINE_WAIT) == 1, end
        assert end.index(timing.PIPELINE_WAIT) > max(end.index(text) for text in orders[-1])
    assert orders[0] == orders[1]
    assert orders[0] == [text for text in WRITES if text in orders[0]]
    assert {usage.UPSERT_COUNTER, consumption.UPSERT, record.UPSERT_RESERVED, tokens.UPSERT} <= set(orders[0])


def test_a_push_without_rejections_and_common_rows_opens_no_pipeline(outbox: Outbox, sent: Sent) -> None:
    session = outbox.session()[1]
    outbox.ok(metrics(1, outbox, session))  # no event: a push with one takes its scope heads in the pipeline
    receipts = sent.all.index(process.RECEIPTS)
    push = sent.all[: sent.all.index("COMMIT", receipts)]  # behind it the write log's row takes the lock in one of its own
    # the two writes of the `metrics` item share one; the bookkeeping behind them runs without
    assert push.count(timing.PIPELINE_WAIT) == 1
    assert push.index(timing.PIPELINE_WAIT) < receipts


@pytest.mark.parametrize("table", ["usage_counter", "token_usage"])
def test_a_value_the_database_refuses_in_the_pipeline_rejects_its_item_alone(
    outbox: Outbox, sent: Sent, table: str
) -> None:
    session, other = (outbox.session()[1] for _ in range(2))
    outbox.ok(outbox.usage(1, session))
    outbox.desk.execute(f"UPDATE hub.{table} SET requests = {FULL} WHERE session_id = %s", session)
    sent.runs.clear()
    items = [
        outbox.usage(2, session, requests=4),
        outbox.usage(3, session, requests=4),  # no room for this one
        outbox.usage(4, new_id()),
        outbox.usage(5, other, requests=3),
    ]
    assert outbox.statuses(*items) == [
        (2, "ok", None),
        (3, "rejected", "request_invalid"),
        (4, "rejected", "not_found"),
        (5, "ok", None),
    ]
    # three parts: four items, two, item 2 alone; the three behind it, item 3 alone and refused; the last two. Each
    # part holds item 4, which its handler refuses: it runs once without savepoints and then again with them (#5136)
    assert sent.runs == [WHOLE, WHOLE, (2, ()), (1, ()), WHOLE, WHOLE, (1, ()), (1, (3,)), WHOLE, WHOLE]
    assert outbox.desk.rows(f"SELECT requests FROM hub.{table} WHERE session_id = %s", session) == [(FULL + 4,)]
    # the rejected item left nothing in the other tables either, and each rejection its one audit row
    assert outbox.desk.rows("SELECT requests FROM hub.usage_counter WHERE session_id = %s", other) == [(3,)]
    assert [detail["origin_seq"] for detail in outbox.rejected_audit()] == [3, 4]
    assert outbox.position() == 5


def test_items_the_push_holds_twice_or_stored_before_are_answered_beside_a_refused_value(outbox: Outbox) -> None:
    good, full = _full(outbox)
    refused = outbox.usage(4, full, requests=6)
    items = [outbox.usage(2, full), outbox.usage(3, good), outbox.usage(3, good), refused, refused]
    items[1]["body"]["delta"] = items[2]["body"]["delta"] = {**DELTA, "requests": 2}
    assert outbox.statuses(*items) == [
        (2, "replayed", None),
        (3, "ok", None),
        (3, "replayed", None),
        (4, "rejected", "request_invalid"),
        (4, "replayed", None),
    ]
    assert _requests(outbox, good) == 1 + 2
    assert _requests(outbox, full) == FULL
    assert [detail["origin_seq"] for detail in outbox.rejected_audit()] == [4]


def test_one_refused_value_among_many_items_rejects_its_item_alone(outbox: Outbox) -> None:
    """The push ends, and the runner's next pushes, if it takes any, store what it left."""
    good, full = _full(outbox)
    many, bad = 40, 25
    items = [outbox.usage(seq, full, requests=6) if seq == bad else outbox.usage(seq, good)
             for seq in range(3, 3 + many)]  # fmt: skip
    answers: list[tuple[int, str, str | None]] = []
    pushes = 0
    while len(answers) < many:
        begun = time.perf_counter()
        found = outbox.statuses(*items[len(answers) :])
        print(f"\nrefused-among-many items={many - len(answers)} answered={len(found)}"
              f" request_ms={(time.perf_counter() - begun) * 1000:.1f}")  # fmt: skip
        assert found, "a push stored nothing"
        answers += found
        pushes += 1
    assert pushes <= 2
    assert answers == [
        (seq, "rejected", "request_invalid") if seq == bad else (seq, "ok", None) for seq in range(3, 3 + many)
    ]
    assert _requests(outbox, good) == 1 + many - 1
    assert _requests(outbox, full) == FULL
    assert outbox.rejected_audit() == [{"origin_seq": bad, "item_kind": "usage", "code": "request_invalid"}]


def test_a_push_that_ends_before_the_refused_item_is_continued_by_the_next_one(
    outbox: Outbox, sent: Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refused item is the last but one of forty: the four parts of the first push store 20, 10, 5 and 2 items. The
    runner pushes the rest from the acknowledged item on; nothing is lost, and nothing counts twice. Parts of `usage`
    items alone are quiet, and eight of them would store all forty, so here they count among the four."""
    monkeypatch.setattr(routes, "QUIET_PARTS", 0)
    good, full = _full(outbox)
    last, bad = 42, 41
    items = [outbox.usage(seq, full, requests=6) if seq == bad else outbox.usage(seq, good)
             for seq in range(3, last + 1)]  # fmt: skip
    sent.runs.clear()
    first = outbox.ok(*items)
    assert first == {
        "acked_through": 39,
        "results": [{"origin_seq": seq, "status": "ok"} for seq in range(3, 40)],
    }
    assert sent.runs == [WHOLE, (20, ()), WHOLE, (10, ()), WHOLE, (5, ()), WHOLE, (2, ())]
    assert (outbox.position(), _requests(outbox, good), outbox.rejected_audit()) == (39, 1 + 37, [])
    rest = items[first["acked_through"] - 2 :]
    assert outbox.statuses(*rest) == [(40, "ok", None), (bad, "rejected", "request_invalid"), (last, "ok", None)]

    def stored() -> tuple[Any, ...]:
        return outbox.position(), outbox.receipts(), _requests(outbox, good), _requests(outbox, full)

    receipts = [
        (seq, "usage", "rejected", "request_invalid") if seq == bad else (seq, "usage", "ok", None)
        for seq in range(1, last + 1)
    ]
    assert stored() == (last, receipts, 1 + 39, FULL)
    rejected = [{"origin_seq": bad, "item_kind": "usage", "code": "request_invalid"}]
    assert outbox.rejected_audit() == rejected
    # a late copy of the whole push changes nothing
    assert outbox.statuses(*items) == [(seq, "replayed", None) for seq in range(3, last + 1)]
    assert stored() == (last, receipts, 1 + 39, FULL)
    assert outbox.rejected_audit() == rejected


def _full(outbox: Outbox) -> tuple[str, str]:
    """Two sessions with a counter row, pushed as items 1 and 2; the second one's has room for five more requests."""
    good, full = (outbox.session()[1] for _ in range(2))
    outbox.ok(outbox.usage(1, good), outbox.usage(2, full))
    outbox.desk.execute(f"UPDATE hub.usage_counter SET requests = {FULL} WHERE session_id = %s", full)
    return good, full


def _requests(outbox: Outbox, session: str) -> int:
    return int(outbox.desk.rows("SELECT requests FROM hub.usage_counter WHERE session_id = %s", session)[0][0])


def _first(outbox: Outbox, kind: str, session: str) -> tuple[list[Json], tuple[str, str]]:
    """What a push begins with, from the device's next number on, and the row its handler locks (table and ID):
    nothing for `usage`, else an item whose handler locks a row other writers lock before the audit lock - the VM's
    (`agent_hub.vmswitch.service`) or the owner's principal (`agent_hub.credentials.records.lock_owner`)."""
    if kind == "vm_state":
        vm = new_vm()
        outbox.ok(outbox.vm(3, vm))
        return [outbox.vm(4, vm, "stopped")], ("vm", vm)
    if kind == "access_observation":  # a refusal of the owner's own subscription, by an order made two minutes ago
        [(owner,)] = outbox.desk.rows("SELECT owner_id::text FROM hub.session WHERE id = %s", session)
        outbox.desk.execute(
            "INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, source,"
            " candidates, applied, decided_at) VALUES (%s, %s, 1, %s, %s, 'start', 'subscription', 'own', '[]', true,"
            " %s)",
            new_id(),
            session,
            outbox.desk.org,
            outbox.device.id,
            outbox.now(-120),
        )
        body = {"session_id": session, "seq": 1, "status": "429", "at": outbox.now()}
        return [item(3, kind, body)], ("principal", owner)
    return [], ("", "")


def _mixed(begun: list[Json], good: str, full: str, outbox: Outbox) -> tuple[list[Json], list[tuple[Any, ...]]]:
    """`begun`, an item that writes a counter row, one whose row overflows and one that is refused; their answers."""
    at = begun[0]["origin_seq"] + 1 if begun else 3
    items = [*begun, outbox.usage(at, good), outbox.usage(at + 1, full, requests=6), outbox.usage(at + 2, new_id())]
    return items, [
        *((found["origin_seq"], "ok", None) for found in begun),
        (at, "ok", None),
        (at + 1, "rejected", "request_invalid"),
        (at + 2, "rejected", "not_found"),
    ]


def _before_the_second_run(monkeypatch: pytest.MonkeyPatch, step: Callable[[], Any]) -> None:
    """Call `step` once the push was rolled back, before it runs again."""
    runs: list[int] = []
    original = vars(routes)["process"]  # the one of `sent` where a test has it

    def run(*args: Any, **kwargs: Any) -> Any:
        runs.append(1)
        if len(runs) == 2:
            step()
        return original(*args, **kwargs)

    monkeypatch.setattr(routes, "process", run)


@pytest.mark.parametrize("first", ["usage", "vm_state", "access_observation"])
def test_a_push_run_again_for_a_refused_value_holds_no_counter_row_while_it_waits_for_the_audit_lock(
    outbox: Outbox, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    """Every push takes the audit lock before the common rows. Before, the run after a refused value wrote them item by
    item and took the audit lock for its rejections behind them, so it could deadlock with any other push."""
    good, full = _full(outbox)
    items, wanted = _mixed(_first(outbox, first, good)[0], good, full, outbox)
    answers: list[Any] = []
    pushing = threading.Thread(target=lambda: answers.append(outbox.statuses(*items)))
    with outbox.hub.pool.connection() as other, other.transaction():
        _before_the_second_run(monkeypatch, lambda: other.execute(HOLD_AUDIT, (AUDIT_LOCK,)))
        pushing.start()
        until_waiting(outbox.hub.pool, what="the push (for the audit lock)")
        with outbox.hub.pool.connection() as beside, beside.transaction():
            try:
                free = len(beside.execute(COUNTERS_FREE, ([good, full],)).fetchall())
            except psycopg.errors.LockNotAvailable:
                free = 0
    pushing.join(30)
    assert answers == [wanted]
    assert free == 2, "the push holds a counter row while it waits for the audit lock"
    assert _requests(outbox, full) == FULL


@pytest.mark.parametrize("first", ["vm_state", "access_observation"])
def test_a_push_run_again_for_a_refused_value_waits_for_the_row_of_its_first_item_without_the_audit_lock(
    outbox: Outbox, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    """The writers of a VM's row and of an owner's principal hold that row and then audit, without a second try."""
    good, full = _full(outbox)
    begun, (table, key) = _first(outbox, first, good)
    items, wanted = _mixed(begun, good, full, outbox)
    answers: list[Any] = []
    pushing = threading.Thread(target=lambda: answers.append(outbox.statuses(*items)))
    with outbox.hub.pool.connection() as other, other.transaction():
        hold = f"SELECT 1 FROM hub.{table} WHERE id = %s FOR UPDATE"
        _before_the_second_run(monkeypatch, lambda: other.execute(hold, (key,)))
        pushing.start()
        until_waiting(outbox.hub.pool, what=f"the push (for the row of {table})")
        with outbox.hub.pool.connection() as beside, beside.transaction():
            free = beside.execute("SELECT pg_try_advisory_xact_lock(%s)", (AUDIT_LOCK,)).fetchone()
    pushing.join(30)
    assert answers == [wanted]
    assert free == (True,), f"the push holds the audit lock while it waits for the row of {table}"


def _until_the_row(
    outbox: Outbox, sent: Sent, monkeypatch: pytest.MonkeyPatch, items: list[Json], row: tuple[str, str]
) -> tuple[list[str], int]:
    """Push `items` while another transaction holds the audit lock. Before the second run that one ends and a further
    one holds `row`, until the push has waited for it without the audit lock. The items' statuses and the number of
    the run that waited."""
    table, key = row
    monkeypatch.setattr(limits, "worked", lambda *_args, **_kwargs: new_id())  # it ended the block of an access
    answers: list[Any] = []
    pushing = threading.Thread(target=lambda: answers.append(outbox.push(*items, extensions=NOT_CONTRACT)))
    with outbox.hub.pool.connection() as auditor, outbox.hub.pool.connection() as writer:

        def swap() -> None:
            auditor.commit()
            writer.execute(f"SELECT 1 FROM hub.{table} WHERE id = %s FOR UPDATE", (key,))

        sent.runs.clear()
        _before_the_second_run(monkeypatch, swap)
        auditor.execute(HOLD_AUDIT, (AUDIT_LOCK,))
        pushing.start()
        until_waiting(outbox.hub.pool, what=f"the push (for the row of {table})")
        free = auditor.execute("SELECT pg_try_advisory_xact_lock(%s)", (AUDIT_LOCK,)).fetchone()
        auditor.commit()
        runs_then = len(sent.runs)
        writer.commit()
    pushing.join(30)
    assert answers[0].status_code == 200, answers[0].text
    assert free == (True,), f"the push holds the audit lock while it waits for the row of {table}"
    return [result["status"] for result in answers[0].json()["results"]], runs_then


def _limiting(outbox: Outbox, seq: int, session: str) -> Json:
    """A `usage` item that writes the limit of an access, a shared row (rule 2c), under `_until_the_row`."""
    used = outbox.usage(seq, session)
    used["body"]["at"] = outbox.now()
    return used


@pytest.mark.parametrize("first", ["vm_state", "access_observation"])
def test_a_push_run_again_with_the_audit_lock_first_takes_the_row_of_its_first_item_before_that_lock(
    outbox: Outbox, sent: Sent, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    """A malformed item is refused, and behind it a `usage` item writes the limit of an access while another
    transaction holds the audit lock (rule 2c): the run after that takes the first item alone, without the lock."""
    good, _full_one = _full(outbox)
    begun, row = _first(outbox, first, good)
    at = begun[-1]["origin_seq"]
    malformed = outbox.audit(at + 1, "runner.alert", {"alert": "vm_budget_exceeded", "value": 2}, target_kind="device")
    malformed["body"]["more"] = 1  # no body of its kind
    items = [*begun, malformed, _limiting(outbox, at + 2, good)]
    statuses, waited = _until_the_row(outbox, sent, monkeypatch, items, row)
    assert waited == 2  # the run that found the lock held, then the one that waits for the row
    assert statuses == ["ok", "rejected", "ok"]
    assert sent.runs == [WHOLE] * 3  # the first item, then the two behind it in a part of their own
    assert [detail["origin_seq"] for detail in outbox.rejected_audit()] == [at + 1]


@pytest.mark.parametrize("later", ["vm_state", "access_observation"])
def test_a_push_run_again_with_the_audit_lock_first_ends_its_part_before_a_later_item_with_a_row_of_its_own(
    outbox: Outbox, sent: Sent, monkeypatch: pytest.MonkeyPatch, later: str
) -> None:
    """The `usage` item that wrote the limit comes first: the run with the lock takes it alone, and the item behind it
    takes its row in the next part, without the lock and without a further run."""
    good, _full_one = _full(outbox)
    [behind], row = _first(outbox, later, good)
    at = behind["origin_seq"]
    behind["origin_seq"] = at + 1
    statuses, waited = _until_the_row(outbox, sent, monkeypatch, [_limiting(outbox, at, good), behind], row)
    assert waited == 3  # the run that found the lock held, the `usage` item's, then the one that waits for the row
    assert statuses == ["ok", "ok"]
    assert sent.runs == [WHOLE] * 3
    assert outbox.rejected_audit() == []


def test_a_resend_before_the_first_item_with_a_row_of_its_own_costs_the_part_nothing(
    outbox: Outbox, sent: Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A committed report of the VM stands before its new one: the run again takes both, not the resend alone."""
    good, _full_one = _full(outbox)
    vm = new_vm()
    committed = outbox.vm(3, vm)
    outbox.ok(committed)
    malformed = outbox.audit(5, "runner.alert", {"alert": "vm_budget_exceeded", "value": 2}, target_kind="device")
    malformed["body"]["more"] = 1  # no body of its kind
    items = [committed, outbox.vm(4, vm, "stopped"), malformed, _limiting(outbox, 6, good)]
    statuses, waited = _until_the_row(outbox, sent, monkeypatch, items, ("vm", vm))
    assert waited == 2
    assert statuses == ["replayed", "ok", "rejected", "ok"]
    assert sent.runs == [WHOLE] * 3  # the resend with the new report, then the two behind them
    assert outbox.receipts()[2:] == [
        (3, "vm_state", "ok", None),
        (4, "vm_state", "ok", None),
        (5, "audit", "rejected", "request_invalid"),
        (6, "usage", "ok", None),
    ]


def test_items_that_never_take_the_audit_lock_share_the_part_that_runs_again_with_it(
    outbox: Outbox, sent: Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    good, _full_one = _full(outbox)
    monkeypatch.setattr(limits, "worked", lambda *_args, **_kwargs: new_id())  # it ended the block of an access
    bodies = [{"session_id": good, "boot_key": letter * 42 + "A", "at": outbox.now()} for letter in "ABC"]
    items = [item(seq, "relay_key", body) for seq, body in enumerate(bodies[:2], start=3)]
    sent.runs.clear()
    with outbox.hub.pool.connection() as other:
        _before_the_second_run(monkeypatch, other.commit)
        other.execute(HOLD_AUDIT, (AUDIT_LOCK,))
        statuses = outbox.statuses(*items, _limiting(outbox, 5, good), item(6, "relay_key", bodies[2]))
    assert statuses == [(seq, "ok", None) for seq in range(3, 7)]
    assert sent.runs == [WHOLE] * 2  # one part: the run that found the lock held, and the one with the lock


def test_the_kinds_with_a_row_of_their_own_before_the_audit_lock() -> None:
    """A new kind stands here until someone has read whether its handlers take the audit lock."""

    def own(kind: str, **body: Any) -> bool:
        return process.own_rows(RawItem.model_validate(item(1, kind, body)))

    assert {kind for kind in ITEM_KINDS if own(kind, vm_kind="mac")} == {
        "access_observation",
        "access_refused",
        "dfx_key_issued",
        "dfx_key_usage",
        "orchestrator_claim",
        "quota",
        "runtime",
        "session_release",
        "session_wait",
        "vm_state",
        "wrap",
    }
    assert not own("runtime")  # of a VM


def test_an_item_refused_behind_the_shared_row_it_wrote_runs_once_with_its_savepoint(
    outbox: Outbox, sent: Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its savepoint gave the row back: the push may wait for the audit lock and does not run again for it."""
    good, _full_one = _full(outbox)
    begun, _row = _first(outbox, "access_observation", good)

    def refused(*_args: Any, **_kwargs: Any) -> Any:
        raise HubError("not_found")

    monkeypatch.setattr(limits, "observe", lambda *_args, **_kwargs: [limits.BLOCKED])
    monkeypatch.setattr(limits, "sessions_on", refused)  # asked behind the limit
    sent.runs.clear()
    answers: list[Any] = []
    pushing = threading.Thread(target=lambda: answers.append(outbox.statuses(*begun)))
    with outbox.hub.pool.connection() as other, other.transaction():
        other.execute(HOLD_AUDIT, (AUDIT_LOCK,))
        pushing.start()
        until_waiting(outbox.hub.pool, what="the push (for the audit lock)")
    pushing.join(30)
    assert answers == [[(3, "rejected", "not_found")]]
    assert sent.runs == [WHOLE] * 2  # without savepoints (rule 3), then with them


@pytest.mark.parametrize("kind", ["usage", "run_usage"])
def test_a_usage_item_with_an_impossible_date_is_refused_alone(
    outbox: Outbox, sent: Sent, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The form of `at` is right and its date does not exist. Before, the push failed, and every retry with it."""
    session = outbox.session()[1]
    # a placed run of the session whose grant this device issued (`agent_hub.central.runs.facts`)
    monkeypatch.setattr(runs, "facts", lambda context, _placement: session_facts(context, session))
    impossible = outbox.usage(2, session)
    if kind == "run_usage":
        run = {"placement_id": new_id(), "model": "m-1", "delta": DELTA, "cost_basis": "provider"}
        impossible = item(2, kind, {**run, "access_origin": "platform"})
    impossible["body"]["at"] = "2026-02-31T00:00:00.000Z"
    items = [outbox.usage(1, session), impossible, outbox.usage(3, session)]
    assert outbox.statuses(*items) == [(1, "ok", None), (2, "rejected", "request_invalid"), (3, "ok", None)]
    assert sent.runs == [WHOLE, WHOLE]  # without savepoints, then with them for the refused item (#5136)
    assert outbox.desk.rows("SELECT requests FROM hub.usage_counter WHERE session_id = %s", session) == [(2,)]
    assert outbox.rejected_audit() == [{"origin_seq": 2, "item_kind": kind, "code": "request_invalid"}]
    assert outbox.statuses(*items) == [(seq, "replayed", None) for seq in (1, 2, 3)]


def test_the_time_of_a_charge_refuses_an_impossible_date() -> None:
    """The handlers of the billing and the subscriptions area read the same `at` behind the base handler."""
    now = datetime(2026, 11, 20, tzinfo=UTC)
    context: Any = SimpleNamespace(now=now)
    assert measured(context, None) == measured(context, "2026-11-21T00:00:00.000Z") == now
    with pytest.raises(HubError) as refused:
        measured(context, "2026-02-31T00:00:00.000Z")
    assert refused.value.code == "request_invalid"


def _failing(monkeypatch: pytest.MonkeyPatch, sqlstate: str, times: int) -> list[int]:
    """The writer of the token use sends a statement the server fails with `sqlstate` in the first `times` runs: in the
    pipeline nothing raises where it is sent."""
    calls: list[int] = []
    add = tokens.add

    def failing(connection: Any, rows: Any) -> None:
        calls.append(1)
        if len(calls) <= times:
            connection.execute(f"DO $$ BEGIN RAISE EXCEPTION 'refused' USING ERRCODE = '{sqlstate}'; END $$")
        add(connection, rows)

    monkeypatch.setattr(tokens, "add", failing)  # `subscriptions.outbox` reads it from the module
    return calls


def test_a_deadlock_inside_the_pipeline_runs_the_push_once_more(
    outbox: Outbox, sent: Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = outbox.session()[1]
    calls = _failing(monkeypatch, "40P01", 1)
    assert outbox.statuses(outbox.usage(1, session), Runtime(outbox)(2, session)) == [(1, "ok", None), (2, "ok", None)]
    assert (len(calls), sent.runs) == (2, [WHOLE, WHOLE])
    assert outbox.desk.rows("SELECT requests FROM hub.usage_counter WHERE session_id = %s", session) == [(1,)]
    assert held(outbox, session) == 5_000
    _failing(monkeypatch, "40P01", 2)
    assert outbox.push(outbox.usage(3, session)).status_code == 503
    assert outbox.position() == 2


def test_an_item_found_at_fault_before_the_turn_is_refused_in_it_without_a_run_of_its_handlers(
    outbox: Outbox, sent: Sent
) -> None:
    """Rule 2d: the push goes on in its turn with what the part's runs before found."""
    _good, full = _full(outbox)
    sent.runs.clear()
    answers: list[Any] = []
    pushing = threading.Thread(target=lambda: answers.append(outbox.statuses(outbox.usage(3, full, requests=6))))
    with outbox.hub.pool.connection() as other, other.transaction():
        other.execute(HOLD_AUDIT, (AUDIT_LOCK,))
        pushing.start()
        until_waiting(outbox.hub.pool, what="the push in its turn (for the audit lock)")
    pushing.join(30)
    assert answers == [[(3, "rejected", "request_invalid")]]
    assert sent.runs == [WHOLE, (1, (3,)), (1, (3,))]
    assert _requests(outbox, full) == FULL


def test_a_part_runs_again_after_a_deadlock_once_also_across_the_turn(
    outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    items = [outbox.usage(1, outbox.session()[1]), outbox.usage(2, new_id())]
    calls: list[bool] = []
    answers: list[Any] = []
    third = threading.Event()

    def run(*args: Any, **kwargs: Any) -> Any:
        calls.append(kwargs["turn"])
        if len(calls) == 4:
            third.set()
        if len(calls) in (1, 4):
            raise psycopg.errors.DeadlockDetected("a deadlock")
        return process.process(*args, **kwargs)

    monkeypatch.setattr(routes, "process", run)
    pushing = threading.Thread(target=lambda: answers.append(outbox.push(*items)))
    with outbox.hub.pool.connection() as other, other.transaction():
        other.execute(HOLD_AUDIT, (AUDIT_LOCK,))
        pushing.start()
        assert third.wait(30), calls
    pushing.join(30)  # the audit row of the failed write needs the lock
    assert answers[0].status_code == 503
    # the deadlock, the refused item without savepoints, the same behind the held lock, the second deadlock
    assert calls == [False, False, False, True]
    assert outbox.position() == 0


def test_any_other_failure_inside_the_pipeline_fails_the_push_and_stores_nothing(
    outbox: Outbox, sent: Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = outbox.session()[1]
    items = [outbox.usage(1, session), outbox.usage(2, new_id())]
    with monkeypatch.context() as patch:
        _failing(patch, "23503", 1)  # a foreign key: the hub's own state, never an item's content
        assert outbox.push(*items).status_code >= 500
    assert sent.runs == [WHOLE, WHOLE]  # the refused item ended the run without savepoints; the second one failed
    assert (outbox.position(), outbox.receipts(), outbox.rejected_audit()) == (0, [], [])
    assert outbox.desk.rows("SELECT count(*) FROM hub.usage_counter WHERE session_id = %s", session) == [(0,)]
    # the connection went back to the pool usable, and the retry stores the items
    assert outbox.statuses(*items) == [(1, "ok", None), (2, "rejected", "not_found")]
    assert outbox.desk.rows("SELECT requests FROM hub.usage_counter WHERE session_id = %s", session) == [(1,)]


def test_the_first_failure_of_the_pipeline_is_the_one_raised(outbox: Outbox) -> None:
    """A later statement of an aborted pipeline reports only that it did not run: the block raises the cause."""
    with outbox.hub.pool.connection() as connection:

        def refused() -> None:
            with connection.transaction(), connection.pipeline():
                connection.execute("SELECT 9223372036854775807::bigint + %s::bigint", (1,))
                connection.execute("SELECT 1")

        with pytest.raises(psycopg.errors.NumericValueOutOfRange):
            refused()
        assert connection.execute("SELECT 1").fetchone() == (1,)
