"""The judgement of a work start whose request met a held placement lock (`agent_hub.capacity.later`, ML-19, V23 of the
hub call inventory), the try of that lock and its bounded wait (`agent_hub.scheduler.occupancy`).

Another placement holds the placement lock while a request is sent: the request answers at once that its ticket waits,
with `poll_after_ms`, and the hub's one worker judges the ticket once the lock is free. The next poll finds the
judgement.

In the running hub every judgement comes after the answer (#4170); here one that finds the lock free is made in its
request (`work_start_tries` of `tests/platform/hub/conftest.py`). `test_work_start_left.py` covers the hub's own path.
"""

from __future__ import annotations

import logging
import math
import re
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import timedelta
from itertools import pairwise
from types import SimpleNamespace
from typing import Any, cast

import psycopg
import pytest

from agent_hub.audit.chain import (
    AUDIT_LOCK,
    AuditHeld,
    AuditNeeded,
    AuditRow,
    append_audit,
    try_append_audits,
    try_audit_lock,
    without_audit_lock,
)
from agent_hub.capacity import disk, later, starts
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.runplace import store as runplace
from agent_hub.scheduler import occupancy
from agent_hub.sessions import taskstate
from agent_hub.sessions.effects import Effects
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.capacity.test_run_model_access import ASK, session_with
from tests.platform.hub.capacity.test_run_placement import REPORT as RUN_REPORT
from tests.platform.hub.capacity.test_run_placement import operation, run
from tests.platform.hub.capacity.test_run_placement import placed as run_placed
from tests.platform.hub.capacity.test_work_start import PATH, waits
from tests.platform.hub.capacity.test_work_start_disk import M6_WITH_POOL, MINI_FULL, rollout, sized
from tests.platform.hub.capacity.test_work_start_placed import CANCEL, REPORT, announced
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World, new_id
from tests.platform.hub.tasks.support import Desk

pytestmark = pytest.mark.usefixtures("work_start_tries")
GIB = 1024
ROOMY = {**ROOM, disk.ROOM: 150 * GIB, disk.RECLAIM: 0, disk.MAX: 188 * GIB}
NEVER = {**ROOM, disk.ROOM: 0, disk.RECLAIM: 0, disk.MAX: GIB}
"""A device whose disk never holds a work VM."""
LEFT = {"state": "waiting", later.POLL_AFTER: later.FIRST_POLL_MS}
USUAL = {later.POLL_AFTER: later.POLL_MS}
"""A ticket whose grant was given back, or that waits for its judgement as long as the runner's usual interval, is asked
for at that interval."""
KINDS = ["work", "run", "placed"]
"""A start on the caller's device, a placed `test.run` and a work VM placed anywhere (ML-18)."""
TOLD = re.compile(r"work_start\.judgement_left kind=work waited_s=\d+")
"""The log of a long wait; how many whole seconds it was depends on the machine."""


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
        self.model: dict[str, Any] | None = None  # the model access a run asks for (ADR-2970)
        self.vault: list[str] | None = None  # the vault items a run names (ADR-1776 section 5)

    def body(self, action: str = "poll", cpus: int = 1) -> dict[str, Any]:
        if self.kind == "run":
            body = run(self.session, self.operation, self.ticket, cpus=cpus, action=action)
            body = body if self.model is None else {**body, "model": self.model}
            return body if self.vault is None else {**body, "vault": self.vault}
        kind = "ci" if self.kind == "ci" else "work"
        return sized(self.session, self.ticket, cpus, kind=kind, action=action)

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


GRANTED = {"work": "grant", "ci": "grant", "run": "placed", "placed": "placed"}


@contextmanager
def held(scene: Moves) -> Iterator[Any]:
    """Another placement holds the placement lock until the block ends."""
    with scene.desk.hub.pool.connection() as writer, writer.transaction():
        occupancy.lock_alone(writer)
        yield writer


# --- the try and the bounded wait for the lock -----------------------------------------------------------------------


TRY = "SELECT pg_catalog.pg_try_advisory_xact_lock(%s)"
BOUND = "SELECT pg_catalog.current_setting('lock_timeout')"


def free(scene: Moves, key: int) -> bool:
    """Whether no transaction holds the lock `key`."""
    with scene.desk.hub.pool.connection() as other:
        return bool(other.execute(TRY, (key,)).fetchone() == (True,))


def test_a_judgement_takes_the_placement_lock_alone_and_bounds_its_other_waits(scene: Moves) -> None:
    with scene.desk.hub.pool.connection() as db, db.transaction():
        occupancy.lock_alone(db)
        assert db.execute(BOUND).fetchone() == ("50ms",)  # read before `try_alone`, which sets it as well
        assert (free(scene, occupancy.LOCK), free(scene, AUDIT_LOCK)) == (False, True)
    with scene.desk.hub.pool.connection() as db, db.transaction():
        assert occupancy.try_alone(db)
        assert occupancy.try_alone(db)  # again at once by its holder
        assert db.execute(BOUND).fetchone() == ("50ms",)
        assert (free(scene, occupancy.LOCK), free(scene, AUDIT_LOCK)) == (False, True)


def test_every_other_placement_takes_both_locks(scene: Moves) -> None:
    """So a judgement and any other placement never decide at once, and an audit row of a placement has its lock."""
    for take in (occupancy.lock, occupancy.try_lock, occupancy.tried):
        with scene.desk.hub.pool.connection() as db, db.transaction():
            take(db)
            assert (free(scene, occupancy.LOCK), free(scene, AUDIT_LOCK)) == (False, False)


def test_a_held_placement_lock_is_only_tried_or_waited_for_briefly(scene: Moves) -> None:
    with held(scene), scene.desk.hub.pool.connection() as db:
        with db.transaction():
            assert not occupancy.try_alone(db)
            assert not occupancy.try_lock(db)
            assert db.execute("SELECT 1").fetchone() == (1,)
        begun = time.monotonic()
        with pytest.raises(occupancy.PlacementHeld), db.transaction():
            occupancy.lock_alone(db)
        # it waited; how long at most is the setting the test above reads, since a clock here also counts the load
        assert time.monotonic() - begun >= 0.05
        with pytest.raises(AuditHeld), db.transaction():
            occupancy.tried(db)


def test_nothing_takes_the_audit_lock_inside_a_judgement_and_no_audit_row_is_lost_there(scene: Moves) -> None:
    """`without_audit_lock`: the locks a judgement shares with other placements leave the audit lock alone. An append
    raises, so the transaction that would write a row outside the chain's lock is rolled back; an append that may answer
    that it did not happen says so."""
    row = AuditRow(at=scene.now(), actor_kind="hub", action="read.me", result="ok")
    with scene.desk.hub.pool.connection() as db, db.transaction(), without_audit_lock(db):
        occupancy.lock(db)
        occupancy.tried(db)
        try_audit_lock(db)
        assert free(scene, AUDIT_LOCK)
        assert try_append_audits(db, [row]) is None
        with pytest.raises(AuditNeeded):
            append_audit(db, row)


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
        assert found.post().json() == left(kind) | USUAL | ({"reason": starts.TURN} if kind == "run" else {})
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
    """The request only tries the task's and the session's row, so a start of the same task never answers `503`."""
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
    scene.desk.execute("UPDATE hub.work_start SET held = '{}'")  # figures of an earlier judgement
    with held(scene):
        assert found.post("refuse").json() == LEFT | USUAL
        assert found.row("target, granted_at, reason, held") == (None, None, starts.REFUSED, None)
        # a poll of the refused ticket before its retry time judges nothing, so it needs no lock
        assert found.post().json() == {"state": "waiting"}
    later.wait()
    assert found.row("target, reason, retry_at") == (None, starts.REFUSED, scene.now() + starts.RETRY)
    assert found.row("room_elsewhere") == (False,)  # only a judgement records it
    scene.desk.hub.clock.advance(4)
    assert found.post().json() == {"state": "grant"}


def test_a_refusal_during_a_rollout_names_it_and_marks_its_ticket(scene: Moves) -> None:
    """As every other answer that leaves its judgement to the worker: the runner's deadline and the backstop count from
    it."""
    found = start(scene, "work")
    assert found.post().json() == {"state": "grant"}
    rollout(scene, scene.short, scene.room)
    scene.desk.hub.clock.advance(1)
    with held(scene):
        assert found.post("refuse").json() == LEFT | USUAL | {"rollout": True}
        assert found.row("target, reason, rollout_at") == (None, starts.REFUSED, scene.now())
    later.wait()


@pytest.mark.parametrize("kind", KINDS)
def test_a_first_poll_during_a_rollout_names_it_and_marks_the_ticket_it_opens(scene: Moves, kind: str) -> None:
    """The ticket waits from this poll on: the runner's deadline and the backstop count from it as from every later
    one."""
    found = start(scene, kind)
    rollout(scene, scene.short, scene.room)
    with held(scene):
        assert found.post().json() == left(kind) | {"rollout": True}
        assert found.row("rollout_at") == (scene.now(),)
    later.wait()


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
        aged = LEFT | {later.POLL_AFTER: 1000}  # as long again as the ticket is old
        assert found.post().json() == aged
        assert found.post("refuse").json() == aged
        assert found.row("expires_at, retry_at, reason") == before
    later.wait()


@pytest.mark.parametrize("kind", KINDS)
def test_a_start_of_a_session_that_ended_is_closed_without_the_lock(scene: Moves, kind: str) -> None:
    found = start(scene, kind)
    scene.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", found.session)
    with held(scene):
        assert found.post().json() == {"state": "closed"}


@pytest.mark.parametrize("lock", ["free", "held"])
@pytest.mark.parametrize(
    "state", ["requested", "vm_assigning", "vm_ready", "sandbox_ready", "agent_starting", "suspended"]
)
@pytest.mark.parametrize("kind", ["work", "placed"])
def test_a_new_start_waits_for_no_late_report_of_its_session(scene: Moves, kind: str, state: str, lock: str) -> None:
    """The refusals of production on 2026-12-31: the session works and asks for its first VM, while the hub still holds
    it as starting or suspended, because the reports of its device come late. The start is judged and granted all the
    same, in its request and by the worker."""
    found = start(scene, kind)
    scene.desk.execute("UPDATE hub.session SET state = %s WHERE id = %s", state, found.session)
    if lock == "held":
        with held(scene):
            assert found.post().json() == LEFT
        later.wait()
        assert found.row("target IS NOT NULL, closed_at") == (True, None)
    assert found.post().json()["state"] == GRANTED[kind]


def test_the_checks_of_a_judged_request_hold_without_the_lock(scene: Moves) -> None:
    """Another size than its ticket's, a size the caller's class does not offer, and another operation."""
    found = start(scene, "work")
    scene.desk.execute("UPDATE hub.device SET vm_class = 'M6' WHERE id = %s", scene.short.id)  # it offers no 16 cores
    with held(scene):
        assert found.post().json() == LEFT
        assert found.post(cpus=2).status_code == 400
        assert Start(scene, "work", found.session, 3).post(cpus=16).status_code == 400
        assert scene.desk.rows("SELECT count(*) FROM hub.work_start") == [(1,)]
    later.wait()


def test_a_run_ticket_stays_bound_to_its_operation(scene: Moves) -> None:
    found = start(scene, "run")
    with held(scene):
        assert found.post().json() == left("run")
        found.operation = operation(scene, found.session)
        assert found.post().status_code == 409
    later.wait()


# --- first polls at once ---------------------------------------------------------------------------------------------


OTHER_SIZE = {"work": 400, "run": 409, "placed": 400}
"""The answer to a poll that names other cores than its ticket has."""


def opens(scene: Moves, db: Any, one: Start, cpus: int = 1) -> None:
    """The first poll of `one` opens its ticket, and binds its model access, in the transaction of `db`, as `later.left`
    does it."""
    asked = one.request(cpus=cpus)
    key = (asked.session_id, asked.ticket, uuid.UUID(scene.short.id), asked.kind)
    reason = starts.TURN if one.kind == "run" else None
    seq = starts.opened(db, asked, key, need=4096, disk_need=GIB, now=scene.now(), reason=reason)
    assert seq is not None
    assert starts.first_access(db, asked, seq, scene.now()) is None


def overtaken(scene: Moves, monkeypatch: pytest.MonkeyPatch, by: Start, cpus: int = 1) -> None:
    """The next request that opens a ticket is overtaken after its reads: the first poll of `by` commits before it."""
    original = starts.opened

    def opened(*args: Any, **rest: Any) -> int | None:
        monkeypatch.setattr(starts, "opened", original)
        with scene.desk.hub.pool.connection() as other, other.transaction():
            opens(scene, other, by, cpus)
        return original(*args, **rest)

    monkeypatch.setattr(starts, "opened", opened)


def tickets(scene: Moves) -> list[tuple[Any, ...]]:
    return scene.desk.rows("SELECT ticket, cpus FROM hub.work_start ORDER BY seq")


@pytest.mark.parametrize("lock_held", [True, False])
@pytest.mark.parametrize("kind", KINDS)
def test_a_first_poll_beside_another_one_answers_at_once_and_the_worker_judges_the_ticket(
    scene: Moves, kind: str, lock_held: bool
) -> None:
    """The second first poll never waits for the first one's commit, whether it meets the held lock or holds it."""
    found = start(scene, kind)
    with ThreadPoolExecutor(max_workers=1) as asks, held(scene) if lock_held else nullcontext():
        with scene.desk.hub.pool.connection() as db, db.transaction():
            opens(scene, db, found)
            assert asks.submit(found.post).result(timeout=3).json() == left(kind)
        assert tickets(scene) == [(f"{1:016x}", 1)]
    later.wait()
    assert found.post().json()["state"] == GRANTED[kind]
    assert tickets(scene) == [(f"{1:016x}", 1)]


@pytest.mark.parametrize("kind", KINDS)
def test_a_first_poll_overtaken_by_another_one_goes_on_with_its_ticket(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The other one committed after this one had read no ticket: never a violated key, on both paths."""
    judged = start(scene, kind)
    overtaken(scene, monkeypatch, judged)
    assert judged.post().json()["state"] == GRANTED[kind]
    second = Start(scene, kind, judged.session, 2)
    with held(scene):
        overtaken(scene, monkeypatch, second)
        assert second.post().json() == left(kind) | ({"reason": starts.TURN} if kind == "run" else {})
    later.wait()
    assert tickets(scene) == [(f"{number:016x}", 1) for number in (1, 2)]


@pytest.mark.parametrize("kind", KINDS)
def test_a_first_poll_overtaken_by_one_of_another_size_is_refused(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The ticket belongs to the first one, so the other cores are checked against it on both paths."""
    judged = start(scene, kind)
    overtaken(scene, monkeypatch, judged, cpus=2)
    assert judged.post().status_code == OTHER_SIZE[kind]
    second = Start(scene, kind, judged.session, 2)
    with held(scene):
        overtaken(scene, monkeypatch, second, cpus=2)
        assert second.post().status_code == OTHER_SIZE[kind]
    later.wait()
    assert tickets(scene) == [(f"{number:016x}", 2) for number in (1, 2)]


def rivals(scene: Moves) -> tuple[Start, Start]:
    """Two tickets of one run operation."""
    first = start(scene, "run")
    second = Start(scene, "run", first.session, 2)
    second.operation = first.operation
    return first, second


@pytest.mark.parametrize("lock_held", [True, False])
def test_a_run_operation_is_bound_to_the_cores_of_the_ticket_that_opens_first(scene: Moves, lock_held: bool) -> None:
    """While the first ticket is not committed a second one with other cores is not written; then it is refused."""
    first, second = rivals(scene)
    with (
        ThreadPoolExecutor(max_workers=1) as asks,
        held(scene) if lock_held else nullcontext(),
        scene.desk.hub.pool.connection() as db,
        db.transaction(),
    ):
        opens(scene, db, first)
        answer = asks.submit(second.post, cpus=2).result(timeout=3)
        assert (answer.status_code, answer.json()) == (200, left("run"))
    later.wait()  # the worker does not open the second ticket either
    assert tickets(scene) == [(f"{1:016x}", 1)]
    assert second.post(cpus=2).status_code == 409


@pytest.mark.parametrize("lock_held", [True, False])
def test_a_ticket_overtaken_by_another_of_its_operation_with_other_cores_is_refused(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, lock_held: bool
) -> None:
    """The first ticket committed after the second one's check of the operation: it is checked again before its row."""
    first, second = rivals(scene)
    with held(scene) if lock_held else nullcontext():
        overtaken(scene, monkeypatch, first)
        assert second.post(cpus=2).status_code == 409
    assert tickets(scene) == [(f"{1:016x}", 1)]


# --- the model access of a run (ADR-2970) ----------------------------------------------------------------------------


OTHER_ASK = {**ASK, "max_tokens": 2}


def asking(scene: Moves, model: dict[str, Any] | None = ASK, access: str | None = "subscription") -> Start:
    """A run that asks for `model`, of a session whose current access is of the kind `access`."""
    session, asked = session_with(scene, access, family=None if access is None else "claude")
    for device in (scene.short, scene.room):
        scene.desk.online(device, ROOMY)
    run_placed(scene, scene.short, scene.room)
    found = Start(scene, "run", session)
    found.operation, found.model = asked, model
    return found


def bound(scene: Moves) -> list[tuple[Any, ...]]:
    return scene.desk.rows("SELECT operation_id::text, session_id::text, models, max_tokens FROM hub.run_relay_ask")


@pytest.mark.parametrize("lock_held", [True, False])
def test_the_first_ticket_of_a_run_binds_its_model_access_on_both_paths(scene: Moves, lock_held: bool) -> None:
    """Judged at once or left to the worker: the same binding, so the next poll is judged and never refused."""
    found = asking(scene)
    asked = [(found.operation, found.session, ASK["models"], ASK["max_tokens"])]
    with held(scene) if lock_held else nullcontext():
        first = found.post().json()
        assert (first["state"], bound(scene)) == ("unplaced" if lock_held else "placed", asked)
        if lock_held:
            assert first == left("run")
            assert found.post().json() == left("run") | {"reason": starts.TURN}
    later.wait()
    assert found.row("target IS NOT NULL, closed_at") == (True, None)  # by the worker, or by the first poll
    assert found.post().json()["state"] == "placed"
    assert bound(scene) == asked


@pytest.mark.parametrize("lock_held", [True, False])
def test_a_model_access_the_session_does_not_have_ends_the_first_ticket_on_both_paths(
    scene: Moves, lock_held: bool
) -> None:
    found = asking(scene, access=None)
    with held(scene) if lock_held else nullcontext():
        answer = found.post().json()
        assert (answer["state"], answer["reason"]) == (starts.IMPOSSIBLE, starts.MODEL)
        assert later.POLL_AFTER not in answer
        assert (found.row("closed_at, reason"), bound(scene)) == ((scene.now(), starts.INELIGIBLE), [])
        # nothing is bound: the same poll again gets what became of its ticket, also while a report holds the row
        assert found.post().json() == {"state": "closed"}
        with row_held(scene, found):
            assert found.post().json() == {"state": "closed"}


@pytest.mark.parametrize(
    ("model", "other"), [(ASK, None), (ASK, OTHER_ASK), (None, ASK)], ids=["none", "limit", "added"]
)
def test_a_poll_with_another_model_access_than_its_ticket_is_refused_on_every_path(
    scene: Moves, model: dict[str, Any] | None, other: dict[str, Any] | None
) -> None:
    found = asking(scene, model)
    kept = [] if model is None else [(found.operation, found.session, ASK["models"], ASK["max_tokens"])]
    with held(scene):
        assert found.post().json() == left("run")
        found.model = other
        assert found.post().status_code == 409  # the open ticket under its row
        with row_held(scene, found):
            assert found.post().status_code == 409  # read without the row
    found.model = model
    later.wait()
    granted = found.post().json()
    assert granted["state"] == "placed"
    found.model = other
    assert found.post().status_code == 409
    with row_held(scene, found):
        assert found.post().status_code == 409  # the live attempt, read without the ticket's row
    with scene.desk.hub.pool.connection() as writer, writer.transaction():
        writer.execute("SELECT 1 FROM hub.session WHERE id = %s FOR UPDATE", (found.session,))
        assert found.post().status_code == 409  # and without the session's row
    found.model = model
    assert found.post().json()["placement_id"] == granted["placement_id"]
    assert bound(scene) == kept


def own_devices(scene: Moves) -> None:
    """Both devices are own devices of the organization: only such take a run with vault items."""
    scene.desk.execute(
        "UPDATE hub.device SET kind = 'org', owner_org = %s WHERE id = ANY(%s::uuid[])",
        scene.desk.org,
        [scene.short.id, scene.room.id],
    )


def test_a_poll_with_other_vault_items_than_its_ticket_is_refused_on_every_path(scene: Moves) -> None:
    """ADR-1776 section 5: the items are bound with the ticket, also where a poll is answered without the locks."""
    found = start(scene, "run")
    own_devices(scene)
    items, others = [new_id()], ([new_id()], None)
    found.vault = items

    def refused() -> None:
        for found.vault in others:
            assert found.post().status_code == 409
        found.vault = items

    with held(scene):
        assert found.post().json() == left("run")
        refused()  # the open ticket under its row
        with row_held(scene, found):
            refused()  # read without the row
    later.wait()
    granted = found.post().json()
    assert granted["state"] == "placed"
    refused()
    with row_held(scene, found):
        refused()  # the live attempt, read without the ticket's row
        assert found.post().json()["placement_id"] == granted["placement_id"]
    with session_held(scene, found):
        refused()  # and without the session's row


@pytest.mark.parametrize("lock_held", [True, False])
@pytest.mark.parametrize("ticket", [1, 2])
def test_a_first_poll_overtaken_by_the_binding_of_its_model_access_goes_on(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, ticket: int, lock_held: bool
) -> None:
    """Another first poll of the ticket, or of another ticket of the operation, bound the same ask after this one had
    read none: neither a refusal nor a second binding."""
    first = asking(scene)
    found = Start(scene, "run", first.session, ticket)
    found.operation, found.model = first.operation, ASK
    with held(scene) if lock_held else nullcontext():
        overtaken(scene, monkeypatch, first)
        waiting = lock_held or ticket == 2  # the second ticket waits its turn behind the first one
        assert found.post().json()["state"] == ("unplaced" if waiting else "placed")
        assert len(bound(scene)) == 1
    later.wait()
    assert first.post().json()["state"] == "placed"


@pytest.mark.parametrize("lock_held", [True, False])
@pytest.mark.parametrize("ticket", [1, 2])
@pytest.mark.parametrize("asks", [(ASK, None), (ASK, OTHER_ASK), (None, ASK)], ids=["none", "limit", "added"])
def test_a_first_poll_overtaken_by_the_binding_of_another_model_access_is_refused(
    scene: Moves,
    monkeypatch: pytest.MonkeyPatch,
    asks: tuple[dict[str, Any] | None, dict[str, Any] | None],
    ticket: int,
    lock_held: bool,
) -> None:
    """The first ticket binds its operation, also to no model access at all: no ticket after it brings another one."""
    first = asking(scene, asks[0])
    found = Start(scene, "run", first.session, ticket)
    found.operation, found.model = first.operation, asks[1]
    with held(scene) if lock_held else nullcontext():
        overtaken(scene, monkeypatch, first)
        assert found.post().status_code == 409
        assert found.post().status_code == 409  # and again, now that the first ticket is there from the start
    assert tickets(scene) == [(f"{1:016x}", 1)]
    assert [row[3] for row in bound(scene)] == ([] if asks[0] is None else [ASK["max_tokens"]])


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
        # the rollback of the judgement's savepoint took the bound of the lock waits back: `left` sets it again
        assert db.execute("SELECT current_setting('lock_timeout')").fetchone() == (f"{occupancy.TRY_WAIT_MS}ms",)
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
    """The backstop belongs to a judgement; a ticket no judgement reached `later.GRACE` after it ends unjudged. A start
    on the caller's device names the disk that device weighs, here the 50 GiB of its clone base; the others are judged
    over several devices and name what a start is charged."""
    found = start(scene, kind)
    with held(scene):
        found.post()
    later.wait()
    scene.desk.execute("UPDATE hub.run_placement SET state = 'cancelled', reason = 'lost', ended_at = created_at")
    scene.desk.execute("UPDATE hub.work_placement SET state = 'cancelled', reason = 'lost', ended_at = created_at")
    waiting = "UPDATE hub.work_start SET target = NULL, granted_at = NULL, reason = 'disk', retry_at = %s"
    scene.desk.execute(waiting, scene.now())
    scene.desk.online(scene.short, {**ROOMY, disk.BASE: 50 * GIB})
    with held(scene):
        scene.desk.hub.clock.advance(int(starts.BACKSTOP.total_seconds()))
        assert later.POLL_AFTER in found.post().json()
        scene.desk.hub.clock.advance(int(later.GRACE.total_seconds()))
        answer = found.post().json()
        assert (answer["state"], answer["reason"]) == (starts.IMPOSSIBLE, starts.WAIT)
        assert f" s for {50 if kind == 'work' else 15} GiB of disk" in answer["message"]
    later.wait()
    assert found.row("closed_at IS NOT NULL") == (True,)


def test_a_wait_judged_for_the_disk_and_ended_unjudged_names_the_figures_reported_last(scene: Moves) -> None:
    """Review 2 of #4129: a judgement found the disk short, then every poll met the held lock. The refusal without a
    judgement of its own names what the device weighs by the figures it reported last."""
    found = start(scene, "work")
    figures = {**ROOMY, disk.ROOM: 0, disk.BASE: 50 * GIB}
    scene.desk.online(scene.short, figures)
    judged = found.post().json()
    assert judged["held_back"]["disk"] == {"need_mib": 50 * GIB, "free_mib": 0}
    assert found.row("reason") == ("disk",)
    scene.desk.online(scene.short, {**figures, disk.BASE: 40 * GIB})
    with held(scene):
        scene.desk.hub.clock.advance(int(starts.BACKSTOP.total_seconds()))
        assert later.POLL_AFTER in found.post().json()
        scene.desk.hub.clock.advance(int(later.GRACE.total_seconds()))
        answer = found.post().json()
    assert (answer["state"], answer["reason"]) == (starts.IMPOSSIBLE, starts.WAIT)
    assert " s for 40 GiB of disk" in answer["message"]


@pytest.mark.parametrize("kind", KINDS)
def test_a_wait_during_a_rollout_is_not_ended_although_every_poll_meets_the_held_lock(scene: Moves, kind: str) -> None:
    """PR 3021 holds without a judgement as well: the answer names the rollout, so the runner keeps waiting, and the
    backstop counts from the last answer of the rollout."""
    found = start(scene, kind)
    with held(scene):
        found.post()
    later.wait()
    scene.desk.execute("UPDATE hub.run_placement SET state = 'cancelled', reason = 'lost', ended_at = created_at")
    scene.desk.execute("UPDATE hub.work_placement SET state = 'cancelled', reason = 'lost', ended_at = created_at")
    waiting = "UPDATE hub.work_start SET target = NULL, granted_at = NULL, reason = 'disk', retry_at = %s"
    scene.desk.execute(waiting, scene.now())
    rollout(scene, scene.short, scene.room)
    end = int((starts.BACKSTOP + later.GRACE).total_seconds())
    with held(scene):
        for _ in range(3):
            scene.desk.hub.clock.advance(end + 1)
            answer = found.post().json()
            assert (later.POLL_AFTER in answer, answer.get("rollout")) == (True, True)
        rollout(scene, scene.short, scene.room, closed=False)
        for seconds in (end - 1, 1):
            scene.desk.hub.clock.advance(seconds)
            answer = found.post().json()
            assert later.POLL_AFTER in answer
            assert "rollout" not in answer
        scene.desk.hub.clock.advance(int(later.GRACE.total_seconds()) - 1)
        answer = found.post().json()
        assert (answer["state"], answer["reason"]) == (starts.IMPOSSIBLE, starts.WAIT)
    later.wait()


# --- every result reaches the runner although each poll meets the held lock -------------------------------------------


def told(scene: Moves, found: Start, *, cpus: int = 1, polls: int = 5) -> list[dict[str, Any]]:
    """The answers to `polls` polls of a start, each at the time the one before named: every one meets the held
    placement lock, and the worker judges in between."""
    answers: list[dict[str, Any]] = []
    for _ in range(polls):
        with held(scene):
            answers.append(found.post(cpus=cpus).json())
        later.wait()
        scene.desk.hub.clock.advance(answers[-1].get(later.POLL_AFTER, later.POLL_MS) / 1000)
    return answers


@pytest.mark.parametrize(
    ("kind", "short", "room", "cpus", "state"),
    [
        ("work", ROOMY, None, 1, "grant"),
        ("ci", ROOMY, None, 1, "grant"),
        ("work", M6_WITH_POOL, MINI_FULL, 8, "grant_yield"),
        ("work", MINI_FULL, ROOMY, 1, "moving"),
        ("run", ROOMY, ROOMY, 1, "placed"),
        ("placed", ROOMY, ROOMY, 1, "placed"),
        ("work", NEVER, NEVER, 1, starts.IMPOSSIBLE),
        ("run", NEVER, NEVER, 1, starts.IMPOSSIBLE),
        ("placed", NEVER, NEVER, 1, starts.IMPOSSIBLE),
    ],
)
def test_what_the_worker_judged_is_told_although_every_poll_meets_the_held_lock(  # noqa: PLR0917 - one case a row
    scene: Moves, kind: str, short: dict[str, Any], room: dict[str, Any] | None, cpus: int, state: str
) -> None:
    """The poll after the judgement tells it, and every later one again: a final answer closed its ticket."""
    found = start(scene, "work" if kind == "ci" else kind)
    found.kind = kind
    scene.desk.online(scene.short, short, load=(5, 10))
    if room is not None:
        scene.desk.online(scene.room, room, load=(55, 30) if state == "moving" else (5, 10))
    first, *others = told(scene, found, cpus=cpus)
    assert later.POLL_AFTER in first
    last = "closed" if state == starts.IMPOSSIBLE else state
    assert [answer["state"] for answer in others] == [state, last, last, last]


@pytest.mark.parametrize("attempt", ["placed", "accepted", "running", "ended"])
def test_a_second_ticket_of_a_run_is_told_the_attempt_although_every_poll_meets_the_held_lock(
    scene: Moves, attempt: str
) -> None:
    """The judgement of a duplicate ticket writes no attempt of its own and leaves the ticket open, so the worker's
    result was lost and the runner asked until its deadline. Each poll reads the attempt itself (`starts._carried`)."""
    first, second = rivals(scene)
    placed = first.post().json()
    began = ", started_at = created_at" if attempt in ("running", "ended") else ""
    ended = ", ended_at = created_at" if attempt == "ended" else ""
    scene.desk.execute(f"UPDATE hub.run_placement SET state = %s, accepted_at = created_at{began}{ended}", attempt)
    opened, *others = told(scene, second)
    assert opened == left("run")
    for answer in others:
        assert (answer["state"], answer["duplicate"], answer["placement_state"]) == ("placed", True, attempt)
        assert (answer["placement_id"], answer["device_id"]) == (placed["placement_id"], placed["device_id"])
    assert scene.desk.rows("SELECT count(*) FROM hub.run_placement") == [(1,)]


def test_a_second_ticket_of_a_run_is_placed_once_the_attempt_it_was_told_is_over(scene: Moves) -> None:
    """Never a kept answer: an attempt whose lease ran out before its start is told no more, the worker settles it under
    the row of its own ticket and places the run anew."""
    first, second = rivals(scene)
    old = first.post().json()["placement_id"]
    assert [answer.get("duplicate") for answer in told(scene, second, polls=2)] == [None, True]
    scene.desk.hub.clock.advance(int(runplace.ATTEMPT_LEASE.total_seconds()) + 1)
    for device in (scene.short, scene.room):
        scene.desk.online(device, ROOMY)
    answers = told(scene, second, polls=3)
    assert "duplicate" not in answers[0]
    assert scene.desk.rows("SELECT state FROM hub.run_placement WHERE id = %s", old) == [("lost",)]
    assert (answers[-1]["state"], answers[-1]["duplicate"]) == ("placed", False)
    assert answers[-1]["placement_id"] != old


def test_a_second_ticket_whose_carrier_is_held_waits_and_is_told_by_its_next_poll(scene: Moves) -> None:
    """The row of the ticket that carries the operation is only tried."""
    first, second = rivals(scene)
    first.post()
    told(scene, second, polls=1)
    scene.desk.hub.clock.advance(int(runplace.ATTEMPT_LEASE.total_seconds()) + 1)
    with held(scene) as writer:
        ticket = f"{first.ticket:016x}"
        writer.execute("SELECT 1 FROM hub.work_start WHERE ticket = %s FOR UPDATE", (ticket,))
        answer = second.post().json()
        assert (answer["state"], answer.get("duplicate")) == ("unplaced", None)
        assert scene.desk.rows("SELECT state FROM hub.run_placement") == [("placed",)]
    later.wait()


def test_a_second_ticket_of_an_ended_session_is_never_told_the_attempt(scene: Moves) -> None:
    first, second = rivals(scene)
    first.post()
    told(scene, second, polls=1)
    scene.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", second.session)
    assert [answer["state"] for answer in told(scene, second, polls=2)] == ["closed", "closed"]


# --- a close beside a judgement --------------------------------------------------------------------------------------


@contextmanager
def judging(scene: Moves, monkeypatch: pytest.MonkeyPatch, found: Start) -> Iterator[None]:
    """The worker judged the ticket of `found` and granted it, in its own transaction, which commits when the block
    ends."""
    decided, commits = threading.Event(), threading.Event()
    original = later.judge

    def judge(*args: Any, **rest: Any) -> Any:
        answer = original(*args, **rest)
        decided.set()
        assert commits.wait(20)
        return answer

    with monkeypatch.context() as patched:
        patched.setattr(later, "judge", judge)
        with held(scene):
            assert found.post().json() == left(found.kind)
        try:
            assert decided.wait(5)
            yield
        finally:
            commits.set()
        later.wait()


@pytest.mark.parametrize("kind", KINDS)
def test_a_close_beside_the_judgement_of_its_ticket_ends_what_that_one_granted(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The runner gives its start up while the worker places it: the `close` waited for the ticket's row, read the
    placements as of before that wait and closed the ticket without the one just made, which stayed live. Now it
    answers while the judgement is still open, and the ticket ends together with that placement."""
    found = start(scene, kind)
    with ThreadPoolExecutor(max_workers=1) as asks, judging(scene, monkeypatch, found):
        assert asks.submit(found.post, "close").result(timeout=3).json() == left(kind)
        assert found.row("target, closed_at") == (None, None)  # the judgement did not commit yet
    assert found.row("target, closed_at") == (None, scene.now())
    assert found.row("granted_at IS NOT NULL") == (kind == "work",)  # a placement has a row of its own
    table, reason = ("run_placement", "operation_ended") if kind == "run" else ("work_placement", "released")
    ended = [] if kind == "work" else [("cancelled", reason)]  # a grant on the caller's device has no placement
    assert scene.desk.rows(f"SELECT state, reason FROM hub.{table}") == ended


@pytest.mark.parametrize("kind", KINDS)
def test_a_close_beside_the_first_poll_of_its_ticket_ends_that_ticket(scene: Moves, kind: str) -> None:
    """The first poll has not committed the ticket yet, so no row shows it: its opening lock does
    (`starts._closing`)."""
    found = start(scene, kind)
    with ThreadPoolExecutor(max_workers=1) as asks, scene.desk.hub.pool.connection() as db, db.transaction():
        opens(scene, db, found)
        assert asks.submit(found.post, "close").result(timeout=3).json() == left(kind)
    later.wait()
    assert found.row("target, closed_at") == (None, scene.now())


def test_a_close_with_another_operation_leaves_a_run_ticket_open(scene: Moves) -> None:
    """The request cannot see the operation of a ticket that is not committed yet; the worker does."""
    found = start(scene, "run")
    other = operation(scene, found.session)
    with ThreadPoolExecutor(max_workers=1) as asks, scene.desk.hub.pool.connection() as db, db.transaction():
        opens(scene, db, found)
        found.operation = other
        assert asks.submit(found.post, "close").result(timeout=3).json() == left("run")
    later.wait()
    assert found.row("closed_at") == (None,)
    assert found.post("close").status_code == 409


def test_a_close_overtaken_by_the_first_poll_of_another_operation_ends_nothing(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The unlocked read of the operation finds no ticket; the other operation's first poll commits it with a live
    attempt before the `close` takes its row. The operation is checked again on that row."""
    found = start(scene, "run")
    owner = Start(scene, "run", found.session)  # the same ticket for another operation
    asked = found.request("close")
    key = (asked.session_id, asked.ticket, uuid.UUID(scene.short.id), asked.kind)
    closing = starts._closing

    def overtaken_closing(*args: Any) -> Any:
        monkeypatch.setattr(starts, "_closing", closing)
        assert owner.post().json()["state"] == "placed"
        return closing(*args)

    monkeypatch.setattr(starts, "_closing", overtaken_closing)
    with scene.desk.hub.pool.connection() as db, pytest.raises(HubError, match="id_conflict"), db.transaction():
        starts._close(db, key, scene.now(), operation=asked.operation_id)
    assert scene.desk.rows("SELECT operation_id::text, state FROM hub.run_placement") == [(owner.operation, "placed")]
    assert owner.row("closed_at, target IS NOT NULL") == (None, True)
    assert found.post("close").status_code == 409
    assert owner.post().json()["state"] == "placed"


@pytest.mark.parametrize(("names", "ended"), [("others", False), ("the same", True), ("none", True)])
def test_a_close_left_to_the_worker_ends_a_run_ticket_unless_it_names_other_vault_items(
    scene: Moves, names: str, ended: bool
) -> None:
    """The request cannot see the items of a ticket that is not committed yet; the worker does."""
    found = start(scene, "run")
    items = found.vault = [new_id(), new_id()]
    with ThreadPoolExecutor(max_workers=1) as asks, scene.desk.hub.pool.connection() as db, db.transaction():
        opens(scene, db, found)
        found.vault = {"others": items[:1], "the same": items[::-1], "none": None}[names]
        assert asks.submit(found.post, "close").result(timeout=3).json() == left("run")
    later.wait()
    assert found.row("closed_at") == (scene.now() if ended else None,)
    assert found.post("close").status_code == (200 if ended else 409)


def test_a_close_overtaken_by_the_first_poll_of_its_ticket_with_other_vault_items_ends_nothing(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As for another operation: the items are checked again on the row the `close` took."""
    found = start(scene, "run")
    own_devices(scene)
    owner = Start(scene, "run", found.session)
    owner.operation, owner.vault, found.vault = found.operation, [new_id()], [new_id()]
    asked = found.request("close")
    key = (asked.session_id, asked.ticket, uuid.UUID(scene.short.id), asked.kind)
    closing = starts._closing

    def overtaken_closing(*args: Any) -> Any:
        monkeypatch.setattr(starts, "_closing", closing)
        assert owner.post().json()["state"] == "placed"
        return closing(*args)

    monkeypatch.setattr(starts, "_closing", overtaken_closing)
    with scene.desk.hub.pool.connection() as db, pytest.raises(HubError, match="id_conflict"), db.transaction():
        starts._close(db, key, scene.now(), operation=asked.operation_id, items=asked.vault)
    assert scene.desk.rows("SELECT state FROM hub.run_placement") == [("placed",)]
    with row_held(scene, owner):
        assert found.post("close").status_code == 409  # read without the row: never left to the worker
    assert owner.row("closed_at, target IS NOT NULL") == (None, True)


@pytest.mark.parametrize("ends", ["close", "impossible"])
@pytest.mark.parametrize("kind", ["work", "ci", "placed"])
def test_a_repeated_close_of_a_closed_ticket_writes_nothing(scene: Moves, kind: str, ends: str) -> None:
    """The runner closes its ticket again after every `impossible`. A row lock alone gives the transaction an ID, and
    its commit then waits for the disk; the unlocked read answers also while another transaction holds the row."""
    found = start(scene, "work" if kind == "ci" else kind)
    found.kind = kind
    if ends == "impossible":
        for device in (scene.short, scene.room):
            scene.desk.online(device, NEVER)
        assert found.post().json()["state"] == starts.IMPOSSIBLE
    else:
        assert found.post().json()["state"] == GRANTED[kind]
        assert found.post("close").json() == {"state": "closed"}
    before = found.row("xmin::text, xmax::text, closed_at")
    assert before[2] is not None
    asked = found.request("close")
    key = (asked.session_id, asked.ticket, uuid.UUID(scene.short.id), asked.kind)
    with scene.desk.hub.pool.connection() as db, db.transaction():
        assert starts._close(db, key, scene.now()) == {"state": "closed"}
        assert db.execute("SELECT pg_current_xact_id_if_assigned()").fetchone() == (None,)
    with ThreadPoolExecutor(max_workers=1) as asks, row_held(scene, found):
        assert asks.submit(found.post, "close").result(timeout=3).json() == {"state": "closed"}
    assert found.row("xmin::text, closed_at") == (before[0], before[2])


def test_a_started_vm_of_a_closed_ticket_ends_by_its_release_not_by_a_repeated_close(scene: Moves) -> None:
    found = start(scene, "placed")
    placement = found.post().json()["placement_id"]
    target = scene.short if found.row("target::text") == (scene.short.id,) else scene.room
    for event in ("accepted", "started"):
        body = {"placement_id": placement, "event": event, "reason": None}
        assert scene.fleet.client(target).post(REPORT, json=body).status_code == 200
    assert found.row("closed_at IS NOT NULL") == (True,)
    assert found.post("close").json() == {"state": "closed"}
    assert scene.desk.rows("SELECT state FROM hub.work_placement") == [("running",)]
    cancel = scene.fleet.client(scene.short).post(CANCEL, json={"placement_id": placement, "reason": "released"})
    assert cancel.json() == {"state": "cancelled"}
    assert scene.desk.rows("SELECT state, reason FROM hub.work_placement") == [("cancelled", "released")]


def test_a_repeated_close_of_a_closed_run_ticket_still_ends_its_running_attempt(scene: Moves) -> None:
    found = start(scene, "run")
    found.post()
    scene.desk.execute(
        "UPDATE hub.run_placement SET state = 'running', accepted_at = created_at, started_at = created_at"
    )
    scene.desk.execute("UPDATE hub.work_start SET target = NULL, closed_at = %s", scene.now())
    assert found.post("close").json() == {"state": "closed"}
    assert scene.desk.rows("SELECT state, reason FROM hub.run_placement") == [("cancelled", "operation_ended")]


# --- a first poll that could not open its ticket ---------------------------------------------------------------------


@contextmanager
def session_held(scene: Moves, found: Start) -> Iterator[None]:
    """Another transaction holds the row of the session with its key until the block ends, so no ticket of the session
    can be written: the insert needs that key (`hub.work_start.session_id`)."""
    with scene.desk.hub.pool.connection() as writer, writer.transaction():
        writer.execute("SELECT 1 FROM hub.session WHERE id = %s FOR UPDATE", (found.session,))
        yield


def judged_late(scene: Moves, found: Start) -> str | None:
    """One more try of the worker for the ticket's poll, after its queue is done."""
    later.wait()
    context, until = scene.desk.hub.app.state.hub, time.monotonic() + 60
    return later._judged(later.Entry(context, uuid.UUID(scene.short.id), found.request(), until))


def placements(scene: Moves) -> list[tuple[Any, ...]]:
    return scene.desk.rows("SELECT id FROM hub.run_placement UNION ALL SELECT id FROM hub.work_placement")


@pytest.mark.parametrize("kind", KINDS)
def test_a_start_closed_before_any_poll_could_open_its_ticket_is_never_started(scene: Moves, kind: str) -> None:
    """The `close` finds no ticket, so it ends nothing and leaves nothing to the worker: once the session's row is free
    the worker neither opens the ticket nor grants or places the start its runner gave up."""
    found = start(scene, kind)
    with ThreadPoolExecutor(max_workers=1) as asks, session_held(scene, found):
        assert asks.submit(found.post).result(timeout=3).json() == left(kind)
        assert tickets(scene) == []
        later.wait()  # the worker's look holds the opening lock for a moment, which the `close` would meet
        assert asks.submit(found.post, "close").result(timeout=3).json() == {"state": "closed"}
    assert judged_late(scene, found) is None
    assert (tickets(scene), placements(scene)) == ([], [])


@pytest.mark.parametrize("kind", KINDS)
def test_a_ticket_its_first_poll_could_not_open_is_opened_by_the_next_poll(scene: Moves, kind: str) -> None:
    """Without a `close` the start is not lost, and only its runner's poll opens it."""
    found = start(scene, kind)
    with ThreadPoolExecutor(max_workers=1) as asks, session_held(scene, found):
        assert asks.submit(found.post).result(timeout=3).json() == left(kind)
    assert judged_late(scene, found) is None
    assert tickets(scene) == []
    assert found.post().json()["state"] == GRANTED[kind]
    assert tickets(scene) == [(f"{1:016x}", 1)]


@pytest.mark.parametrize("kind", KINDS)
def test_the_worker_tries_again_while_a_request_opens_the_ticket(scene: Moves, kind: str) -> None:
    """No row shows the ticket yet, its opening lock does: it is no ticket that is not there."""
    found = start(scene, kind)
    with scene.desk.hub.pool.connection() as db, db.transaction():
        opens(scene, db, found)
        assert judged_late(scene, found) == "row"
    assert judged_late(scene, found) is None
    assert found.row("target IS NOT NULL") == (True,)


@pytest.mark.parametrize("kind", KINDS)
def test_a_device_retired_during_the_judgement_gets_no_start(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """ADR-5845: the retirement commits after the judgement chose the device and before its commit. The judgement is
    taken back whole, and the next one never grants that device."""
    found = start(scene, kind)
    with scene.desk.hub.pool.connection() as db, db.transaction():
        opens(scene, db, found)
    judged = starts._under_lock
    gone: list[Any] = []

    def retired_meanwhile(db: Any, *args: Any, **rest: Any) -> dict[str, Any]:
        answer = judged(db, *args, **rest)
        chosen = db.execute("SELECT target FROM hub.work_start WHERE session_id = %s", (found.session,)).fetchone()
        gone.append(chosen[0])
        scene.desk.execute(
            "UPDATE hub.device SET state = 'removed', retired_at = %s, retired_by = %s, retire_reason = 'gone'"
            " WHERE id = %s",
            scene.now(),
            scene.desk.scene.writer.id,
            chosen[0],
        )
        return answer

    with monkeypatch.context() as patched:
        patched.setattr(starts, "_under_lock", retired_meanwhile)
        assert judged_late(scene, found) == "row"
    assert len(gone) == 1
    assert gone[0] is not None
    assert (found.row("target"), placements(scene)) == ((None,), [])
    judged_late(scene, found)
    assert found.row("target")[0] != gone[0]


def test_a_ticket_opened_between_the_two_looks_of_the_worker_is_judged(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first look found no ticket, and the request that opened it committed before the worker tried its lock."""
    found = start(scene, "work")
    none_opens = starts._none_opens

    def overtaken_look(*args: Any) -> None:
        monkeypatch.setattr(starts, "_none_opens", none_opens)
        with scene.desk.hub.pool.connection() as other, other.transaction():
            opens(scene, other, found)
        none_opens(*args)

    monkeypatch.setattr(starts, "_none_opens", overtaken_look)
    assert judged_late(scene, found) is None
    assert found.row("target IS NOT NULL") == (True,)


@pytest.mark.parametrize("kind", KINDS)
def test_a_poll_of_an_ended_session_never_waits_for_its_held_ticket(scene: Moves, kind: str) -> None:
    """It would close the ticket (`starts.over`): the worker does so once the row is free."""
    found = start(scene, kind)
    with ThreadPoolExecutor(max_workers=1) as asks, held(scene) as writer:
        with scene.desk.hub.pool.connection() as db, db.transaction():
            opens(scene, db, found)
        scene.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", found.session)
        writer.execute("SELECT 1 FROM hub.work_start WHERE session_id = %s FOR UPDATE", (found.session,))
        assert asks.submit(found.post).result(timeout=3).json() == left(kind)
    later.wait()
    assert found.row("target, closed_at") == (None, scene.now())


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
    """The worker's `impossible` leaves the ticket open with its reason, and the next poll ends it."""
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


def test_a_statement_beside_the_judgement_that_meets_a_held_row_is_tried_again(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lock wait that ends outside the judgement's own savepoint is a held row like every other, not a failed
    judgement."""
    found = never_fits(scene, "work")
    context, device = scene.desk.hub.app.state.hub, uuid.UUID(scene.short.id)
    entry = later.Entry(context, device, found.request(), time.monotonic() + 60)

    def beside(db: Any, *_: Any, **__: Any) -> dict[str, Any]:
        db.execute("UPDATE hub.work_start SET retry_at = retry_at WHERE session_id = %s", (found.session,))
        return starts.impossible(None, GIB, 1)

    with monkeypatch.context() as patched, row_held(scene, found):
        patched.setattr(starts, "dispatch", beside)
        assert later._judged(entry) == "row"
    assert later._judged(entry) is None
    assert found.post().json()["state"] == starts.IMPOSSIBLE


@pytest.mark.parametrize(("before", "state"), [(starts.TURN, "waiting"), (starts.DISK, starts.IMPOSSIBLE)])
def test_a_final_answer_lost_in_a_restart_never_ends_a_wait_for_disk_that_just_began(
    scene: Moves, before: str, state: str
) -> None:
    """Review 2 of #3904: the ticket waited longer than the backstop for its turn, then the worker found that its disk
    fits no device, left the ticket open for that answer and the hub restarted. The disk is only short by then: the
    start waits the whole backstop from the worker's judgement. One that waited for the disk before keeps the beginning
    of that wait. Red before for `turn`: the poll after the restart answered `impossible`."""
    backstop = int(starts.BACKSTOP.total_seconds())
    found = start(scene, "work")
    assert found.post().json() == {"state": "grant"}
    began = scene.now()
    scene.desk.execute(
        "UPDATE hub.work_start SET target = NULL, granted_at = NULL, reason = %s, rollout_at = %s", before, began
    )
    scene.desk.hub.clock.advance(backstop)
    scene.desk.online(scene.short, NEVER)
    scene.desk.online(scene.room, NEVER)
    with held(scene):
        assert found.post().json() == LEFT
    later.wait()
    judged = scene.now()
    assert found.row("closed_at, reason, retry_at, rollout_at") == (
        None,
        starts.DISK,
        judged,
        began if before == starts.DISK else judged,
    )
    [kept] = found.row("held")  # the figures of the answer the worker took back stay with its reason
    assert (kept["at"], kept["reason"]) == (format_time(judged), starts.DISK)
    later._found.clear()  # the hub restarted
    scene.desk.online(scene.short, MINI_FULL)
    answer = found.post().json()
    assert answer["state"] == state
    if state == starts.IMPOSSIBLE:
        assert answer["reason"] == starts.WAIT
        return
    assert waits(answer) == ("waiting", starts.DISK)
    scene.desk.hub.clock.advance(backstop)
    scene.desk.online(scene.short, MINI_FULL)
    answer = found.post().json()
    assert (answer["state"], answer["reason"]) == (starts.IMPOSSIBLE, starts.WAIT)


def test_a_final_answer_older_than_a_judgement_stands_is_made_anew(scene: Moves) -> None:
    """A device got room since: after `starts.RETRY` the kept answer is no word on the ticket any more."""
    found = never_fits(scene, "placed")
    for device in (scene.short, scene.room):
        scene.desk.online(device, ROOMY)
    scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()) + 1)
    with held(scene):
        assert found.post().json() == LEFT | USUAL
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
            while not tried and time.monotonic() < deadline:
                time.sleep(0.01)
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
    """A lock held for long: the worker waits `TRY_WAIT_MS` at most per try and holds no transaction in between, so
    neither a statement nor a snapshot of it lasts as long as the hold."""
    found = start(scene, "work")
    began: list[Any] = []
    alone = occupancy.lock_alone

    def counted(db: Any) -> None:
        began.append(db.execute("SELECT transaction_timestamp()").fetchone()[0])
        alone(db)

    with held(scene):
        monkeypatch.setattr(occupancy, "lock_alone", counted)
        assert found.post().json() == LEFT
        deadline = time.monotonic() + 5
        while len(began) < 4 and time.monotonic() < deadline:
            time.sleep(0.005)
    later.wait()
    assert len(began) >= 4
    pause = timedelta(seconds=later.PAUSE_S)
    assert all(after - before >= pause for before, after in pairwise(began))
    assert found.post().json() == {"state": "grant"}


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("writers_place", [False, True])
def test_a_start_is_granted_while_writers_take_the_audit_lock_again_at_once(
    scene: Moves, migrated_db: HubDatabase, kind: str, writers_place: bool
) -> None:
    """The scene of production: three writers hold the audit lock in turn and ask for it again right after each commit,
    so it is never free and no try ever gets it. The start needs none: its own request grants it. While the writers
    place as well (`occupancy.lock`), its place in the queue of the placement lock gets the worker its turn. The writers
    go on all the time."""
    found = start(scene, kind)
    assert found.post("close").json() == {"state": "closed"}  # opens the window of the write log
    ticket = Start(scene, kind, found.session, 2)
    stop = threading.Event()
    turns: list[int] = []

    def writes(number: int) -> None:
        with migrated_db.connect(migrated_db.writer_role, autocommit=True) as writer:
            while not stop.is_set():
                with writer.transaction():
                    if writers_place:
                        occupancy.lock(writer)
                    else:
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
            assert not any(free(scene, AUDIT_LOCK) for _ in range(5))
            answer = ticket.post().json()
            if not writers_place:
                assert answer["state"] == GRANTED[kind]
            assert until(lambda: ticket.row("target IS NOT NULL") == (True,))
            before = len(turns)
            assert until(lambda: len(turns) > before + 3)  # the writers never stopped
        finally:
            stop.set()
        for one in running:
            one.result(timeout=5)
    later.wait()
    assert ticket.post().json()["state"] == GRANTED[kind]


ANSWERED_S = 20
"""Ends a test whose request waits for a lock or a row the test holds: no bound of the request's time."""


@pytest.mark.parametrize("kind", KINDS)
def test_a_due_poll_and_a_refusal_are_judged_in_their_request_under_a_held_audit_lock(scene: Moves, kind: str) -> None:
    """A judgement takes the placement lock alone (ML-19): while a writer holds the audit lock the due poll of every
    kind gets its grant and the `refuse` of a grant on the caller's device, the only one it refuses itself, its judged
    wait - neither is left to the worker (`poll_after_ms`)."""
    found = start(scene, kind)
    assert found.post().json()["state"] == GRANTED[kind]
    for table in ("run_placement", "work_placement"):
        scene.desk.execute(f"UPDATE hub.{table} SET state = 'ended', reason = 'lost', ended_at = %s", scene.now())
    due = "UPDATE hub.work_start SET target = NULL, granted_at = NULL, retry_at = %s, reason = 'busy'"
    scene.desk.execute(due, scene.now())
    with ThreadPoolExecutor(max_workers=1) as asks, scene.desk.hub.pool.connection() as writer, writer.transaction():
        writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        answer = asks.submit(found.post).result(timeout=ANSWERED_S).json()
        assert (answer["state"], later.POLL_AFTER in answer) == (GRANTED[kind], False)
        assert found.row("target IS NOT NULL") == (True,)
        if kind == "work":
            refused = asks.submit(found.post, "refuse").result(timeout=ANSWERED_S).json()
            assert (*waits(refused), later.POLL_AFTER in refused) == ("waiting", starts.REFUSED, False)


def test_a_ticket_that_waits_for_its_judgement_is_asked_for_less_and_less_often(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ticket the worker was not able to judge: its device asks after 250 ms, then as long again as the ticket is old,
    up to the runner's usual interval - three polls more than without the field. One that was judged before is asked for
    in the same way from the poll on that left its next judgement."""
    found = start(scene, "work")
    asked: list[int] = []
    with held(scene):
        for _ in range(6):
            asked.append(found.post().json()[later.POLL_AFTER])
            scene.desk.hub.clock.advance(asked[-1] / 1000)
    assert asked == [250, 250, 500, 1000, 2000, 2000]
    later.wait()
    now, key = scene.now(), later._key(uuid.UUID(scene.short.id), found.request())
    asked = []
    for waited in (None, 0.1, 0.6, 1.5, 60):
        monkeypatch.setattr(later, "_waiting", {} if waited is None else {key: later.Wait(time.monotonic() - waited)})
        asked.append(round(later._poll_ms(key, now, now, now + starts.RETRY) / 100))
    assert asked == [2, 2, 6, 15, 20]
    assert timedelta(milliseconds=later.POLL_MS) * 5 == timedelta(seconds=later.GIVE_UP_S) < starts.LEASE


@pytest.mark.parametrize("kind", ["run", "placed"])
def test_a_placed_start_whose_ticket_another_transaction_holds_answers_its_placement(scene: Moves, kind: str) -> None:
    """A report of the placement holds the ticket's row: the poll never waits for it (`runplace.live`, `work.live`
    without a lock), whether the placement lives, ended before its start or the ticket closed."""
    found = start(scene, kind)
    placed = found.post().json()
    assert placed["state"] == "placed"

    def answer() -> dict[str, Any]:
        with scene.desk.hub.pool.connection() as writer, writer.transaction():
            writer.execute("SELECT 1 FROM hub.work_start WHERE session_id = %s FOR UPDATE", (found.session,))
            return dict(found.post().json())

    assert answer() == placed
    table = "run_placement" if kind == "run" else "work_placement"
    scene.desk.execute(f"UPDATE hub.{table} SET state = 'cancelled', reason = 'lost', ended_at = created_at")
    scene.desk.execute("UPDATE hub.work_start SET target = NULL, reason = 'busy'")
    assert answer() == ({"state": "unplaced", "reason": "busy"} if kind == "run" else {"state": "waiting"})
    scene.desk.execute("UPDATE hub.work_start SET closed_at = %s", scene.now())
    assert answer() == {"state": "closed"}


@contextmanager
def row_held(scene: Moves, found: Start) -> Iterator[None]:
    """A report or a judgement holds the row of the ticket until the block ends; the placement lock is free."""
    with scene.desk.hub.pool.connection() as writer, writer.transaction():
        writer.execute("SELECT 1 FROM hub.work_start WHERE session_id = %s FOR UPDATE", (found.session,))
        yield


@pytest.mark.parametrize("kind", KINDS)
def test_a_poll_of_an_ended_session_never_gets_what_its_held_ticket_still_has(scene: Moves, kind: str) -> None:
    """A live grant, attempt or placement whose session ended: the unlocked read still finds it, but the poll only
    waits, the worker's own try meets the held row, and the worker ends the ticket once the row is free."""
    found = start(scene, kind)
    assert found.post().json()["state"] == GRANTED[kind]
    scene.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", found.session)
    context, device = scene.desk.hub.app.state.hub, uuid.UUID(scene.short.id)
    with row_held(scene, found):
        with scene.desk.hub.pool.connection() as db, db.transaction(force_rollback=True):
            occupancy.lock_alone(db)
            with pytest.raises(starts.Held):
                later.judge(db, device, found.request(), scene.now(), context=context, effects=Effects())
        assert found.post().json() == left(kind)
        assert found.row("closed_at") == (None,)
    later.wait()
    assert found.row("target, closed_at") == (None, scene.now())
    table, reason = ("run_placement", "operation_ended") if kind == "run" else ("work_placement", "released")
    ended = [] if kind == "work" else [("cancelled", reason)]
    assert scene.desk.rows(f"SELECT state, reason FROM hub.{table}") == ended


def test_a_held_closed_ticket_of_a_started_vm_waits_until_its_placement_is_settled(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Placed while `work_vm_anywhere` was on, polled with it off, its target silent past the lease: while the ticket's
    row is held the poll neither waits for it nor answers the placement as `running`; the worker settles it (`lost`)."""
    found = start(scene, "placed")
    placed = found.post().json()
    scene.desk.execute("UPDATE hub.work_placement SET state = 'running', started_at = created_at")
    scene.desk.execute("UPDATE hub.work_start SET target = NULL, closed_at = %s", scene.now())
    monkeypatch.setattr("agent_hub.workplace.store.anywhere", lambda *_: False)
    assert found.post().json() == {**placed, "placement_state": "running"}
    scene.desk.execute("UPDATE hub.work_placement SET expires_at = created_at")
    monkeypatch.setattr("agent_hub.workplace.store.lapsed", lambda expires, now: expires <= now)
    with ThreadPoolExecutor(max_workers=1) as asks, row_held(scene, found):
        assert asks.submit(found.post).result(timeout=3).json() == LEFT
        assert scene.desk.rows("SELECT state FROM hub.work_placement") == [("running",)]
    later.wait()
    assert scene.desk.rows("SELECT state, reason FROM hub.work_placement") == [("lost", "device_lost")]
    assert found.post().json() == {**placed, "placement_state": "lost", "reason": "device_lost"}


@pytest.mark.parametrize("kind", KINDS)
def test_a_poll_of_a_started_placement_never_waits_for_its_held_closed_ticket(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The VM or the run started, so its ticket is closed, and a report holds the ticket's row: the poll of a run and of
    a placed work VM answers the placement it read, `running`. `work`: placed while `work_vm_anywhere` was on and polled
    with it off - it names no placement it did not settle, and the next poll with a free row does."""
    found = start(scene, "run" if kind == "run" else "placed")
    placed = found.post().json()
    target = scene.short if placed["device_id"] == scene.short.id else scene.room
    for event in ("accepted", "started"):
        sent = {"placement_id": placed["placement_id"], "event": event}
        if kind == "run" and event == "started":
            sent["token"] = "a" * 32
        report = scene.fleet.client(target).post(RUN_REPORT if kind == "run" else REPORT, json=sent)
        assert report.status_code == 200, report.text
    if kind == "work":
        monkeypatch.setattr("agent_hub.workplace.store.anywhere", lambda *_: False)
    running = {**placed, "placement_state": "running"}
    assert found.post().json() == running
    with ThreadPoolExecutor(max_workers=1) as asks, row_held(scene, found):
        answer = asks.submit(found.post).result(timeout=ANSWERED_S).json()
        assert answer == (LEFT if kind == "work" else running)
    later.wait()
    assert found.post().json() == running


def test_a_session_that_left_the_caller_during_its_poll_is_left_to_the_next_one(scene: Moves) -> None:
    """`starts._owner` found the session on the caller, the read that takes its row does not any more."""
    found = start(scene, "work")
    [(task,)] = scene.desk.rows("SELECT task_id FROM hub.session WHERE id = %s", found.session)
    with scene.desk.hub.pool.connection() as db, pytest.raises(starts.Held):
        starts._lock_owner(db, uuid.UUID(scene.room.id), found.request(), task)


STOP = "UPDATE hub.session SET state = 'stopped' WHERE id = %s"


@pytest.mark.parametrize("reported", [False, True])
@pytest.mark.parametrize("kind", KINDS)
def test_no_stop_commits_between_the_look_at_the_session_and_what_the_poll_hands_out(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, kind: str, reported: bool
) -> None:
    """The stop of the session comes right after the poll read that the session lives, before the poll renews or reads
    the grant, attempt or placement (`reported`: a report holds the ticket's row): it does not get the session's row, so
    it commits after the poll, and the next poll ends the ticket. Without the rows it committed there, and the runner
    got a grant of a stopped session."""
    found = start(scene, kind)
    granted = found.post().json()
    assert granted["state"] == GRANTED[kind]
    met: list[str] = []

    def stops() -> None:
        if met:
            return
        try:
            with scene.desk.hub.pool.connection() as other, other.transaction():
                other.execute("SET LOCAL lock_timeout = '50ms'")
                other.execute(STOP, (found.session,))
            met.append("committed")
        except psycopg.errors.LockNotAvailable:
            met.append("held")

    ticket = starts.ticket

    def overtaken_ticket(*args: Any) -> Any:
        stops()
        return ticket(*args)

    with row_held(scene, found) if reported else nullcontext(), monkeypatch.context() as patched:
        patched.setattr(starts, "ticket", overtaken_ticket)
        patched.setattr(later, "queue", lambda *_: None)  # the worker would meet the stop first
        # a grant only with its renewal, for which the ticket's row must be free
        assert found.post().json() == (LEFT if reported and kind == "work" else granted)
    assert met == ["held"]
    scene.desk.execute(STOP, found.session)
    assert found.post().json() == {"state": "closed"}


@pytest.mark.parametrize("rows", ["session", "task", "session and ticket"])
@pytest.mark.parametrize("kind", KINDS)
def test_a_poll_beside_an_open_stop_hands_nothing_out_and_the_worker_ends_the_ticket(
    scene: Moves, kind: str, rows: str
) -> None:
    """The stop holds the session's row, or the close of the task the task's, and has not committed: no read shows it
    yet, so the poll names neither the grant nor the placement, and it renews nothing."""
    found = start(scene, kind)
    assert found.post().json()["state"] == GRANTED[kind]
    before = found.row("expires_at, target")
    scene.desk.hub.clock.advance(1)
    with (
        ThreadPoolExecutor(max_workers=1) as asks,
        scene.desk.hub.pool.connection() as writer,
        writer.transaction(),
    ):
        if rows == "task":
            of_session = "(SELECT task_id FROM hub.session WHERE id = %s)"
            writer.execute(f"SELECT 1 FROM hub.task WHERE id = {of_session} {taskstate.ROW_LOCK}", (found.session,))
        else:
            writer.execute(STOP, (found.session,))
        if rows == "session and ticket":
            writer.execute("SELECT 1 FROM hub.work_start WHERE session_id = %s FOR UPDATE", (found.session,))
        assert asks.submit(found.post).result(timeout=3).json() == left(kind)
        assert found.row("expires_at, target") == before
        if rows == "task":  # the session ends with its task, in the same transaction
            writer.execute(STOP, (found.session,))
    later.wait()
    assert found.row("target, closed_at") == (None, scene.now())
    assert found.post().json() == {"state": "closed"}


@pytest.mark.parametrize("kind", KINDS)
def test_a_poll_beside_a_writer_of_its_session_gets_its_grant_once_that_one_committed(scene: Moves, kind: str) -> None:
    """The session goes on: the worker renews what the poll did not hand out, and the next poll answers it."""
    found = start(scene, kind)
    granted = found.post().json()
    with ThreadPoolExecutor(max_workers=1) as asks, scene.desk.hub.pool.connection() as writer, writer.transaction():
        writer.execute(f"SELECT 1 FROM hub.session WHERE id = %s {taskstate.ROW_LOCK}", (found.session,))
        scene.desk.hub.clock.advance(1)
        assert asks.submit(found.post).result(timeout=3).json() == left(kind)
    later.wait()
    assert found.row("expires_at") == (scene.now() + (starts.LEASE if kind == "work" else runplace.ATTEMPT_LEASE),)
    assert found.post().json() == granted


def test_an_attempt_made_before_the_poll_was_left_is_answered_by_the_next_poll(scene: Moves) -> None:
    """`later.left` holds no row of the session, so it neither names nor renews an attempt a judgement made since the
    poll read its ticket."""
    found = start(scene, "run")
    placed = found.post().json()
    before = found.row("expires_at")
    [(task,)] = scene.desk.rows("SELECT task_id FROM hub.session WHERE id = %s", found.session)
    scene.desk.hub.clock.advance(1)
    asked, device = found.request(), uuid.UUID(scene.short.id)
    with scene.desk.hub.pool.connection() as db, db.transaction():
        answer = later.left(db, device, asked, scene.now(), task_id=task, vm_class=None, placed=False)
    assert answer == left("run")
    assert found.row("expires_at") == before
    assert found.post().json() == placed


@pytest.mark.parametrize("kind", KINDS)
def test_a_held_ticket_answers_no_request_of_another_size(scene: Moves, kind: str) -> None:
    """The error of the judged path, never the grant or placement of the ticket; its own request gets that one."""
    found = start(scene, kind)
    granted = found.post().json()
    assert granted["state"] == GRANTED[kind]
    with row_held(scene, found):
        assert found.post(cpus=2).status_code == OTHER_SIZE[kind]
        assert found.post().json() == (LEFT if kind == "work" else granted)  # a grant only with its renewal
    later.wait()
    assert found.post().json() == granted


def test_a_grant_close_to_its_end_whose_ticket_is_held_is_not_answered(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The poll cannot renew it. Its lease ends while the row is held, and the device's one grant goes to another start:
    a runner that got the first grant would start beside it in the same room."""
    first = start(scene, "work")
    assert first.post().json() == {"state": "grant"}
    _, other = scene.task(state="working")
    second = Start(scene, "work", other, 2)
    scene.desk.offline(scene.room)
    scene.desk.hub.clock.advance(int(starts.LEASE.total_seconds()) - 1)
    with row_held(scene, first), monkeypatch.context() as patched:
        patched.setattr(later, "queue", lambda *_: None)  # the worker's tries would hold the placement lock at times
        assert first.post().json() == LEFT
        scene.desk.hub.clock.advance(2)
        assert second.post().json() == {"state": "grant"}
    assert waits(first.post().json()) == ("waiting", "busy")
    assert (first.row("target"), second.row("target IS NOT NULL")) == ((None,), (True,))


PLACEMENT = {"run": "run_placement", "placed": "work_placement"}


@pytest.mark.parametrize("runs", [False, True])
@pytest.mark.parametrize("kind", ["run", "placed"])
def test_an_expired_placement_whose_ticket_is_held_is_not_answered(scene: Moves, kind: str, runs: bool) -> None:
    """Its target fell silent, before the start or after it: the poll neither names it nor settles it without the row,
    and the worker does once the row is free."""
    found = start(scene, kind)
    placed = found.post().json()
    assert placed["state"] == "placed"
    if runs:
        scene.desk.execute(f"UPDATE hub.{PLACEMENT[kind]} SET state = 'running', started_at = created_at")
        scene.desk.execute("UPDATE hub.work_start SET target = NULL, closed_at = %s", scene.now())
    scene.desk.hub.clock.advance(int(runplace.ATTEMPT_LEASE.total_seconds()) + 1)
    for device in (scene.short, scene.room):
        scene.desk.online(device, ROOMY)
    states = f"SELECT state, reason FROM hub.{PLACEMENT[kind]} WHERE id = %s"
    with row_held(scene, found):
        assert found.post().json() == left(kind)
        assert scene.desk.rows(states, placed["placement_id"]) == [("running" if runs else "placed", None)]
    later.wait()
    assert scene.desk.rows(states, placed["placement_id"]) == [("lost", "device_lost")]
    again = found.post().json()
    if runs:
        assert again == {**placed, "placement_state": "lost", "reason": "device_lost"}
    else:
        assert (again["state"], again["placement_id"] != placed["placement_id"]) == ("placed", True)


def test_an_attempt_past_its_transfer_window_whose_ticket_is_held_is_not_answered(scene: Moves) -> None:
    """Its target still reports, but the workspace never arrived."""
    found = start(scene, "run")
    attempt = found.post().json()["placement_id"]
    since = scene.now() - runplace.TRANSFER_WINDOW
    scene.desk.execute("UPDATE hub.run_placement SET state = 'accepted', accepted_at = %s", since)
    scene.desk.execute("UPDATE hub.work_start SET target = NULL")
    with row_held(scene, found):
        assert found.post().json() == left("run")
    later.wait()
    ended = scene.desk.rows("SELECT state, reason FROM hub.run_placement WHERE id = %s", attempt)
    assert ended == [("lost", "transfer_timeout")]


def test_an_expired_attempt_of_another_ticket_does_not_carry_the_operation(scene: Moves) -> None:
    """The source ends its run for good on an answer `duplicate`: an attempt that is over before its start is settled
    first, under the row of its own ticket, and the run is placed anew."""
    first, second = rivals(scene)
    old = first.post().json()["placement_id"]
    scene.desk.hub.clock.advance(int(runplace.ATTEMPT_LEASE.total_seconds()) + 1)
    for device in (scene.short, scene.room):
        scene.desk.online(device, ROOMY)
    with row_held(scene, first):
        assert second.post().json() == left("run")
        assert scene.desk.rows("SELECT state FROM hub.run_placement") == [("placed",)]
    later.wait()
    answer = second.post().json()
    assert (answer["state"], answer["duplicate"], answer["placement_id"] != old) == ("placed", False, True)
    assert scene.desk.rows("SELECT state, reason FROM hub.run_placement WHERE id = %s", old) == [
        ("lost", "device_lost")
    ]


def test_a_held_run_ticket_answers_no_other_operation(scene: Moves) -> None:
    """Neither its live attempt nor, once it is closed, how it ended."""
    found = start(scene, "run")
    assert found.post().json()["state"] == "placed"
    found.operation = operation(scene, found.session)
    with row_held(scene, found):
        answer = found.post()
        assert (answer.status_code, answer.json()["error"]) == (409, "id_conflict")
    scene.desk.execute("UPDATE hub.work_start SET target = NULL, closed_at = %s", scene.now())
    with row_held(scene, found):
        assert found.post().status_code == 409


def test_a_held_ticket_of_a_ci_check_answers_no_request_of_another_size(scene: Moves) -> None:
    """Its cores and, as on the judged path, the RAM they have in the caller's class now."""
    found = start(scene, "work")
    client = scene.fleet.client(scene.short)

    def ask(cpus: int) -> Any:
        return client.post(PATH, json=sized(found.session, 1, cpus, kind="ci"))

    assert ask(1).json() == {"state": "grant"}
    with row_held(scene, found):
        assert ask(2).status_code == 400
        assert ask(1).json() == LEFT
    later.wait()
    assert ask(1).json() == {"state": "grant"}
    scene.desk.execute("UPDATE hub.work_start SET memory_mib = memory_mib + 1")
    with row_held(scene, found):
        assert ask(1).status_code == 400


def test_a_held_ticket_with_the_ram_of_another_class_waits(scene: Moves) -> None:
    """The hub placed it in its target's class: that RAM is no error of the caller (`starts._foreign`)."""
    found = start(scene, "work")
    assert found.post().json() == {"state": "grant"}
    scene.desk.execute("UPDATE hub.work_start SET memory_mib = memory_mib + 1")
    with row_held(scene, found):
        assert found.post().json() == LEFT
        assert found.post(cpus=2).status_code == 400
    later.wait()


def test_a_held_ticket_of_a_size_only_a_placement_had_waits(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """`starts._unoffered_placed` settles it once its row is free."""
    found = start(scene, "placed")
    assert found.post().json()["state"] == "placed"
    scene.desk.execute("UPDATE hub.device SET vm_class = NULL WHERE id = %s", scene.short.id)
    monkeypatch.setattr("agent_hub.workplace.store.anywhere", lambda *_: False)
    with held(scene) as writer:
        writer.execute("SELECT 1 FROM hub.work_start WHERE session_id = %s FOR UPDATE", (found.session,))
        assert found.post().json() == LEFT
    later.wait()
    assert found.post().json()["state"] == starts.IMPOSSIBLE


def test_a_judgement_nobody_asks_for_any_more_is_given_up_and_a_poll_brings_it_back(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    found = start(scene, "work")
    monkeypatch.setattr(later, "GIVE_UP_S", 0.0)
    with caplog.at_level(logging.WARNING, "agent_hub.capacity"), held(scene):
        assert found.post().json() == LEFT
        later.wait()
    (record,) = caplog.records
    assert TOLD.fullmatch(record.getMessage())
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
            (text,) = told()
            assert TOLD.fullmatch(text)
        later.wait()
    assert len(told()) == 1
    assert found.session not in {str(key[1]) for key in later._waiting}
    assert found.post().json() == {"state": "grant"}


def test_a_ticket_abandoned_behind_another_gets_no_room_any_more(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """The first judgement lasts until nobody asks for the second ticket any more: it is not judged then, and its next
    poll is."""
    first = start(scene, "placed")
    second = Start(scene, "placed", first.session, 2)
    original = later.judge
    judged: list[str] = []

    def judge(db: Any, device: uuid.UUID, req: starts.Request, now: Any, **rest: Any) -> Any:
        judged.append(req.ticket)
        key = later._key(device, second.request())
        with later._lock:
            if key in later._pending:
                later._pending[key] = replace(later._pending[key], until=time.monotonic())
        return original(db, device, req, now, **rest)

    with monkeypatch.context() as patched:
        patched.setattr(later, "judge", judge)
        with held(scene):
            assert [one.post().json() for one in (first, second)] == [LEFT, LEFT]
        later.wait()
    assert judged == [f"{1:016x}"]
    assert first.row("target IS NOT NULL") == (True,)
    assert second.row("target, reason, retry_at") == (None, None, scene.now())
    assert second.session not in {str(key[1]) for key in later._waiting}
    assert second.post().json()["state"] == "placed"


@pytest.mark.parametrize("in_the_lock", [False, True])
@pytest.mark.parametrize("kind", KINDS)
def test_a_try_after_the_end_of_its_entry_judges_nothing(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, kind: str, in_the_lock: bool
) -> None:
    """The end is read before the try, which then takes no lock, and once more when the wait for the lock outlasted
    it."""
    found = start(scene, kind)
    until = time.monotonic() + (0.5 if in_the_lock else 0.0)
    taken: list[bool] = []
    alone = occupancy.lock_alone

    def outlasts(db: Any) -> None:
        alone(db)
        taken.append(True)
        time.sleep(max(until - time.monotonic(), 0.0))

    monkeypatch.setattr(occupancy, "lock_alone", outlasts)
    context = scene.desk.hub.app.state.hub
    assert later._judged(later.Entry(context, uuid.UUID(scene.short.id), found.request(), until)) == "late"
    assert taken == ([True] if in_the_lock else [])
    assert scene.desk.rows("SELECT count(*) FROM hub.work_start") == [(0,)]


def asks_of_an_idle_worker(monkeypatch: pytest.MonkeyPatch) -> Callable[..., later.Key]:
    """The worker's own data emptied and its thread left out: the test runs `later._drained` itself. Returns a request
    of a ticket, which it queues, and its key."""
    context, device, session = cast(Any, None), uuid.uuid4(), uuid.uuid4()
    monkeypatch.setattr(later, "_pending", OrderedDict())
    monkeypatch.setattr(later, "_waiting", {})
    monkeypatch.setattr(later, "_drain", {"drain": Future()})
    monkeypatch.setattr(later, "PAUSE_S", 0.0)

    def ask(ticket: str, action: Any = "poll") -> later.Key:
        asked = starts.Request(session_id=session, ticket=ticket * 16, cpus=1, kind="work", action=action)
        later.queue(context, device, asked)
        return later._key(device, asked)

    return ask


def test_a_long_wait_that_ends_with_its_first_try_is_logged_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The ticket stood behind others for longer than `later.GIVE_UP_S`; one that waited for less is not named."""
    ask = asks_of_an_idle_worker(monkeypatch)
    monkeypatch.setattr(later, "_judged", lambda _entry: None)
    later._waiting[ask("0")].since -= later.GIVE_UP_S + 2
    ask("1")
    with caplog.at_level(logging.WARNING, "agent_hub.capacity"):
        later._drained()
    assert [one.getMessage() for one in caplog.records] == ["work_start.judgement_left kind=work waited_s=12"]
    assert not later._waiting


def test_a_request_that_comes_during_a_late_try_goes_on_with_the_same_wait(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The ticket had no judgement yet, so its wait goes on and is logged once in all."""
    ask = asks_of_an_idle_worker(monkeypatch)
    key = ask("0")
    wait = later._waiting[key]
    wait.since -= later.GIVE_UP_S + 2
    tried: list[bool] = []

    def judged(_entry: later.Entry) -> str | None:
        tried.append(later._waiting[key] is wait)
        if len(tried) > 1:
            return None
        ask("0")
        return "late"

    monkeypatch.setattr(later, "_judged", judged)
    with caplog.at_level(logging.WARNING, "agent_hub.capacity"):
        later._drained()
    assert tried == [True, True]
    assert len(caplog.records) == 1
    assert not later._waiting


@pytest.mark.parametrize(("met", "order"), [("lock", "00001"), ("row", "01010")])
def test_a_held_lock_never_puts_a_younger_ticket_first_and_a_held_row_does(
    monkeypatch: pytest.MonkeyPatch, met: str, order: str
) -> None:
    """Three failed tries, an odd number: the older ticket is tried again first when it met the held lock, also when a
    newer request of it came during the try; behind the younger one when it met a held row."""
    ask = asks_of_an_idle_worker(monkeypatch)
    tried: list[str] = []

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


def test_a_close_goes_before_a_judgement_that_met_the_held_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    """It needs no lock; one that met a held row lets the judgement have its turn."""
    ask = asks_of_an_idle_worker(monkeypatch)
    met = {1: "lock", 2: "row"}
    tried: list[tuple[str, str]] = []

    def judged(entry: later.Entry) -> str | None:
        tried.append((entry.req.ticket[0], entry.req.action))
        if len(tried) == 1:
            ask("1", "close")
        return met.get(len(tried))

    monkeypatch.setattr(later, "_judged", judged)
    ask("0")
    ask("1")
    later._drained()
    assert tried == [("0", "poll"), ("1", "close")] * 2
    assert not later._waiting


def test_a_close_that_met_a_held_row_wins_over_a_poll_that_came_during_its_try(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The worker has the `close` in hand, so the poll finds nothing pending and queues itself; the `close` takes its
    place when it is put back, without an end by time, and the poll is not tried."""
    ask = asks_of_an_idle_worker(monkeypatch)
    tried: list[tuple[str, str, bool]] = []

    def judged(entry: later.Entry) -> str | None:
        tried.append((entry.req.ticket[0], entry.req.action, entry.until == math.inf))
        if len(tried) > 1:
            return None
        ask("0")
        return "row"

    monkeypatch.setattr(later, "_judged", judged)
    ask("0", "close")
    ask("1")
    later._drained()
    assert tried == [("0", "close", True), ("1", "poll", False), ("0", "close", True)]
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


@pytest.mark.parametrize("broken", ["_tell", "_over"])
def test_a_drain_that_fails_leaves_the_next_request_a_new_one(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, broken: str
) -> None:
    """What fails beside the judgement itself ends that drain and is logged; with nothing pending no other follows, and
    the next request that is left to the worker starts a new one, which judges its ticket."""
    monkeypatch.setattr(later, "FAILED_PAUSE_S", 0.0)
    found = start(scene, "work")
    original = getattr(later, broken)
    failed: list[bool] = []

    def fails_once(*args: Any) -> None:
        if not failed:
            failed.append(True)
            raise RuntimeError("broken")
        original(*args)

    monkeypatch.setattr(later, broken, fails_once)
    context, device = scene.desk.hub.app.state.hub, uuid.UUID(scene.short.id)
    with caplog.at_level(logging.ERROR, "agent_hub.capacity"):
        later.queue(context, device, found.request())  # its ticket is not there, so this judges nothing
        later.wait()
    assert [record.getMessage() for record in caplog.records] == ["work_start.drain_failed"]
    assert "drain" not in later._drain
    with held(scene):
        assert found.post().json() == LEFT
    later.wait()
    assert found.row("target = caller") == (True,)


@pytest.mark.parametrize(("broken", "met", "order"), [("_tell", "row", "1201"), ("_over", None, "120")])
def test_a_drain_that_fails_is_followed_by_one_new_drain_after_a_pause(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, broken: str, met: str | None, order: str
) -> None:
    """What is pending then waits for no further request: neither the `close` of ticket 1 in hand that met a held row,
    nor the one of ticket 2 that comes during the pause, which starts no second drain."""
    ask = asks_of_an_idle_worker(monkeypatch)
    drains: list[Callable[[], None]] = []
    paused: list[float] = []
    tried: list[str] = []

    def submit(drain: Callable[[], None]) -> Future[None]:
        drains.append(drain)
        return Future()

    def sleep(seconds: float) -> None:
        paused.append(seconds)
        if seconds == later.FAILED_PAUSE_S:
            ask("2", "close")
            assert not drains

    def judged(entry: later.Entry) -> str | None:
        tried.append(entry.req.ticket[0])
        return met if len(tried) == 1 else None

    original = getattr(later, broken)

    def fails_once(*args: Any) -> None:
        if len(tried) == 1:
            raise RuntimeError("broken")
        original(*args)

    monkeypatch.setattr(later, "_worker", SimpleNamespace(submit=submit))
    monkeypatch.setattr(later, "time", SimpleNamespace(sleep=sleep, monotonic=time.monotonic))
    monkeypatch.setattr(later, "_judged", judged)
    monkeypatch.setattr(later, broken, fails_once)
    ask("0")
    ask("1", "close")
    with caplog.at_level(logging.ERROR, "agent_hub.capacity"):
        later._drained()
        assert (len(drains), "drain" in later._drain) == (1, True)
        drains[0]()
    assert [record.getMessage() for record in caplog.records] == ["work_start.drain_failed"]
    assert "".join(tried) == order
    assert paused == [later.FAILED_PAUSE_S]
    assert len(drains) == 1
    assert not later._pending
    assert "drain" not in later._drain


@pytest.mark.parametrize("asked_again", [False, True])
@pytest.mark.parametrize(
    ("broken", "met"), [("_tell", None), ("_tell", "late"), ("_tell", "lock"), ("_tell", "row"), ("_over", None)]
)
def test_a_failure_after_a_try_leaves_no_wait_of_a_ticket_with_nothing_pending(
    monkeypatch: pytest.MonkeyPatch, broken: str, met: str | None, asked_again: bool
) -> None:
    """A wait stays exactly while something of its ticket is pending - an entry put back, or a request that came during
    the try -, and keeps its beginning then; nothing would ever take away another one."""
    ask = asks_of_an_idle_worker(monkeypatch)

    def judged(_entry: later.Entry) -> str | None:
        if asked_again:
            ask("0")
        return met

    def fails(*_: Any) -> None:
        raise RuntimeError("broken")

    monkeypatch.setattr(later, "_judged", judged)
    key = ask("0")
    begun = later._waiting[key]
    with monkeypatch.context() as patched:
        patched.setattr(later, broken, fails)
        with pytest.raises(RuntimeError, match="broken"):
            later._drain_pending()
    stays = asked_again or met in {"lock", "row"}
    assert list(later._pending) == ([key] if stays else [])
    assert later._waiting == ({key: begun} if stays else {})
    monkeypatch.setattr(later, "_judged", lambda _entry: None)
    later._drain_pending()
    assert not later._waiting


def test_a_wait_for_the_worker_does_not_end_between_a_failed_drain_and_its_successor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`later.wait` begun right after the failed drain was taken out, before the next one is entered."""
    ask = asks_of_an_idle_worker(monkeypatch)
    waiting = threading.Thread(target=later.wait, daemon=True)
    judged: list[str] = []
    original = later._start
    ended_early: list[bool] = []

    def start_late() -> None:
        assert "drain" not in later._drain
        waiting.start()
        waiting.join(0.3)
        ended_early.append(not waiting.is_alive())
        original()

    def judge(entry: later.Entry) -> None:
        judged.append(entry.req.ticket[0])

    def fails_once(*_: Any) -> None:
        if len(judged) == 1:
            raise RuntimeError("broken")

    monkeypatch.setattr(later, "FAILED_PAUSE_S", 0.0)
    monkeypatch.setattr(later, "_judged", judge)
    monkeypatch.setattr(later, "_tell", fails_once)
    monkeypatch.setattr(later, "_start", start_late)
    ask("0")
    ask("1")
    later._drained()
    waiting.join(30)
    assert not waiting.is_alive()
    assert ended_early == [False]
    assert judged == ["0", "1"]
    assert not later._drain


def test_a_refusal_overtaken_by_a_judgement_voids_no_newer_grant(scene: Moves) -> None:
    found = start(scene, "work")
    assert found.post().json() == {"state": "grant"}
    context = scene.desk.hub.app.state.hub
    with scene.desk.hub.pool.connection() as db, db.transaction():
        occupancy.lock(db)
        device = uuid.UUID(scene.short.id)
        later.judge(db, device, found.request("refuse"), scene.now(), context=context, effects=Effects())
    assert found.post().json() == {"state": "grant"}


OWN = ["work", "ci"]
"""The kinds whose grant is on the caller's own device, so the caller refuses it."""


@pytest.mark.parametrize("kind", OWN)
def test_a_refusal_whose_ticket_is_held_gives_its_grant_back_and_no_poll_renews_it(scene: Moves, kind: str) -> None:
    found = start(scene, kind)
    assert found.post().json() == {"state": "grant"}
    before = found.row("target, granted_at, expires_at")
    scene.desk.hub.clock.advance(1)
    with row_held(scene, found):
        assert found.post("refuse").json() == LEFT
        assert found.post().json() == LEFT
        assert found.row("target, granted_at, expires_at") == before
    later.wait()
    given_back = (None, None, starts.REFUSED, scene.now() + starts.RETRY)
    assert found.row("target, granted_at, reason, retry_at") == given_back
    assert waits(found.post().json()) == ("waiting", starts.REFUSED)
    assert not [key for key in later._refused if str(key[1]) == found.session]
    scene.desk.hub.clock.advance(4)
    assert found.post().json() == {"state": "grant"}


@pytest.mark.parametrize("lock_held", [False, True])
@pytest.mark.parametrize("kind", OWN)
def test_a_poll_that_comes_before_the_worker_gives_the_refused_grant_back_itself(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, kind: str, lock_held: bool
) -> None:
    """The ticket's row is free again, but the worker did not try yet, or gave up."""
    found = start(scene, kind)
    assert found.post().json() == {"state": "grant"}
    monkeypatch.setattr(later, "queue", lambda *_: None)
    with row_held(scene, found):
        assert found.post("refuse").json() == LEFT
    with held(scene) if lock_held else nullcontext():
        assert found.post().json()["state"] == "waiting"
    assert found.row("target, granted_at, reason") == (None, None, starts.REFUSED)


@pytest.mark.parametrize("kind", OWN)
def test_a_kept_refusal_never_gives_a_newer_grant_back(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The holder of the row gave the ticket another grant: neither the worker nor the next poll takes that one."""
    found = start(scene, kind)
    assert found.post().json() == {"state": "grant"}
    [(refused,)] = scene.desk.rows("SELECT granted_at FROM hub.work_start")
    with row_held(scene, found), monkeypatch.context() as patched:
        patched.setattr(later, "queue", lambda *_: None)
        assert found.post("refuse").json() == LEFT
    scene.desk.hub.clock.advance(1)
    newer = "UPDATE hub.work_start SET granted_at = %s, expires_at = %s"
    scene.desk.execute(newer, scene.now(), scene.now() + starts.LEASE)
    scene.desk.hub.clock.advance(1)
    kept = found.request("refuse").refusing(refused)
    entry = later.Entry(scene.desk.hub.app.state.hub, uuid.UUID(scene.short.id), kept, time.monotonic() + 60)
    assert later._judged(entry) is None
    granted = scene.now() - timedelta(seconds=1)
    assert found.row("target IS NOT NULL, granted_at, expires_at") == (True, granted, scene.now() + starts.LEASE)
    assert found.post().json() == {"state": "grant"}
    assert found.row("granted_at") == (granted,)


@pytest.mark.parametrize("kind", ["run", "placed"])
def test_a_refusal_of_a_start_the_hub_placed_leaves_it_although_its_ticket_is_held(scene: Moves, kind: str) -> None:
    """Only its target refuses it, by its report: the caller's refusal is a poll."""
    found = start(scene, kind)
    granted = found.post().json()
    with row_held(scene, found):
        assert found.post("refuse").json()["state"] == left(kind)["state"]
    later.wait()
    assert found.post().json() == granted


@pytest.mark.parametrize("kind", OWN)
def test_a_hub_that_restarted_gets_the_refusal_again(scene: Moves, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    """What the process kept is gone: the poll renews the grant, and the device checks and refuses it again."""
    found = start(scene, kind)
    assert found.post().json() == {"state": "grant"}
    with row_held(scene, found), monkeypatch.context() as patched:
        patched.setattr(later, "queue", lambda *_: None)
        assert found.post("refuse").json() == LEFT
    monkeypatch.setattr(later, "_refused", {})
    assert found.post().json() == {"state": "grant"}
    assert found.post("refuse").json()["state"] == "waiting"
    assert found.row("target, reason") == (None, starts.REFUSED)


@pytest.mark.parametrize("kind", KINDS)
def test_a_refusal_of_an_ended_session_whose_ticket_is_held_ends_that_ticket(scene: Moves, kind: str) -> None:
    found = start(scene, kind)
    assert found.post().json()["state"] == GRANTED[kind]
    scene.desk.execute(STOP, found.session)
    with row_held(scene, found):
        assert found.post("refuse").json() == left(kind)
        assert found.row("closed_at") == (None,)
    later.wait()
    assert found.row("target, closed_at") == (None, scene.now())


def test_a_judgement_the_hub_refuses_is_over_and_one_of_a_closed_pool_too(scene: Moves) -> None:
    found = start(scene, "work")
    assert found.post().json() == {"state": "grant"}
    context = scene.desk.hub.app.state.hub
    until = time.monotonic() + 60
    refused = later.Entry(context, uuid.UUID(scene.short.id), found.request(cpus=2), until)  # not the ticket's size
    with scene.desk.hub.pool.connection() as db, db.transaction(force_rollback=True):
        occupancy.lock_alone(db)
        with pytest.raises(HubError, match="request_invalid"):
            later.judge(db, refused.device, refused.req, scene.now(), context=context, effects=Effects())
    assert later._judged(refused) is None
    closed = cast(Any, SimpleNamespace(pool=SimpleNamespace(closed=True)))
    assert later._judged(later.Entry(closed, refused.device, refused.req, until)) is None
    assert found.row("cpus, target IS NOT NULL, closed_at") == (1, True, None)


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
    for action in ("close", "poll", "refuse"):  # nobody wants the start any more: its `close` goes first and stays
        later.queue(context, device, asked(action, "1" * 16))
    assert [(entry.req.ticket[0], entry.req.action) for entry in pending.values()] == [("1", "close"), ("0", "refuse")]
    assert next(iter(pending.values())).until == math.inf


def test_a_waiting_poll_is_judged_with_the_scope_of_the_newest_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #4367: the standing polls of a test run's ticket merge into the one that waits, which kept the scope
    of the first. A poll without a scope (a runner on stale device state) followed by one that names `run` is judged as
    the test VM's; a refusal kept for the ticket keeps its action and takes the newest scope as well."""
    pending: OrderedDict[later.Key, later.Entry] = OrderedDict()
    monkeypatch.setattr(later, "_pending", pending)
    monkeypatch.setattr(later, "_waiting", {})
    monkeypatch.setattr(later, "_drain", {"drain": Future()})  # a drain that takes nothing
    context, device, session = cast(Any, None), uuid.uuid4(), uuid.uuid4()

    def asked(action: Any, scope: str | None) -> starts.Request:
        named: dict[str, Any] = {} if scope is None else {"scope": scope}
        return starts.Request(session_id=session, ticket="0" * 16, cpus=4, kind="work", action=action, **named)

    later.queue(context, device, asked("poll", None))
    later.queue(context, device, asked("poll", "run"))
    assert [entry.req.scope for entry in pending.values()] == ["run"]
    later.queue(context, device, asked("refuse", "run"))
    later.queue(context, device, asked("poll", None))
    assert [(entry.req.action, entry.req.scope) for entry in pending.values()] == [("refuse", None)]


def test_a_start_judged_in_its_request_names_no_time(scene: Moves) -> None:
    """A judgement made in the request, as the fixture `work_starts_judged_in_their_request` puts it back for these
    tests, answers with the reason of a wait and names no time; on the hub's own path no request judges."""
    found = start(scene, "work")
    assert found.post().json() == {"state": "grant"}
    _, other = scene.task(state="working")
    scene.desk.offline(scene.room)
    answer = Start(scene, "work", other, 2).post().json()
    assert waits(answer) == ("waiting", "busy")
    assert later.POLL_AFTER not in answer
