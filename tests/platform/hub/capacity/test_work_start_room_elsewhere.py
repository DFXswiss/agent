"""The record of room elsewhere (ADR-2020 D-2020-14, ML-18 of docs/platform/runner-host-inventory.md): every
judgement of `POST /v1/device/work-start` that gives no grant records on the ticket whether another eligible device of
the task had room for the start (`agent_hub.capacity.starts`, "Room elsewhere"; migration
`20261222190010_work_start_room_elsewhere`).

The case of production on 2026-12-22: a subagent's session sat on a device with 8 GiB of disk left to promise and got
no work VM for an hour (`hub.work_start.reason` `disk`), while other devices had hundreds of GiB free. Its tickets now
say so: `room_elsewhere` is true. The figure of ML-18 counts such tickets (`FIGURE_SQL`); it falls to zero only once the
hub places the work VM on the device with room.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.capacity import disk, room, starts
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.capacity.test_run_placement import operation
from tests.platform.hub.capacity.test_work_start import PATH, waits
from tests.platform.hub.capacity.test_work_start_disk import GIB, MINI_FULL, NEW_MINI, ROOMY, child, m6, sized
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.tasks.support import Desk

FIGURE_SQL = (
    "SELECT count(*) FROM hub.work_start WHERE kind = 'work' AND room_elsewhere AND created_at >= %s"
    " AND (granted_at IS NULL OR granted_at - created_at > interval '60 seconds')"
)
"""The production figure of ML-18 (docs/platform/runner-host-inventory.md, "Acceptance of every placement package"): the
tickets of the kind `work` created since a time that got no grant, or waited more than 60 s for it, while another
eligible device had room. A ticket that was granted, judged again and granted later keeps its last grant time
(`granted_at`); the earlier ones stay in `hub.row_history`."""


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    """The scene of `test_work_start_disk`: the session's device `short` and the other device `room`, both online with
    RAM to spare and of the class sold (M6)."""
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, ROOM)
    desk.online(desk.scene.other_device, ROOM)
    moves = Moves(desk, fleet)
    m6(moves, moves.short, moves.room)
    return moves


def elsewhere(scene: Moves, session: str) -> list[Any]:
    """`room_elsewhere` of the session's tickets, oldest first."""
    return [
        row[0]
        for row in scene.desk.rows(
            "SELECT room_elsewhere FROM hub.work_start WHERE session_id=%s ORDER BY seq", session
        )
    ]


def figure(scene: Moves, since: Any) -> int:
    return int(scene.desk.rows(FIGURE_SQL, since)[0][0])


def test_a_subagent_on_a_full_device_records_the_room_of_another(scene: Moves) -> None:
    """The production case: the subagent's start waits for the disk of its session's device, the other device has the
    disk and the RAM. Today's hub still grants it only there; the ticket records that it waits only for that binding."""
    started = scene.now()
    task, session = scene.task(state="working")
    sub = child(scene, task, session)
    scene.desk.online(scene.short, MINI_FULL)
    scene.desk.online(scene.room, ROOMY)
    client = scene.fleet.client(scene.short)
    assert waits(client.post(PATH, json=sized(sub, 1, 1)).json()) == ("waiting", "disk")
    assert scene.desk.rows("SELECT reason FROM hub.work_start WHERE session_id=%s", sub) == [("disk",)]
    assert elsewhere(scene, sub) == [True]
    assert scene.mark(session).requested_at is None  # no move of the task for a subagent's start
    assert figure(scene, started) == 1


BACKSTOP_S = int(starts.BACKSTOP.total_seconds())
BOUND = (
    " s for 15 GiB of disk on the device of its session, the only device it may start on, and that device had no room"
    " for it."
)
ROOM_THERE = " Another device had room, but this start is not placed there."
ONE_CORE_ADVICE = " End work VMs you no longer need, or ask again later."


def started_run(scene: Moves, session: str, state: str = "executing") -> None:
    """A `test.run` of the session on its own device, decided now as `agent_hub.operations.register` decides one: a
    running turn with it is never cut (`marks.cut_prompt` reads the operations decided in the turn)."""
    found = operation(scene, session, state=state)
    scene.desk.execute("UPDATE hub.operation SET decided_at = %s WHERE id = %s", scene.now(), found)


@pytest.mark.parametrize("state", ["working", "idle"])
def test_a_test_vm_of_a_full_device_ends_with_the_true_reason(scene: Moves, state: str) -> None:
    """The case of production on 2026-12-26: a main session's `test.run` waits for the disk of its full device while
    another device has room. The running operation itself keeps the task from a move, so none is asked, the ticket
    records the room elsewhere, and the refusal names the binding instead of saying that no device came free. It never
    advises fewer cores for one core."""
    _, session = scene.task(state=state)
    started_run(scene, session)
    scene.desk.online(scene.short, MINI_FULL, load=(5, 10))
    scene.desk.online(scene.room, ROOMY, load=(55, 30))
    client = scene.fleet.client(scene.short)
    assert waits(client.post(PATH, json=sized(session, 1, 1)).json()) == ("waiting", "disk")
    assert elsewhere(scene, session) == [True]
    scene.desk.hub.clock.advance(BACKSTOP_S)
    scene.desk.online(scene.short, MINI_FULL, load=(5, 10))
    scene.desk.online(scene.room, ROOMY, load=(55, 30))
    answer = client.post(PATH, json=sized(session, 1, 1)).json()
    assert (answer["state"], answer["reason"]) == ("impossible", "wait")
    assert answer["message"] == f"A VM of 1 cores waited {BACKSTOP_S}{BOUND}{ROOM_THERE}{ONE_CORE_ADVICE}"
    assert scene.mark(session).requested_at is None  # never a move while the run executes


def test_a_refusal_without_room_elsewhere_names_no_other_device(scene: Moves) -> None:
    _, session = scene.task(state="working")
    started_run(scene, session)
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, MINI_FULL)
    client = scene.fleet.client(scene.short)
    assert waits(client.post(PATH, json=sized(session, 1, 1)).json()) == ("waiting", "disk")
    scene.desk.hub.clock.advance(BACKSTOP_S)
    scene.desk.online(scene.short, MINI_FULL)
    message = client.post(PATH, json=sized(session, 1, 1)).json()["message"]
    assert message == f"A VM of 1 cores waited {BACKSTOP_S}{BOUND}{ONE_CORE_ADVICE}"


def session_state(scene: Moves, session: str, state: str) -> None:
    scene.desk.execute("UPDATE hub.session SET state = %s WHERE id = %s", state, session)


@pytest.mark.parametrize("state", ["suspended", "vm_assigning", "agent_starting"])
def test_a_suspended_or_resuming_session_keeps_its_waiting_test_vm(scene: Moves, state: str) -> None:
    """The refusals "The central VM request ended." of 2026-12-26: the session was suspended for being idle while its
    `test.run` waited. The ticket now stays open, polled before its retry time and judged after it, and is granted once
    the device has the disk."""
    _, session = scene.task(state="working")
    started_run(scene, session)
    scene.desk.online(scene.short, MINI_FULL)
    scene.desk.online(scene.room, ROOMY)
    client = scene.fleet.client(scene.short)
    assert waits(client.post(PATH, json=sized(session, 1, 1)).json()) == ("waiting", "disk")
    session_state(scene, session, state)
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "waiting"}  # before its retry time
    scene.desk.hub.clock.advance(4)
    assert waits(client.post(PATH, json=sized(session, 1, 1)).json()) == ("waiting", "disk")
    scene.desk.hub.clock.advance(4)
    scene.desk.online(scene.short, {**MINI_FULL, disk.ROOM: 40 * GIB})  # VMs ended: the disk came free
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "grant"}


@pytest.mark.parametrize("state", ["suspended", "vm_assigning", "agent_starting"])
def test_such_a_session_keeps_its_waiting_work_vm_as_well(scene: Moves, state: str) -> None:
    """Without any `test.run`: the hub may hold an old state of a session its device works for."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, MINI_FULL)
    client = scene.fleet.client(scene.short)
    assert waits(client.post(PATH, json=sized(session, 1, 1)).json()) == ("waiting", "disk")
    session_state(scene, session, state)
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "waiting"}  # before its retry time
    scene.desk.hub.clock.advance(4)
    scene.desk.online(scene.short, {**MINI_FULL, disk.ROOM: 40 * GIB})
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "grant"}


@pytest.mark.parametrize("running", [False, True], ids=["no-test-run", "test-run"])
@pytest.mark.parametrize("state", ["stopping", "stopped", "failed"])
@pytest.mark.parametrize("wait", [0, 4], ids=["before-retry", "judged"])
def test_the_end_of_the_session_ends_its_waiting_start(scene: Moves, state: str, running: bool, wait: int) -> None:
    _, session = scene.task(state="working")
    if running:
        started_run(scene, session)
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, MINI_FULL)
    client = scene.fleet.client(scene.short)
    assert waits(client.post(PATH, json=sized(session, 1, 1)).json()) == ("waiting", "disk")
    session_state(scene, session, state)
    scene.desk.hub.clock.advance(wait)
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "closed"}


def test_without_another_device_with_room_the_record_is_false(scene: Moves) -> None:
    """The same start while the other device is away, then while it has no disk: false, and the figure stays zero."""
    started = scene.now()
    task, session = scene.task(state="working")
    sub = child(scene, task, session)
    scene.desk.online(scene.short, MINI_FULL)
    scene.desk.offline(scene.room)
    client = scene.fleet.client(scene.short)
    assert waits(client.post(PATH, json=sized(sub, 1, 1)).json()) == ("waiting", "disk")
    assert elsewhere(scene, sub) == [False]
    scene.desk.hub.clock.advance(4)
    scene.desk.online(scene.room, MINI_FULL)
    assert waits(client.post(PATH, json=sized(sub, 1, 1)).json()) == ("waiting", "disk")
    assert elsewhere(scene, sub) == [False]
    assert figure(scene, started) == 0


def test_the_record_stays_true_once_true(scene: Moves) -> None:
    """True at the first judgement; the other device leaves, the start is judged again (false then) and finally granted
    after more than 60 s: the ticket keeps true and counts in the figure."""
    started = scene.now()
    task, session = scene.task(state="working")
    sub = child(scene, task, session)
    scene.desk.online(scene.short, MINI_FULL)
    scene.desk.online(scene.room, ROOMY)
    client = scene.fleet.client(scene.short)
    assert waits(client.post(PATH, json=sized(sub, 1, 1)).json()) == ("waiting", "disk")
    scene.desk.hub.clock.advance(4)
    scene.desk.offline(scene.room)
    assert waits(client.post(PATH, json=sized(sub, 1, 1)).json()) == ("waiting", "disk")
    assert elsewhere(scene, sub) == [True]
    scene.desk.hub.clock.advance(61)
    scene.desk.online(scene.short, {**MINI_FULL, disk.ROOM: 40 * GIB})  # VMs ended: the disk came free
    assert client.post(PATH, json=sized(sub, 1, 1)).json() == {"state": "grant"}
    assert elsewhere(scene, sub) == [True]
    assert figure(scene, started) == 1
    assert client.post(PATH, json=sized(sub, 1, 1, action="close")).json() == {"state": "closed"}
    assert elsewhere(scene, sub) == [True]


TIGHT = {**ROOMY, "vm_memory_budget_mib": 16384, "vm_memory_used_mib": 8192, "memory_free_mib": 1700}
"""A device with the disk and without the capacity warning (1700 MiB is more than a tenth of its budget) whose free RAM
cannot hold a work VM of one core (2048 MiB): no room by its reported RAM."""


def test_a_device_without_the_ram_for_the_start_is_passed_without_reading_its_bookings(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other device passes size, strain and disk but its reported RAM cannot hold the start: the record is false
    and no booking of it is read (the test in memory comes first). With the RAM free again the same start records
    true."""
    task, session = scene.task(state="working")
    sub = child(scene, task, session)
    scene.desk.online(scene.short, MINI_FULL)
    scene.desk.online(scene.room, TIGHT)
    reads: list[str] = []
    booked_many = room.booked_many

    def counted(*args: Any, **options: Any) -> dict[str, int]:
        reads.extend(str(device) for device in args[1])
        return booked_many(*args, **options)

    monkeypatch.setattr(room, "booked_many", counted)
    client = scene.fleet.client(scene.short)
    assert waits(client.post(PATH, json=sized(sub, 1, 1)).json()) == ("waiting", "disk")
    assert elsewhere(scene, sub) == [False]
    assert reads == []
    scene.desk.hub.clock.advance(4)
    scene.desk.online(scene.short, MINI_FULL)
    scene.desk.online(scene.room, ROOMY)
    assert waits(client.post(PATH, json=sized(sub, 1, 1)).json()) == ("waiting", "disk")
    assert elsewhere(scene, sub) == [True]
    assert reads == [scene.room.id]


def test_a_start_granted_at_once_records_nothing(scene: Moves) -> None:
    """A grant at the first judgement records no room elsewhere (NULL) and never counts in the figure."""
    started = scene.now()
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "grant"}
    assert elsewhere(scene, session) == [None]
    assert figure(scene, started) == 0


def test_a_move_records_true(scene: Moves) -> None:
    """A main session's start whose task's release to a device with room was asked: its target had room."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, MINI_FULL, load=(5, 10))
    scene.desk.online(scene.room, ROOMY, load=(55, 30))
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(session, 1, 1)).json() == {"state": "moving"}
    assert elsewhere(scene, session) == [True]


def test_a_main_session_that_cannot_move_records_the_room_it_cannot_reach(scene: Moves) -> None:
    """A caller without `capacity.move` never moves its task: the start waits for the disk of its own device while the
    other device has room - the binding ML-18 ends, counted by the figure."""
    _, session = scene.task(state="working")
    scene.desk.execute(
        "UPDATE hub.device SET features = array_remove(features, 'capacity.move') WHERE id = %s", scene.short.id
    )
    scene.desk.online(scene.short, MINI_FULL, load=(5, 10))
    scene.desk.online(scene.room, ROOMY, load=(55, 30))
    client = scene.fleet.client(scene.short)
    assert waits(client.post(PATH, json=sized(session, 1, 1)).json()) == ("waiting", "disk")
    assert elsewhere(scene, session) == [True]


def test_an_impossible_start_records_the_room_elsewhere_on_its_closed_ticket(scene: Moves) -> None:
    """A subagent's 8 cores on a new mini that can never hold them, another device with room: the start ends at once
    (today's state), and its closed ticket says that another device could have held it."""
    task, session = scene.task(state="working")
    sub = child(scene, task, session)
    scene.desk.online(scene.short, NEW_MINI)
    scene.desk.online(scene.room, ROOMY)
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(sub, 1, 8)).json()["state"] == "impossible"
    assert scene.desk.rows(
        "SELECT reason, room_elsewhere, closed_at IS NOT NULL FROM hub.work_start WHERE session_id=%s", sub
    ) == [("disk", True, True)]


def test_a_ci_check_records_the_room_of_another_device(scene: Moves) -> None:
    """A CI check waits for the disk of its controller while another device of the workgroup has room."""
    task, session = scene.task(state="working")
    scene.desk.execute(
        "INSERT INTO hub.pr_link (wg_id,epoch,tag,task_id,session_id,created_at) VALUES (%s,1,'test',%s,%s,%s)",
        scene.desk.wg,
        task,
        session,
        scene.now(),
    )
    scene.desk.online(scene.room, MINI_FULL)
    scene.desk.online(scene.short, ROOMY)
    controller = scene.fleet.client(scene.room)
    assert waits(controller.post(PATH, json=sized(session, 1, 1, kind="ci")).json()) == ("waiting", "disk")
    assert scene.desk.rows("SELECT kind, room_elsewhere FROM hub.work_start WHERE session_id=%s", session) == [
        ("ci", True)
    ]


def test_the_record_reads_the_bookings_of_at_most_weighed_devices(
    scene: Moves,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every other device has room before its bookings and none after: the judgement reads the bookings of
    `starts.WEIGHED` devices, all in vain, and records false (ADR-1191: a bounded number of statements)."""
    targets = [scene.device(ROOMY) for _ in range(starts.WEIGHED + 1)]
    task, session = scene.task(state="working", away=tuple(targets))
    sub = child(scene, task, session)
    m6(scene, *targets)
    scene.desk.online(scene.short, MINI_FULL, load=(90, 80))
    for device in targets:
        scene.desk.online(device, ROOMY, load=(1, 2))
    scene.desk.offline(scene.room)
    reads = _booked_full(monkeypatch)
    client = scene.fleet.client(scene.short)
    assert waits(client.post(PATH, json=sized(sub, 1, 1)).json()) == ("waiting", "disk")
    assert [len(batch) for batch in reads] == [starts.WEIGHED]  # one batch of exactly the bound
    assert elsewhere(scene, sub) == [False]


def _booked_full(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Every device booked full from now on (`room.booked_many`); the devices of each batch read, in order. A read of
    `room.booked_mib` (one device, one round of statements per moving task) fails the test."""
    reads: list[list[str]] = []

    def full(_db: Any, device_ids: Any, _now: Any, **_kw: Any) -> dict[str, int]:
        reads.append([str(device) for device in device_ids])
        return dict.fromkeys(reads[-1], 10_000_000)

    def single(*_args: Any, **_kw: Any) -> int:
        raise AssertionError("a work start reads no device's bookings on its own (`room.booked_mib`)")

    monkeypatch.setattr(room, "booked_many", full)
    monkeypatch.setattr(room, "booked_mib", single)
    return reads


def test_a_device_the_move_read_counts_after_the_bound_is_used_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """The move read the bookings of `starts.WEIGHED` devices; one of them has room for the start (not for the whole
    moved task) and comes after a device with room by its reported RAM that the move never read: the record passes the
    unread device without a statement and still finds the room of the read one (Review 1 of #2097, pass 2)."""

    class Item:
        def __init__(self, device_id: str) -> None:
            self.device_id = device_id

    read = [f"read-{n}" for n in range(starts.WEIGHED)]
    eligible: Any = [(0, Item("caller"), None), (1, Item("unread"), None)]
    eligible += [(2 + n, Item(device_id), None) for n, device_id in enumerate(read)]
    bookings = dict.fromkeys(read[:-1], 10_000) | {read[-1]: 0}
    reads: list[str] = []

    def booked(_db: Any, device_ids: Any, _now: Any, **_kw: Any) -> dict[str, int]:
        reads.extend(device_ids)
        return dict.fromkeys(device_ids, 0)

    monkeypatch.setattr(room, "booked_many", booked)
    monkeypatch.setattr(room, "has_room", lambda _item, need, booked_now: booked_now + need <= 4096)
    assert starts._room_elsewhere(None, "caller", eligible, need=2048, now=None, bookings=bookings)  # type: ignore[arg-type]
    assert reads == []
    assert "unread" not in bookings


def test_the_move_and_the_record_share_their_bound(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """A main session whose targets are all booked full: the move weighs `starts.WEIGHED` of them, and the record of
    the waiting start reads no further booking."""
    targets = [scene.device(ROOMY) for _ in range(starts.WEIGHED + 1)]
    _, session = scene.task(state="working", away=tuple(targets))
    m6(scene, *targets)
    scene.desk.online(scene.short, MINI_FULL, load=(90, 80))
    for device in targets:
        scene.desk.online(device, ROOMY, load=(1, 2))
    scene.desk.offline(scene.room)
    reads = _booked_full(monkeypatch)
    client = scene.fleet.client(scene.short)
    assert waits(client.post(PATH, json=sized(session, 1, 1)).json()) == ("waiting", "disk")
    # the move's one batch of exactly the bound; the record reads no further batch
    assert [len(set(batch)) for batch in reads] == [starts.WEIGHED]
    assert elsewhere(scene, session) == [False]
