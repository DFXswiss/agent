"""U-HUB-outbox-scope-head-waits (ADR-1191): no append of a workgroup waits for a writer of another scope.

Every event of a workgroup takes its `scope_seq` from one row (`hub.scope_head`), which its writer holds to the commit;
every writer of the audit chain, of any scope, holds the one audit lock to its commit. So a transaction that waits for
the audit lock while it holds a scope head lets every other append of the workgroup wait for a writer of another scope.
The lock order is the audit lock first (`agent_hub.events.store`, `agent_hub.outbox.process`,
`agent_hub.operations.register`).

- While a writer waits for the audit lock, the scope head of its workgroup is free, whichever way it came in.
- The events of a push are stored in a transaction of their own when an item may wait for a lock: a push that fails
  behind it, or ends before one of its events, keeps every event once and announces it.
- The seqs of a scope stay gapless with every kind of writer at once.
- A registration whose params event another call stored meanwhile is decided with that event.

The measurement (`timing`) drives the scene of the production waits: a writer of another scope holds the audit lock, an
audited push of the workgroup waits for it, and a push of another device that needs no audit lock arrives. The figures
are printed (`pytest -s`).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.events import notify, store
from agent_hub.http import timing
from agent_hub.operations import register as registration
from agent_hub.outbox import routes
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.outbox.support import Outbox, item, sample

ROUTE = "/v1/device/outbox"
HOLD_AUDIT = "SELECT pg_advisory_xact_lock(%s)"
HEAD_FREE = "SELECT seq FROM hub.scope_head WHERE scope_id = %s FOR UPDATE NOWAIT"
EVENTS = "SELECT id::text, scope_seq FROM hub.event WHERE scope_id = %s ORDER BY scope_seq"
ALERT = {"alert": "vm_budget_exceeded", "value": 2}
ROUNDS = 10
HOLD_SECONDS = 0.04
"""How long the other scope's writer still holds the audit lock once the audited push waits for it."""


@pytest.fixture
def ops(outbox: Outbox, fleet: Fleet) -> Ops:
    return Ops(outbox, fleet)


Send = Callable[[], int]
"""The one request of a writer; what it needs is made before, since a new session waits for the audit lock as well."""


def _posted_event(ops: Ops) -> Send:
    """`POST /v1/events` with an event that gets an audit row of its own."""
    event = ops.scene.wg_event(ops.scene.writer)
    return lambda: int(ops.scene.post(ops.scene.writer, event).status_code)


def _registration(ops: Ops) -> Send:
    body = ops.request(ops.session()[1])
    return lambda: int(ops.register(body).status_code)


def _push_with_an_audit_item(ops: Ops) -> Send:
    outbox = ops.outbox
    items = [outbox.output(1, outbox.session()[1]), outbox.audit(2, "runner.alert", ALERT, target_kind="device")]
    return lambda: int(outbox.push(*items).status_code)


def _push_with_an_audited_event(ops: Ops) -> Send:
    outbox = ops.outbox
    task, session = outbox.session()
    status = outbox.scene.wg_event(outbox.device, "session.status", task=task, session=session)
    items = [outbox.event(1, status), outbox.output(2, session)]
    return lambda: int(outbox.push(*items).status_code)


def _push_with_a_refused_item(ops: Ops) -> Send:
    outbox = ops.outbox
    items = [outbox.output(1, outbox.session()[1]), outbox.audit(2, "runner.alert", {**ALERT, "value": "many"})]
    return lambda: int(outbox.push(*items, extensions={"contract": False}).status_code)


WRITERS: list[Callable[[Ops], Send]] = [
    _posted_event,
    _registration,
    _push_with_an_audit_item,
    _push_with_an_audited_event,
    _push_with_a_refused_item,
]


@pytest.mark.parametrize("writer", WRITERS, ids=lambda writer: writer.__name__.strip("_"))
def test_a_writer_that_waits_for_the_audit_lock_holds_no_scope_head(ops: Ops, writer: Callable[[Ops], Send]) -> None:
    """Another scope's writer holds the audit lock. Before, the waiting writer held its workgroup's scope head
    meanwhile (`LockNotAvailable` here), so every other append of the workgroup waited for that other scope."""
    outbox = ops.outbox
    # the first event of the workgroup makes the row of its head
    outbox.scene.append(outbox.device, outbox.scene.session_event(outbox.device, outbox.session()[1]))
    send = writer(ops)
    answers: list[int] = []
    waiting = threading.Thread(target=lambda: answers.append(send()))
    with outbox.hub.pool.connection() as other, other.transaction():
        other.execute(HOLD_AUDIT, (AUDIT_LOCK,))
        waiting.start()
        until_waiting(outbox.hub.pool, what="the writer (for the audit lock)")
        with outbox.hub.pool.connection() as append, append.transaction():
            try:
                free = append.execute(HEAD_FREE, (outbox.desk.wg,)).fetchall()
            except psycopg.errors.LockNotAvailable:
                free = []
    waiting.join(30)
    assert answers == [200]
    assert free, "the writer holds the scope head of its workgroup while it waits for a writer of another scope"
    rows = outbox.desk.rows(EVENTS, outbox.desk.wg)
    assert [seq for _id, seq in rows] == list(range(1, len(rows) + 1))
    assert outbox.desk.rows("SELECT seq FROM hub.scope_head WHERE scope_id = %s", outbox.desk.wg) == [(len(rows),)]


def test_the_seqs_stay_gapless_with_registrations_and_pushes_at_once(ops: Ops) -> None:
    outbox = ops.outbox
    first, second = outbox.session()[1], outbox.session(outbox.scene.other_device)[1]
    failed: list[BaseException] = []
    wanted: list[str] = []

    def running(step: Callable[[int], None]) -> Callable[[], None]:
        def run() -> None:
            try:
                for turn in range(8):
                    step(turn)
            except BaseException as error:  # reported below
                failed.append(error)

        return run

    def registered(_turn: int) -> None:
        body = ops.request(first)
        answer = ops.register(body)
        assert answer.json() == {"state": "accepted"}, answer.text
        wanted.append(body["params_event"]["header"]["id"])

    def pushed(turn: int) -> None:
        events = [outbox.scene.session_event(outbox.scene.other_device, second) for _ in range(2)]
        items = [outbox.event(2 * turn + at, event) for at, event in enumerate(events, start=1)]
        answer = outbox.push(*items, device=outbox.scene.other_device)
        assert {result["status"] for result in answer.json()["results"]} == {"ok"}, answer.text
        wanted.extend(event["header"]["id"] for event in events)

    threads = [threading.Thread(target=running(step)) for step in (registered, pushed)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert failed == []
    rows = outbox.desk.rows(EVENTS, outbox.desk.wg)
    assert [seq for _id, seq in rows] == list(range(1, 25))
    assert sorted(event for event, _seq in rows) == sorted(wanted)
    assert outbox.desk.rows("SELECT seq FROM hub.scope_head WHERE scope_id = %s", outbox.desk.wg) == [(24,)]


@pytest.fixture
def announced(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The IDs of the stored events the route announces itself: those no item of the push announces."""
    found: list[str] = []

    def noted(events: Any) -> None:
        found.extend(event.id for event in events)
        notify.announce(events)

    monkeypatch.setattr(routes, "announce", noted)
    return found


def test_a_push_that_fails_behind_its_events_keeps_them_once_and_the_next_push_is_ok(
    outbox: Outbox, announced: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    session = outbox.session()[1]
    event = outbox.scene.session_event(outbox.device, session)
    items = [outbox.event(1, event), outbox.audit(2, "runner.alert", ALERT, target_kind="device")]

    def lost(*_args: Any, **_kwargs: Any) -> Any:
        raise psycopg.OperationalError("lost")

    with monkeypatch.context() as patch:
        patch.setattr(routes, "process", lost)
        assert outbox.push(*items).status_code >= 500
    stored = [(event["header"]["id"], 1)]
    assert outbox.desk.rows(EVENTS, outbox.desk.wg) == stored
    assert (outbox.position(), outbox.receipts()) == (0, [])  # nothing is acknowledged
    assert announced == [event["header"]["id"]]
    assert outbox.statuses(*items) == [(1, "ok", None), (2, "ok", None)]
    assert outbox.desk.rows(EVENTS, outbox.desk.wg) == stored
    assert outbox.desk.rows("SELECT count(*) FROM hub.audit WHERE action = 'runner.alert'") == [(1,)]
    assert announced == [event["header"]["id"]]


def test_an_event_behind_the_end_of_a_push_is_announced_and_ok_in_the_next_one(
    outbox: Outbox, announced: list[str]
) -> None:
    """Another push holds a work VM a `metrics` item names, so the push ends before that item (`claim_workvms`), while
    its events are stored already."""
    session, vm = outbox.session()[1], "wvm-0000f1a0"
    first, later = (outbox.scene.session_event(outbox.device, session) for _ in range(2))
    items = [
        outbox.event(1, first),
        outbox.audit(2, "runner.alert", ALERT, target_kind="device"),
        item(3, "metrics", {"samples": [sample("workvm", vm, outbox.now(), session_id=session)]}),
        outbox.event(4, later),
    ]
    with outbox.hub.pool.connection() as other, other.transaction():
        other.execute("SELECT pg_advisory_xact_lock(hashtextextended('hub.workvm:' || %s, 0))", (vm,))
        body = outbox.ok(*items)
    assert (body["acked_through"], [result["status"] for result in body["results"]]) == (2, ["ok", "ok"])
    assert announced == [later["header"]["id"]]
    assert [seq for seq, status, _error in outbox.statuses(*items[2:]) if status == "ok"] == [3, 4]
    assert outbox.desk.rows(EVENTS, outbox.desk.wg) == [(first["header"]["id"], 1), (later["header"]["id"], 2)]


def test_a_registration_whose_params_event_was_stored_meanwhile_is_decided_with_it(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = ops.request(ops.session()[1])
    event = body["params_event"]
    sent: list[int] = []

    def overtaken(*args: Any, **kwargs: Any) -> Any:
        sent.append(1)
        if len(sent) == 1:
            ops.scene.append(ops.device, event)  # another call stores it between the checks and the last statement
        return store.send_events(*args, **kwargs)

    monkeypatch.setattr(registration, "send_events", overtaken)
    answer = ops.register(body)
    assert (answer.status_code, answer.json()) == (200, {"state": "accepted"})
    assert ops.desk.rows(EVENTS, ops.desk.wg) == [(event["header"]["id"], 1)]
    found = ops.desk.rows("SELECT params_event_id::text FROM hub.operation WHERE id = %s", body["operation_id"])
    assert found == [(event["header"]["id"],)]
    assert ops.desk.rows("SELECT count(*) FROM hub.operation") == [(1,)]


@pytest.mark.timing
def test_a_push_beside_a_writer_that_waits_for_another_scope(outbox: Outbox, monkeypatch: pytest.MonkeyPatch) -> None:
    other_device, done = outbox.scene.other_device, timing.statement_done
    first, second = outbox.session()[1], outbox.session(other_device)[1]
    waits: list[float] = []
    requests: list[float] = []
    early = 0

    def measured(query: Any, seconds: float, **options: Any) -> None:
        """The statements that take a scope head, and the waits of the pipelines that hold one."""
        done(query, seconds, **options)
        owner, fixed = timing.CURRENT.get(), options.get("fixed")
        text = fixed.text if fixed is not None else str(query)
        if owner is not None and owner.route == ROUTE and ("scope_head" in text or text == timing.PIPELINE_WAIT):
            waits.append(seconds * 1000)

    def push(answers: list[int], *items: Any, device: Any) -> None:
        begun = time.perf_counter()
        answers.append(outbox.push(*items, device=device).status_code)
        if device is other_device:
            requests.append((time.perf_counter() - begun) * 1000)

    monkeypatch.setattr(timing, "statement_done", measured)
    for turn in range(ROUNDS):
        alert = outbox.audit(2 * turn + 2, "runner.alert", ALERT, target_kind="device")
        audited = [outbox.output(2 * turn + 1, first), alert]
        batched = outbox.output(turn + 1, second, device=other_device)
        answers: list[int] = []
        waiting = threading.Thread(target=push, args=(answers, *audited), kwargs={"device": outbox.device})
        beside = threading.Thread(target=push, args=(answers, batched), kwargs={"device": other_device})
        with outbox.hub.pool.connection() as other, other.transaction():
            other.execute(HOLD_AUDIT, (AUDIT_LOCK,))
            waiting.start()
            until_waiting(outbox.hub.pool, what="the audited push (for the audit lock)")
            until = time.monotonic() + HOLD_SECONDS
            beside.start()
            beside.join(max(0.0, until - time.monotonic()))
            early += not beside.is_alive()
        for thread in (waiting, beside):
            thread.join(30)
        assert answers == [200, 200]
    print(
        f"\nscope-head-scene rounds={ROUNDS} other_scope_holds_ms={HOLD_SECONDS * 1000:.0f}"
        f" answered_meanwhile={early} slowest_head_wait_ms={max(waits):.1f}"
        f" request_ms={min(requests):.1f}..{max(requests):.1f}"
    )
    rows = outbox.desk.rows(EVENTS, outbox.desk.wg)
    assert [seq for _id, seq in rows] == list(range(1, 2 * ROUNDS + 1))
