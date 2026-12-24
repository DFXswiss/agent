"""U-HUB-capacity (timing, ADR-1191 sections 2 and 6, #1850): `POST /v1/device/work-start` while another transaction
holds the global audit lock, as every audit writer does (production 2026-12-19: 6,090 of 6,093 work starts over 100 ms,
the wait for that lock their slowest statement).

A writer holds the audit lock `HOLD_S` at a time; each request is sent while it is held and timed at the hub
(`HubTime`, ADR-1191 section 2), `TRIES` per path: the renewal of a live grant, the poll of a ticket before its retry
time, the poll of a held task (`moving`) and a `close` take no placement lock (`starts._unjudged`), so each answers
within `BOUND` while the lock is held.

A due poll, a new ticket and a `refuse` are judged: a judgement may grant, so it takes the placement lock and waits for
the writer (`starts`, "Lock order"). That wait is the remaining part of the violation V23
(docs/platform/hub-call-inventory.md): its statement goes over 100 ms by construction, which the statement budget of
every test refuses, so it is measured with `_under_the_lock(..., judged=True)` outside this suite, as V23 says.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.capacity.test_work_start import PATH, request, waits
from tests.platform.hub.capacity.test_work_start_locks import _held, _wait_for_audit_waiter
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime
from tests.platform.hub.tasks.support import Desk

pytestmark = [pytest.mark.timing]
HOLD_S = 0.3
"""How long the writer holds the audit lock per request."""
TRIES = 10
BOUND = 0.1


@pytest.fixture
def scene(world: World, fleet: Fleet, monkeypatch: pytest.MonkeyPatch) -> tuple[Moves, HubTime]:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, ROOM)
    desk.online(desk.scene.other_device, ROOM)
    stack = desk.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(desk.hub.app, "middleware_stack", hub_time)
    return Moves(desk, fleet), hub_time


def _under_the_lock(
    moves: Moves, hub_time: HubTime, body: dict[str, Any], *, judged: bool = False
) -> tuple[float, str]:
    """One request sent while a writer holds the audit lock `HOLD_S`: its time at the hub and its answer. A judged
    request is seen waiting for the lock before the writer lets go."""
    client = moves.fleet.client(moves.short)
    before = len(hub_time.seconds)
    with ThreadPoolExecutor(max_workers=1) as worker, moves.desk.hub.pool.connection() as writer:
        with writer.transaction():
            writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            started = time.monotonic()
            sent = worker.submit(client.post, PATH, json=body)
            if judged:
                _wait_for_audit_waiter(moves)
            time.sleep(max(HOLD_S - (time.monotonic() - started), 0))
        answer = sent.result(timeout=20)
    assert answer.status_code == 200, answer.text
    assert len(hub_time.seconds) == before + 1
    return hub_time.seconds[-1], str(answer.json()["state"])


def test_polls_that_judge_nothing_answer_within_the_bound_under_a_held_audit_lock(
    scene: tuple[Moves, HubTime],
) -> None:
    moves, hub_time = scene
    _, granted = moves.task(state="working")
    _, waiting = moves.task(state="working")
    _, held = moves.task(state="working")
    moves.desk.offline(moves.room)
    client = moves.fleet.client(moves.short)
    assert client.post(PATH, json=request(granted)).json() == {"state": "grant"}
    assert waits(client.post(PATH, json=request(waiting, 2)).json()) == ("waiting", "busy")
    assert waits(client.post(PATH, json=request(held, 3)).json()) == ("waiting", "busy")
    _held(moves, held)
    figures: dict[str, list[float]] = {}

    def measure(name: str, body: Callable[[int], dict[str, Any]], expected: str) -> None:
        figures[name] = []
        for index in range(TRIES):
            seconds, state = _under_the_lock(moves, hub_time, body(index))
            assert state == expected, (name, index, state)
            figures[name].append(seconds)

    measure("renewal", lambda _i: request(granted), "grant")
    measure("waiting", lambda _i: request(waiting, 2), "waiting")
    measure("held", lambda _i: request(held, 3), "moving")
    measure("close", lambda i: request(granted, 100 + i, action="close"), "closed")
    for name, found in figures.items():
        print(
            f"WORK-START under a held audit lock, {name}: slowest {max(found) * 1000:.1f} ms at the hub, every call ms"
            f" {[round(value * 1000, 1) for value in found]}"
        )
    for name, found in figures.items():
        assert max(found) < BOUND, (name, found)
