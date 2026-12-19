"""U-HUB-prflow facts (ADR-1661 step 3; `agent_hub.prflow.facts`): the assessment of a head from the hub's own facts,
decided as auto-merge decides; the mapping without a database and the assessor against a real PostgreSQL."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.automerge import hubfacts
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.prflow import facts, jobs, store
from agent_hub.prflow.routes import Chain
from agent_hub.pulls import handoff
from tests.platform.hub.automerge.test_conditions import NOW, PASSING

HEAD = "a" * 40
ORG = UUID("01930000-0000-7000-8000-000000000003")
CLASSED = replace(PASSING, head_sha=HEAD)


def test_facts_that_pass_allow_the_merge() -> None:
    found = facts.assessment_of(CLASSED, NOW)
    assert (found.head_sha, found.review1, found.review2, found.light) == (HEAD, "clean", "clean", "passed")
    assert (found.merge_allowed, found.ready_allowed, found.holds, found.explanation) == (True, False, (), "")


def test_a_draft_that_meets_every_condition_may_become_ready() -> None:
    found = facts.assessment_of(replace(CLASSED, draft=True), NOW)
    assert (found.ready_allowed, found.merge_allowed, found.explanation) == (True, False, "draft")


def test_the_reviews_checks_and_holds_map_to_the_planner_s_words() -> None:
    found = facts.assessment_of(
        replace(CLASSED, review1="defects", review2="n_a", checks="pending", draft_hold="held"), NOW
    )
    assert (found.review1, found.review2, found.light) == ("defects", "missing", "pending")
    assert found.holds == ("draft_hold:held",)
    assert not found.merge_allowed
    assert facts.assessment_of(replace(CLASSED, review1="missing"), NOW).review1 == "missing"


def test_light_follows_the_gate_s_facts_not_every_check() -> None:
    red = replace(CLASSED, checks="failure", red_checks=True)
    assert facts.assessment_of(red, NOW).light == "failed"
    # a required workflow without a run makes `checks` pending; the light checks are missing, so they are dispatched
    assert facts.assessment_of(replace(CLASSED, checks="pending", light_missing=True), NOW).light == "missing"
    # only the verdict on A38 is red: no light check failed, so nothing is re-run
    assert facts.assessment_of(replace(CLASSED, checks="failure", red_checks=False), NOW).light == "pending"
    assert facts.assessment_of(replace(CLASSED, checks="none"), NOW).light == "pending"


def test_an_unread_timeline_is_no_hold_and_sends_nothing_back_to_draft() -> None:
    for state in ("unavailable", "pending"):
        found = facts.assessment_of(replace(CLASSED, draft_hold=state), NOW)
        assert (found.holds, found.merge_allowed) == ((), False)


def test_a_head_in_no_class_is_not_merged_unattended() -> None:
    found = facts.assessment_of(replace(CLASSED, change_class="none"), NOW)
    assert (found.merge_allowed, found.explanation) == (False, "not_eligible")


def _kept_facts() -> dict[str, Any]:
    known = {name: value for name, value in CLASSED.__dict__.items() if name not in ("head_key", "facts_key")}
    known["head_at"] = format_time(known["head_at"])
    known["merge_methods"] = list(known["merge_methods"])
    known.pop("head_sha")
    return known


def _seed(owner: psycopg.Connection[Any], *, built_ago: timedelta, built_head: str = HEAD) -> store.Pull:
    repo = UUID(str(uuid7()))
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, %s, now(), 'ok', 60, false)",
        (repo, ORG, f"invented-org/core-{repo.hex[-8:]}"),
    )
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, 7,"
        " 'Invented change', 'dev-one', false, 'open', 'develop', 'feature', %s, now() - interval '1 day',"
        " now() - interval '1 day', 'waiting', true, false, false, now() - interval '1 day', 'reconcile')",
        (uuid7(), ORG, repo, HEAD),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, 7, %s, %s, 'develop', %s, true, now() - %s, now() - %s)",
        (repo, ORG, built_head, json.dumps(_kept_facts()), built_ago, built_ago),
    )
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    return pull


def test_the_assessor_reads_fresh_facts_of_exactly_the_head(owner: psycopg.Connection[Any]) -> None:
    pull = _seed(owner, built_ago=timedelta(seconds=1))
    found = facts.FactsAssessor().assess(owner, pull)
    assert found is not None
    assert (found.head_sha, found.merge_allowed) == (HEAD, True)


def test_old_facts_or_facts_of_another_head_are_no_assessment(owner: psycopg.Connection[Any]) -> None:
    aged = _seed(owner, built_ago=timedelta(seconds=hubfacts.MAX_AGE_S + 60))
    assert facts.FactsAssessor().assess(owner, aged) is None
    other = _seed(owner, built_ago=timedelta(seconds=1), built_head="b" * 40)
    assert facts.FactsAssessor().assess(owner, other) is None


def _deliver(owner: psycopg.Connection[Any], pull: store.Pull, kind: str, name: str) -> None:
    """A check of the head as the webhook hand-off keeps GitHub's delivery (`agent_hub.pulls.handoff`)."""
    owner.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, 'completed', 'success', 1, now())",
        (uuid7(), ORG, pull.repo_id, HEAD, kind, name),
    )


def test_the_hub_s_own_status_coming_back_keeps_the_facts_fresh_and_writes_no_second_status(
    owner: psycopg.Connection[Any],
) -> None:
    """The write loop of Review 2 (migration 20261218195431_core_pull_changed_own_status): the status `agent/hub` the
    live job wrote comes back as a delivery; it is no change of the head, so the facts stay fresh, the assessment
    stays, and the next pass records no second status. Any other check of the head still makes the facts stale."""
    pull = _seed(owner, built_ago=timedelta(seconds=1))
    known = {pull.full_name.lower(): Chain.of(["develop", "main"])}
    now = owner.execute("SELECT now()").fetchone()[0]  # type: ignore[index]

    def decide() -> int:
        found = jobs.decide(
            owner, pull.repo_id, 7, now=now, known=known, budget=10, assessor=facts.FactsAssessor(), mode=store.LIVE
        )
        return found[1]

    def statuses() -> list[str]:
        rows = owner.execute("SELECT detail->>'description' FROM hub.core_pull_intent WHERE kind = 'status'")
        return [str(row[0]) for row in rows]

    assert decide() >= 1
    assert statuses() == ["merge_allowed"]
    _deliver(owner, pull, "status", "agent/hub")
    assert facts.FactsAssessor().assess(owner, pull) is not None
    assert decide() == 0
    assert statuses() == ["merge_allowed"]
    _deliver(owner, pull, "check_run", "lint")
    assert facts.FactsAssessor().assess(owner, pull) is None


def test_the_hub_s_own_status_through_the_webhook_hand_off_moves_no_change_but_counts_in_the_rollup(
    owner: psycopg.Connection[Any],
) -> None:
    """Review 1 of #1674 (migration 20261218204032_core_pull_changed_ci): the hand-off keeps the status `agent/hub` in
    the pull request's CI rollup, as GitHub's rollup shows it, and that change of `ci` alone moves no `changed_at`, so
    the facts stay fresh, also where a rollup change turns the class; a real check status still moves it."""
    pull = _seed(owner, built_ago=timedelta(seconds=1))
    # the seed's repository lists no counting base, so the hand-off derives `counted` false; an update that leaves
    # `read_at` keeps `changed_at` where it is
    owner.execute("UPDATE hub.core_pull SET counted = false WHERE repo_id = %s", (pull.repo_id,))

    def deliver(context: str, state: str, seq: int) -> None:
        payload = {
            "repository": {"full_name": pull.full_name},
            "sha": HEAD,
            "context": context,
            "state": state,
            "id": seq,
            "created_at": "2026-12-18T20:00:00Z",
            "updated_at": "2026-12-18T20:00:00Z",
        }
        with owner.transaction():
            now = owner.execute("SELECT now()").fetchone()[0]  # type: ignore[index]
            handoff.hand_off(owner, "status", payload, seq, now)

    def row() -> tuple[str, str, Any]:
        found = owner.execute(
            "SELECT ci, class, changed_at FROM hub.core_pull WHERE repo_id = %s AND number = 7", (pull.repo_id,)
        ).fetchone()
        assert found is not None
        return str(found[0]), str(found[1]), found[2]

    before = row()
    # the first appearance of the hub's status (always `success`) changes the rollup once: counted as GitHub counts
    # it, and nothing moved
    deliver("agent/hub", "success", 1)
    assert row() == ("success", before[1], before[2])
    assert facts.FactsAssessor().assess(owner, pull) is not None
    # even an explanation of a later state, were it posted as a failure, would move nothing: the class follows the
    # rollup and is no change of its own
    deliver("agent/hub", "failure", 3)
    assert row() == ("failure", "red", before[2])
    assert facts.FactsAssessor().assess(owner, pull) is not None
    deliver("ci/lint", "failure", 2)
    assert row()[2] > before[2]
    assert facts.FactsAssessor().assess(owner, pull) is None


def test_a_pull_request_the_reader_no_longer_keeps_is_no_assessment(owner: psycopg.Connection[Any]) -> None:
    pull = _seed(owner, built_ago=timedelta(seconds=1))
    gone = replace(pull, repo_id=UUID(int=1))
    assert facts.FactsAssessor().assess(owner, gone) is None
