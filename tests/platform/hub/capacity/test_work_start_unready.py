"""A work start whose own device can start no new work VM now (ML-18, `agent_hub.capacity.starts.Request.unready`,
contracts/changes/ML-18-UNREADY-DEVICE.md): its work image is missing, the volume of its slot homes is away or its
network boundary does not hold.

The scene of `test_work_start_placed.py`: the session's device `A` and a second device `B`, both with room. While the
polls of a ticket name `unready`, the judgement leaves `A` out as it leaves a device out that refused the ticket; where
no other device could ever take the start, or none may (the switch off, a caller without `work.placed`), the answer is
`closed` at once and the runner refuses with its own reason - unless the VM already runs elsewhere.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any, cast
from uuid import UUID, uuid4

import pytest

from agent_hub.capacity import disk, starts
from agent_hub.capacity import later as later_store
from agent_hub.scheduler import occupancy
from agent_hub.workplace import store as work
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.capacity.test_work_start import PATH, waits
from tests.platform.hub.capacity.test_work_start_disk import child, sized
from tests.platform.hub.capacity.test_work_start_placed import (
    FULL,
    GIB,
    ROOMY,
    busy,
    placements,
    poll,
    report,
    scene,
    switched_off,
    switches,
    ticket_of,
)

__all__ = ["scene", "switches"]

CLOSED = {"state": "closed"}


def lacking(scene: Moves, session: str, reason: str = "image", ticket: int = 1, scope: str | None = "task") -> Any:
    """`A`'s poll of the session's ticket that names why `A` can start no work VM now (`scope` None: it names no scope,
    as a runner whose device state lacked `work_start_scope` for that request)."""
    body = {**sized(session, ticket, 1, scope=scope), "unready": reason}
    answer = scene.fleet.client(scene.short).post(PATH, json=body)
    assert answer.status_code == 200, answer.text
    return answer.json()


def later(scene: Moves) -> None:
    """The ticket's retry time passed; both devices reported again, `A` with room, `B` full."""
    scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()) + 1)
    scene.desk.online(scene.short, ROOMY)
    scene.desk.online(scene.room, FULL)


def without_the_feature(scene: Moves, device: Any) -> None:
    scene.desk.execute(
        "UPDATE hub.device SET features = array_remove(features, 'work.placed') WHERE id = %s", device.id
    )


@pytest.mark.parametrize("reason", ["image", "volume", "boundary"])
def test_the_start_goes_to_another_device_though_the_callers_own_is_first_in_the_order(
    scene: Moves, reason: str
) -> None:
    """`B` carries the work, so the order alone names `A` (`test_work_start_placed.py`, the reversed scene): with
    `unready` the start goes to `B`."""
    _, session = scene.task(state="working")
    busy(scene, scene.room, 3)
    answer = lacking(scene, session, reason)
    assert (answer["state"], answer["device_id"]) == ("placed", scene.room.id)
    assert placements(scene, session) == [(scene.room.id, "placed", None)]


def test_a_start_the_other_device_refused_waits_for_it_and_never_goes_to_the_caller(scene: Moves) -> None:
    """`B` is held back after its refusal and `A` has room but cannot start: the ticket waits `refused`."""
    _, session = scene.task(state="working")
    placement = lacking(scene, session)["placement_id"]
    assert report(scene, scene.room, placement, "refused", "no_room").json() == {"state": "refused"}
    scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()) + 1)
    scene.desk.online(scene.short, ROOMY)
    scene.desk.online(scene.room, ROOMY)
    assert waits(lacking(scene, session)) == ("waiting", starts.REFUSED)
    assert ticket_of(scene, session)[3] == starts.REFUSED
    assert [row[:2] for row in placements(scene, session)] == [(scene.room.id, "refused")]


def test_the_caller_is_judged_again_once_its_poll_names_nothing(scene: Moves) -> None:
    """`B` is full for now: the start waits for it while `A` names `unready`; the first poll without it goes to `A`."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.room, FULL)
    assert waits(lacking(scene, session, "boundary")) == ("waiting", starts.DISK)
    assert ticket_of(scene, session)[3] == starts.DISK
    later(scene)
    assert waits(lacking(scene, session, "boundary")) == ("waiting", starts.DISK)
    later(scene)
    answer = poll(scene, session)
    assert (answer["state"], answer["device_id"]) == ("placed", scene.short.id)


def test_without_another_eligible_device_the_start_is_closed_at_once(scene: Moves) -> None:
    """`B` takes no part: a wait could end only at `A`, whose runner knows why it cannot start and says so."""
    _, session = scene.task(state="working")
    without_the_feature(scene, scene.room)
    assert lacking(scene, session) == CLOSED
    assert ticket_of(scene, session)[2:4] == (True, work.INELIGIBLE)
    assert lacking(scene, session) == CLOSED  # the closed ticket stays closed
    assert placements(scene, session) == []


def test_a_disk_no_other_device_can_ever_hold_closes_the_start(scene: Moves) -> None:
    """`B` can never hold the VM's disk: `closed`, never `impossible`, which would speak for `A` as well."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.room, {**FULL, disk.MAX: 10 * GIB})  # below the clone of one core
    assert lacking(scene, session) == CLOSED
    assert ticket_of(scene, session)[2:4] == (True, starts.DISK)
    assert placements(scene, session) == []


@pytest.mark.parametrize("switches", [True], indirect=True)
def test_with_the_switch_off_it_only_closes(scene: Moves) -> None:
    """`work_vm_anywhere` off: no ticket opens, and a grant `A` already holds goes back instead of being renewed."""
    task, session = scene.task(state="working")
    assert lacking(scene, session) == CLOSED
    assert scene.desk.rows("SELECT count(*) FROM hub.work_start WHERE session_id = %s", session) == [(0,)]
    sub = child(scene, task, session)
    assert poll(scene, sub, 2) == {"state": "grant"}
    assert lacking(scene, sub, ticket=2) == CLOSED
    assert ticket_of(scene, sub)[2] is True
    assert placements(scene, sub) == []


def test_a_caller_that_did_not_announce_the_feature_is_only_closed(scene: Moves) -> None:
    _, session = scene.task(state="working")
    without_the_feature(scene, scene.short)
    assert lacking(scene, session) == CLOSED
    assert scene.desk.rows("SELECT count(*) FROM hub.work_start WHERE session_id = %s", session) == [(0,)]


def test_an_unscoped_poll_of_an_eligible_caller_waits_for_its_scope_and_is_never_closed(scene: Moves) -> None:
    """Review 2 of #4367 at 1b3c5a18: a poll naming `unready` and no `scope` - a runner of `KEPT_DISK_VERSION` whose
    device state lacked `work_start_scope` for that request - was closed, although `B` could take the start. It waits,
    unplaced and unjudged, and opens no ticket; the first poll that names the scope places it on `B`."""
    _, session = scene.task(state="working")
    busy(scene, scene.room, 3)
    for _ in range(2):
        assert lacking(scene, session, scope=None) == {"state": "waiting"}
    assert scene.desk.rows("SELECT count(*) FROM hub.work_start WHERE session_id = %s", session) == [(0,)]
    answer = lacking(scene, session)
    assert (answer["state"], answer["device_id"]) == ("placed", scene.room.id)
    assert placements(scene, session) == [(scene.room.id, "placed", None)]


def test_an_unscoped_poll_keeps_a_waiting_ticket_and_answers_a_placed_one(scene: Moves) -> None:
    """A ticket a poll naming the scope opened waits for `B`, which is full: a poll without the scope neither closes it
    nor judges it, and renews its time. Once placed on `B`, a poll without the scope answers that placement as every
    poll of a placed ticket does (`work.unjudged`), and the placement lives on."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.room, FULL)
    assert waits(lacking(scene, session)) == ("waiting", starts.DISK)
    expires = scene.desk.rows("SELECT expires_at FROM hub.work_start WHERE session_id = %s", session)
    scene.desk.hub.clock.advance(5)
    assert lacking(scene, session, scope=None)["state"] == "waiting"
    assert ticket_of(scene, session)[2] is False
    assert scene.desk.rows("SELECT expires_at FROM hub.work_start WHERE session_id = %s", session) > expires
    later(scene)
    scene.desk.online(scene.room, ROOMY)
    scene.desk.online(scene.short, FULL)
    placed = lacking(scene, session)
    assert (placed["state"], placed["device_id"]) == ("placed", scene.room.id)
    again = lacking(scene, session, scope=None)
    assert (again["state"], again["placement_id"]) == ("placed", placed["placement_id"])
    assert ticket_of(scene, session)[2] is False
    assert placements(scene, session) == [(scene.room.id, "placed", None)]


@pytest.mark.parametrize("switches", [True], indirect=True)
def test_an_unscoped_poll_is_closed_where_nothing_is_placed(scene: Moves) -> None:
    """With `work_vm_anywhere` off nothing waits for a scope: the poll without it is closed as before."""
    _, session = scene.task(state="working")
    assert lacking(scene, session, scope=None) == CLOSED


def test_an_unscoped_poll_of_a_caller_outside_the_placements_is_closed(scene: Moves) -> None:
    """A caller without `work.placed` (as one below `KEPT_DISK_VERSION`) keeps today's answer: closed at once."""
    _, session = scene.task(state="working")
    without_the_feature(scene, scene.short)
    assert lacking(scene, session, scope=None) == CLOSED
    assert scene.desk.rows("SELECT count(*) FROM hub.work_start WHERE session_id = %s", session) == [(0,)]


def running(scene: Moves) -> tuple[str, str]:
    """A session whose start `A` could not take and whose VM runs on `B`: the session and the placement."""
    _, session = scene.task(state="working")
    placement = str(lacking(scene, session)["placement_id"])
    assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    assert report(scene, scene.room, placement, "started").json() == {"state": "running"}
    return session, placement


@contextmanager
def held(scene: Moves, session: str) -> Iterator[None]:
    """Another transaction holds the row of the session's ticket: a poll waits for nothing, neither does the hub's
    worker, and the answer says when to ask again."""
    with scene.desk.hub.pool.connection() as writer, writer.transaction():
        writer.execute("SELECT 1 FROM hub.work_start WHERE session_id = %s FOR UPDATE", (session,))
        with ThreadPoolExecutor(max_workers=1) as asks:
            answer = asks.submit(lacking, scene, session).result(timeout=3)
        assert answer == {"state": "waiting", later_store.POLL_AFTER: later_store.FIRST_POLL_MS}
        request = starts.Request(**sized(session, 1, 1), unready="image")
        context = scene.desk.hub.app.state.hub
        entry = later_store.Entry(context, UUID(scene.short.id), request, time.monotonic() + 60)
        assert later_store._judged(entry) == "row"
        yield


def test_a_vm_that_runs_elsewhere_is_kept_when_the_switch_goes_off(scene: Moves) -> None:
    """The switch goes off between the start of the VM on `B` and the next poll, which still names `unready`: the
    closed ticket answers the running placement like the poll of any placed start, so the session gets its VM."""
    session, placement = running(scene)
    with switched_off(scene):
        answer = lacking(scene, session)
        assert answer == poll(scene, session)
        assert (answer["state"], answer["placement_id"], answer["placement_state"]) == ("placed", placement, "running")
        assert placements(scene, session) == [(scene.room.id, "running", None)]
        with held(scene, session):
            pass
        later_store.wait()
        assert lacking(scene, session) == answer


def test_a_start_not_begun_elsewhere_ends_when_the_switch_goes_off(scene: Moves) -> None:
    """No VM runs yet: the ticket and its placement end, since `A`, the only device left, cannot take the start."""
    _, session = scene.task(state="working")
    assert lacking(scene, session)["state"] == "placed"
    with switched_off(scene):
        with held(scene, session):
            pass
        later_store.wait()
        assert lacking(scene, session) == CLOSED
        assert ticket_of(scene, session)[2] is True
        assert placements(scene, session) == [(scene.room.id, "cancelled", "released")]


@contextmanager
def placing(scene: Moves) -> Iterator[None]:
    """Another placement holds the placement lock: every judgement is left to the hub's worker."""
    with scene.desk.hub.pool.connection() as writer, writer.transaction():
        occupancy.lock_alone(writer)
        yield


@pytest.fixture
def idle(monkeypatch: pytest.MonkeyPatch) -> OrderedDict[later_store.Key, later_store.Entry]:
    """The worker's own data emptied and its thread left out: the test runs `later._drained` itself. What waits."""
    pending: OrderedDict[later_store.Key, later_store.Entry] = OrderedDict()
    monkeypatch.setattr(later_store, "_pending", pending)
    monkeypatch.setattr(later_store, "_waiting", {})
    monkeypatch.setattr(later_store, "_refused", {})
    monkeypatch.setattr(later_store, "_drain", {"drain": Future()})
    return pending


LEFT = {"state": "waiting", later_store.POLL_AFTER: later_store.FIRST_POLL_MS}


@pytest.mark.parametrize("appears", [True, False])
def test_the_worker_judges_by_the_word_of_the_newest_poll(
    scene: Moves, idle: OrderedDict[later_store.Key, later_store.Entry], appears: bool
) -> None:
    """Two polls of a ticket meet the held lock and only the second one names `unready`, or only the first one does:
    `B` carries the work, so the order alone names `A`, and the start goes to `B` only with the reason."""
    _, session = scene.task(state="working")
    busy(scene, scene.room, 3)
    with placing(scene):
        for names in (not appears, appears):
            assert (lacking(scene, session) if names else poll(scene, session)) == LEFT
    assert len(idle) == 1
    later_store._drained()
    target = scene.room if appears else scene.short
    assert placements(scene, session) == [(target.id, "placed", None)]


def test_the_newest_poll_changes_the_word_of_what_waits_and_nothing_else(
    idle: OrderedDict[later_store.Key, later_store.Entry],
) -> None:
    """The place in the order stays, and so do a refusal and a `close`, whose own requests never name the reason."""
    context, device, session = cast(Any, None), uuid4(), uuid4()

    def ask(ticket: str, action: Any = "poll", unready: Any = None) -> None:
        named = {} if unready is None else {"unready": unready}
        request = starts.Request(session_id=session, ticket=ticket * 16, cpus=1, kind="work", action=action, **named)
        later_store.queue(context, device, request)

    def waits() -> list[tuple[str, str, str | None]]:
        return [(entry.req.ticket[0], entry.req.action, entry.req.unready) for entry in idle.values()]

    ask("0")
    ask("1", unready="volume")
    ask("0", unready="image")
    assert waits() == [("0", "poll", "image"), ("1", "poll", "volume")]
    ask("0", unready="boundary")
    ask("1")
    assert waits() == [("0", "poll", "boundary"), ("1", "poll", None)]
    ask("0")
    ask("1", "refuse")
    ask("1", unready="image")
    assert waits() == [("0", "poll", None), ("1", "refuse", "image")]
    ask("1", "close")
    ask("1", unready="image")
    assert waits() == [("1", "close", None), ("0", "poll", None)]


def test_a_poll_that_meets_the_held_lock_is_placed_elsewhere_by_the_worker(scene: Moves) -> None:
    _, session = scene.task(state="working")
    busy(scene, scene.room, 3)
    with placing(scene):
        assert lacking(scene, session) == LEFT
        assert placements(scene, session) == []
    later_store.wait()
    assert placements(scene, session) == [(scene.room.id, "placed", None)]


@pytest.mark.parametrize("row", [False, True], ids=["lock", "row"])
def test_the_worker_closes_a_start_no_other_device_may_take(scene: Moves, row: bool) -> None:
    """The poll meets the held placement lock, or the held row of its ticket, which waited for `B` until `B` left the
    placements: it is answered at once that it waits, and the worker ends the ticket `closed`, never with a grant."""
    _, session = scene.task(state="working")
    if row:
        scene.desk.online(scene.room, FULL)
        assert waits(lacking(scene, session)) == ("waiting", starts.DISK)
        later(scene)
    without_the_feature(scene, scene.room)
    with scene.desk.hub.pool.connection() as writer, writer.transaction():
        if row:
            writer.execute("SELECT 1 FROM hub.work_start WHERE session_id = %s FOR UPDATE", (session,))
        else:
            occupancy.lock_alone(writer)
        answer = lacking(scene, session)
        assert (answer["state"], later_store.POLL_AFTER in answer) == ("waiting", True)
        assert ticket_of(scene, session)[2] is False
    later_store.wait()
    assert ticket_of(scene, session)[2:4] == (True, work.INELIGIBLE)
    assert lacking(scene, session) == CLOSED
    assert placements(scene, session) == []


def test_the_worker_tries_the_end_again_while_the_row_is_held(scene: Moves) -> None:
    """`starts.close_or_leave` with `leave` False: `Held` instead of the answer of a request, and nothing written."""
    _, session = scene.task(state="working")
    assert lacking(scene, session)["state"] == "placed"
    request = starts.Request(**sized(session, 1, 1), unready="image")
    key = (request.session_id, request.ticket, UUID(scene.short.id), request.kind)
    with scene.desk.hub.pool.connection() as writer, writer.transaction():
        writer.execute("SELECT 1 FROM hub.work_start WHERE session_id = %s FOR UPDATE", (session,))
        with scene.desk.hub.pool.connection() as db, db.transaction():
            with pytest.raises(starts.Held):
                starts.close_or_leave(db, request, key, scene.now(), leave=False)
            assert starts.close_or_leave(db, request, key, scene.now()) == LEFT
    assert ticket_of(scene, session)[2] is False
    assert placements(scene, session) == [(scene.room.id, "placed", None)]


def test_only_a_work_start_names_it_and_only_with_a_known_reason(scene: Moves) -> None:
    """As the contract: a `poll` of a work start, never its `refuse` or `close`."""
    _, session = scene.task(state="working")
    client = scene.fleet.client(scene.short)
    for body in (
        {"kind": "ci", "unready": "image"},
        {"kind": "work", "unready": "slots"},
        {"action": "refuse", "unready": "image"},
        {"action": "close", "unready": "image"},
    ):
        wrong = client.post(PATH, json={**sized(session, 1, 1), **body}, extensions={"contract": False})
        assert (wrong.status_code, wrong.json()["error"]) == (400, "request_invalid"), body
    assert scene.desk.rows("SELECT count(*) FROM hub.work_start WHERE session_id = %s", session) == [(0,)]


def test_an_explicit_null_is_refused_and_not_read_as_an_absent_field(scene: Moves) -> None:
    """As the contract, which knows no null for `unready`: on the poll it belongs to and on every other request."""
    _, session = scene.task(state="working")
    client = scene.fleet.client(scene.short)
    answers = {
        f"{kind} {action}": client.post(
            PATH,
            json={**sized(session, 1, 1), "kind": kind, "action": action, "unready": None},
            extensions={"contract": False},
        )
        for kind, action in (("work", "poll"), ("work", "refuse"), ("work", "close"), ("ci", "poll"))
    }
    found = {name: (answer.status_code, answer.json().get("error")) for name, answer in answers.items()}
    assert found == dict.fromkeys(answers, (400, "request_invalid"))
    assert scene.desk.rows("SELECT count(*) FROM hub.work_start WHERE session_id = %s", session) == [(0,)]
