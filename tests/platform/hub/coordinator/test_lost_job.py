"""U-HUB-coordinator, a delivered job whose session another main session took the place of (ADR-4700 point 10;
`store._lost`, `machine._interrupted`, `nextstep.Around.lost`)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automerge import review_columns
from agent_hub.coordinator import machine, nextstep, store
from agent_hub.coordinator.machine import State
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.pulls import shown as stored
from tests.platform.hub.coordinator import test_nextstep as shown
from tests.platform.hub.coordinator.test_coordinator import (
    NUMBER,
    _checks,
    _driver,
    _ended,
    _helper,
    _jobs,
    _now,
    _on,
    _post,
    _pull,
    _review,
    _session,
    _sweep,
    _turn,
)
from tests.platform.hub.coordinator.test_leads import _test_run, _two_pulls, _wrote
from tests.platform.hub.coordinator.test_leads_machine import led, order_of
from tests.platform.hub.coordinator.test_machine import NOW, clean, delivered, step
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
def test_a_review_costs_no_try_while_the_next_session_may_go_on_with_it(ops: Ops) -> None:
    """The next session pushed the newest pull request, so none of its changes counts for the older one. Red on the old
    state: 15 minutes after the delivery the review of the older one counted as ended, which cost a try, although the
    job counts as lost only 15 minutes after the first turn of that session."""
    task, session, now = _crashed(ops)
    [(repo,)] = ops.desk.rows("SELECT DISTINCT repo_id FROM hub.core_pull")
    _wrote(ops, task, session, str(repo), number=NUMBER + 1, at=now + 5 * MINUTE)

    def older() -> dict[str, Any]:
        [state] = _driver(ops, task)["others"].values()
        assert state["number"] == NUMBER
        return dict(state)

    before = older()
    _sweep(ops, now + 17 * MINUTE)
    assert (older()["order"]["id"], older()["tries"]) == (before["order"]["id"], 1)
    _sweep(ops, now + 21 * MINUTE)
    again = older()
    assert (again["order"]["kind"], again["order"]["reoffered"], again["tries"]) == ("review_1", 1, 1)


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
    second: bool = False,
    reviewed: int | None = None,
) -> store.Work:
    """The work on `PULL`, whose job `OLD` got at minute 0, at minute `now`: `main` the newest main session, its state
    and its newest change, `worked` when it first worked; `second` the job waits for Review 2, `reviewed` when the
    result of Review 1 came."""
    subagents = {item.session: item.subagent for item in items if item.session and item.subagent}
    job = store.Touch(OLD, PULL, _at(0), job=True, asks=asks, second=second)
    working = store.Working(list(items), store.Touches([job, *touches], subagents), _at(now))
    newest = (main[0], main[1], None, _at(main[2]))
    result = None if reviewed is None else _at(reviewed)
    return store.work_on(working, PULL, newest, None if worked is None else _at(worked), result)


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
    """Red on the old state: of two jobs of one prompt neither had a fix, so both came again beside it. One created
    after the first 15 minutes of the next session held nothing, although ADR-4700 point 11 names two hours: such a job
    still stands then, held by a first fix, or the session was away."""
    beside = (store.Touch(OLD, OTHER, _at(1), job=True, asks=False),)
    fix = _sub(store.ELSEWHERE, 2, reviews=False)
    assert _work(fix, asks=False, touches=beside).lost_at is None
    late = _sub(store.ELSEWHERE, 21, reviews=False)
    assert _work(late, asks=False, touches=beside).lost_at is None
    ended = _sub(store.ELSEWHERE, 21, reviews=False, ended=50)
    assert _work(ended, asks=False, touches=beside).lost_at == _at(65)
    for one in (fix, late, ended):
        assert _work(one, asks=False, touches=beside, now=120).lost_at != _at(20)
        assert _work(one, asks=False, touches=beside, now=121).lost_at == _at(20)
    # a job that waits for a review is none of them
    assert _work(late, touches=beside).lost_at == _at(20)


def test_a_review_1_that_runs_on_after_its_result_holds_no_lost_review_2() -> None:
    """Red on the old state: the lost Review 2 waited its four hours for the subagent of the Review 1 before it."""
    first = replace(_sub(PULL, -30), session=UUID(int=4))
    for reviewed in (-30, -5):  # created with the result at the latest
        assert _work(first, second=True, reviewed=reviewed).lost_at == _at(20)
    assert _work(replace(first, began=_at(1), kind="test.run"), second=True, reviewed=-5).lost_at == _at(20)
    # a review created after the result may be the lost Review 2, whether the hub ties it to the pull request or not
    for later in (_sub(PULL, 1), _sub(None, 1)):
        assert _work(first, later, second=True, reviewed=-5).lost_at is None
    assert _work(first, second=True).lost_at is None  # no result of Review 1 tells them apart
    assert _work(first, reviewed=-5).lost_at is None  # a lost Review 1


@pytest.mark.parametrize(
    ("step_", "kind", "second"),
    [
        ("review_2", "review_2", True),
        ("review_2", "rerun", True),
        ("fixing", "review_2", True),
        ("review_1", "review_1", False),
        ("fixing", "fix_checks", False),
    ],
)
def test_the_kept_state_says_which_review_its_job_waits_for(step_: str, kind: str, second: bool) -> None:
    order = {"kind": kind, "delivered_at": format_time(_at(0)), "session_id": str(OLD)}
    [touch] = store._given({"repo": "o/r", "number": 1, "step": step_, "order": order})
    assert touch.second is second


@pytest.mark.usefixtures("leads")
@pytest.mark.parametrize("tests", [False, True], ids=["alone", "with its test run"])
def test_a_lost_review_2_comes_again_beside_the_review_1_that_runs_on(ops: Ops, tests: bool) -> None:
    """From the stored rows, by the machine and by the list of the open pull requests. Red on the old state: the list
    showed the Review 1 left over, or its test run, as the Review 2 that runs, and the job did not come again."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    reviewer = _helper(ops, session, now - 10 * MINUTE)
    _wrote(ops, task, reviewer, repo, number=NUMBER, at=now - 9 * MINUTE, role="read")
    if tests:
        ops.desk.execute(
            "UPDATE hub.session h SET device_id = m.device_id FROM hub.session m WHERE m.id = %s AND h.id = %s",
            *(session, reviewer),
        )
        _test_run(ops, reviewer, now - 5 * MINUTE)
    _review(ops, repo, 1, "no_defect", comment=None, at=now - MINUTE, record=(task, reviewer))
    _checks(ops, repo, "success", built=now)
    _session(ops, session, "idle")
    _sweep(ops, now)
    [job] = _jobs(ops)
    given = _driver(ops, task)["order"]
    assert given["kind"] == "review_2"
    assert _post(ops, job["id"], session).status_code == 200
    _turn(ops, session)
    _ended(ops, session, "failed", now + 2 * MINUTE)
    after = _successor(ops, session, now + 3 * MINUTE, "working")  # its first turn began a minute later
    _ended(ops, after, "idle", now + 6 * MINUTE)
    at = now + 18 * MINUTE
    _checks(ops, repo, "success", built=at)
    _sweep(ops, at)
    assert _driver(ops, task)["order"]["id"] == given["id"]
    [(ident,)] = ops.desk.rows("SELECT id FROM hub.core_pull WHERE repo_id = %s", repo)
    with transaction(ops.hub.pool) as connection:
        assert nextstep._reviewed(connection, [ident]) == {ident: now - MINUTE}
        assert nextstep._reviewed(connection, []) == {}
        work = nextstep.read(connection, stored.facts(connection, [ident], records=True), at)[ident].work
    assert (work["kind"], work["step"], work["until"]) == ("idle", "review_2", format_time(now + 19 * MINUTE))
    _sweep(ops, now + 20 * MINUTE)
    again = _driver(ops, task)["order"]
    assert (again["kind"], again["reoffered"], again.get("delivered_at")) == ("review_2", 1, None)


def test_the_operations_of_a_review_1_left_over_hold_only_a_job_its_session_has() -> None:
    """The machine counts them for a delivered Review 2 (`machine.Facts.operating`), but not for a lost one."""
    kept, key = shown.job("review_2", shown.ago(minutes=50)), store.key_of(shown.REPO, 7)
    created, worked = shown.ago(minutes=90), shown.ago(minutes=89)
    first = shown.session(shown.REVIEW, "working", main=False, reviews=True, created_at=created, worked=worked)
    later = shown.session(shown.SUB, created_at=shown.ago(minutes=45), worked=shown.ago(minutes=40))
    began = shown.ago(minutes=70)
    run = (shown.REVIEW, began, None, "test.run", shown.OP, began)
    read: list[nextstep.Link] = [(shown.REVIEW, shown.REPO, 7, shown.ago(minutes=80))]
    for mains, left in (
        ([shown.session()], [nextstep.TEST_RUN]),
        ([shown.session(state="failed"), later], []),
    ):
        sessions = {one.id: one for one in (*mains, first)}
        task = nextstep.Task(kept, {}).with_work([run], sessions, [], read, shown.NOW)
        works = task.since_review_1(key, task.lives(), shown.ago(minutes=60))
        assert [live.by for _pull, live, _reviewer in works] == left
    assert nextstep.Task(kept, {}).since_review_1(key, [], shown.NOW) == []


def test_the_list_reads_the_result_of_review_1_from_the_source_that_counts(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A review comment while `records_decide` is off, a review record while it is on; only Review 1, and the newest."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _review(ops, repo, 1, "defects", comment=501, at=now - 9 * MINUTE)
    _review(ops, repo, 1, "no_defect", comment=502, at=now - 8 * MINUTE)
    _review(ops, repo, 2, "no_defect", comment=503, at=now - 7 * MINUTE)
    _review(ops, repo, 1, "no_defect", comment=504, at=now - 2 * MINUTE, head="b" * 40)
    _review(ops, repo, 1, "no_defect", comment=None, at=now - 6 * MINUTE, record=(task, session))
    [(ident,)] = ops.desk.rows("SELECT id FROM hub.core_pull WHERE repo_id = %s", repo)
    for records, minutes in ((False, 8), (True, 6)):
        monkeypatch.setattr(review_columns, "_BOUND", [records])
        with transaction(ops.hub.pool) as connection:
            assert nextstep._reviewed(connection, [ident]) == {ident: now - minutes * MINUTE}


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


def test_nothing_else_orders_a_job_again_before_it_counts_as_lost() -> None:
    """Red on the old state: a job nobody worked on came again 15 minutes after its delivery (`machine._idle`,
    `machine._run_ended`), although the next session had its first 15 minutes still."""
    until = NOW + 25 * MINUTE
    for change in ({}, {"mergeable": "conflict"}):
        found = led(helpers_read=True, **change)
        given = delivered(step(found, State()))
        grace = replace(found, lost_at=until)
        kept = step(grace, given, 16 * MINUTE)
        assert (order_of(kept).id, kept.tries) == (order_of(given).id, given.tries)
        again = step(replace(grace, lost=True), given, 26 * MINUTE)
        assert (order_of(again).reoffered, order_of(again).rested, again.tries) == (1, 0, given.tries)
    # a fix offered often enough is not offered for its loss any more: its growing time decides, as the list shows
    often = replace(given, order=replace(order_of(given), reoffered=machine.REOFFERS))
    assert order_of(step(grace, often, 16 * MINUTE)).rested == 1


def test_the_wait_for_a_lost_review_ends_with_its_loss() -> None:
    """The end `machine._review` keeps to (`machine._job_ends`). Red on the old state: an operation of the task made it
    the end of the four hours."""
    given = delivered(step(led(), State()))
    busy = led(helpers_read=True, operating=True)
    for found, end in (
        (busy, NOW + machine.REVIEW_WAIT),
        (replace(busy, lost=True, lost_at=NOW - MINUTE), NOW),
        (replace(busy, lost_at=NOW + 25 * MINUTE), NOW + 25 * MINUTE),
        (replace(busy, lost_at=NOW + 2 * machine.REVIEW_WAIT), NOW + machine.REVIEW_WAIT),
    ):
        assert machine._job_ends(found, given, 1, NOW) == [end]


@pytest.mark.parametrize("end", ["lost", "gone"])
def test_a_lost_rerun_asks_for_no_retry_that_has_shown(end: str) -> None:
    """Red on the old state: the job came again for both runs whatever their newest attempt said, and one offered while
    the checks were not known stayed also once they had passed."""
    named, over = ((5, 1), (6, 1)), 20 * MINUTE
    red = led(review1=clean(1), review2=clean(2), ci="failure", rerun=named, helpers_read=True)
    given = delivered(step(red, State()))
    assert order_of(given).kind == "rerun"
    ended: dict[str, Any] = {end: True}
    red = replace(red, **ended)
    passed, failed = replace(red, ci="success", rerun=()), replace(red, rerun=((5, 2),))
    for found, runs in ((red, named), (replace(red, rerun=((6, 1),)), ((6, 1),))):
        order = order_of(step(found, given, over))
        assert (order.kind, order.reoffered, order.runs) == ("rerun", 1, runs)  # not retried yet
    assert order_of(step(passed, given, over)).kind == "closing"
    assert order_of(step(failed, given, over)).kind == "fix_checks"
    # nobody knows the checks: the job is offered, and ends with the result before a session got it
    offered = step(replace(red, ci="pending", rerun=()), given, over)
    assert (order_of(offered).kind, order_of(offered).delivered_at, order_of(offered).runs) == ("rerun", None, named)
    assert order_of(step(red, offered, over + MINUTE)).id == order_of(offered).id
    assert order_of(step(passed, offered, over + MINUTE)).kind == "closing"
    fixed = step(failed, offered, over + MINUTE)
    assert (order_of(fixed).kind, fixed.reran) == ("fix_checks", named)  # the head had its one retry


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
