"""U-HUB-outbox-push-end (ADR-1191): the end of a push goes out in one pipeline (`agent_hub.outbox.process._book`) -
the receipts with the stream position, the audit rows of the rejected items and the rows the `usage` and `runtime` items
left for it (`ItemContext.together`).

- The stored rows are those the items wrote one by one, also for items of one key.
- Each row is written once, in one order of the writers whatever the order of the items, and the end waits
  for the server once.
- What the server refuses inside the pipeline is answered as before: a value it refuses as data rejects the item at
  fault alone, a deadlock runs the push once more, any other failure fails the push and stores nothing.
- The run item by item, where each item writes its rows at once, takes the audit lock before the first of them.
- A `usage` or `run_usage` item whose date does not exist is refused alone.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK
from agent_hub.billing.outbox import measured
from agent_hub.central import runs
from agent_hub.consumption import outbox as consumption
from agent_hub.costs import record
from agent_hub.errors import HubError
from agent_hub.http import timing
from agent_hub.outbox import process, routes
from agent_hub.outbox.base import session_facts
from agent_hub.outbox.bodies import RawItem
from agent_hub.subscriptions import tokens
from agent_hub.usage import outbox as usage
from tests.platform.hub.events.support import Json
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import DELTA, Outbox, item
from tests.platform.hub.outbox.test_early_items import Runtime, held, metrics

TABLES = ("usage_counter", "usage_model_counter", "cost_hour", "usage_daily", "token_usage", "reservation_counter")
WRITES = (consumption.UPSERT, record.UPSERT_RESERVED, tokens.UPSERT, usage.UPSERT_COUNTER, usage.UPSERT_MODEL_COUNTER,
          record.UPSERT, usage.UPSERT_DAILY)  # fmt: skip
"""The statements of the common rows in the order a push runs them: by their writers' names, each writer's own order."""
FULL = 2**63 - 1 - 5
"""A counter with room for five more."""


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
    """The statements of the pushes by their text, in the order they were sent, and the runs of `process`."""

    def __init__(self) -> None:
        self.all: list[str] = []
        self.runs: list[bool] = []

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
        found.runs.append(kwargs["together"])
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
            process.process(
                connection, UUID(outbox.device.id), raw, now=outbox.hub.clock(), root_key=root, together=False
            )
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
    assert process.RECEIPTS in sent.all
    # the two writes of the `metrics` item share one; the bookkeeping behind them runs without
    assert sent.all.count(timing.PIPELINE_WAIT) == 1
    assert sent.all.index(timing.PIPELINE_WAIT) < sent.all.index(process.RECEIPTS)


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
    assert sent.runs == [True, False]
    assert outbox.desk.rows(f"SELECT requests FROM hub.{table} WHERE session_id = %s", session) == [(FULL + 4,)]
    # the rejected item left nothing in the other tables either, and each rejection its one audit row
    assert outbox.desk.rows("SELECT requests FROM hub.usage_counter WHERE session_id = %s", other) == [(3,)]
    assert [detail["origin_seq"] for detail in outbox.rejected_audit()] == [3, 4]
    assert outbox.position() == 5


def test_a_push_run_again_item_by_item_takes_the_audit_lock_before_its_first_counter_row(
    outbox: Outbox, sent: Sent
) -> None:
    """The second run writes each item's rows at once and an audit row for the item at fault at its end. Another writer
    holds the audit lock: the push waits for it without a counter row. Before, it held the rows of the first item by
    then (`LockNotAvailable` here), which a push that holds a scope head may wait for, while the holder of the audit
    lock waits for that head."""
    session = outbox.session()[1]
    outbox.ok(outbox.usage(1, session))
    outbox.desk.execute(f"UPDATE hub.usage_counter SET requests = {FULL} WHERE session_id = %s", session)
    sent.runs.clear()
    items = [outbox.usage(2, session, requests=4), outbox.usage(3, session, requests=4)]  # no room for the second
    answers: list[Any] = []
    push = threading.Thread(target=lambda: answers.append(outbox.push(*items)))
    row = "SELECT requests FROM hub.usage_counter WHERE session_id = %s FOR UPDATE NOWAIT"
    with outbox.hub.pool.connection() as other, other.transaction():
        other.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
        push.start()
        until_waiting(outbox.hub.pool, what="the push (for the audit lock)")
        with outbox.hub.pool.connection() as beside, beside.transaction():
            try:
                free = beside.execute(row, (session,)).fetchall()
            except psycopg.errors.LockNotAvailable:
                free = []
    push.join(30)
    assert free == [(FULL,)], "the push holds a counter row while it waits for the audit lock"
    assert sent.runs == [True, False]
    assert [result["status"] for result in answers[0].json()["results"]] == ["ok", "rejected"]
    assert outbox.desk.rows("SELECT requests FROM hub.usage_counter WHERE session_id = %s", session) == [(FULL + 4,)]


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
    assert sent.runs == [True]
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
    assert (len(calls), sent.runs) == (2, [True, True])
    assert outbox.desk.rows("SELECT requests FROM hub.usage_counter WHERE session_id = %s", session) == [(1,)]
    assert held(outbox, session) == 5_000
    _failing(monkeypatch, "40P01", 2)
    assert outbox.push(outbox.usage(3, session)).status_code == 503
    assert outbox.position() == 2


def test_any_other_failure_inside_the_pipeline_fails_the_push_and_stores_nothing(
    outbox: Outbox, sent: Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = outbox.session()[1]
    items = [outbox.usage(1, session), outbox.usage(2, new_id())]
    with monkeypatch.context() as patch:
        _failing(patch, "23503", 1)  # a foreign key: the hub's own state, never an item's content
        assert outbox.push(*items).status_code >= 500
    assert sent.runs == [True]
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
