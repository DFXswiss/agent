"""U-HUB-coordinator: one pull request of a task runs its heavy runs at a time, migrations are repaired before the next
review, and a head waits while its base is red too (ADR-3486, amendment of 2026-12-31;
`agent_hub.coordinator.heavyqueue`, `agent_hub.coordinator.basered`), through the pass of the job `coordinator.sweep`
against a real PostgreSQL. Red on the old state: every green head had a job for its rows, the migrations
came after both reviews, and a red base gave one job `fix_checks` per pull request."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.automerge import hubfacts
from agent_hub.coordinator import basered, failing, heavyqueue, machine, store, texts
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.supervision.rules import DELIVERY_BOUND
from tests.platform.hub.coordinator.test_coordinator import (
    HEAD,
    NUMBER,
    REPO,
    _another,
    _checks,
    _driver,
    _jobs,
    _now,
    _on,
    _post,
    _pull,
    _review,
    _rows_facts,
    _session,
    _state,
    _sweep,
    _turn,
)
from tests.platform.hub.coordinator.test_leads_machine import led
from tests.platform.hub.coordinator.test_machine import NOW, OTHER, clean, delivered, step
from tests.platform.hub.coordinator.test_parallel import _head, _states
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.tasks.support import audit_rows

MINUTE = timedelta(minutes=1)
FIRST, SECOND, THIRD = NUMBER, NUMBER + 1, NUMBER + 2
HEADS = {FIRST: HEAD, SECOND: "d" * 40, THIRD: "e" * 40}
TIP, NEW_TIP = "7" * 40, "8" * 40
ROWS: dict[str, Any] = {"ci": machine.ROWS_OPEN, "rows_open": True, "review1": clean(1)}

pytestmark = pytest.mark.usefixtures("leads")


def _green(ops: Ops, near: int = THIRD) -> tuple[str, str, str, datetime]:
    """A task with three pull requests whose light checks passed and whose heavy runs have no rows; only `near` has its
    Review 2. The first pass ran: `(task, session, repository, its time)`."""
    task, session = _on(ops)
    repo, now = _pull(ops, task), _now(ops)
    for number in (SECOND, THIRD):
        _another(ops, task, repo, number, HEADS[number])
    for number, head in HEADS.items():
        for run in (1, 2) if number == near else (1,):
            _review(ops, repo, run, "no_defect", comment=None, at=now, head=head, number=number, record=(task, session))
    _session(ops, session, "idle")
    _pass(ops, repo, now)
    return task, session, repo, now


def _pass(ops: Ops, repo: str, at: datetime, *, stale: tuple[int, ...] = ()) -> None:
    """A pass at `at` with fresh facts of every head but those of `stale`."""
    _rows_facts(ops, repo, at, stale=stale)
    _sweep(ops, at)


def _queue(ops: Ops, task: str) -> tuple[list[int], list[int]]:
    """The pull requests that have a job for the rows of their heavy runs, and those that wait for it by their place."""
    states = _states(ops, task)
    orders = {number: machine.State.of(state).order for number, state in states.items()}
    having = [number for number, order in orders.items() if order is not None and machine.rows_job(order)]
    waiting = {state["queue_place"]: number for number, state in states.items() if state.get("queue_place")}
    for number in waiting.values():
        assert (states[number]["step"], states[number]["wait_reason"]) == ("checks", "heavy_queue")
        assert (orders[number], states[number]["rounds"]) == (None, 0)
    assert sorted(waiting) == list(range(1, len(waiting) + 1))
    return sorted(having), [waiting[place] for place in sorted(waiting)]


def test_one_pull_request_of_a_task_runs_its_heavy_runs_at_a_time(ops: Ops) -> None:
    """The nearest one first, then the longest waiting; the time of a job counts from its turn."""
    task, session, repo, now = _green(ops)
    assert _queue(ops, task) == ([THIRD], [FIRST, SECOND])
    [job] = _jobs(ops)
    assert job["covers"] == [_states(ops, task)[THIRD]["order"]["id"]]
    reasons = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[3].get("reason") == "heavy_queue"]
    assert sorted(row["number"] for row in reasons) == [FIRST, SECOND]
    # a further pass changes nothing, and the job of a session holds the turn
    before = _states(ops, task)
    _pass(ops, repo, now + MINUTE)
    assert _states(ops, task) == before
    assert _post(ops, job["id"], session).status_code == 200
    _turn(ops, session)
    _pass(ops, repo, now + 5 * MINUTE)
    assert _queue(ops, task) == ([THIRD], [FIRST, SECOND])
    # its new head ends the turn: the next one gets it in the same pass
    new = "f" * 40
    _head(ops, THIRD, head_sha=new, changed_files_head=new, mergeable_head_sha=new)
    at = now + 9 * MINUTE
    _pass(ops, repo, at)
    assert _queue(ops, task) == ([FIRST], [SECOND])
    assert _states(ops, task)[FIRST]["order"]["at"] == format_time(at)
    # so does the end of the pull request
    ops.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE number = %s", FIRST)
    _pass(ops, repo, now + 10 * MINUTE)
    assert _queue(ops, task) == ([SECOND], [])


def test_a_withdrawn_job_frees_the_turn(ops: Ops) -> None:
    task, _session_id, repo, now = _green(ops)
    light = Jsonb({"light_alone": {"red": False, "checks": "pending"}})
    ops.desk.execute("UPDATE hub.core_pull_facts SET facts = facts || %s WHERE number = %s", light, THIRD)
    _pass(ops, repo, now + MINUTE)
    assert _queue(ops, task) == ([FIRST], [SECOND])
    state = _states(ops, task)[THIRD]
    assert (state["order"], state["wait_reason"]) == (None, "checks_pending")
    # nearer than the one that has the turn, but it is never taken away
    green = Jsonb({"light_alone": {"red": False, "checks": "success"}})
    ops.desk.execute("UPDATE hub.core_pull_facts SET facts = facts || %s WHERE number = %s", green, THIRD)
    _pass(ops, repo, now + 2 * MINUTE)
    assert _queue(ops, task) == ([FIRST], [THIRD, SECOND])


def test_a_job_nobody_works_on_goes_behind_the_others(ops: Ops) -> None:
    task, session, repo, now = _green(ops)
    [job] = _jobs(ops)
    _post(ops, job["id"], session)
    _turn(ops, session)
    _pass(ops, repo, now + machine.REVIEW_IDLE + 5 * MINUTE)
    states = _states(ops, task)
    orders = {number: state["order"] is not None for number, state in states.items()}
    assert orders == {FIRST: True, SECOND: False, THIRD: False}
    assert [states[number]["queue_place"] for number in (SECOND, THIRD)] == [1, 2]
    assert states[THIRD]["heavy_rested"] == 1


def test_a_job_stale_facts_hide_keeps_its_turn_only_for_a_while(ops: Ops) -> None:
    task, _session_id, repo, now = _green(ops)
    order = _states(ops, task)[THIRD]["order"]["id"]
    _pass(ops, repo, now + MINUTE, stale=(THIRD,))
    assert _queue(ops, task) == ([THIRD], [FIRST, SECOND])
    assert (_states(ops, task)[THIRD]["order"]["id"], _jobs(ops)) == (order, [])
    _pass(ops, repo, now + 2 * MINUTE + DELIVERY_BOUND, stale=(THIRD,))
    assert _queue(ops, task)[0] == [FIRST]
    [job] = _jobs(ops)
    assert job["covers"] == [_states(ops, task)[FIRST]["order"]["id"]]


@pytest.mark.parametrize("got", [False, True], ids=["waits", "delivered"])
def test_a_pull_request_whose_decision_fails_keeps_its_turn_for_a_while(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, got: bool
) -> None:
    """No decision of it reaches the queue (`failing`): without its kept state a second job would be given beside it."""
    task, session, repo, now = _green(ops)
    order = _states(ops, task)[THIRD]["order"]["id"]
    if got:
        [job] = _jobs(ops)
        assert _post(ops, job["id"], session).status_code == 200
        _turn(ops, session)
    real = store._facts_of

    def broken(connection: Any, task_id: Any, pull: Any, *args: Any, **values: Any) -> Any:
        if int(pull[2]) == THIRD:
            raise RuntimeError("an invented failure")
        return real(connection, task_id, pull, *args, **values)

    monkeypatch.setattr(store, "_facts_of", broken)
    _pass(ops, repo, now + MINUTE)
    assert _queue(ops, task) == ([THIRD], [FIRST, SECOND])
    assert _states(ops, task)[THIRD]["order"]["id"] == order
    # one that always fails stops the others only for a while
    _pass(ops, repo, now + machine.CHECKS_WAIT + 2 * MINUTE)
    assert _queue(ops, task) == ([FIRST, THIRD], [SECOND])


@pytest.mark.parametrize("got", [False, True], ids=["waits", "delivered"])
def test_a_pull_request_opened_again_during_the_pass_keeps_its_turn(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, got: bool
) -> None:
    """It is closed when the pass reads the open pull requests and open again when it reads the states of the others
    (`store._closed`), so it keeps its job and no decision of it reaches the queue. Red on the old state: the next one
    got a job for its heavy runs beside it."""
    task, session, repo, now = _green(ops, near=FIRST)
    assert _queue(ops, task)[0] == [FIRST]
    if got:
        [job] = _jobs(ops)
        assert _post(ops, job["id"], session).status_code == 200
        _turn(ops, session)
        _session(ops, session, "idle")
    kept = _states(ops, task)[FIRST]["order"]
    _head(ops, FIRST, state="closed")
    plain = store._states_of

    def reopened(*args: Any) -> dict[str, str]:
        _head(ops, FIRST, state="open")
        return plain(*args)

    with monkeypatch.context() as patched:
        patched.setattr(store, "_states_of", reopened)
        _pass(ops, repo, now + MINUTE)
    states = _states(ops, task)
    assert states[FIRST]["order"] == kept
    assert _queue(ops, task)[0] == [FIRST]
    assert all(states[number]["order"] is None for number in (SECOND, THIRD))
    # closed for good it has no job any more, and the turn goes on
    _head(ops, FIRST, state="closed")
    _pass(ops, repo, now + 2 * MINUTE)
    assert len(_queue(ops, task)[0]) == 1
    assert FIRST not in _queue(ops, task)[0]


def test_a_state_given_up_keeps_its_rounds_and_its_place_in_time() -> None:
    waits = machine.queued(machine.State(), step(led(**ROWS), machine.State()), 1, NOW)
    kept = replace(waits, rounds=2, total=12, heavy_rested=1, base_used=60, arrived=NOW).json(NOW)
    broken = {key: value for key, value in kept.items() if key != "since"}
    found = machine.rebuilt(broken, led(**ROWS), NOW + MINUTE)
    assert (found.rounds, found.total) == (2, 12)
    assert (found.queued_since, found.heavy_rested, found.base_used) == (NOW, 1, 60)
    assert found.arrived == NOW  # so the pause after many rounds does not begin again
    # the rounds are those of the pull request, the rest is the head's alone
    other = machine.rebuilt(broken, led(**ROWS, head=OTHER), NOW + MINUTE)
    assert (other.total, other.queued_since, other.heavy_rested, other.base_used) == (12, None, 0, 0)
    assert other.arrived is None
    before = {key: value for key, value in broken.items() if key != "total"}  # a state from before ADR-4718
    assert machine.rebuilt(before, led(**ROWS), NOW + MINUTE).total == 2


def _break(ops: Ops, task: str, number: int) -> None:
    """The kept state of the pull request loses a field the machine needs, so it cannot be read (`failing`)."""
    driver = _driver(ops, task)
    kept = driver if driver["number"] == number else driver[store.OTHERS][store.key_of(REPO, number)]
    del kept["since"]
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(driver), task)


GIVEN_UP = 2 * MINUTE + failing.UNREAD_WAIT
"""When a state that failed first after one minute is given up."""


@pytest.mark.parametrize("free", [False, True], ids=["waits on", "gets the turn"])
def test_a_state_given_up_keeps_its_place_in_the_queue(ops: Ops, free: bool) -> None:
    """Red before: the queue read the empty state, so the pull request began to wait anew, behind the other one."""
    task, _session_id, repo, now = _green(ops)
    assert _queue(ops, task) == ([THIRD], [FIRST, SECOND])
    since = _states(ops, task)[FIRST]["queued_since"]
    _break(ops, task, FIRST)
    _pass(ops, repo, now + MINUTE)
    assert "since" not in _states(ops, task)[FIRST]  # kept as it is stored
    if free:
        ops.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE number = %s", THIRD)
    _pass(ops, repo, now + GIVEN_UP)
    if free:
        assert _queue(ops, task) == ([FIRST], [SECOND])
        return
    assert _queue(ops, task) == ([THIRD], [FIRST, SECOND])
    assert _states(ops, task)[FIRST]["queued_since"] == since


def test_the_queue_orders_its_pull_requests_by_the_rule() -> None:
    def asks(number: int, *, rested: int = 0, since: datetime | None = None) -> tuple[machine.State, machine.State]:
        after = replace(step(led(number=number, **ROWS), machine.State()), queued_since=since, heavy_rested=rested)
        return machine.State(number=number, head=after.head, queued_since=since, heavy_rested=rested), after

    def order(*entries: heavyqueue.Entry) -> list[int | None]:
        found = heavyqueue.turns(entries, NOW)
        first = [state.number for state in found if state.waiting]
        rest = sorted((state for state in found if state.queue_place), key=lambda state: cast(int, state.queue_place))
        return [*first, *(state.number for state in rest)]

    assert order((*asks(1), 1), (*asks(2), 0), (*asks(3), 2)) == [2, 1, 3]
    assert order((*asks(1), 1), (*asks(2, since=NOW - MINUTE), 1)) == [2, 1]
    assert order((*asks(1, rested=1), 0), (*asks(2), 2)) == [2, 1]
    # the one that has the turn keeps it, also when its session ended and the job is offered again
    has = asks(3)[1]
    assert order((*asks(1), 0), (has, has, 2)) == [3, 1]
    again = replace(has, order=replace(cast(machine.Order, has.order), id=UUID(int=9), reoffered=1))
    assert order((*asks(1), 0), (delivered(has), again, 2)) == [3, 1]
    # not while no session can take it: at once for a new job, after the bound for one that has the turn
    parked = replace(again, order=replace(cast(machine.Order, again.order), parked=True))
    assert order((*asks(1), 2), (replace(has, order=None), parked, 0)) == [1, 3]
    held = replace(has, order=replace(cast(machine.Order, has.order), parked=True))
    assert order((*asks(1), 0), (has, held, 2)) == [3, 1]
    late = replace(held, order=replace(cast(machine.Order, held.order), at=NOW - DELIVERY_BOUND - MINUTE))
    assert order((*asks(1), 0), (late, late, 2)) == [1, 3]
    assert heavyqueue.turns([], NOW) == []
    # while one whose decision failed may have the turn, only the one that has it already keeps its job
    new = heavyqueue.turns([(*asks(1), 0), (*asks(2), 1)], NOW, taken=True)
    assert [(state.waiting, state.queue_place) for state in new] == [(False, 1), (False, 2)]
    has_it = heavyqueue.turns([(*asks(1), 0), (has, has, 2)], NOW, taken=True)
    assert [(state.waiting, state.queue_place) for state in has_it] == [(False, 1), (True, None)]
    assert heavyqueue.keeps(has, NOW + machine.CHECKS_WAIT)
    assert not heavyqueue.keeps(has, NOW + machine.CHECKS_WAIT + MINUTE)
    assert not heavyqueue.keeps(machine.State(), NOW)


def test_a_job_whose_turn_comes_again_goes_on_with_its_growing_wait() -> None:
    first = step(led(**ROWS), machine.State())
    rested = replace(first, order=replace(cast(machine.Order, first.order), rested=2))
    waits = machine.queued(delivered(first), rested, 1, NOW)
    assert (waits.heavy_rested, waits.rounds, waits.rows_got) == (2, 1, True)
    assert machine.State.of(waits.json(NOW)) == waits
    turn = machine.granted(step(led(**ROWS), waits, MINUTE))
    assert (cast(machine.Order, turn.order).rested, turn.rounds, turn.queued_since) == (2, 1, None)
    assert machine.granted(first) is first


def test_the_wait_for_the_checks_begins_after_the_queue() -> None:
    first = step(led(**ROWS), machine.State())
    waits = machine.queued(machine.State(), first, 1, NOW)
    late = machine.CHECKS_WAIT + MINUTE
    pending = led(review1=clean(1), ci="pending", records=True, wait=("checks_pending", None, ()))
    runs = step(pending, waits, late)
    assert (runs.step, runs.wait_reason, runs.since, runs.queue_place) == ("checks", "checks_pending", NOW + late, None)
    assert runs.queued_since == NOW  # it keeps its age in the queue
    assert machine.distance(led(held=True), machine.State()) == 3
    assert machine.distance(led(review2=clean(2)), machine.State()) == 0


UNFIT = {"migrations": "failure", "migration_files": True}


@pytest.mark.parametrize("run", [1, 2])
def test_migrations_that_do_not_fit_the_base_come_before_the_review_the_head_lacks(ops: Ops, run: int) -> None:
    task, session = _on(ops)
    repo, now = _pull(ops, task), _now(ops)
    if run == 2:
        _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))
    _session(ops, session, "idle")
    _checks(ops, repo, "success", built=now, more=UNFIT)
    _sweep(ops, now)
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.reason, order.run) == ("ask", "migrations", run)
    [job] = _jobs(ops)
    assert f"The hub orders Review {run} only for the new head" in job["text"]
    assert texts.HOLD_REPAIR[machine.MIGRATIONS] in job["text"]
    # they fit again before a session got the job: the review comes
    _checks(ops, repo, "success", built=now + MINUTE)
    _sweep(ops, now + MINUTE)
    order = _state(ops, task).order
    assert order is not None
    assert order.kind == f"review_{run}"
    # and once more they do not: that review no session got yet gives way
    _checks(ops, repo, "success", built=now + 2 * MINUTE, more=UNFIT)
    _sweep(ops, now + 2 * MINUTE)
    order = _state(ops, task).order
    assert order is not None
    assert (order.reason, order.run) == ("migrations", run)


def test_migrations_the_hub_could_not_read_hold_no_review(ops: Ops) -> None:
    task, session = _on(ops)
    repo, now = _pull(ops, task), _now(ops)
    _session(ops, session, "idle")
    _checks(ops, repo, "success", built=now, more={**UNFIT, hubfacts.MIGRATIONS_UNREAD: True})
    _sweep(ops, now)
    order = _state(ops, task).order
    assert order is not None
    assert order.kind == "review_1"


@pytest.mark.parametrize(
    "holds",
    [
        {"leads": False},
        {"unfit": None},
        {"review1": machine.Review(machine.DEFECTS, 201, NOW)},
        {"review1": clean(1), "review2_unread": True},
        {"writing": True},
        {"helpers_read": True, "reviewing_since": NOW, "helper_busy_since": NOW},
        {"unchanged": True},
        {"mergeable": "conflict"},
    ],
    ids=["no lead", "unknown", "findings", "unread", "author", "review", "no change", "conflict"],
)
def test_other_work_of_the_head_goes_before_its_migrations(holds: dict[str, Any]) -> None:
    after = step(replace(led(unfit=True), **holds), machine.State())
    assert after.order is None or after.order.reason != machine.MIGRATIONS


def test_a_review_that_runs_ends_before_the_migrations_are_repaired() -> None:
    review = delivered(step(led(), machine.State()))
    runs = {"helpers_read": True, "helper_busy_since": NOW}
    assert step(led(unfit=True, **runs), review, MINUTE).order == review.order
    done = step(led(unfit=True, helpers_read=True), review, machine.REVIEW_IDLE + MINUTE)
    assert cast(machine.Order, done.order).reason == machine.MIGRATIONS
    fixing = delivered(step(led(review1=clean(1), ci="failure"), machine.State()))
    assert step(led(review1=clean(1), ci="failure", unfit=True), fixing, MINUTE).step == machine.FIXING


def test_a_review_without_a_device_is_not_overtaken_by_the_migrations() -> None:
    """ADR-4700 point 9: its four hours begin with its first turn here too."""
    review = delivered(step(led(), machine.State()))
    waits = {"helpers_read": True, "helper_busy_since": NOW, "reviewing_since": NOW, "review_waits": True}
    late = machine.REVIEW_WAIT + MINUTE
    assert step(led(unfit=True, **waits), review, late).order == review.order
    began = {**waits, "review_waits": False, "review_began": NOW + late}
    assert step(led(unfit=True, **began), review, late + MINUTE).order == review.order


def test_migrations_repaired_early_go_on_with_the_rounds_of_the_head() -> None:
    asked = delivered(step(led(unfit=True), replace(machine.State(), rounds=0)))
    asked = replace(asked, rounds=4)
    assert step(led(unfit=True), asked, MINUTE).order == asked.order  # the session has the job
    assert step(led(head=OTHER), asked, MINUTE).rounds == 4
    # the migrations fit without a new head: the review comes
    assert cast(machine.Order, step(led(unfit=False), asked, MINUTE).order).kind == machine.REVIEW_1


def test_a_job_for_the_rows_gives_way_to_the_migrations() -> None:
    rows = step(led(**ROWS), machine.State())
    after = step(led(**ROWS, unfit=True), rows, MINUTE)
    assert (cast(machine.Order, after.order).reason, after.rounds) == (machine.MIGRATIONS, 0)
    # not where nothing is to be reviewed any more: that job comes for the finished head
    whole = {**ROWS, "review2": clean(2)}
    rows = step(led(**whole), machine.State())
    assert step(led(**whole, unfit=True), rows, MINUTE).order == rows.order
    # nor a job of another kind
    done = {"review1": clean(1), "review2": clean(2), "ci": "success"}
    closing = step(led(**done), machine.State())
    assert step(led(**done, unfit=True), closing, MINUTE).order == closing.order


def _check(ops: Ops, repo: str, head: str, name: str, conclusion: str | None, **more: Any) -> None:
    """A check of the commit `head` as a delivery of GitHub wrote it; a later one of the same name replaces it."""
    values = {"kind": "check_run", "workflow": "", **more}
    ops.desk.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
        " github_id, read_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 1, now())"
        " ON CONFLICT (repo_id, head_sha, kind, workflow, name) DO UPDATE SET conclusion = EXCLUDED.conclusion,"
        " status = EXCLUDED.status",
        *(str(uuid7()), ops.desk.org, repo, head, values["kind"], values["workflow"], name),
        *("in_progress" if conclusion is None else "completed", conclusion),
    )


def _tip(ops: Ops, repo: str, sha: str) -> None:
    ops.desk.execute(
        "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha) VALUES (%s, %s, %s, 'develop',"
        " now(), %s) ON CONFLICT (repo_id, name) DO UPDATE SET head_sha = EXCLUDED.head_sha",
        *(str(uuid7()), ops.desk.org, repo, sha),
    )


def _red_base(ops: Ops) -> tuple[str, str, str, datetime]:
    """A head with a clean Review 1 whose check `tests` is red, as at the tip of its base; the first pass ran."""
    task, session = _on(ops)
    repo, now = _pull(ops, task), _now(ops)
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))
    _session(ops, session, "idle")
    _tip(ops, repo, TIP)
    for sha in (HEAD, TIP):
        _check(ops, repo, sha, "tests", "failure")
    _look(ops, repo, now)
    return task, session, repo, now


def _look(ops: Ops, repo: str, at: datetime) -> None:
    """A pass at `at` with fresh facts of the red head."""
    _checks(ops, repo, "failure", red=True, built=at)
    _sweep(ops, at)


def _based(ops: Ops, task: str) -> bool:
    """The head waits for its base without a job and without a round, else it has the job `fix_checks`."""
    state = _state(ops, task)
    if state.order is None:
        assert (state.step, state.wait_reason, state.rounds, _jobs(ops)) == ("checks", "base_red", 0, [])
        return True
    assert (state.order.kind, state.order.reason, state.rounds) == ("fix_checks", None, 1)
    return False


def test_a_head_waits_while_its_base_is_red_too_and_takes_the_base_in_once_it_is_green(ops: Ops) -> None:
    task, _session_id, repo, now = _red_base(ops)
    assert _based(ops, task)
    _look(ops, repo, now + MINUTE)
    reasons = [row[3].get("reason") for row in audit_rows(ops.desk, "task.mode_driver")]
    assert reasons.count("base_red") == 1
    # a push to the base makes the facts of the head stale, and its new tip has no result yet
    _tip(ops, repo, NEW_TIP)
    ops.desk.execute("UPDATE hub.core_pull_facts SET built_at = built_at - interval '1 hour' WHERE repo_id = %s", repo)
    _sweep(ops, now + 2 * MINUTE)
    assert _based(ops, task)
    _check(ops, repo, NEW_TIP, "tests", None)
    _look(ops, repo, now + 3 * MINUTE)
    assert _based(ops, task)
    _check(ops, repo, NEW_TIP, "tests", "success")
    _look(ops, repo, now + 4 * MINUTE)
    assert not _based(ops, task)
    [job] = _jobs(ops)
    assert "github.merge_base" in job["text"]


def test_a_red_check_of_the_head_alone_is_its_own(ops: Ops) -> None:
    task, _session_id, repo, now = _red_base(ops)
    _check(ops, repo, HEAD, "lint", "failure")
    _look(ops, repo, now + MINUTE)
    assert not _based(ops, task)


def test_a_head_waits_for_its_red_base_once_and_not_for_ever(ops: Ops) -> None:
    """The pull request that repairs the base may have the same red check for a cause of its own."""
    task, _session_id, repo, now = _red_base(ops)
    _look(ops, repo, now + machine.CHECKS_WAIT - MINUTE)
    assert _based(ops, task)
    _look(ops, repo, now + machine.CHECKS_WAIT + MINUTE)
    assert not _based(ops, task)


@pytest.mark.parametrize("base", ["red", "no result", "stale facts"])
def test_a_state_given_up_goes_on_with_its_wait_for_the_red_base(ops: Ops, base: str) -> None:
    """Red before: the wait began anew, so the head waited longer than the bound; with a new tip that has no result yet
    it even got the job `fix_checks` at once."""
    task, _session_id, repo, now = _red_base(ops)
    since = _state(ops, task).base_since
    assert since == store.in_ms(now)
    _break(ops, task, NUMBER)
    _look(ops, repo, now + MINUTE)
    if base != "red":
        _tip(ops, repo, NEW_TIP)
    if base == "stale facts":
        ops.desk.execute(
            "UPDATE hub.core_pull_facts SET built_at = built_at - interval '1 hour' WHERE repo_id = %s", repo
        )
        _sweep(ops, now + GIVEN_UP)
    else:
        _look(ops, repo, now + GIVEN_UP)
    assert _based(ops, task)
    assert _state(ops, task).base_since == since
    _look(ops, repo, now + machine.CHECKS_WAIT - MINUTE)
    assert _based(ops, task)
    _look(ops, repo, now + machine.CHECKS_WAIT + MINUTE)
    assert not _based(ops, task)


def test_the_checks_at_the_tip_of_the_base_are_read_as_github_reported_them(ops: Ops) -> None:
    task, _session = _on(ops)
    repo = _pull(ops, task)
    _tip(ops, repo, TIP)
    at_tip: dict[str, tuple[str | None, str]] = {
        "a cancelled run": ("cancelled", basered.OPEN),
        "a failure": ("failure", basered.RED),
        "a green one": ("success", basered.GREEN),
        "a run": (None, basered.OPEN),
        "a time limit": ("timed_out", basered.RED),
    }
    for name, (conclusion, _found) in at_tip.items():
        _check(ops, repo, HEAD, name, "failure")
        _check(ops, repo, TIP, name, conclusion)
    _check(ops, repo, HEAD, "none", "failure")
    _check(ops, repo, HEAD, "status", "error", kind="status")
    _check(ops, repo, TIP, "status", "failure", kind="status")
    for workflow, conclusion in (("one", "failure"), ("two", "success")):
        _check(ops, repo, HEAD, "same name", "failure", workflow=workflow)
        _check(ops, repo, TIP, "same name", conclusion, workflow=workflow)
    _check(ops, repo, HEAD, "helper", "failure")
    _check(ops, repo, HEAD, "agent/migrations", "failure", kind="status")
    _check(ops, repo, HEAD, "good", "success")
    kept = {"check_details": {"helpers": ["helper"]}}
    with transaction(ops.hub.pool) as connection:
        found = basered.read(connection, UUID(repo), HEAD, "develop", kept)
        assert basered.read(connection, UUID(repo), HEAD, "develop", None) == ()
        gone = basered.read(connection, UUID(repo), HEAD, "main", {"check_details": None})
    assert found == (
        *((name, state) for name, (_conclusion, state) in at_tip.items()),
        ("none", basered.OPEN),
        *(("same name", basered.RED), ("same name", basered.GREEN)),
        ("status", basered.RED),
    )
    assert {state for _name, state in gone} == {basered.OPEN}


BASED: dict[str, Any] = {"ci": "failure", "base_checks": (("tests", "red"),), "review1": clean(1)}


def test_review_1_and_its_findings_go_on_while_the_base_is_red() -> None:
    first = step(led(**{**BASED, "review1": None}), machine.State())
    assert cast(machine.Order, first.order).kind == machine.REVIEW_1
    flawed = {**BASED, "review1": machine.Review(machine.DEFECTS, 201, NOW)}
    assert cast(machine.Order, step(led(**flawed), machine.State()).order).kind == machine.FIX_REVIEW


@pytest.mark.parametrize("own", [{"refused": (("a.test", "late"),)}, {"notice": True}], ids=["refused", "notice"])
def test_what_only_the_head_can_repair_is_ordered_beside_a_red_base(own: dict[str, Any]) -> None:
    after = step(led(**BASED, **own), machine.State())
    assert cast(machine.Order, after.order).kind == machine.FIX_CHECKS


def test_a_base_that_went_red_later_takes_no_fix_from_a_session() -> None:
    fixing = delivered(step(led(**{**BASED, "base_checks": (("tests", "open"),)}), machine.State()))
    works = {"helpers_read": True, "helping": True}
    assert step(led(**BASED, **works), fixing, MINUTE).order == fixing.order
    rests = step(led(**BASED, helpers_read=True), fixing, machine.REVIEW_IDLE + MINUTE)
    assert (rests.step, rests.wait_reason) == (machine.CHECKS, machine.BASE_RED)


def test_the_review_beside_a_red_base_keeps_its_wait_and_its_tries() -> None:
    review = delivered(step(led(review1=clean(1), ci="success"), machine.State()))
    waits = step(led(**BASED), review, MINUTE)
    assert (waits.wait_reason, waits.running, waits.running_since, waits.tries) == (machine.BASE_RED, 2, NOW, 1)
    assert machine.State.of(waits.json(NOW)) == waits


def test_checks_that_run_again_or_stay_unread_end_the_wait_for_the_base() -> None:
    waits = step(led(**BASED), machine.State())
    pending: dict[str, Any] = {"review1": clean(1), "ci": "pending", "records": True}
    runs = step(led(**pending, wait=("checks_pending", None, ())), waits, MINUTE)
    assert (runs.wait_reason, runs.base_since, runs.base_used) == ("checks_pending", None, 60)
    assert runs.base_names == ("tests",)  # what the hub knew of the base stays
    unread = led(**pending, wait=("read_failed", None, ()), checks_stale=True)
    assert step(unread, waits, MINUTE).wait_reason == machine.BASE_RED
    late = step(unread, waits, machine.CHECKS_WAIT + MINUTE)
    assert (late.wait_reason, late.since) == ("read_failed", NOW + machine.CHECKS_WAIT)
    assert late.base_used == machine.CHECKS_WAIT.total_seconds()  # never more than the bound
    # a hub that no longer leads names no such wait
    assert step(replace(unread, leads=False), waits, MINUTE).wait_reason == "read_failed"


FLAWED: dict[str, Any] = {**BASED, "review1": machine.Review(machine.DEFECTS, 201, NOW)}
OPEN_TIP: dict[str, Any] = {"base_checks": (("tests", basered.OPEN),)}
GREEN_TIP: dict[str, Any] = {"base_checks": (("tests", basered.GREEN),)}


def _findings() -> machine.State:
    """A head with findings beside a red base whose job `fix_review` a session got."""
    fixing = delivered(step(led(**FLAWED), machine.State()))
    assert cast(machine.Order, fixing.order).kind == machine.FIX_REVIEW
    return fixing


@pytest.mark.parametrize("work", ["helping", "operating"])
@pytest.mark.parametrize(
    "base",
    [{}, OPEN_TIP, GREEN_TIP, {"base_checks": (("lint", basered.OPEN),)}, {"refused": (("a.test", "late"),)}],
    ids=["red", "no result", "green", "another check", "refused"],
)
def test_the_fix_of_the_findings_is_never_replaced_while_somebody_works_on_it(base: dict[str, Any], work: str) -> None:
    """The turn of the main session is over, and its subagent or operation goes on past the bound of an idle job."""
    state = fixing = _findings()
    found = led(**{**FLAWED, **base, "helpers_read": True, work: True})
    for later in (MINUTE, machine.REVIEW_IDLE + MINUTE, machine.FIX_WAIT + MINUTE, machine.CHECKS_WAIT):
        state = step(found, state, later)
        assert (state.step, state.order, state.rounds) == (machine.FIXING, fixing.order, 1)


def test_the_fix_of_the_findings_nobody_works_on_comes_again() -> None:
    fixing, idle = _findings(), machine.REVIEW_IDLE + MINUTE
    again = cast(machine.Order, step(led(**FLAWED, helpers_read=True), fixing, idle).order)
    assert (again.kind, again.rested, again.delivered_at) == (machine.FIX_REVIEW, 1, None)
    # with a base that is green the red check is the head's own: one job for both
    both = step(led(**{**FLAWED, **GREEN_TIP}, helpers_read=True), fixing, idle)
    assert (cast(machine.Order, both.order).kind, cast(machine.Order, both.order).comment_id) == ("fix_checks", 201)
    # work without an end holds it no longer than the checks of a head
    late = step(led(**{**FLAWED, **GREEN_TIP}, helpers_read=True, helping=True), fixing, machine.CHECKS_WAIT + MINUTE)
    assert cast(machine.Order, late.order).kind == machine.FIX_CHECKS


def test_a_new_tip_without_results_ends_no_running_review_1() -> None:
    review = delivered(step(led(**{**BASED, "review1": None}), machine.State()))
    assert (cast(machine.Order, review.order).kind, review.base_names) == (machine.REVIEW_1, ("tests",))
    goes_on = step(led(**{**BASED, **OPEN_TIP, "review1": None}), review, MINUTE)
    assert (goes_on.order, goes_on.base_names) == (review.order, ("tests",))
    assert machine.State.of(goes_on.json(NOW)) == goes_on
    # a result that is green, or a check the base was never red in, is no red base
    green = step(led(**{**BASED, **GREEN_TIP, "review1": None}), goes_on, 2 * MINUTE)
    assert (cast(machine.Order, green.order).kind, green.base_names) == (machine.FIX_CHECKS, ())
    never = {**BASED, "review1": None, "base_checks": (("tests", basered.RED), ("lint", basered.OPEN))}
    assert cast(machine.Order, step(led(**never), review, MINUTE).order).kind == machine.FIX_CHECKS


def test_the_red_checks_of_the_base_are_kept_while_a_turn_runs() -> None:
    writes = step(led(**{**BASED, "review1": None}, turn_ended=False), machine.State())
    assert (writes.order, writes.base_names) == (None, ("tests",))
    after = step(led(**{**BASED, **OPEN_TIP}), writes, MINUTE)
    assert (after.order, after.wait_reason) == (None, machine.BASE_RED)


def test_a_running_review_1_survives_a_push_to_its_red_base(ops: Ops) -> None:
    task, session = _on(ops)
    repo, now = _pull(ops, task), _now(ops)
    _session(ops, session, "idle")
    _tip(ops, repo, TIP)
    for sha in (HEAD, TIP):
        _check(ops, repo, sha, "tests", "failure")
    _look(ops, repo, now)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], session).status_code == 200
    _turn(ops, session)
    given = _state(ops, task).order
    assert given is not None
    assert given.kind == "review_1"
    _tip(ops, repo, NEW_TIP)
    _look(ops, repo, now + MINUTE)
    order = _state(ops, task).order
    assert order is not None
    assert order.id == given.id
    _check(ops, repo, NEW_TIP, "tests", "success")
    _look(ops, repo, now + 2 * MINUTE)
    order = _state(ops, task).order
    assert order is not None
    assert order.kind == "fix_checks"


def test_the_waits_for_a_red_base_share_one_bound_per_head() -> None:
    hour = timedelta(hours=1)
    waits = step(led(**BASED), machine.State())
    pending: dict[str, Any] = {"review1": clean(1), "ci": "pending", "records": True}
    runs = step(led(**pending, wait=("checks_pending", None, ())), waits, 2 * hour)
    again = step(led(**BASED), runs, 3 * hour)
    assert (again.wait_reason, again.base_since, again.base_used) == ("base_red", NOW + 3 * hour, 7200)
    assert again.wait_until == NOW + 7 * hour
    assert machine.State.of(again.json(NOW)) == again
    assert step(led(**BASED), again, 7 * hour).wait_reason == machine.BASE_RED
    over = step(led(**BASED), again, 7 * hour + MINUTE)
    assert (cast(machine.Order, over.order).kind, over.base_since) == (machine.FIX_CHECKS, None)
    assert over.base_used == machine.CHECKS_WAIT.total_seconds()
    # none is left once the time is used, also for a job nobody works on
    rests = step(led(**BASED, helpers_read=True), delivered(over), 8 * hour)
    assert cast(machine.Order, rests.order).kind == machine.FIX_CHECKS
    # a new head has its own time
    fresh = step(led(**BASED, head=OTHER), again, 4 * hour)
    assert (fresh.wait_reason, fresh.base_used, fresh.wait_until) == ("base_red", 0, NOW + 10 * hour)


def test_the_wait_for_a_red_base_moves_the_one_deadline_of_the_checks() -> None:
    """The head waited one hour for its checks and five for its base: five hours are left for the checks, not none."""
    hour = timedelta(hours=1)
    pending = led(review1=clean(1), ci="pending", records=True, wait=("checks_pending", None, ()))
    runs = step(pending, machine.State())
    assert (runs.step, runs.checks_since) == (machine.CHECKS, NOW)
    waits = step(led(**BASED), runs, hour)
    assert (waits.wait_reason, waits.checks_since) == (machine.BASE_RED, NOW)
    again = step(pending, waits, 6 * hour)
    assert (again.wait_reason, again.base_used, again.checks_since) == ("checks_pending", 18000, NOW + 5 * hour)
    assert step(pending, again, 11 * hour).wait_reason == "checks_pending"
    late = cast(machine.Order, step(pending, again, 11 * hour + MINUTE).order)
    assert (late.kind, late.reason) == ("ask", machine.CHECKS_REASON)


def test_a_base_that_turned_green_in_between_gives_no_new_time() -> None:
    hour = timedelta(hours=1)
    waits = step(led(**BASED), machine.State())
    fixing = delivered(step(led(**{**BASED, **GREEN_TIP}), waits, hour))
    assert (cast(machine.Order, fixing.order).kind, fixing.base_used) == (machine.FIX_CHECKS, 3600)
    again = step(led(**BASED, helpers_read=True), fixing, 2 * hour)
    assert (again.wait_reason, again.base_used, again.wait_until) == ("base_red", 3600, NOW + 7 * hour)


@pytest.mark.parametrize("more", [{}, {"ci": "success", "hold_read": True}, {"ci": "failure"}])
def test_an_unknown_state_of_the_migrations_ends_no_job_for_them(more: dict[str, Any]) -> None:
    asked = step(led(unfit=True), machine.State())
    assert cast(machine.Order, asked.order).reason == machine.MIGRATIONS
    for state in (asked, delivered(asked)):
        assert step(led(unfit=None, **more), state, MINUTE).order == state.order
