"""U-HUB-coordinator machine while the hub leads every pull request (switch `hub_leads_pulls`; ADR-1417, addendum "The
hub leads every pull request"; `agent_hub.coordinator.machine`, `agent_hub.coordinator.texts`), without a database; with
the replay of DFXswiss/agent#2488."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from agent_hub.audit.detail_schemas import DETAIL_SCHEMAS
from agent_hub.coordinator import machine, texts
from agent_hub.coordinator.machine import Facts, Order, State
from tests.platform.hub.coordinator.test_machine import HEAD, NOW, OTHER, REPO, clean, delivered, facts, make_id, step

MINUTE = timedelta(minutes=1)


def led(**changes: object) -> Facts:
    return facts(leads=True, **changes)


def order_of(state: State) -> Order:
    assert state.order is not None
    return state.order


def test_the_quick_checks_come_before_review_1_once_per_head() -> None:
    first = step(led(), State())
    order = order_of(first)
    assert (first.step, order.kind, order.head, order.leads, first.quick) == (
        "quick_checks",
        "quick_checks",
        HEAD,
        True,
        True,
    )
    assert State.of(first.json(NOW)) == first
    review = step(led(), delivered(first), MINUTE)
    assert (review.step, order_of(review).kind, order_of(review).run) == ("review_1", "review_1", 1)
    lost = step(led(), delivered(review), machine.REVIEW_WAIT + MINUTE)
    assert order_of(lost).kind == "review_1"  # the second start of the run: no second quick job of the head
    renewed = step(led(head=OTHER), delivered(review), MINUTE)
    assert (order_of(renewed).kind, order_of(renewed).head) == ("quick_checks", OTHER)
    assert order_of(step(facts(), State())).kind == "review_1"  # the switch off: as before


def test_review_1_waits_for_the_test_runs_of_the_quick_checks() -> None:
    quick = delivered(step(led(), State()))
    running = step(led(operating=True), quick, 5 * MINUTE)
    assert (running.step, running.wait_reason, order_of(running).kind) == (
        "quick_checks",
        "quick_running",
        "quick_checks",
    )
    # the run ended and the session has not taken its result yet
    ended = led(operated_at=NOW + 6 * MINUTE, helper_quiet_since=NOW)
    assert step(ended, running, 7 * MINUTE).wait_reason == "quick_running"
    taken = replace(ended, helper_quiet_since=NOW + 8 * MINUTE)
    assert order_of(step(taken, running, 9 * MINUTE)).kind == "review_1"
    # bounded: an operation that never ends holds Review 1 at most `FIX_WAIT`
    assert order_of(step(led(operating=True), running, machine.FIX_WAIT + MINUTE)).kind == "review_1"


def test_the_first_job_of_a_head_waits_for_the_task_s_own_work() -> None:
    for busy in ({"operating": True}, {"helpers_read": True, "helper_busy_since": NOW - MINUTE}):
        waiting = step(led(**busy), State())
        assert (waiting.step, waiting.wait_reason, waiting.order) == ("observe", "work_running", None)
        assert order_of(step(led(**busy), waiting, machine.FIX_WAIT + MINUTE)).kind == "quick_checks"
        assert order_of(step(led(), waiting, MINUTE)).kind == "quick_checks"


def test_a_conflict_is_ordered_at_once() -> None:
    """Without the wait for auto-fix or for the list of files, and while the session's turn runs."""
    conflict = led(mergeable="conflict", fixer=True, overlap_pending=True)
    assert (order_of(step(conflict, State())).kind) == "conflict"
    waiting = delivered(step(led(), State()))
    ordered = step(replace(conflict, turn_ended=False), waiting, MINUTE)
    assert (ordered.step, order_of(ordered).kind) == ("conflict", "conflict")
    given = delivered(ordered)
    assert order_of(step(replace(conflict, turn_ended=False), given, 2 * MINUTE)) == given.order  # once per head
    before = step(facts(mergeable="conflict", fixer=True), State())
    assert (before.order, before.wait_reason) == (None, "auto_fix")  # the switch off: as before


@pytest.mark.parametrize(
    ("reason", "ordered"), [("no_verdict", True), ("checks", True), ("no_push", False), ("rounds", False)]
)
def test_a_conflict_ends_only_a_question_a_new_head_settles(reason: str, ordered: bool) -> None:
    asked = State(step="asked", repo=REPO, number=7, head=HEAD, since=NOW)
    order = Order(id=make_id(), kind="ask", head=HEAD, at=NOW, reason=reason, delivered_at=NOW)
    found = step(led(mergeable="conflict"), replace(asked, order=order), MINUTE)
    assert (order_of(found).kind == "conflict") is ordered
    assert found.wait_reason == (None if ordered else "person_asked")


def test_a_light_run_only_its_time_limit_ended_waits_for_its_second_start() -> None:
    red = led(review1=clean(1), ci="failure", timed_out=(41, 42))
    waiting = step(red, State())
    assert (waiting.wait_reason, waiting.order, waiting.limited, waiting.limited_since) == (
        "rerun_pending",
        None,
        (41, 42),
        NOW,
    )
    assert State.of(waiting.json(NOW)) == waiting
    assert step(red, waiting, machine.RERUN_WAIT).wait_reason == "rerun_pending"
    assert order_of(step(red, waiting, machine.RERUN_WAIT + MINUTE)).kind == "fix_checks"
    # the second start ended red again, with other runs: a red head
    assert order_of(step(replace(red, timed_out=(43,)), waiting, MINUTE)).kind == "fix_checks"
    assert order_of(step(replace(red, timed_out=()), waiting, MINUTE)).kind == "fix_checks"
    # that start is the head's one retry, also in a repository whose red runs the hub re-runs
    rerunnable = replace(red, repo="DFXswiss/api", rerun=((41, 1),))
    assert order_of(step(replace(rerunnable, timed_out=()), State())).kind == "rerun"
    started = step(rerunnable, State())
    assert (started.wait_reason, started.limited) == ("rerun_pending", (41, 42))
    assert order_of(step(rerunnable, started, machine.RERUN_WAIT + MINUTE)).kind == "fix_checks"
    assert order_of(step(replace(rerunnable, timed_out=()), started, MINUTE)).kind == "fix_checks"
    # before a clean Review 1 the hub starts no light run, so there is nothing to wait for
    assert order_of(step(replace(red, review1=None), State())).kind == "fix_checks"


def test_a_pull_request_that_waits_for_a_person_gets_no_job() -> None:
    held = step(led(held=True), State())
    assert (held.order, held.wait_reason) == (None, "person_wait")
    assert order_of(step(led(), held, MINUTE)).kind == "quick_checks"


def test_every_wait_has_a_named_reason() -> None:
    both = {"review1": clean(1), "review2": clean(2)}
    assert step(led(turn_ended=False), State()).wait_reason == "turn_open"
    assert step(led(unchanged=True), State()).wait_reason == "no_change_yet"
    assert step(led(change_read=False), State()).wait_reason == "change_unread"
    assert step(led(scopable=True), State()).wait_reason == "carry_pending"
    assert step(led(mergeable="unknown"), State()).wait_reason == "merge_unknown"
    assert step(led(review1=clean(1), review2_unread=True), State()).wait_reason == "review2_unread"
    review = delivered(step(led(review1=clean(1)), State()))
    assert step(led(review1=clean(1)), review, MINUTE).wait_reason == "review_running"
    fixing = delivered(step(led(review1=clean(1), ci="failure"), State()))
    assert step(led(review1=clean(1), ci="failure"), fixing, MINUTE).wait_reason == "fix_running"
    closing = delivered(step(led(**both, ci="success"), State()))
    done = step(led(**both, ci="success"), closing, MINUTE)
    assert (done.step, done.wait_reason) == ("done", "ready_pending")
    assert step(led(**both, ci="success", draft=False), done, 2 * MINUTE).wait_reason == "merge_pending"


def test_a_wait_without_a_reason_is_an_error_after_two_minutes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(machine, "_reason", lambda facts, state, now: None)
    quick = delivered(step(led(), State()))
    waiting = step(led(operating=True, turn_ended=False), replace(quick, wait_reason=None), MINUTE)
    assert (waiting.wait_reason, waiting.silent_since) == (None, NOW + MINUTE)
    still = step(led(operating=True, turn_ended=False), waiting, 3 * MINUTE)
    assert still.wait_reason is None  # exactly two minutes: not yet
    silent = step(led(operating=True, turn_ended=False), still, 3 * MINUTE + timedelta(seconds=1))
    assert (silent.wait_reason, silent.silent_since) == ("silent", NOW + MINUTE)


def test_the_text_of_the_quick_checks_names_the_repository_s_own_test() -> None:
    order = order_of(step(led(), State()))
    own = texts.text(order, "DFXswiss/agent", 7)
    assert "tests/platform/test_ci_plan.py" in own
    assert HEAD in own
    assert "Start no review and no light check" in own
    assert "test_ci_plan" not in texts.text(order, REPO, 7)


def test_every_review_and_closing_job_says_what_never_holds_a_step() -> None:
    both = {"review1": clean(1), "review2": clean(2)}
    review1 = step(led(), delivered(step(led(), State())), MINUTE)
    review2 = step(led(review1=clean(1)), State())
    closing = step(led(**both, ci="success"), State())
    for state, kind in ((review1, "review_1"), (review2, "review_2"), (closing, "closing")):
        order = order_of(state)
        assert order.kind == kind
        assert texts.LEADS in texts.text(order, REPO, 7)
        assert texts.LEADS not in texts.text(replace(order, leads=False), REPO, 7)


def test_the_audit_takes_every_step_and_reason() -> None:
    properties = DETAIL_SCHEMAS["task.mode_driver"]["properties"]
    assert set(machine.NAMED) <= set(properties["reason"][0]["enum"])
    assert "quick_checks" in properties["job"][0]["enum"]


def test_the_replay_of_2488() -> None:
    """DFXswiss/agent#2488 stood still for hours: after a clean Review 1 its session repaired to-dos (its turn ran), so
    nobody ordered Review 2; its checks were red only through an outdated base. Led by the hub the same facts give a job
    at every point: the quick checks, Review 1, Review 2 while the turn runs, the fix job that compares with the base
    first, the merge of the base the moment it conflicts, and the closing."""
    reviewed = "8ab5ab98".ljust(40, "0")
    final = "00779f61b6fccf143a7e1d72162f801fd1c4ee4f"
    state = delivered(step(led(head=reviewed), State()))
    assert order_of(state).kind == "quick_checks"
    state = delivered(step(led(head=reviewed), state, 10 * MINUTE))
    assert order_of(state).kind == "review_1"
    # Review 1 is clean and the session works on: Review 2 is ordered in the same pass
    working = led(head=reviewed, review1=clean(1, NOW + 40 * MINUTE), turn_ended=False)
    state = step(working, state, 41 * MINUTE)
    assert (state.step, order_of(state).kind) == ("review_2", "review_2")
    assert texts.LEADS in texts.text(order_of(state), "DFXswiss/agent", 2488)
    # the checks are red through the outdated base: Review 2 does not hold the fix, which looks at the base first
    red = led(head=reviewed, review1=clean(1, NOW + 40 * MINUTE), ci="failure")
    state = delivered(step(red, delivered(state), 50 * MINUTE))
    assert (state.step, order_of(state).kind, state.running) == ("fixing", "fix_checks", 2)
    assert texts.BASE_STEP in texts.text(order_of(state), "DFXswiss/agent", 2488)
    # the base moves on and conflicts before the fix came: ordered at once
    state = delivered(step(replace(red, mergeable="conflict", turn_ended=False), state, 55 * MINUTE))
    assert order_of(state).kind == "conflict"
    # the merge of the base is a new head, whose steps run to the end
    state = delivered(step(led(head=final), state, 60 * MINUTE))
    assert (order_of(state).kind, order_of(state).head) == ("quick_checks", final)
    state = delivered(step(led(head=final), state, 65 * MINUTE))
    found = led(head=final, review1=clean(1, NOW + 90 * MINUTE))
    state = delivered(step(found, state, 91 * MINUTE))
    assert order_of(state).kind == "review_2"
    ready = replace(found, review2=clean(2, NOW + 120 * MINUTE), ci="success")
    state = delivered(step(ready, state, 121 * MINUTE))
    assert order_of(state).kind == "closing"
    merged = step(replace(ready, open=False), state, 130 * MINUTE)
    assert merged.step == "closed"
