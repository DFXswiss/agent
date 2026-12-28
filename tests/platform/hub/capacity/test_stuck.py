"""ADR-953: a task whose work VM start is stuck (waited 600 s, before the runner's time-out of 900 s) moves to a device
with room; without room it keeps waiting, visibly; a task that moved lately stays. ADR-1284: on a full device it moves
from 60 s on.

The scene of `test_moves` (ADR-631): the device `S` (here full: the start of the task waits in its queue) and the
device `B` with room. `Rule.run` runs this rule alone - the round's clearing of overdue marks and `stuck.run` - so the
general rule of ADR-631, which runs after it in every round of the job `capacity.rebalance` (no gate since ADR-1284),
does not blur what this rule does; `full_round` runs the whole job. The device state and the end of a released session
run through the hub's real code; the device's answers are outbox items as the runner sends them.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.capacity import marks, rebalance, room, stuck
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.device.runner_version import KEPT_DISK_VERSION
from agent_hub.features import WORK_VM_ANYWHERE, WORK_VM_ONE_CORE_ALL
from agent_hub.scheduler.core import Candidate, Capacity, Placement
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow
from tests.platform import feature_switches
from tests.platform.hub.capacity.test_moves import ROOM, SHORT, WARNING, Moves
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.tasks.support import Desk

STUCK = stuck.STUCK_QUEUE_SECONDS + 1
"""A wait just over the stuck bound (600 s)."""

UNFILLED = {**SHORT, "memory_free_mib": 8000}
"""`SHORT` with more than a tenth of its RAM free: the device is not full, so only the bound of 600 s applies."""


class Rule(Moves):
    """The scene of `test_moves`; a round runs the queue rule alone (module docstring)."""

    def run(self) -> int:
        rebalance.expire_overdue(self.context)
        return stuck.run(self.context)

    def full_round(self) -> int:
        """A whole round of the job: the queue rule, then the general rule of ADR-631."""
        return rebalance.run(self.context)


@pytest.fixture
def moves(world: World, fleet: Fleet) -> Rule:
    """The scene of `test_moves`, a round of the queue rule alone (`Rule`)."""
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, SHORT)
    desk.online(desk.scene.other_device, ROOM)
    return Rule(desk, fleet)


def waits(moves: Moves, task: str) -> list[dict[str, Any]]:
    """The details of the task's audit rows `task.queue_wait`, oldest first."""
    return [
        dict(row[0])
        for row in moves.desk.rows(
            "SELECT detail FROM hub.audit WHERE task_id = %s AND action = %s ORDER BY seq", task, marks.QUEUE_WAIT
        )
    ]


def test_a_stuck_start_on_a_full_device_moves_its_task_to_a_device_with_room(moves: Moves) -> None:
    """Owner, 2026-12-11: the start of the task is stuck (waited 600 s) on `S` while `B` has room - the hub asks `S` to
    release the task's main session to `B`, lists the request to `S`, records it on the task, and the device's release
    moves the task: its next session runs on `B`."""
    task, session = moves.task()
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 1
    found = moves.mark(session)
    assert (found.open, found.target, found.cut) == (True, moves.room.id, False)
    [detail] = waits(moves, task)
    assert detail == {
        "device": moves.short.id,
        "waited_s": STUCK,
        "outcome": "moving",
        "need_mib": 8192,  # its work VM of 4096 MiB and the stuck start of 4096 MiB
        "to_device": moves.room.id,
    }
    listed = moves.state(moves.short)
    assert (listed["capacity_move"], listed["queue_move"]) == ({"api": 1}, {"api": 1})
    assert [entry.get("release") for entry in listed["sessions"]] == [
        {
            "reason": "device_short",
            "within_s": marks.RELEASE_TIMEOUT,
            "cut": False,
            "requested_at": format_time(moves.desk.hub.clock()),
        }
    ]
    assert moves.run() == 0  # the mark is open: nothing more is asked
    assert [status for _seq, status, _error in moves.answer(session, "releasing")] == ["ok"]
    moves.end(session)
    assert moves.desk.rows(
        "SELECT detail->>'to_device' FROM hub.audit WHERE task_id = %s AND action = 'task.moved'", task
    ) == [(moves.room.id,)]  # the task page shows the move (ADR-631 section 9)
    moves.prompt(task)  # its next follow-up starts on the device with room, continuing the move
    assert [(row[1], row[2], row[3]) for row in moves.mains(task)] == [
        ("stopped", moves.short.id, None),
        ("requested", moves.room.id, session),
    ]


def test_a_request_moves_within_its_real_lifetime_in_the_queue(moves: Moves) -> None:
    """Review 2 of f55d826a, D1: the runner reports the request every 15 s and takes it out of its queue at its own
    time-out of 900 s (`timeout`, then 961 s until the next request). The rule must move the task while the request is
    still reported - with a bound of 900 s it never would have."""
    task, session = moves.task()
    asked_at = None
    for waited in range(0, stuck.QUEUE_TIMEOUT_SECONDS, 15):  # the samples while the request waits, gone at 900 s
        moves.desk.online(moves.short, UNFILLED)
        moves.desk.online(moves.room, ROOM)
        moves.queue(moves.short, task, waited=waited)
        if moves.run() and asked_at is None:
            asked_at = waited
        moves.desk.hub.clock.advance(15)
    assert asked_at is not None
    assert stuck.STUCK_QUEUE_SECONDS < asked_at <= stuck.STUCK_QUEUE_SECONDS + 15
    assert stuck.QUEUE_TIMEOUT_SECONDS - asked_at >= 2 * (marks.RELEASE_TIMEOUT + marks.DELIVERY_WINDOW)
    assert moves.mark(session).target == moves.room.id
    assert stuck.STUCK_QUEUE_SECONDS == 600


def test_a_start_that_waited_less_than_the_queue_time_out_does_not_move(moves: Moves) -> None:
    task, session = moves.task()
    moves.desk.online(moves.short, UNFILLED)
    moves.queue(moves.short, task, waited=stuck.STUCK_QUEUE_SECONDS)
    assert moves.run() == 0
    assert (moves.mark(session).requested_at, waits(moves, task)) == (None, [])


def test_without_room_anywhere_the_task_keeps_waiting_and_says_why(moves: Moves) -> None:
    """No device has room: no release, the start keeps waiting, and the task names it - once per cooldown."""
    task, session = moves.task()
    moves.desk.online(moves.room, SHORT)
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 0
    assert moves.mark(session).requested_at is None
    assert waits(moves, task) == [
        {"device": moves.short.id, "waited_s": STUCK, "outcome": "no_room", "need_mib": 8192, "to_device": None}
    ]
    assert moves.run() == 0
    assert len(waits(moves, task)) == 1  # said once, not every round
    moves.desk.hub.clock.advance(marks.MOVE_COOLDOWN.total_seconds() + 1)
    moves.desk.online(moves.short, SHORT)
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 0
    assert [detail["outcome"] for detail in waits(moves, task)] == ["no_room", "no_room"]


def test_a_task_that_moved_lately_stays_and_says_so(moves: Moves) -> None:
    """The bound against a ping-pong: a task that moved within `MOVE_COOLDOWN` is not moved again by the rule, also
    while another device has room."""
    task, session = moves.task()
    moves.desk.execute("UPDATE hub.task SET moved_at = %s WHERE id = %s", moves.now() - timedelta(minutes=10), task)
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 0
    assert moves.mark(session).requested_at is None
    assert [detail["outcome"] for detail in waits(moves, task)] == ["moved_lately"]
    moves.desk.execute(
        "UPDATE hub.task SET moved_at = %s WHERE id = %s",
        moves.now() - marks.MOVE_COOLDOWN - timedelta(seconds=1),
        task,
    )
    assert moves.run() == 1
    assert moves.mark(session).target == moves.room.id


def test_a_task_that_cannot_move_now_is_named_held(moves: Moves) -> None:
    """An operation of the task in progress keeps it (`marks.busy`): no release, the outcome `held`; once it ended
    the next round moves the task."""
    task, session = moves.task(state="working")
    operation, _answer = moves.ops.decide(session, "test.run")
    moves.desk.transition(session, "idle")
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 0
    assert moves.mark(session).requested_at is None
    assert [detail["outcome"] for detail in waits(moves, task)] == ["held"]
    moves.ops.finish(operation)
    assert moves.run() == 1
    assert [detail["outcome"] for detail in waits(moves, task)] == ["held", "moving"]


@pytest.mark.parametrize("before", ["received", "executing"])
def test_a_mac_granted_between_the_reads_of_busy_and_bound_keeps_its_task(
    moves: Moves, monkeypatch: pytest.MonkeyPatch, before: str
) -> None:
    """The judgement of a work start asks for a move without the audit lock, so the result of a `mac.request` may
    commit between the read of the busy and the read of the bound task. The session with the dedicated Mac is not
    asked for its release, whether the first read counted the request as in progress (`executing`) or not yet."""
    task, session = moves.task(state="working")
    operation, _answer = moves.ops.decide(session, "mac.request")
    moves.desk.execute("UPDATE hub.operation SET state = %s WHERE id = %s", before, operation)
    moves.desk.transition(session, "idle")
    reads: list[str] = []

    def ends_after(name: str) -> None:
        read = getattr(marks, name)

        def wrapped(*args: Any) -> Any:
            found = read(*args)
            reads.append(name)
            if len(reads) == 1:  # another transaction commits the result right after the first read
                moves.desk.execute("UPDATE hub.operation SET state = 'succeeded' WHERE id = %s", operation)
            return found

        monkeypatch.setattr(marks, name, wrapped)

    ends_after("busy")
    ends_after("bound_to_device")
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 0
    assert reads[0] == "busy"
    assert moves.mark(session).requested_at is None
    assert [detail["outcome"] for detail in waits(moves, task)] == ["held"]


def flag(moves: Moves, task: str) -> bool:
    return bool(moves.desk.rows("SELECT move_after_turn IS NOT NULL FROM hub.task WHERE id = %s", task)[0][0])


def uncuttable(moves: Moves) -> tuple[str, str]:
    """A working turn that registered a non-read operation before its work VM start got stuck: the hub's pre-filter
    does not let it be cut (`marks.cut_prompt`), so the queue rule sets `move_after_turn` (Review 1 of d0017510, D1)."""
    task, session = moves.task(state="working")
    operation, _answer = moves.ops.decide(session, "github.comment")
    moves.ops.finish(operation)
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 0
    assert (moves.mark(session).requested_at, flag(moves, task)) == (None, True)
    assert [detail["outcome"] for detail in waits(moves, task)] == ["held"]
    return task, session


def test_a_turn_that_cannot_be_cut_moves_right_after_it(moves: Moves) -> None:
    """D1: the end of the turn asks for the release, also when the device is not short for ADR-631 any more; the flag
    goes, the request is recorded and listed to the device."""
    task, session = uncuttable(moves)
    assert moves.run() == 0  # while the turn runs: no new request, no second row
    assert len(waits(moves, task)) == 1
    moves.desk.online(moves.short, ROOM)  # the device is not short for ADR-631 now: the rule's flag moves anyway
    moves.idle(session)
    found = moves.mark(session)
    assert (found.open, found.target, found.cut) == (True, moves.room.id, False)
    assert flag(moves, task) is False
    outcomes = waits(moves, task)
    assert [detail["outcome"] for detail in outcomes] == ["held", "moving"]
    assert outcomes[1]["to_device"] == moves.room.id
    assert outcomes[1]["waited_s"] >= STUCK
    assert [entry.get("release", {}).get("reason") for entry in moves.state(moves.short)["sessions"]] == [
        "device_short"
    ]


def test_a_flag_set_again_within_the_cooldown_is_marked_again(moves: Moves) -> None:
    """The `held` row that marks the rule's flag is written whatever the once-per-cooldown bound: a flag set again
    after an earlier `held` row (here the first flag went without its after-turn path) is still the rule's."""
    task, session = uncuttable(moves)
    moves.desk.hub.clock.advance(1)
    moves.desk.execute("UPDATE hub.task SET move_after_turn = NULL WHERE id = %s", task)
    moves.desk.online(moves.short, SHORT)
    moves.desk.online(moves.room, ROOM)
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 0
    assert flag(moves, task) is True
    assert [detail["outcome"] for detail in waits(moves, task)] == ["held", "held"]
    moves.idle(session)
    assert moves.mark(session).target == moves.room.id


def test_a_flag_of_the_rule_without_room_after_the_turn_is_cleared(moves: Moves) -> None:
    task, session = uncuttable(moves)
    moves.desk.online(moves.room, SHORT)
    moves.idle(session)
    assert (moves.mark(session).requested_at, flag(moves, task)) == (None, False)


def test_a_flag_of_the_rule_never_lifts_the_cooldown_of_the_general_rule(moves: Rule) -> None:
    """D1: a flag of the queue rule left on a task (its turn ended without the after-turn path) does not let the
    general rule of ADR-631 skip the cooldown in a whole round of the job."""
    task, session = uncuttable(moves)
    moves.desk.execute("UPDATE hub.task SET moved_at = %s WHERE id = %s", moves.now() - timedelta(minutes=10), task)
    moves.desk.transition(session, "idle")  # directly: no after-turn path
    moves.make_short()  # another task's slow start: the device is short for the general rule
    assert moves.full_round() == 0
    assert moves.mark(session).requested_at is None
    moves.desk.execute(
        "UPDATE hub.task SET move_after_turn = %s WHERE id = %s", moves.now() + timedelta(seconds=1), task
    )  # a flag of the general rule (no `held` row at or after it) still lifts the cooldown, as ADR-631 says
    assert moves.full_round() == 1


def held_outcomes(moves: Moves, task: str) -> list[tuple[str, int]]:
    return [(detail["outcome"], detail["waited_s"]) for detail in waits(moves, task)]


def later_turn(moves: Moves, session: str) -> None:
    """Three hours later, with room and no waiting start, the session takes a new turn and ends it (through the
    outbox, so the after-turn path runs)."""
    moves.desk.hub.clock.advance(3 * 3600)
    moves.desk.execute("DELETE FROM hub.device_vm_queue")
    moves.desk.online(moves.short, SHORT)
    moves.desk.online(moves.room, ROOM)
    moves.desk.transition(session, "working")
    moves.idle(session)


def test_a_leftover_flag_of_the_rule_never_moves_at_a_later_turn_end(moves: Moves) -> None:
    """Review 1 pass 2 of c594e630, D4: the turn the rule flagged ended without the after-turn path; at the end of a
    later turn the flag is cleared, nothing moves and no made-up wait is recorded."""
    task, session = uncuttable(moves)
    moves.desk.transition(session, "idle")  # directly: no after-turn path
    later_turn(moves, session)
    assert (moves.mark(session).requested_at, flag(moves, task)) == (None, False)
    assert held_outcomes(moves, task) == [("held", STUCK)]


def mark_flag(moves: Moves, task: str, session: str) -> None:
    """What the rule's step writes for a turn it cannot cut, at the hub's time now: the flag and its `held` row of
    `session` at exactly that time (`stuck.consider`)."""
    now = moves.now()
    with moves.desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.task SET move_after_turn = %s WHERE id = %s", (now, task))
        row = connection.execute(
            "SELECT id, org_id, wg_id, owner_id, state, state_reason FROM hub.task WHERE id = %s", (task,)
        ).fetchone()
        assert row is not None
        stuck.record(
            connection,
            TaskRow(*row),
            now,
            device_id=moves.short.id,
            waited_s=STUCK,
            session_id=UUID(session),
            outcome=stuck.HELD,
            need_mib=None,
            target=None,
            force=True,
        )


def test_a_flag_set_at_the_very_start_of_its_turn_is_that_turns(moves: Moves) -> None:
    """The flag at exactly the hub time of the turn's `working` belongs to that turn: its end moves the task."""
    task, session = moves.task()
    moves.desk.hub.clock.advance(60)
    moves.desk.online(moves.short, SHORT)
    moves.desk.online(moves.room, ROOM)  # fresh load scores after the minute
    moves.desk.transition(session, "working")
    mark_flag(moves, task, session)  # the same hub time as the `working`
    moves.idle(session)
    assert moves.mark(session).target == moves.room.id


def test_a_marking_row_of_another_session_claims_no_flag(moves: Moves) -> None:
    """A `held` row of another session of the task at the flag's time does not make the flag the rule's: it is a flag
    of ADR-631, and as the device is not short (no slow start in its queue) the end of the turn moves nothing."""
    task, session = moves.task(state="working")
    mark_flag(moves, task, new_id())
    moves.idle(session)
    assert moves.mark(session).requested_at is None


def test_the_race_of_a_flag_committed_after_the_end_of_its_turn(moves: Moves) -> None:
    """D4: the end of the turn read the task before the rule committed its flag (the rule's step at the same moment);
    the flag is then one of an earlier turn at the next turn's end: cleared, no move."""
    task, session = moves.task(state="working")
    moves.idle(session)  # the end of the turn: no flag yet
    mark_flag(moves, task, session)
    moves.desk.hub.clock.advance(60)
    later_turn(moves, session)
    assert (moves.mark(session).requested_at, flag(moves, task)) == (None, False)
    assert held_outcomes(moves, task) == [("held", STUCK)]


def test_a_flag_of_adr_631_is_not_claimed_by_a_later_held_row(moves: Moves) -> None:
    """D4 secondary: a flag the general rule set before, then a `held` row of the queue rule at a later moment (a turn
    it cannot cut; `COALESCE` keeps the older flag, so the rule writes no marking row): the flag stays one of ADR-631,
    so the end of the turn moves the task by ADR-631 (the device is short) and the rule records no `moving` row."""
    task, session = moves.task(state="working")
    moves.desk.execute("UPDATE hub.task SET move_after_turn = %s WHERE id = %s", moves.now(), task)
    moves.desk.hub.clock.advance(5)
    operation, _answer = moves.ops.decide(session, "github.comment")
    moves.ops.finish(operation)
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 0
    assert held_outcomes(moves, task) == [("held", STUCK)]
    moves.idle(session)
    assert moves.mark(session).target == moves.room.id
    assert flag(moves, task) is False
    assert held_outcomes(moves, task) == [("held", STUCK)]


def test_the_moving_row_counts_only_the_flagged_turn(moves: Moves) -> None:
    """D4: the wait recorded at the end of the flagged turn is the marking row's wait plus the time to that end."""
    task, session = uncuttable(moves)
    moves.desk.hub.clock.advance(120)
    moves.desk.online(moves.short, SHORT)
    moves.desk.online(moves.room, ROOM)
    moves.idle(session)
    assert held_outcomes(moves, task) == [("held", STUCK), ("moving", STUCK + 120)]


def test_an_unanswered_request_is_not_asked_again_within_the_cooldown(moves: Moves) -> None:
    """D3: a runner that does not answer `queue_move` (released before the hub): the mark expires, and the rule asks
    for that task no more within `MOVE_COOLDOWN` (`held`), so no request, booking or history row piles up."""
    task, session = moves.task()
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 1
    moves.desk.hub.clock.advance(marks.RELEASE_TIMEOUT + marks.DELIVERY_WINDOW + 1)
    moves.desk.online(moves.short, SHORT)
    moves.desk.online(moves.room, ROOM)
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 0
    assert not moves.mark(session).open
    assert [detail["outcome"] for detail in waits(moves, task)] == ["moving", "held"]
    assert moves.run() == 0
    assert len(waits(moves, task)) == 2
    requested = moves.desk.rows(
        "SELECT count(*) FROM hub.session_release WHERE session_id = %s AND kind = 'requested'", session
    )
    assert requested == [(1,)]
    moves.desk.hub.clock.advance(marks.MOVE_COOLDOWN.total_seconds())
    moves.desk.online(moves.short, SHORT)
    moves.desk.online(moves.room, ROOM)
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 1  # after the cooldown it asks again


def busy_to_the_rules_cut(moves: Moves) -> tuple[str, str]:
    """The rule asks to cut the turn that waits for the stuck start, the device answers `busy`."""
    task, session = moves.task(state="working")
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 1
    assert moves.mark(session).cut is True
    assert [status for _seq, status, _error in moves.answer(session, "busy")] == ["ok"]
    assert flag(moves, task) is True
    return task, session


def test_a_busy_to_the_rules_cut_moves_the_task_right_after_the_turn(moves: Moves) -> None:
    """Review 1 of 557e54e7, D1: `settle` sets `move_after_turn`; the rule's `held` row at the answer's time marks it
    as the rule's, so the end of the turn asks for the release (the rule does not ask the same turn again,
    `refused_cut`)."""
    task, session = busy_to_the_rules_cut(moves)
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 0
    assert [detail["outcome"] for detail in waits(moves, task)] == ["moving", "held"]
    moves.idle(session)
    found = moves.mark(session)
    assert (found.open, found.target, found.cut) == (True, moves.room.id, False)
    assert flag(moves, task) is False
    assert [detail["outcome"] for detail in waits(moves, task)] == ["moving", "held", "moving"]


def test_a_flag_of_an_earlier_turn_never_keeps_a_later_turn_from_being_marked(moves: Moves) -> None:
    """D1, the later turn: the turn the device answered `busy` in ended without the after-turn path, so its flag stays;
    in a later turn the rule clears it before it judges, so the new turn's flag (set again by `_cut`) is the rule's and
    the end of that turn moves the task."""
    task, session = busy_to_the_rules_cut(moves)
    moves.desk.transition(session, "idle")  # directly: no after-turn path, the flag stays
    moves.desk.hub.clock.advance(60)
    moves.desk.online(moves.short, SHORT)
    moves.desk.online(moves.room, ROOM)
    moves.desk.transition(session, "working")
    operation, _answer = moves.ops.decide(session, "github.comment")  # this turn cannot be cut
    moves.ops.finish(operation)
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 0
    assert [detail["outcome"] for detail in waits(moves, task)] == ["moving", "held", "held"]
    asked = moves.mark(session).requested_at
    moves.idle(session)
    found = moves.mark(session)  # a new request: the target of the closed one stays on the row
    assert (found.open, found.target, found.cut) == (True, moves.room.id, False)
    assert asked is not None
    assert found.requested_at is not None
    assert found.requested_at > asked
    assert flag(moves, task) is False


def test_a_busy_to_a_cut_of_adr_631_is_no_flag_of_the_rule(moves: Rule) -> None:
    """A `busy` to a cut the general rule of ADR-631 asked (a slow start of 120 s) writes no `task.queue_wait` row:
    the flag stays one of ADR-631, whose end of the turn moves the task off the short device without a row of the
    rule. The capacity warning of `B` is on: it has room, but no early move goes there."""
    task, session = moves.task(state="working")
    moves.make_short(task=task)
    moves.desk.online(moves.room, {**ROOM, **WARNING})
    assert moves.full_round() == 1
    assert moves.mark(session).cut is True
    assert [status for _seq, status, _error in moves.answer(session, "busy")] == ["ok"]
    assert (flag(moves, task), waits(moves, task)) == (True, [])
    moves.idle(session)
    assert (moves.mark(session).open, moves.mark(session).cut) == (True, False)
    assert waits(moves, task) == []


def test_a_round_that_overlaps_another_hub_process_writes_no_held_row(
    moves: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of b77478a3, D3: two hub processes judge the same stuck start in overlapping rounds. The second round
    read the session without a mark; the first asks for the release and commits before the second takes the audit
    lock. The second then finds the mark open under the lock: it asks nothing and writes no `held` row (the task is
    moving, not held)."""
    task, session = moves.task()
    moves.queue(moves.short, task, waited=STUCK)
    plan = room.plan
    other: list[int] = []

    def overlapping(*args: Any, **kwargs: Any) -> room.Plan:
        # the second round has read the session (`stuck._main`) and computes the room without a lock: the other hub
        # process's round runs now and commits its request
        if not other:
            other.append(-1)
            other[0] = stuck.run(moves.context)
        return plan(*args, **kwargs)

    monkeypatch.setattr(room, "plan", overlapping)
    assert moves.run() == 0
    assert other == [1]
    found = moves.mark(session)
    assert (found.open, found.target) == (True, moves.room.id)
    assert [detail["outcome"] for detail in waits(moves, task)] == ["moving"]


def test_a_working_turn_that_waits_for_the_start_is_cut_and_moves(moves: Moves) -> None:
    """A turn that waits for its stuck start with no effect yet: the release is a cut (ADR-631 section 6)."""
    task, session = moves.task(state="working")
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 1
    found = moves.mark(session)
    assert (found.cut, found.target, found.prompt_event_id is not None) == (True, moves.room.id, True)


def test_only_the_tasks_own_device_and_a_live_main_session_count(moves: Moves) -> None:
    """A stuck start on another device than the task's main session, a closed task, an open mark, a hold and an
    unreadable entry move nothing."""
    task, session = moves.task()
    moves.queue(moves.room, task, waited=STUCK)  # the start waits on `B`, the session runs on `S`
    assert moves.run() == 0
    moves.queue(moves.short, new_id(), waited=STUCK)  # a task the hub does not know
    assert moves.run() == 0
    moves.desk.execute(
        "UPDATE hub.task SET state = 'closed', closed_at = %s, status = 'completed' WHERE id = %s", moves.now(), task
    )
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 0
    assert (moves.mark(session).requested_at, waits(moves, task)) == (None, [])


def test_stuck_starts_reads_only_waiting_work_starts() -> None:
    sampled = parse_time("2026-12-11T15:08:00.000Z")
    old = format_time(sampled - timedelta(seconds=STUCK))
    task, other = new_id(), new_id()
    entries = [
        {"kind": "work", "task_id": task, "since": format_time(sampled - timedelta(seconds=1792))},
        {"kind": "work", "task_id": task, "since": old},  # the same task: its longest wait counts
        {"kind": "work", "task_id": other, "since": old},
        {"kind": "work", "task_id": new_id(), "since": old, "hold": True},
        {"kind": "session", "task_id": new_id(), "since": old},
        {"kind": "work", "task_id": None, "since": old},
        {"kind": "work", "task_id": new_id(), "since": "2026-02-30T00:00:00.000Z"},
        {"kind": "work", "task_id": new_id(), "since": format_time(sampled - timedelta(seconds=600))},
        "not an entry",
    ]
    capacity: Any = None
    device = room.Device(new_id(), "org", None, capacity, (sampled, entries))
    assert [(item.task_id, item.waited_s) for item in stuck.stuck_starts(device)] == [(task, 1792), (other, STUCK)]
    assert stuck.stuck_starts(replace(device, queue=None)) == []
    assert stuck.stuck_starts(replace(device, queue=(sampled, {"entries": entries}))) == []


FULL_MINI = {
    "vm_memory_budget_mib": 28672,
    "vm_memory_used_mib": 27000,
    "pool_ready": 0,
    "memory_free_mib": 1024,
    "memory_measured_free_mib": 1024,
    "memory_queued_mib": 40960,
    "vms_queued": 10,
}
"""The Mac mini M6 of 2026-12-15: capacity warning on, 1 GiB of RAM free, 40 GiB of RAM waited for by its queue."""
EARLY = stuck.EARLY_QUEUE_SECONDS + 1
"""A wait just over the bound of an early move (60 s)."""


def test_a_start_on_a_full_device_moves_as_soon_as_another_device_has_free_ram(moves: Moves) -> None:
    """ADR-1284 addendum, the finding of 2026-12-15: the start waits on the full Mac mini (1 GiB of RAM free, 40
    GiB queued) while the other device has free RAM - the task moves after 60 s, not after 600 s."""
    task, session = moves.task()
    moves.desk.online(moves.short, FULL_MINI)
    moves.queue(moves.short, task, waited=EARLY)
    assert moves.run() == 1
    assert moves.mark(session).target == moves.room.id
    [detail] = waits(moves, task)
    assert (detail["outcome"], detail["waited_s"], detail["to_device"]) == ("moving", EARLY, moves.room.id)


def test_without_a_reported_queue_count_an_early_move_needs_the_runner_alarm(moves: Moves) -> None:
    """A start that waited only a moment behind a clone never moves."""
    task, session = moves.task()
    moves.desk.online(moves.short, {**FULL_MINI, "vms_queued": 0, "memory_queued_mib": 0})
    moves.queue(moves.short, task, waited=stuck.EARLY_QUEUE_SECONDS)
    assert moves.run() == 0
    assert (moves.mark(session).requested_at, waits(moves, task)) == (None, [])


def test_an_early_move_goes_only_to_a_device_with_free_ram(moves: Moves) -> None:
    """The other device is full as well (no free RAM): before 600 s nothing moves and nothing is
    recorded - no flapping between two full devices; from 600 s on the rule of ADR-953 judges as before."""
    task, session = moves.task()
    moves.desk.online(moves.short, FULL_MINI)
    moves.desk.online(moves.room, {**ROOM, "memory_free_mib": 0})
    moves.queue(moves.short, task, waited=EARLY)
    assert moves.run() == 0
    assert (moves.mark(session).requested_at, waits(moves, task)) == (None, [])


def test_an_early_start_of_a_task_that_moved_lately_writes_nothing_until_600_s(moves: Moves) -> None:
    """Against flapping (ADR-1284 decision 5): a task that moved within the cooldown does not move early, and nothing
    is recorded before 600 s; from 600 s on the rule of ADR-953 judges it as before (`moved_lately`)."""
    task, session = moves.task()
    moves.desk.execute("UPDATE hub.task SET moved_at = %s WHERE id = %s", moves.now() - timedelta(minutes=1), task)
    moves.desk.online(moves.short, FULL_MINI)
    moves.queue(moves.short, task, waited=EARLY)
    assert moves.run() == 0
    assert (moves.mark(session).requested_at, waits(moves, task)) == (None, [])
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 0
    assert moves.mark(session).requested_at is None
    assert [detail["outcome"] for detail in waits(moves, task)] == ["moved_lately"]


def test_an_early_start_whose_last_request_went_unanswered_writes_nothing_until_600_s(moves: Moves) -> None:
    """Against flapping: the rule's last request of the session went unanswered (a runner without `queue_move`); an
    early start asks nothing and records nothing, and from 600 s on the rule of ADR-953 records `held` as before."""
    task, session = moves.task()
    moves.desk.online(moves.short, FULL_MINI)
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 1
    moves.desk.hub.clock.advance(marks.RELEASE_TIMEOUT + marks.DELIVERY_WINDOW + 1)
    moves.desk.online(moves.short, FULL_MINI)
    moves.desk.online(moves.room, ROOM)
    moves.queue(moves.short, task, waited=EARLY)
    assert moves.run() == 0  # the round clears the unanswered mark, and the early start asks nothing
    assert not moves.mark(session).open
    assert [detail["outcome"] for detail in waits(moves, task)] == ["moving"]
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 0
    assert [detail["outcome"] for detail in waits(moves, task)] == ["moving", "held"]


def test_a_start_on_a_device_with_free_ram_keeps_the_bound_of_600_s(moves: Moves) -> None:
    """Only a full device moves early: on a device with RAM free (`UNFILLED`) a start of 120 s stays."""
    task, session = moves.task()
    moves.desk.online(moves.short, UNFILLED)
    moves.queue(moves.short, task, waited=120)
    assert moves.run() == 0
    assert moves.mark(session).requested_at is None


def test_the_candidates_of_an_early_move() -> None:
    """`early_candidates`: a device with free RAM that is strictly less strained than the full device stays, a full
    one goes - slots decide nothing -, whatever their order in the plan."""
    full_mini = Capacity.of(FULL_MINI)
    assert stuck.full(full_mini)
    assert not stuck.full(Capacity.of(ROOM))
    assert not stuck.full(None)
    roomy = Candidate(device_id="b", online=True, capacity=Capacity.of(ROOM))
    no_ram = Capacity.of({**ROOM, "memory_free_mib": 0})
    assert stuck.full(no_ram)
    assert not stuck.full(Capacity.of({**ROOM, "pool_ready": 0}))
    other_full = Candidate(device_id="c", online=True, capacity=no_ram)
    queued = Candidate(device_id="d", online=True, capacity=Capacity.of({**ROOM, "memory_queued_mib": 1024}))
    plan = room.Plan(
        "t",
        "a",
        8192,
        tuple(Placement(item.device_id, 0) for item in (other_full, queued, roomy)),
        (other_full, queued, roomy),
    )
    kept = stuck.early_candidates(plan, full_mini)
    assert [item.device_id for item in kept.judged] == ["d", "b"]
    assert [placement.device_id for placement in kept.candidates] == ["d", "b"]
    assert stuck.early_candidates(plan, Capacity.of(ROOM)).candidates == ()


def test_stuck_starts_of_a_full_device_are_early() -> None:
    sampled = parse_time("2026-12-15T12:00:00.000Z")
    task, late = new_id(), new_id()
    entries = [
        {"kind": "work", "task_id": task, "since": format_time(sampled - timedelta(seconds=EARLY))},
        {"kind": "work", "task_id": late, "since": format_time(sampled - timedelta(seconds=STUCK))},
        {"kind": "work", "task_id": new_id(), "since": format_time(sampled + timedelta(seconds=1))},
    ]
    device = room.Device(new_id(), "org", None, Capacity.of(FULL_MINI), (sampled, entries))
    assert [(item.task_id, item.waited_s, item.early) for item in stuck.stuck_starts(device)] == [
        (late, STUCK, False),
        (task, EARLY, True),
    ]
    roomy = replace(device, capacity=Capacity.of(ROOM))
    assert [(item.task_id, item.early) for item in stuck.stuck_starts(roomy)] == [(late, False)]


def test_the_job_runs_the_rule_first_in_its_round(moves: Rule) -> None:
    """In a whole round the rule runs first and the general rule of ADR-631 finds the mark open."""
    task, session = moves.task()
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.full_round() == 1
    assert moves.state(moves.short)["capacity_move"] == {"api": 1}
    assert [detail["outcome"] for detail in waits(moves, task)] == ["moving"]
    assert moves.mark(session).target == moves.room.id


def test_a_mark_of_the_general_rule_is_listed_like_the_rules(moves: Rule) -> None:
    """No gate (ADR-1284): a mark of ADR-631 is listed to the device like one of the rule."""
    _task, session = moves.task()
    effects = Effects()
    with moves.desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT id FROM hub.session WHERE id = %s FOR UPDATE", (session,))
        marks.request(
            connection,
            moves.room.id,
            moves.now(),
            effects,
            session_id=session,
            device_id=moves.short.id,
            task_id=_task,
            need_mib=4096,
        )
    assert moves.mark(session).open
    assert moves.state(moves.short)["sessions"][0]["release"]["reason"] == "device_short"


# --- `capacity.move` (ADR-1284 decision 6): the moves of ADR-631 and the early moves only between its devices ---


def older(moves: Moves, device: Actor) -> None:
    """The device's runner is older than `capacity.move`: it announces every other feature of the scene."""
    moves.desk.execute(
        "UPDATE hub.device SET features = array_remove(features, 'capacity.move') WHERE id = %s", device.id
    )


def test_a_move_of_adr_631_never_asks_a_source_without_capacity_move(moves: Rule) -> None:
    """The short device's runner does not announce `capacity.move`: a whole round asks it nothing (it would not
    answer the release request); once it announces it, the round moves the task."""
    _task, session = moves.task()
    moves.make_short()
    older(moves, moves.short)
    assert moves.full_round() == 0
    assert moves.mark(session).requested_at is None
    assert "capacity_move" not in moves.state(moves.short)
    moves.desk.execute(
        "UPDATE hub.device SET features = array_append(features, 'capacity.move') WHERE id = %s", moves.short.id
    )
    assert moves.full_round() == 1
    assert moves.mark(session).target == moves.room.id


def test_a_move_of_adr_631_skips_a_target_without_capacity_move(moves: Rule) -> None:
    """The only device with room does not announce `capacity.move`: no move; a further device with room that announces
    it takes the task, the older one is skipped."""
    _task, session = moves.task()
    moves.make_short()
    older(moves, moves.room)
    assert moves.full_round() == 0
    assert moves.mark(session).requested_at is None
    third = moves.device(ROOM)
    assert moves.full_round() == 1
    assert moves.mark(session).target == third.id


@pytest.mark.parametrize("outdated", ["source", "target"])
def test_an_early_move_needs_capacity_move_on_both_devices(moves: Moves, outdated: str) -> None:
    """An early move (a start waiting 60 s on a full device) neither asks a source without `capacity.move` nor goes to
    a target without it, also when that target is the only device with room; nothing is recorded before 600 s."""
    task, session = moves.task()
    moves.desk.online(moves.short, FULL_MINI)
    older(moves, moves.short if outdated == "source" else moves.room)
    moves.queue(moves.short, task, waited=EARLY)
    assert moves.run() == 0
    assert (moves.mark(session).requested_at, waits(moves, task)) == (None, [])


@pytest.mark.parametrize("outdated", ["source", "target"])
def test_a_prompt_on_a_short_device_moves_only_between_devices_of_capacity_move(moves: Moves, outdated: str) -> None:
    """The prompt path (`rebalance.prepare`, an early release of ADR-631) asks no source without `capacity.move` and
    goes to no target without it: the prompt reaches the waiting session as before."""
    task, session = moves.task()
    moves.make_short()
    older(moves, moves.short if outdated == "source" else moves.room)
    follow = moves.prompt(task)
    assert moves.mark(session).requested_at is None
    assert follow in moves.pending(moves.short)


def test_a_prompt_on_a_short_device_asks_for_the_release_between_devices_of_capacity_move(moves: Moves) -> None:
    """The counterpart of the test above: both devices announce `capacity.move`, the prompt asks for the release."""
    task, session = moves.task()
    moves.make_short()
    moves.prompt(task)
    assert moves.mark(session).target == moves.room.id


@pytest.mark.parametrize("outdated", ["source", "target", None])
def test_the_end_of_a_turn_moves_a_flag_of_adr_631_only_between_devices_of_capacity_move(
    moves: Moves, outdated: str | None
) -> None:
    """A flag `move_after_turn` of ADR-631 (no `held` row of the queue rule at it): the end of the turn on the short
    device asks no source without `capacity.move` and goes to no target without it; with both it asks."""
    task, session = moves.task(state="working")
    moves.make_short()
    moves.desk.execute("UPDATE hub.task SET move_after_turn = %s WHERE id = %s", moves.now(), task)
    if outdated is not None:
        older(moves, moves.short if outdated == "source" else moves.room)
    moves.idle(session)
    found = moves.mark(session)
    assert (found.requested_at is not None, found.target) == (
        (False, None) if outdated is not None else (True, moves.room.id)
    )


def test_a_queue_move_after_600_s_still_moves_between_older_devices(moves: Moves) -> None:
    """The queue moves of ADR-953 after 600 s do not need `capacity.move` (a runner answers `queue_move`): a stuck
    start on a source without it moves to a target without it."""
    task, session = moves.task()
    older(moves, moves.short)
    older(moves, moves.room)
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 1
    assert moves.mark(session).target == moves.room.id
    assert [detail["outcome"] for detail in waits(moves, task)] == ["moving"]


# --- the end of the turn of an early move's flag (Review 1 of ef9844a2) ---


def early_uncuttable(moves: Moves) -> tuple[str, str]:
    """`uncuttable` for an early move: the start waits 61 s on the full device and the turn cannot be cut, so the
    queue rule sets `move_after_turn` with its `held` row of 61 s."""
    task, session = moves.task(state="working")
    operation, _answer = moves.ops.decide(session, "github.comment")
    moves.ops.finish(operation)
    moves.desk.online(moves.short, FULL_MINI)
    moves.queue(moves.short, task, waited=EARLY)
    assert moves.run() == 0
    assert (moves.mark(session).requested_at, flag(moves, task)) == (None, True)
    assert [(detail["outcome"], detail["waited_s"]) for detail in waits(moves, task)] == [("held", EARLY)]
    return task, session


def test_the_end_of_an_early_moves_turn_moves_to_a_clearly_less_strained_device(moves: Moves) -> None:
    task, session = early_uncuttable(moves)
    moves.idle(session)
    assert moves.mark(session).target == moves.room.id
    assert [detail["outcome"] for detail in waits(moves, task)] == ["held", "moving"]
    assert flag(moves, task) is False


@pytest.mark.parametrize("change", ["source_free", "target_outdated"])
def test_the_end_of_an_early_moves_turn_keeps_its_candidates(moves: Moves, change: str) -> None:
    """At the end of the turn the early move's candidates hold (`early_candidates`, `room.for_moves`): no move when the
    full device has a free slot again (no device is strictly less strained: the start gets its slot there), and none to
    a device without `capacity.move`, also when it is the only device with room; the flag goes, as every flag of the
    queue rule without a target."""
    task, session = early_uncuttable(moves)
    if change == "source_free":
        moves.desk.online(moves.short, ROOM)
    else:
        older(moves, moves.room)
    moves.idle(session)
    assert moves.mark(session).requested_at is None
    assert [detail["outcome"] for detail in waits(moves, task)] == ["held"]
    assert flag(moves, task) is False


def test_the_end_of_an_early_moves_turn_after_600_s_moves_as_the_queue_rule(moves: Moves) -> None:
    """A turn that ends when the start has waited longer than 600 s (61 s plus the turn) is the queue rule's of ADR-953:
    its target needs no `capacity.move` and no free slot, only room."""
    task, session = early_uncuttable(moves)
    older(moves, moves.room)
    moves.desk.hub.clock.advance(stuck.STUCK_QUEUE_SECONDS)
    moves.desk.online(moves.short, FULL_MINI)
    moves.desk.online(moves.room, ROOM)
    moves.idle(session)
    assert moves.mark(session).target == moves.room.id
    outcomes = waits(moves, task)
    assert [detail["outcome"] for detail in outcomes] == ["held", "moving"]
    assert outcomes[1]["waited_s"] == EARLY + stuck.STUCK_QUEUE_SECONDS


def test_the_wait_of_a_flag_without_its_held_row(moves: Moves) -> None:
    """A flag cleared between the reads of the end of a turn (no lock yet): no wait, no early move."""
    task, session = moves.task()
    with moves.desk.hub.pool.connection() as connection:
        assert stuck.flag_waited(connection, task, session, moves.now()) is None
        assert stuck.early_flag(connection, task, session, moves.now()) is False


def test_first_report_of_work_waiting_with_free_agent_slots_moves_the_turn(moves: Moves) -> None:
    """dfx02: a work start waits for RAM despite three free agent slots and ample measured RAM."""
    task, session = moves.task(state="working")
    moves.desk.online(moves.short, {**ROOM, "memory_queued_mib": 2048})
    moves.queue(moves.short, task, waited=0)
    assert moves.run() == 1
    mark = moves.mark(session)
    assert (mark.cut, mark.target) == (True, moves.room.id)


def placed_device(moves: Moves, task: str, session: str, version: int = KEPT_DISK_VERSION) -> int:
    """`S` announces `work.placed` (ML-18), its runner is of `version`, and the session holds an open work ticket on it
    that waits for its retry time a minute from now; its `seq`."""
    moves.desk.execute(
        "UPDATE hub.device SET features = array_append(array_remove(features, 'work.placed'), 'work.placed'),"
        " runner_version = %s WHERE id = %s",
        version,
        moves.short.id,
    )
    now = moves.now()
    moves.desk.execute(
        "INSERT INTO hub.work_start (session_id, caller, ticket, kind, cpus, memory_mib, disk_mib, created_at,"
        " expires_at, retry_at) VALUES (%s, %s, %s, 'work', 2, 4096, 30720, %s, %s, %s)",
        session,
        moves.short.id,
        f"{3:016x}",
        now - timedelta(seconds=STUCK),
        now + timedelta(seconds=30),
        now + timedelta(seconds=60),
    )
    [(seq,)] = moves.desk.rows("SELECT seq FROM hub.work_start WHERE session_id = %s", session)
    assert task
    return int(seq)


def test_a_stuck_start_of_a_device_whose_work_vms_go_anywhere_is_placed_anew(moves: Moves) -> None:
    """ML-18 (`stuck.place_anew`): with the switch `work_vm_anywhere` on and `S` announcing `work.placed`, a stuck
    start moves no session - the task's open work tickets on `S` are due at once, so the next poll judges every eligible
    device -, and the rule records nothing: no release asked, no `task.queue_wait`."""
    task, session = moves.task()
    seq = placed_device(moves, task, session)
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 0
    assert moves.desk.rows("SELECT retry_at FROM hub.work_start WHERE seq = %s", seq) == [(moves.now(),)]
    found = moves.mark(session)
    assert (found.open, found.target) == (False, None)
    assert waits(moves, task) == []


def test_a_stuck_start_on_a_runner_too_old_for_placed_work_vms_moves_as_before(moves: Moves) -> None:
    """The switch is on, but `S` runs a runner that may delete a kept disk: its starts stay on it, so the rule of
    ADR-631 asks the main session to move to `B`."""
    task, session = moves.task()
    placed_device(moves, task, session, KEPT_DISK_VERSION - 1)
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 1
    found = moves.mark(session)
    assert (found.open, found.target) == (True, moves.room.id)


def test_with_the_switch_off_a_stuck_start_of_such_a_device_moves_as_before(moves: Moves) -> None:
    """The same device and ticket with `work_vm_anywhere` off: the rule of ADR-631 as before - the task's main session
    is asked to move to `B`, the wait is recorded, and the ticket's retry time is left as it was."""
    task, session = moves.task()
    seq = placed_device(moves, task, session)
    moves.queue(moves.short, task, waited=STUCK)
    state = moves.desk.hub.app.state
    original = state.hub
    off = feature_switches.without(WORK_VM_ONE_CORE_ALL, WORK_VM_ANYWHERE)
    state.hub = replace(original, config=replace(original.config, features=off))
    try:
        assert moves.run() == 1
    finally:
        state.hub = original
    found = moves.mark(session)
    assert (found.open, found.target) == (True, moves.room.id)
    assert [detail["outcome"] for detail in waits(moves, task)] == ["moving"]
    assert moves.desk.rows("SELECT retry_at FROM hub.work_start WHERE seq = %s", seq) == [
        (moves.now() + timedelta(seconds=60),)
    ]
