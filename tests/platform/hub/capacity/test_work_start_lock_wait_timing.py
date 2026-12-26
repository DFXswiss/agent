"""U-HUB-capacity (timing, ADR-1191 sections 2 and 6, #1850): `POST /v1/device/work-start` while another transaction
holds the global audit lock, as every audit writer does (production 2026-12-19: 6,090 of 6,093 work starts over 100 ms,
the wait for that lock their slowest statement).

A writer holds the audit lock `HOLD_S` at a time; each request is sent while it is held and timed at the hub
(`HubTime`, ADR-1191 section 2), `TRIES` per path: the renewal of a live grant, the poll of a ticket before its retry
time, the poll of a held task (`moving`) and a `close` take no placement lock (`starts._unjudged`), so each answers
within `BOUND` while the lock is held.

A due poll, a new ticket and a `refuse` are judged: a judgement may grant, so it takes the placement lock. Until ML-19
the request waited for the writer: 305 to 317 ms under this hold (V23 of docs/platform/hub-call-inventory.md). Now it
only tries the lock, answers that its ticket waits, and the hub's worker judges the ticket right after the answer
(`agent_hub.capacity.later`), so these paths answer within `BOUND` as well, for a start on the caller's device, a placed
`test.run` and a work VM placed anywhere alike; the statement budget of every test holds the worker's statements to
100 ms too. Each ticket has its grant once the writer let go. The same at production volume:
`test_work_start_timing.py`.

Every measured request comes after an unmeasured one of the same device, so it repeats a row of the write log
(`agent_hub.http.readlog`, a window of 300 s per key) and writes none. The first row of a window waits for the same lock
for a cause of its own (V23, V66), which pull request #2845 repairs and measures.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.capacity import disk, later
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.capacity.test_run_placement import operation, run
from tests.platform.hub.capacity.test_run_placement import placed as run_placed
from tests.platform.hub.capacity.test_work_start import PATH, request, waits
from tests.platform.hub.capacity.test_work_start_disk import sized
from tests.platform.hub.capacity.test_work_start_locks import _held
from tests.platform.hub.capacity.test_work_start_placed import announced
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime
from tests.platform.hub.tasks.support import Desk

pytestmark = [pytest.mark.timing, pytest.mark.usefixtures("work_start_tries")]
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


def _under_the_lock(moves: Moves, hub_time: HubTime, body: dict[str, Any]) -> tuple[float, dict[str, Any]]:
    """One request sent while a writer holds the audit lock `HOLD_S`: its time at the hub and its answer."""
    client = moves.fleet.client(moves.short)
    before = len(hub_time.seconds)
    with ThreadPoolExecutor(max_workers=1) as worker, moves.desk.hub.pool.connection() as writer:
        with writer.transaction():
            writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            started = time.monotonic()
            sent = worker.submit(client.post, PATH, json=body)
            time.sleep(max(HOLD_S - (time.monotonic() - started), 0))
        answer = sent.result(timeout=20)
    assert answer.status_code == 200, answer.text
    assert len(hub_time.seconds) == before + 1
    return hub_time.seconds[-1], dict(answer.json())


def _shown(figures: dict[str, list[float]]) -> None:
    for name, found in figures.items():
        print(
            f"WORK-START under a held audit lock, {name}: slowest {max(found) * 1000:.1f} ms at the hub, every call ms"
            f" {[round(value * 1000, 1) for value in found]}"
        )
    for name, found in figures.items():
        assert max(found) < BOUND, (name, found)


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
            seconds, answer = _under_the_lock(moves, hub_time, body(index))
            assert answer == {"state": expected}, (name, index, answer)
            figures[name].append(seconds)

    measure("renewal", lambda _i: request(granted), "grant")
    measure("waiting", lambda _i: request(waiting, 2), "waiting")
    measure("held", lambda _i: request(held, 3), "moving")
    measure("close", lambda i: request(granted, 100 + i, action="close"), "closed")
    _shown(figures)


GRANTED = ("grant", "placed")
HUGE = {**ROOM, disk.ROOM: 4096 * 1024, disk.RECLAIM: 0, disk.MAX: 188 * 1024}
"""A device with room for every start of `TRIES`."""
DUE = (
    "UPDATE hub.work_start SET target = NULL, granted_at = NULL, retry_at = %s, reason = 'busy' WHERE closed_at IS NULL"
)
"""Every open ticket waits and is due, as after a judgement whose retry time passed."""


@pytest.mark.parametrize("kind", ["work", "run", "placed"])
def test_judged_starts_answer_within_the_bound_and_are_granted_right_after(
    scene: tuple[Moves, HubTime], kind: str
) -> None:
    """A new ticket, a due poll and - for a grant on the caller's device, the only one it refuses itself - a `refuse`,
    each under the held lock: answered within the bound; once the writer let go, the next poll finds the judgement."""
    moves, hub_time = scene
    _, session = moves.task(state="working")
    for device in (moves.short, moves.room):
        moves.desk.online(device, HUGE)
    if kind == "work":
        moves.desk.offline(moves.room)
    else:
        (run_placed if kind == "run" else announced)(moves, moves.short, moves.room)
    client = moves.fleet.client(moves.short)
    operations: dict[int, str] = {}
    figures: dict[str, list[float]] = {}

    def body(ticket: int, action: str = "poll") -> dict[str, Any]:
        if kind != "run":
            return sized(session, ticket, 1, action=action)
        if ticket not in operations:
            operations[ticket] = operation(moves, session)
        return run(session, operations[ticket], ticket, action=action)

    def under(name: str, sent: dict[str, Any], after: tuple[str, ...]) -> None:
        seconds, answer = _under_the_lock(moves, hub_time, sent)
        assert answer.pop(later.POLL_AFTER) == later.POLL_AFTER_MS, answer
        assert answer["state"] == ("unplaced" if kind == "run" else "waiting"), answer
        figures.setdefault(f"{kind}, {name}", []).append(seconds)
        later.wait()
        judged = client.post(PATH, json={**sent, "action": "poll"}).json()
        assert judged["state"] in after, (name, judged)

    # opens the window of the write log (module docstring): every request below only counts in it
    assert client.post(PATH, json=body(999, "close")).json() == {"state": "closed"}
    for index in range(TRIES):
        under("new ticket", body(index), GRANTED)
        assert client.post(PATH, json=body(index, "close")).json() == {"state": "closed"}
        ticket = 100 + index
        assert client.post(PATH, json=body(ticket)).json()["state"] in GRANTED
        for table in ("run_placement", "work_placement"):
            moves.desk.execute(
                f"UPDATE hub.{table} SET state = 'ended', reason = 'lost', ended_at = %s WHERE state = 'placed'",
                moves.now(),
            )
        moves.desk.execute(DUE, moves.now())
        under("due poll", body(ticket), GRANTED)
        if kind == "work":
            under("refuse", body(ticket, "refuse"), ("waiting",))
        assert client.post(PATH, json=body(ticket, "close")).json() == {"state": "closed"}
    _shown(figures)
