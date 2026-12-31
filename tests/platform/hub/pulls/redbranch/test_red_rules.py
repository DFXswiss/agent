"""What the stored checks of a branch's head say (`agent_hub.pulls.redbranch.rules`, ADR-4679): no verdict, green, or
red with its causes. Pure functions, no database."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_hub.pulls.redbranch import rules
from agent_hub.pulls.redbranch.rules import Cause, Check, Entry, Facts, Rule, Verdict

NOW = datetime(2026, 12, 31, 2, 0, tzinfo=UTC)
SEEN = NOW - timedelta(minutes=30)
RULE = Rule("heavy results", "times", frozenset({"develop"}), frozenset({"check"}), timedelta(minutes=60))
ROW = Entry("test-results", "repository/contracts", NOW - timedelta(minutes=5))


def ago(minutes: float) -> datetime:
    return NOW - timedelta(minutes=minutes)


def run(name: str, conclusion: str | None = "success", minutes: float | None = 10, number: int = 1) -> Check:
    return Check("check_run", "ci", name, number, conclusion, None if minutes is None else ago(minutes))


def status(name: str, conclusion: str | None = "success", minutes: float = 10) -> Check:
    return Check("status", "", name, 1, conclusion, ago(minutes))


def judge(*checks: Check, now: datetime = NOW, **facts: Any) -> Verdict | None:
    values: dict[str, Any] = {"branch": "develop", "seen_at": SEEN, "checks": checks, **facts}
    return rules.judge(Facts(**values), now)


def said(verdict: Verdict | None) -> list[tuple[str, str]] | None:
    return None if verdict is None else [(cause.kind, cause.reason) for cause in verdict.causes]


def test_a_head_without_a_result_of_all_its_checks_has_no_verdict() -> None:
    assert judge() is None
    assert judge(run("types"), run("tests", None)) is None
    assert judge(run("types", "failure"), run("tests", "queued")) is None  # not even a red one: more may fail
    assert judge(run("types"), running=True) is None  # between two jobs of a run no check says that it goes on
    assert judge(status("agent/hub")) is None  # the hub's own status is no check


def test_a_head_is_green_once_all_its_checks_passed_for_a_minute() -> None:
    passed = (run("types", minutes=9), run("tests", "skipped", 0.5), status("lint", "neutral"))
    assert judge(*passed) is None
    assert judge(*passed, now=NOW + timedelta(minutes=1)) == Verdict(ago(0.5))
    found = judge(run("types", minutes=None))
    assert found == Verdict(SEEN)  # GitHub named no time
    assert found is not None
    assert (found.state, found.kinds) == ("green", [])


def test_a_time_ahead_of_the_clock_counts_as_now() -> None:
    assert judge(run("types", minutes=-5)) is None
    found = judge(run("types", "failure", -5))
    assert found is not None
    assert found.since == NOW


def test_a_failed_check_is_a_defect_of_the_code() -> None:
    found = judge(run("tests", "failure", 7), run("types", "failure", 8), run("lint"))
    assert found == Verdict(ago(8), (Cause("code", "failed_check", ago(8)),), ("tests", "types"))
    assert found.state == "red"


def test_a_run_a_newer_one_replaced_counts_no_more() -> None:
    assert said(judge(run("tests", "cancelled", 20, 1), run("tests", number=2))) == []
    assert said(judge(run("tests", "failure", 20, 1), run("tests", number=2))) == []
    assert judge(run("tests", "cancelled", 20, 1), run("tests", None, number=2)) is None


def test_a_cancelled_run_waits_for_the_push_that_cancelled_it_and_is_unclear_then() -> None:
    assert judge(run("tests", "cancelled", 9), run("lint")) is None
    assert said(judge(run("tests", "cancelled", 10), run("lint"))) == [("unclear", "cancelled")]


def test_a_check_that_failed_before_the_runs_were_cancelled_names_its_cause() -> None:
    found = judge(run("types", "failure", 5), run("tests", "cancelled", 4), run("check", "failure", 3))
    assert said(found) == [("code", "failed_check")]
    assert found is not None
    assert found.checks == ("check", "tests", "types")
    # what failed after the cancellation may only follow from it
    assert said(judge(run("tests", "cancelled", 15), run("check", "failure", 14))) == [("unclear", "cancelled")]
    assert said(judge(run("tests", "cancelled", 15), run("check", "failure", None))) == [("unclear", "cancelled")]


@pytest.mark.parametrize("conclusion", ["timed_out", "startup_failure"])
def test_a_stopped_run_is_a_failure_of_the_infrastructure(conclusion: str) -> None:
    found = judge(run("tests", conclusion, 9), run("check", "failure", 8), run("lint", "cancelled", 8))
    assert found == Verdict(
        ago(9), (Cause("infrastructure", "stopped_run", ago(9)),), ("check", "lint", "tests")
    )
    both = judge(run("types", "failure", 12), run("tests", conclusion, 9))
    assert said(both) == [("code", "failed_check"), ("infrastructure", "stopped_run")]
    assert said(judge(run("tests", conclusion, None))) == [("infrastructure", "stopped_run")]


def test_a_run_that_never_ends_is_a_failure_of_the_infrastructure() -> None:
    late = SEEN + rules.STUCK
    assert judge(run("tests", None), now=late - timedelta(seconds=1)) is None
    assert said(judge(run("tests", None), now=late)) == [("infrastructure", "unfinished_run")]
    assert said(judge(run("tests"), running=True, now=late)) == [("infrastructure", "unfinished_run")]
    found = judge(run("tests", None), run("types", "failure"), now=SEEN + RULE.stuck, rule=RULE)  # the setting says when
    assert said(found) == [("code", "failed_check"), ("infrastructure", "unfinished_run")]


@pytest.mark.parametrize("conclusion", ["error", "action_required"])
def test_a_check_neither_failed_nor_passed_is_unclear(conclusion: str) -> None:
    assert said(judge(run("tests", conclusion))) == [("unclear", "check_error")]


def test_a_failure_on_a_commit_that_was_green_is_unclear() -> None:
    assert said(judge(run("tests", "failure"), was_green=True)) == [("unclear", "passed_before")]


def test_a_failed_check_of_a_list_names_its_rows_and_no_defect_of_the_code() -> None:
    other = Entry("response-times", "GET /v1/me")
    checks = (status("heavy results", "failure", 6), status("times"), run("check", "failure", 5), run("types"))
    found = judge(*checks, rule=RULE, entries=[other, ROW])
    assert found == Verdict(
        ago(6), (Cause("rows", "list_check_failed", ago(6), (ROW,)),), ("check", "heavy results")
    )
    # both at once: what no list turns red is a cause of its own
    both = judge(*checks[:-1], run("types", "failure", 7), rule=RULE, entries=[ROW])
    assert said(both) == [("code", "failed_check"), ("rows", "list_check_failed")]
    # with both lists red the rows of both are named
    lists = judge(status("heavy results", "failure"), status("times", "failure"), rule=RULE, entries=[other, ROW])
    assert lists is not None
    assert lists.causes[0].entries == (other, ROW)


def test_a_list_is_judged_only_on_its_branches_and_only_by_a_status() -> None:
    failed = status("heavy results", "failure")
    assert said(judge(failed, branch="staging", rule=RULE)) == [("code", "failed_check")]
    assert said(judge(run("heavy results", "failure"), rule=RULE)) == [("code", "failed_check")]


def test_a_row_that_expires_after_the_checks_passed_makes_the_branch_red() -> None:
    passed = (status("heavy results"), status("times"), run("types"))
    found = judge(*passed, rule=RULE, entries=[ROW], was_green=True)
    assert found == Verdict(ago(5), (Cause("rows", "row_expired", ago(5), (ROW,)),))
    # a row that did not pass before is no news: the check of the lists passed with it
    old = Entry("test-results", "old", ago(20))
    unknown = Entry("test-results", "unknown")
    assert said(judge(*passed, rule=RULE, entries=[old, unknown])) == []
    # a head whose checks of the lists did not run says nothing about them as long as nothing fails
    assert said(judge(run("types"), rule=RULE, entries=[ROW])) == []


def test_a_failure_before_the_check_of_the_lists_ran_names_the_failing_rows_too() -> None:
    found = judge(run("types", "failure"), rule=RULE, entries=[ROW])
    assert said(found) == [("code", "failed_check"), ("rows", "row_expired")]
    assert said(judge(run("types", "failure"), rule=RULE)) == [("code", "failed_check")]


def test_failing_rows_without_a_rule_leave_the_cause_open() -> None:
    found = judge(run("types", "failure"), entries=[ROW])
    assert found == Verdict(ago(10), (Cause("unclear", "rows_unjudged", ago(10), (ROW,)),), ("types",))


def test_the_names_of_the_red_checks_are_bounded() -> None:
    found = judge(*(run(f"check {number:03d}", "failure") for number in range(rules.CHECKS_MAX + 1)))
    assert found is not None
    assert len(found.checks) == rules.CHECKS_MAX
