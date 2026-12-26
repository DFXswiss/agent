"""The judgement of a work start whose request met a held placement lock (`agent_hub.capacity.later`, ML-19, V23 of the
hub call inventory), the try of that lock and its bounded wait (`agent_hub.scheduler.occupancy`).

A writer holds the global audit lock while a request is sent: the request answers at once that its ticket waits, with
`poll_after_ms`, and the hub's one worker judges the ticket once the writer let go. The next poll finds the judgement.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from itertools import pairwise
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_hub.audit.chain import AUDIT_LOCK, TRY_AUDIT_LOCK
from agent_hub.capacity import disk, later, starts
from agent_hub.runplace import store as runplace
from agent_hub.scheduler import occupancy
from agent_hub.sessions import taskstate
from agent_hub.sessions.effects import Effects
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.capacity.test_run_placement import operation, run
from tests.platform.hub.capacity.test_run_placement import placed as run_placed
from tests.platform.hub.capacity.test_work_start import PATH, waits
from tests.platform.hub.capacity.test_work_start_disk import sized
from tests.platform.hub.capacity.test_work_start_placed import announced
from tests.platform.hub.capacity.test_work_start_room_elsewhere import started_run
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.tasks.support import Desk

pytestmark = pytest.mark.usefixtures("work_start_tries")
GIB = 1024
ROOMY = {**ROOM, disk.ROOM: 150 * GIB, disk.RECLAIM: 0, disk.MAX: 188 * GIB}
NEVER = {**ROOM, disk.ROOM: 0, disk.RECLAIM: 0, disk.MAX: GIB}
"""A device whose disk never holds a work VM."""
LEFT = {"state": "waiting", later.POLL_AFTER: later.POLL_AFTER_MS}
KINDS = ["work", "run", "placed"]
"""A start on the caller's device, a placed `test.run` and a work VM placed anywhere (ML-18)."""


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, ROOMY)
    desk.online(desk.scene.other_device, ROOMY)
    return Moves(desk, fleet)


class Start:
    """One ticket of a session: its requests and its row."""

    def __init__(self, scene: Moves, kind: str, session: str, ticket: int = 1) -> None:
        self.scene, self.kind, self.session, self.ticket = scene, kind, session, ticket
        self.operation = operation(scene, session) if kind == "run" else ""

    def body(self, action: str = "poll", cpus: int = 1) -> dict[str, Any]:
        if self.kind == "run":
            return run(self.session, self.operation, self.ticket, cpus=cpus, action=action)
        return sized(self.session, self.ticket, cpus, action=action)

    def post(self, action: str = "poll", cpus: int = 1) -> Any:
        return self.scene.fleet.client(self.scene.short).post(PATH, json=self.body(action, cpus))

    def row(self, columns: str) -> tuple[Any, ...]:
        (found,) = self.scene.desk.rows(
            f"SELECT {columns} FROM hub.work_start WHERE session_id = %s AND ticket = %s",
            self.session,
            f"{self.ticket:016x}",
        )
        return found

    def request(self, action: str = "poll", cpus: int = 1) -> starts.Request:
        return starts.Request(**self.body(action, cpus))


def start(scene: Moves, kind: str) -> Start:
    """A start of a working session in the scene of its kind."""
    _, session = scene.task(state="working")
    for device in (scene.short, scene.room):  # a new task brings the devices online with `ROOM`
        scene.desk.online(device, ROOMY)
    if kind == "run":
        run_placed(scene, scene.short, scene.room)
    elif kind == "placed":
        announced(scene, scene.short, scene.room)
    else:
        scene.desk.offline(scene.room)
    return Start(scene, kind, session)


def left(kind: str) -> dict[str, Any]:
    return {**LEFT, "state": "unplaced", "reason": starts.PENDING} if kind == "run" else LEFT


GRANTED = {"work": "grant", "run": "placed", "placed": "placed"}


@contextmanager
def held(scene: Moves) -> Iterator[Any]:
    """Another transaction holds the global audit lock until the block ends."""
    with scene.desk.hub.pool.connection() as writer, writer.transaction():
        writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        yield writer


# --- the try and the bounded wait for the lock -----------------------------------------------------------------------


def test_a_free_lock_is_taken_at_once_and_again_by_its_holder(scene: Moves) -> None:
    with scene.desk.hub.pool.connection() as db, db.transaction():
        for _ in range(2):
            assert occupancy.try_lock(db)
            assert occupancy.lock_within(db, 1)


def test_a_try_of_a_held_lock_answers_at_once_and_the_transaction_goes_on(scene: Moves) -> None:
    with held(scene), scene.desk.hub.pool.connection() as db, db.transaction():
        db.execute("SET LOCAL statement_timeout = '5s'")  # a try that waited would fail here, never hang
        assert not occupancy.try_lock(db)
        assert db.execute("SELECT 1").fetchone() == (1,)


def test_a_held_lock_is_given_up_after_the_wait_and_the_transaction_goes_on(scene: Moves) -> None:
    """The caller keeps what it wrote and its own `lock_timeout`; it does not hold the lock."""
    with held(scene), scene.desk.hub.pool.connection() as db, db.transaction():
        db.execute("SET LOCAL lock_timeout = '7s'")
        begun = time.monotonic()
        assert not occupancy.lock_within(db, 20)
        assert time.monotonic() - begun >= 0.02
        assert db.execute("SELECT current_setting('lock_timeout')").fetchone() == ("7s",)


def test_a_lock_freed_within_the_wait_is_taken_and_the_setting_is_back(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The try before the wait finds the lock held (scripted), the wait finds it free; the caller holds it then."""
    monkeypatch.setattr(occupancy, "TRY_AUDIT_LOCK", "SELECT %s::bigint IS NULL")
    with scene.desk.hub.pool.connection() as db, db.transaction():
        db.execute("SET LOCAL lock_timeout = '7s'")
        assert occupancy.lock_within(db, 50)
        assert db.execute("SELECT current_setting('lock_timeout')").fetchone() == ("7s",)
        with scene.desk.hub.pool.connection() as other:
            assert other.execute(TRY_AUDIT_LOCK, (AUDIT_LOCK,)).fetchone() == (False,)


# --- the answer of the request ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_a_new_ticket_waits_in_its_place_and_is_granted_once_the_lock_is_free(scene: Moves, kind: str) -> None:
    found = start(scene, kind)
    with held(scene):
        assert found.post().json() == left(kind)
        # the ticket stands in the order of its device's starts, due, without a grant
        target, retry, reason = found.row("target, retry_at, reason")
        assert (target, retry, reason) == (None, scene.now(), starts.TURN if kind == "run" else None)
    later.wait()
    assert found.row("target IS NOT NULL") == (True,)
    assert found.post().json()["state"] == GRANTED[kind]


@pytest.mark.parametrize("kind", KINDS)
def test_a_due_poll_keeps_its_ticket_alive_and_is_judged_once_the_lock_is_free(scene: Moves, kind: str) -> None:
    found = start(scene, kind)
    with held(scene):
        found.post()
        later_on = scene.now() + timedelta(seconds=5)
        scene.desk.hub.clock.advance(5)
        assert found.post().json() == left(kind) | ({"reason": starts.TURN} if kind == "run" else {})
        assert found.row("expires_at") == (later_on + starts.LEASE,)
    later.wait()
    assert found.post().json()["state"] == GRANTED[kind]


def test_tickets_left_to_the_worker_keep_their_order(scene: Moves) -> None:
    """Without the measured figures the device holds one grant at a time: the ticket that came first has it."""
    first = start(scene, "work")
    _, other = scene.task(state="working")
    second = Start(scene, "work", other, 2)
    scene.desk.offline(scene.room)
    with held(scene):
        for one in (first, second):
            assert one.post().json() == LEFT
        later_started = first.row("seq") < second.row("seq")
    assert later_started
    later.wait()
    assert first.post().json() == {"state": "grant"}
    assert second.row("target, reason") == (None, "busy")


def test_two_starts_of_one_task_are_both_answered_while_the_first_is_left(scene: Moves) -> None:
    """The request takes neither the task's nor the session's row, so a start of the same task never answers `503`."""
    first = start(scene, "placed")
    second = Start(scene, "placed", first.session, 2)
    task = scene.desk.rows("SELECT task_id::text FROM hub.session WHERE id = %s", first.session)[0][0]
    with held(scene) as writer:
        assert taskstate.lock_task(writer, task) is not None
        assert [one.post().status_code for one in (first, second)] == [200, 200]
    later.wait()
    assert [one.post().json()["state"] for one in (first, second)] == ["placed", "placed"]


def test_a_refused_grant_is_given_back_at_once_and_the_refusal_is_judged(scene: Moves) -> None:
    found = start(scene, "work")
    assert found.post().json() == {"state": "grant"}
    with held(scene):
        assert found.post("refuse").json() == LEFT
        assert found.row("target, granted_at, reason") == (None, None, starts.REFUSED)
        # a poll of the refused ticket before its retry time judges nothing, so it needs no lock
        assert found.post().json() == {"state": "waiting"}
    later.wait()
    assert found.row("target, reason, retry_at") == (None, starts.REFUSED, scene.now() + starts.RETRY)
    assert found.row("room_elsewhere") == (False,)  # only a judgement records it
    scene.desk.hub.clock.advance(4)
    assert found.post().json() == {"state": "grant"}


@pytest.mark.parametrize("kind", ["work", "run"])
def test_a_refusal_of_a_ticket_the_hub_never_saw_answers_closed(scene: Moves, kind: str) -> None:
    found = start(scene, kind)
    with held(scene):
        assert found.post("refuse").json() == {"state": "closed"}
    assert scene.desk.rows("SELECT count(*) FROM hub.work_start") == [(0,)]


def test_a_refusal_of_a_placed_start_changes_nothing_of_its_grant(scene: Moves) -> None:
    """A placed start is refused by its target alone (`work-placements/report`): its live placement stays."""
    found = start(scene, "placed")
    assert found.post().json()["state"] == "placed"
    with held(scene):
        assert found.post("refuse").json() == LEFT
        assert found.row("target IS NOT NULL") == (True,)
    later.wait()
    assert found.post().json()["state"] == "placed"


def test_a_ticket_another_transaction_holds_is_left_as_it_is(scene: Moves) -> None:
    found = start(scene, "work")
    with held(scene):
        assert found.post().json() == LEFT
    later.wait()
    scene.desk.execute("UPDATE hub.work_start SET target = NULL, granted_at = NULL, retry_at = %s", scene.now())
    before = found.row("expires_at, retry_at, reason")
    with held(scene) as writer:
        writer.execute("SELECT 1 FROM hub.work_start WHERE session_id = %s FOR UPDATE", (found.session,))
        scene.desk.hub.clock.advance(1)
        assert found.post().json() == LEFT
        assert found.post("refuse").json() == LEFT
        assert found.row("expires_at, retry_at, reason") == before
    later.wait()


@pytest.mark.parametrize("kind", KINDS)
def test_a_start_of_a_session_that_ended_is_closed_without_the_lock(scene: Moves, kind: str) -> None:
    found = start(scene, kind)
    scene.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", found.session)
    with held(scene):
        assert found.post().json() == {"state": "closed"}


@pytest.mark.parametrize("state", ["suspended", "vm_assigning"])
@pytest.mark.parametrize("kind", ["work", "placed"])
def test_a_suspended_session_keeps_its_waiting_test_vm_without_the_lock(scene: Moves, kind: str, state: str) -> None:
    """The rule of the judged path (`starts.over`) holds for a request that leaves its judgement to the worker, and for
    the worker: while a `test.run` of the session runs its start waits and is granted, whatever the session's state."""
    found = start(scene, kind)
    started_run(scene, found.session)
    scene.desk.execute("UPDATE hub.session SET state = %s WHERE id = %s", state, found.session)
    with held(scene):
        assert found.post().json() == LEFT
    later.wait()
    assert found.row("target IS NOT NULL, closed_at") == (True, None)
    assert found.post().json()["state"] == GRANTED[kind]


@pytest.mark.parametrize("kind", ["work", "placed"])
def test_a_suspended_session_whose_test_run_ended_is_closed_without_the_lock(scene: Moves, kind: str) -> None:
    found = start(scene, kind)
    started_run(scene, found.session, state="succeeded")
    scene.desk.execute("UPDATE hub.session SET state = 'suspended' WHERE id = %s", found.session)
    with held(scene):
        assert found.post().json() == {"state": "closed"}
    assert scene.desk.rows("SELECT count(*) FROM hub.work_start") == [(0,)]


def test_the_checks_of_a_judged_request_hold_without_the_lock(scene: Moves) -> None:
    """Another size than its ticket's, a size the caller's class does not offer, and another operation."""
    found = start(scene, "work")
    with held(scene):
        assert found.post().json() == LEFT
        assert found.post(cpus=2).status_code == 400
        assert Start(scene, "work", found.session, 3).post(cpus=63).status_code == 400
        assert scene.desk.rows("SELECT count(*) FROM hub.work_start") == [(1,)]
    later.wait()


def test_a_run_ticket_stays_bound_to_its_operation(scene: Moves) -> None:
    found = start(scene, "run")
    with held(scene):
        assert found.post().json() == left("run")
        found.operation = operation(scene, found.session)
        assert found.post().status_code == 409
    later.wait()


def test_a_ticket_closed_meanwhile_is_left_to_its_next_poll(scene: Moves) -> None:
    """The race of `left`: the unlocked read found the ticket open, another request closed it before `left` read it."""
    found = start(scene, "work")
    assert found.post().json() == {"state": "grant"}
    assert found.post("close").json() == {"state": "closed"}
    task = scene.desk.rows("SELECT task_id FROM hub.session WHERE id = %s", found.session)[0][0]
    [(vm_class,)] = scene.desk.rows("SELECT vm_class FROM hub.device WHERE id = %s", scene.short.id)
    with scene.desk.hub.pool.connection() as db, db.transaction():
        answer = later.left(
            db,
            uuid.UUID(scene.short.id),
            found.request(),
            scene.now(),
            task_id=task,
            vm_class=vm_class,
            placed=False,
        )
    assert answer == LEFT
    assert found.post().json() == {"state": "closed"}


def test_a_size_only_a_placement_had_is_settled_without_the_lock(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """`starts._unoffered_placed`: a ticket the hub placed while `work_vm_anywhere` was on, in a size its caller's class
    does not offer, ends `impossible` once it comes back on the path of the caller's own grants."""
    found = start(scene, "placed")
    assert found.post().json()["state"] == "placed"
    scene.desk.execute("UPDATE hub.device SET vm_class = NULL WHERE id = %s", scene.short.id)
    monkeypatch.setattr("agent_hub.workplace.store.anywhere", lambda *_: False)
    with held(scene):
        assert found.post().json()["state"] == starts.IMPOSSIBLE
    assert scene.desk.rows("SELECT state, reason FROM hub.work_placement") == [("cancelled", "withdrawn")]


@pytest.mark.parametrize("kind", KINDS)
def test_a_wait_ends_although_every_poll_meets_the_held_lock(scene: Moves, kind: str) -> None:
    """The backstop belongs to a judgement; a ticket no judgement reached `later.GRACE` after it ends unjudged."""
    found = start(scene, kind)
    with held(scene):
        found.post()
    later.wait()
    scene.desk.execute("UPDATE hub.run_placement SET state = 'cancelled', reason = 'lost', ended_at = created_at")
    scene.desk.execute("UPDATE hub.work_placement SET state = 'cancelled', reason = 'lost', ended_at = created_at")
    waiting = "UPDATE hub.work_start SET target = NULL, granted_at = NULL, reason = 'disk', retry_at = %s"
    scene.desk.execute(waiting, scene.now())
    with held(scene):
        scene.desk.hub.clock.advance(int(starts.BACKSTOP.total_seconds()))
        assert later.POLL_AFTER in found.post().json()
        scene.desk.hub.clock.advance(int(later.GRACE.total_seconds()))
        answer = found.post().json()
        assert (answer["state"], answer["reason"]) == (starts.IMPOSSIBLE, starts.WAIT)
    later.wait()
    assert found.row("closed_at IS NOT NULL") == (True,)


# --- the worker ------------------------------------------------------------------------------------------------------


def never_fits(scene: Moves, kind: str) -> Start:
    """A start whose disk no device ever holds, judged by the worker: its row waits, due at once."""
    found = start(scene, kind)
    scene.desk.online(scene.short, NEVER)
    scene.desk.online(scene.room, NEVER)
    with held(scene):
        assert found.post().json() == left(kind)
    later.wait()
    assert found.row("closed_at, reason, retry_at") == (None, starts.DISK, scene.now())
    return found


@pytest.mark.parametrize("kind", KINDS)
def test_the_final_answer_reaches_the_runner(scene: Moves, kind: str) -> None:
    """The worker takes `impossible` back to its reason: with a free lock the next poll judges the ticket itself."""
    found = never_fits(scene, kind)
    answer = found.post().json()
    assert (answer["state"], answer["reason"]) == (starts.IMPOSSIBLE, starts.DISK)
    assert found.row("closed_at IS NOT NULL") == (True,)


@pytest.mark.parametrize("kind", KINDS)
def test_a_final_answer_is_delivered_although_the_next_poll_meets_the_held_lock_again(scene: Moves, kind: str) -> None:
    """The same answer as with a free lock, and the ticket keeps what the judgement recorded."""
    found = never_fits(scene, kind)
    elsewhere = found.row("room_elsewhere")
    with held(scene):
        answer = found.post().json()
        assert (answer["state"], answer["reason"]) == (starts.IMPOSSIBLE, starts.DISK)
        assert "can ever hold" in answer["message"]
        assert found.row("closed_at, reason, target") == (scene.now(), starts.DISK, None)
        assert found.row("room_elsewhere") == elsewhere
        assert found.post().json() == {"state": "closed"}
    later.wait()


def test_a_final_answer_older_than_a_judgement_stands_is_made_anew(scene: Moves) -> None:
    """A device got room since: after `starts.RETRY` the kept answer is no word on the ticket any more."""
    found = never_fits(scene, "placed")
    for device in (scene.short, scene.room):
        scene.desk.online(device, ROOMY)
    scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()) + 1)
    with held(scene):
        assert found.post().json() == LEFT
        assert found.row("closed_at") == (None,)
    later.wait()
    assert found.post().json()["state"] == "placed"


def test_a_final_answer_of_a_ticket_that_changed_since_is_never_delivered(scene: Moves) -> None:
    """Another judgement or refusal of the ticket writes its retry time: the kept answer is not about that ticket."""
    found = never_fits(scene, "work")
    scene.desk.hub.clock.advance(1)
    scene.desk.execute("UPDATE hub.work_start SET retry_at = %s", scene.now())
    with held(scene):
        assert found.post().json() == LEFT
        assert found.row("closed_at") == (None,)
    later.wait()
    assert found.post().json()["state"] == starts.IMPOSSIBLE  # judged anew, the disk is as before


@pytest.mark.parametrize("settled", [True, False])
def test_a_run_with_used_up_attempts_ends_although_its_poll_meets_the_held_lock(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, settled: bool
) -> None:
    """Its attempts never come back, so its end needs no judgement; an attempt whose lease ran out and that no request
    settled yet (`settled` False) counts as well."""
    monkeypatch.setattr(runplace, "RUN_ATTEMPTS", 1)
    found = start(scene, "run")
    assert found.post().json()["state"] == "placed"
    if settled:
        scene.desk.execute("UPDATE hub.run_placement SET state = 'lost', reason = 'device_lost', ended_at = created_at")
        waits_again = "UPDATE hub.work_start SET target = NULL, reason = 'refused', retry_at = %s"
        scene.desk.execute(waits_again, scene.now())
    else:
        scene.desk.hub.clock.advance(int(runplace.ATTEMPT_LEASE.total_seconds()) + 1)
    with held(scene):
        answer = found.post().json()
        assert (answer["state"], answer["reason"]) == (starts.IMPOSSIBLE, starts.WAIT)
        assert "could not be started on 1 devices" in answer["message"]
    later.wait()
    assert found.row("closed_at IS NOT NULL, target, reason") == (True, None, starts.REFUSED)
    assert scene.desk.rows("SELECT state FROM hub.run_placement") == [("lost",)]


def test_a_placement_whose_lease_ran_out_is_settled_without_the_lock(scene: Moves) -> None:
    """As the poll without the lock settles it; else its lapsed placement would hide every final answer."""
    found = start(scene, "placed")
    assert found.post().json()["state"] == "placed"
    scene.desk.hub.clock.advance(int(runplace.ATTEMPT_LEASE.total_seconds()) + 1)
    with held(scene):
        assert found.post().json() == LEFT
        assert scene.desk.rows("SELECT state FROM hub.work_placement") == [("lost",)]
        assert found.row("target") == (None,)
    later.wait()


def test_a_wait_the_worker_judged_names_its_reason_at_the_next_poll_that_meets_the_lock(scene: Moves) -> None:
    found = start(scene, "work")
    _, other = scene.task(state="working")
    scene.desk.offline(scene.room)
    assert Start(scene, "work", other, 2).post().json() == {"state": "grant"}
    with held(scene):
        assert found.post().json() == LEFT  # never judged yet
    later.wait()
    assert found.row("reason") == (starts.BUSY,)
    scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()))
    with held(scene):
        answer = found.post().json()
        assert answer.pop("held_back")["reason"] == starts.BUSY
        assert answer == LEFT
    later.wait()


def test_a_judgement_that_meets_a_held_row_is_tried_again(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    found = start(scene, "work")
    task = scene.desk.rows("SELECT task_id::text FROM hub.session WHERE id = %s", found.session)[0][0]
    tried: list[str | None] = []
    original = later._judged

    def judged(entry: later.Entry) -> Any:
        tried.append(original(entry))
        return tried[-1]

    monkeypatch.setattr(later, "_judged", judged)
    with scene.desk.hub.pool.connection() as writer, writer.transaction():
        assert taskstate.lock_task(writer, task) is not None
        with held(scene):
            assert found.post().json() == LEFT
        deadline = time.monotonic() + 5
        seen = len(tried)
        while len(tried) < seen + 2 and time.monotonic() < deadline:  # tried with the lock free, the task held
            time.sleep(0.01)
    later.wait()
    assert (tried[0], tried[-1]) == ("lock", None)
    assert "row" in tried
    assert found.post().json() == {"state": "grant"}


def test_each_try_of_the_worker_is_short_and_has_a_transaction_of_its_own(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lock held for long: the worker waits `WORKER_WAIT_MS` at most per try and holds no transaction in between, so
    neither a statement nor a snapshot of it lasts as long as the hold."""
    found = start(scene, "work")
    tries: list[tuple[int, Any]] = []
    within = occupancy.lock_within

    def counted(db: Any, wait_ms: int) -> bool:
        tries.append((wait_ms, db.execute("SELECT transaction_timestamp()").fetchone()[0]))
        return within(db, wait_ms)

    monkeypatch.setattr(occupancy, "lock_within", counted)
    with held(scene):
        assert found.post().json() == LEFT
        deadline = time.monotonic() + 5
        while len(tries) < 4 and time.monotonic() < deadline:
            time.sleep(0.005)
    later.wait()
    assert len(tries) >= 4
    assert {wait_ms for wait_ms, _began in tries} == {later.WORKER_WAIT_MS}
    began = [moment for _wait_ms, moment in tries]
    pause = timedelta(seconds=later.PAUSE_S)
    assert all(after - before >= pause for before, after in pairwise(began))
    assert found.post().json() == {"state": "grant"}


def test_a_ticket_is_judged_while_writers_take_the_lock_again_at_once(scene: Moves, migrated_db: HubDatabase) -> None:
    """Three writers hold the lock in turn and ask for it again right after each commit, so it is never free: a mere try
    never gets it, the worker's place in the lock's queue does, and the ticket is granted while the writers go on."""
    found = start(scene, "work")
    stop = threading.Event()
    turns: list[int] = []

    def writes(number: int) -> None:
        with migrated_db.connect(migrated_db.writer_role, autocommit=True) as writer:
            while not stop.is_set():
                with writer.transaction():
                    writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
                    turns.append(number)
                    time.sleep(0.01)

    def until(done: Callable[[], bool]) -> bool:
        deadline = time.monotonic() + 8
        while not done() and time.monotonic() < deadline:
            time.sleep(0.005)
        return done()

    with ThreadPoolExecutor(max_workers=3) as writers:
        running = [writers.submit(writes, number) for number in range(3)]
        try:
            assert until(lambda: set(turns) == {0, 1, 2})
            assert found.post().json() == LEFT
            assert until(lambda: found.row("target IS NOT NULL") == (True,))
            before = len(turns)
            assert until(lambda: len(turns) > before + 3)  # the writers never stopped
        finally:
            stop.set()
        for one in running:
            one.result(timeout=5)
    later.wait()
    assert found.post().json() == {"state": "grant"}


def test_a_judgement_nobody_asks_for_any_more_is_given_up_and_a_poll_brings_it_back(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    found = start(scene, "work")
    monkeypatch.setattr(later, "GIVE_UP_S", 0.0)
    with caplog.at_level(logging.WARNING, "agent_hub.capacity"), held(scene):
        assert found.post().json() == LEFT
        later.wait()
    assert [record.getMessage() for record in caplog.records] == ["work_start.judgement_left kind=work waited_s=0"]
    assert found.row("target, closed_at") == (None, None)
    assert found.post().json() == {"state": "grant"}


def test_a_long_wait_is_logged_once_while_the_runner_goes_on_asking(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Each poll renews the time the worker tries the ticket, never the time it waits: the log names the wait while the
    lock is held, once, and the ticket is granted after it."""

    def told() -> list[str]:  # the hub's other jobs may warn about the held lock as well
        return [text for one in caplog.records if (text := one.getMessage()).startswith("work_start.")]

    found = start(scene, "work")
    monkeypatch.setattr(later, "GIVE_UP_S", 0.5)
    with caplog.at_level(logging.WARNING, "agent_hub.capacity"):
        with held(scene):
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                assert found.post().json() == LEFT
                time.sleep(0.05)
            assert told() == ["work_start.judgement_left kind=work waited_s=0"]
        later.wait()
    assert len(told()) == 1
    assert found.session not in {str(key[1]) for key in later._waiting}
    assert found.post().json() == {"state": "grant"}


@pytest.mark.parametrize(("met", "order"), [("lock", "00001"), ("row", "01010")])
def test_a_held_lock_never_puts_a_younger_ticket_first_and_a_held_row_does(
    monkeypatch: pytest.MonkeyPatch, met: str, order: str
) -> None:
    """Three failed tries, an odd number: the older ticket is tried again first when it met the held lock, also when a
    newer request of it came during the try; behind the younger one when it met a held row."""
    context, device, session = cast(Any, None), uuid.uuid4(), uuid.uuid4()
    monkeypatch.setattr(later, "_pending", OrderedDict())
    monkeypatch.setattr(later, "_waiting", {})
    monkeypatch.setattr(later, "_drain", {"drain": Future()})
    monkeypatch.setattr(later, "PAUSE_S", 0.0)
    tried: list[str] = []

    def ask(ticket: str) -> None:
        asked = starts.Request(session_id=session, ticket=ticket * 16, cpus=1, kind="work", action="poll")
        later.queue(context, device, asked)

    def judged(entry: later.Entry) -> str | None:
        tried.append(entry.req.ticket[0])
        if len(tried) == 1 and met == "lock":
            ask("0")
        return met if len(tried) <= 3 else None

    monkeypatch.setattr(later, "_judged", judged)
    ask("0")
    ask("1")
    later._drained()
    assert "".join(tried) == order
    assert not later._waiting


def test_a_judgement_that_fails_never_stops_the_next(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    first = start(scene, "placed")
    second = Start(scene, "placed", first.session, 2)
    original = later.judge

    def judge(db: Any, device: Any, req: starts.Request, now: Any, **rest: Any) -> None:
        if req.ticket == f"{1:016x}":
            raise RuntimeError("broken")
        original(db, device, req, now, **rest)

    monkeypatch.setattr(later, "judge", judge)
    with caplog.at_level(logging.ERROR, "agent_hub.capacity"):
        with held(scene):
            assert [one.post().json() for one in (first, second)] == [LEFT, LEFT]
        later.wait()
    assert [record.getMessage() for record in caplog.records] == ["work_start.judgement_failed kind=work"]
    assert first.row("target, reason") == (None, None)
    assert second.row("target, reason") == (None, starts.TURN)  # judged: the older ticket is still due and goes first


def test_a_refusal_overtaken_by_a_judgement_voids_no_newer_grant(scene: Moves) -> None:
    found = start(scene, "work")
    assert found.post().json() == {"state": "grant"}
    context = scene.desk.hub.app.state.hub
    with scene.desk.hub.pool.connection() as db, db.transaction():
        occupancy.lock(db)
        device = uuid.UUID(scene.short.id)
        later.judge(db, device, found.request("refuse"), scene.now(), context=context, effects=Effects())
    assert found.post().json() == {"state": "grant"}


def test_a_judgement_the_hub_refuses_is_over_and_one_of_a_closed_pool_too(scene: Moves) -> None:
    found = start(scene, "work")
    context = scene.desk.hub.app.state.hub
    until = time.monotonic()
    foreign = later.Entry(context, uuid.UUID(scene.room.id), found.request(), until)  # not the session's device
    assert later._judged(foreign) is None
    closed = cast(Any, SimpleNamespace(pool=SimpleNamespace(closed=True)))
    assert later._judged(later.Entry(closed, foreign.device, foreign.req, until)) is None
    assert scene.desk.rows("SELECT count(*) FROM hub.work_start") == [(0,)]


def test_a_ticket_is_queued_once_and_a_refusal_is_never_replaced_by_a_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    pending: OrderedDict[later.Key, later.Entry] = OrderedDict()
    monkeypatch.setattr(later, "_pending", pending)
    monkeypatch.setattr(later, "_waiting", {})
    monkeypatch.setattr(later, "_drain", {"drain": Future()})  # a drain that takes nothing
    context, device, session = cast(Any, None), uuid.uuid4(), uuid.uuid4()

    def asked(action: Any, ticket: str = "0" * 16) -> starts.Request:
        return starts.Request(session_id=session, ticket=ticket, cpus=1, kind="work", action=action)

    later.after(context, device, asked("poll"), {"state": "waiting"})  # judged in its request
    assert not pending
    later.after(context, device, asked("poll"), LEFT)
    later.queue(context, device, asked("poll", "1" * 16))
    later.queue(context, device, asked("refuse"))
    later.queue(context, device, asked("poll"))
    assert [(entry.req.ticket[0], entry.req.action) for entry in pending.values()] == [("0", "refuse"), ("1", "poll")]


def test_a_start_judged_in_its_request_names_no_time(scene: Moves) -> None:
    """With a free lock nothing changes: the request judges and answers with the reason of a wait."""
    found = start(scene, "work")
    assert found.post().json() == {"state": "grant"}
    _, other = scene.task(state="working")
    scene.desk.offline(scene.room)
    answer = Start(scene, "work", other, 2).post().json()
    assert waits(answer) == ("waiting", "busy")
    assert later.POLL_AFTER not in answer
