"""U-HUB-outbox-scope-head-waits (ADR-1191): no append of a workgroup waits for a writer of another scope.

Every event of a workgroup takes its `scope_seq` from one row (`hub.scope_head`), which its writer holds to the commit;
every writer of the audit chain, of any scope, holds the one audit lock to its commit. So a transaction that waits for
the audit lock while it holds a scope head lets every other append of the workgroup wait for a writer of another scope.
The lock order is the audit lock first (`agent_hub.events.store`, `agent_hub.outbox.process`,
`agent_hub.operations.register`).

- While a writer waits for the audit lock, the scope head of its workgroup is free, whichever way it came in.
- A push runs in consecutive parts, each complete in one transaction: an event is stored and announced exactly when its
  receipt is stored, whatever another push of the device carries, wherever the push fails or ends. A part acknowledges
  only what the push compared itself.
- The seqs of a scope stay gapless with every kind of writer at once.
- A registration whose params event another call stored meanwhile is decided with that event; a deadlock before or after
  that is run again as well.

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
from agent_hub.operations import routes as operation_routes
from agent_hub.outbox import handlers_event, process, routes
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
    """The IDs of the events the pushes announced after their commit."""
    found: list[str] = []

    def noted(events: Any) -> None:
        found.extend(event.id for event in events)
        notify.announce(events)

    monkeypatch.setattr(handlers_event, "announce", noted)
    return found


def _alert(outbox: Outbox, seq: int) -> Any:
    """An item that waits for the audit lock; with `apart` it never shares a part with an event."""
    return outbox.audit(seq, "runner.alert", ALERT, target_kind="device")


@pytest.fixture
def apart(monkeypatch: pytest.MonkeyPatch) -> None:
    """An `audit` item stands apart from events, as every item does that is none of `FREE_KINDS`."""
    monkeypatch.setattr(process, "FREE_KINDS", process.FREE_KINDS - {"audit"})


@pytest.mark.usefixtures("apart")
@pytest.mark.parametrize("moment", ["while the first part runs", "between two parts"])
def test_two_pushes_with_other_bytes_under_one_origin_seq_store_one_event(
    outbox: Outbox, announced: list[str], monkeypatch: pytest.MonkeyPatch, moment: str
) -> None:
    """Both pushes of the device carry another event under `origin_seq` 1. The first one's transaction stores its event
    with its receipt, so the second one finds the number taken, whenever it comes: it is refused, and nothing of it is
    stored or announced. Before, the event was committed without its receipt, and both events stayed."""
    session = outbox.session()[1]
    mine, other = (outbox.scene.session_event(outbox.device, session) for _ in range(2))
    answers: dict[str, Any] = {}
    calls: list[int] = []

    def push(name: str, event: Any) -> None:
        answers[name] = outbox.push(outbox.event(1, event), _alert(outbox, 2), pace=False)

    second = threading.Thread(target=push, args=("second", other))

    def interleaved(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 1 and moment == "while the first part runs":
            outcome = process.process(*args, **kwargs)
            second.start()
            until_waiting(outbox.hub.pool, what="the second push (for the device's stream row)")
            return outcome
        if len(calls) == 2 and moment == "between two parts":
            second.start()
            second.join(30)
        return process.process(*args, **kwargs)

    monkeypatch.setattr(routes, "process", interleaved)
    outbox.hub.clock.advance(1)
    push("first", mine)
    second.join(30)
    assert answers["first"].json() == {
        "acked_through": 2,
        "results": [{"origin_seq": 1, "status": "ok"}, {"origin_seq": 2, "status": "ok"}],
    }
    assert (answers["second"].status_code, answers["second"].json()) == (409, {"error": "origin_seq_conflict"})
    assert outbox.desk.rows(EVENTS, outbox.desk.wg) == [(mine["header"]["id"], 1)]
    assert announced == [mine["header"]["id"]]
    assert outbox.receipts() == [(1, "event", "ok", None), (2, "audit", "ok", None)]
    assert outbox.desk.rows("SELECT count(*) FROM hub.audit WHERE action = 'runner.alert'") == [(1,)]


@pytest.mark.usefixtures("apart")
@pytest.mark.parametrize("conflict", [True, False], ids=["another event", "the same event and one more"])
def test_a_part_acknowledges_nothing_behind_it_that_another_push_stored_meanwhile(
    outbox: Outbox, monkeypatch: pytest.MonkeyPatch, conflict: bool
) -> None:
    """The first push read the stream position for its second part, which takes item 2 alone. Before it locks the
    stream, another push of the device stores item 2 and an event 3. The first push has not compared its own item 3 by
    then, so it must not acknowledge it: with other bytes the runner would drop an event the hub never stored. Before,
    the answer was `acked_through` 3 without a result for item 3 (4, behind its last item, with the same event)."""
    session = outbox.session()[1]
    events = [outbox.scene.session_event(outbox.device, session) for _ in range(4)]
    mine = [outbox.event(1, events[0]), _alert(outbox, 2), outbox.event(3, events[1])]
    other = [mine[1], outbox.event(3, events[2])] if conflict else [*mine[1:], outbox.event(4, events[3])]
    seen = process.seen
    answers: list[Any] = []
    calls: list[int] = []

    def interleaved(*args: Any) -> Any:
        found = seen(*args)
        calls.append(1)
        if len(calls) == 2:  # the read of the second part, before its lock
            beside = threading.Thread(target=lambda: answers.append(outbox.push(*other, pace=False)))
            beside.start()
            beside.join(30)
        return found

    monkeypatch.setattr(process, "seen", interleaved)
    outbox.hub.clock.advance(1)
    body = outbox.push(*mine, pace=False).json()
    assert answers[0].json()["acked_through"] == (3 if conflict else 4)
    ok, again = {"origin_seq": 1, "status": "ok"}, {"origin_seq": 2, "status": "replayed"}
    if conflict:
        assert body == {"acked_through": 2, "results": [ok, again]}
        # the runner pushes the rest from there and learns of the conflict
        refused = outbox.push(mine[2])
        assert (refused.status_code, refused.json()) == (409, {"error": "origin_seq_conflict"})
        stored = [events[0], events[2]]
    else:
        assert body == {"acked_through": 3, "results": [ok, again, {"origin_seq": 3, "status": "replayed"}]}
        stored = [events[0], events[1], events[3]]
    rows = outbox.desk.rows(EVENTS, outbox.desk.wg)
    assert rows == [(event["header"]["id"], at) for at, event in enumerate(stored, start=1)]
    assert outbox.desk.rows("SELECT count(*) FROM hub.audit WHERE action = 'runner.alert'") == [(1,)]


@pytest.mark.usefixtures("apart")
def test_a_part_that_fails_leaves_the_parts_before_it_acknowledged_and_nothing_of_itself(
    outbox: Outbox, announced: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    session = outbox.session()[1]
    first, later = (outbox.scene.session_event(outbox.device, session) for _ in range(2))
    items = [outbox.event(1, first), _alert(outbox, 2), outbox.event(3, later)]
    ids = [first["header"]["id"], later["header"]["id"]]

    def lost(*args: Any, **kwargs: Any) -> Any:
        outcome = process.process(*args, **kwargs)
        if kwargs["before"] is not None:
            raise psycopg.OperationalError("lost")  # behind every write of the part
        return outcome

    with monkeypatch.context() as patch:
        patch.setattr(routes, "process", lost)
        body = outbox.ok(*items)
    assert body == {"acked_through": 1, "results": [{"origin_seq": 1, "status": "ok"}]}
    assert (outbox.position(), outbox.receipts()) == (1, [(1, "event", "ok", None)])
    assert outbox.desk.rows(EVENTS, outbox.desk.wg) == [(ids[0], 1)]
    assert outbox.desk.rows("SELECT count(*) FROM hub.audit WHERE action = 'runner.alert'") == [(0,)]
    assert announced == ids[:1]
    # the runner pushes the rest from there; a push of all of them again finds the first one's receipt
    assert outbox.statuses(*items) == [(1, "replayed", None), (2, "ok", None), (3, "ok", None)]
    assert outbox.desk.rows(EVENTS, outbox.desk.wg) == [(ids[0], 1), (ids[1], 2)]
    assert outbox.desk.rows("SELECT count(*) FROM hub.audit WHERE action = 'runner.alert'") == [(1,)]
    assert announced == ids


def test_the_failure_of_the_first_part_is_the_answer_and_stores_nothing(
    outbox: Outbox, announced: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    items = [outbox.output(1, outbox.session()[1]), _alert(outbox, 2)]

    def lost(*args: Any, **kwargs: Any) -> Any:
        process.process(*args, **kwargs)
        raise psycopg.OperationalError("lost")

    with monkeypatch.context() as patch:
        patch.setattr(routes, "process", lost)
        assert outbox.push(*items).status_code >= 500
    assert (outbox.position(), outbox.receipts(), announced) == (0, [], [])
    assert outbox.desk.rows(EVENTS, outbox.desk.wg) == []
    # a gap behind the first part refuses the whole push as well, before any write
    refused = outbox.push(items[0], _alert(outbox, 2), outbox.output(4, outbox.session()[1]))
    assert (refused.status_code, refused.json()["error"]) == (409, "origin_seq_gap")
    assert (outbox.position(), outbox.receipts(), announced) == (0, [], [])
    assert outbox.desk.rows(EVENTS, outbox.desk.wg) == []


@pytest.mark.usefixtures("apart")
@pytest.mark.parametrize("audited", [False, True], ids=["one part", "two parts"])
def test_nothing_behind_the_end_of_a_push_is_stored_or_announced(
    outbox: Outbox, announced: list[str], audited: bool
) -> None:
    """Another push holds a work VM a `metrics` item names, so the push ends before that item (`claim_workvms`): the
    event behind it stays with the runner. Before, a push in two transactions had stored and announced it already."""
    session, vm = outbox.session()[1], "wvm-0000f1a0"
    first, later = (outbox.scene.session_event(outbox.device, session) for _ in range(2))
    items = [
        outbox.event(1, first),
        _alert(outbox, 2) if audited else outbox.usage(2, session),
        item(3, "metrics", {"samples": [sample("workvm", vm, outbox.now(), session_id=session)]}),
        outbox.event(4, later),
    ]
    with outbox.hub.pool.connection() as other, other.transaction():
        other.execute("SELECT pg_advisory_xact_lock(hashtextextended('hub.workvm:' || %s, 0))", (vm,))
        body = outbox.ok(*items)
        assert (body["acked_through"], [result["status"] for result in body["results"]]) == (2, ["ok", "ok"])
        assert outbox.position() == 2
        assert outbox.desk.rows(EVENTS, outbox.desk.wg) == [(first["header"]["id"], 1)]
        assert announced == [first["header"]["id"]]
    assert outbox.statuses(*items[2:]) == [(3, "ok", None), (4, "ok", None)]
    assert outbox.desk.rows(EVENTS, outbox.desk.wg) == [(first["header"]["id"], 1), (later["header"]["id"], 2)]
    assert announced == [first["header"]["id"], later["header"]["id"]]


@pytest.mark.usefixtures("apart")
def test_a_push_of_more_parts_than_allowed_ends_early_and_goes_on_with_the_next(
    outbox: Outbox, announced: list[str]
) -> None:
    session = outbox.session()[1]
    pairs = process.PARTS  # an event and an item that waits, in turn: twice the parts a push may run
    items = [outbox.output(seq, session) if seq % 2 else _alert(outbox, seq) for seq in range(1, 2 * pairs + 1)]
    begun = time.perf_counter()
    body = outbox.ok(*items)
    print(f"\nscope-head-parts parts={process.PARTS} request_ms={(time.perf_counter() - begun) * 1000:.1f}")
    assert (body["acked_through"], len(body["results"])) == (process.PARTS, process.PARTS)
    assert len(outbox.receipts()) == outbox.position() == process.PARTS
    rest = outbox.statuses(*items[body["acked_through"] :])
    assert rest == [(seq, "ok", None) for seq in range(process.PARTS + 1, 2 * pairs + 1)]
    rows = outbox.desk.rows(EVENTS, outbox.desk.wg)
    assert rows == [(event["body"]["event"]["header"]["id"], at) for at, event in enumerate(items[::2], start=1)]
    assert announced == [event for event, _seq in rows]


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


@pytest.mark.parametrize("failures", [("40P01", "23505"), ("23505", "40P01")], ids=["deadlock first", "event first"])
def test_a_registration_survives_a_deadlock_and_an_event_stored_meanwhile_in_either_order(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, failures: tuple[str, str]
) -> None:
    """Each of the two is run again once, also behind the other; the same one twice is the hub's failure."""
    left: list[str] = []

    def failing(connection: Any, *args: Any, **kwargs: Any) -> Any:
        if left:
            state = left.pop(0)
            connection.execute(f"DO $$ BEGIN RAISE EXCEPTION 'x' USING ERRCODE = '{state}', TABLE = 'event'; END $$")
        return registration.register(connection, *args, **kwargs)

    monkeypatch.setattr(operation_routes, "register", failing)
    session = ops.session()[1]
    left.extend(failures)
    answer = ops.register(ops.request(session))
    assert (answer.status_code, answer.json(), left) == (200, {"state": "accepted"}, [])
    for state in failures:
        left.extend((state, state))
        assert ops.register(ops.request(session)).status_code >= 500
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
