"""U-HUB-outbox-heads-last (ADR-1191): a push whose items take no lock another push waits for takes its scope heads with
a statement of its last pipeline (`agent_hub.outbox.process`, rule 2a).

- The lock order: organization rows, the audit lock (only with a refused item), scope heads, the common rows; and a push
  that waits for a scope head holds none of the common rows and, without a refused item, no audit lock.
- Between that statement and the commit the push waits for the server once and does nothing else.
- The stored events, their seqs and their notifications are those of a push that stores its events first.
- What does not fit runs once more in the order of rule 2: a refused event, a reseal, an event another call stored
  meanwhile, an item that wrote a shared row. A push with any other item takes that order at once: its events in a
  transaction of their own, which holds the heads for nothing else.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.events import notify, store
from agent_hub.http import timing
from agent_hub.models import limits
from agent_hub.outbox import process, routes
from tests.platform.hub.events.support import Json
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.outbox.test_early_items import Runtime, held, latest, metrics

EVENTS = "SELECT id::text, scope_seq FROM hub.event WHERE scope_id = %s ORDER BY scope_seq"


class Runs:
    """The transactions that ran the items of the pushes: whether each took its heads last (False: its events were
    stored before, rule 2), and the statements of the newest push, both transactions of rule 2 together."""

    def __init__(self) -> None:
        self.last: list[bool] = []
        self.all: list[str] = []

    def at(self, text: str) -> int:
        """The place of the one statement of the newest push that holds `text`."""
        [found] = [at for at, statement in enumerate(self.all) if text in statement]
        return found


@pytest.fixture
def runs(monkeypatch: pytest.MonkeyPatch) -> Runs:
    found, done, original, first = Runs(), timing.statement_done, process.process, process.store_first

    def counted(query: Any, seconds: float, **options: Any) -> None:
        done(query, seconds, **options)
        owner = timing.CURRENT.get()
        if owner is not None and owner.route == "/v1/device/outbox":
            fixed = options.get("fixed")
            text = timing.command_shape(query).text if options.get("command") else str(query)
            found.all.append(fixed.text if fixed is not None else text)

    def run(*args: Any, **kwargs: Any) -> Any:
        last = kwargs["phase"] is None
        if last:
            found.all.clear()
        found.last.append(last)
        return original(*args, **kwargs)

    def stored_first(*args: Any, **kwargs: Any) -> Any:
        found.all.clear()
        return first(*args, **kwargs)

    monkeypatch.setattr(timing, "statement_done", counted)
    monkeypatch.setattr(routes, "process", run)
    monkeypatch.setattr(routes, "store_first", stored_first)
    return found


def _mix(outbox: Outbox, session: str, events: list[Json], begun: int = 0) -> list[Json]:
    """What a runner sends: events, a `metrics`, a `usage` and `runtime` items."""
    made = Runtime(outbox)
    return [
        outbox.event(begun + 1, events[0]),
        made(begun + 2, session),
        metrics(begun + 3, outbox, session, 1 if begun else 0),
        outbox.usage(begun + 4, session),
        outbox.event(begun + 5, events[1]),
        made(begun + 6, session),
    ]


def _events(outbox: Outbox, session: str, count: int) -> list[Json]:
    return [outbox.scene.session_event(outbox.device, session) for _ in range(count)]


def test_the_locks_are_taken_in_the_one_order_and_nothing_runs_between_the_heads_and_the_commit(
    outbox: Outbox, runs: Runs
) -> None:
    session = outbox.session()[1]
    events = _events(outbox, session, 2)
    items = [*_mix(outbox, session, events), outbox.usage(7, new_id())]  # the last one is refused: an audit row
    assert [status for _seq, status, _error in outbox.statuses(*items)] == ["ok"] * 6 + ["rejected"]
    assert runs.last == [True]
    heads = runs.at("INSERT INTO hub.scope_head")
    assert runs.all[heads] == store.HEADS_AND_EVENTS
    organization = max(at for at, text in enumerate(runs.all) if "FOR SHARE" in text)
    audit = next(at for at, text in enumerate(runs.all) if "pg_advisory_xact_lock" in text)
    # the audit lock before the heads: no push of the workgroup waits behind this one for another scope's writer
    assert organization < audit < heads < runs.at(process.RECEIPTS) < runs.at("INSERT INTO hub.usage_counter")
    assert heads > runs.at("INSERT INTO hub.metric_latest")
    # without a refused item: the heads with the events, the receipts and the common rows, one wait, the commit
    more = _events(outbox, session, 2)
    assert {status for _seq, status, _error in outbox.statuses(*_mix(outbox, session, more, 7))} == {"ok"}
    end = runs.all[runs.at("INSERT INTO hub.scope_head") : runs.all.index("COMMIT") + 1]
    assert end[-2:] == [timing.PIPELINE_WAIT, "COMMIT"]
    assert end.count(timing.PIPELINE_WAIT) == 1
    assert not any(text.lstrip().startswith("SELECT") for text in end)
    stored = [(event["header"]["id"], seq) for seq, event in enumerate([*events, *more], start=1)]
    assert outbox.desk.rows(EVENTS, outbox.desk.wg) == stored
    assert (held(outbox, session), latest(outbox, session)) == (4 * 5_000, 1)


def _waits_for_a_lock(outbox: Outbox) -> None:
    query = "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND datname = current_database()"
    until = time.monotonic() + 10
    while int(outbox.desk.rows(query)[0][0]) == 0:
        assert time.monotonic() < until, "the push never waited for the scope head"
        time.sleep(0.005)


def test_a_push_that_waits_for_the_scope_head_holds_no_lock_behind_it(outbox: Outbox, runs: Runs) -> None:
    """Another transaction holds the scope head; while the push waits for it, everything another push may wait
    for is free: the audit lock, the task and session rows, the common rows."""
    task, session = outbox.session()
    outbox.ok(*_mix(outbox, session, _events(outbox, session, 2)))
    items = _mix(outbox, session, _events(outbox, session, 2), 6)
    answers: list[Any] = []
    with outbox.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.scope_head WHERE scope_id = %s FOR UPDATE", (outbox.desk.wg,))
        push = threading.Thread(target=lambda: answers.append(outbox.push(*items)))
        push.start()
        _waits_for_a_lock(outbox)
        free = holder.execute("SELECT pg_try_advisory_xact_lock(%s)", (AUDIT_LOCK,)).fetchone()
        assert free == (True,)
        for table, column, value in (
            ("task", "id", task),
            ("session", "id", session),
            ("usage_counter", "session_id", session),
            ("cost_hour", "session_id", session),
            ("reservation_counter", "session_id", session),
        ):  # NOWAIT raises when another transaction holds a row
            rows = holder.execute(
                f"SELECT 1 FROM hub.{table} WHERE {column} = %s FOR UPDATE NOWAIT",
                (value,),
            )
            assert rows.fetchall(), table
    push.join(30)
    assert answers[0].status_code == 200, answers[0].text
    assert {result["status"] for result in answers[0].json()["results"]} == {"ok"}
    assert runs.last == [True, True]


def test_pushes_of_two_devices_in_both_orders_never_deadlock_and_leave_no_gap(outbox: Outbox, runs: Runs) -> None:
    """One device takes its heads last, the other one - with an `audit` item - stores its events in a transaction of
    their own; both write the common rows."""
    other = outbox.scene.other_device
    first, second = outbox.session()[1], outbox.session(other)[1]
    alert = {"alert": "vm_budget_exceeded", "value": 2}
    failed: list[BaseException] = []

    def push(device: Any, session: str, audited: bool) -> None:
        try:
            for turn in range(8):
                begun = 3 * turn
                items = [
                    outbox.output(begun + 1, session, device=device),
                    outbox.usage(begun + 2, session),
                    outbox.audit(begun + 3, "runner.alert", alert, target_kind="device")
                    if audited
                    else outbox.output(begun + 3, session, device=device),
                ]
                answer = outbox.push(*items, device=device)
                assert {result["status"] for result in answer.json()["results"]} == {"ok"}, answer.text
        except BaseException as error:  # reported below
            failed.append(error)

    threads = [
        threading.Thread(target=push, args=(outbox.device, first, False)),
        threading.Thread(target=push, args=(other, second, True)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert failed == []
    # a deadlock would be a further run
    assert sorted(runs.last) == [False] * 8 + [True] * 8
    rows = outbox.desk.rows(EVENTS, outbox.desk.wg)
    assert [row[1] for row in rows] == list(range(1, 25))


def test_the_notifications_hold_the_seqs_the_database_gave(outbox: Outbox, runs: Runs) -> None:
    session = outbox.session()[1]
    events = _events(outbox, session, 3)
    with outbox.hub.pool.connection() as listener:
        listener.execute(f"LISTEN {notify.CHANNEL}")
        listener.commit()
        try:
            outbox.ok(*(outbox.event(seq, event) for seq, event in enumerate(events, start=1)))
            listener.execute("SELECT 1")
            listener.commit()
            found = [each.payload for each in listener.notifies(timeout=5, stop_after=3)]
        finally:
            listener.rollback()
            listener.execute(f"UNLISTEN {notify.CHANNEL}")
            listener.commit()
    assert runs.last == [True]
    heads = {"org_id": outbox.desk.org, "scope": "wg", "scope_id": outbox.desk.wg}
    assert [json.loads(text) for text in found] == [
        {**heads, "scope_seq": seq, "kind": "session.output", "session": session} for seq in (1, 2, 3)
    ]
    assert [notify.parse(text).scope_seq for text in found] == [1, 2, 3]


def test_an_event_another_call_stored_since_the_checks_runs_the_push_again_and_is_a_replay(
    outbox: Outbox, runs: Runs
) -> None:
    session = outbox.session()[1]
    shared, own = _events(outbox, session, 2)
    hub, answers = outbox.hub, []
    with hub.pool.connection() as connection, connection.transaction():
        root = hub.config.platform_root_key
        store.append_events(connection, [shared], outbox.device.id, now=hub.clock(), root_key=root)
        items = [outbox.event(1, shared), outbox.usage(2, session), outbox.event(3, own)]
        push = threading.Thread(target=lambda: answers.append(outbox.push(*items)))
        push.start()
        _waits_for_a_lock(outbox)
    push.join(30)
    assert [result["status"] for result in answers[0].json()["results"]] == ["ok"] * 3, answers[0].text
    assert runs.last == [True, False]
    assert outbox.desk.rows(EVENTS, outbox.desk.wg) == [(shared["header"]["id"], 1), (own["header"]["id"], 2)]
    assert outbox.desk.rows("SELECT requests FROM hub.usage_counter WHERE session_id = %s", session) == [(1,)]


def test_a_refused_event_and_a_reseal_run_the_push_in_the_order_of_rule_2(outbox: Outbox, runs: Runs) -> None:
    session = outbox.session()[1]
    foreign = outbox.scene.session_event(outbox.device, outbox.session(outbox.scene.other_device)[1])
    items = [outbox.output(1, session), outbox.event(2, foreign), outbox.usage(3, session)]
    assert [status for _seq, status, _error in outbox.statuses(*items)] == ["ok", "rejected", "ok"]
    assert runs.last == [True, False]
    body = outbox.ok(outbox.usage(4, session), outbox.output(5, session, epoch=3), outbox.usage(6, session))
    assert [result["status"] for result in body["results"]] == ["ok", "reseal"]
    assert runs.last == [True, False] * 2
    assert outbox.position() == 4


def test_an_item_that_wrote_a_shared_row_runs_the_push_again_before_it_waits_for_the_heads(
    outbox: Outbox, runs: Runs, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = outbox.session()[1]
    sent: list[int] = []
    send_events = store.send_events

    def counted(*args: Any, **kwargs: Any) -> Any:
        sent.append(1)
        return send_events(*args, **kwargs)

    monkeypatch.setattr(process, "send_events", counted)
    monkeypatch.setattr(limits, "worked", lambda *_args, **_kwargs: new_id())  # it ended the block of an access
    items = [outbox.output(1, session), outbox.usage(2, session)]
    items[1]["body"]["at"] = outbox.now()
    assert items[1]["body"]["delta"]["output_tokens"] > 0
    assert {status for _seq, status, _error in outbox.statuses(*items)} == {"ok"}
    assert (runs.last, sent) == ([True, False], [1])  # sent once, by the transaction of the events
    assert outbox.desk.rows("SELECT requests FROM hub.usage_counter WHERE session_id = %s", session) == [(1,)]


def test_a_push_with_any_other_item_takes_the_order_of_rule_2_at_once(outbox: Outbox, runs: Runs) -> None:
    task, session = outbox.session()
    mac = Runtime(outbox)(2, session, vm_id="mac-0000e001", vm_kind="mac", size="mac")
    alert = outbox.audit(4, "runner.alert", {"alert": "vm_budget_exceeded", "value": 2}, target_kind="device")
    status = outbox.scene.wg_event(outbox.device, "session.status", task=task, session=session)
    pushes = [
        ([outbox.output(1, session), mac], store.HEADS_AND_EVENTS),  # its booking writes in its item
        ([outbox.output(3, session), alert], store.HEADS_AND_EVENTS),
        ([outbox.event(5, status), outbox.output(6, session)], store.TAKE_HEADS),  # an audit row of its own
    ]
    for items, heads in pushes:
        assert {found for _seq, found, _error in outbox.statuses(*items)} == {"ok"}
        taken = runs.at("INSERT INTO hub.scope_head")
        assert runs.all[taken] == heads
        held_for = runs.all[taken : runs.all.index("COMMIT", taken)]
        assert not any("pg_advisory_xact_lock" in text for text in held_for[:2])
        assert runs.at(process.RECEIPTS) > taken + len(held_for)  # the items' transaction, after that commit
        if heads == store.HEADS_AND_EVENTS:
            assert len(held_for) == 1  # the commit follows the statement
        else:
            assert "pg_advisory_xact_lock" in "".join(runs.all[:taken])  # waited for before the heads
    # the first one meant to take its heads last until it read its `runtime` item
    assert runs.last == [True, False, False, False]
    outbox.ok(outbox.usage(7, session))  # no event: no head at all
    assert not any("hub.scope_head" in text for text in runs.all)


def test_any_other_failure_of_the_last_pipeline_fails_the_push_and_stores_nothing(
    outbox: Outbox, runs: Runs, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = outbox.session()[1]
    items = [outbox.output(1, session), outbox.usage(2, session)]

    def lost(*_args: Any) -> None:
        raise psycopg.OperationalError("lost")

    with monkeypatch.context() as patch:
        patch.setattr(process, "_write_together", lost)
        assert outbox.push(*items).status_code >= 500
    assert (outbox.position(), outbox.receipts()) == (0, [])
    assert outbox.desk.rows(EVENTS, outbox.desk.wg) == []
    assert {status for _seq, status, _error in outbox.statuses(*items)} == {"ok"}
    assert runs.last == [True, True]
