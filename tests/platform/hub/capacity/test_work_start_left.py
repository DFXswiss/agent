"""A work start on the running hub's own path (V23 of docs/platform/hub-call-inventory/, ADR-1191): no request judges
it, also while every lock is free. The request answers what is true of its ticket and `poll_after_ms`, the hub's worker
judges the ticket right after that answer, and the next poll tells what it decided, without a judgement of its own."""

from __future__ import annotations

import threading
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.capacity import later, starts
from agent_hub.runplace import store as runplace
from agent_hub.scheduler import occupancy
from agent_hub.workplace import store as work
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.capacity.test_run_placement import REPORT
from tests.platform.hub.capacity.test_work_start import waits
from tests.platform.hub.capacity.test_work_start_disk import M6_WITH_POOL, MINI_FULL, rollout
from tests.platform.hub.capacity.test_work_start_later import (
    GRANTED,
    KINDS,
    LEFT,
    NEVER,
    ROOMY,
    USUAL,
    Start,
    held,
    left,
    rivals,
    scene,
    start,
)
from tests.platform.hub.capacity.test_work_start_locks import _held as release_asked
from tests.platform.hub.capacity.test_work_start_placed import report

__all__ = ["scene"]

pytestmark = pytest.mark.usefixtures("work_starts_left")


@pytest.fixture
def judging(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The thread of every try of the placement lock by a work start and of every judgement under it, in order."""
    found: list[str] = []
    tried, under = occupancy.try_alone, starts._under_lock

    def try_alone(db: Any) -> bool:
        found.append(threading.current_thread().name)
        return tried(db)

    def under_lock(*args: Any, **options: Any) -> dict[str, Any]:
        found.append(threading.current_thread().name)
        return under(*args, **options)

    monkeypatch.setattr(occupancy, "try_alone", try_alone)
    monkeypatch.setattr(starts, "_under_lock", under_lock)
    return found


def by_the_worker(judging: list[str], judgements: int) -> bool:
    """Whether there were exactly so many judgements, each tried and made on the worker's thread."""
    return len(judging) == 2 * judgements and all(name.startswith("work-start") for name in judging)


def have(scene: Moves, kind: str, figures: dict[str, Any]) -> None:
    """The devices of the scene report `figures`. For a start of kind `work` the other one stays offline, as `start`
    left it: beside an equally free one the scheduler's turn decides whether the task moves there."""
    for device in (scene.short,) if kind == "work" else (scene.short, scene.room):
        scene.desk.online(device, figures)


@pytest.mark.parametrize("kind", KINDS)
def test_no_request_judges_a_new_or_a_due_ticket_although_every_lock_is_free(
    scene: Moves, kind: str, judging: list[str]
) -> None:
    found = start(scene, kind)
    assert found.post().json() == left(kind)
    later.wait()
    assert by_the_worker(judging, 1), judging
    assert found.post().json()["state"] == GRANTED[kind]  # told from its row
    assert by_the_worker(judging, 1), judging
    if kind != "work":
        return
    scene.desk.execute(
        "UPDATE hub.work_start SET target = NULL, granted_at = NULL, reason = 'busy', retry_at = %s", scene.now()
    )
    scene.desk.hub.clock.advance(1)
    scene.desk.online(scene.short, ROOMY)
    answer = found.post().json()
    assert (answer["state"], answer[later.POLL_AFTER]) == ("waiting", 1000)
    later.wait()
    assert by_the_worker(judging, 2), judging
    assert found.post().json() == {"state": "grant"}


def test_a_refusal_is_judged_after_its_answer_although_every_lock_is_free(scene: Moves, judging: list[str]) -> None:
    found = start(scene, "work")
    found.post()
    later.wait()
    assert found.post("refuse").json() == LEFT | USUAL
    assert found.row("target, granted_at") == (None, None)  # given back in the request itself
    later.wait()
    assert by_the_worker(judging, 2), judging
    assert waits(found.post().json()) == ("waiting", starts.REFUSED)


@pytest.mark.parametrize(
    ("kind", "short", "room", "cpus", "state"),
    [
        ("work", M6_WITH_POOL, MINI_FULL, 8, "grant_yield"),
        ("work", MINI_FULL, ROOMY, 1, "moving"),
        ("work", NEVER, NEVER, 1, starts.IMPOSSIBLE),
        ("run", NEVER, NEVER, 1, starts.IMPOSSIBLE),
        ("placed", NEVER, NEVER, 1, starts.IMPOSSIBLE),
    ],
)
def test_the_next_poll_tells_every_other_end_of_a_judgement(  # noqa: PLR0917 - one case a row
    scene: Moves,
    judging: list[str],
    kind: str,
    short: dict[str, Any],
    room: dict[str, Any],
    cpus: int,
    state: str,
) -> None:
    found = start(scene, kind)
    scene.desk.online(scene.short, short, load=(5, 10))
    scene.desk.online(scene.room, room, load=(55, 30) if state == "moving" else (5, 10))
    assert later.POLL_AFTER in found.post(cpus=cpus).json()
    later.wait()
    assert found.post(cpus=cpus).json()["state"] == state
    assert by_the_worker(judging, 1), judging
    if state == starts.IMPOSSIBLE:
        assert found.row("closed_at IS NOT NULL") == (True,)


@pytest.mark.parametrize("state", ["placed", "accepted"])
def test_a_start_that_ends_impossible_keeps_the_end_of_the_placement_it_had(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """The hub no longer places the start (`work_vm_anywhere` went off) and no device can ever hold it: its judgement
    withdraws the placement that has not started and answers `impossible`. Red before: the worker took both back, so
    every later poll waited for that placement, and its target could still start the VM."""
    found = start(scene, "placed")
    scene.desk.online(scene.short, NEVER)
    found.post()
    later.wait()
    answer = found.post().json()
    assert (answer["state"], answer["device_id"]) == ("placed", scene.room.id)
    placement = answer["placement_id"]
    if state == "accepted":
        assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    own = found.row("memory_mib")[0]
    scene.desk.execute("UPDATE hub.work_start SET memory_mib = memory_mib + 1024")  # the size of another class
    monkeypatch.setattr("agent_hub.workplace.store.anywhere", lambda *_: False)
    scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()) + 1)
    scene.desk.online(scene.short, NEVER)
    scene.desk.online(scene.room, NEVER)
    withdrawn = "SELECT state, reason FROM hub.work_placement"
    with held(scene):  # the worker cannot judge yet
        assert later.POLL_AFTER in found.post().json()
        assert scene.desk.rows(withdrawn) == [("cancelled", work.WITHDRAWN)]
        assert found.row("target, granted_at, memory_mib, closed_at") == (None, None, own, None)
    later.wait()
    assert scene.desk.rows(withdrawn) == [("cancelled", work.WITHDRAWN)]
    assert found.row("target, granted_at, memory_mib, closed_at") == (None, None, own, None)
    assert report(scene, scene.room, placement, "started").json() == {"state": "cancelled"}
    assert found.post().json()["state"] == starts.IMPOSSIBLE
    assert found.row("closed_at IS NOT NULL") == (True,)


@pytest.mark.parametrize("state", ["placed", "accepted"])
def test_a_run_that_ends_impossible_keeps_the_end_of_the_expired_attempt_of_another_ticket(
    scene: Moves, state: str
) -> None:
    """Two tickets of one operation: the attempt of the one expired, and no device can ever hold the run by the
    judgement of the other. Red before: the worker took the end of that attempt back with its final judgement, so its
    late target could still get `go`."""
    carrier, other = rivals(scene)
    carrier.post()
    later.wait()
    answer = carrier.post().json()
    assert answer["state"] == "placed"
    attempt = answer["placement_id"]
    target = scene.fleet.client(scene.short if answer["device_id"] == scene.short.id else scene.room)
    if state == "accepted":
        accepted = target.post(REPORT, json={"placement_id": attempt, "event": "accepted"})
        assert accepted.json() == {"state": "accepted", "go": False}
    with held(scene):  # the attempt expires between the request and its judgement
        assert other.post().json() == left("run")
        scene.desk.hub.clock.advance(int(runplace.ATTEMPT_LEASE.total_seconds()) + 1)
        scene.desk.online(scene.short, NEVER)
        scene.desk.online(scene.room, NEVER)
    later.wait()
    assert scene.desk.rows("SELECT state, reason FROM hub.run_placement") == [("lost", "device_lost")]
    started = target.post(REPORT, json={"placement_id": attempt, "event": "started", "token": "a" * 32})
    assert started.json() == {"state": "lost", "go": False}
    assert other.post().json()["state"] == starts.IMPOSSIBLE
    closed = "SELECT closed_at IS NOT NULL FROM hub.work_start WHERE ticket = %s"
    assert scene.desk.rows(closed, f"{2:016x}") == [(True,)]


@pytest.mark.parametrize("ends", ["attempts", "backstop"])
def test_a_run_its_request_ends_settles_the_expired_attempt_of_another_ticket(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    """The request ends a run that used up its attempts, or that waited past the backstop and the worker's grace,
    without a judgement. Red before: it left the expired attempt of the other ticket alive, so its late target could
    still get `go`."""
    ended, carrier = rivals(scene)
    ended.post()
    later.wait()
    scene.desk.execute("UPDATE hub.run_placement SET state = 'lost', reason = 'device_lost', ended_at = created_at")
    # not due yet, so the older ticket holds no turn of the other one (`starts.AHEAD`)
    waits_again = "UPDATE hub.work_start SET target = NULL, reason = %s, retry_at = %s"
    reason = starts.REFUSED if ends == "attempts" else starts.DISK
    scene.desk.execute(waits_again, reason, scene.now() + starts.RETRY)
    carrier.post()
    later.wait()
    answer = carrier.post().json()
    assert (answer["state"], answer["duplicate"]) == ("placed", False)
    attempt = answer["placement_id"]
    target = scene.fleet.client(scene.short if answer["device_id"] == scene.short.id else scene.room)
    assert target.post(REPORT, json={"placement_id": attempt, "event": "accepted"}).json()["state"] == "accepted"
    state = "SELECT state, reason FROM hub.run_placement WHERE id = %s"
    with held(scene):  # the worker cannot judge meanwhile
        if ends == "attempts":
            monkeypatch.setattr(runplace, "RUN_ATTEMPTS", 1)
            scene.desk.hub.clock.advance(int(runplace.ATTEMPT_LEASE.total_seconds()) + 1)
        else:
            scene.desk.hub.clock.advance(int(starts.BACKSTOP.total_seconds()))
            assert later.POLL_AFTER in ended.post().json()
            scene.desk.hub.clock.advance(int(later.GRACE.total_seconds()))
        assert ended.post().json()["state"] == starts.IMPOSSIBLE
        assert scene.desk.rows(state, attempt) == [("lost", "device_lost")]
    later.wait()
    started = target.post(REPORT, json={"placement_id": attempt, "event": "started", "token": "a" * 32})
    assert started.json() == {"state": "lost", "go": False}


def test_the_first_poll_of_a_run_settles_the_expired_attempt_of_another_ticket(scene: Moves) -> None:
    """Not only the judgement after it, which a restart of the hub could lose. Red before: the attempt lived on."""
    carrier, other = rivals(scene)
    carrier.post()
    later.wait()
    assert carrier.post().json()["state"] == "placed"
    scene.desk.hub.clock.advance(int(runplace.ATTEMPT_LEASE.total_seconds()) + 1)
    with held(scene):
        assert other.post().json() == left("run")
        assert scene.desk.rows("SELECT state, reason FROM hub.run_placement") == [("lost", "device_lost")]
    later.wait()


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("roomy", [True, False])
def test_a_wait_past_the_backstop_is_judged_first_after_a_gap_of_its_polls(
    scene: Moves, kind: str, roomy: bool
) -> None:
    """The runner or the hub was away longer than the backstop: a device that has room since takes the start, else its
    judgement ends it. Red before: the first poll ended it for the disk that was short before the gap."""
    found = start(scene, kind)
    have(scene, kind, MINI_FULL)
    found.post()
    later.wait()
    assert found.row("reason") == (starts.DISK,)
    scene.desk.hub.clock.advance(int((starts.BACKSTOP + later.GRACE).total_seconds()) + 1)
    have(scene, kind, ROOMY if roomy else MINI_FULL)
    assert later.POLL_AFTER in found.post().json()
    later.wait()
    answer = found.post().json()
    assert answer["state"] == (GRANTED[kind] if roomy else starts.IMPOSSIBLE)
    assert roomy or answer["reason"] == starts.WAIT


@pytest.mark.parametrize("kind", KINDS)
def test_a_grant_after_a_wait_is_told_250_ms_after_the_poll_that_asked_for_it(scene: Moves, kind: str) -> None:
    """The runner's queue may end soon. Red before: that poll sent the runner away for 2 s, and a start granted before
    its deadline timed out."""
    found = start(scene, kind)
    have(scene, kind, MINI_FULL)
    found.post()
    later.wait()
    assert later.POLL_AFTER not in found.post().json()  # judged and not due: the runner's usual interval
    scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()))
    have(scene, kind, ROOMY)
    assert found.post().json()[later.POLL_AFTER] == 250
    later.wait()
    assert found.post().json()["state"] == GRANTED[kind]


def test_a_gap_of_the_polls_while_the_worker_is_held_begins_its_grace_anew(scene: Moves) -> None:
    found = start(scene, "work")
    scene.desk.online(scene.short, MINI_FULL)
    scene.desk.online(scene.room, MINI_FULL)
    found.post()
    later.wait()
    grace = int(later.GRACE.total_seconds())
    states = []
    with held(scene):
        for gap in (int(starts.BACKSTOP.total_seconds()), grace - 1, grace + 1, grace - 1, 1):
            scene.desk.hub.clock.advance(gap)
            states.append(found.post().json()["state"])
    later.wait()
    assert states == ["waiting"] * 4 + [starts.IMPOSSIBLE]


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("figures", [NEVER, MINI_FULL])
def test_a_runner_that_polls_slower_than_an_answer_stands_hears_the_final_one(
    scene: Moves, kind: str, figures: dict[str, Any]
) -> None:
    """Every judgement is older than `starts.RETRY` at the next poll. Red before: each poll had the ticket judged anew,
    so neither a disk no device ever holds nor the backstop ended the start."""
    found = start(scene, kind)
    states = []
    for wait in (0, int(starts.BACKSTOP.total_seconds()), 4, 4, 4):
        scene.desk.hub.clock.advance(wait)
        scene.desk.online(scene.short, figures)
        scene.desk.online(scene.room, figures)
        states.append(found.post().json()["state"])
        later.wait()
    waiting = left(kind)["state"]
    ended = states.index(starts.IMPOSSIBLE)
    assert states[:ended] == [waiting] * ended
    assert states[ended + 1 :] == ["closed"] * (len(states) - ended - 1)
    assert found.row("closed_at IS NOT NULL") == (True,)


def test_a_final_answer_nobody_was_told_yet_is_no_close_in_the_history(scene: Moves) -> None:
    """The ticket stays open until a request tells the runner: `hub.row_history` keeps no close that never was."""
    found = start(scene, "work")
    scene.desk.online(scene.short, NEVER)
    scene.desk.online(scene.room, NEVER)
    found.post()
    later.wait()
    assert found.row("closed_at, reason, retry_at") == (None, starts.DISK, scene.now())
    closes = "SELECT count(*) FROM hub.row_history WHERE table_name = 'work_start' AND old_values ? 'closed_at'"
    assert scene.desk.rows(closes) == [(0,)]
    assert found.post().json()["state"] == starts.IMPOSSIBLE
    assert scene.desk.rows(closes) == [(1,)]


@pytest.mark.parametrize("kind", ["work", "placed"])
def test_a_poll_before_the_retry_time_names_why_the_start_waits(scene: Moves, kind: str) -> None:
    """The request that opened the ticket could not name it yet: its judgement came after the answer (ML-16)."""
    found = start(scene, kind)
    scene.desk.online(scene.short, MINI_FULL)
    scene.desk.online(scene.room, MINI_FULL)
    assert "held_back" not in found.post().json()
    later.wait()
    answer = found.post().json()
    assert later.POLL_AFTER not in answer
    assert waits(answer) == ("waiting", starts.DISK)
    # once the ticket is due again the answer comes from its next judgement; until that one it names the last
    scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()))
    due = found.post().json()
    assert due[later.POLL_AFTER] == later.FIRST_POLL_MS
    assert waits(due) == ("waiting", starts.DISK)
    later.wait()


@pytest.mark.parametrize("kind", ["work", "placed"])
def test_a_poll_during_its_own_judgement_keeps_why_the_start_waits(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """That poll meets the held ticket and is queued again, and the worker finds the ticket judged and not due. Red
    before: that pass deleted the reason the judgement had just kept, so the runner's queue ended without one."""
    found = start(scene, kind)
    have(scene, kind, MINI_FULL)
    judge = later.judge
    during: list[dict[str, Any] | None] = []

    def overlapped(*args: Any, **options: Any) -> later.Found | None:
        judged = judge(*args, **options)
        during.append(found.post().json() if not during else None)  # before the commit of the first judgement
        return judged

    monkeypatch.setattr(later, "judge", overlapped)
    found.post()
    later.wait()
    assert during == [LEFT, None]
    answer = found.post().json()
    assert later.POLL_AFTER not in answer
    assert waits(answer) == ("waiting", starts.DISK)


def release_over(scene: Moves, session: str) -> None:
    """The release `release_asked` asked for is off again, as after its device answered `busy`."""
    scene.desk.execute(
        "UPDATE hub.session SET release_requested_at = NULL, release_target = NULL, release_cut = NULL,"
        " release_need_mib = NULL WHERE id = %s",
        session,
    )


@pytest.mark.parametrize("session_held", [False, True])
def test_a_move_ends_the_reason_of_the_judgement_before_it(scene: Moves, session_held: bool) -> None:
    """The task's release was asked and its device answered `busy`, both before the retry time of a wait for the disk;
    also while another transaction holds the session, so the poll that tells the move writes nothing. Red before: the
    next poll named the disk again, although the runner had heard of the move since."""
    found = start(scene, "work")
    have(scene, "work", MINI_FULL)
    found.post()
    later.wait()
    assert waits(found.post().json()) == ("waiting", starts.DISK)
    scene.desk.hub.clock.advance(1)
    release_asked(scene, found.session)
    with scene.desk.hub.pool.connection() as writer, writer.transaction():
        if session_held:
            writer.execute("SELECT 1 FROM hub.session WHERE id = %s FOR UPDATE", (found.session,))
        assert found.post().json() == {"state": "moving"}
    release_over(scene, found.session)
    assert found.post().json() == {"state": "waiting"}


def test_a_move_told_by_a_request_older_than_the_judgement_ends_its_reason(scene: Moves) -> None:
    """The request began before the judgement and saw the release after it: its clock says nothing about the order."""
    found = start(scene, "work")
    have(scene, "work", MINI_FULL)
    found.post()
    later.wait()
    began = scene.now() - timedelta(seconds=1)
    with scene.desk.hub.pool.connection() as db:
        later.told(db, UUID(scene.short.id), found.request(), {"state": starts.MOVING}, began)
    assert found.post().json() == {"state": "waiting"}


def test_a_later_move_of_another_ticket_brings_no_reason_back(scene: Moves) -> None:
    """The other ticket hears of its move after the lease of the first one, whose next poll is due."""
    found = start(scene, "work")
    _, session = scene.task(state="working")
    other = Start(scene, "work", session, 2)
    scene.desk.offline(scene.room)
    have(scene, "work", MINI_FULL)
    for one in (found, other):
        one.post()
    later.wait()
    release_asked(scene, found.session)
    with scene.desk.hub.pool.connection() as writer, writer.transaction():
        writer.execute("SELECT 1 FROM hub.session WHERE id = %s FOR UPDATE", (found.session,))
        assert found.post().json() == {"state": "moving"}
    scene.desk.hub.clock.advance(int(starts.LEASE.total_seconds()) + 1)
    release_asked(scene, session)
    assert other.post().json() == {"state": "moving"}
    release_over(scene, found.session)
    due = found.post().json()
    assert later.POLL_AFTER in due
    assert later.HELD_BACK not in due
    later.wait()


def test_a_move_told_before_the_worker_kept_the_reason_ends_it_too(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The move is asked and told between the commit of the judgement and the word the worker keeps of it."""
    found = start(scene, "work")
    have(scene, "work", MINI_FULL)
    keep = later._keep
    told: list[dict[str, Any]] = []

    def late(*args: Any) -> None:
        release_asked(scene, found.session)
        with scene.desk.hub.pool.connection() as writer, writer.transaction():
            writer.execute("SELECT 1 FROM hub.session WHERE id = %s FOR UPDATE", (found.session,))
            told.append(found.post().json())
        keep(*args)

    monkeypatch.setattr(later, "_keep", late)
    found.post()
    later.wait()
    assert told == [{"state": "moving"}]
    release_over(scene, found.session)
    assert found.post().json() == {"state": "waiting"}


@pytest.mark.parametrize("kind", KINDS)
def test_a_due_poll_never_waits_for_the_judgement_that_has_written_its_ticket(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Red before: the poll took the held ticket for a new one, and its insert waited for the open transaction. Here an
    insert fails at once instead."""
    found = start(scene, kind)
    have(scene, kind, MINI_FULL)
    found.post()
    later.wait()
    scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()))
    with scene.desk.hub.pool.connection() as writer, writer.transaction():
        writer.execute("UPDATE hub.work_start SET expires_at = expires_at WHERE session_id = %s", (found.session,))
        with monkeypatch.context() as inserts:
            inserts.setattr(starts, "OPEN_SQL", "SELECT 1 / 0")
            assert found.post().json() == left(kind)
    later.wait()


def test_a_run_that_waits_names_the_reason_of_its_judgement(scene: Moves) -> None:
    found = start(scene, "run")
    scene.desk.online(scene.short, MINI_FULL)
    scene.desk.online(scene.room, MINI_FULL)
    assert found.post().json() == left("run")
    later.wait()
    reason = found.row("reason")[0]
    assert reason not in {None, starts.TURN}
    assert found.post().json() == {"state": "unplaced", "reason": reason}


@pytest.mark.parametrize("kind", KINDS)
def test_every_due_poll_during_a_rollout_names_it(scene: Moves, kind: str) -> None:
    """The runner's deadline counts from the last answer that names it (PR 3021), so no due poll of a start that waits
    may leave it out. Both devices are full: a rollout closes a device for new sessions, not for its own work starts."""
    found = start(scene, kind)
    scene.desk.online(scene.short, MINI_FULL)
    scene.desk.online(scene.room, MINI_FULL)
    rollout(scene, scene.short, scene.room)
    assert found.post().json()["rollout"] is True
    later.wait()
    scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()))
    assert found.post().json()["rollout"] is True
    later.wait()
