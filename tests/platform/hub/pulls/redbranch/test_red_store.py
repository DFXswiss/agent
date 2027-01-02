"""The red phases of the listed branches on a real PostgreSQL (ADR-4679, `agent_hub.pulls.redbranch.store`): from the
deliveries of GitHub to the stored state, its causes with their commits and pull requests, and the audit rows. The
first test replays the night of 2026-12-31, on which both causes were open at once, with the check names and the rule of
this platform's own repository."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_hub.http import maximum
from agent_hub.pulls import owner
from agent_hub.pulls.redbranch import origin, store
from agent_hub.pulls.redbranch.origin import Origin
from tests.platform.hub.pulls.redbranch.support import MAX_AGE, START, TESTS, TIMES, World, sha

RUN = "repository/contracts"
MINUTE = timedelta(minutes=1)
WORKFLOWS = Path(__file__).resolve().parents[5] / ".github" / "workflows"
CARRIERS = ("check", "light checks of develop", "platform tests")


def test_a_night_with_an_expired_row_and_two_pull_requests_that_broke_the_branch_together(world: World) -> None:
    world.platform_rule()
    world.push("a")
    world.platform_run("a")
    world.runs(**{RUN: MAX_AGE - 10 * MINUTE})
    assert world.step(60)
    assert world.state() == ("green", START)
    assert not world.step(5 * 60)

    # the row expires: no delivery says so, and no commit brought it
    assert world.step(5 * 60)
    expired = START + 10 * MINUTE
    assert world.state() == ("red", expired)
    (episode,) = store.episodes(world.writer, world.org)
    assert (episode.head_sha, episode.checks) == (sha("a"), ())
    assert set(world.causes()) == {"rows"}
    rows = world.causes()["rows"]
    assert (rows.reason, rows.since, rows.entries_total) == ("row_expired", expired, 1)
    assert rows.entries == ({"list": "test-results", "entry": RUN},)
    assert rows.came == Origin(None, sha("a"), pulls=())

    # two pull requests, each green alone, break the type check together; the runs of the first merge never ended
    world.push("b", "a", pull=4600)
    world.check("b", platform_tests=None)
    assert not world.step(60)  # pending: the state before stays
    world.push("c", "b", pull=4601)
    world.runs()
    world.check("b", platform_tests="cancelled")
    world.platform_run("c", static="failure")  # so nothing judged the lists
    assert world.step(60)
    causes = world.causes()
    assert set(causes) == {"rows", "code"}
    assert (causes["code"].reason, causes["code"].since) == ("failed_check", world.clock() - MINUTE)
    assert (causes["code"].checks, causes["code"].before_lists) == (CARRIERS, True)
    assert causes["code"].came == Origin(sha("c"), sha("a"), unjudged=1, pulls=(4600, 4601))
    # the row is still the old cause, with its own begin
    assert (causes["rows"].id, causes["rows"].reason, causes["rows"].since) == (rows.id, "row_expired", expired)
    assert causes["rows"].came == rows.came

    # the type check is repaired, the row is not: the same three checks fail, now only because of the row
    world.push("d", "c", pull=4616)
    world.runs()
    world.platform_run("d", runs="failure")
    assert world.step(60)
    assert set(world.causes()) == {"rows"}
    assert (world.causes()["rows"].id, world.causes()["rows"].reason) == (rows.id, "list_check_failed")
    assert world.state() == ("red", expired)

    # the new row
    world.push("e", "d", pull=4623)
    world.runs(**{RUN: MINUTE})
    world.platform_run("e")
    assert world.step(60)
    assert world.state() == ("green", world.clock() - MINUTE)
    assert store.episodes(world.writer, world.org) == []
    assert world.rows("SELECT since, ended_at, green_sha FROM hub.core_branch_red") == [
        (expired, world.clock(), sha("e"))
    ]
    ends = world.rows("SELECT kind, ended_at FROM hub.core_branch_red_cause ORDER BY ended_at")
    assert [kind for kind, _ in ends] == ["code", "rows"]
    assert ends[0][1] < ends[1][1] == world.clock()
    assert world.audit() == [
        ("opened", "row_expired", "none", "rows:row_expired"),
        ("changed", "causes_changed", "rows:row_expired", "code:failed_check,rows:row_expired"),
        ("changed", "causes_changed", "code:failed_check,rows:row_expired", "rows:list_check_failed"),
        ("closed", "checks_green", "rows:list_check_failed", "none"),
    ]


def test_a_defect_beside_judged_lists_stays_open_behind_a_red_one(world: World) -> None:
    """The guards run after the static checks and may fail while the lists are judged: the statuses of the lists do not
    say that they pass."""
    world.platform_rule()
    world.push("a")
    world.platform_run("a")
    assert world.step(60)
    world.push("b", "a", pull=12)
    world.platform_run("b", tests="failure")
    assert world.step(60)
    code = world.causes()["code"]
    assert (code.checks, code.before_lists) == (CARRIERS, False)
    world.push("c", "b", pull=13)
    world.runs(missing=None)
    world.platform_run("c", runs="failure")  # repaired or not: nothing the hub reads tells
    assert world.step(60)
    assert set(world.causes()) == {"code", "rows"}
    assert world.causes()["code"] == code
    world.push("d", "c", pull=14)
    world.runs(missing=MINUTE)
    world.platform_run("d")
    assert world.step(60)
    assert world.state() == ("green", world.clock() - MINUTE)


@pytest.mark.parametrize(
    ("first", "second", "name"),
    [
        ("failure", "success", "platform consistency tests 1 of 2"),
        ("success", "failure", "platform consistency tests 2 of 2"),
    ],
)
def test_a_repaired_consistency_test_is_over_behind_a_red_list(
    world: World, first: str, second: str, name: str
) -> None:
    """The consistency tests have jobs of their own beside `platform tests` (ADR-1998), so their result is known while
    a list is red: a defect of theirs is over where its job passed, unlike one of the guards (the test above)."""
    world.platform_rule()
    world.push("a")
    world.platform_run("a")
    assert world.step(60)
    world.push("b", "a", pull=12)
    world.runs(missing=None)
    world.platform_run("b", runs="failure", first=first, second=second)
    assert world.step(60)
    causes = world.causes()
    assert set(causes) == {"code", "rows"}
    assert (causes["code"].checks, causes["code"].before_lists) == ((name,), False)
    assert causes["code"].came == Origin(sha("b"), sha("a"), pulls=(12,))
    world.push("c", "b", pull=13)
    world.runs(missing=None)
    world.platform_run("c", runs="failure")
    assert world.step(60)
    assert set(world.causes()) == {"rows"}
    assert world.causes()["rows"].id == causes["rows"].id


def test_defects_before_and_beside_the_lists_have_their_own_origins(world: World) -> None:
    world.platform_rule()
    world.push("a")
    world.platform_run("a")
    assert world.step(60)
    world.push("b", "a", pull=12)
    world.platform_run("b", tests="failure")
    assert world.step(60)
    assert world.causes()["code"].came == Origin(sha("b"), sha("a"), pulls=(12,))
    # the static checks passed there, so what stops them now is new
    world.push("c", "b", pull=13)
    world.platform_run("c", static="failure")
    assert world.step(60)
    assert world.causes()["code"].came == Origin(sha("c"), sha("b"), pulls=(13,))
    # with them repaired the older defect shows again, with the pull request that brought it
    world.push("d", "c", pull=14)
    world.platform_run("d", tests="failure")
    assert world.step(60)
    assert world.causes()["code"].came == Origin(sha("b"), sha("a"), pulls=(12,))


def test_a_run_started_by_hand_names_the_same_causes(world: World) -> None:
    world.platform_rule()
    world.push("a")
    world.platform_run("a")
    assert world.step(60)
    world.push("b", "a", pull=12)
    world.platform_run("b", static="failure", by_hand=True)
    assert world.step(60)
    first = world.causes()["code"]
    by_hand = ("platform-pr-check / check (workflow_dispatch)", "platform-static / static (workflow_dispatch)")
    assert (first.checks, first.came) == ((*CARRIERS, *by_hand), Origin(sha("b"), sha("a"), pulls=(12,)))
    world.push("c", "b", pull=13)  # its run has fewer checks and the same defect
    world.platform_run("c", static="failure")
    assert world.step(60)
    second = world.causes()["code"]
    assert (second.id, second.checks, second.came) == (first.id, CARRIERS, first.came)
    # only a row is left, which turns the checks of the run by hand red as well
    world.push("d", "c", pull=14)
    world.runs(missing=None)
    world.platform_run("d", runs="failure", by_hand=True)
    assert world.step(60)
    assert set(world.causes()) == {"rows"}


def test_a_defect_stays_named_while_another_check_fails_beside_it(world: World) -> None:
    world.platform_rule()
    world.push("a")
    world.platform_run("a")
    assert world.step(60)
    world.push("b", "a", pull=12)
    world.platform_run("b", static="failure")
    assert world.step(60)
    first = world.causes()["code"]
    world.push("c", "b", pull=13)
    world.platform_run("c", static="failure", web="failure")
    assert world.step(60)
    assert world.causes()["code"] == first
    assert first.came == Origin(sha("b"), sha("a"), pulls=(12,))
    # with it repaired the other one has a cause of its own
    world.push("d", "c", pull=14)
    world.platform_run("d", web="failure")
    assert world.step(60)
    second = world.causes()["code"]
    assert second.checks == ("web checks and release build",)
    assert second.came == Origin(sha("c"), sha("b"), pulls=(13,))


def test_a_failure_that_no_commit_brought_blames_none_that_follows(world: World) -> None:
    world.green("a")
    world.push("b", "a", pull=12)
    world.check("b", types="success", tests="success")
    assert not world.step(60)  # green as before
    world.check("b", types="failure")
    assert world.step(1)
    first = world.causes()["unclear"]
    assert (first.reason, first.came) == ("passed_before", Origin(None, sha("b"), pulls=()))
    world.push("c", "b", pull=13)
    world.check("c", types="failure", tests="failure")
    assert world.step(1)
    causes = world.causes()
    assert set(causes) == {"code", "unclear"}
    assert causes["unclear"] == first
    assert (causes["code"].checks, causes["code"].came) == (("tests",), Origin(sha("c"), sha("b"), pulls=(13,)))
    # a cancelled run says nothing about it
    world.push("d", "c", pull=14)
    world.check("d", types="cancelled", tests="success")
    assert world.step(600)
    assert world.causes() == {"unclear": first}
    world.push("e", "d", pull=15)
    world.check("e", types="failure", tests="success")
    assert world.step(1)
    assert world.causes() == {"unclear": first}
    world.push("f", "e", pull=16)
    world.check("f", types="success", tests="success")
    assert world.step(60)
    assert world.state() == ("green", world.clock() - MINUTE)


def test_a_head_whose_lists_the_hub_could_not_read_clears_no_pull_request(world: World) -> None:
    world.rule()
    world.push("a")
    world.light_checks("a")
    assert world.step(60)
    world.push("b", "a", pull=12)
    world.runs(one=None)
    world.light_checks("b", runs="failure")
    assert world.step(60)
    first = world.causes()["rows"]
    world.push("c", "b", pull=13)  # it may have brought the second row
    world.light_checks("c", runs="failure")
    assert world.step(60)
    assert world.causes()["rows"] == first
    world.push("d", "c", pull=14)
    world.runs(one=MINUTE, two=None)
    world.light_checks("d", runs="failure")
    assert world.step(60)
    second = world.causes()["rows"]
    assert second.id != first.id
    assert second.came == Origin(sha("d"), sha("a"), unjudged=2, pulls=(12, 13, 14))


def test_a_head_that_only_keeps_the_rows_open_clears_no_pull_request_either(world: World) -> None:
    """Its static checks failed, so no status of a list stands there, and the hub did not read the lists."""
    world.platform_rule()
    world.push("a")
    world.platform_run("a")
    assert world.step(60)
    world.push("b", "a", pull=12)
    world.runs(one=None)
    world.platform_run("b", runs="failure")
    assert world.step(60)
    first = world.causes()["rows"]
    world.push("c", "b", pull=13)  # it may have brought the second row
    world.platform_run("c", static="failure")
    assert world.step(60)
    assert world.causes()["rows"] == first
    world.push("d", "c", pull=14)
    world.runs(one=MINUTE, two=None)
    world.platform_run("d", runs="failure")
    assert world.step(60)
    assert set(world.causes()) == {"rows"}
    second = world.causes()["rows"]
    assert second.id != first.id
    assert second.came == Origin(sha("d"), sha("a"), unjudged=2, pulls=(12, 13, 14))


def test_rows_read_first_on_a_later_head_may_have_come_with_it(world: World) -> None:
    world.rule()
    world.push("a")
    world.light_checks("a")
    assert world.step(60)
    world.push("b", "a", pull=12)
    world.light_checks("b", runs="failure")
    assert world.step(60)
    first = world.causes()["rows"]
    assert (first.entries, first.came) == ((), Origin(sha("b"), sha("a")))
    world.push("c", "b", pull=13)
    world.runs(one=None)
    world.light_checks("c", runs="failure")
    assert world.step(60)
    second = world.causes()["rows"]
    assert (second.id, second.came) == (first.id, Origin(sha("c"), sha("a"), unjudged=1, pulls=(12, 13)))
    before = world.written()
    assert not world.step(60)
    assert world.written() == before


def test_a_head_whose_lists_the_hub_could_not_read_takes_no_named_pull_request_away(world: World) -> None:
    world.rule()
    world.push("a")
    world.light_checks("a")
    assert world.step(60)
    world.push("b", "a")  # the delivery of its merge is late
    world.light_checks("b", runs="failure")
    assert world.step(60)
    world.push("c", "b", pull=13)
    world.runs(one=None)
    world.light_checks("c", runs="failure")
    assert world.step(60)
    first = world.causes()["rows"]
    assert first.came == Origin(sha("c"), sha("a"), unjudged=1, pulls=(13,), unnamed=1)
    world.push("d", "c", pull=14)
    world.light_checks("d", runs="failure")
    assert world.step(60)
    assert world.causes()["rows"] == first
    # once the hub reads the lists the lookup goes on
    world.merged(12, "b")
    world.runs()
    assert world.step(1)
    assert world.causes()["rows"].came == Origin(sha("c"), sha("a"), unjudged=1, pulls=(12, 13))


def test_a_row_that_failed_later_has_a_cause_of_its_own_once_the_first_one_is_renewed(world: World) -> None:
    """The head that renews the first row has no list of the response times the hub could read, and its static checks
    failed, so no status of a list stands there."""
    world.platform_rule()
    world.push("a")
    world.platform_run("a")
    assert world.step(60)
    world.push("b", "a", pull=12)
    world.runs(one=None)
    world.platform_run("b", runs="failure")
    assert world.step(60)
    first = world.causes()["rows"]
    assert first.came == Origin(sha("b"), sha("a"), pulls=(12,))
    world.push("c", "b", pull=13)
    world.runs()
    world.times(late=None)
    world.platform_run("c", runs="failure")
    world.status("c", "response times check", "failure")
    assert world.step(60)
    both = world.causes()["rows"]
    late = {"list": "response-times", "entry": "late"}
    assert (both.id, both.came) == (first.id, first.came)
    assert both.entries == (*first.entries, {**late, "late": True})
    world.push("d", "c", pull=14)
    world.runs(one=MINUTE)
    world.lost("response-times")
    world.platform_run("d", static="failure")
    assert world.step(60)
    second = world.causes()["rows"]
    assert second.id != first.id
    assert (second.entries, second.came) == ((late,), Origin(sha("d"), sha("b"), unjudged=1))
    before = world.written()
    assert not world.step(1)
    assert world.written() == before
    # the list read: every pull request since the check of this list passed may have brought the row
    world.times()
    assert world.step(1)
    assert world.causes()["rows"].id == second.id
    assert world.causes()["rows"].came == Origin(sha("d"), sha("b"), unjudged=1, pulls=(13, 14))


@pytest.mark.parametrize("judged", [True, False])
@pytest.mark.parametrize("second_list", ["read", "unread", "refused"])
def test_a_list_check_that_fails_later_has_a_cause_of_its_own_once_the_first_row_is_renewed(
    world: World, second_list: str, judged: bool
) -> None:
    """Review 1 of #4679: pull request 12 breaks a run, 13 adds an endpoint without a response time, 14 renews the run.
    `judged`: the static checks of 14 passed, so the statuses of the lists stand there."""

    def lists(**runs: timedelta | None) -> None:
        world.runs(**runs)
        if second_list != "unread":
            world.times()
        if second_list == "refused":
            world.lost("response-times")

    world.platform_rule()
    world.push("a")
    world.platform_run("a")
    assert world.step(60)
    world.push("b", "a", pull=12)
    lists(one=None)
    world.platform_run("b", runs="failure")
    assert world.step(60)
    first = world.causes()["rows"]
    assert (first.checks, first.came) == (("heavy results check",), Origin(sha("b"), sha("a"), pulls=(12,)))
    world.push("c", "b", pull=13)
    lists()
    world.platform_run("c", runs="failure")
    world.status("c", "response times check", "failure")
    assert world.step(60)
    both = world.causes()["rows"]
    assert (both.id, both.entries, both.checks, both.came) == (first.id, first.entries, first.checks, first.came)
    assert both.late_checks == ("response times check",)
    before = world.written()
    assert not world.step(60)
    assert world.written() == before

    world.push("d", "c", pull=14)
    lists(one=MINUTE)
    world.platform_run("d", static="success" if judged else "failure")
    if judged:
        world.status("d", "response times check", "failure")
    assert world.step(60)
    second = world.causes()["rows"]
    assert second.id != first.id
    assert (second.entries, second.checks, second.late_checks) == ((), ("response times check",), ())
    # without the list nobody can tell a row the commit left out from one that expired
    assert second.came == Origin(sha("c"), sha("b"), pulls=(13,) if second_list == "read" else None)
    before = world.written()
    assert not world.step(60)
    assert world.written() == before

    # only the check of that list ends it
    world.push("e", "d", pull=15)
    lists()
    world.platform_run("e")
    assert world.step(60)
    assert world.state() == ("green", world.clock() - MINUTE)


def test_a_list_the_hub_never_read_keeps_the_cause_its_check_named(world: World) -> None:
    """Both lists fail with one commit, and the hub reads the response times only two commits later."""
    world.platform_rule()
    world.push("a")
    world.platform_run("a")
    assert world.step(60)
    world.push("b", "a", pull=12)
    world.runs(one=None)
    world.platform_run("b", runs="failure")
    world.status("b", "response times check", "failure")
    assert world.step(60)
    first = world.causes()["rows"]
    assert first.checks == ("heavy results check", "response times check")
    assert first.came == Origin(sha("b"), sha("a"), pulls=(12,))
    world.push("c", "b", pull=13)
    world.runs(one=MINUTE)
    world.platform_run("c", static="failure")
    assert world.step(60)
    rows = world.causes()["rows"]
    assert (rows.id, rows.entries, rows.checks) == (first.id, (), ("response times check",))
    assert rows.came == first.came
    world.push("d", "c", pull=14)
    world.runs()
    world.times(slow=None)
    world.platform_run("d")
    world.status("d", "response times check", "failure")
    assert world.step(60)
    assert set(world.causes()) == {"rows"}
    rows = world.causes()["rows"]
    assert (rows.id, rows.entries) == (first.id, ({"list": "response-times", "entry": "slow"},))
    assert rows.came == Origin(sha("d"), sha("a"), unjudged=2, pulls=(12, 13, 14))
    before = world.written()
    assert not world.step(60)
    assert world.written() == before


def test_a_check_that_judges_no_branch_leaves_it_green(world: World) -> None:
    world.platform_rule()
    world.push("a")
    world.platform_run("a")
    jobs = ("Create Release PR", "dispatch light checks", "heavy results check run", "release gate run")
    world.check("a", **dict.fromkeys(jobs, "failure"))
    world.running("a", "in_progress", name="Auto Release PR")
    assert world.step(60)
    assert world.state() == ("green", START)


@pytest.mark.parametrize("branch", ["develop", "staging", "main"])
def test_every_listed_branch_is_judged_by_the_check_names_its_repository_has(
    writer: psycopg.Connection[Any], branch: str
) -> None:
    world = World(writer, branch)
    world.push("a")
    world.check("a", Build_and_test="success")
    assert world.step(60)
    world.push("b", "a")
    world.merged(12, "b")
    world.check("b", Build_and_test="failure")
    assert world.step(1)
    (episode,) = store.episodes(writer, world.org)
    assert (episode.org_id, episode.repo_id, episode.repo, episode.branch_id) == (
        world.org,
        world.repo,
        "invented-org/core",
        world.id(),
    )
    assert (episode.branch, episode.head_sha, episode.checks) == (branch, sha("b"), ("Build and test",))
    assert world.causes()["code"].came == Origin(sha("b"), sha("a"), pulls=(12,))
    assert world.audit() == [("opened", "red_check", "none", "code:failed_check")]


def test_a_head_judged_twice_writes_nothing_new(world: World) -> None:
    world.green("a")
    assert not world.step(1)
    world.push("b", "a")
    world.merged(12, "b")
    world.check("b", types="failure")
    assert world.step(1)
    before = world.written()
    assert not world.step(1)
    assert not world.step(3600)
    assert world.written() == before
    assert len(world.audit()) == 1


def test_a_new_red_head_keeps_the_cause_with_its_first_commit(world: World) -> None:
    world.green("a")
    world.push("b", "a")
    world.merged(12, "b")
    world.check("b", types="failure", tests="success")
    assert world.step(1)
    first = world.causes()["code"]
    world.push("c", "b")
    world.merged(13, "c")
    world.check("c", types="failure", tests="failure")
    assert world.step(1)
    assert first.checks == ("types",)
    assert world.causes()["code"] == first
    (episode,) = store.episodes(world.writer, world.org)
    assert (episode.head_sha, episode.checks) == (sha("c"), ("tests", "types"))
    assert len(world.audit()) == 1
    # the first defect is repaired: the second one came with the commit in between
    world.push("d", "c", pull=14)
    world.check("d", types="success", tests="failure")
    assert world.step(1)
    second = world.causes()["code"]
    assert second.id != first.id
    assert (second.checks, second.came) == (("tests",), Origin(sha("c"), sha("b"), pulls=(13,)))


def test_a_commit_that_repairs_a_check_and_breaks_another_brings_a_cause_of_its_own(world: World) -> None:
    world.green("a")
    world.push("b", "a", pull=12)
    world.check("b", types="failure", tests="success")
    assert world.step(1)
    first = world.causes()["code"]
    assert first.came == Origin(sha("b"), sha("a"), pulls=(12,))
    world.push("c", "b", pull=13)
    world.check("c", types="success", tests="failure")
    assert world.step(1)
    second = world.causes()["code"]
    assert (second.checks, second.since) == (("tests",), world.clock() - timedelta(seconds=1))
    assert second.came == Origin(sha("c"), sha("b"), pulls=(13,))
    ended = world.rows("SELECT id, ended_at FROM hub.core_branch_red_cause WHERE ended_at IS NOT NULL")
    assert ended == [(first.id, world.clock())]
    assert world.audit()[1:] == [("changed", "causes_changed", "code:failed_check", "code:failed_check")]
    before = world.written()
    assert not world.step(60)
    assert world.written() == before


@pytest.mark.parametrize("renewed", [True, False])
def test_a_row_a_pull_request_turns_red_beside_an_expired_one_names_that_pull_request(
    world: World, renewed: bool
) -> None:
    world.rule()
    world.push("a")
    world.light_checks("a")
    world.runs(**{RUN: MAX_AGE - 10 * MINUTE})
    assert world.step(60)
    assert world.step(10 * 60)
    first = world.causes()["rows"]
    assert first.came == Origin(None, sha("a"), pulls=())
    world.push("b", "a", pull=13)
    world.runs(broken=None)
    if renewed:
        world.runs(**{RUN: MINUTE})
    world.light_checks("b", runs="failure")
    assert world.step(60)
    second = world.causes()["rows"]
    assert second.id != first.id
    assert second.came == Origin(sha("b"), sha("a"), pulls=(13,))
    light = world.light()
    assert light is not None
    (shown,) = store.shown(light, {})["red"]["causes"]
    rows = [{"list": "test-results", "entry": name} for name in (["broken"] if renewed else ["broken", RUN])]
    assert (shown["entries"], shown["pulls"]) == (rows, [13])
    before = world.written()
    assert not world.step(60)
    assert world.written() == before


@pytest.mark.parametrize("new_head", [True, False])
def test_an_expired_row_that_began_a_cause_beside_a_broken_one_blames_no_commit_once_it_is_alone(
    world: World, new_head: bool
) -> None:
    world.rule()
    world.push("a")
    world.light_checks("a")
    world.runs(**{RUN: MAX_AGE - 10 * MINUTE})
    assert world.step(60)
    # the row expires while `a` stands, and the hub sees it first on the commit that breaks another one
    world.clock.advance(15 * 60)
    world.push("b", "a", pull=13)
    world.runs(broken=None)
    world.light_checks("b", runs="failure")
    assert world.step(60)
    first = world.causes()["rows"]
    assert (first.entries_total, first.came) == (2, Origin(sha("b"), sha("a"), pulls=(13,)))
    if new_head:
        world.push("c", "b", pull=14)
    world.runs(broken=MINUTE)
    if new_head:
        world.light_checks("c", runs="failure")
    assert world.step(60)
    left = world.causes()["rows"]
    assert (left.id, [row["entry"] for row in left.entries]) == (first.id, [RUN])
    assert left.came == Origin(None, sha("a"), pulls=())
    before = world.written()
    assert not world.step(60)
    assert world.written() == before
    # a row that the next commit breaks is a cause of that commit
    world.push("d", "c" if new_head else "b", pull=15)
    world.runs(other=None)
    world.light_checks("d", runs="failure")
    assert world.step(60)
    assert world.causes()["rows"].came.first_red_sha == sha("d")


def test_a_broken_row_that_is_left_beside_a_renewed_one_keeps_its_commit(world: World) -> None:
    world.rule()
    world.push("a")
    world.light_checks("a")
    world.runs(**{RUN: MAX_AGE - 10 * MINUTE})
    assert world.step(60)
    world.clock.advance(15 * 60)
    world.push("b", "a", pull=13)
    world.runs(broken=None)
    world.light_checks("b", runs="failure")
    assert world.step(60)
    first = world.causes()["rows"]
    world.push("c", "b", pull=14)
    world.runs(**{RUN: MINUTE})
    world.light_checks("c", runs="failure")
    assert world.step(60)
    left = world.causes()["rows"]
    assert (left.id, left.came) == (first.id, first.came)


def test_rows_that_follow_other_failing_rows_have_an_origin_of_their_own(world: World) -> None:
    world.rule()
    world.push("a")
    world.light_checks("a")
    assert world.step(60)
    world.push("b", "a", pull=12)
    world.runs(one=None)
    world.light_checks("b", runs="failure")
    assert world.step(60)
    world.push("c", "b", pull=13)
    world.runs(one=MINUTE, two=None)
    world.light_checks("c", runs="failure")
    assert world.step(60)
    second = world.causes()["rows"]
    assert second.came == Origin(sha("c"), sha("b"), pulls=(13,))
    # a row that joins an open cause takes nothing from its origin
    world.push("d", "c", pull=14)
    world.runs(three=None)
    world.light_checks("d", runs="failure")
    assert world.step(60)
    assert (world.causes()["rows"].id, world.causes()["rows"].came) == (second.id, second.came)
    assert world.causes()["rows"].entries_total == 2
    # once it is alone the hub names every commit that may have brought it: it keeps no rows of an earlier head
    world.push("e", "d", pull=15)
    world.runs(two=MINUTE)
    world.light_checks("e", runs="failure")
    assert world.step(60)
    third = world.causes()["rows"]
    assert third.id != second.id
    assert third.came == Origin(sha("e"), sha("a"), unjudged=3, pulls=(12, 13, 14, 15))


def test_a_forced_push_that_drops_the_first_red_commit_drops_its_pull_requests(world: World) -> None:
    world.green("a")
    world.push("b", "a", pull=12)
    world.check("b", types="failure")
    assert world.step(1)
    first = world.causes()["code"]
    assert first.came == Origin(sha("b"), sha("a"), pulls=(12,))
    world.push("c", "b", forced=True, pull=13)
    world.check("c", types="failure")
    assert world.step(1)
    cause = world.causes()["code"]
    assert (cause.id, cause.since) == (first.id, first.since)
    assert cause.came == Origin(sha("c"))  # nobody knows what lies before a forced push
    before = world.written()
    assert not world.step(60)
    assert world.written() == before
    # the next plain push still holds that commit
    world.push("d", "c", pull=14)
    world.check("d", types="failure")
    assert world.step(1)
    assert world.causes()["code"].came == cause.came


def test_a_cancelled_run_makes_a_branch_red_only_once_no_newer_one_follows(world: World) -> None:
    world.green("a")
    world.push("b", "a")
    world.check("b", types="cancelled")
    assert not world.step(9 * 60)
    assert world.state() == ("green", START)
    assert world.step(60)
    assert world.causes()["unclear"].reason == "cancelled"
    world.check("b", types="success")  # the newer run of the name
    assert world.step(60)
    assert world.state() == ("green", world.clock() - MINUTE)


def test_a_failure_of_the_infrastructure_hides_nothing_of_the_code_behind_it(world: World) -> None:
    world.green("a")
    world.push("b", "a")
    world.merged(12, "b")
    world.check("b", types="timed_out")
    assert world.step(1)
    assert world.causes()["infrastructure"].reason == "stopped_run"
    # no pull request stopped the runner
    assert world.causes()["infrastructure"].came == Origin(sha("b"), sha("a"), pulls=())
    # the stopped run said nothing about the code, so its commit is not the last good one
    world.push("c", "b")
    world.merged(13, "c")
    world.check("c", types="failure")
    assert world.step(1)
    assert set(world.causes()) == {"code"}
    assert world.causes()["code"].came == Origin(sha("c"), sha("a"), unjudged=1, pulls=(12, 13))


def test_a_workflow_run_that_goes_on_holds_the_verdict_back(world: World) -> None:
    world.push("a")
    world.check("a", types="success")
    world.running("a", "in_progress")
    assert not world.step(600)
    world.running("a", "completed")
    assert world.step()


def test_a_failure_on_a_commit_that_was_green_came_with_no_commit(world: World) -> None:
    world.green("a")
    world.check("a", types="failure")
    assert world.step(1)
    cause = world.causes()["unclear"]
    assert (cause.reason, cause.came) == ("passed_before", Origin(None, sha("a"), pulls=()))
    world.check("a", types="success")
    assert world.step(60)
    assert [row[:2] for row in world.audit()] == [("opened", "red_check"), ("closed", "checks_green")]


@pytest.mark.parametrize("forced", [False, True])
def test_the_hub_says_that_it_does_not_know_what_lies_before_a_commit(world: World, forced: bool) -> None:
    world.green("a")
    # a forced push, or one whose predecessor the hub never saw
    world.push("c", "a" if forced else "b", forced=forced)
    world.writer.execute("UPDATE hub.core_branch SET head_sha = %s WHERE id = %s", (sha("c"), world.id()))
    world.merged(13, "c")
    world.check("c", types="failure")
    assert world.step(1)
    assert world.causes()["code"].came == Origin(sha("c"))
    assert not world.step(1)


def test_a_late_delivery_completes_the_origin(world: World) -> None:
    world.green("a")
    # the reader brought the head and its checks before the delivery of the push
    world.writer.execute("UPDATE hub.core_branch SET head_sha = %s WHERE id = %s", (sha("b"), world.id()))
    world.check("b", types="failure")
    assert world.step(1)
    assert world.causes()["code"].came == Origin(sha("b"))
    world.push("b", "a")
    assert world.step(1)
    assert world.causes()["code"].came == Origin(sha("b"), sha("a"), pulls=(), unnamed=1)
    world.merged(12, "b")
    assert world.step(1)
    assert world.causes()["code"].came == Origin(sha("b"), sha("a"), pulls=(12,))
    assert not world.step(1)
    assert len(world.audit()) == 1


def test_a_late_merge_is_named_in_a_cause_of_the_rows_while_a_newer_head_waits(world: World) -> None:
    """Red on the old state: the cause of the rows got no pull request until the newer head had a verdict."""
    world.rule()
    world.push("a")
    world.light_checks("a")
    assert world.step(60)
    world.push("b", "a")  # the delivery of its merge is late
    world.runs(one=None)
    world.light_checks("b", runs="failure")
    assert world.step(60)
    first = world.causes()["rows"]
    assert first.came == Origin(sha("b"), sha("a"), pulls=(), unnamed=1)
    world.push("c", "b", pull=13)
    world.check("c", types=None)
    assert not world.step(1)
    world.merged(12, "b")
    assert world.step(1)
    named = world.causes()["rows"]
    assert named == replace(first, came=Origin(sha("b"), sha("a"), pulls=(12,)), pulls_total=1)
    assert not world.step(1)


@pytest.mark.parametrize("known", [True, False])
def test_a_late_merge_of_an_unjudged_commit_is_named_only_while_the_hub_knows_the_way(
    world: World, *, known: bool
) -> None:
    world.rule()
    world.push("a")
    world.light_checks("a")
    assert world.step(60)
    world.push("b", "a")
    world.light_checks("b", runs="failure")
    assert world.step(60)
    world.push("c", "b", pull=13)
    world.runs(one=None)
    world.light_checks("c", runs="failure")
    assert world.step(60)
    first = world.causes()["rows"].came
    assert first == Origin(sha("c"), sha("a"), unjudged=1, pulls=(13,), unnamed=1)
    world.push("d", "c", pull=14)
    world.check("d", types=None)
    world.merged(12, "b")
    if not known:
        world.writer.execute("UPDATE hub.core_branch_head SET before_sha = NULL WHERE head_sha = %s", (sha("c"),))
    assert world.step(1) is known
    assert world.causes()["rows"].came == (replace(first, pulls=(12, 13), unnamed=0) if known else first)


def test_a_branch_a_delivery_writes_is_left_to_the_next_pass(world: World, owner: psycopg.Connection[Any]) -> None:
    world.push("a")
    world.check("a", types="success")
    with owner.transaction():
        owner.execute("SELECT 1 FROM hub.core_branch WHERE id = %s FOR UPDATE", (world.id(),))
        assert not world.step(60)
    assert world.step()


def test_a_row_that_expires_while_the_checks_of_its_head_run_has_one_cause(world: World) -> None:
    """Seen at 0, expired after 5 minutes, passed after 7. Red on the old state: the check counted as passing for an
    open cause and as failing for a new one, so every look ended the cause and began the same one again."""
    world.rule()
    world.push("a", pull=12)
    world.runs(**{RUN: MAX_AGE - 5 * MINUTE})
    world.clock.advance(7 * 60)
    world.light_checks("a")
    assert world.step(60)
    first = world.causes()["rows"]
    assert (first.reason, first.since) == ("row_expired", START + 5 * MINUTE)
    before = world.written()
    for _ in range(5):
        assert not world.step(60)
    assert world.causes() == {"rows": first}
    assert world.written() == before
    assert world.audit() == [("opened", "row_expired", "none", "rows:row_expired")]
    # a head the hub saw since, whose check passed, ends it
    world.push("b", "a", pull=13)
    world.runs(**{RUN: MINUTE})
    world.light_checks("b")
    assert world.step(60)
    assert world.state() == ("green", world.clock() - MINUTE)


def test_a_head_that_was_green_with_an_unknown_list_is_no_proof_about_its_rows(world: World) -> None:
    """Red on the old state: the row counted as one that no commit brought, with `b` itself as the last good one."""
    world.rule()
    world.push("a")
    world.light_checks("a")
    assert world.step(60)
    world.push("b", "a", pull=12)
    world.check("b", types="success")  # no status of a list yet, and the hub read none
    assert not world.step(60)  # green as before
    kinds = "SELECT green_kinds FROM hub.core_branch_head WHERE head_sha = %s"
    assert world.rows(kinds, sha("b")) == [(["code", "infrastructure", "unclear"],)]
    world.runs(missing=None)
    world.status("b", TESTS, "failure")
    assert world.step(1)
    assert world.causes()["rows"].came == Origin(sha("b"), sha("a"), pulls=(12,))
    # its green verdict still proves the code
    world.push("c", "b", pull=13)
    world.runs(missing=MINUTE)
    world.light_checks("c", types="failure")
    assert world.step(1)
    assert world.causes()["code"].came == Origin(sha("c"), sha("b"), pulls=(13,))


def test_a_later_head_goes_past_one_that_was_green_with_an_unknown_list(world: World) -> None:
    world.rule()
    world.push("a")
    world.light_checks("a")
    assert world.step(60)
    world.push("b", "a", pull=12)
    world.check("b", types="success")
    assert not world.step(60)
    world.check("b", types="cancelled")  # the last verdict of `b` is no longer its green one
    assert world.step(600)
    world.push("c", "b", pull=13)
    world.runs(missing=None)
    world.light_checks("c", runs="failure")
    assert world.step(1)
    assert world.causes()["rows"].came == Origin(sha("c"), sha("a"), unjudged=1, pulls=(12, 13))


@pytest.mark.parametrize(("unsure", "proof"), [("{}", True), ("{rows}", False)])
def test_a_green_head_the_release_before_wrote_counts_by_its_last_verdict(
    world: World, unsure: str, proof: bool
) -> None:
    world.rule()
    world.push("a")
    world.light_checks("a")
    assert world.step(60)
    world.push("b", "a", pull=12)
    world.light_checks("b")
    assert not world.step(60)
    world.writer.execute(
        "UPDATE hub.core_branch_head SET green_kinds = NULL, unsure = %s WHERE head_sha = %s", (unsure, sha("b"))
    )
    world.push("c", "b", pull=13)
    world.runs(missing=None)
    world.status("c", TESTS, "failure")
    assert world.step(1)
    known = world.rows("SELECT green_kinds FROM hub.core_branch_head WHERE head_sha = %s", sha("b"))
    assert known == [(None,)]
    # without the kinds the checks of `b` still say that its lists passed
    assert world.causes()["rows"].came == Origin(sha("c"), sha("b"), pulls=(13,))
    asked = {"branch": world.id(), "head": sha("b"), "kind": "rows", "steps": 1, "without": None}
    assert world.writer.execute(origin.CHAIN, asked).fetchall()[0][3] is proof


@pytest.mark.parametrize("read", [True, False])
def test_a_green_head_the_release_before_wrote_keeps_its_proof_when_it_turns_red(world: World, read: bool) -> None:
    """Its first verdict with the kinds is a red one. Red on the old state: it replaced what the green one had proved
    before the lookup read it, so a row that failed later blamed the commit, and the kinds stayed unknown."""
    world.rule()
    world.push("a")
    world.light_checks("a")
    assert world.step(60)
    world.push("b", "a", pull=12)
    world.check("b", types="success")
    if read:
        world.light_checks("b")
        world.runs(missing=MINUTE)
    assert not world.step(60)
    was = world.rows("SELECT kinds, unsure FROM hub.core_branch_head WHERE head_sha = %s", sha("b"))
    assert was == [([], [] if read else ["rows"])]
    world.writer.execute("UPDATE hub.core_branch_head SET green_kinds = NULL WHERE head_sha = %s", (sha("b"),))
    world.runs(missing=None)
    world.status("b", TESTS, "failure")
    assert world.step(1)
    brought = Origin(sha("b"), sha("a"), pulls=(12,))
    assert world.causes()["rows"].came == (Origin(None, sha("b"), pulls=()) if read else brought)
    proven = ["code", "infrastructure", *(["rows"] if read else []), "unclear"]
    assert world.rows("SELECT green_kinds FROM hub.core_branch_head WHERE head_sha = %s", sha("b")) == [(proven,)]


def test_an_ignored_row_fails_from_the_time_it_is_no_longer_ignored(world: World) -> None:
    world.rule()
    world.push("a")
    world.check("a", types="success")
    world.status("a", TESTS, "success")
    until = START + 10 * MINUTE
    world.runs(until, old=MAX_AGE + MINUTE)
    world.runs(until, **{f"never {number:02d}": None for number in range(store.ENTRIES_MAX)})
    assert world.step(60)
    assert world.step(600)
    cause = world.causes()["rows"]
    assert (cause.reason, cause.since, cause.entries_total) == ("row_expired", until, store.ENTRIES_MAX + 1)
    assert len(cause.entries) == store.ENTRIES_MAX


def test_a_list_of_an_older_head_says_nothing_about_the_new_one(world: World) -> None:
    world.rule()
    world.push("a")
    world.runs(never=None)
    world.push("b", "a")
    world.check("b", types="failure")
    assert world.step(60)
    assert set(world.causes()) == {"code"}


def test_a_list_this_hub_has_not_read_says_nothing_until_it_has(world: World) -> None:
    """Also when the rows are of this very file and a hub of other rules read them (`lists.mark`)."""
    world.rule()
    world.push("a")
    world.runs(never=None)
    [(seen, read)] = world.rows("SELECT seen_sha, blob_sha FROM hub.core_list")
    for blob, known, rows in ((seen, False, 0), (sha("f"), False, 0), (read, True, 1)):
        world.writer.execute("UPDATE hub.core_list SET blob_sha = %s", (blob,))
        [one] = store.standings(world.writer, world.clock(), branch=world.id())
        assert ("test-results" in one.facts.known, len(one.facts.entries)) == (known, rows)


def test_rows_that_expired_before_a_new_head_came_blame_no_commit_of_it(world: World) -> None:
    """The night of 2026-12-31 as it began: `repository/contracts` expires while a green commit stands, and the check of
    the next one finds it."""
    world.rule()
    world.push("a")
    world.light_checks("a")
    world.runs(**{RUN: MAX_AGE - 10 * MINUTE})
    assert world.step(60)
    world.clock.advance(15 * 60)
    world.push("b", "a", pull=4600)
    world.runs()
    world.light_checks("b", runs="failure")
    assert world.step(60)
    assert set(world.causes()) == {"rows"}
    rows = world.causes()["rows"]
    assert (rows.reason, rows.entries_total) == ("list_check_failed", 1)
    assert rows.came == Origin(None, sha("a"), pulls=())
    assert world.audit() == [("opened", "red_check", "none", "rows:list_check_failed")]


def test_a_row_a_commit_brought_failing_names_that_commit(world: World) -> None:
    world.rule()
    world.push("a")
    world.light_checks("a")
    assert world.step(60)
    world.push("b", "a", pull=4600)
    world.runs(missing=None)
    world.light_checks("b", runs="failure")
    assert world.step(60)
    assert world.causes()["rows"].came == Origin(sha("b"), sha("a"), pulls=(4600,))


def test_the_origin_of_rows_waits_for_the_list(world: World) -> None:
    world.rule()
    world.push("a")
    world.light_checks("a")
    assert world.step(60)
    world.push("b", "a", pull=4600)
    world.light_checks("b", runs="failure")
    assert world.step(60)
    # nobody can tell yet whether a row expired or the commit brought it
    assert world.causes()["rows"].came == Origin(sha("b"), sha("a"))
    world.runs(missing=None)
    assert world.step(1)
    assert world.causes()["rows"].came == Origin(sha("b"), sha("a"), pulls=(4600,))


def test_rows_that_expired_before_any_commit_the_hub_knows_blame_none(world: World) -> None:
    world.rule()
    world.push("a")
    world.runs(**{RUN: MAX_AGE + MINUTE})
    world.light_checks("a", runs="failure")
    assert world.step(1)
    assert world.causes()["rows"].came == Origin(None, None, pulls=())


def test_a_head_behind_a_red_list_is_no_proof_that_the_code_was_good(world: World) -> None:
    world.rule()
    world.push("a")
    world.light_checks("a")
    assert world.step(60)
    world.push("b", "a", pull=1)
    world.runs(missing=None)
    world.light_checks("b", runs="failure")  # `check` fails too: with the list, or by itself
    assert world.step(1)
    assert set(world.causes()) == {"rows"}
    world.push("c", "b", pull=2)
    world.runs(missing=MINUTE)
    world.check("c", types="success", check="failure")
    world.status("c", TESTS, "success")
    world.status("c", TIMES, "success")
    assert world.step(1)
    assert world.causes()["code"].came == Origin(sha("c"), sha("a"), unjudged=1, pulls=(1, 2))


def test_a_list_the_hub_cannot_read_ends_no_red_phase(world: World) -> None:
    world.rule()
    world.push("a")
    world.light_checks("a")
    world.runs(**{RUN: MAX_AGE - 10 * MINUTE})
    assert world.step(60)
    assert world.step(10 * 60)
    before = world.causes()["rows"]
    world.lost()
    assert not world.step(60)
    assert world.causes()["rows"] == before
    # nor does a new head whose checks of the lists have not run
    world.push("b", "a")
    world.check("b", types="success")
    assert world.step(60)
    assert world.causes()["rows"] == before
    assert [row[0] for row in world.audit()] == ["opened"]
    world.status("b", TESTS, "success")
    assert world.step(60)
    assert world.state() == ("green", world.clock() - MINUTE)


def test_rows_of_another_owner_of_a_webhook_say_nothing(world: World) -> None:
    """A delivery is bound to the GitHub owner whose hook spoke for it (`agent_hub.ghmirror.store`)."""
    world.push("a")
    world.check("a", types="success")
    world.running("a", "in_progress", owner="someone-else")
    assert world.step(60)
    world.running("a", "completed", attempt=1)
    world.running("a", "in_progress", owner="someone-else", attempt=2)
    world.push("b", "a")
    world.merged(666, "b", owner="someone-else")
    world.check("b", types="failure")
    assert world.step(1)
    assert world.causes()["code"].came == Origin(sha("b"), sha("a"), pulls=(), unnamed=1)


def test_a_newer_attempt_of_another_owner_hides_no_open_run(world: World) -> None:
    world.push("a")
    world.check("a", types="success")
    world.running("a", "in_progress")
    world.running("a", "completed", owner="someone-else", attempt=2)
    assert not world.step(600)


def test_a_rerun_on_a_head_of_long_ago_leaves_its_state(world: World) -> None:
    world.green("a")
    world.clock.advance(24 * 3600)
    world.check("a", types=None)
    world.running("a", "in_progress")
    assert not world.step(3600)
    assert world.state() == ("green", START)
    began = world.clock() - timedelta(hours=1)
    assert world.step(3600)
    assert world.state() == ("red", began)
    assert world.audit() == [("opened", "unfinished_run", "none", "infrastructure:unfinished_run")]


def test_a_repository_listed_later_gets_the_rule_that_holds_for_everyone(world: World) -> None:
    # no core repository was listed when the migration ran
    (seeded,) = world.rows("SELECT org_id, tests_check, lists_after_checks, ignored_checks FROM hub.core_branch_rule")
    assert seeded[:3] == (None, "heavy results check", True)
    lines = [line.strip() for file in WORKFLOWS.glob("*.y*ml") for line in file.read_text("utf-8").splitlines()]
    names = {line.removeprefix("name: ") for line in lines if line.startswith("name: ")}
    assert {"Create Release PR", "dispatch light checks"} < set(seeded[3]) <= names
    world.rule(org=None, stuck=60)
    world.push("a")
    (one,) = store.standings(world.writer, world.clock())
    assert one.facts.rule is not None
    assert (one.facts.rule.tests_check, one.facts.rule.stuck) == (TESTS, 60 * MINUTE)
    world.rule(stuck=90)  # the organization's own row goes first
    (one,) = store.standings(world.writer, world.clock())
    assert one.facts.rule is not None
    assert one.facts.rule.stuck == 90 * MINUTE


def test_the_verdict_needs_no_setting_of_a_workgroup(world: World) -> None:
    """No workgroup has `hub_leads` on, and no task the working mode of the coordinator."""
    assert world.rows("SELECT 1 FROM hub.wg_hub_leads WHERE enabled") == []
    assert world.rows("SELECT 1 FROM hub.task") == []
    world.green("a")
    world.push("b", "a", pull=12)
    world.check("b", types="failure")
    assert world.step(1)
    assert world.causes()["code"].came == Origin(sha("b"), sha("a"), pulls=(12,))


def test_the_length_of_each_list_is_kept_when_it_is_written(world: World) -> None:
    """KONZEPT E-101: the rows hold the two numbers, whatever a writer sends for them, also the hub code before them,
    which names no number; `shown` answers the stored ones. Red on the old state: each request counted the lists."""
    world.green("a")
    world.push("b", "a", pull=12)
    world.check("b", types="failure", lint="failure")
    assert world.step(1)
    checks = "UPDATE hub.core_branch_red SET {} RETURNING checks_total"
    pulls = "UPDATE hub.core_branch_red_cause SET {} RETURNING pulls_total"
    assert world.rows(checks.format("since = since")) == [(2,)]
    assert world.rows(pulls.format("since = since")) == [(1,)]
    assert world.rows(checks.format("checks_total = 9")) == [(2,)]
    assert world.rows(pulls.format("pulls_total = 9")) == [(1,)]
    assert world.rows(checks.format("checks = '{types}'")) == [(1,)]
    assert world.rows(pulls.format("pulls = '{12,13,14}'")) == [(3,)]
    light = world.light()
    assert light is not None
    shown = store.shown(light, {})["red"]
    assert (shown["checks_total"], shown["causes"][0]["pulls_total"]) == (1, 3)
    assert world.rows(pulls.format("pulls = NULL")) == [(None,)]


@pytest.mark.parametrize("whole", [False, True])
def test_the_answer_names_the_stored_numbers_and_counts_no_list(world: World, *, whole: bool) -> None:
    """Numbers no length of the lists gives: an answer that counts them again fails here."""
    world.green("a")
    world.push("b", "a", pull=12)
    world.check("b", types="failure")
    assert world.step(1)
    light = world.light()
    assert light is not None
    assert light.red is not None
    (cause,) = light.red.causes
    red = replace(light.red, checks_total=250, causes=(replace(cause, pulls_total=240),))
    shown = store.shown(replace(light, red=red), {}, whole=whole)["red"]
    assert (shown["checks"], shown["checks_total"]) == (["types"], 250)
    assert (shown["causes"][0]["pulls"], shown["causes"][0]["pulls_total"]) == ([12], 240)


def test_the_answer_of_the_summary_names_each_cause(world: World) -> None:
    assert world.light() is None
    world.green("a")
    light = world.light()
    assert light is not None
    assert store.shown(light, {}) == {"state": "green", "since": "2026-11-21T12:00:00.000Z", "red": None}
    world.push("b", "a", forced=True)
    world.writer.execute("UPDATE hub.core_branch SET head_sha = %s WHERE id = %s", (sha("b"), world.id()))
    world.check("b", types="failure")
    assert world.step(1)
    light = world.light()
    assert light is not None
    at = "2026-11-21T12:01:00.000Z"
    assert store.shown(light, {}) == {
        "state": "red",
        "since": at,
        "red": {
            "since": at,
            "checks": ["types"],
            "checks_total": 1,
            "causes": [
                {
                    "kind": "code",
                    "reason": "failed_check",
                    "since": at,
                    "entries": [],
                    "entries_total": 0,
                    "first_red_sha": sha("b"),
                    "last_good_sha": None,
                    "unjudged": 0,
                    "pulls": None,
                    "pulls_total": None,
                    "pulls_unnamed": 0,
                    "repair": None,
                }
            ],
        },
    }


def test_a_response_time_is_judged_by_the_maximum_of_its_own_row(world: World) -> None:
    """What the judge hands to `owner.JUDGED` (`store.judging`): a row between the former bound and its maximum is not
    slow and one above its maximum is, by the default for a row that names none and by its own one else."""
    world.push("a")
    rows: dict[str, tuple[float, float | None]] = {"default within": (300.0, None)}
    rows |= {"default above": (maximum.DEFAULT_MS + 0.1, None)}
    rows |= {"default at": (maximum.DEFAULT_MS, None), "own within": (900.0, 1000.0), "own above": (1000.1, 1000.0)}
    rows |= {"lower within": (150.0, 200.0), "lower above": (300.0, 200.0)}
    world.times(**dict.fromkeys(rows, MINUTE))
    for entry, (duration, limit) in rows.items():
        world.writer.execute(
            "UPDATE hub.core_list_row SET duration = %s, maximum = %s WHERE repo_id = %s AND entry = %s",
            (duration, limit, world.repo, entry),
        )
    statement = (
        "WITH listed AS MATERIALIZED (SELECT r.* FROM hub.core_repo r WHERE r.id = ANY(%(repos)s::uuid[])), "
        + owner.JUDGED.replace("{where}", "AND b.id = ANY(%(ids)s::uuid[])")
        + " SELECT entry, slow FROM judged"
    )
    params = store.judging([(world.id(), world.org, world.repo)], world.clock())
    slow = dict(world.writer.execute(statement, params).fetchall())
    assert slow == {entry: entry.endswith("above") for entry in rows}
    world.step(60)  # the judge's own statement takes the same parameters
