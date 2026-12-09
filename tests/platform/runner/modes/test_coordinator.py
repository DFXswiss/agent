"""U-RUN-modes-coordinator (ADR-840 section 3): the driver of the working mode `coordinator` - every step of its
machine as a deterministic function of the driver state, the turn of the main session, the task's pull requests and
the task's records."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_runner.modes import coordinator as c
from agent_runner.modes.coordinator import CoordinatorDriver, decide
from agent_runner.modes.steps import START, Current, Record, Step

REPO = "example-org/example-repo"
NUMBER = 42
HEAD = "a" * 40
HEAD2 = "b" * 40
CHILD1 = "0193000c-0000-7000-8000-000000000101"
CHILD2 = "0193000c-0000-7000-8000-000000000102"
TASK = "0193000c-0000-7000-8000-000000000002"
CHOOSER = "0193000c-0000-7000-8000-000000000005"
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
EPOCH = int((NOW - timedelta(days=1)).timestamp())
PULLS = frozenset({(REPO, NUMBER)})
READ_OP = (c.READ, {"repo": REPO, "number": NUMBER, "brief": True})
REVIEWS_OP = (c.REVIEWS, {"repo": REPO, "number": NUMBER})
_ids = iter(range(1, 10_000))


def ago(minutes: float) -> datetime:
    return NOW - timedelta(minutes=minutes)


def ts(when: datetime) -> int:
    return int(when.timestamp())


def record(
    op_type: str,
    params: Mapping[str, Any],
    result: Mapping[str, Any] | None,
    at: datetime,
    *,
    state: str = "succeeded",
    updated: datetime | None = None,
) -> Record:
    return Record(f"op-{next(_ids)}", op_type, state, params, result, at, updated or at)


def read(
    at: datetime,
    head: str = HEAD,
    *,
    state: str = "open",
    mergeable: Any = True,
    checks: Any = "pending",
    number: int = NUMBER,
    brief: Any = True,
    op_state: str = "succeeded",
) -> Record:
    result = {"number": number, "state": state, "head": {"ref": "feature", "sha": head}, "mergeable": mergeable}
    if checks is not None:  # the brief answer's `checks` (`github/pulls.py`): absent when GitHub refused reading them
        result["checks"] = {"state": checks}
    params = {"repo": REPO.upper(), "number": number, "brief": brief}
    return record(c.READ, params, result, at, state=op_state)


def run(n: int, at: datetime, head: str = HEAD, child: str | None = CHILD1, *, state: str = "succeeded") -> Record:
    purpose = c.PURPOSE.format(run=n, repo=REPO, number=NUMBER, short=head[: c.SHORT])
    return record(c.START_RUN, {"purpose": purpose, "prompt": "p"}, None if child is None else {"session_id": child},
                  at, state=state)


def reviews(at: datetime, *verdicts: tuple[str, str, str], number: int = NUMBER) -> Record:
    items = [
        {
            "verdict_id": f"0193000c-0000-7000-8000-0000000002{index:02d}",
            "session_id": child,
            "profile": None,
            "outcome": outcome,
            "head_sha": head,
            "created_at": "2026-12-09T11:00:00.000Z",
        }
        for index, (child, head, outcome) in enumerate(verdicts)
    ]
    result = {"number": number, "head_sha": HEAD, "reviews": [], "verdicts": items, "truncated": False}
    return record(c.REVIEWS, {"repo": REPO, "number": number}, result, at)


def push(finished: datetime, op_type: str = "github.push", state: str = "succeeded") -> Record:
    return record(op_type, {"repo": REPO}, {"sha": HEAD}, finished - timedelta(seconds=5), state=state,
                  updated=finished)


def current(
    step: str,
    records: Sequence[Record] = (),
    *,
    turn_ended: bool = True,
    pulls: frozenset[tuple[str, int]] = PULLS,
    **counters: int,
) -> Current:
    ordered = sorted(records, key=lambda item: item.created_at, reverse=True)
    return Current(TASK, c.MODE, CHOOSER, step, {"epoch": EPOCH, **counters}, NOW, turn_ended, ordered, pulls)


def question(reason: str) -> tuple[str, Mapping[str, Any]]:
    text = c.QUESTION.format(repo=REPO, number=NUMBER, reason=c.REASONS[reason])
    return (c.ASK, {"question": text})


def stop(child: str) -> tuple[str, Mapping[str, Any]]:
    return (c.STOP_RUN, {"session_id": child})


def start_params(n: int, head: str = HEAD) -> Mapping[str, Any]:
    return {
        "purpose": f"coordinator run {n} {REPO}#{NUMBER} {head[:12]}",
        "prompt": c.PROMPT.format(run=n, repo=REPO, number=NUMBER, head=head, ordinal=c.ORDINALS[n]),
    }


def counters(**values: int) -> dict[str, int]:
    return {"epoch": EPOCH, **values}


# -- start and the read after the last push


def test_without_a_pull_request_the_driver_rests_and_reads_nothing() -> None:
    assert decide(current(START, pulls=frozenset())) == Step(START, counters(), c.POLL)
    started = decide(Current(TASK, c.MODE, CHOOSER, START, {}, NOW))
    assert started == Step(START, {"epoch": ts(NOW)}, c.POLL)


def test_without_a_time_the_pass_takes_the_clock() -> None:
    step = decide(Current(TASK, c.MODE, CHOOSER, START, {}))
    assert step.step == START
    assert step.counters["epoch"] >= ts(NOW)


def test_the_pull_request_with_the_highest_number_is_driven() -> None:
    pulls = frozenset({(REPO, 7), (REPO, NUMBER), ("example-org/other", 3)})
    assert decide(current(START, pulls=pulls)) == Step(c.OBSERVE, counters(), c.POLL, (READ_OP,))


def test_without_a_read_after_the_last_push_the_step_reads_first() -> None:
    stale = [read(ago(10)), push(ago(5))]
    assert decide(current(c.REVIEW_1, stale)) == Step(c.REVIEW_1, counters(), c.POLL, (READ_OP,))
    rebased = [read(ago(10)), push(ago(5), "github.rebase")]
    assert decide(current(c.CHECKS, rebased)).requests == (READ_OP,)
    # a failed push and a read that is not ours do not count
    others = [
        read(ago(10)),
        push(ago(5), state="failed"),
        read(ago(1), number=7),
        read(ago(1), brief=False),
        read(ago(1), op_state="failed"),
        record(c.READ, {"repo": REPO, "number": NUMBER, "brief": True}, {"state": "open", "head": "x"}, ago(1)),
        record(c.READ, {"repo": REPO, "number": NUMBER, "brief": True}, None, ago(1)),
    ]
    assert decide(current(c.OBSERVE, others)).requests[0][0] == c.START_RUN  # the read of ago(10) is the head


def test_no_new_read_while_one_is_on_its_way() -> None:
    on_its_way = [read(ago(10)), push(ago(5)), read(ago(1), op_state="executing")]
    assert decide(current(c.OBSERVE, on_its_way)) == Step(c.OBSERVE, counters(), c.POLL)


def test_reads_that_keep_failing_ask_the_person() -> None:
    failing = [read(ago(minute), op_state="failed") for minute in range(1, c.READS_FAILED + 1)]
    assert decide(current(c.OBSERVE, failing)) == Step(
        c.ASKED, counters(since=ts(NOW)), c.CLOSED_POLL, (question("no_read"), READ_OP)
    )
    # asked already: one read an hour
    assert decide(current(c.ASKED, failing)) == Step(c.ASKED, counters(), c.CLOSED_POLL, (READ_OP,))
    # fewer failures, or a waiting step: a read, every hour where nothing is expected soon
    assert decide(current(c.OBSERVE, failing[1:])).requests == (READ_OP,)
    assert decide(current(c.DONE, failing[1:])) == Step(c.DONE, counters(), c.CLOSED_POLL, (READ_OP,))


def test_checks_in_another_shape_are_unknown() -> None:
    odd = record(
        c.READ,
        {"repo": REPO, "number": NUMBER, "brief": True},
        {"state": "open", "head": {"sha": HEAD}, "mergeable": True, "checks": "success"},
        ago(1),
    )
    records = [*passed_runs(), odd]
    assert decide(current(c.CHECKS, records, since=ts(ago(30)))) == Step(
        c.CHECKS, counters(since=ts(ago(30))), c.POLL, (READ_OP,)
    )
    numbered = record(
        c.READ,
        {"repo": REPO, "number": NUMBER, "brief": True},
        {"state": "open", "head": {"sha": HEAD}, "checks": {"state": 1}},
        ago(1),
    )
    assert decide(current(c.CHECKS, [*passed_runs(), numbered], since=ts(ago(30)))).step == c.CHECKS


# -- closed and reopened


def test_a_closed_pull_request_is_read_every_hour_and_its_running_review_child_stopped() -> None:
    closed = [read(ago(1), state="closed")]
    assert decide(current(c.OBSERVE, closed)) == Step(c.CLOSED, counters(), c.CLOSED_POLL, (READ_OP,))
    during = [run(1, ago(20)), read(ago(1), state="closed")]
    assert decide(current(c.REVIEW_1, during)) == Step(
        c.CLOSED, counters(), c.CLOSED_POLL, (stop(CHILD1), READ_OP)
    )
    assert decide(current(c.REVIEW_2, during)).requests == (READ_OP,)  # run 2 has no child yet


def test_a_reopened_pull_request_starts_the_review_runs_again() -> None:
    """The children of the runs were stopped at `closed`: a new `epoch` leaves those runs behind."""
    step = decide(current(c.CLOSED, [run(1, ago(30)), read(ago(1))]))
    assert (step.step, step.requests[0]) == (c.REVIEW_1, (c.START_RUN, start_params(1)))
    assert step.counters["epoch"] == ts(NOW)


# -- observe


def test_observe_waits_for_the_end_of_the_turn() -> None:
    assert decide(current(c.OBSERVE, [read(ago(1))], turn_ended=False)) == Step(
        c.OBSERVE, counters(), c.POLL, (READ_OP,)
    )


def test_a_conflict_hands_github_merge_base_to_the_session_and_counts_a_round() -> None:
    step = decide(current(c.OBSERVE, [read(ago(1), mergeable=False)]))
    merge = (c.MERGE_BASE, {"repo": REPO, "number": NUMBER})
    assert step == Step(c.CONFLICT, counters(since=ts(NOW), rounds=1), c.POLL, (merge,), wake=True)
    # a conflict that comes back after every push ends with a question to the person
    limit = decide(current(c.OBSERVE, [read(ago(1), mergeable=False)], rounds=c.ROUNDS))
    assert limit.requests == (question("rounds"), READ_OP)


def test_a_new_head_starts_review_run_1_with_the_fixed_prompt() -> None:
    step = decide(current(c.OBSERVE, [read(ago(1), mergeable=None, checks=None)]))
    assert step == Step(
        c.REVIEW_1,
        counters(since=ts(NOW), retries=0),
        c.POLL,
        ((c.START_RUN, start_params(1)), READ_OP, REVIEWS_OP),
    )
    prompt = step.requests[0][1]["prompt"]
    assert "Read CONTRIBUTING.md and REVIEW.md at the base revision." in prompt
    assert '"a38_review": true' in prompt
    assert "first run" in prompt
    assert HEAD in prompt
    assert "profile" not in step.requests[0][1]  # the child can post the A38 comment (ADR-840 section 3)


@pytest.mark.parametrize(
    ("records", "expected"),
    [
        # run 1 could not be started
        ([run(1, ago(30), state="failed")], "asked"),
        # run 1 without a verdict yet: followed again, waiting since its start
        ([run(1, ago(30))], "review_1"),
        # run 1 rejected and the turn ended without a push
        ([run(1, ago(30)), reviews(ago(2), (CHILD1, HEAD, "rejected"))], "fixing"),
        # run 1 passed, run 2 missing
        ([run(1, ago(30)), reviews(ago(2), (CHILD1, HEAD, "passed"))], "review_2"),
        # run 2 could not be started
        ([run(1, ago(30)), run(2, ago(20), child=None, state="denied"), reviews(ago(2), (CHILD1, HEAD, "passed"))],
         "asked"),
        # run 2 without a verdict
        ([run(1, ago(30)), run(2, ago(20), child=CHILD2), reviews(ago(2), (CHILD1, HEAD, "passed"))], "review_2"),
        # run 2 rejected
        (
            [run(1, ago(30)), run(2, ago(20), child=CHILD2),
             reviews(ago(2), (CHILD1, HEAD, "passed"), (CHILD2, HEAD, "rejected"))],
            "fixing",
        ),
        # both passed
        (
            [run(1, ago(30)), run(2, ago(20), child=CHILD2),
             reviews(ago(2), (CHILD1, HEAD, "passed"), (CHILD2, HEAD, "passed"))],
            "checks",
        ),
    ],
)
def test_observe_follows_the_review_runs_of_the_head(records: list[Record], expected: str) -> None:
    step = decide(current(c.OBSERVE, [*records, read(ago(1))]))
    assert step.step == expected
    assert step.wake is False


def test_observe_details() -> None:
    following = decide(current(c.OBSERVE, [run(1, ago(30)), read(ago(1))]))
    assert following == Step(c.REVIEW_1, counters(since=ts(ago(30))), c.POLL, (READ_OP, REVIEWS_OP))
    second = decide(current(c.OBSERVE, [run(1, ago(30)), reviews(ago(2), (CHILD1, HEAD, "passed")), read(ago(1))]))
    assert second.requests[:2] == (stop(CHILD1), (c.START_RUN, start_params(2)))
    asked = decide(current(c.OBSERVE, [run(1, ago(30), state="failed"), read(ago(1))]))
    assert asked.requests == (question("not_started"), READ_OP)
    assert asked.next_in == c.CLOSED_POLL


def test_done_stays_done_and_reads_every_hour() -> None:
    passed = [
        run(1, ago(30)),
        run(2, ago(20), child=CHILD2),
        reviews(ago(2), (CHILD1, HEAD, "passed"), (CHILD2, HEAD, "passed")),
        read(ago(1)),
    ]
    assert decide(current(c.DONE, passed)) == Step(c.DONE, counters(), c.CLOSED_POLL, (READ_OP,))


def test_review_runs_before_the_epoch_and_of_other_pull_requests_do_not_count() -> None:
    other = record(
        c.START_RUN, {"purpose": f"coordinator run 1 {REPO}#7 {HEAD[:12]}"}, {"session_id": CHILD1}, ago(30)
    )
    foreign = record(
        c.START_RUN, {"purpose": f"coordinator run 1 example-org/other#42 {HEAD[:12]}"}, {"session_id": CHILD1}, ago(30)
    )
    unrelated = record(c.START_RUN, {"purpose": "Review pull request 42"}, {"session_id": CHILD1}, ago(30))
    old = run(1, NOW - timedelta(days=2))
    step = decide(current(c.OBSERVE, [other, foreign, unrelated, old, read(ago(1))]))
    assert step.requests[0] == (c.START_RUN, start_params(1))


# -- review runs


def test_a_passed_run_1_starts_run_2_and_stops_its_child() -> None:
    records = [run(1, ago(30)), reviews(ago(2), (CHILD1, HEAD, "passed")), read(ago(1))]
    step = decide(current(c.REVIEW_1, records, turn_ended=False, since=ts(ago(30))))
    assert step == Step(
        c.REVIEW_2,
        counters(since=ts(NOW), retries=0),
        c.POLL,
        (stop(CHILD1), (c.START_RUN, start_params(2)), READ_OP, REVIEWS_OP),
    )
    assert "second run" in step.requests[1][1]["prompt"]


def test_a_passed_run_2_goes_to_the_checks() -> None:
    records = [run(2, ago(30), child=CHILD2), reviews(ago(2), (CHILD2, HEAD, "passed")), read(ago(1))]
    assert decide(current(c.REVIEW_2, records, since=ts(ago(30)))) == Step(
        c.CHECKS, counters(since=ts(NOW)), c.POLL, (stop(CHILD2), READ_OP)
    )


def test_a_rejected_run_wakes_the_session_with_a_fresh_list_of_reviews() -> None:
    records = [run(1, ago(30)), reviews(ago(2), (CHILD1, HEAD, "rejected")), read(ago(1))]
    assert decide(current(c.REVIEW_1, records, rounds=2)) == Step(
        c.FIXING, counters(rounds=3, since=ts(NOW)), c.POLL, (stop(CHILD1), REVIEWS_OP), wake=True
    )


def test_a_rejected_run_beyond_the_round_limit_asks_the_person() -> None:
    records = [run(1, ago(30)), reviews(ago(2), (CHILD1, HEAD, "rejected")), read(ago(1))]
    assert decide(current(c.REVIEW_1, records, rounds=c.ROUNDS)) == Step(
        c.ASKED,
        counters(rounds=c.ROUNDS + 1, since=ts(NOW)),
        c.CLOSED_POLL,
        (stop(CHILD1), question("rounds"), READ_OP),
    )


def test_a_run_without_a_verdict_is_followed_then_started_once_more_then_the_person_is_asked() -> None:
    waiting = [run(1, ago(30)), reviews(ago(2), (CHILD2, HEAD, "passed"), (CHILD1, HEAD2, "passed")), read(ago(1))]
    assert decide(current(c.REVIEW_1, waiting, since=ts(ago(30)))) == Step(
        c.REVIEW_1, counters(since=ts(ago(30))), c.POLL, (REVIEWS_OP, READ_OP)
    )
    late = ts(NOW) - c.REVIEW_WAIT
    again = decide(current(c.REVIEW_1, waiting, since=late))
    assert again == Step(
        c.REVIEW_1,
        counters(since=ts(NOW), retries=1),
        c.POLL,
        (stop(CHILD1), (c.START_RUN, start_params(1)), READ_OP, REVIEWS_OP),
    )
    assert decide(current(c.REVIEW_2, [run(2, ago(30), child=CHILD2), read(ago(1))], since=late, retries=1)) == Step(
        c.ASKED, counters(since=ts(NOW), retries=1), c.CLOSED_POLL, (stop(CHILD2), question("no_verdict"), READ_OP)
    )


def test_a_review_run_that_could_not_start_asks_the_person() -> None:
    records = [run(1, ago(30), child=None, state="failed"), read(ago(1))]
    assert decide(current(c.REVIEW_1, records)).requests == (question("not_started"), READ_OP)


def test_a_new_head_ends_the_run() -> None:
    records = [run(1, ago(30)), read(ago(1), HEAD2)]
    assert decide(current(c.REVIEW_1, records)) == Step(c.OBSERVE, counters(), c.POLL, (stop(CHILD1), READ_OP))
    assert decide(current(c.REVIEW_2, records)) == Step(c.OBSERVE, counters(), c.POLL, (READ_OP,))


def test_verdicts_count_only_from_the_newest_list_of_reviews_of_the_pull_request() -> None:
    records = [
        run(1, ago(30)),
        reviews(ago(20), (CHILD1, HEAD, "passed")),  # older: the newest list decides
        reviews(ago(10), (CHILD1, HEAD, "unknown")),
        reviews(ago(5), (CHILD1, HEAD, "passed"), number=7),  # another pull request
        record(c.REVIEWS, {"repo": REPO, "number": NUMBER}, {"verdicts": None}, ago(4), state="failed"),
        read(ago(1)),
    ]
    assert decide(current(c.REVIEW_1, records, since=ts(ago(30)))).step == c.REVIEW_1
    malformed = [run(1, ago(30)), record(c.REVIEWS, {"repo": REPO, "number": NUMBER}, {"verdicts": "x"}, ago(2)),
                 read(ago(1))]
    assert decide(current(c.REVIEW_1, malformed, since=ts(ago(30)))).step == c.REVIEW_1
    childless = [run(1, ago(30), child=None), reviews(ago(2), (CHILD1, HEAD, "passed")), read(ago(1))]
    assert decide(current(c.REVIEW_1, childless, since=ts(ago(30)))).requests == (REVIEWS_OP, READ_OP)


# -- checks


def passed_runs() -> list[Record]:
    return [
        run(1, ago(40)),
        run(2, ago(30), child=CHILD2),
        reviews(ago(5), (CHILD1, HEAD, "passed"), (CHILD2, HEAD, "passed")),
    ]


def test_green_checks_wake_the_session_for_the_closing_comment() -> None:
    step = decide(current(c.CHECKS, [*passed_runs(), read(ago(1), checks="success")], since=ts(ago(30))))
    assert step == Step(c.DONE, counters(since=ts(ago(30))), c.CLOSED_POLL, (READ_OP,), wake=True)


def test_red_checks_wake_the_session_and_count_a_round() -> None:
    step = decide(current(c.CHECKS, [*passed_runs(), read(ago(1), checks="failure")], since=ts(ago(30))))
    assert step == Step(c.FIXING, counters(since=ts(NOW), rounds=1), c.POLL, (READ_OP,), wake=True)
    limit = decide(current(c.CHECKS, [*passed_runs(), read(ago(1), checks="failure")], rounds=c.ROUNDS))
    assert limit.requests == (question("rounds"), READ_OP)


@pytest.mark.parametrize("checks", ["pending", "none", None])
def test_checks_that_do_not_finish_ask_the_person(checks: Any) -> None:
    records = [*passed_runs(), read(ago(1), checks=checks)]
    assert decide(current(c.CHECKS, records, since=ts(ago(30)))) == Step(
        c.CHECKS, counters(since=ts(ago(30))), c.POLL, (READ_OP,)
    )
    late = decide(current(c.CHECKS, records, since=ts(NOW) - c.CHECKS_WAIT))
    assert late.requests == (question("checks"), READ_OP)


def test_checks_of_a_head_without_its_passed_run_2_go_back_to_observe() -> None:
    assert decide(current(c.CHECKS, [*passed_runs(), read(ago(1), HEAD2)])) == Step(
        c.OBSERVE, counters(), c.POLL, (READ_OP,)
    )


def test_checks_wait_for_the_end_of_the_turn() -> None:
    step = decide(current(c.CHECKS, [*passed_runs(), read(ago(1), checks="success")], turn_ended=False))
    assert step == Step(c.CHECKS, counters(), c.POLL, (READ_OP,))


# -- fixing, conflict, asked


def test_fixing_goes_on_with_a_new_head() -> None:
    since = ts(ago(30))
    records = [run(1, ago(40)), read(ago(31)), push(ago(10)), read(ago(1), HEAD2)]
    step = decide(current(c.FIXING, records, since=since, rounds=1))
    assert (step.step, step.requests[0]) == (c.REVIEW_1, (c.START_RUN, start_params(1, HEAD2)))
    # no read from before the wake is left: a push that finished after it counts as the new head
    pushed = [push(ago(10)), read(ago(1), HEAD2)]
    assert decide(current(c.FIXING, pushed, since=since)).step == c.REVIEW_1


def test_fixing_without_a_push_asks_the_person_after_the_wait() -> None:
    records = [run(1, ago(200)), reviews(ago(150), (CHILD1, HEAD, "rejected")), read(ago(130)), read(ago(1))]
    since = ts(ago(100))  # within FIX_WAIT
    assert decide(current(c.FIXING, records, since=since)) == Step(
        c.FIXING, counters(since=since), c.POLL, (READ_OP,)
    )
    late = ts(NOW) - c.FIX_WAIT
    assert decide(current(c.FIXING, records, since=late)).requests == (question("no_push"), READ_OP)
    # nothing at all before the wake and no push: the same head
    assert decide(current(c.FIXING, [read(ago(1))], since=late)).step == c.ASKED


def test_fixing_judges_the_checks_of_a_reviewed_head_again() -> None:
    since = ts(ago(20))
    before = [*passed_runs(), read(ago(25), checks="failure")]
    green = decide(current(c.FIXING, [*before, read(ago(1), checks="success")], since=since))
    assert green == Step(c.DONE, counters(since=since), c.CLOSED_POLL, (READ_OP,), wake=True)
    pending = decide(current(c.FIXING, [*before, read(ago(1), checks="pending")], since=since))
    assert pending == Step(c.CHECKS, counters(since=ts(NOW)), c.POLL, (READ_OP,))
    red = decide(current(c.FIXING, [*before, read(ago(1), checks="failure")], since=since))
    assert red == Step(c.FIXING, counters(since=since), c.POLL, (READ_OP,))


def test_a_conflict_that_github_no_longer_reports_goes_back_to_observe() -> None:
    since = ts(ago(20))
    records = [*passed_runs(), read(ago(25), mergeable=False), read(ago(1))]
    assert decide(current(c.CONFLICT, records, since=since)) == Step(c.CHECKS, counters(since=ts(NOW)), c.POLL,
                                                                     (READ_OP,))
    still = [read(ago(25), mergeable=False), read(ago(1), mergeable=False)]
    assert decide(current(c.CONFLICT, still, since=since)) == Step(c.CONFLICT, counters(since=since), c.POLL,
                                                                   (READ_OP,))


def test_asked_waits_for_a_new_head_and_then_starts_the_rounds_again() -> None:
    since = ts(ago(20))
    same = [read(ago(25)), read(ago(1))]
    assert decide(current(c.ASKED, same, since=since, rounds=11)) == Step(
        c.ASKED, counters(since=since, rounds=11), c.CLOSED_POLL, (READ_OP,)
    )
    moved = [read(ago(25)), read(ago(1), HEAD2)]
    step = decide(current(c.ASKED, moved, since=since, rounds=11))
    assert (step.step, step.counters["rounds"]) == (c.REVIEW_1, 0)


# -- the driver


def test_the_driver_declares_what_it_needs() -> None:
    driver = CoordinatorDriver()
    assert driver.reads_github is True
    assert driver.pulls is True
    assert driver.watches == frozenset({c.READ, c.REVIEWS, c.START_RUN, "github.push", "github.rebase"})
    assert asyncio.run(driver.step(current(START, pulls=frozenset()))) == Step(START, counters(), c.POLL)
    assert all(len(text) <= 4000 for text in (c.QUESTION.format(repo=REPO, number=NUMBER, reason=r)
                                              for r in c.REASONS.values()))
    longest = c.PURPOSE.format(run=1, repo="a" * 39 + "/" + "b" * 100, number=2_147_483_647, short=HEAD[:12])
    assert len(longest) <= 200  # contracts/ops/objects.json params_subagent_request.purpose
