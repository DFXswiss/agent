"""U-HUB-coordinator: every open pull request of a task is driven by its own facts and beside the others (ADR-3486;
`agent_hub.coordinator.store`, `agent_hub.notices.coordinator`), against a real PostgreSQL."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub import features
from agent_hub.coordinator import machine, store, texts
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.notices import coordinator as notices
from agent_hub.supervision.rules import DELIVERY_BOUND
from tests.platform.hub.coordinator.test_coordinator import (
    NUMBER,
    REPO,
    _driver,
    _ended,
    _helper,
    _jobs,
    _now,
    _post,
    _session,
    _sweep,
    _turn,
)
from tests.platform.hub.coordinator.test_leads import _test_run, _two_pulls, _wrote
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.tasks.support import audit_rows

MINUTE = timedelta(minutes=1)
NEWEST, OLDER = NUMBER + 1, NUMBER


@pytest.fixture
def switches() -> features.Switches | None:
    """Every feature on, `hub_leads_pulls` too (`tests/platform/feature_switches.py`)."""
    return None


def _states(ops: Ops, task: str) -> dict[int, dict[str, Any]]:
    """The driver state of each pull request of the task by its number."""
    own = _driver(ops, task)
    return {state["number"]: state for state in (own, *(own.get(store.OTHERS) or {}).values())}


def _kinds(ops: Ops, task: str) -> dict[int, str | None]:
    return {
        number: None if state["order"] is None else state["order"]["kind"]
        for number, state in _states(ops, task).items()
    }


def _head(ops: Ops, number: int, **values: Any) -> None:
    for name, value in values.items():
        ops.desk.execute(f"UPDATE hub.core_pull SET {name} = %s WHERE number = %s", value, number)


@pytest.mark.parametrize("kind", ["test.run", "github.get_checks", "github.comment"])
def test_a_finished_head_gets_review_1_while_work_for_another_pull_request_runs(ops: Ops, kind: str) -> None:
    """The defect of #3282: the session works on the newest pull request, and an operation for it runs. The older one is
    finished and gets its Review 1 at once, and the session gets it although its turn runs. The newest one is finished
    too once its author only waits for a result of the pushed head. Red on the old state: both waited `turn_open`."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    _test_run(ops, session, now - 5 * MINUTE, kind)
    _ended(ops, session, "working", now - 9 * MINUTE)
    _sweep(ops, now)
    waits = kind == "github.comment"
    assert _kinds(ops, task).get(OLDER) == "review_1"
    assert _states(ops, task)[NEWEST]["wait_reason"] == ("turn_open" if waits else None)
    assert _kinds(ops, task)[NEWEST] == (None if waits else "review_1")
    [job] = _jobs(ops)
    assert len(job["covers"]) == (1 if waits else 2)
    assert f"pull request {REPO}#{OLDER}" in job["text"]
    assert texts.PARALLEL in job["text"]
    assert job["text"].endswith(texts.MID_TURN)


def test_a_test_run_from_before_the_last_push_does_not_finish_the_head(ops: Ops) -> None:
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    _test_run(ops, session, now - 15 * MINUTE)  # it tests the older one's head, the newest was pushed after it
    _ended(ops, session, "working", now - 16 * MINUTE)
    _sweep(ops, now)
    assert _kinds(ops, task) == {NEWEST: None, OLDER: "review_1"}


def test_an_older_pull_request_seen_first_during_the_turn_on_it_gets_its_job(ops: Ops) -> None:
    """The session pushed the older pull request last, and the driver never kept a state of it: its test run finishes
    the head, and without one the time since the first sight does (`AUTHOR_WAIT`)."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    [(repo,)] = ops.desk.rows("SELECT repo_id::text FROM hub.core_pull WHERE number = %s", OLDER)
    _wrote(ops, task, session, repo, number=OLDER, at=now - 5 * MINUTE)
    _ended(ops, session, "working", now - 9 * MINUTE)
    _sweep(ops, now)
    assert _kinds(ops, task) == {NEWEST: "review_1", OLDER: None}
    assert _states(ops, task)[OLDER]["wait_reason"] == "turn_open"
    _sweep(ops, now + machine.AUTHOR_WAIT + MINUTE)
    assert _kinds(ops, task)[OLDER] == "review_1"


def test_an_older_pull_request_seen_first_gets_its_job_while_its_author_tests(ops: Ops) -> None:
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    [(repo,)] = ops.desk.rows("SELECT repo_id::text FROM hub.core_pull WHERE number = %s", OLDER)
    _wrote(ops, task, session, repo, number=OLDER, at=now - 5 * MINUTE)
    _test_run(ops, session, now - 4 * MINUTE)
    _ended(ops, session, "working", now - 9 * MINUTE)
    _sweep(ops, now)
    assert _kinds(ops, task) == {NEWEST: "review_1", OLDER: "review_1"}


def test_two_finished_heads_get_their_jobs_in_one_pass_and_one_prompt(ops: Ops) -> None:
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    _sweep(ops, now)
    assert _kinds(ops, task) == {NEWEST: "review_1", OLDER: "review_1"}
    ids = {number: state["order"]["id"] for number, state in _states(ops, task).items()}
    [job] = _jobs(ops)
    assert job["covers"] == [ids[NEWEST], ids[OLDER]]
    assert _post(ops, job["id"], session, covers=[ids[OLDER]]).status_code == 400  # the prompt's own job is missing
    assert _post(ops, str(uuid7()), session).status_code == 404
    gone = str(uuid7())
    taken = _post(ops, job["id"], session, covers=[*job["covers"], gone])  # one that is no job any more changes nothing
    assert taken.json() == {"state": "delivered"}
    for state in _states(ops, task).values():
        assert (state["order"]["session_id"], state["order"]["delivered_at"] is not None) == (session, True)
    rows = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "device"]
    step = {"mode": "coordinator", "step": "review_1"}
    assert rows == [step, {**step, "number": OLDER}]
    assert _post(ops, job["id"], session, covers=job["covers"]).json() == {"state": "delivered"}
    assert len([row for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "device"]) == 2
    assert _jobs(ops) == []


def test_a_new_head_gets_its_job_while_a_job_of_another_pull_request_runs(ops: Ops) -> None:
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    _sweep(ops, now)
    [job] = _jobs(ops)
    _post(ops, job["id"], session, covers=job["covers"])
    _turn(ops, session)
    _helper(ops, session, now + MINUTE)  # a review of one of the two runs: the hub cannot tell of which
    older = _states(ops, task)[OLDER]["order"]
    _head(ops, NEWEST, head_sha="f" * 40, changed_files_head="f" * 40, mergeable_head_sha="f" * 40)
    _sweep(ops, now + 2 * MINUTE)
    newest = _states(ops, task)[NEWEST]["order"]
    assert (newest["kind"], newest["head"], newest["delivered_at"]) == ("review_1", "f" * 40, None)
    assert _states(ops, task)[OLDER]["order"] == older  # its job runs on
    [again] = _jobs(ops)
    assert again["covers"] == [newest["id"]]


def test_a_job_that_writes_the_head_waits_for_the_turn_on_it(ops: Ops) -> None:
    """The session works on the newest pull request, which conflicts: its job is ordered and listed once the turn ended,
    while the older one's review goes out at once. A job nobody may get yet takes no room of the list."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    _head(ops, NEWEST, mergeable="conflict")
    _head(ops, OLDER, changed_files=0)  # it adds nothing to its base yet, so it gets no job
    _ended(ops, session, "working", now - 9 * MINUTE)
    _sweep(ops, now)
    assert _states(ops, task)[NEWEST]["order"]["parked"] is True
    with transaction(ops.hub.pool) as connection:
        turns = [*store.TURN_ENDED, store.WORKING]
        assert connection.execute(notices._LISTED, (store.MODE, UUID(str(ops.device.id)), turns, 9)).fetchall() == []
    _head(ops, OLDER, changed_files=1)
    _sweep(ops, now + MINUTE)
    assert _kinds(ops, task) == {NEWEST: "conflict", OLDER: "review_1"}
    [job] = _jobs(ops)
    assert job["covers"] == [_states(ops, task)[OLDER]["order"]["id"]]
    _session(ops, session, "idle")
    _sweep(ops, now + 2 * MINUTE)
    assert "parked" not in _states(ops, task)[NEWEST]["order"]
    [job] = _jobs(ops)
    assert len(job["covers"]) == 2


def test_a_job_that_writes_the_head_waits_for_a_turn_on_several_jobs(ops: Ops) -> None:
    """The turn began with a review job of each of the two pull requests, so the hub cannot tell which one it is on: a
    conflict of either is handed once it ended (`Facts.mixed`)."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    _sweep(ops, now)
    [job] = _jobs(ops)
    _post(ops, job["id"], session, covers=job["covers"])
    _ended(ops, session, "working", _now(ops) + timedelta(seconds=1))
    _head(ops, OLDER, mergeable="conflict")
    _sweep(ops, now + MINUTE)
    order = _states(ops, task)[OLDER]["order"]
    assert (order["kind"], order["parked"]) == ("conflict", True)
    assert _jobs(ops) == []
    _ended(ops, session, "idle", _now(ops) + timedelta(seconds=2))
    _sweep(ops, now + 2 * MINUTE)
    [again] = _jobs(ops)
    assert again["covers"] == [order["id"]]


def test_a_job_after_a_prompt_whose_turn_has_not_begun_says_that_the_first_goes_on(ops: Ops) -> None:
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    _head(ops, NEWEST, changed_files=0)  # it adds nothing to its base yet, so it gets no job
    _sweep(ops, now)
    [first] = _jobs(ops)
    assert texts.MID_TURN not in first["text"]
    _post(ops, first["id"], session)
    _head(ops, NEWEST, changed_files=1)
    _sweep(ops, now + MINUTE)
    [second] = _jobs(ops)  # the hub still sees the session idle
    assert second["covers"] == [_states(ops, task)[NEWEST]["order"]["id"]]
    assert second["text"].endswith(texts.MID_TURN)
    states = [machine.State.of(state) for state in _states(ops, task).values()]
    [taken] = [state.order.delivered_at for state in states if state.order and state.order.delivered_at]
    assert notices._begins(states, UUID(session), None, taken + DELIVERY_BOUND - MINUTE)
    assert not notices._begins(states, UUID(session), None, taken + DELIVERY_BOUND)  # no turn came of it
    _turn(ops, session)
    [after] = _jobs(ops)
    assert not after["text"].endswith(texts.MID_TURN)


def test_a_job_nobody_works_on_comes_again_beside_a_review_that_runs(ops: Ops) -> None:
    """ADR-3364 with ADR-3486: both jobs went out in one prompt and the session dropped the conflict of the older pull
    request. It is ordered again while the newest one's review runs, whose job stays as it is."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    _head(ops, OLDER, mergeable="conflict")
    _sweep(ops, now)
    assert _kinds(ops, task) == {NEWEST: "review_1", OLDER: "conflict"}
    [job] = _jobs(ops)
    _post(ops, job["id"], session, covers=job["covers"])
    _turn(ops, session)
    reviewer = _helper(ops, session, now + MINUTE)
    [(repo,)] = ops.desk.rows("SELECT repo_id::text FROM hub.core_pull WHERE number = %s", NEWEST)
    _wrote(ops, task, reviewer, repo, number=NEWEST, at=now + 2 * MINUTE, role="read")
    before = {number: state["order"] for number, state in _states(ops, task).items()}
    _sweep(ops, now + 10 * MINUTE)
    assert {number: state["order"] for number, state in _states(ops, task).items()} == before
    _sweep(ops, now + 25 * MINUTE)
    after = {number: state["order"] for number, state in _states(ops, task).items()}
    assert after[NEWEST] == before[NEWEST]
    assert (after[OLDER]["kind"], after[OLDER]["rested"], after[OLDER]["delivered_at"]) == ("conflict", 1, None)
    [again] = _jobs(ops)
    assert again["covers"] == [after[OLDER]["id"]]
    assert texts.AGAIN in again["text"]


def _began(ops: Ops, session: str, at: datetime, reason: str | None) -> None:
    """The session's turn began at `at` for the `reason` (None: a person's prompt)."""
    _session(ops, session, "working")
    ops.desk.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at, reason) SELECT %s,"
        " COALESCE(max(seq), 0) + 1, 'working', %s, %s, %s FROM hub.session_transition WHERE session_id = %s",
        *(session, at, at, reason, session),
    )


@pytest.mark.parametrize(
    ("minutes", "reason", "mid"),
    [(-9, "platform_prompt", True), (1, "platform_prompt", False), (1, None, True), (1, "typed_prompt", True)],
    ids=["a-turn-from-before", "the-turn-of-the-job", "a-persons-prompt", "a-person-typed"],
)
def test_a_job_handed_into_a_turn_leaves_the_turn_on_its_pull_request(
    ops: Ops, minutes: int, reason: str | None, mid: bool
) -> None:
    """`Order.mid`: a turn that ran since before the job was ordered, or that a person began, goes on with its own work;
    one that began with the prompt is on the job's pull request. The audit row says so for the early-stop check."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    _head(ops, NEWEST, changed_files=0)  # it adds nothing to its base yet, so it gets no job
    if minutes < 0:
        _began(ops, session, now + minutes * MINUTE, reason)
    _sweep(ops, now)
    if minutes > 0:
        _began(ops, session, now + minutes * MINUTE, reason)
    [job] = _jobs(ops)
    _post(ops, job["id"], session)
    order = _states(ops, task)[OLDER]["order"]
    assert (order["delivered_at"] is not None, order.get("mid", False)) == (True, mid)
    [row] = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "device"]
    assert (row["number"], row.get("mid", False)) == (OLDER, mid)
    with transaction(ops.hub.pool) as connection:
        found = store.working_of(connection, UUID(task), now + 2 * MINUTE)
    assert found.touches.on(UUID(session), None) == store.key_of(REPO, NEWEST if mid else OLDER)


def test_a_subagent_holds_only_the_head_it_writes_and_only_until_it_tests(ops: Ops) -> None:
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    helper = _helper(ops, session, now - 30 * MINUTE, profile="development")
    ops.desk.execute(
        "UPDATE hub.session h SET device_id = m.device_id FROM hub.session m WHERE m.id = %s AND h.id = %s",
        *(session, helper),
    )
    [(repo,)] = ops.desk.rows("SELECT repo_id::text FROM hub.core_pull WHERE number = %s", OLDER)
    _wrote(ops, task, helper, repo, number=OLDER, at=now - 5 * MINUTE)
    _sweep(ops, now)
    assert _kinds(ops, task) == {NEWEST: "review_1", OLDER: None}
    assert _states(ops, task)[OLDER]["wait_reason"] == "work_running"
    _test_run(ops, helper, now - 4 * MINUTE)
    _sweep(ops, now + MINUTE)
    assert _kinds(ops, task) == {NEWEST: "review_1", OLDER: "review_1"}


def test_jobs_given_together_name_no_pull_request_for_what_follows() -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    main, review = UUID(int=1), UUID(int=2)

    def on(*jobs: tuple[str, int], at: int, mid: bool = False) -> tuple[str | None, str | None]:
        touches = [store.Touch(main, "o/r#9", now - timedelta(hours=1))]
        touches += [store.Touch(main, pull, now + minute * MINUTE, job=True, mid=mid) for pull, minute in jobs]
        started = {review: store.Subagent(now + at * MINUTE, runs=True, reviews=True)}
        found = store.Touches(touches, started)
        return found.on(main, now + at * MINUTE), found.on(review, None)

    assert on(("o/r#1", 0), at=1) == ("o/r#1", "o/r#1")
    assert on(("o/r#1", 0), ("o/r#2", 0), at=1) == (None, None)
    assert on(("o/r#1", 0), ("o/r#2", 14), at=15) == (None, None)
    assert on(("o/r#1", 0), ("o/r#2", 16), at=17) == ("o/r#2", "o/r#2")
    assert on(("o/r#1", 0), ("o/r#1", 1), at=2) == ("o/r#1", "o/r#1")
    # handed into a turn on other work: the session stays on that, its new review subagent works on the job
    assert on(("o/r#1", 0), at=1, mid=True) == ("o/r#9", "o/r#1")
    # and one that wrote nothing yet works on nothing the hub knows
    handed = store.Touches([store.Touch(main, "o/r#1", now, job=True, mid=True)], {})
    assert handed.on(main, None) is None


def test_a_running_turn_the_hub_ties_to_nothing_only_keeps_a_job_from_counting_as_ended() -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    working = store.Working([], store.Touches([], {}), now)
    main = (UUID(int=1), "working", now, now)
    found = store.work_on(working, "o/r#1", main)
    assert (found.operating, found.writing, found.testing, found.reviewing_since) == (True, False, False, None)
    assert not store.work_on(working, "o/r#1", (*main[:1], "idle", *main[2:])).operating


def test_a_prompt_holds_as_many_jobs_as_fit() -> None:
    def job(number: int, length: int) -> tuple[machine.Order, str]:
        order = machine.Order(
            id=UUID(str(uuid7())), kind="review_1", head=f"{number:040x}", at=datetime(2026, 12, 27, tzinfo=UTC)
        )
        return order, "x" * length

    jobs = [job(1, 7_000), job(2, 7_000), job(3, 7_000), job(4, texts.TEXT_MAX)]
    prompts = list(notices._prompts(jobs, parallel=True, mid=True))
    assert [orders for orders, _text in prompts] == [[jobs[0][0], jobs[1][0]], [jobs[2][0]], [jobs[3][0]]]
    assert all(len(text) <= texts.TEXT_MAX for _orders, text in prompts)
    assert prompts[2][1] == jobs[3][1]  # nothing fits beside it
    assert [texts.MID_TURN in text for _orders, text in prompts] == [True, True, False]
    [(_orders, alone)] = notices._prompts([job(5, texts.TEXT_MAX - 300)], parallel=True, mid=True)
    assert (texts.PARALLEL in alone, texts.MID_TURN in alone) == (False, True)
    # at rest, only the prompts after the first one come into work
    rested = notices._prompts(jobs[:3], parallel=True, mid=False)
    assert [(texts.MID_TURN in text) for _orders, text in rested] == [False, True]
    assert prompts[0][1].startswith(texts.SEVERAL_HEAD.format(count=2))
    assert list(notices._prompts([], parallel=False, mid=False)) == []
