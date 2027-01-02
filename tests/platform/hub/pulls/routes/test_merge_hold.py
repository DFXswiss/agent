"""What the hub's own merge decision holds is no pull request ready to merge (ADR-1869 section 7,
contracts/changes/PULL-MERGE-HOLD.md): the list and its filters, one pull request, the counts of the summary and of the
page of a GitHub owner say the same and name the condition, for every state the stored decision can have.

Red on the old state: every answer followed the row alone, so each held pull request below was `merge_ready`."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.evaluation import decide
from agent_hub.mergepolicy import engine
from agent_hub.merging import routes as merging_routes
from agent_hub.pulls import review_source
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.decisions import (
    EARLIER,
    FAILED,
    FROZEN,
    NO_EXECUTOR,
    OTHER_POLICY,
    UNJUDGED,
    UNREAD,
)
from tests.platform.hub.pulls.routes.support import SHA_A, SHA_B, Seed

Json = dict[str, Any]
CLEAN: Json = {
    "mergeable": "clean",
    "mergeable_head_sha": SHA_A,
    "mergeable_base_sha": SHA_B,
    "mergeable_current": True,
    "ci": "success",
    "review1_count": 1,
    "review1_result": "no_defect",
    "review1_head_sha": SHA_A,
    "review1_on_head": True,
    "review2_count": 1,
    "review2_result": "no_defect",
    "review2_head_sha": SHA_A,
    "review2_on_head": True,
    "merge_ready": True,
    "class": "merge_ready",
}
"""A row whose reviews, checks and merge state are clean."""


@pytest.fixture
def seed(desk: Desk) -> Seed:
    return Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())


def get(desk: Desk, path: str, **params: str) -> Json:
    response = desk.scene.reader.browser.get(f"/v1/orgs/{desk.scene.org}{path}", params=params)
    assert response.status_code == 200, response.text
    return dict(response.json())


def world(seed: Seed) -> str:
    """A repository with a pull request nothing holds (1), the one a test holds (2) and one whose own row waits (3)."""
    repo = seed.repo("invented/one", private=False, read_at=seed.now, reconciled_at=seed.now)
    seed.pull(repo, 1, **CLEAN)
    seed.pull(repo, 2, **CLEAN)
    seed.pull(repo, 3)
    seed.judge()
    return repo


def shows(desk: Desk, hold: Json | None) -> None:
    """Every read answers pull request 2 as held by `hold`, or as ready while it is None."""
    ready = [1, 2] if hold is None else [1]
    rows = {item["number"]: item for item in get(desk, "/pulls")["pulls"]}
    expected = ("merge_ready", True, None) if hold is None else ("waiting", False, hold)
    assert (rows[2]["class"], rows[2]["merge_ready"], rows[2]["merge_hold"]) == expected
    assert (rows[1]["class"], rows[1]["merge_hold"]) == ("merge_ready", None)
    assert (rows[3]["class"], rows[3]["merge_hold"]) == ("waiting", None)  # its own row says why it waits
    one = get(desk, "/pulls/invented/one/2")
    assert (one["class"], one["merge_ready"], one["merge_hold"]) == expected
    waiting = sorted({1, 2, 3} - set(ready))
    for params, numbers in (
        ({"class": "merge_ready"}, ready),
        ({"merge_ready": "1"}, ready),
        ({"class": "waiting"}, waiting),
        ({"merge_ready": "0"}, waiting),
        ({"counted_as": "ready", "repo": "invented/one"}, ready),
        ({"counted_as": "review", "repo": "invented/one"}, waiting),
    ):
        assert sorted(item["number"] for item in get(desk, "/pulls", **params)["pulls"]) == numbers, params
    summary = get(desk, "/pulls/summary")
    assert summary["repos"][0]["counts"]["merge_ready"] == summary["totals"]["merge_ready"] == len(ready)
    figures = get(desk, "/github/invented")["repos"][0]["pulls"]
    assert (figures["open"], figures["ready"], figures["review"]) == (3, len(ready), len(waiting))


@pytest.mark.parametrize("verdict", ["merge", "person"])
def test_a_pull_request_the_decision_does_not_hold_is_ready_to_merge(desk: Desk, seed: Seed, verdict: str) -> None:
    """Also one whose merge only a person may do: nothing of the hub is missing."""
    repo = world(seed)
    seed.judge(repo, 2, verdict=verdict)
    shows(desk, None)


@pytest.mark.parametrize(
    ("values", "hold"),
    [
        ({"verdict": "wait", "blockers": ["checks"], "hold": EARLIER}, EARLIER),
        # the freeze is over (there is no row of it): the decision is judged again
        ({"verdict": "blocked", "blockers": ["frozen", "checks"], "hold": FROZEN}, UNREAD),
        ({"verdict": "unknown", "blockers": ["assessment_failed"]}, FAILED),
        # a decision of a hub from before it kept the condition: judged again within a cycle of the job
        ({"verdict": "wait", "blockers": ["checks"]}, UNJUDGED),
        ({"built_at": timedelta(seconds=600)}, None),
        ({"built_at": timedelta(seconds=601)}, UNREAD),
    ],
    ids=["aggregate_earlier", "thawed", "failed", "no_condition_kept", "just_fresh", "stale"],
)
def test_every_read_names_what_holds_it_and_no_count_calls_it_ready(
    desk: Desk, seed: Seed, values: Json, hold: Json | None
) -> None:
    repo = world(seed)
    if "built_at" in values:
        values = {**values, "built_at": seed.now - values["built_at"]}
    seed.judge(repo, 2, **values)
    shows(desk, hold)


@pytest.mark.parametrize(
    ("change", "hold"),
    [
        # the hub may delete no row (E-66): the only decision is one of another pull request
        ("UPDATE hub.core_pull_decision SET number = 1002 WHERE number = 2", UNJUDGED),
        ("UPDATE hub.core_pull_decision SET head_sha = %(b)s, assessed_sha = %(b)s WHERE number = 2", UNJUDGED),
        ("UPDATE hub.core_pull_decision SET source_changed_at = %(before)s WHERE number = 2", UNREAD),
        ("UPDATE hub.core_pull_decision SET facts_built_at = NULL WHERE number = 2", UNREAD),
    ],
    ids=["never_judged", "another_head", "changed_since", "without_facts"],
)
def test_what_the_hub_has_not_judged_is_not_ready_and_says_so(desk: Desk, seed: Seed, change: str, hold: Json) -> None:
    world(seed)
    seed.run(change, {"b": SHA_B, "before": seed.now - timedelta(minutes=1)})
    seed.settle()
    shows(desk, hold)


FREEZE = (
    "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%(org)s, %(frozen)s, %(org)s, %(now)s)"
    " ON CONFLICT (org_id) DO UPDATE SET frozen = EXCLUDED.frozen"
)


def test_a_freeze_after_the_decision_holds_every_pull_request_and_its_end_none(desk: Desk, seed: Seed) -> None:
    """Red on the old state: the freeze changes no row and no decision, so both stayed ready to merge."""
    world(seed)
    seed.run(FREEZE, {"org": seed.org, "now": seed.now, "frozen": True})
    seed.settle()
    rows = {item["number"]: item for item in get(desk, "/pulls")["pulls"]}
    assert [rows[number]["merge_hold"] for number in (1, 2, 3)] == [FROZEN, FROZEN, None]
    assert get(desk, "/pulls/summary")["totals"]["merge_ready"] == 0
    seed.run(FREEZE, {"org": seed.org, "now": seed.now, "frozen": False})
    seed.settle()
    shows(desk, None)


def test_a_change_of_the_freeze_begins_the_next_pass_of_the_job(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """KONZEPT E-105: the pages say it at once, not with the job's interval."""
    woken: list[str] = []
    monkeypatch.setattr(merging_routes, "wake", woken.append)
    path = f"/v1/orgs/{desk.scene.org}/merge-freeze"
    for frozen in (True, False):
        assert desk.scene.admin.browser.put(path, json={"frozen": frozen}).status_code == 200
    assert woken == [review_source.HOLD_JOB] * 2


@pytest.mark.parametrize(
    ("conclusion", "after", "hold"),
    [("failure", 1, UNREAD), (None, 1, UNREAD), ("success", 1, None), ("failure", -1, None)],
    ids=["failed", "running", "passed", "older"],
)
def test_a_check_of_githubs_merge_commit_newer_than_the_facts_ends_the_decision(
    desk: Desk, seed: Seed, conclusion: str | None, after: int, hold: Json | None
) -> None:
    """Red on the old state: a check of the merge commit moves no row of the pull request, so it stayed ready."""
    repo = world(seed)
    facts = {"repo_id": repo, "number": 2, "org_id": seed.org, "head_sha": SHA_A, "base_ref": "develop"}
    built = {"checks_read": True, "merge_sha": SHA_B, "built_at": seed.now, "source_read_at": seed.now}
    seed.insert("core_pull_facts", {**facts, **built, "facts": Jsonb({})})
    seed.insert(
        "core_check",
        {
            "id": seed.id(),
            "org_id": seed.org,
            "repo_id": repo,
            "head_sha": SHA_B,
            "kind": "check_run",
            "workflow": "CI",
            "name": "tests",
            "status": "in_progress" if conclusion is None else "completed",
            "conclusion": conclusion,
            "github_id": 1,
            "read_at": seed.now + timedelta(seconds=after),
        },
    )
    seed.settle()
    shows(desk, hold)


@pytest.mark.parametrize(
    ("kind", "name", "facts", "hold"),
    [
        ("status", "agent/heavy", {"heavy_checks": ["agent/heavy"]}, None),
        ("check_run", "agent/heavy", {"heavy_checks": ["agent/heavy"]}, UNREAD),
        ("status", "agent/light", {"heavy_checks": ["agent/heavy"]}, UNREAD),
        ("status", "agent/heavy", {}, UNREAD),  # without the kept names every status counts
        ("status", "agent/heavy", {"heavy_checks": "agent/heavy"}, UNREAD),  # what is no list names none
    ],
    ids=["left_over", "check_run_of_the_name", "another_status", "no_names", "no_list"],
)
def test_a_status_an_earlier_controller_left_of_a_heavy_check_holds_nothing(
    desk: Desk, seed: Seed, *, kind: str, name: str, facts: Json, hold: Json | None
) -> None:
    """As `agent_hub.merging.conditions` reads the checks of the merge commit (ADR-4552). Red before: a left-over
    status held the merge, since no heavy check runs in the CI and ends it."""
    repo = world(seed)
    of_pull = {"repo_id": repo, "number": 2, "org_id": seed.org, "head_sha": SHA_A, "base_ref": "develop"}
    built = {"checks_read": True, "merge_sha": SHA_B, "built_at": seed.now, "source_read_at": seed.now}
    seed.insert("core_pull_facts", {**of_pull, **built, "facts": Jsonb(facts)})
    check = {"id": seed.id(), "org_id": seed.org, "repo_id": repo, "head_sha": SHA_B, "kind": kind, "workflow": ""}
    ended = {"status": "completed", "conclusion": "failure", "read_at": seed.now + timedelta(seconds=1)}
    seed.insert("core_check", {**check, **ended, "name": name, "github_id": 1})
    seed.settle()
    shows(desk, hold)


@pytest.mark.parametrize(
    ("change", "hold"),
    [
        ("UPDATE hub.core_pull_facts SET failure = 'checks_unreadable' WHERE number = 2", UNREAD),
        ("UPDATE hub.core_repo SET reader = 'throttled', reader_reset_at = %(now)s, reconcile_seconds = NULL", UNREAD),
        ("UPDATE hub.core_repo SET reader = 'not_configured', reconcile_seconds = NULL", UNREAD),
        ("UPDATE hub.core_repo SET read_error = 'forbidden'", UNREAD),
        ("UPDATE hub.core_repo SET read_failure = 'unavailable', read_failure_at = %(now)s", UNREAD),
        ("UPDATE hub.core_repo SET read_failure = 'rate_limited', read_failure_at = %(now)s", None),
    ],
    ids=["failed_build", "throttled", "not_configured", "unreadable", "failed_read", "rate_limit"],
)
def test_a_passing_decision_whose_facts_can_no_longer_decide_is_not_ready(
    desk: Desk, seed: Seed, change: str, hold: Json | None
) -> None:
    """The conditions under which the job of the decisions marks the stored view as being read again
    (`agent_hub.evaluation.decide._STALE`). Red before: the page said "ready" beside a view that was built again."""
    repo = world(seed)
    of_pull = {"repo_id": repo, "number": 2, "org_id": seed.org, "head_sha": SHA_A, "base_ref": "develop"}
    built = {"checks_read": True, "facts": Jsonb({}), "built_at": seed.now, "source_read_at": seed.now}
    seed.insert("core_pull_facts", {**of_pull, **built})
    seed.settle()
    shows(desk, None)
    seed.run(change, {"now": seed.now})
    seed.settle()
    rows = {item["number"]: item for item in get(desk, "/pulls")["pulls"]}
    assert (rows[2]["merge_ready"], rows[2]["merge_hold"]) == (hold is None, hold)


def test_a_waiting_decision_keeps_its_own_condition_while_the_facts_are_built_again(desk: Desk, seed: Seed) -> None:
    repo = world(seed)
    seed.judge(repo, 2, verdict="wait", blockers=["checks"], hold=EARLIER)
    seed.run("UPDATE hub.core_repo SET read_error = 'forbidden'", {})
    seed.settle()
    rows = {item["number"]: item for item in get(desk, "/pulls")["pulls"]}
    assert [rows[number]["merge_hold"] for number in (1, 2)] == [UNREAD, EARLIER]


def test_a_decision_of_another_merge_policy_holds_until_the_hub_judges_again(desk: Desk, seed: Seed) -> None:
    world(seed)
    seed.run("UPDATE hub.core_pull_decision SET rule_version = 'mp-before' WHERE number = 2", {})
    seed.settle()
    shows(desk, OTHER_POLICY)


@pytest.mark.parametrize(
    ("closed", "found"),
    [
        ({"executor": False}, NO_EXECUTOR["found"]),
        ({"orgs": frozenset()}, NO_EXECUTOR["found"]),
        ({"gates": (decide.UNASSESSED,)}, {"code": "assessor_unavailable", "values": {}}),
        ({"gates": (engine.CRITERIA,)}, {"code": "criteria_missing", "values": {}}),
    ],
    ids=["no_executor", "not_this_organization", "no_assessor", "no_criteria"],
)
def test_a_hub_that_merges_nothing_calls_nothing_ready(desk: Desk, seed: Seed, closed: Json, found: Json) -> None:
    """Red on the old state: the decision alone made both ready, whether the hub could merge or not."""
    world(seed)
    seed.settle(**closed)
    rows = {item["number"]: item for item in get(desk, "/pulls")["pulls"]}
    assert [rows[number]["merge_ready"] for number in (1, 2)] == [False, False]
    assert [rows[number]["merge_hold"]["found"] for number in (1, 2)] == [found, found]
    seed.settle()
    shows(desk, None)


def test_a_blocked_decision_on_facts_that_are_too_old_names_no_blocker_of_before(desk: Desk, seed: Seed) -> None:
    repo = world(seed)
    built = seed.now - timedelta(seconds=600)
    seed.judge(repo, 2, verdict="wait", blockers=["checks"], hold=EARLIER, built_at=built)
    shows(desk, EARLIER)
    seed.settle(seed.now + timedelta(seconds=1))
    rows = {item["number"]: item for item in get(desk, "/pulls")["pulls"]}
    assert rows[2]["merge_hold"] == UNREAD


def test_a_request_shows_what_is_stored_whatever_changed_since(desk: Desk, seed: Seed) -> None:
    """KONZEPT E-101: a request works nothing out. Red on the old state: each of these changes changed its answer
    without a stored value."""
    world(seed)
    seed.run("UPDATE hub.core_pull_decision SET verdict = 'unknown', facts_built_at = NULL, assessed_sha = NULL", {})
    desk.hub.clock.advance(3600)
    shows(desk, None)


def test_an_ignored_one_that_is_held_changes_no_count(desk: Desk, seed: Seed) -> None:
    """The summary subtracts what the caller ignores by the same condition: a held one was never counted."""
    repo = world(seed)
    seed.judge(repo, 2, verdict="wait", blockers=["checks"], hold=EARLIER)
    ignore = {"repo": "invented/one", "number": 2}
    assert desk.scene.reader.browser.post(f"/v1/orgs/{desk.scene.org}/pulls/ignores", json=ignore).status_code == 200
    seed.count()  # the job the route woke
    counts = get(desk, "/pulls/summary")["repos"][0]["counts"]
    assert (counts["open"], counts["merge_ready"]) == (2, 1)
    [held] = get(desk, "/pulls", ignored="1")["pulls"]
    assert (held["number"], held["merge_ready"], held["merge_hold"]) == (2, False, EARLIER)
