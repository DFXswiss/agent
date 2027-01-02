"""U-HUB-coordinator, a delivered job whose session another main session took the place of (ADR-4700 point 10;
`store._lost`, `machine._interrupted`, `nextstep.Around.lost`)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automerge import hubfacts, review_columns
from agent_hub.coordinator import machine, nextstep, store
from agent_hub.coordinator.machine import State
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.notices import coordinator as notices
from agent_hub.pulls import shown as stored
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.coordinator import test_nextstep as shown
from tests.platform.hub.coordinator.test_coordinator import (
    NUMBER,
    _checks,
    _driver,
    _ended,
    _helper,
    _hinted,
    _jobs,
    _now,
    _on,
    _post,
    _pull,
    _review,
    _session,
    _state,
    _sweep,
    _turn,
)
from tests.platform.hub.coordinator.test_leads import _test_run, _two_pulls, _wrote
from tests.platform.hub.coordinator.test_leads_machine import led, order_of
from tests.platform.hub.coordinator.test_machine import HEAD, LIGHT, NOW, REPO, clean, delivered, step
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
    switches = ops.hub.app.state.hub.config.features
    with transaction(ops.hub.pool) as connection:
        found = store.facts(connection, UUID(task), switches, now + 60 * MINUTE, leads=True)
    assert found is not None
    assert (found[0].starting, found[0].lost, found[0].lost_at) == (True, False, None)


@pytest.mark.usefixtures("leads")
def test_a_start_that_never_ends_holds_the_job_of_its_own_pull_request_no_longer(ops: Ops) -> None:
    """The task's last job was for the same pull request, so the hub ties the next session to it. Red on the old state:
    its turn counted as one that runs, and the job never came again."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    _sweep(ops, now)
    [job] = _jobs(ops)
    given = _driver(ops, task)["order"]
    assert given["kind"] == "review_1"
    assert _post(ops, job["id"], session).status_code == 200
    _turn(ops, session)
    _ended(ops, session, "failed", now + 2 * MINUTE)
    _successor(ops, session, now + 3 * MINUTE, "requested")
    within = now + machine.REVIEW_WAIT - 5 * MINUTE
    _checks(ops, repo, "success", built=within)
    _sweep(ops, within)
    assert _driver(ops, task)["order"]["id"] == given["id"]
    with transaction(ops.hub.pool) as connection:
        found = store.facts(connection, UUID(task), ops.hub.app.state.hub.config.features, within, leads=True)
    assert found is not None
    assert (found[0].starting, found[0].turn_ended, found[0].lost_at) == (True, True, None)
    after = now + machine.REVIEW_WAIT + 5 * MINUTE
    _checks(ops, repo, "success", built=after)
    _sweep(ops, after)
    again = _driver(ops, task)["order"]
    assert (again["kind"], again.get("delivered_at"), again["id"] != given["id"]) == ("review_1", None, True)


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
    # 15 minutes after its end, but never past those two hours: then it holds nothing. Red on the old state: minute 130
    last = _sub(store.ELSEWHERE, 21, reviews=False, ended=115)
    assert _work(last, asks=False, touches=beside, now=118).lost_at == _at(120)
    assert _work(last, asks=False, touches=beside, now=121).lost


def test_the_list_shows_the_end_of_those_two_hours() -> None:
    """Red on the old state: 15 minutes after the end of the fix, although the machine orders the job again earlier."""
    delivered_at = shown.ago(minutes=118)
    kept = shown.job("fix_review", delivered_at)
    other = {**shown.job("fix_review", shown.ago(minutes=117)), "number": 8}
    old = shown.session(state="failed", moved=shown.ago(minutes=116))
    new = shown.session(
        shown.SUB, created_at=shown.ago(minutes=115), worked=shown.ago(minutes=113), moved=shown.ago(minutes=90)
    )
    fix = shown.session(shown.REVIEW, main=False, created_at=shown.ago(minutes=97), moved=shown.ago(minutes=3))
    task = nextstep.Task(kept, {store.key_of(shown.REPO, 8): other})
    task = task.with_work([], {one.id: one for one in (old, new, fix)}, [], [], shown.NOW)
    around = task.counted(nextstep.Kept(kept), store.key_of(shown.REPO, 7), task.lives(), (False, None))
    found = nextstep.derive(nextstep.Pull(shown.HEAD), kept, None, shown.NOW, around=around)
    assert (found.kind, found.step, found.until) == ("idle", "fix_review", delivered_at + machine.FIX_WAIT)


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
    # a fix offered often enough is not offered for its loss any more: its growing time decides, but not before that
    # either. Red on the old state: it was ordered a second time beside the session that may go on with it
    often = replace(given, order=replace(order_of(given), reoffered=machine.REOFFERS))
    assert order_of(step(grace, often, 16 * MINUTE)).id == order_of(given).id
    again = step(replace(grace, lost=True), often, 26 * MINUTE)
    assert (order_of(again).reoffered, order_of(again).rested) == (machine.REOFFERS, 1)


def test_a_question_is_left_to_the_next_session_as_well() -> None:
    """Only its growing time orders the job `ask` again (`machine._rested`). Red on the old state: it did so 15 minutes
    after the delivery, while the next session had its first 15 minutes still."""
    order = machine.Order(id=OLD, kind="ask", head=HEAD, at=NOW, reason="no_push", delivered_at=NOW, leads=True)
    asked = State(step="asked", repo=REPO, number=7, head=HEAD, since=NOW, order=order)
    grace = led(helpers_read=True, lost_at=NOW + 25 * MINUTE)
    assert order_of(step(grace, asked, 16 * MINUTE)).id == OLD
    assert order_of(step(replace(grace, lost=True), asked, 26 * MINUTE)).rested == 1


@pytest.mark.parametrize("asks", [True, False], ids=["review", "conflict"])
def test_a_job_is_left_to_a_session_that_still_starts(asks: bool) -> None:
    """The task's last job was for another pull request, so the hub ties the next session there. Red on the old state:
    the job came again 15 minutes after its delivery, for a review as a try, when the start took longer."""
    last = (store.Touch(OLD, OTHER, _at(20), job=True),)
    work = _work(asks=asks, main=(NEW, "requested", 25), worked=None, touches=last)
    assert (work.starting, work.lost, work.lost_at) == (True, False, None)
    assert (work.operating, work.may_work) == (False, False)  # nothing else holds the job
    found = led(helpers_read=True, starting=work.starting, mergeable="clean" if asks else "conflict")
    given = delivered(step(found, State()))
    for minutes in (16, 200):
        kept = step(found, given, minutes * MINUTE)
        assert (order_of(kept).id, kept.tries) == (order_of(given).id, given.tries)
    longest = machine.REVIEW_WAIT if asks else machine.CHECKS_WAIT
    assert order_of(step(found, given, longest + MINUTE)).id != order_of(given).id  # not without an end
    if asks:
        assert machine._job_ends(found, given, 1, NOW) == [NOW + machine.REVIEW_WAIT]
    # once it began it has its first 15 minutes, and a session that got the job itself takes no other one's place
    began = _work(asks=asks, main=(NEW, "working", 40), worked=40, touches=last, now=50)
    assert (began.starting, began.lost_at) == (False, _at(55))
    assert not _work(asks=asks, main=(OLD, "requested", 25), worked=None, touches=last).starting


def test_the_list_shows_the_start_a_job_is_left_to() -> None:
    """As the machine counts it. Red on the old state: an idle job whose time had run out."""
    delivered_at = shown.ago(minutes=50)
    kept = shown.job("conflict", delivered_at)
    other = {**shown.job("conflict", shown.ago(minutes=30)), "number": 8}
    old = shown.session(state="failed", moved=shown.ago(minutes=25))
    new = shown.session(shown.SUB, "requested", created_at=shown.ago(minutes=24))
    task = nextstep.Task(kept, {store.key_of(shown.REPO, 8): other})
    task = task.with_work([], {one.id: one for one in (old, new)}, [], [], shown.NOW)
    around = task.counted(nextstep.Kept(kept), store.key_of(shown.REPO, 7), task.lives(), (False, None))
    found = nextstep.derive(nextstep.Pull(shown.HEAD), kept, None, shown.NOW, around=around)
    assert (found.kind, found.step, found.by, found.id) == ("waiting", "work_running", nextstep.SESSION, shown.SUB)
    assert found.until == delivered_at + machine.CHECKS_WAIT


def test_the_list_leaves_a_job_offered_often_enough_until_it_counts_as_lost() -> None:
    """Red on the old state: it named 15 minutes after the delivery, when the machine orders nothing any more."""
    kept, lost_at = shown.job("conflict", shown.ago(minutes=16)), shown.NOW + 9 * MINUTE
    kept["order"]["reoffered"] = machine.REOFFERS
    around = nextstep.Around(lost=lost_at)
    found = nextstep.derive(nextstep.Pull(shown.HEAD), kept, None, shown.NOW, around=around)
    assert (found.kind, found.step, found.until) == ("idle", "conflict", lost_at)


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
    # an offered job ends with the result before a session got it
    offered = step(red, given, over)
    assert (order_of(offered).kind, order_of(offered).delivered_at, order_of(offered).runs) == ("rerun", None, named)
    unread = replace(red, rerun=(), rerun_unread=True)
    for found in (red, unread, replace(red, ci="pending", rerun=())):
        assert order_of(step(found, offered, over + MINUTE)).id == order_of(offered).id
    assert order_of(step(passed, offered, over + MINUTE)).kind == "closing"
    fixed = step(failed, offered, over + MINUTE)
    assert (order_of(fixed).kind, fixed.reran) == ("fix_checks", named)  # the head had its one retry


@pytest.mark.parametrize("end", ["lost", "gone"])
def test_a_lost_rerun_never_starts_a_third_attempt(end: str) -> None:
    """GitHub starts the newest attempt once more, whatever attempt the job names. Red on the old state: the second
    attempt failed beside a red status, so the triage named no run, and the job came again for the first attempt."""
    red, given = _rerun_given()
    ended: dict[str, Any] = {end: True}
    red, over = replace(red, **ended), 20 * MINUTE
    beside = replace(red, rerun=())  # the triage read it: no run of this head is started again
    offered = step(red, given, over)
    assert (order_of(offered).kind, order_of(offered).reoffered) == ("rerun", 1)
    for before in (given, offered):
        fixed = step(beside, before, over + MINUTE)
        assert (order_of(fixed).kind, fixed.reran) == ("fix_checks", ((5, 1), (6, 1)))


@pytest.mark.parametrize("end", ["lost", "gone"])
@pytest.mark.parametrize("unknown", [{"rerun_unread": True}, {"ci": "pending"}], ids=["unread triage", "stale facts"])
def test_a_lost_rerun_waits_while_nobody_knows_the_red_attempts(end: str, unknown: dict[str, Any]) -> None:
    """Neither the job nor another one in its place. Red on the old state: the job came again at once, also when its
    second attempt had failed meanwhile."""
    red, given = _rerun_given()
    ended: dict[str, Any] = {end: True}
    red = replace(red, **ended)
    unproven = replace(red, rerun=(), **unknown)
    held = step(unproven, given, 20 * MINUTE)
    assert (order_of(held).id, held.step, held.wait_reason) == (order_of(given).id, "rerun", machine.RERUN_PENDING)
    assert held.wait_until == NOW + machine.CHECKS_WAIT
    again = order_of(step(red, held, 25 * MINUTE))
    assert (again.kind, again.reoffered, again.runs) == ("rerun", 1, ((5, 1), (6, 1)))
    assert order_of(step(replace(red, rerun=((5, 2),)), held, 25 * MINUTE)).kind == "fix_checks"
    late = step(unproven, held, machine.CHECKS_WAIT + MINUTE)
    assert late.step != "rerun"  # the longest wait ends it


PENDING: dict[str, Any] = {"ci": "pending", "rerun": (), "wait": (machine.CHECKS_PENDING, None, ())}
HELD: dict[str, Any] = {**PENDING, "wait": (machine.CHECKS_HELD, None, ())}


@pytest.mark.parametrize("end", ["lost", "gone"])
def test_a_lost_rerun_is_held_before_review_1_while_the_checks_are_pending(end: str) -> None:
    """Red on the old state: Review 1 was ordered in its place, and the retry never came."""
    red, given = _rerun_given(review1=None, review2=None)
    ended: dict[str, Any] = {end: True}
    red = replace(red, **ended)
    pending = replace(red, **PENDING)
    held = step(pending, given, 20 * MINUTE)
    assert (order_of(held).id, held.step, held.wait_reason) == (order_of(given).id, "rerun", machine.RERUN_PENDING)
    assert (held.wait_until, State.of(held.json(NOW))) == (NOW + machine.CHECKS_WAIT, held)
    again = order_of(step(red, held, 25 * MINUTE))
    assert (again.kind, again.reoffered, again.runs) == ("rerun", 1, ((5, 1), (6, 1)))
    late = step(pending, held, machine.CHECKS_WAIT + MINUTE)
    assert order_of(late).kind == "review_1"  # the longest wait ends it


def test_a_rerun_is_left_to_the_next_session_before_review_1() -> None:
    """Red on the old state: Review 1 took the place of the job within the first 15 minutes of that session."""
    red, given = _rerun_given(review1=None, review2=None)
    pending = replace(red, **PENDING)
    for found, until in (
        (replace(pending, lost_at=NOW + 25 * MINUTE), NOW + 25 * MINUTE),
        (replace(pending, starting=True), NOW + machine.CHECKS_WAIT),
    ):
        kept = step(found, given, 16 * MINUTE)
        assert (order_of(kept).id, kept.step, kept.wait_until) == (order_of(given).id, "rerun", until)


@pytest.mark.parametrize("end", ["lost", "gone"])
def test_the_checks_of_a_held_rerun_get_no_second_six_hours(end: str) -> None:
    """Red on the old state: the step `checks` began its own six hours after those of the job."""
    red, given = _rerun_given()
    ended: dict[str, Any] = {end: True}
    pending = replace(red, **PENDING, **ended)
    held = step(pending, given, 20 * MINUTE)
    assert held.checks_since == NOW  # the delivery of the job
    late = order_of(step(pending, held, machine.CHECKS_WAIT + MINUTE))
    assert (late.kind, late.reason) == ("ask", machine.CHECKS_REASON)
    # checks nothing makes green by itself keep their shorter wait. Red on the old state: six hours as well
    stuck = step(replace(pending, **HELD), held, 30 * MINUTE)
    assert (stuck.step, stuck.stuck_since) == ("checks", NOW + 30 * MINUTE)
    asked = order_of(step(replace(pending, **HELD), stuck, 30 * MINUTE + machine.LIGHT_WAIT + MINUTE))
    assert (asked.kind, asked.reason) == ("ask", machine.CHECKS_REASON)


@pytest.mark.parametrize("end", ["lost", "gone"])
def test_what_brings_a_new_head_goes_before_a_held_rerun(end: str) -> None:
    """The retry of a head that is replaced anyway is worth no wait."""
    red, given = _rerun_given(review1=None, review2=None)
    ended: dict[str, Any] = {end: True}
    pending = replace(red, **PENDING, **ended)
    held = step(pending, given, 20 * MINUTE)
    defects = machine.Review(machine.DEFECTS, 51, NOW)
    for found, kind in (
        (replace(pending, mergeable="conflict"), "conflict"),
        (replace(pending, review1=defects), "fix_review"),
        (replace(pending, unfit=True), "ask"),
    ):
        assert order_of(step(found, held, 25 * MINUTE)).kind == kind


def test_a_lost_retry_that_never_ran_comes_again_after_held_checks() -> None:
    """Red on the old state: checks that were held during the first 15 minutes of the next session moved the head to
    `checks`, and `fix_checks` took the place of the retry once the same attempt was red again."""
    red, given = _rerun_given()
    grace = replace(red, lost_at=NOW + 25 * MINUTE)
    waiting = step(replace(grace, **HELD), given, 16 * MINUTE)
    assert (waiting.step, order_of(waiting).id) == ("checks", order_of(given).id)
    left = step(grace, waiting, 18 * MINUTE)
    assert (order_of(left).id, left.wait_until) == (order_of(given).id, NOW + 25 * MINUTE)
    lost = replace(grace, lost=True)
    again = step(lost, left, 26 * MINUTE)
    order = order_of(again)
    assert (again.step, order.kind, order.reoffered, order.runs) == ("rerun", "rerun", 1, ((5, 1), (6, 1)))
    # hidden until facts from after the offer prove that
    assert (order.delivered_at, again.rounds, again.wait_reason) == (None, given.rounds, machine.RERUN_PENDING)
    assert State.of(again.json(NOW)) == again
    # a check run that goes on holds it, as in its own step, and a retry that ran is not repeated
    held = step(replace(lost, checking=True), left, 26 * MINUTE)
    assert (order_of(held).id, held.wait_until) == (order_of(given).id, NOW + machine.CHECKS_WAIT)
    assert order_of(step(replace(lost, rerun=((5, 2),)), left, 26 * MINUTE)).kind == "fix_checks"
    often = replace(left, order=replace(order_of(left), reoffered=machine.REOFFERS))
    assert order_of(step(lost, often, 26 * MINUTE)).kind == "fix_checks"


def test_a_lost_retry_comes_again_also_from_the_review_it_left_running() -> None:
    """The head went back to the wait for its Review 1. Red on the old state: `fix_checks` ended that review."""
    found = led(light=LIGHT, branch="feature", helpers_read=True)
    red = replace(found, ci="failure", rerun=((5, 1),))
    given = delivered(step(red, delivered(step(found, State())), 5 * MINUTE))
    assert (order_of(given).kind, given.running) == ("rerun", 1)
    grace = replace(red, lost_at=NOW + 25 * MINUTE)
    back = step(replace(grace, **HELD), given, 16 * MINUTE)
    assert (back.step, order_of(back).id) == ("review_1", order_of(given).id)
    again = step(replace(grace, lost=True), back, 26 * MINUTE)
    assert (again.step, order_of(again).kind, order_of(again).reoffered) == ("rerun", "rerun", 1)
    assert (order_of(again).run, again.running, again.tries) == (1, 1, given.tries)


def _rerun_given(**changes: Any) -> tuple[machine.Facts, State]:
    """A red head of two runs after both reviews, and its state with the delivered job `rerun` for them; `changes` of
    its facts."""
    red = led(review1=clean(1), review2=clean(2), ci="failure", rerun=((5, 1), (6, 1)), helpers_read=True)
    red = replace(red, **changes)
    return red, delivered(step(red, State()))


def test_a_rerun_is_left_to_the_next_session_before_a_fix_takes_its_place() -> None:
    """Red on the old state: `fix_checks` came 15 minutes after the delivery, and the retry never ran."""
    red, given = _rerun_given()
    grace = replace(red, lost_at=NOW + 25 * MINUTE)
    unread = replace(grace, rerun=(), rerun_unread=True)
    for found in (grace, unread, replace(grace, ci="pending", rerun=())):  # also while nobody knows the red attempts
        kept = step(found, given, 16 * MINUTE)
        assert (order_of(kept).id, kept.wait_reason) == (order_of(given).id, machine.RERUN_PENDING)
        assert kept.wait_until == NOW + 25 * MINUTE
    lost = replace(grace, lost=True)
    again = order_of(step(lost, given, 26 * MINUTE))
    assert (again.kind, again.reoffered) == ("rerun", 1)
    assert order_of(step(replace(grace, rerun=((5, 2),)), given, 16 * MINUTE)).kind == "fix_checks"  # it ran and failed
    # a session that still starts, and a check run that holds the next offer: both with the end of the longest wait
    latest = NOW + machine.CHECKS_WAIT
    for found in (replace(red, starting=True), replace(lost, checking=True)):
        held = step(found, given, 26 * MINUTE)
        assert (order_of(held).id, held.wait_until) == (order_of(given).id, latest)
    assert order_of(step(replace(red, starting=True), given, machine.CHECKS_WAIT + MINUTE)).kind == "fix_checks"
    # offered often enough there is no next offer to wait for
    often = replace(given, order=replace(order_of(given), reoffered=machine.REOFFERS))
    assert order_of(step(replace(lost, checking=True), often, 26 * MINUTE)).kind == "fix_checks"


@pytest.mark.parametrize("first", ["failure", machine.ROWS_OPEN], ids=["a light check", "the rows"])
def test_a_job_for_a_red_head_is_left_to_the_next_session_before_one_for_the_other_cause(first: str) -> None:
    """Red on the old state: the job for the other cause came at once beside the one the next session may go on with."""
    light = led(review1=clean(1), ci="failure", helpers_read=True)
    rows = replace(light, ci=machine.ROWS_OPEN, rows_open=True)
    before, after = (light, rows) if first == "failure" else (rows, light)
    given = delivered(step(before, State()))
    reason = None if first == machine.ROWS_OPEN else machine.ROWS_OPEN
    assert (order_of(given).kind, order_of(given).reason != reason) == ("fix_checks", True)
    for found in (replace(after, lost_at=NOW + 25 * MINUTE), replace(after, starting=True)):
        for minutes in (5, 16):
            assert order_of(step(found, given, minutes * MINUTE)).id == order_of(given).id
    # not without an end, and without a successor as before
    for found, later in ((replace(after, starting=True), machine.CHECKS_WAIT + MINUTE), (after, 5 * MINUTE)):
        other = order_of(step(found, given, later))
        assert (other.kind, other.reason, other.delivered_at) == ("fix_checks", reason, None)


def test_work_of_the_task_keeps_no_lost_job_for_the_cause_that_is_over() -> None:
    """Nobody works on a job that counts as lost. Red on the old state: an operation of the task kept the job for the
    rows, which then came again although a light check was red."""
    rows = led(review1=clean(1), ci=machine.ROWS_OPEN, rows_open=True, helpers_read=True)
    given = delivered(step(rows, State()))
    red = replace(rows, ci="failure", rows_open=False, operating=True)
    assert order_of(step(red, given, 26 * MINUTE)).id == order_of(given).id
    other = order_of(step(replace(red, lost=True), given, 26 * MINUTE))
    assert (other.kind, other.reason, other.delivered_at) == ("fix_checks", None, None)


def test_a_row_refused_since_is_ordered_also_beside_a_job_left_to_the_next_session() -> None:
    """As beside a session at work: the job before does not name it, so no session knows of it."""
    red = led(review1=clean(1), ci="failure", helpers_read=True)
    given = delivered(step(red, State()))
    refused = (("suite-one", "no reason"),)
    found = replace(red, refused=refused, lost_at=NOW + 25 * MINUTE)
    order = order_of(step(found, given, 5 * MINUTE))
    assert (order.kind, order.refused, order.delivered_at) == ("fix_checks", refused, None)


@pytest.mark.parametrize("minutes", [5, 20], ids=["before the delivery bound", "after it"])
def test_a_first_rerun_whose_confirmation_was_lost_ends_with_its_result(minutes: int) -> None:
    """The session got the job and the hub's restart lost the confirmation. Red on the old state: the job was told again
    and again although its runs had passed."""
    red, _given = _rerun_given()
    first = step(red, State())
    assert (order_of(first).kind, order_of(first).delivered_at, order_of(first).reoffered) == ("rerun", None, 0)
    passed, failed = replace(red, ci="success", rerun=()), replace(red, rerun=((5, 2),))
    for found, kind in ((passed, "closing"), (failed, "fix_checks")):
        over = step(found, first, minutes * MINUTE)
        assert (order_of(over).kind, over.reran) == (kind, ((5, 1), (6, 1)))  # the head had its one retry
    unread = replace(red, rerun=(), rerun_unread=True)
    for found in (red, unread, replace(red, ci="pending", rerun=())):  # nothing proves a retry
        assert order_of(step(found, first, minutes * MINUTE)).id == order_of(first).id


@pytest.mark.parametrize("end", ["lost", "gone"])
@pytest.mark.parametrize("moved", [False, True], ids=["its own step", "another step"])
def test_a_lost_rerun_is_offered_at_once_and_hidden_until_facts_from_after_the_offer(end: str, moved: bool) -> None:
    """The session may have started the retry just before it was gone, and GitHub's events come late. Red on the old
    state: facts from before the loss still named the first attempt as red, so the next session got the job at once."""
    red, given = _rerun_given()
    if moved:
        given = step(replace(red, **HELD), given, 16 * MINUTE)
        assert given.step == "checks"
    ended: dict[str, Any] = {end: True}
    at = 20 * MINUTE
    lost = replace(red, proven_at=NOW + 18 * MINUTE, built_at=NOW + at, **ended)
    offered = step(lost, given, at)
    first = order_of(offered)
    assert (first.id != order_of(given).id, first.kind, first.reoffered, first.delivered_at) == (True, "rerun", 1, None)
    assert (machine.hidden(lost, offered), offered.step, offered.hidden_since) == (True, "rerun", NOW + at)
    assert (offered.wait_reason, offered.wait_until) == (machine.RERUN_PENDING, NOW + at + 25 * MINUTE)
    assert State.of(offered.json(NOW)) == offered
    after = replace(lost, proven_at=NOW + 21 * MINUTE)
    proven = step(after, offered, 25 * MINUTE)
    assert (order_of(proven).id, proven.hidden_since, proven.wait_reason) == (first.id, None, None)
    # what is over by facts from before the offer stays over
    for before in (lost, after):
        assert order_of(step(replace(before, rerun=((5, 2),)), offered, 25 * MINUTE)).kind == "fix_checks"
        assert order_of(step(replace(before, ci="success", rerun=()), offered, 25 * MINUTE)).kind == "closing"
    # not without an end where nobody knows the attempts: then the same job is on offer without that proof, until a pass
    # has it
    late = at + machine.CHECKS_WAIT + MINUTE
    over = step(replace(lost, **UNREAD), offered, late)
    for shown_ in (over, step(lost, over, late + 10 * MINUTE)):
        assert (order_of(shown_).id, order_of(shown_).unproven, shown_.hidden_since) == (first.id, True, None)
        assert machine.stands(order_of(shown_), "pending", (), (None, None), unread=False)  # so the device gets it
    assert not order_of(step(replace(lost, proven_at=NOW + late), over, late + MINUTE)).unproven


@pytest.mark.parametrize("end", ["lost", "gone"])
def test_a_lost_rerun_is_shown_although_github_sends_nothing_after_its_offer(end: str) -> None:
    """As at night: the facts are built again and again, and the time they prove stands still. Red on the old state:
    the job was hidden for six hours. Facts built less than 15 minutes after the offer do not show it, whatever its
    age."""
    red, given = _rerun_given()
    ended: dict[str, Any] = {end: True}
    quiet = replace(red, proven_at=NOW + 2 * MINUTE, **ended)
    kept = offered = step(replace(quiet, built_at=NOW + 20 * MINUTE), given, 20 * MINUTE)
    for built, minutes in ((20, 21), (25, 30), (34, 35), (34, 44)):
        kept = step(replace(quiet, built_at=NOW + built * MINUTE), kept, minutes * MINUTE)
        assert (order_of(kept).id, kept.hidden_since) == (order_of(offered).id, NOW + 20 * MINUTE)
        assert (kept.wait_reason, kept.wait_until) == (machine.RERUN_PENDING, NOW + 45 * MINUTE)
    # usable facts are never older than this, so the named end holds
    assert timedelta(seconds=hubfacts.MAX_AGE_S) == machine.FACTS_AGE
    later = replace(quiet, built_at=NOW + 35 * MINUTE)
    found = step(later, kept, 45 * MINUTE)
    assert (order_of(found).id, order_of(found).delivered_at) == (order_of(offered).id, None)
    assert (found.hidden_since, found.wait_reason, order_of(found).unproven) == (None, None, False)
    assert order_of(step(replace(later, rerun=((5, 2),)), kept, 45 * MINUTE)).kind == "fix_checks"


@pytest.mark.usefixtures("leads")
def test_a_lost_rerun_is_judged_by_the_time_its_facts_prove(ops: Ops) -> None:
    """From the stored rows (`hub.core_pull_facts`: `proven_at` and `built_at`), by the pass, the device's list and the
    next step. Red on the old state: facts built after the loss, but proven only until before it, gave the next session
    the first attempt again; and later, while that time stood still, the job was hidden for six hours."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))
    _session(ops, session, "idle")
    triage = {"stale": 0, "red": True, "checks": "failure", "rerun": [[77, 1]]}

    def built(at: datetime, proven: datetime) -> None:
        _checks(ops, repo, "failure", built=at, red=True, triage=triage)
        ops.desk.execute("UPDATE hub.core_pull_facts SET proven_at = %s WHERE repo_id = %s", proven, repo)

    def swept(at: datetime, proven: datetime) -> dict[str, Any]:
        built(at, proven)
        _sweep(ops, at)
        return dict(_driver(ops, task)["order"])

    def listed(at: datetime) -> set[UUID]:
        with transaction(ops.hub.pool) as connection:
            return store.rows_waited(connection, [(UUID(task), _state(ops, task))], at, triage=True)

    given = swept(now, now)
    assert given["kind"] == "rerun"
    [job] = _jobs(ops)
    assert _post(ops, job["id"], session).status_code == 200
    _turn(ops, session)
    _ended(ops, session, "failed", now + 2 * MINUTE)
    after = _successor(ops, session, now + 3 * MINUTE, "working")  # its first turn began a minute later
    _ended(ops, after, "idle", now + 6 * MINUTE)
    # the job counts as lost at minute 19, 15 minutes after that turn began: it is offered then, and hidden
    at = now + 21 * MINUTE
    again = swept(at, now + 18 * MINUTE)
    assert (again["id"] != given["id"], again["kind"], again["reoffered"]) == (True, "rerun", 1)
    assert (again.get("delivered_at"), _driver(ops, task)["wait_reason"]) == (None, machine.RERUN_PENDING)
    assert listed(at) == set()
    [(ident,)] = ops.desk.rows("SELECT id FROM hub.core_pull WHERE repo_id = %s", repo)
    with transaction(ops.hub.pool) as connection:
        work = nextstep.read(connection, stored.facts(connection, [ident], records=True), at)[ident].work
    assert (work["kind"], work["step"]) == ("waiting", machine.RERUN_PENDING)
    assert work["until"] == format_time(at + 25 * MINUTE)
    # facts built soon after the offer, but from before it, prove nothing either
    assert swept(now + 23 * MINUTE, now + 20 * MINUTE)["id"] == again["id"]
    assert (listed(now + 23 * MINUTE), _driver(ops, task)["wait_reason"]) == (set(), machine.RERUN_PENDING)
    built(now + 25 * MINUTE, now + 22 * MINUTE)
    assert listed(now + 25 * MINUTE) == {UUID(again["id"])}  # no pass ran yet
    assert swept(now + 25 * MINUTE, now + 22 * MINUTE)["id"] == again["id"]
    assert _driver(ops, task).get("hidden_since") is None
    # where GitHub sends nothing that time stands still: facts built 15 minutes after the offer prove it as well
    assert swept(now + 35 * MINUTE, now + 20 * MINUTE)["id"] == again["id"]
    assert (listed(now + 35 * MINUTE), _driver(ops, task)["wait_reason"]) == (set(), machine.RERUN_PENDING)
    assert listed(now + 37 * MINUTE) == set()  # the age of the offer alone proves nothing
    built(now + 37 * MINUTE, now + 20 * MINUTE)
    assert listed(now + 37 * MINUTE) == {UUID(again["id"])}
    assert swept(now + 37 * MINUTE, now + 20 * MINUTE)["id"] == again["id"]
    assert _driver(ops, task).get("hidden_since") is None


@pytest.mark.usefixtures("leads")
def test_the_device_is_told_of_a_lost_rerun_by_the_pass_that_shows_it(ops: Ops, published: MemoryPublisher) -> None:
    """Red before: the pass that offered the hidden job told the device, which found nothing, and the pass with the
    proof kept the ID and told nobody, so the job waited for the device's next poll."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))
    _session(ops, session, "idle")
    triage = {"stale": 0, "red": True, "checks": "failure", "rerun": [[77, 1]]}

    def told(minute: int, proven: int) -> tuple[list[str], list[str]]:
        """The devices the pass at `minute` told, with facts proven until `proven`, and the jobs listed after it."""
        at = now + minute * MINUTE
        _checks(ops, repo, "failure", built=at, red=True, triage=triage)
        ops.desk.execute(
            "UPDATE hub.core_pull_facts SET proven_at = %s WHERE repo_id = %s", now + proven * MINUTE, repo
        )
        published.clear()
        _sweep(ops, at)
        with transaction(ops.hub.pool) as connection:
            found = notices.listed(connection, UUID(str(ops.device.id)), 10, at, triage=True)
        return _hinted(published), [item["id"] for item in found]

    device = str(ops.device.id)
    first = told(0, 0)
    given = str(order_of(_state(ops, task)).id)
    assert first == ([device], [given])
    assert _post(ops, given, session).status_code == 200
    _turn(ops, session)
    _ended(ops, session, "failed", now + 2 * MINUTE)
    after = _successor(ops, session, now + 3 * MINUTE, "working")
    _ended(ops, after, "idle", now + 6 * MINUTE)
    assert told(21, 18) == ([], [])  # offered again, and hidden
    again = str(order_of(_state(ops, task)).id)
    assert again != given
    assert told(23, 20) == ([], [])
    assert told(25, 22) == ([device], [again])  # the same job, now with its proof
    assert told(26, 22) == ([], [again])  # once


@pytest.mark.parametrize("unknown", [{"rerun": (), "rerun_unread": True}, PENDING], ids=["unread", "pending"])
def test_a_rerun_offered_after_its_loss_outlives_facts_that_turn_unknown(unknown: dict[str, Any]) -> None:
    """Its session ends at 0:05, the job is lost at 0:21 with a red run proven only until 0:18, and from 0:23 on nobody
    knows the attempts. Red while the delivered job itself waited for the proof: after 6:05 `fix_checks` or the question
    to the person took the place of the head's one retry."""
    red, given = _rerun_given()
    lost = replace(red, lost=True, lost_at=NOW + 20 * MINUTE, proven_at=NOW + 18 * MINUTE)
    kept = offered = step(lost, given, 21 * MINUTE)
    assert (order_of(offered).reoffered, order_of(offered).delivered_at) == (1, None)
    for minutes in (23, 364, 366, 380):
        kept = step(replace(lost, **unknown), kept, minutes * MINUTE)
        assert (order_of(kept).id, kept.wait_reason) == (order_of(offered).id, machine.RERUN_PENDING)
        assert kept.wait_until == NOW + 21 * MINUTE + machine.CHECKS_WAIT
    over = order_of(step(replace(lost, **unknown), kept, 382 * MINUTE))
    assert (over.id, over.delivered_at, over.unproven) == (order_of(offered).id, None, True)


def test_a_rerun_offered_after_its_loss_outlives_the_session_after_it() -> None:
    """The job is lost at 5:55 with a red run proven only until 5:50. The next session fails at 5:59, another one starts
    and begins its turn, so at 6:06 no session counts as gone. Red while the delivered job itself waited for the proof:
    its six hours were over then, and `fix_checks` took the place of the head's one retry."""
    red, given = _rerun_given()
    red = replace(red, proven_at=NOW + 350 * MINUTE)
    offered = step(replace(red, lost=True, lost_at=NOW + 354 * MINUTE), given, 355 * MINUTE)
    assert (order_of(offered).reoffered, order_of(offered).delivered_at) == (1, None)
    kept = step(replace(red, starting=True), offered, 359 * MINUTE)
    kept = step(replace(red, built_at=NOW + 365 * MINUTE), kept, 366 * MINUTE)
    assert (order_of(kept).id, kept.wait_reason) == (order_of(offered).id, machine.RERUN_PENDING)
    found = step(replace(red, built_at=NOW + 371 * MINUTE), kept, 372 * MINUTE)
    assert (order_of(found).id, order_of(found).delivered_at, found.wait_reason) == (order_of(offered).id, None, None)


@pytest.mark.parametrize("end", ["lost", "gone"])
def test_a_lost_rerun_keeps_its_six_hours_whenever_its_head_began_to_wait_for_the_checks(end: str) -> None:
    """Checks pending from the start and a job delivered at hour five: the proof is waited for until hour eleven, and no
    second six hours follow. Red with a cap at the end of the head's first wait, hour six, by which a single pass with
    stale facts could end the head's one retry."""
    five = timedelta(hours=5)
    pending = replace(led(review1=clean(1), review2=clean(2), helpers_read=True), **PENDING)
    waiting = step(pending, State())
    assert (waiting.step, waiting.checks_since) == ("checks", NOW)
    red = replace(pending, ci="failure", rerun=((5, 1),), wait=machine.NO_WHY)
    first = step(red, waiting, five)
    assert order_of(first).kind == "rerun"
    given = replace(first, order=replace(order_of(first), delivered_at=NOW + five))
    ended: dict[str, Any] = {end: True}
    unread = replace(red, rerun=(), rerun_unread=True, **ended)
    for found in (replace(pending, **ended), unread):
        held = step(found, given, five + 20 * MINUTE)
        assert (order_of(held).id, held.wait_reason) == (order_of(given).id, machine.RERUN_PENDING)
        assert held.wait_until == NOW + five + machine.CHECKS_WAIT
        late = step(found, held, machine.CHECKS_WAIT + MINUTE)
        assert order_of(late).id == order_of(given).id
        over = order_of(step(found, late, five + machine.CHECKS_WAIT + MINUTE))
        assert over.kind == ("ask" if found.ci == "pending" else "fix_checks")
    # a retry that is proven still to come is offered also after that end
    held = step(unread, given, five + 20 * MINUTE)
    again = order_of(step(replace(red, **ended), held, five + machine.CHECKS_WAIT + MINUTE))
    assert (again.kind, again.reoffered) == ("rerun", 1)


@pytest.mark.parametrize("end", ["lost", "gone"])
def test_the_findings_of_review_1_go_before_a_lost_rerun_whatever_the_checks_say(end: str) -> None:
    """Red on the old state: on a red head whose attempts nobody could read the job was held for six hours although the
    fix of the findings brings a new head."""
    red, given = _rerun_given(review1=None, review2=None)
    ended: dict[str, Any] = {end: True}
    lost = replace(red, **ended)
    unread = replace(lost, rerun=(), rerun_unread=True)
    held = step(unread, given, 20 * MINUTE)
    assert (order_of(held).id, held.wait_reason) == (order_of(given).id, machine.RERUN_PENDING)
    defects = machine.Review(machine.DEFECTS, 51, NOW)
    for found, kind in (
        (unread, "fix_checks"),
        (lost, "fix_checks"),  # also where the facts name a run as red still
        (replace(lost, **PENDING), "fix_review"),
    ):
        order = order_of(step(replace(found, review1=defects), held, 25 * MINUTE))
        assert (order.kind, order.comment_id, order.delivered_at) == (kind, 51, None)


@pytest.mark.parametrize("end", ["lost", "gone"])
def test_a_lost_retry_waits_for_its_proof_also_in_the_step_held_checks_moved_it_to(end: str) -> None:
    """Red on the old state: outside its own step `fix_checks` took the place of the retry at once while nobody knew the
    red attempts."""
    red, given = _rerun_given()
    grace = replace(red, lost_at=NOW + 25 * MINUTE)
    waiting = step(replace(grace, **HELD), given, 16 * MINUTE)
    assert (waiting.step, order_of(waiting).id) == ("checks", order_of(given).id)
    ended: dict[str, Any] = {end: True}
    lost = replace(red, **ended)
    unread = replace(lost, rerun=(), rerun_unread=True)
    held = step(unread, waiting, 26 * MINUTE)
    assert (order_of(held).id, held.wait_reason) == (order_of(given).id, machine.RERUN_PENDING)
    assert held.wait_until == NOW + machine.CHECKS_WAIT
    again = step(lost, held, 30 * MINUTE)
    assert (again.step, order_of(again).kind, order_of(again).reoffered) == ("rerun", "rerun", 1)
    assert order_of(step(unread, held, machine.CHECKS_WAIT + MINUTE)).kind == "fix_checks"


@pytest.mark.parametrize("end", ["lost", "gone"])
def test_a_lost_job_for_a_light_check_is_over_once_every_light_check_passed(end: str) -> None:
    """Red on the old state: the job for the light check, which was green by then, came again in place of the one for
    the rows."""
    red = led(review1=clean(1), ci="failure", helpers_read=True)
    given = delivered(step(red, State()))
    assert (order_of(given).kind, order_of(given).reason) == ("fix_checks", None)
    ended: dict[str, Any] = {end: True}
    rows = replace(red, ci=machine.ROWS_OPEN, rows_open=True)
    kept = step(replace(rows, lost_at=NOW + 25 * MINUTE), given, 16 * MINUTE)
    assert order_of(kept).id == order_of(given).id
    other = order_of(step(replace(rows, **ended), kept, 26 * MINUTE))
    assert (other.kind, other.reason, other.reoffered) == ("fix_checks", machine.ROWS_OPEN, 0)
    passed = step(replace(red, ci="success", review2=clean(2), **ended), kept, 26 * MINUTE)
    assert passed.order is None or order_of(passed).reoffered == 0
    # one that is red still comes again, and one for the findings of a review as well is not over with the checks
    assert order_of(step(replace(red, **ended), kept, 26 * MINUTE)).reoffered == 1
    for both in (replace(order_of(given), findings=True), replace(order_of(given), comment_id=51)):
        assert not machine._checks_passed(rows, both)


UNREAD: dict[str, Any] = {"rerun": (), "rerun_unread": True}


@pytest.mark.parametrize("unknown", [UNREAD, PENDING], ids=["unread triage", "pending checks"])
def test_a_rerun_no_session_got_is_hidden_until_a_run_of_it_is_proven_red(unknown: dict[str, Any]) -> None:
    """Red on the old state: it stayed on offer with all its runs, so the next session could start a third attempt."""
    red, _given = _rerun_given()
    first = step(red, State())
    found = replace(red, **unknown)
    assert (machine.hidden(red, first), machine.hidden(found, first)) == (False, True)
    began = NOW + 5 * MINUTE
    waits = step(found, first, 5 * MINUTE)
    assert (order_of(waits).id, waits.step, waits.hidden_since) == (order_of(first).id, "rerun", began)
    assert (waits.wait_reason, waits.wait_until) == (machine.RERUN_PENDING, began + machine.CHECKS_WAIT)
    assert State.of(waits.json(NOW)) == waits
    shown_again = step(red, waits, 10 * MINUTE)  # the same job with the same ID, and its wait is over
    assert (order_of(shown_again).id, order_of(shown_again).delivered_at) == (order_of(first).id, None)
    assert (shown_again.hidden_since, shown_again.wait_reason) == (None, None)
    assert order_of(step(replace(red, rerun=((5, 2),)), waits, 10 * MINUTE)).kind == "fix_checks"
    assert order_of(step(replace(red, ci="success", rerun=()), waits, 10 * MINUTE)).kind == "closing"
    # the longest wait only delayed it: then the same job is on offer without the proof, until a pass has it
    end = 5 * MINUTE + machine.CHECKS_WAIT
    late = step(found, waits, end + MINUTE)
    for over in (late, step(found, late, end + 20 * MINUTE)):
        assert (order_of(over).id, order_of(over).unproven) == (order_of(first).id, True)
        assert (machine.hidden(found, over), over.hidden_since, over.wait_reason) == (False, None, None)
        assert machine.stands(order_of(over), "pending", (), (None, None), unread=False)  # so the device gets it
        assert State.of(over.json(NOW)) == over
    proven = step(red, late, end + 30 * MINUTE)
    assert (order_of(proven).id, order_of(proven).unproven) == (order_of(first).id, False)
    assert step(found, proven, end + 40 * MINUTE).hidden_since == NOW + end + 40 * MINUTE  # a new wait after the proof


def _red_late() -> tuple[machine.Facts, State]:
    """A head whose wait for its checks began at `NOW` and that is red at hour five, with its job `rerun` no session got
    yet."""
    red = led(review1=clean(1), review2=clean(2), ci="failure", rerun=((5, 1),), helpers_read=True)
    waiting = step(replace(red, **PENDING), State())
    first = step(red, waiting, timedelta(hours=5))
    assert (order_of(first).kind, first.checks_since) == ("rerun", NOW)
    return red, first


@pytest.mark.parametrize("unknown", [UNREAD, PENDING], ids=["unread triage", "pending checks"])
def test_stale_facts_end_no_undelivered_rerun_of_a_head_that_waited_long_for_its_checks(
    unknown: dict[str, Any],
) -> None:
    """Red on the old state: the head's wait for its checks was older than six hours, so the first pass with such facts
    withdrew the job, and the head lost its one retry."""
    red, first = _red_late()
    found, seven = replace(red, **unknown), timedelta(hours=7)
    waits = step(found, first, seven)
    assert (order_of(waits).id, waits.hidden_since) == (order_of(first).id, NOW + seven)
    assert (waits.wait_reason, waits.wait_until) == (machine.RERUN_PENDING, NOW + seven + machine.CHECKS_WAIT)
    still = step(found, waits, seven + 350 * MINUTE)  # further passes without the proof do not move that end
    assert (order_of(still).id, still.wait_until) == (order_of(first).id, waits.wait_until)
    again = step(red, still, seven + 355 * MINUTE)
    assert (order_of(again).id, order_of(again).delivered_at, again.hidden_since) == (order_of(first).id, None, None)
    over = order_of(step(found, still, seven + machine.CHECKS_WAIT + MINUTE))
    assert (over.id, over.unproven) == (order_of(first).id, True)


SEVEN = timedelta(hours=7)


def _given_late() -> tuple[machine.Facts, State]:
    """The head of `_red_late` whose job a session got at hour seven, when the head's wait for its checks was over."""
    red, first = _red_late()
    return red, replace(first, order=replace(order_of(first), delivered_at=NOW + SEVEN))


@pytest.mark.parametrize("unknown", [UNREAD, PENDING], ids=["unread triage", "pending checks"])
def test_a_rerun_is_left_to_a_session_that_still_starts_whenever_its_head_began_to_wait(
    unknown: dict[str, Any],
) -> None:
    """Red with a cap by the head's wait for its checks: the job is not lost yet, and one pass with stale facts more
    than an hour after its delivery gave another job."""
    red, given = _given_late()
    starting = replace(red, **unknown, starting=True)
    kept = given
    for minutes in (20, 65, 355):
        kept = step(starting, kept, SEVEN + minutes * MINUTE)
        assert (order_of(kept).id, kept.wait_reason) == (order_of(given).id, machine.RERUN_PENDING)
        assert kept.wait_until == NOW + SEVEN + machine.CHECKS_WAIT
    again = order_of(step(replace(red, lost=True), kept, SEVEN + 356 * MINUTE))
    assert (again.kind, again.reoffered, again.delivered_at) == ("rerun", 1, None)


@pytest.mark.parametrize("unknown", [UNREAD, PENDING], ids=["unread triage", "pending checks"])
def test_a_lost_rerun_outlives_stale_facts_after_it_waited_proven_red_for_a_check_run(unknown: dict[str, Any]) -> None:
    """Red with a cap by the head's wait for its checks: the first pass with stale facts after hours beside a check run
    gave another job."""
    red, given = _given_late()
    lost = replace(red, lost=True, lost_at=NOW + SEVEN + 15 * MINUTE)
    kept = given
    for minutes in (20, 180):
        kept = step(replace(lost, checking=True), kept, SEVEN + minutes * MINUTE)
        assert order_of(kept).id == order_of(given).id
    stale = step(replace(lost, **unknown), kept, SEVEN + 181 * MINUTE)
    assert (order_of(stale).id, stale.wait_reason) == (order_of(given).id, machine.RERUN_PENDING)
    again = order_of(step(lost, stale, SEVEN + 190 * MINUTE))
    assert (again.kind, again.reoffered, again.delivered_at) == ("rerun", 1, None)


@pytest.mark.parametrize("end", ["lost", "gone"])
def test_a_rerun_lost_long_after_its_delivery_is_offered_again(end: str) -> None:
    """Its session ended eight hours after it got the job. Red with a wait of the delivered job for the proof that ends
    six hours after the delivery: `fix_checks` came, although the retry was still to come."""
    red, given = _given_late()
    at = SEVEN + timedelta(hours=8)
    ended: dict[str, Any] = {end: True}
    offered = step(replace(red, proven_at=NOW + at, **ended), given, at + 20 * MINUTE)
    assert (order_of(offered).kind, order_of(offered).reoffered) == ("rerun", 1)
    assert offered.wait_until == NOW + at + 45 * MINUTE


def test_the_findings_of_review_1_wait_for_no_delivered_rerun() -> None:
    """Red on the old state: the fix waited up to 15 minutes for a retry of a head it replaces."""
    red, given = _rerun_given(review1=None, review2=None)
    assert step(red, given, 5 * MINUTE).wait_reason == machine.RERUN_PENDING
    found = replace(red, review1=machine.Review(machine.DEFECTS, 51, NOW + 4 * MINUTE))
    order = order_of(step(found, given, 5 * MINUTE))
    assert (order.kind, order.comment_id, order.delivered_at) == ("fix_checks", 51, None)


def test_the_findings_of_review_1_wait_for_the_hub_s_own_rerun_at_most_its_bounded_time() -> None:
    """No job `rerun` is there to replace: the hub re-runs the head itself (`State.rerun_since`), and that run comes
    whatever the review says. Red where the findings end that wait as well, or where it has no end."""
    red = led(review1=clean(1), ci="failure", rerun=((5, 1),), hub_reruns=True, helpers_read=True)
    waiting = step(red, State())
    assert (waiting.order, waiting.rerun_since, waiting.wait_reason) == (None, NOW, machine.RERUN_PENDING)
    found = replace(red, hub_reran=NOW, review1=machine.Review(machine.DEFECTS, 51, NOW + MINUTE))
    for minutes in (2, 15):
        kept = step(found, waiting, minutes * MINUTE)
        assert (kept.order, kept.wait_reason) == (None, machine.RERUN_PENDING)
        assert kept.wait_until == NOW + machine.RERUN_WAIT
    failed = replace(found, rerun=((5, 2),))  # its result has shown
    for later, minutes in ((found, 16), (failed, 2)):
        order = order_of(step(later, waiting, minutes * MINUTE))
        assert (order.kind, order.comment_id, order.delivered_at) == ("fix_checks", 51, None)


def test_a_hidden_rerun_makes_room_for_a_new_head_and_for_checks_nothing_turns_green() -> None:
    red, _given = _rerun_given(review1=None, review2=None)
    first = step(red, State())
    pending = replace(red, **PENDING)
    waits = step(pending, first, 5 * MINUTE)
    assert order_of(waits).id == order_of(first).id
    defects = machine.Review(machine.DEFECTS, 51, NOW)
    for found, kind in (
        (replace(pending, mergeable="conflict"), "conflict"),
        (replace(pending, review1=defects), "fix_review"),
        (replace(red, **UNREAD, review1=defects), "fix_checks"),
        (replace(pending, unfit=True), "ask"),
    ):
        assert order_of(step(found, waits, 10 * MINUTE)).kind == kind
    held = replace(red, review1=clean(1), review2=clean(2), **HELD)
    stuck = step(held, waits, 10 * MINUTE)
    assert (order_of(stuck).id, stuck.wait_until) == (order_of(first).id, NOW + 10 * MINUTE + machine.LIGHT_WAIT)
    offered = step(held, stuck, 10 * MINUTE + machine.LIGHT_WAIT + MINUTE)
    assert (order_of(offered).id, order_of(offered).unproven) == (order_of(first).id, True)
    assert (offered.hidden_since, offered.stuck_since) == (None, None)


def test_a_conflict_that_ends_without_a_new_head_leaves_a_hidden_rerun_its_retry() -> None:
    """Red on the old state: the hidden job counted as the head's one retry, so `fix_checks` came in its place."""
    red, _given = _rerun_given()
    waits = step(replace(red, **PENDING), step(red, State()), 5 * MINUTE)
    conflict = step(replace(red, **PENDING, mergeable="conflict"), waits, 10 * MINUTE)
    assert (order_of(conflict).kind, conflict.reran) == ("conflict", ())


def _reoffered(end: str) -> tuple[machine.Facts, State]:
    """A head without a review whose job `rerun` of two runs was lost and offered again at minute 20, hidden since the
    facts are from before."""
    red, given = _rerun_given(review1=None, review2=None)
    ended: dict[str, Any] = {end: True}
    lost = replace(red, proven_at=NOW + 18 * MINUTE, built_at=NOW + 20 * MINUTE, **ended)
    offered = step(lost, given, 20 * MINUTE)
    assert (order_of(offered).runs, machine.hidden(lost, offered)) == (((5, 1), (6, 1)), True)
    return lost, offered


DEFECTS = machine.Review(machine.DEFECTS, 51, NOW + 21 * MINUTE)


@pytest.mark.parametrize("end", ["lost", "gone"])
@pytest.mark.parametrize("proven", [False, True], ids=["hidden", "shown"])
def test_what_happens_to_the_head_ends_a_rerun_offered_again_alike_hidden_or_shown(end: str, *, proven: bool) -> None:
    """Red on the old state: hidden, it kept the run that had passed, so the proof for the other one gave the next
    session both; shown, it stayed before the fix of the findings."""
    lost, offered = _reoffered(end)
    if proven:
        lost = replace(lost, proven_at=NOW + 21 * MINUTE)
        offered = step(lost, offered, 22 * MINUTE)
        assert offered.hidden_since is None
    first, at = order_of(offered), 25 * MINUTE
    partly = step(replace(lost, rerun=((5, 1),)), offered, at)
    assert (order_of(partly).id, order_of(partly).runs) == (first.id, ((5, 1),))
    assert (partly.hidden_since is None) is proven
    # the device waits for the pass that took the other run out, also where the job no longer waits for a proof
    after = (NOW + 21 * MINUTE, None)
    for one in (first, replace(first, unproven=True)):
        assert not machine.stands(one, "failure", ((5, 1),), after, unread=False)
    assert machine.stands(order_of(partly), "failure", ((5, 1),), after, unread=False)
    for found, kind in (
        (replace(lost, ci="success", rerun=()), "review_1"),
        (replace(lost, review1=DEFECTS), "fix_checks"),
        (replace(lost, mergeable="conflict"), "conflict"),
    ):
        assert order_of(step(found, offered, at)).kind == kind
    other = order_of(step(replace(lost, head="d" * 40), offered, at))
    assert (other.id != first.id, other.reoffered) == (True, 0)


@pytest.mark.parametrize("end", ["lost", "gone"])
def test_findings_that_arrive_with_the_proof_go_before_the_retry(end: str) -> None:
    """Red on the old state: the proof ended the hiding in the same pass, so the retry was on offer before the fix."""
    lost, offered = _reoffered(end)
    both = step(replace(lost, proven_at=NOW + 22 * MINUTE, review1=DEFECTS), offered, 25 * MINUTE)
    order = order_of(both)
    assert (order.kind, order.comment_id, order.delivered_at, both.reran) == ("fix_checks", 51, None, ((5, 1), (6, 1)))
    # the same for a first offer that was hidden until then; one on offer all the time stays, as before
    red = replace(lost, lost=False, gone=False)
    first = step(red, State())
    waits = step(replace(red, **UNREAD), first, 5 * MINUTE)
    assert order_of(step(replace(red, review1=DEFECTS), waits, 25 * MINUTE)).comment_id == 51
    assert order_of(step(replace(red, review1=DEFECTS), first, 25 * MINUTE)).id == order_of(first).id


@pytest.mark.parametrize("end", ["lost", "gone"])
def test_a_job_for_a_light_check_offered_again_is_over_once_every_light_check_passed(end: str) -> None:
    """Red on the old state: the checks passed after the offer, and the job stayed on offer in every further pass."""
    red = led(review1=clean(1), ci="failure", helpers_read=True)
    first = step(red, State())
    ended: dict[str, Any] = {end: True}
    lost = replace(red, **ended)
    offered = step(lost, delivered(first), 26 * MINUTE)
    again = order_of(offered)
    assert (again.kind, again.reoffered, again.delivered_at) == ("fix_checks", 1, None)
    rows = order_of(step(replace(lost, ci=machine.ROWS_OPEN, rows_open=True), offered, 27 * MINUTE))
    assert (rows.kind, rows.reason, rows.reoffered) == ("fix_checks", machine.ROWS_OPEN, 0)
    assert order_of(step(replace(lost, ci="success"), offered, 27 * MINUTE)).kind == "review_2"
    # not while nobody knows the checks, nor one for the findings of a review as well, nor a first offer, as before
    assert order_of(step(replace(lost, **PENDING), offered, 27 * MINUTE)).id == order_of(offered).id
    both = replace(offered, order=replace(order_of(offered), comment_id=51))
    for kept in (both, first):
        assert order_of(step(replace(lost, ci="success"), kept, 27 * MINUTE)).id == order_of(kept).id


def test_a_chain_of_lost_reruns_without_a_proof_ends_with_the_last_offer() -> None:
    """Every session fails and nobody can read the attempts after each offer: each waits its own six hours, and
    after the last one the fix comes as for a job that was proven red all the time."""
    red, kept = _rerun_given()
    at, reran = timedelta(), kept.reran
    for offers in range(1, machine.REOFFERS + 1):
        lost = replace(red, gone=True, proven_at=NOW + at)
        at += 20 * MINUTE
        offered = step(lost, kept, at)
        assert (order_of(offered).reoffered, offered.hidden_since) == (offers, NOW + at)
        at += machine.CHECKS_WAIT + MINUTE
        over = step(replace(lost, **UNREAD), offered, at)
        assert (order_of(over).id, order_of(over).unproven, over.reran) == (order_of(offered).id, True, reran)
        kept = replace(over, order=replace(order_of(over), delivered_at=NOW + at, session_id=OLD))
    assert order_of(step(replace(red, gone=True), kept, at + 20 * MINUTE)).kind == "fix_checks"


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
