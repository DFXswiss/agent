"""U-HUB-coordinator, a delivered job whose session another main session took the place of (ADR-4700 point 10;
`store._lost`, `machine._interrupted`, `nextstep.Around.lost`)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.coordinator import machine, nextstep, store
from agent_hub.coordinator.machine import State
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from tests.platform.hub.coordinator import test_nextstep as shown
from tests.platform.hub.coordinator.test_coordinator import (
    _driver,
    _ended,
    _helper,
    _jobs,
    _now,
    _post,
    _sweep,
    _turn,
)
from tests.platform.hub.coordinator.test_leads import _two_pulls
from tests.platform.hub.coordinator.test_leads_machine import led, order_of
from tests.platform.hub.coordinator.test_machine import NOW, delivered, step
from tests.platform.hub.operations.support import Ops

MINUTE = timedelta(minutes=1)
OLD, NEW, HELPER = UUID(int=1), UUID(int=2), UUID(int=3)
PULL, OTHER = "o/r#1", "o/r#2"


def _orders(ops: Ops, task: str) -> list[dict[str, Any]]:
    """The kept jobs of both pull requests of the task, the newest pull request first."""
    driver = _driver(ops, task)
    return [driver["order"], *(state["order"] for state in driver["others"].values())]


def _successor(ops: Ops, session: str, at: datetime, state: str) -> str:
    """A main session created at `at` in place of `session`, on the same device."""
    ident = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
        " SELECT %s, task_id, org_id, wg_id, owner_id, device_id, 0, 'requested', %s FROM hub.session WHERE id = %s",
        *(ident, at, session),
    )
    if state == "working":
        _ended(ops, ident, "working", at + MINUTE)
        ops.desk.execute("UPDATE hub.session SET first_working_at = %s WHERE id = %s", at + MINUTE, ident)
    return ident


def _crashed(ops: Ops, state: str = "working") -> tuple[str, str, datetime]:
    """Two pull requests whose review jobs went out in one prompt to a session that crashed two minutes later; the next
    one, created a minute after that, is in `state`: `(task, next session, time of the jobs)`."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    _sweep(ops, now)
    [job] = _jobs(ops)
    assert len(job["covers"]) == 2
    assert _post(ops, job["id"], session, covers=job["covers"]).status_code == 200
    _turn(ops, session)
    _ended(ops, session, "failed", now + 2 * MINUTE)
    return task, _successor(ops, session, now + 3 * MINUTE, state), now


@pytest.mark.usefixtures("leads")
def test_reviews_lost_with_their_session_come_again_within_minutes(ops: Ops) -> None:
    """Red on the old state: the next session worked, on a turn the hub ties to no pull request, so both reviews waited
    `REVIEW_WAIT`, four hours, although nobody worked on either."""
    task, _next, now = _crashed(ops)
    before = _orders(ops, task)
    assert [order["kind"] for order in before] == ["review_1", "review_1"]
    _sweep(ops, now + 18 * MINUTE)  # the next session has the first 15 minutes of its turn to go on with them
    assert [order["id"] for order in _orders(ops, task)] == [order["id"] for order in before]
    _sweep(ops, now + 21 * MINUTE)
    again = _orders(ops, task)
    assert {order["id"] for order in again}.isdisjoint(order["id"] for order in before)
    assert [(order["kind"], order["reoffered"], order.get("delivered_at")) for order in again] == [
        ("review_1", 1, None),
        ("review_1", 1, None),
    ]
    _sweep(ops, now + 22 * MINUTE)
    assert [order["id"] for order in _orders(ops, task)] == [order["id"] for order in again]  # once, not in each pass


@pytest.mark.usefixtures("leads")
@pytest.mark.parametrize(
    ("created", "holds"), [(10, True), (30, False)], ids=["may answer the lost job", "is for a later one"]
)
def test_a_review_that_may_answer_the_lost_job_holds_it(ops: Ops, created: int, holds: bool) -> None:
    """The next session went on with the work and started a review, which read no pull request yet: no second one beside
    it. One it starts later is for a job of its own."""
    task, session, now = _crashed(ops)
    before = _orders(ops, task)
    helper = _helper(ops, session, now + created * MINUTE)
    _sweep(ops, now + 60 * MINUTE)
    kept = [order["id"] for order in _orders(ops, task)] == [order["id"] for order in before]
    assert kept is holds
    if holds:
        _ended(ops, helper, "idle", now + 61 * MINUTE)
        _sweep(ops, now + 75 * MINUTE)
        assert [order["id"] for order in _orders(ops, task)] == [order["id"] for order in before]
        _sweep(ops, now + 77 * MINUTE)
        assert [order["reoffered"] for order in _orders(ops, task)] == [1, 1]


@pytest.mark.usefixtures("leads")
def test_a_session_that_still_starts_gets_its_time_first(ops: Ops) -> None:
    """It may take the prompt of the crashed one over, so no second job waits for it."""
    task, _next, now = _crashed(ops, "requested")
    before = _orders(ops, task)
    _sweep(ops, now + 60 * MINUTE)
    assert [order["id"] for order in _orders(ops, task)] == [order["id"] for order in before]


def _at(minute: int) -> datetime:
    return datetime(2026, 12, 31, 12, tzinfo=UTC) + timedelta(minutes=minute)


def _work(
    *items: store.Item,
    asks: bool = True,
    main: tuple[UUID, str, int] = (NEW, "idle", 8),
    worked: int | None = 5,
    touches: tuple[store.Touch, ...] = (),
    now: int = 60,
) -> store.Work:
    """The work on `PULL`, whose job `OLD` got at minute 0, at minute `now`: `main` the newest main session, its state
    and its newest change, `worked` when it first worked."""
    subagents = {item.session: item.subagent for item in items if item.session and item.subagent}
    job = store.Touch(OLD, PULL, _at(0), job=True, asks=asks)
    working = store.Working(list(items), store.Touches([job, *touches], subagents), _at(now))
    newest = (main[0], main[1], None, _at(main[2]))
    return store.work_on(working, PULL, newest, None if worked is None else _at(worked))


def _sub(pull: str | None, created: int, *, reviews: bool = True, ended: int | None = None) -> store.Item:
    """A subagent created at minute `created` that works on `pull`, or did until `ended`."""
    helper = store.Subagent(_at(created), ended is None, reviews, None if ended is None else _at(ended))
    return store.Item(pull, subagent=helper, reviews=reviews, session=HELPER)


def _operation(session: UUID) -> store.Item:
    return store.Item(PULL, began=_at(1), session=session, kind="test.run")


def test_when_a_review_job_counts_as_lost() -> None:
    assert (_work().lost, _work().lost_at) == (True, _at(20))
    assert _work(main=(OLD, "idle", 8)).lost_at is None  # its own session: the waits of the step decide
    assert _work(main=(NEW, "requested", 3), worked=None).lost_at is None
    assert _work(worked=None).lost_at == _at(23)  # it came to rest without a turn
    assert _work(main=(NEW, "working", 50)).lost_at == _at(20)  # a turn is no review
    for item, expected in (
        (_sub(PULL, 1), None),
        (_sub(PULL, 40), None),
        (_sub(PULL, 1, ended=12), _at(27)),
        (_sub(None, 19), None),
        (_sub(None, 21), _at(20)),
        (_sub(OTHER, 1), _at(20)),
        (_sub(store.ELSEWHERE, 1, reviews=False), _at(20)),
    ):
        assert _work(item).lost_at == expected, item
    assert not _work(_sub(PULL, 1, ended=50)).lost  # until minute 65


def test_when_a_job_that_writes_the_head_counts_as_lost() -> None:
    assert _work(asks=False).lost_at == _at(20)
    assert _work(_sub(PULL, 1, reviews=False), asks=False).lost_at is None
    assert _work(_sub(store.ELSEWHERE, 1, reviews=False), asks=False).lost_at is None  # started for the job
    assert _work(_operation(NEW), asks=False).lost_at is None
    assert _work(_operation(OLD), asks=False).lost_at == _at(20)  # its session ended
    # a turn of the next session that may go on with the job
    assert _work(asks=False, main=(NEW, "working", 6)).lost_at is None
    elsewhere = (store.Touch(NEW, OTHER, _at(7)),)
    assert _work(asks=False, main=(NEW, "working", 6), touches=elsewhere).lost_at == _at(20)
    beside = (store.Touch(OLD, OTHER, _at(0), job=True),)  # one prompt with two jobs
    assert _work(asks=False, main=(NEW, "working", 6), touches=beside).lost_at is None
    assert _work(asks=False, main=(NEW, "working", 30), touches=beside).lost_at == _at(20)  # a later turn


def test_a_subagent_that_may_be_for_the_lost_job_holds_it_for_a_bounded_time() -> None:
    """Red on the old state: of two jobs of one prompt neither had a fix, so both came again beside it."""
    beside = (store.Touch(OLD, OTHER, _at(1), job=True, asks=False),)
    fix = _sub(store.ELSEWHERE, 2, reviews=False)
    assert _work(fix, asks=False, touches=beside).lost_at is None
    late = _sub(store.ELSEWHERE, 21, reviews=False)  # the time of the next session to go on with it was over
    assert _work(late, asks=False, touches=beside).lost_at == _at(20)
    assert _work(fix, asks=False, touches=beside, now=121).lost_at == _at(20)


@pytest.mark.parametrize(
    ("step_", "kind", "holds"),
    [("review_1", "rerun", True), ("review_1", "fix_checks", True), ("fixing", "fix_checks", False)],
)
def test_the_step_says_whether_a_review_answers_the_lost_job(step_: str, kind: str, holds: bool) -> None:
    """Red on the old state: the job of a red check that left the review running was judged by its own kind, so the
    review that still ran answered nothing and a second one was ordered beside it."""
    order = {"kind": kind, "delivered_at": format_time(_at(0)), "session_id": str(OLD)}
    touches = store._given({"repo": "o/r", "number": 1, "step": step_, "order": order})
    item = _sub(None, 10)
    assert item.subagent is not None
    working = store.Working([item], store.Touches(touches, {HELPER: item.subagent}), _at(60))
    lost_at = store.work_on(working, PULL, (NEW, "idle", None, _at(8)), _at(5)).lost_at
    assert lost_at == (None if holds else _at(20))


def test_a_lost_job_that_writes_the_head_waits_for_a_check_run() -> None:
    """Red on the old state: the job came again although the result of its checks was on its way."""
    conflict = led(mergeable="conflict", helpers_read=True, lost=True, checking=True)
    given = delivered(step(replace(conflict, lost=False), State()))
    assert order_of(step(conflict, given, 20 * MINUTE)).id == order_of(given).id
    assert order_of(step(replace(conflict, checking=False), given, 20 * MINUTE)).reoffered == 1
    assert order_of(step(conflict, given, machine.CHECKS_WAIT + MINUTE)).reoffered == 1  # not without an end
    # without any main session left nobody else reads the result, and a review needs none
    assert order_of(step(replace(conflict, lost=False, gone=True), given, 20 * MINUTE)).reoffered == 1
    review = led(helpers_read=True, lost=True, checking=True)
    assert order_of(step(review, delivered(step(led(), State())), 20 * MINUTE)).reoffered == 1


def test_the_list_shows_the_check_run_a_lost_job_waits_for() -> None:
    delivered_at = shown.ago(minutes=50)
    around = nextstep.Around(checking=True, lost=shown.ago(minutes=25))
    found = nextstep.derive(
        nextstep.Pull(shown.HEAD), shown.job("fix_review", delivered_at), None, shown.NOW, around=around
    )
    assert (found.kind, found.step, found.until) == (
        "waiting",
        machine.CHECKS_PENDING,
        delivered_at + machine.CHECKS_WAIT,
    )


def test_the_machine_offers_a_lost_job_again_whatever_else_runs() -> None:
    busy = led(helpers_read=True, helper_busy_since=NOW, helper_quiet_since=NOW, operating=True, turn_ended=False)
    given = delivered(step(led(), State()))
    later = 20 * MINUTE
    assert order_of(step(busy, given, later)).id == order_of(given).id
    lost = replace(busy, lost=True)
    again = step(lost, given, later)
    assert (order_of(again).kind, order_of(again).reoffered, order_of(again).delivered_at) == ("review_1", 1, None)
    assert again.tries == given.tries  # no review failed
    # offered often enough: the run counts as ended without a result, which is a try, once the turn is over
    often = replace(given, order=replace(order_of(given), reoffered=machine.REOFFERS))
    tried = step(replace(lost, turn_ended=True), often, later)
    assert (order_of(tried).kind, order_of(tried).delivered_at, tried.tries) == ("review_1", None, 2)


def test_a_lost_conflict_job_comes_again_only_while_the_conflict_stands() -> None:
    conflict = led(mergeable="conflict", helpers_read=True, may_work=True)
    given = delivered(step(conflict, State()))
    assert order_of(step(conflict, given, 20 * MINUTE)).id == order_of(given).id
    again = order_of(step(replace(conflict, lost=True), given, 20 * MINUTE))
    assert (again.kind, again.reoffered) == ("conflict", 1)
    over = step(led(helpers_read=True, lost=True), given, 20 * MINUTE)
    assert over.step != machine.CONFLICT


@pytest.mark.parametrize("kind", ["review_1", "conflict"])
def test_the_list_shows_when_a_lost_job_comes_again(kind: str) -> None:
    """The time of `store.Work.lost_at`. Red on the old state: a review job named the end of its four hours."""
    kept = shown.job(kind, shown.ago(minutes=50))
    old = shown.session(state="failed", moved=shown.ago(minutes=48))
    new = shown.session(
        shown.SUB, created_at=shown.ago(minutes=45), worked=shown.ago(minutes=40), moved=shown.ago(minutes=30)
    )
    task = nextstep.Task(kept, {}).with_work([], {one.id: one for one in (old, new)}, [], [], shown.NOW)
    state = nextstep.Kept(kept)
    around = task.counted(state, store.key_of(shown.REPO, 7), task.lives(), (False, None))
    assert (around.live, around.lost) == (None, shown.ago(minutes=25))
    found = nextstep.derive(nextstep.Pull(shown.HEAD), kept, None, shown.NOW, around=around)
    assert (found.kind, found.step, found.until) == ("idle", kind, shown.ago(minutes=25))
    kept["order"]["reoffered"] = machine.REOFFERS  # a review counts as ended then, a conflict waits its growing time
    often = nextstep.derive(nextstep.Pull(shown.HEAD), kept, None, shown.NOW, around=around)
    assert often.until == shown.ago(minutes=25 if kind == "review_1" else 15)
