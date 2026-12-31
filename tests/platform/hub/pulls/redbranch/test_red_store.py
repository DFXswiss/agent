"""The red phases of the listed branches on a real PostgreSQL (ADR-4679, `agent_hub.pulls.redbranch.store`): from the
deliveries of GitHub to the stored state, its causes with their commits and pull requests, and the audit rows. The
first test replays the night of 2026-12-31, on which both causes were open at once."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.pulls.redbranch import store
from agent_hub.pulls.redbranch.origin import Origin
from tests.platform.hub.pulls.redbranch.support import MAX_AGE, START, TESTS, TIMES, World, sha

RUN = "repository/contracts"
MINUTE = timedelta(minutes=1)


def test_a_night_with_an_expired_row_and_two_pull_requests_that_broke_the_branch_together(world: World) -> None:
    world.rule()
    world.push("a")
    world.light_checks("a")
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
    world.check("b", types=None)
    assert not world.step(60)  # pending: the state before stays
    world.push("c", "b", pull=4601)
    world.runs()
    world.check("b", types="cancelled")
    world.light_checks("c", types="failure", runs="failure")
    assert world.step(60)
    causes = world.causes()
    assert set(causes) == {"rows", "code"}
    assert (causes["code"].reason, causes["code"].since) == ("failed_check", world.clock() - MINUTE)
    assert causes["code"].came == Origin(sha("c"), sha("a"), unjudged=1, pulls=(4600, 4601))
    # the row is still the old cause, with its own begin
    assert (causes["rows"].id, causes["rows"].reason, causes["rows"].since) == (rows.id, "list_check_failed", expired)
    assert causes["rows"].came == rows.came

    # the type check is repaired, the row is not
    world.push("d", "c", pull=4616)
    world.runs()
    world.light_checks("d", runs="failure")
    assert world.step(60)
    assert set(world.causes()) == {"rows"}
    assert world.state() == ("red", expired)

    # the new row
    world.push("e", "d", pull=4623)
    world.runs(**{RUN: MINUTE})
    world.light_checks("e")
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
        ("changed", "causes_changed", "rows:row_expired", "code:failed_check,rows:list_check_failed"),
        ("changed", "causes_changed", "code:failed_check,rows:list_check_failed", "rows:list_check_failed"),
        ("closed", "checks_green", "rows:list_check_failed", "none"),
    ]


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
    world.check("b", types="failure")
    assert world.step(1)
    first = world.causes()["code"]
    world.push("c", "b")
    world.merged(13, "c")
    world.check("c", types="failure", tests="failure")
    assert world.step(1)
    assert first.checks == ("types",)
    assert world.causes()["code"] == replace(first, checks=("tests", "types"))
    (episode,) = store.episodes(world.writer, world.org)
    assert (episode.head_sha, episode.checks) == (sha("c"), ("tests", "types"))
    assert len(world.audit()) == 1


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


def test_a_branch_a_delivery_writes_is_left_to_the_next_pass(world: World, owner: psycopg.Connection[Any]) -> None:
    world.push("a")
    world.check("a", types="success")
    with owner.transaction():
        owner.execute("SELECT 1 FROM hub.core_branch WHERE id = %s FOR UPDATE", (world.id(),))
        assert not world.step(60)
    assert world.step()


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
    seeded = world.rows("SELECT org_id, tests_check, ignored_checks FROM hub.core_branch_rule")
    assert seeded == [
        (
            None,
            "heavy results check",
            ["release gate", "release gate run", "release source branch", "platform-release-source"],
        )
    ]  # no core repository was listed when the migration ran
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


def test_the_answer_of_the_summary_names_each_cause(world: World) -> None:
    assert world.light() is None
    world.green("a")
    light = world.light()
    assert light is not None
    assert store.shown(light) == {"state": "green", "since": "2026-11-21T12:00:00.000Z", "red": None}
    world.push("b", "a", forced=True)
    world.writer.execute("UPDATE hub.core_branch SET head_sha = %s WHERE id = %s", (sha("b"), world.id()))
    world.check("b", types="failure")
    assert world.step(1)
    light = world.light()
    assert light is not None
    at = "2026-11-21T12:01:00.000Z"
    assert store.shown(light) == {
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
                }
            ],
        },
    }
