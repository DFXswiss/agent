"""U-HUB-capacity (timing, ADR-1191 sections 2 and 6, #1850): `POST /v1/device/work-start` while another transaction
holds the global audit lock, as every audit writer does (production 2026-12-19: 6,090 of 6,093 work starts over 100 ms,
the wait for that lock their slowest statement), or the placement lock, as every other placement does.

A writer holds the lock `HOLD_S` at a time; each request is sent while it is held and timed at the hub (`HubTime`,
ADR-1191 section 2), `TRIES` per path: the renewal of a live grant, the poll of a ticket before its retry time, the poll
of a held task (`moving`) and a `close` take neither lock (`starts._unjudged`), so each answers within `BOUND`.

A due poll, a new ticket and a `refuse` are judged: a judgement may grant, so it takes the placement lock, alone. Until
ML-19 that was the audit lock, and the request waited for the writer: 305 to 317 ms under this hold (V23 of
docs/platform/hub-call-inventory.md). Now a held audit lock changes nothing: the request judges its ticket and answers
the grant. Under a held placement lock it only tries that lock, answers that its ticket waits, and the hub's worker
judges the ticket right after the answer (`agent_hub.capacity.later`). Both answer within `BOUND`, for a start on the
caller's device, a placed `test.run` and a work VM placed anywhere alike; the statement budget of every test holds the
worker's statements to 100 ms too. The same at production volume: `test_work_start_timing.py`.

Every measured request comes after an unmeasured one of the same device, so it repeats a row of the write log
(`agent_hub.http.readlog`, a window of 300 s per key) and writes none. The first row of a window waits for its place in
the audit chain outside the request (`agent_hub.audit.readwait`; V23, V66), which its own tests measure.

A `close` whose ticket another transaction holds, a judgement for example, is answered within `BOUND` as well, and the
worker ends the ticket once the row is free. So is the poll of a closed ticket whose VM or run started on a placement.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.capacity import disk, later
from agent_hub.scheduler import occupancy
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.capacity.test_run_placement import REPORT as RUN_REPORT
from tests.platform.hub.capacity.test_run_placement import operation, run
from tests.platform.hub.capacity.test_run_placement import placed as run_placed
from tests.platform.hub.capacity.test_work_start import PATH, request, waits
from tests.platform.hub.capacity.test_work_start_disk import sized
from tests.platform.hub.capacity.test_work_start_locks import _held
from tests.platform.hub.capacity.test_work_start_placed import REPORT as WORK_REPORT
from tests.platform.hub.capacity.test_work_start_placed import announced
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime
from tests.platform.hub.tasks.support import Desk

pytestmark = [pytest.mark.timing, pytest.mark.usefixtures("work_start_tries")]
HOLD_S = 0.3
"""How long the writer holds the lock per request."""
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


def _under_the_lock(moves: Moves, hub_time: HubTime, body: dict[str, Any], *keys: int) -> tuple[float, dict[str, Any]]:
    """One request sent while a writer holds the locks `keys` for `HOLD_S`: its time at the hub and its answer."""
    client = moves.fleet.client(moves.short)
    before = len(hub_time.seconds)
    with ThreadPoolExecutor(max_workers=1) as worker, moves.desk.hub.pool.connection() as writer:
        with writer.transaction():
            for key in keys:
                writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (key,))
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
            f"WORK-START under a held lock, {name}: slowest {max(found) * 1000:.1f} ms at the hub, every call ms"
            f" {[round(value * 1000, 1) for value in found]}"
        )
    for name, found in figures.items():
        assert max(found) < BOUND, (name, found)


def test_polls_that_judge_nothing_answer_within_the_bound_under_both_held_locks(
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
            seconds, answer = _under_the_lock(moves, hub_time, body(index), AUDIT_LOCK, occupancy.LOCK)
            assert answer == {"state": expected}, (name, index, answer)
            figures[name].append(seconds)

    measure("renewal", lambda _i: request(granted), "grant")
    measure("waiting", lambda _i: request(waiting, 2), "waiting")
    measure("held", lambda _i: request(held, 3), "moving")
    measure("close", lambda i: request(granted, 100 + i, action="close"), "closed")
    _shown(figures)


@pytest.mark.parametrize("kind", ["work", "run", "placed"])
def test_a_close_answers_within_the_bound_while_its_ticket_is_held(scene: tuple[Moves, HubTime], kind: str) -> None:
    """Another transaction holds the ticket's row for `HOLD_S`, as a judgement or a report does until its commit."""
    moves, hub_time = scene
    _, session = moves.task(state="working")
    for device in (moves.short, moves.room):
        moves.desk.online(device, HUGE)
    if kind != "work":
        (run_placed if kind == "run" else announced)(moves, moves.short, moves.room)
    client = moves.fleet.client(moves.short)
    figures: dict[str, list[float]] = {f"{kind}, close of a held ticket": []}
    for index in range(TRIES):
        started = operation(moves, session) if kind == "run" else ""

        def body(action: str, ticket: int = index, of: str = started) -> dict[str, Any]:
            return run(session, of, ticket, action=action) if of else sized(session, ticket, 1, action=action)

        assert client.post(PATH, json=body("poll")).status_code == 200
        with ThreadPoolExecutor(max_workers=1) as worker, moves.desk.hub.pool.connection() as writer:
            with writer.transaction():
                writer.execute("SELECT 1 FROM hub.work_start WHERE closed_at IS NULL FOR UPDATE")
                since = time.monotonic()
                sent = worker.submit(client.post, PATH, json=body("close"))
                time.sleep(max(HOLD_S - (time.monotonic() - since), 0))
            assert later.POLL_AFTER in sent.result(timeout=20).json()
        figures[f"{kind}, close of a held ticket"].append(hub_time.seconds[-1])
        later.wait()
        assert moves.desk.rows("SELECT count(*) FROM hub.work_start WHERE closed_at IS NULL") == [(0,)]
    _shown(figures)


@pytest.mark.parametrize("kind", ["work", "run", "placed"])
def test_a_poll_of_a_started_placement_answers_within_the_bound_while_its_closed_ticket_is_held(
    scene: tuple[Moves, HubTime], kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The VM started, so the ticket is closed and its poll settles the placement under the ticket's row. `work`: placed
    while `work_vm_anywhere` was on and polled with it off (`starts._unjudged`): it waits for no row and names no
    placement it did not settle; the next poll does. The two other paths answer the placement they read."""
    moves, hub_time = scene
    _, session = moves.task(state="working")
    for device in (moves.short, moves.room):
        moves.desk.online(device, HUGE)
    (run_placed if kind == "run" else announced)(moves, moves.short, moves.room)
    client = moves.fleet.client(moves.short)
    body = run(session, operation(moves, session)) if kind == "run" else sized(session, 1, 1)
    placed = client.post(PATH, json=body).json()
    target = moves.short if placed["device_id"] == moves.short.id else moves.room
    for event in ("accepted", "started"):
        sent = {"placement_id": placed["placement_id"], "event": event}
        if kind == "run" and event == "started":
            sent["token"] = "a" * 32
        report = RUN_REPORT if kind == "run" else WORK_REPORT
        assert moves.fleet.client(target).post(report, json=sent).status_code == 200
    if kind == "work":
        monkeypatch.setattr("agent_hub.workplace.store.anywhere", lambda *_: False)
    running = {**placed, "placement_state": "running"}
    assert client.post(PATH, json=body).json() == running
    name = f"{kind}, poll of a held closed ticket"
    figures: dict[str, list[float]] = {name: []}
    for _ in range(TRIES):
        with ThreadPoolExecutor(max_workers=1) as worker, moves.desk.hub.pool.connection() as writer:
            with writer.transaction():
                writer.execute("SELECT 1 FROM hub.work_start WHERE session_id = %s FOR UPDATE", (session,))
                since = time.monotonic()
                asked = worker.submit(client.post, PATH, json=body)
                time.sleep(max(HOLD_S - (time.monotonic() - since), 0))
            answer = asked.result(timeout=20).json()
        figures[name].append(hub_time.seconds[-1])
        assert answer == ({"state": "waiting", later.POLL_AFTER: later.FIRST_POLL_MS} if kind == "work" else running)
        later.wait()
        assert client.post(PATH, json=body).json() == running
    _shown(figures)


GRANTED = ("grant", "placed")
HUGE = {**ROOM, disk.ROOM: 4096 * 1024, disk.RECLAIM: 0, disk.MAX: 188 * 1024}
"""A device with room for every start of `TRIES`."""
DUE = (
    "UPDATE hub.work_start SET target = NULL, granted_at = NULL, retry_at = %s, reason = 'busy' WHERE closed_at IS NULL"
)
"""Every open ticket waits and is due, as after a judgement whose retry time passed."""


@pytest.mark.parametrize("lock", ["audit", "placement"])
@pytest.mark.parametrize("kind", ["work", "run", "placed"])
def test_judged_starts_answer_within_the_bound_and_are_granted_under_the_audit_lock_or_right_after(
    scene: tuple[Moves, HubTime], kind: str, lock: str
) -> None:
    """A new ticket, a due poll and - for a grant on the caller's device, the only one it refuses itself - a `refuse`,
    each under the held lock, answered within the bound: judged in the request under a held audit lock; under a held
    placement lock the next poll after the writer let go finds the judgement."""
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
        seconds, answer = _under_the_lock(moves, hub_time, sent, AUDIT_LOCK if lock == "audit" else occupancy.LOCK)
        figures.setdefault(f"{lock}, {kind}, {name}", []).append(seconds)
        if lock == "audit":
            assert later.POLL_AFTER not in answer, answer
            assert answer["state"] in after, (name, answer)
            return
        assert later.FIRST_POLL_MS <= answer.pop(later.POLL_AFTER) <= later.POLL_MS, answer
        assert answer["state"] == ("unplaced" if kind == "run" else "waiting"), answer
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
