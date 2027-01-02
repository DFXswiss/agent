"""U-HUB-outbox-later (ADR-048, a push that waits is answered at once): a push with `later` that waits for its turn is
answered with an ID, and the device gets the push's own answer with it (`agent_hub.outbox.later`). `queued` acknowledges
nothing, a copy of a waiting push starts nothing, and no request of the two waits for a turn or for the audit lock."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import UUID

import pytest

from agent_hub.audit import turns
from agent_hub.outbox import later
from tests.platform.hub.core.test_read_log_wait import Pool, audit_lock_held, waiting_rows
from tests.platform.hub.events.support import Json
from tests.platform.hub.lock_waits import LIMIT, STEP
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.outbox.test_ahead import Start, both


@pytest.fixture
def turn(outbox: Outbox, monkeypatch: pytest.MonkeyPatch) -> Iterator[threading.Event]:
    """No push gets its turn before this event is set. What still runs ends within the test that began it."""
    free = threading.Event()
    for found in (turns.PUSHES, turns.REGISTRATIONS):
        monkeypatch.setattr(found, "run", _held(found.run, free))
    yield free
    free.set()
    ended()


def _held(run: Callable[..., Any], free: threading.Event) -> Callable[..., Any]:
    async def held(work: Callable[[], Any]) -> Any:
        while not free.is_set():
            await asyncio.sleep(STEP)
        return await run(work)

    return held


@pytest.fixture
def patient(monkeypatch: pytest.MonkeyPatch) -> None:
    """The requests wait for the push itself, however slow the machine is."""
    monkeypatch.setattr(later, "ANSWER_SECONDS", LIMIT)
    monkeypatch.setattr(later, "HOLD_SECONDS", LIMIT)


def ended() -> None:
    until = time.monotonic() + LIMIT
    while not all(push.work.done() for pushes in list(later._PUSHES.values()) for push in list(pushes)):
        assert time.monotonic() < until
        time.sleep(STEP)


def queued(outbox: Outbox, *items: Json, device: Actor | None = None, **options: bool) -> str:
    """The ID of a push that waits."""
    response = outbox.push(*items, device=device, later=True, **options)
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"queued"}
    return str(response.json()["queued"])


def worked(outbox: Outbox, first: int = 1) -> list[Json]:
    """Two items of a push that needs a turn: one of them writes an audit row."""
    session = outbox.session()[1]
    return [outbox.usage(first, session), outbox.transition(first + 1, session, "idle")]


def oks(*numbers: int) -> Json:
    return {"acked_through": numbers[-1], "results": [{"origin_seq": seq, "status": "ok"} for seq in numbers]}


def test_a_push_that_waits_for_its_turn_is_answered_at_once_and_its_answer_fetched(
    outbox: Outbox, turn: threading.Event
) -> None:
    push = queued(outbox, *worked(outbox))
    assert outbox.answer(push).json() == {"queued": push}
    assert (outbox.position(), outbox.receipts()) == (0, [])  # nothing is stored, and nothing was acknowledged
    turn.set()
    ended()
    assert outbox.answer(push).json() == oks(1, 2)
    assert outbox.position() == 2
    assert outbox.answer(push).json() == oks(1, 2)  # the first answer may have got lost


def test_a_push_without_the_field_waits_for_its_turn_as_before(outbox: Outbox, turn: threading.Event) -> None:
    items = worked(outbox)
    with ThreadPoolExecutor(1) as caller:
        answer = caller.submit(outbox.push, *items)
        time.sleep(later.ANSWER_SECONDS * 3)
        assert not answer.done()
        turn.set()
        assert answer.result(LIMIT).json() == oks(1, 2)
    assert later._PUSHES == {}


def test_a_push_that_is_stored_in_time_needs_no_second_request(outbox: Outbox, patient: None) -> None:
    assert outbox.push(*worked(outbox), later=True).json() == oks(1, 2)


def test_a_copy_of_a_waiting_push_gets_its_id_and_starts_nothing(outbox: Outbox, turn: threading.Event) -> None:
    items = worked(outbox)
    push = queued(outbox, *items)
    assert queued(outbox, *items) == push
    assert queued(outbox, *items, *worked(outbox, first=3)) != push  # other items are a push of their own
    assert [len(pushes) for pushes in later._PUSHES.values()] == [2]


def test_a_copy_of_a_push_that_ended_is_read_from_the_database(
    outbox: Outbox, turn: threading.Event, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An answer of before never stands for what the hub holds now."""
    items = worked(outbox)
    push = queued(outbox, *items)
    turn.set()
    ended()
    monkeypatch.setattr(later, "ANSWER_SECONDS", LIMIT)
    replayed = {"acked_through": 2, "results": [{"origin_seq": seq, "status": "replayed"} for seq in (1, 2)]}
    assert outbox.push(*items, later=True).json() == replayed
    assert outbox.answer(push).json() == oks(1, 2)


def test_a_refusal_of_the_push_is_the_answer(outbox: Outbox, turn: threading.Event) -> None:
    push = queued(outbox, *worked(outbox, first=5))
    turn.set()
    ended()
    answer = outbox.answer(push)
    assert (answer.status_code, answer.json()["error"]) == (409, "origin_seq_gap")
    assert answer.json()["detail"] == {"expected": 1}


def test_a_refused_item_is_named_in_the_answer(outbox: Outbox, turn: threading.Event) -> None:
    push = queued(outbox, *worked(outbox), outbox.usage(3, new_id()))
    turn.set()
    ended()
    answer = outbox.answer(push).json()
    assert [result["status"] for result in answer["results"]] == ["ok", "ok", "rejected"]
    assert len(outbox.rejected_audit()) == 1


def test_only_the_device_that_sent_the_push_gets_its_answer(outbox: Outbox, turn: threading.Event) -> None:
    push = queued(outbox, *worked(outbox))
    for asked in (outbox.answer(push, device=outbox.scene.other_device), outbox.answer(new_id())):
        assert (asked.status_code, asked.json()["error"]) == (404, "not_found")
    assert outbox.answer(push).json() == {"queued": push}


def test_the_steps_of_a_start_ahead_wait_for_no_turn_either(outbox: Outbox, turn: threading.Event) -> None:
    start = Start(outbox)
    push = queued(outbox, *start.items(), device=start.device, ahead=True)
    assert start.state == "requested"
    turn.set()
    ended()
    assert outbox.answer(push, device=start.device).json() == {"acked_through": 0, "results": both("ok")}
    assert start.state == "vm_ready"


def test_neither_request_waits_for_a_writer_of_the_audit_chain(outbox: Outbox, hub_pool: Pool, patient: None) -> None:
    """Their own audit is the write log's row, which waits for its place while another transaction holds the lock: a
    push that only brings telemetry is stored and answered meanwhile, and so is the ask for its answer."""
    session = outbox.session()[1]
    outbox.hub.flush_read_log()
    before = len(waiting_rows(hub_pool))
    with ThreadPoolExecutor(1) as caller, audit_lock_held(hub_pool):
        pushed = caller.submit(outbox.push, outbox.usage(1, session), later=True)
        assert pushed.result(LIMIT).json() == oks(1)  # a regression waits for the lock here
        [[push]] = later._PUSHES.values()
        assert caller.submit(outbox.answer, str(push.id)).result(LIMIT).json() == oks(1)
        assert [row[1] for row in waiting_rows(hub_pool)[before:]] == ["request.write"] * 2
    outbox.hub.flush_read_log()
    routes = outbox.desk.rows(
        "SELECT detail->>'route' FROM hub.audit WHERE action = 'request.write' AND detail->>'route' LIKE %s"
        " ORDER BY seq",
        "/v1/device/outbox%",
    )
    assert [route for (route,) in routes] == ["/v1/device/outbox", "/v1/device/outbox/answer"]


def test_an_answer_is_kept_for_a_time_only(
    outbox: Outbox, turn: threading.Event, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(later, "KEEP_SECONDS", 0.0)
    push = queued(outbox, *worked(outbox))
    turn.set()
    until = time.monotonic() + LIMIT
    while later._PUSHES:
        assert time.monotonic() < until
        time.sleep(STEP)
    assert outbox.answer(push).status_code == 404  # the device sends the items again, as after a restart of the hub
    assert outbox.position() == 2


def test_the_process_keeps_a_bounded_number_of_answers_of_a_device(
    outbox: Outbox, patient: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(later, "MOST_KEPT", 2)
    session = outbox.session()[1]
    known: list[UUID] = []
    for seq in range(1, 5):
        assert outbox.push(outbox.usage(seq, session), later=True).json() == oks(seq)
        known += [push.id for pushes in later._PUSHES.values() for push in pushes if push.id not in known]
    [kept] = later._PUSHES.values()
    assert [push.id for push in kept] == known[-2:]
    assert [len(push.items) for push in kept] == [0, 0]  # the items are held only while the push runs


def test_a_hub_that_stops_waits_for_the_pushes_it_took(outbox: Outbox, turn: threading.Event) -> None:
    queued(outbox, *worked(outbox))
    portal = outbox.hub.base.portal
    assert portal is not None
    stopping = portal.start_task_soon(later.stop)
    time.sleep(0.1)
    assert not stopping.done()
    turn.set()
    stopping.result(LIMIT)
    assert later._PUSHES == {}
    assert outbox.position() == 2
