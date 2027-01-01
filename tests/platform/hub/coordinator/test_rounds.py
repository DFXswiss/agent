"""U-HUB-coordinator rounds that do not end (ADR-4718; `agent_hub.coordinator.machine`, "Rounds that do not end"): the
rounds of a pull request the hub leads through `store.step` against a real PostgreSQL, then the rules the stored rows
cannot tell apart on the machine alone."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import pytest

from agent_hub.coordinator import machine, nextstep
from agent_hub.coordinator.machine import DEFECTS, Order, Review, State
from agent_hub.pulls import shown
from tests.platform.hub.coordinator.test_coordinator import (
    HEAD,
    NUMBER,
    _ended,
    _jobs,
    _now,
    _on,
    _post,
    _pull,
    _review,
    _session,
    _set,
    _state,
    _sweep,
    _turn,
)
from tests.platform.hub.coordinator.test_leads_machine import MINUTE, led, order_of
from tests.platform.hub.coordinator.test_machine import HEAD as ALONE
from tests.platform.hub.coordinator.test_machine import NOW, OTHER, REPO, clean, delivered, facts, make_id, step
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.tasks.support import audit_rows

pytestmark = pytest.mark.usefixtures("leads")


def _after(ops: Ops, minutes: float) -> datetime:
    """The hub's clock `minutes` later and one pass at that time."""
    ops.hub.clock.advance(minutes * 60)
    now = _now(ops)
    _sweep(ops, now)
    return now


def _head(number: int) -> str:
    return HEAD if number == 0 else f"{number:040x}"


def _repeated(ops: Ops) -> list[tuple[str, str, int]]:
    """The audited repetitions, oldest first: step, reason and count."""
    details = [row[3] for row in audit_rows(ops.desk, "task.mode_driver")]
    return [(found["step"], found["reason"], found["count"]) for found in details if "count" in found]


def _round(ops: Ops, task: str, session: str, repo: str, number: int) -> None:
    """The session takes the job `review_1` of the head `number`, its review finds defects, and the session pushes the
    next head within the same turn, as the job tells it to."""
    [job] = _jobs(ops)
    assert job["text"].startswith("Platform job review_1 ")
    assert _post(ops, job["id"], session).status_code == 200
    _ended(ops, session, "working", _now(ops) + timedelta(seconds=1))
    at = _now(ops) + timedelta(seconds=30)
    _review(ops, repo, 1, "defects", comment=None, at=at, head=_head(number), record=(task, session))
    _after(ops, 1)
    assert order_of(_state(ops, task)).kind == "review_1"  # the turn runs: no fix job, so none counts the round
    _set(ops, repo, head_sha=_head(number + 1))
    _after(ops, 1)
    _ended(ops, session, "idle", _now(ops))


def _first(ops: Ops) -> tuple[str, str, str]:
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    _sweep(ops, _now(ops))
    return task, session, repo


def _shown(ops: Ops, repo: str) -> dict[str, Any]:
    """What the list of the open pull requests answers of this one (`nextstep`)."""
    [(ident,)] = ops.desk.rows("SELECT id FROM hub.core_pull WHERE repo_id = %s AND number = %s", repo, NUMBER)
    now = _now(ops)
    with ops.hub.pool.connection() as connection:
        found = nextstep.read(connection, shown.facts(connection, [ident], records=True, now=now), now)
    return found[ident].work


def test_a_head_pushed_within_its_review_job_counts_a_round(ops: Ops) -> None:
    """Red on the old state: no job but `review_1` came, so nothing counted the round. It counts in the total alone: the
    rounds that end in the job `ask` stay those of the machine's own jobs."""
    task, session, repo = _first(ops)
    _round(ops, task, session, repo, 0)
    state = _state(ops, task)
    assert (state.head, state.rounds, state.total, state.defective) == (_head(1), 0, 1, False)
    _after(ops, 1)
    assert order_of(_state(ops, task)).kind == "review_1"  # few rounds: the next cycle comes at once
    assert "repeats" not in _shown(ops, repo)
    assert _repeated(ops) == []


def test_a_pull_request_that_does_not_converge_is_named_and_waits_longer_each_time(ops: Ops) -> None:
    """Red on the old state: every new head got its next paid review at once, and nothing said so."""
    task, session, repo = _first(ops)
    for number in range(machine.ROUNDS):
        _round(ops, task, session, repo, number)
        assert _state(ops, task).total == number + 1
        if number + 1 < machine.ROUNDS:
            _after(ops, 1)
    _after(ops, 1)
    state = _state(ops, task)
    assert (state.step, state.order, state.wait_reason) == ("observe", None, "rounds_pause")
    assert (state.repeats, state.repeated) == ("many_rounds", 10)
    assert state.since is not None
    assert state.wait_until == state.since + timedelta(minutes=15)
    work = _shown(ops, repo)
    assert (work["step"], work["repeats"]) == ("rounds_pause", {"reason": "many_rounds", "count": 10})
    _after(ops, 13)
    assert _state(ops, task).order is None
    _after(ops, 2)
    assert order_of(_state(ops, task)).kind == "review_1"  # it never stops for good, and it asks no person
    _round(ops, task, session, repo, machine.ROUNDS)
    _after(ops, 28)
    waiting = _state(ops, task)
    assert (waiting.order, waiting.wait_reason, waiting.total) == (None, "rounds_pause", 11)
    _after(ops, 3)
    assert order_of(_state(ops, task)).kind == "review_1"
    assert _repeated(ops) == [("observe", "many_rounds", 10), ("observe", "many_rounds", 11)]  # once per round


def test_the_total_survives_the_job_ask(ops: Ops) -> None:
    """Red on the old state: a new head after `asked` started from zero, and nothing kept the rounds before."""
    task, session, repo = _first(ops)
    [job] = _jobs(ops)
    _post(ops, job["id"], session)
    _turn(ops, session)
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = jsonb_set(driver_state, '{rounds}', '10')"
        " WHERE task_id = %s AND mode = 'coordinator'",
        task,
    )  # a state stored before the total has only its rounds
    at = _now(ops) + timedelta(seconds=30)
    _review(ops, repo, 1, "defects", comment=None, at=at, record=(task, session))
    _after(ops, 1)
    asked = _state(ops, task)
    assert (asked.step, order_of(asked).reason) == ("asked", "rounds")
    _post(ops, str(order_of(asked).id), session)
    _turn(ops, session)
    _set(ops, repo, head_sha=_head(1))
    _after(ops, 1)
    state = _state(ops, task)
    assert (state.step, state.rounds, state.total, state.wait_reason) == ("observe", 0, 11, "rounds_pause")


def test_a_job_that_comes_again_without_a_result_is_named_from_the_third_time_on(ops: Ops) -> None:
    """Red on the old state: the conflict job came again every two hours, and nothing told it from a first one."""
    task, session = _on(ops)
    repo = _pull(ops, task)
    ops.desk.execute("UPDATE hub.core_pull SET mergeable = 'conflict' WHERE repo_id = %s", repo)
    _session(ops, session, "idle")
    _sweep(ops, _now(ops))
    for times, minutes in enumerate((16, 31, 61, 121), start=1):
        [job] = _jobs(ops)
        assert _post(ops, job["id"], session).status_code == 200
        _turn(ops, session)
        _after(ops, minutes)
        state = _state(ops, task)
        assert (order_of(state).kind, order_of(state).rested) == ("conflict", times)
        assert state.repeats == ("job_again" if times >= machine.AGAIN_SHOWN else None)
    assert _shown(ops, repo)["repeats"] == {"reason": "job_again", "count": 4}
    assert _repeated(ops) == [("conflict", "job_again", 3), ("conflict", "job_again", 4)]


# ------------------------------------------------------------------------------------------------- the machine alone

FOUND = Review(DEFECTS, None, NOW)


def test_only_a_hub_that_leads_counts_the_head_and_a_round_counts_once() -> None:
    running = {"review1": FOUND, "turn_ended": False}
    open_turn = step(led(**running), delivered(step(led(), State())), MINUTE)
    assert (open_turn.rounds, open_turn.defective) == (0, True)
    assert State.of(open_turn.json(NOW)) == open_turn
    pushed = step(led(head=OTHER), open_turn, 2 * MINUTE)
    assert (pushed.rounds, pushed.total) == (0, 1)
    # the machine's own job counted the round of the head already
    fixing = step(led(review1=FOUND), delivered(step(led(), State())), MINUTE)
    assert (order_of(fixing).kind, fixing.rounds, fixing.total, fixing.spent) == ("fix_review", 1, 1, 1)
    after = step(led(head=OTHER), delivered(fixing), 2 * MINUTE)
    assert (after.rounds, after.total) == (1, 1)
    # not led: as before
    before = step(facts(**running), delivered(step(facts(), State())), MINUTE)
    unled = step(facts(head=OTHER), before, 2 * MINUTE)
    assert (unled.rounds, unled.total, unled.repeats) == (0, 0, None)


def test_a_head_after_a_clean_or_unread_review_counts_no_round() -> None:
    first = delivered(step(led(), State()))
    assert step(led(head=OTHER), first, MINUTE).total == 0


@pytest.mark.parametrize(
    ("changes", "kind"),
    [
        ({"mergeable": "conflict"}, "conflict"),
        ({"ci": "failure"}, "fix_checks"),
        ({"ci": machine.ROWS_OPEN}, "fix_checks"),
    ],
)
def test_a_head_that_converged_after_many_rounds_gets_its_own_job(changes: dict[str, Any], kind: str) -> None:
    """Red before: the heads pushed within the review job raised the rounds too, so the converged head got `ask`."""
    state = step(led(turn_ended=False), State())
    for number in range(machine.ROUNDS + 2):
        found = step(led(head=state.head, review1=FOUND, turn_ended=False), state)
        state = step(led(head=_head(number + 1), turn_ended=False), found)
        assert (state.rounds, state.total) == (0, number + 1)
    converged = step(led(head=state.head, review1=clean(1), **changes), state)
    assert (order_of(converged).kind, converged.rounds, converged.repeats) == (kind, 1, "many_rounds")


def test_a_newer_clean_review_of_the_same_head_takes_the_defects_back() -> None:
    """Red before: `defective` stayed, so a head after a clean review counted a round. A defect fixed in the text of the
    pull request alone leaves the head as it is, and the run is given once more."""
    found = step(led(review1=FOUND, turn_ended=False), delivered(step(led(), State())), MINUTE)
    again = clean(1, NOW + 2 * MINUTE)
    cleared = step(led(review1=again, turn_ended=False), found, 2 * MINUTE)
    assert (found.defective, cleared.defective) == (True, False)
    assert step(led(head=OTHER), cleared, 3 * MINUTE).total == 0
    # what says nothing of the defects keeps them: no valid result, a Review 2 not read yet, defects of the other run
    unclear: list[dict[str, Any]] = [
        {},
        {"review1": Review(machine.INVALID, None, NOW)},
        {"review1": again, "review2_unread": True},
        {"review1": again, "review2": FOUND},
    ]
    for kept in unclear:
        assert step(led(turn_ended=False, **kept), found, 2 * MINUTE).defective


def test_another_and_a_reopened_pull_request_start_from_zero() -> None:
    many = State(step="observe", repo=REPO, number=7, head=ALONE, rounds=12, total=12, since=NOW, defective=True)
    other = step(led(number=8), many, MINUTE)
    assert (other.total, other.repeats, order_of(other).kind) == (0, None, "review_1")
    reopened = step(led(), step(led(open=False), many, MINUTE), 2 * MINUTE)
    assert (reopened.rounds, reopened.total, order_of(reopened).kind) == (0, 0, "review_1")


def test_a_job_no_session_got_gives_its_round_back() -> None:
    fixing = step(led(review1=FOUND), delivered(step(led(), State())), MINUTE)
    conflict = step(led(review1=FOUND, mergeable="conflict"), fixing, 2 * MINUTE)
    assert (order_of(conflict).kind, conflict.rounds, conflict.total) == ("conflict", 1, 1)


def test_the_waits_grow_up_to_two_hours_and_end_with_a_finished_head() -> None:
    def held(total: int) -> State:
        return State(step="observe", repo=REPO, number=7, head=ALONE, rounds=1, total=total, since=NOW)

    for total, minutes in ((10, 15), (11, 30), (12, 60), (13, 120), (40, 120)):
        paused = step(led(), held(total), minutes * MINUTE)
        assert (paused.order, paused.wait_reason) == (None, "rounds_pause")
        assert paused.wait_until == NOW + minutes * MINUTE
        assert order_of(step(led(), paused, (minutes + 1) * MINUTE)).kind == "review_1"
    assert order_of(step(led(), held(9))).kind == "review_1"
    assert order_of(step(facts(), held(12))).kind == "review_1"  # not led: no wait
    # an earlier wait of the same head names the end of the pause, which comes after it (red before: its own end)
    carried = led(carriable=frozenset({1}))
    for total, until in ((9, machine.CARRY_WAIT), (10, 15 * MINUTE)):
        awaiting = step(carried, held(total))
        assert (awaiting.wait_reason, awaiting.wait_until) == ("carry_pending", NOW + until)
    # a conflict, a finished head: neither waits, and what is finished converged
    assert order_of(step(led(mergeable="conflict"), held(12))).kind == "conflict"
    finished = led(review1=clean(1), review2=clean(2), ci="success")
    done = step(finished, replace(held(12), step="done", closed_head=True))
    assert (done.step, done.repeats) == ("done", None)


def test_the_pause_counts_once_from_the_time_the_head_came() -> None:
    """Red before: a withdrawn job set the step's start anew, so the same head waited the whole time once more."""
    many = State(step="observe", repo=REPO, number=7, head=OTHER, rounds=1, total=machine.ROUNDS, since=NOW)
    came = step(led(unfit=True), many)
    assert (came.head, came.arrived, came.wait_reason) == (ALONE, NOW, "rounds_pause")
    assert came.wait_until == NOW + 15 * MINUTE
    assert State.of(came.json(NOW)) == came
    given = step(led(unfit=True), came, 16 * MINUTE)
    assert (order_of(given).reason, given.arrived) == (machine.MIGRATIONS, NOW)
    # the migrations fit again before a session got the job
    back = step(led(unfit=False), given, 17 * MINUTE)
    assert (order_of(back).kind, back.since, back.arrived) == ("review_1", NOW + 17 * MINUTE, NOW)


def test_a_state_stored_before_the_arrival_counts_the_pause_from_its_step() -> None:
    old = State(step="observe", repo=REPO, number=7, head=ALONE, rounds=1, total=machine.ROUNDS, since=NOW)
    stored = old.json(NOW)
    assert "arrived" not in stored
    assert State.of(stored) == old
    paused = step(led(), State.of(stored), MINUTE)
    assert (paused.arrived, paused.wait_reason, paused.wait_until) == (None, "rounds_pause", NOW + 15 * MINUTE)


def test_heads_pushed_for_migrations_that_never_fit_are_counted_shown_and_slowed() -> None:
    """Red before: the job came at once for each new head, and neither the total nor `repeats` said so."""
    state = step(led(unfit=True), State())
    for number in range(1, machine.ROUNDS + 1):
        assert order_of(state).reason == machine.MIGRATIONS
        state = step(led(head=_head(number), unfit=True), delivered(state))
        assert (state.rounds, state.total) == (0, number)
    assert (state.order, state.wait_reason, state.repeats) == (None, "rounds_pause", "many_rounds")
    assert state.wait_until == NOW + 15 * MINUTE
    assert order_of(step(led(head=state.head, unfit=True), state, 16 * MINUTE)).reason == machine.MIGRATIONS
    # the pause never holds a conflict
    conflict = step(led(head=state.head, unfit=True, mergeable="conflict"), state, MINUTE)
    assert order_of(conflict).kind == "conflict"


def test_only_a_job_for_migrations_a_session_got_counts_and_only_before_review_1_it_waits() -> None:
    given = step(led(unfit=True), State())
    order = order_of(given)
    assert step(led(head=OTHER, unfit=True), given, MINUTE).total == 0
    again = replace(given, order=replace(order, rested=1))  # a session had it before
    finished = delivered(replace(given, order=replace(order, run=None)))  # the job of a finished head
    for state in (delivered(given), again, finished):
        assert step(led(head=OTHER), state, MINUTE).total == 1
        assert step(facts(head=OTHER), state, MINUTE).total == 0  # not led: as before
    many = replace(State(), step="observe", repo=REPO, number=7, head=ALONE, total=12, since=NOW, arrived=NOW)
    second = step(led(unfit=True, review1=clean(1)), many, MINUTE)
    assert (order_of(second).reason, order_of(second).run) == (machine.MIGRATIONS, 2)


def test_a_state_stored_before_the_total_has_its_rounds() -> None:
    state = State(step="observe", repo=REPO, number=7, head=ALONE, rounds=4, total=4, since=NOW)
    stored = state.json(NOW)
    assert not {"total", "spent", "defective", "repeats"} & stored.keys()
    assert State.of(stored) == state
    many = replace(state, rounds=0, total=11, spent=1, defective=True, repeats="many_rounds")
    assert State.of(many.json(NOW)) == many


def test_the_list_shows_only_what_it_knows() -> None:
    order = Order(id=make_id(), kind="conflict", head=ALONE, at=NOW, rested=5)
    state = State(step="conflict", repo=REPO, number=7, head=ALONE, rounds=2, total=2, since=NOW, order=order)
    again = replace(state, repeats="job_again").json(NOW)
    assert nextstep.Kept(again).repeats == ("job_again", 5)
    assert nextstep.Kept(again, hub=False).repeats is None
    assert nextstep.Kept({**again, "repeats": "a_later_word"}).repeats is None
    many = replace(state, repeats="many_rounds", total=10).json(NOW)
    assert nextstep.Kept(many).repeats == ("many_rounds", 10)
