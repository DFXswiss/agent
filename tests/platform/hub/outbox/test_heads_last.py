"""U-HUB-outbox-heads-last (ADR-1191): a push whose items take no lock another push waits for takes its scope heads with
a statement of its last pipeline (`agent_hub.outbox.process`, rule 2a).

- The lock order: organization rows, the audit lock (only with a refused item or one that writes an audit row), scope
  heads, the common rows; and a push that waits for a scope head holds none of the common rows and, without such an
  item, no audit lock.
- Between that statement and the commit the push waits for the server once and does nothing else.
- The stored events, their seqs and their notifications are those of a push that stores its events first.
- What does not fit runs once more with its events and its other items in parts of their own: a refused event, a reseal,
  an event another call stored meanwhile, an item that wrote a shared row. Any other item ends the part with the events
  before it runs (rule 2).
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.credentials import records
from agent_hub.errors import HubError
from agent_hub.events import notify, store
from agent_hub.http import timing
from agent_hub.models import limits
from agent_hub.orgs import logs
from agent_hub.outbox import process, routes
from tests.platform.hub.events.support import Json
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import NOT_CONTRACT, Outbox
from tests.platform.hub.outbox.test_early_items import Runtime, held, latest, metrics

EVENTS = "SELECT id::text, scope_seq FROM hub.event WHERE scope_id = %s ORDER BY scope_seq"


class Runs:
    """The transactions of the pushes: whether each could mix events with other items (False: run again `apart`), and
    the statements of the newest push, all its parts together (a part that is rolled back stays among them)."""

    def __init__(self) -> None:
        self.last: list[bool] = []
        self.all: list[str] = []

    def at(self, text: str) -> int:
        """The place of the one statement of the newest push that holds `text`."""
        [found] = [at for at, statement in enumerate(self.all) if text in statement]
        return found


@pytest.fixture
def runs(monkeypatch: pytest.MonkeyPatch) -> Runs:
    found, done, original = Runs(), timing.statement_done, process.process

    def counted(query: Any, seconds: float, **options: Any) -> None:
        done(query, seconds, **options)
        owner = timing.CURRENT.get()
        if owner is not None and owner.route == "/v1/device/outbox":
            fixed = options.get("fixed")
            text = timing.command_shape(query).text if options.get("command") else str(query)
            found.all.append(fixed.text if fixed is not None else text)

    def run(*args: Any, **kwargs: Any) -> Any:
        if kwargs["before"] is None:
            found.all.clear()
        found.last.append(not kwargs["apart"])
        return original(*args, **kwargs)

    monkeypatch.setattr(timing, "statement_done", counted)
    monkeypatch.setattr(routes, "process", run)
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
    assert runs.last == [True, True]  # without savepoints, then with them for the refused item (#5136)
    heads = runs.at("INSERT INTO hub.scope_head")
    assert runs.all[heads] == store.HEADS_AND_EVENTS
    organization = max(at for at, text in enumerate(runs.all) if "FROM hub.org" in text and "FOR KEY SHARE" in text)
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
    """Each push is one part, also the other device's with an `audit` item, which takes the audit lock before its items;
    both write the common rows."""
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
    assert runs.last == [True] * (8 + 8)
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
    assert runs.last == [True, False, True]  # the stored event alone, then the rest in one part
    assert outbox.desk.rows(EVENTS, outbox.desk.wg) == [(shared["header"]["id"], 1), (own["header"]["id"], 2)]
    assert outbox.desk.rows("SELECT requests FROM hub.usage_counter WHERE session_id = %s", session) == [(1,)]


def test_a_refused_event_and_a_reseal_run_the_part_again_with_its_events_apart(outbox: Outbox, runs: Runs) -> None:
    session = outbox.session()[1]
    foreign = outbox.scene.session_event(outbox.device, outbox.session(outbox.scene.other_device)[1])
    items = [outbox.output(1, session), outbox.event(2, foreign), outbox.usage(3, session)]
    assert [status for _seq, status, _error in outbox.statuses(*items)] == ["ok", "rejected", "ok"]
    assert runs.last == [True, False, True]
    runs.last.clear()
    body = outbox.ok(outbox.usage(4, session), outbox.output(5, session, epoch=3), outbox.usage(6, session))
    assert [result["status"] for result in body["results"]] == ["ok", "reseal"]
    assert runs.last == [True, False] * 2  # the first item, then the event that ends the push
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
    assert (runs.last, sent) == ([True, False, True], [])  # the event alone, by `append_events`, then the item
    assert outbox.desk.rows("SELECT requests FROM hub.usage_counter WHERE session_id = %s", session) == [(1,)]


AUDIT_HELD = (
    "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND granted AND pid = pg_backend_pid()"
    " AND objid = %s)"
)


@pytest.mark.parametrize("taken", [True, False])
@pytest.mark.parametrize("behind", ["audit", "refused", "usage"])
def test_a_part_without_events_never_waits_for_the_audit_lock_behind_a_shared_row(
    outbox: Outbox, runs: Runs, monkeypatch: pytest.MonkeyPatch, behind: str, taken: bool
) -> None:
    """The limit of an access is written behind the audit lock by one push and without it by another: a part that wrote
    one and then needs the lock - for a report or for the audit row of a refused item - while another transaction holds
    it runs again with the lock before its first item; a free lock it takes at once. A part of measurements alone never
    takes it."""
    session = outbox.session()[1]
    held_at: list[bool] = []

    def worked(connection: Any, *_args: Any, **_kwargs: Any) -> str:
        held_at.append(connection.execute(AUDIT_HELD, (AUDIT_LOCK,)).fetchone()[0])
        return new_id()  # it ended the block of an access

    monkeypatch.setattr(limits, "worked", worked)
    first = outbox.usage(1, session)
    first["body"]["at"] = outbox.now()
    second = {
        "audit": outbox.audit(2, "runner.alert", {"alert": "vm_budget_exceeded", "value": 2}, target_kind="device"),
        "refused": outbox.usage(2, new_id()),
        "usage": outbox.usage(2, session),
    }[behind]
    status = "rejected" if behind == "refused" else "ok"
    # a refused item ends the run without savepoints before anything waits: the part runs again with them (#5136)
    early = [False] if behind == "refused" else []
    answers: list[Any] = []
    push = threading.Thread(target=lambda: answers.append(outbox.statuses(first, second)))
    waits = taken and behind != "usage"
    with outbox.hub.pool.connection() as holder, holder.transaction():
        if taken:
            holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        push.start()
        if waits:
            _waits_for_a_lock(outbox)
            assert held_at == [*early, False]  # it waits before its first item, without the row
        else:
            # stored while another holds the lock; the decision that follows the commit takes the lock by itself
            until = time.monotonic() + 10
            while outbox.position() < 2:
                assert time.monotonic() < until, "the push waited for the audit lock"
                time.sleep(0.005)
    push.join(30)
    assert [found for _seq, found, _error in answers[0]] == ["ok", status]
    assert held_at == [*early, *([False, True] if waits else [False])]
    assert runs.last == [True] * len(held_at)
    assert outbox.position() == 2


def test_a_refused_item_before_a_shared_row_never_waits_for_the_audit_lock_behind_that_row(
    outbox: Outbox, runs: Runs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refused item stands before the one that writes the limit of an access, so its audit row is the first thing
    behind that row that needs the lock: the part runs again with the lock before its first item."""
    session = outbox.session()[1]
    held_at: list[bool] = []

    def worked(connection: Any, *_args: Any, **_kwargs: Any) -> str:
        held_at.append(connection.execute(AUDIT_HELD, (AUDIT_LOCK,)).fetchone()[0])
        return new_id()  # it ended the block of an access

    monkeypatch.setattr(limits, "worked", worked)
    refused = outbox.audit(1, "runner.alert", {"alert": "vm_budget_exceeded", "value": 2}, target_kind="device")
    refused["body"]["more"] = 1  # no body of its kind
    used = outbox.usage(2, session)
    used["body"]["at"] = outbox.now()
    answers: list[Any] = []
    push = threading.Thread(target=lambda: answers.append(outbox.push(refused, used, extensions=NOT_CONTRACT)))
    with outbox.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        push.start()
        _waits_for_a_lock(outbox)
        waiting = list(held_at)
    push.join(30)
    assert [result["status"] for result in answers[0].json()["results"]] == ["rejected", "ok"], answers[0].text
    assert waiting == [False]
    assert held_at == [False, True]  # the second run wrote the row behind the lock
    assert runs.last == [True, True]


def test_stored_events_hold_up_a_log_append_but_no_credential_write_of_the_organization(outbox: Outbox) -> None:
    """A push holds the organization's row (`logs.org_row_shared`, `test_push_start.py`) while it waits for the audit
    lock. Pushes overlap without a gap on a busy hub, so a claim or write of an organization's login that waited for
    them waited for minutes. Two of those writes still exclude each other, and so do a push and an append to the
    organization's log, and such a write and an append."""
    org, pool = UUID(outbox.desk.org), outbox.hub.pool

    def refused(take: Callable[[Any], object]) -> None:
        with pool.connection() as other, other.transaction(force_rollback=True):
            other.execute("SET LOCAL lock_timeout = '100ms'")
            with pytest.raises(psycopg.errors.LockNotAvailable):
                take(other)

    with pool.connection() as push, push.transaction():
        assert logs.org_row_shared(push, org)() is not None
        refused(lambda other: logs.org_row(other, org, lock=True))
        with pool.connection() as writer, writer.transaction():
            writer.execute("SET LOCAL lock_timeout = '2s'")
            records.lock_owner(writer, org, records.ORG)  # at once
            refused(lambda other: records.lock_owner(other, org, records.ORG))
            assert logs.org_row_shared(push, org)() is not None  # and the next event is not held up either
    with pool.connection() as writer, writer.transaction():
        records.lock_owner(writer, org, records.ORG)
        refused(lambda other: logs.org_row(other, org, lock=True))
        refused(lambda other: logs.org_row(other, org, share=True))
    with pool.connection() as append, append.transaction():
        assert logs.org_row(append, org, lock=True) is not None
        refused(lambda other: logs.org_row_shared(other, org)())
        refused(lambda other: records.lock_owner(other, org, records.ORG))


def test_a_refused_event_waits_for_the_row_of_the_organization_without_the_audit_lock(outbox: Outbox) -> None:
    """A writer of the organization's log holds its row and then takes the audit lock. A push without a turn that tries
    the lock for the audit row of a refused event has the organization's row by then (rule 2d)."""
    session = outbox.session()[1]
    refused = outbox.output(1, session)
    refused["body"]["more"] = 1  # no body of its kind: refused before the events are checked together
    items = [refused, outbox.output(2, session)]
    answers: list[Any] = []
    push = threading.Thread(target=lambda: answers.append(outbox.push(*items, extensions=NOT_CONTRACT)))
    with outbox.hub.pool.connection() as writer, writer.transaction():
        writer.execute("SELECT 1 FROM hub.org WHERE id = %s FOR UPDATE", (outbox.desk.org,))
        push.start()
        _waits_for_a_lock(outbox)
        free = writer.execute("SELECT pg_try_advisory_xact_lock(%s)", (AUDIT_LOCK,)).fetchone()
    push.join(30)
    assert free == (True,), "the push holds the audit lock while it waits for the organization's row"
    assert [result["status"] for result in answers[0].json()["results"]] == ["rejected", "ok"], answers[0].text


def test_a_push_without_a_turn_that_gave_the_audit_lock_back_with_a_savepoint_never_waits_for_it(
    outbox: Outbox, runs: Runs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The events are refused behind the lock the push took for the audit row of a refused one, and the end of the
    savepoint gives the lock back. Another writer takes it before they are stored again: the push goes on in its
    turn (rule 2d), it does not wait as if it had the lock."""
    session = outbox.session()[1]
    refused = outbox.output(1, session)
    refused["body"]["more"] = 1  # no body of its kind: refused before the events are checked together
    items = [refused, outbox.output(2, session)]
    turns: list[bool] = []
    held_at: list[bool] = []
    original, stored, alone = vars(routes)["process"], store._store, store.check_alone

    def run(*args: Any, **kwargs: Any) -> Any:
        turns.append(kwargs["turn"])
        return original(*args, **kwargs)

    def once(connection: Any, *args: Any, **kwargs: Any) -> Any:
        held_at.append(connection.execute(AUDIT_HELD, (AUDIT_LOCK,)).fetchone()[0])
        if len(held_at) == 1:
            raise HubError("forbidden")  # as an event refused only under the locks
        return stored(connection, *args, **kwargs)

    answers: list[Any] = []
    push = threading.Thread(target=lambda: answers.append(outbox.push(*items, extensions=NOT_CONTRACT)))
    with outbox.hub.pool.connection() as writer, writer.transaction():

        def taken(*args: Any, **kwargs: Any) -> None:
            writer.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))  # free: the savepoint gave it back
            alone(*args, **kwargs)

        monkeypatch.setattr(routes, "process", run)
        monkeypatch.setattr(store, "_store", once)
        monkeypatch.setattr(process, "check_alone", taken)
        push.start()
        until = time.monotonic() + 10
        while len(turns) < 2:
            assert time.monotonic() < until, "the push waited for the audit lock without a turn"
            time.sleep(0.005)
        _waits_for_a_lock(outbox)
    push.join(30)
    assert [result["status"] for result in answers[0].json()["results"]] == ["rejected", "ok"], answers[0].text
    assert turns == [False, True]
    assert held_at == [True, False]  # the second run stores the events once it has its turn


def test_a_part_that_has_the_audit_lock_from_an_earlier_item_runs_once(
    outbox: Outbox, runs: Runs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The report in front took the lock before the limit was written: nothing waits behind the row."""
    session = outbox.session()[1]
    monkeypatch.setattr(limits, "worked", lambda *_args, **_kwargs: new_id())  # it ended the block of an access
    first, last = (
        outbox.audit(seq, "runner.alert", {"alert": "vm_budget_exceeded", "value": 2}, target_kind="device")
        for seq in (1, 3)
    )
    between = outbox.usage(2, session)
    between["body"]["at"] = outbox.now()
    assert {status for _seq, status, _error in outbox.statuses(first, between, last)} == {"ok"}
    assert runs.last == [True]


@pytest.mark.parametrize("apart", [True, False])
def test_a_rerun_with_the_audit_lock_first_that_holds_only_events_takes_no_audit_lock_behind_the_heads(
    outbox: Outbox, runs: Runs, monkeypatch: pytest.MonkeyPatch, apart: bool
) -> None:
    """Another push of the device stored the items between the two runs, so the rerun (rule 2c) finds only the events
    behind them: these have no audit row, and a part that holds a head never waits for the audit lock."""
    session = outbox.session()[1]
    original = vars(routes)["process"]  # the one of `runs`

    def again(*args: Any, **kwargs: Any) -> Any:
        return original(*args, **{**kwargs, "apart": apart, "audited": True})

    monkeypatch.setattr(routes, "process", again)
    outbox.ok(*(outbox.event(seq, event) for seq, event in enumerate(_events(outbox, session, 2), start=1)))
    assert any("hub.scope_head" in text for text in runs.all)
    assert not any("pg_advisory_xact_lock" in text for text in runs.all)
    outbox.ok(outbox.usage(3, session))  # with an item the lock comes before it
    assert any("pg_advisory_xact_lock" in text for text in runs.all)


def test_an_item_with_locks_of_its_own_begins_a_part_and_a_report_takes_the_audit_lock_before_the_heads(
    outbox: Outbox, runs: Runs
) -> None:
    """An item that writes shared rows never shares a part with an event. An item or an event with an audit row does:
    its part waits for the audit lock before it takes the heads, and never behind them."""
    task, session = outbox.session()
    mac = Runtime(outbox)(2, session, vm_id="mac-0000e001", vm_kind="mac", size="mac")
    alert = outbox.audit(4, "runner.alert", {"alert": "vm_budget_exceeded", "value": 2}, target_kind="device")
    status = outbox.scene.wg_event(outbox.device, "session.status", task=task, session=session)
    pushes = [
        # the items, how many parts they take, whether the part of the events waits for the audit lock
        ([outbox.output(1, session), mac], 2, False),  # its booking writes in its item
        ([outbox.output(3, session), alert], 1, True),
        ([outbox.event(5, status), outbox.output(6, session)], 1, True),  # an audit row of its own
    ]
    for items, count, audited in pushes:
        assert {found for _seq, found, _error in outbox.statuses(*items)} == {"ok"}
        assert runs.all.count(process.RECEIPTS) == count
        taken = runs.at("INSERT INTO hub.scope_head")
        assert runs.all[taken] == store.HEADS_AND_EVENTS
        held_for = runs.all[taken : runs.all.index("COMMIT", taken)]
        assert process.RECEIPTS in held_for  # the receipts of the events commit with them
        assert ("pg_advisory_xact_lock" in "".join(runs.all[:taken])) == audited  # waited for before the heads
        if status["header"]["id"] != items[0]["body"]["event"]["header"]["id"]:  # no audit row that names a seq
            assert held_for[1:] == [process.RECEIPTS, timing.PIPELINE_WAIT]
    assert runs.last == [True] * 4  # nothing ran twice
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
