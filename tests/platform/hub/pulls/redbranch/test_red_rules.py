"""What the stored checks of a branch's head say (`agent_hub.pulls.redbranch.rules`, ADR-4679): no verdict, green, or
red with its causes, and what they leave open. Pure functions, no database."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import product
from typing import Any, NamedTuple

import pytest

from agent_hub.pulls.redbranch import rules
from agent_hub.pulls.redbranch.rules import Cause, Check, Entry, Facts, Held, Rule, Verdict, Wait

NOW = datetime(2026, 12, 31, 2, 0, tzinfo=UTC)
SEEN = NOW - timedelta(minutes=30)
RULE = Rule(
    "heavy results",
    "times",
    frozenset({"develop"}),
    frozenset({"check"}),
    timedelta(minutes=60),
    frozenset({"release gate"}),
)
ROW = Entry("test-results", "repository/contracts", NOW - timedelta(minutes=5))
KNOWN = frozenset({"test-results", "response-times"})


def ago(minutes: float) -> datetime:
    return NOW - timedelta(minutes=minutes)


def run(name: str, conclusion: str | None = "success", minutes: float | None = 10, number: int = 1) -> Check:
    return Check("check_run", "ci", name, number, conclusion, None if minutes is None else ago(minutes))


def status(name: str, conclusion: str | None = "success", minutes: float = 10) -> Check:
    return Check("status", "", name, 1, conclusion, ago(minutes))


def decide(*checks: Check, now: datetime = NOW, **facts: Any) -> Verdict | Wait:
    values: dict[str, Any] = {"branch": "develop", "seen_at": SEEN, "checks": checks, **facts}
    return rules.decide(Facts(**values), now)


def judge(*checks: Check, now: datetime = NOW, **facts: Any) -> Verdict | None:
    values: dict[str, Any] = {"branch": "develop", "seen_at": SEEN, "checks": checks, **facts}
    return rules.judge(Facts(**values), now)


def said(verdict: Verdict | None) -> list[tuple[str, str]] | None:
    return None if verdict is None else [(cause.kind, cause.reason) for cause in verdict.causes]


def unsure(*checks: Check, **facts: Any) -> set[str]:
    found = judge(*checks, **facts)
    assert found is not None
    return set(found.unsure)


def test_a_head_without_a_result_of_all_its_checks_has_no_verdict() -> None:
    assert decide() == Wait()
    assert decide(run("types"), run("tests", None)) == Wait()
    assert judge(run("types", "failure"), run("tests", "queued")) is None  # not even a red one: more may fail
    assert judge(run("types"), running=[ago(1)]) is None  # between two jobs of a run no check says that it goes on
    assert judge(status("agent/hub")) is None  # the hub's own status is no check


def test_a_head_without_a_known_run_is_green_once_all_its_checks_passed_for_a_minute() -> None:
    passed = (run("types", minutes=9), run("tests", "skipped", 0.5), status("lint", "neutral"))
    assert decide(*passed) == Wait(ago(-0.5))
    assert judge(*passed, now=NOW + timedelta(minutes=0.5)) == Verdict(ago(0.5))
    found = judge(run("types", minutes=None))
    assert found == Verdict(SEEN)  # GitHub named no time
    assert found is not None
    assert (found.state, found.kinds) == ("green", [])


def test_a_head_whose_workflow_run_ended_is_green_at_once() -> None:
    assert judge(run("types", minutes=0), ended=True) == Verdict(NOW)
    assert judge(run("types", minutes=0), ended=True, running=[NOW]) is None


def test_a_time_ahead_of_the_clock_counts_as_now() -> None:
    assert judge(run("types", minutes=-5)) is None
    found = judge(run("types", "failure", -5))
    assert found is not None
    assert found.since == NOW


def test_a_failed_check_is_a_defect_of_the_code() -> None:
    found = judge(run("tests", "failure", 7), run("types", "failure", 8), run("lint"))
    names = ("tests", "types")
    assert found == Verdict(ago(8), (Cause("code", "failed_check", ago(8), (), names),), names)
    assert found.state == "red"


def test_a_run_a_newer_one_replaced_counts_no_more() -> None:
    assert said(judge(run("tests", "cancelled", 20, 1), run("tests", number=2))) == []
    assert said(judge(run("tests", "failure", 20, 1), run("tests", number=2))) == []
    assert judge(run("tests", "cancelled", 20, 1), run("tests", None, number=2)) is None


def test_a_cancelled_run_waits_for_the_push_that_cancelled_it_and_is_unclear_then() -> None:
    assert decide(run("tests", "cancelled", 9), run("lint")) == Wait(ago(-1))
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
    cause = Cause("infrastructure", "stopped_run", ago(9), (), ("tests",))
    assert found == Verdict(ago(9), (cause,), ("check", "lint", "tests"))
    both = judge(run("types", "failure", 12), run("tests", conclusion, 9))
    assert said(both) == [("code", "failed_check"), ("infrastructure", "stopped_run")]
    assert said(judge(run("tests", conclusion, None))) == [("infrastructure", "stopped_run")]


def test_a_run_that_never_ends_is_a_failure_of_the_infrastructure() -> None:
    late = ago(10) + rules.STUCK
    assert judge(run("tests", None), now=late - timedelta(seconds=1)) is None
    assert said(judge(run("tests", None), now=late)) == [("infrastructure", "unfinished_run")]
    assert said(judge(run("tests"), running=[ago(10)], now=late)) == [("infrastructure", "unfinished_run")]
    # not even one of its checks began
    assert said(judge(running=[ago(10)], now=late)) == [("infrastructure", "unfinished_run")]
    # the setting says when
    found = judge(run("tests", None), run("types", "failure"), now=ago(10) + RULE.stuck, rule=RULE)
    assert said(found) == [("code", "failed_check"), ("infrastructure", "unfinished_run")]


def test_a_run_is_stuck_from_its_own_start_and_not_from_the_first_look_at_the_head() -> None:
    old = NOW - timedelta(days=2)
    again = run("tests", None, minutes=1)
    assert judge(run("types", minutes=2000), again, seen_at=old) is None  # a re-run on an older head
    assert judge(run("types", minutes=2000), seen_at=old, running=[ago(1)]) is None
    # as long as one run may still end there is no verdict, and the phase begins with the run that did not
    assert judge(run("types"), seen_at=old, running=[ago(130), ago(1)]) is None
    found = judge(run("types"), seen_at=old, running=[ago(130), ago(121)])
    assert found is not None
    assert (said(found), found.since) == ([("infrastructure", "unfinished_run")], ago(130))
    began = Check("check_run", "ci", "tests", 1, None, ago(5), ago(125))
    found = judge(began, seen_at=old)
    assert found is not None
    assert found.since == ago(125)


@pytest.mark.parametrize("conclusion", ["error", "action_required"])
def test_a_check_neither_failed_nor_passed_is_unclear(conclusion: str) -> None:
    assert said(judge(run("tests", conclusion))) == [("unclear", "check_error")]


def test_a_failure_on_a_commit_that_was_green_is_unclear() -> None:
    assert said(judge(run("tests", "failure"), was_green=True)) == [("unclear", "passed_before")]


def test_a_failed_check_of_a_list_names_its_rows_and_no_defect_of_the_code() -> None:
    other = Entry("response-times", "GET /v1/me")
    checks = (status("heavy results", "failure", 6), status("times"), run("check", "failure", 5), run("types"))
    found = judge(*checks, rule=RULE, entries=[other, ROW])
    cause = Cause("rows", "list_check_failed", ago(6), (ROW,), ("heavy results",))
    assert found == Verdict(ago(6), (cause,), ("check", "heavy results"))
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


def test_a_check_of_a_list_without_a_result_is_unclear_unless_something_else_explains_it() -> None:
    lists = (status("heavy results", "error"), status("times"), run("check", "failure"))
    assert said(judge(*lists, rule=RULE)) == [("unclear", "check_error")]
    assert said(judge(*lists, rule=RULE, entries=[ROW])) == [("rows", "row_expired")]
    assert said(judge(*lists, run("types", "failure"), rule=RULE)) == [("code", "failed_check")]


def test_a_check_that_judges_no_branch_counts_neither_as_waiting_nor_as_failed() -> None:
    gate = Check("status", "", "release gate", 1, "pending", ago(1))
    job = Check("check_run", "release gate", "gate run", 1, "failure", ago(1))
    nested = run("release gate / verdict", None, 1)
    assert said(judge(run("types"), gate, job, nested, branch="staging", rule=RULE)) == []
    assert judge(run("types"), gate, branch="staging") is None  # only the repository's rule says so
    assert said(judge(run("release gates", "failure"), rule=RULE)) == [("code", "failed_check")]


def test_a_row_that_expires_after_the_checks_passed_makes_the_branch_red() -> None:
    passed = (status("heavy results"), status("times"), run("types"))
    found = judge(*passed, rule=RULE, entries=[ROW], was_green=True)
    assert found == Verdict(ago(5), (Cause("rows", "row_expired", ago(5), (ROW,)),))
    # a row that did not pass before is no news: the check of the lists passed with it
    old = Entry("test-results", "old", ago(40))
    unknown = Entry("test-results", "unknown")
    assert said(judge(*passed, rule=RULE, entries=[old, unknown])) == []
    # a head whose checks of the lists did not run says nothing about them as long as nothing fails
    assert said(judge(run("types"), rule=RULE, entries=[ROW])) == []


def test_a_row_that_expired_before_the_hub_looked_first_or_while_the_check_ended_is_named() -> None:
    # the check judged the rows some time before GitHub got its status at 10 minutes ago
    between = Entry("test-results", "between", ago(12))
    passed = (status("heavy results"), status("times"))
    assert said(judge(*passed, rule=RULE, entries=[between])) == [("rows", "row_expired")]
    # the first look came after the expiry, as on the hub's first day with this judge
    assert said(judge(*passed, rule=RULE, entries=[ROW], seen_at=ago(1))) == [("rows", "row_expired")]


def test_a_failure_before_the_check_of_the_lists_ran_names_the_failing_rows_too() -> None:
    found = judge(run("types", "failure"), rule=RULE, entries=[ROW])
    assert said(found) == [("code", "failed_check"), ("rows", "row_expired")]
    assert said(judge(run("types", "failure"), rule=RULE)) == [("code", "failed_check")]


def test_failing_rows_without_a_rule_leave_the_cause_open() -> None:
    found = judge(run("types", "failure"), entries=[ROW])
    cause = Cause("unclear", "rows_unjudged", ago(10), (ROW,), ("types",))
    assert found == Verdict(ago(10), (cause,), ("types",))
    assert unsure(run("types", "failure"), entries=[ROW]) == {"code", "rows", "infrastructure"}


def test_a_head_says_which_causes_it_leaves_open() -> None:
    passed = (status("heavy results"), status("times"))
    assert unsure(run("types"), *passed, rule=RULE) == set()
    # behind a red list the checks that turn red with it say nothing about the code
    red = (status("heavy results", "failure"), status("times"))
    assert unsure(run("check", "failure"), *red, rule=RULE) == {"code"}
    assert unsure(run("types"), *red, rule=RULE) == set()
    assert unsure(run("types", "timed_out"), rule=RULE, known=KNOWN) == {"code", "rows", "unclear"}
    assert unsure(run("types"), rule=RULE) == {"rows"}
    assert unsure(run("types", "timed_out")) == {"code", "unclear"}  # no rule: nothing is known of any list


def test_an_unknown_list_closes_no_open_cause_of_the_rows() -> None:
    held = Held("rows", "row_expired", ago(20), (Entry("test-results", "repository/contracts"),))
    early = (status("heavy results", minutes=25), status("times", minutes=25), run("types", minutes=25))
    found = judge(*early, rule=RULE, held=[held], was_green=True)
    assert found == Verdict(ago(20), kept=(held,))
    assert found.state == "red"
    # the hub read the list and no row of it fails
    assert said(judge(*early, rule=RULE, held=[held], known=KNOWN)) == []
    assert judge(*early, rule=RULE, held=[held], known=KNOWN) == Verdict(ago(25))
    # the check of the list passed on a head that came since
    late = (status("heavy results", minutes=15), status("times", minutes=25))
    assert judge(*late, rule=RULE, held=[held], seen_at=ago(18)) == Verdict(ago(15))
    # on a head from before the row expired it may have judged the rows before that
    assert judge(*late, rule=RULE, held=[held]) == Verdict(ago(20), kept=(held,))
    # the check of the other list says nothing about this one
    alone = (run("types"), status("heavy results"))
    assert judge(*alone, rule=RULE, held=[held], seen_at=ago(18)) == Verdict(ago(10))


@pytest.mark.parametrize("seen", [30, 12, 8, 1])
@pytest.mark.parametrize("passed", [30, 12, 8, 1])
def test_a_row_that_expired_opens_a_cause_exactly_where_it_keeps_one_open(seen: float, passed: float) -> None:
    """One boundary for both: else the cause of a row that expired between the first look at the head and the result of
    its check ends and begins anew at every look."""
    row = Entry("test-results", "repository/contracts", ago(10))
    checks = (status("heavy results", minutes=passed), status("times", minutes=passed))
    facts: dict[str, Any] = {"rule": RULE, "entries": [row], "known": KNOWN, "seen_at": ago(seen)}
    first = judge(*checks, **facts)
    assert first is not None
    opened = bool(first.causes)
    assert opened == (min(ago(seen), ago(passed)) < ago(10))
    held = Held("rows", "row_expired", ago(10), (row,))
    again = judge(*checks, **facts, held=[held])
    assert again is not None
    assert (bool(again.causes), again.on, again.kept) == (opened, {"rows"} if opened else set(), ())


def test_a_failed_check_of_a_list_is_over_only_once_it_passed() -> None:
    held = Held("rows", "list_check_failed", ago(20), (), ("heavy results",))
    # the rows the hub knows do not show one that is missing
    found = judge(run("types"), rule=RULE, held=[held], known=KNOWN)
    assert found is not None
    assert found.kept == (held,)
    passed = judge(status("heavy results"), run("types"), rule=RULE, held=[held])
    assert passed is not None
    assert passed.state == "green"


def test_an_open_cause_of_the_code_goes_on_behind_a_stopped_run_until_its_checks_passed() -> None:
    held = Held("code", "failed_check", ago(40), (), ("types",))
    stopped = run("tests", "timed_out")
    found = judge(stopped, held=[held])
    assert found is not None
    assert (said(found), found.kept, found.since) == ([("infrastructure", "stopped_run")], (held,), ago(40))
    found = judge(stopped, run("types"), held=[held])
    assert found is not None
    assert found.kept == ()


def test_the_rows_of_a_list_the_hub_lost_are_named_beside_new_ones() -> None:
    lost = Entry("response-times", "GET /v1/me")
    held = Held("rows", "row_expired", ago(20), (lost,))
    found = judge(status("heavy results", "failure"), rule=RULE, held=[held], entries=[ROW], known={ROW.list})
    assert found is not None
    assert found.causes[0].entries == (lost, ROW._replace(late=True))
    assert found.on == {"rows"}


def test_an_open_cause_goes_on_only_with_a_check_that_named_it() -> None:
    held = Held("code", "failed_check", ago(40), (), ("tests", "types"))
    found = judge(run("types", "failure"), run("tests"), run("lint", "failure"), held=[held])
    assert found is not None
    assert (found.causes[0].checks, found.on) == (("types",), frozenset({"code"}))
    found = judge(run("types"), run("tests"), run("lint", "failure"), held=[held])
    assert found is not None
    assert (found.causes[0].checks, found.on) == (("lint",), frozenset())
    # a run that never ends may have no check to go on by
    stuck = Held("infrastructure", "unfinished_run", ago(400))
    found = judge(running=[ago(300)], held=[stuck])
    assert found is not None
    assert found.on == {"infrastructure"}


def test_a_check_that_turns_red_with_others_names_a_defect_only_alone() -> None:
    lists = (status("heavy results"), status("times"))
    found = judge(*lists, run("check", "failure"), run("types", "failure"), rule=RULE)
    assert found is not None
    assert found.causes[0].checks == ("types",)
    found = judge(*lists, run("check", "failure"), rule=RULE)
    assert found is not None
    assert (found.causes[0].checks, found.causes[0].before_lists) == (("check",), False)


def test_the_statuses_of_the_lists_prove_only_the_steps_before_them() -> None:
    after = replace(RULE, lists_after_checks=True)
    red = (status("heavy results", "failure"), status("times"), run("check", "failure"))
    before = Held("code", "failed_check", ago(40), (), ("check",), before_lists=True)
    beside = before._replace(before_lists=False)
    for rule, held, kept in ((after, before, ()), (after, beside, (beside,)), (RULE, beside, (beside,))):
        found = judge(*red, rule=rule, held=[held])
        assert found is not None
        assert (said(found), found.kept) == ([("rows", "list_check_failed")], kept)
    # one of the two statuses may come from a start by hand, so it proves nothing
    found = judge(red[0], red[2], rule=after, held=[before])
    assert found is not None
    assert found.kept == (before,)
    # on the head that named the cause they only came later
    late = judge(status("heavy results"), *red[1:], rule=after, held=[before._replace(here=True)])
    assert late is not None
    assert (late.on, late.causes[0].before_lists) == (frozenset({"code"}), False)


CODE = Held("code", "failed_check", ago(40), (), ("tests", "types"))
AGAIN = Held("unclear", "passed_before", ago(40), (), ("types",), unbrought=True)
EARLY = Held("code", "failed_check", ago(40), (), ("check",), before_lists=True)
BESIDE = EARLY._replace(before_lists=False)
STATIC = run("check", "failure", 20)
WEB = run("web", "failure", 20)
RED_LIST = (status("heavy results", "failure"), status("times"))
GREEN_LISTS = (status("heavy results"), status("times"))


@pytest.mark.parametrize(
    ("held", "checks", "left"),
    [
        # a check outside the carriers: failed, passed, without a result, no longer there
        (CODE, (run("types", "failure"), run("tests")), ("types",)),
        (CODE, (run("types"), run("tests"), WEB), ()),
        (CODE, (run("types", "cancelled", 15), run("tests"), WEB), ("types",)),
        (CODE, (run("types", "error"), run("tests"), WEB), ("types",)),
        (CODE, (run("types", "timed_out"),), ("tests", "types")),
        (CODE, (run("tests"), WEB), ()),
        # the same for a failure no commit brought
        (AGAIN, (run("types", "failure"), WEB), ("types",)),
        (AGAIN, (run("types", "cancelled", 15),), ("types",)),
        (AGAIN, (run("types", "error"),), ("types",)),
        (AGAIN, (run("types"), WEB), ()),
        (AGAIN, (WEB,), ()),
        # carriers alone, for a defect from before the lists
        (EARLY, (STATIC,), ("check",)),
        (EARLY, (STATIC, WEB), ("check",)),
        (EARLY, (run("check"), WEB), ()),
        (EARLY, (run("check", "cancelled", 15), WEB), ("check",)),
        (EARLY, (*RED_LIST, STATIC), ()),
        (EARLY, (*GREEN_LISTS, STATIC), ()),
        (EARLY, (*RED_LIST[:1], STATIC), ("check",)),
        # and for one that showed beside them
        (BESIDE, (*GREEN_LISTS, STATIC), ("check",)),
        (BESIDE, (*GREEN_LISTS, STATIC, WEB), ("check",)),
        (BESIDE, (*RED_LIST, STATIC), ("check",)),
        (BESIDE, (*GREEN_LISTS, run("check"), WEB), ()),
        (BESIDE, (STATIC,), ()),
        (BESIDE, (STATIC, WEB), ()),
        (BESIDE, (run("check", "cancelled", 15),), ("check",)),
        # not there beside a red list
        (CODE, RED_LIST, ("tests", "types")),
        (BESIDE, RED_LIST, ("check",)),
        # an older status of a list may stand beside a failure on a green commit, so it tells nothing about it
        (AGAIN._replace(checks=("check",)), (STATIC,), ("check",)),
    ],
)
def test_an_open_defect_is_over_only_where_the_head_proves_it(
    held: Held, checks: tuple[Check, ...], left: tuple[str, ...]
) -> None:
    found = judge(*checks, rule=replace(RULE, lists_after_checks=True), held=[held])
    assert found is not None
    named = [cause for cause in found.causes if cause.kind == held.kind and cause.kind in found.on]
    assert [cause.reason for cause in named] == [held.reason for _cause in named]
    going_on = [*(cause.checks for cause in named), *(one.checks for one in found.kept)]
    assert going_on == ([left] if left else [])


def test_on_a_green_commit_every_failure_is_one_no_commit_brought() -> None:
    found = judge(run("types", "failure"), WEB, was_green=True, held=[AGAIN])
    assert found is not None
    assert (said(found), found.causes[0].checks) == ([("unclear", "passed_before")], ("types", "web"))
    # also where failing rows might explain it
    assert said(judge(WEB, was_green=True, entries=[ROW])) == [("unclear", "passed_before")]


def test_a_cause_of_the_rows_keeps_only_those_of_a_list_the_head_leaves_open() -> None:
    lost = Entry("response-times", "GET /v1/me")
    held = Held("rows", "row_expired", ago(20), (Entry(ROW.list, ROW.entry), lost))
    found = judge(run("types", "timed_out"), rule=RULE, held=[held], known={ROW.list})
    assert found is not None
    assert found.kept == (held._replace(entries=(lost,)),)


@pytest.mark.parametrize("reason", ["row_expired", "list_check_failed"])
def test_a_read_list_tells_of_its_rows_where_its_check_has_no_result(reason: str) -> None:
    checks = ("heavy results",) if reason == "list_check_failed" else ()
    held = Held("rows", reason, ago(20), (Entry(ROW.list, ROW.entry),), checks)
    # renewed: over, whatever stopped the check of the list
    found = judge(WEB, rule=RULE, held=[held], known=KNOWN)
    assert found is not None
    assert (said(found), found.kept) == ([("code", "failed_check")], ())
    # it still fails, and nothing else does
    found = judge(run("types"), rule=RULE, held=[held], entries=[ROW], known=KNOWN)
    assert found is not None
    assert (found.state, found.kept) == ("red", (held,))
    # not read: nothing tells
    found = judge(WEB, rule=RULE, held=[held])
    assert found is not None
    assert found.kept == (held,)
    # the check of the other list named the cause too, and nothing says that this list passes
    both = held._replace(checks=("heavy results", "times"))
    for more in (False, True):
        found = judge(WEB, rule=RULE, held=[both._replace(more=more)], known={ROW.list})
        assert found is not None
        assert [(one.entries, one.checks) for one in found.kept] == [((), ("times",))]


def test_a_cause_with_more_rows_than_it_keeps_is_over_once_no_row_of_the_read_list_fails() -> None:
    held = Held("rows", "list_check_failed", ago(20), (Entry(ROW.list, ROW.entry),), ("heavy results",), more=True)
    found = judge(WEB, rule=RULE, held=[held], known=KNOWN)
    assert found is not None
    assert (said(found), found.kept) == ([("code", "failed_check")], ())
    # any other row of the list may be one of those that came with it
    other = Entry(ROW.list, "other")
    found = judge(WEB, rule=RULE, held=[held], known=KNOWN, entries=[other])
    assert found is not None
    assert (found.on, found.causes[1].entries) == (frozenset({"rows"}), (other,))


def test_a_late_row_of_a_read_list_begins_its_own_cause_where_every_check_passed() -> None:
    late = Entry("response-times", "GET /v1/me", late=True)
    held = Held("rows", "list_check_failed", ago(40), (Entry(ROW.list, ROW.entry), late), ("heavy results",))
    found = judge(run("types"), rule=RULE, held=[held], entries=[late._replace(late=False)], known=KNOWN)
    assert found is not None
    assert [(cause.reason, cause.entries) for cause in found.causes] == [("row_expired", (late._replace(late=False),))]
    # no check of the head names it, so the next look at the head says the same
    assert (found.state, found.kinds, found.on, found.kept) == ("red", [], frozenset(), ())


@pytest.mark.parametrize("more", [False, True])
def test_a_late_row_alone_keeps_no_cause_open_and_begins_its_own(more: bool) -> None:
    late = Entry("response-times", "GET /v1/me", late=True)
    held = Held("rows", "list_check_failed", ago(40), (Entry(ROW.list, ROW.entry), late), ("heavy results",), more=more)
    # its list is not read, beside a failed check as on a head where all checks passed
    for check in (WEB, run("types")):
        found = judge(check, rule=RULE, held=[held], known={ROW.list})
        assert found is not None
        (rows,) = [cause for cause in found.causes if cause.kind == "rows"]
        assert (rows.reason, rows.entries) == ("row_expired", (late._replace(late=False),))
        assert (found.on, found.kept, found.unsure >= {"rows"}) == (frozenset(), (), True)
    # its list says that it passes
    found = judge(WEB, rule=RULE, held=[held], known=KNOWN)
    assert found is not None
    assert (said(found), found.kept) == ([("code", "failed_check")], ())
    # while the first row may fail it stays beside it
    found = judge(WEB, rule=RULE, held=[held])
    assert found is not None
    assert found.kept == (held,)


def test_a_head_that_names_rows_of_an_unread_list_leaves_the_others_open() -> None:
    held = Held("rows", "list_check_failed", ago(20), (Entry(ROW.list, ROW.entry),), ("heavy results",))
    assert unsure(*RED_LIST, rule=RULE, held=[held]) == {"rows"}
    assert unsure(*RED_LIST, rule=RULE, held=[held], entries=[ROW], known=KNOWN) == set()


class Part(NamedTuple):
    """One list in the table: how the open cause of the rows holds it - by a row that came with it, by a late row, by
    its check alone, by its late check alone or not at all -, what a new head reads of it, and the result of its check
    there."""

    holds: str
    read: str
    result: str | None


class Case(NamedTuple):
    """One combination; `expired`: no check named the cause of the rows. `early`: the cause of the code is from before
    the lists."""

    parts: tuple[Part, Part]
    static: str | None
    early: bool
    expired: bool


RESULTS: tuple[str | None, ...] = ("success", "failure", None)
LISTED = (("heavy results", "test-results"), ("times", "response-times"))
READS = {
    "row": ("clean", "old", "new", "unread"),
    "late": ("clean", "old", "new", "unread"),
    "check": ("clean", "new", "unread"),
    "late check": ("clean", "new", "unread"),
    "nothing": ("clean", "new", "unread"),
}


def table() -> Iterator[Case]:
    for expired in (False, True):
        shapes = [holds for holds in READS if not (expired and holds == "check")]
        parts = [Part(*part) for holds in shapes for part in product((holds,), READS[holds], RESULTS)]
        for one, two, static, early in product(parts, parts, RESULTS, (False, True)):
            if {one.holds, two.holds} & {"row", "check"}:
                yield Case((one, two), static, early, expired)


def causes_of(case: Case) -> list[Held]:
    """The open causes of the case, one of the rows and one of the code."""
    named = [(check, name, part.holds) for (check, name), part in zip(LISTED, case.parts, strict=True)]
    entries = [Entry(name, "old", late=holds == "late") for _check, name, holds in named if holds in ("row", "late")]
    checks = () if case.expired else tuple(check for check, _name, holds in named if holds in ("row", "check"))
    late = tuple(check for check, _name, holds in named if holds in ("late", "late check"))
    reason = "row_expired" if case.expired else "list_check_failed"
    rows = Held("rows", reason, ago(40), tuple(sorted(entries, key=lambda entry: entry.late)), checks)
    return [EARLY._replace(before_lists=case.early), rows._replace(late_checks=late)]


def head_of(case: Case) -> Facts:
    """The new head of the case."""
    parts = list(zip(LISTED, case.parts, strict=True))
    checks = [status(check, part.result) for (check, _name), part in parts if part.result is not None]
    if case.static is not None:
        checks.append(run("check", case.static))
    entries = [Entry(name, part.read) for (_check, name), part in parts if part.read in ("old", "new")]
    known = frozenset(name for (_check, name), part in parts if part.read != "unread")
    rule = replace(RULE, lists_after_checks=True)
    return Facts("develop", SEEN, checks, entries=entries, known=known, held=causes_of(case), rule=rule)


def stored(facts: Facts, verdict: Verdict) -> dict[str, Held]:
    """The open causes by their kind as the store keeps them after the verdict."""
    old = {held.kind: held for held in facts.held}
    found = {held.kind: held._replace(here=True) for held in verdict.kept}
    for cause in verdict.causes:
        since = old[cause.kind].since if cause.kind in verdict.on else cause.since
        entries = tuple(Entry(entry.list, entry.entry, late=entry.late) for entry in cause.entries)
        named = Held(cause.kind, cause.reason, since, entries, cause.checks, here=True)
        found[cause.kind] = named._replace(before_lists=cause.before_lists, late_checks=cause.late_checks)
    return found


def proven(part: Part) -> bool:
    """Whether the head proves that what the open cause of the rows was named by in this list passes."""
    renewed = part.holds == "row" and part.read in ("clean", "new")
    return part.result == "success" or part.holds in ("late", "late check", "nothing") or renewed


def code_may_end(case: Case) -> bool:
    """Whether a row of the ADR's tables ends the open cause of the code, which the check `check` named."""
    results = [part.result for part in case.parts]
    if case.static == "success" or (case.early and None not in results):
        return True
    if case.static is None:
        return "failure" not in results
    return not case.early and None in results


def assert_no_row_is_lost(case: Case, after: dict[str, Held], goes_on: bool) -> None:
    """What the head does not prove stays named, each row as one that came with the cause or as a late one."""
    rows = after.get("rows")
    entries = () if rows is None else rows.entries
    for (check, name), part in zip(LISTED, case.parts, strict=True):
        found = {entry.entry: entry.late for entry in entries if entry.list == name}
        if part.holds == "late" and part.read in ("old", "unread") and part.result != "success":
            assert found.get("old") is goes_on, case
        if part.holds == "late check" and part.result != "success":
            assert rows is not None, case
            assert check in (rows.late_checks if goes_on else rows.checks), case
        if not proven(part):
            assert rows is not None, case
            assert found.get("old") is False if part.holds == "row" else found or check in rows.checks, case
        if goes_on and "new" in found:
            assert found["new"] is (part.holds != "check"), case


def test_every_combination_of_open_causes_and_a_new_head_keeps_the_promises_of_the_rule() -> None:
    """An open cause of the rows and one of the code, and every head that may follow. The expected values are the
    invariants of ADR-4679 and none of a single combination."""
    cases = list(table())
    assert len(cases) == 15390
    for case in cases:
        facts = head_of(case)
        verdict = rules.judge(facts, NOW)
        if verdict is None:
            assert not facts.checks, case
            continue
        going = verdict.on | {held.kind for held in verdict.kept}
        after = stored(facts, verdict)
        # a cause ends only with a proof, and so nothing it holds begins another one
        assert "rows" in going or all(proven(part) for part in case.parts), case
        assert "code" in going or code_may_end(case), case
        # the branch is green only without an open cause and without a red check
        failed = any(check.conclusion == "failure" for check in facts.checks)
        assert (verdict.state == "red") is bool(after), case
        assert after or not failed, case
        assert_no_row_is_lost(case, after, "rows" in going)
        # the same facts judged again change nothing
        again = replace(facts, held=list(after.values()), was_green=verdict.state == "green")
        second = rules.judge(again, NOW)
        assert second is not None, case
        assert (second.state, second.kinds, second.unsure) == (verdict.state, verdict.kinds, verdict.unsure), case
        assert second.on | {held.kind for held in second.kept} == set(after), case
        assert stored(again, second) == after, case


FIRST_LIST: tuple[tuple[str, str | None], ...] = (
    ("old", "failure"),
    ("unread", "failure"),
    ("old", None),
    ("unread", None),
    ("clean", None),
    ("clean", "success"),
)
SECOND_LIST = tuple(product(("clean", "unread"), RESULTS))


def test_over_successive_heads_a_late_list_check_goes_with_no_older_row() -> None:
    """A row of the first list fails, then over two heads the check of the second one, of which the hub never knows a
    row: as long as the row may fail its cause goes on with that check as a late one, and then the check has its own."""
    heads = list(product(FIRST_LIST, SECOND_LIST))
    start = Held("rows", "list_check_failed", ago(40), (Entry(ROW.list, "old"),), ("heavy results",))
    for way in product(heads, repeat=2):
        held, late = start, False
        for (read, result), (other, second) in way:
            listed = ((ROW.list, read, "heavy results", result), ("response-times", other, "times", second))
            checks = [run("types"), *(status(name, said) for _list, _read, name, said in listed if said is not None)]
            entries = [Entry(ROW.list, "old")] if read == "old" else []
            known = frozenset(name for name, seen, _check, _said in listed if seen != "unread")
            found = judge(*checks, rule=RULE, held=[held], entries=entries, known=known)
            assert found is not None, way
            late = second == "failure" or (late and second is None)
            goes_on = "rows" in found.on | {one.kind for one in found.kept}
            assert goes_on is (read != "clean"), way
            after = stored(Facts("develop", SEEN, checks, held=[held]), found).get("rows")
            named = ("times",) if late else ()
            if not goes_on:
                assert (() if after is None else (*after.checks, *after.late_checks)) == named, way
                assert after is None or after.entries == (), way
                break
            assert after is not None, way
            assert (after.entries, after.late_checks) == (start.entries, named), way
            held = after


@pytest.mark.parametrize(
    ("checks", "names", "early", "expected"),
    [
        ((run("types", "failure"),), {"types"}, False, True),
        ((run("types"),), {"types"}, False, False),
        ((run("types", "timed_out"),), {"types"}, False, None),
        ((), {"types"}, False, None),
        # the checks that turn red with others: one that passed rules the defect out
        ((run("check"),), {"check"}, False, False),
        ((status("heavy results"), status("times"), run("check", "failure")), {"check"}, False, True),
        ((status("heavy results", "failure"), status("times"), run("check", "failure")), {"check"}, False, None),
        ((status("heavy results"), status("times"), run("check", "failure")), {"check"}, True, False),
        ((run("check", "failure"),), {"check"}, True, True),
        ((run("check", "failure"),), {"check"}, False, None),
        ((run("check", "failure"), run("types", "failure")), {"check"}, True, None),
    ],
)
def test_an_earlier_head_says_by_its_own_checks_whether_it_had_a_defect(
    checks: tuple[Check, ...], names: set[str], early: bool, expected: bool | None
) -> None:
    facts = Facts("develop", SEEN, checks, rule=replace(RULE, lists_after_checks=True))
    assert rules.has(facts, "code", frozenset(names), early) is expected


def test_the_names_of_the_red_checks_are_bounded() -> None:
    found = judge(*(run(f"check {number:03d}", "failure") for number in range(rules.CHECKS_MAX + 1)))
    assert found is not None
    assert len(found.checks) == rules.CHECKS_MAX
    assert len(found.causes[0].checks) == rules.CHECKS_MAX
