"""U-HUB-prflow facts (ADR-1661 step 3; `agent_hub.prflow.facts`): the assessment of a head from the hub's own facts,
decided as auto-merge decides; the mapping without a database and the assessor against a real PostgreSQL."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.automerge import holds, hubfacts, ignores, review_columns, unchanged
from agent_hub.automerge.rules import checks, draft_hold
from agent_hub.coordinator import checks as red_checks
from agent_hub.coordinator import store as coordinator
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.operations import readying
from agent_hub.prflow import facts, jobs, live, plan, start, store
from agent_hub.prflow.events import View
from agent_hub.prflow.routes import Chain
from agent_hub.pulls import handoff
from tests.platform.hub.automerge.test_conditions import NOW, PASSING

HEAD = "a" * 40
ORG = UUID("01930000-0000-7000-8000-000000000003")
CLASSED = replace(PASSING, head_sha=HEAD)


def test_facts_that_pass_allow_the_merge() -> None:
    found = facts.assessment_of(CLASSED, NOW, {checks.ROWS: "success"})
    assert (found.head_sha, found.review1, found.review2, found.light) == (HEAD, "clean", "clean", "passed")
    assert (found.merge_allowed, found.ready_allowed, found.holds, found.explanation) == (True, False, (), "")


def test_facts_that_say_nothing_of_the_rows_pass_no_light_check() -> None:
    """ADR-3478: facts of an earlier build name no state of the rows, which is no green one."""
    found = facts.assessment_of(CLASSED, NOW)
    assert (found.light, found.heavy_rows_open, found.heavy_rows_unjudged) == ("pending", False, True)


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


@pytest.mark.parametrize(
    ("triage", "planned", "named"),
    [
        ({"rerun": [[50, 1], [51, 1]], "going": False}, ["ci_rerun"], (50, 51)),
        ({"rerun": [[50, 1], [51, 2]], "going": False}, ["ci_rerun"], (50,)),  # 51 had its re-run already
        ({"rerun": [], "going": False}, ["fix_checks"], ()),  # cancelled by a person, a gate, or not all read
        ({"rerun": [], "going": True}, [], ()),  # neither before the red run ended
        (None, ["fix_checks"], ()),  # facts without a triage prove nothing
        *(  # nor does a triage with an entry out of form
            ({"rerun": [[50, 1], entry], "going": False}, ["fix_checks"], ())
            for entry in (["51", 1], [], [51], [51, "1"], [51, None], [51, True], [51, 0], [51, 1, 1], 51)
        ),
    ],
)
def test_only_a_run_the_triage_names_is_re_run(triage: object, planned: list[str], named: tuple[int, ...]) -> None:
    """Red before: every red run counted as one the hub may re-run, also one a person had cancelled; and the attempt
    was not read, so a run at its second one, or without any, was named as well."""
    red = replace(CLASSED, checks="failure", red_checks=True, draft=True)
    kept = {checks.ROWS: "success", **({} if triage is None else {"triage": triage})}
    found = facts.assessment_of(red, NOW, kept)
    view = View("o/r", 7, HEAD, "develop", "feature", "open", draft=True, fork=False, labels=(), at=NOW)
    chain = Chain.of(("develop", "staging", "main"))
    intents = plan.plan(view, found, chain, plan.Done(), now=NOW, budget=10).intents
    assert [intent.kind for intent in intents if intent.kind in ("ci_rerun", "fix_checks")] == planned
    # the same right before the write, which names these runs alone
    assert (live.RECHECK["ci_rerun"](found), found.light_reruns) == (bool(named), named)


@pytest.mark.parametrize(
    ("red", "state", "light"),
    [(False, "success", "passed"), (True, "failure", "failed"), (False, "pending", "pending")],
)
def test_the_rows_of_the_heavy_runs_are_no_light_check(red: bool, state: str, light: str) -> None:
    """ADR-3478: the red check of the rows holds Ready and the merge, and the light checks are judged without it."""
    draft = replace(CLASSED, checks="failure", red_checks=True, draft=True)
    kept = {checks.ROWS: "failure", checks.LIGHT_ALONE: {"red": red, "checks": state}}
    found = facts.assessment_of(draft, NOW, kept)
    assert (found.light, found.heavy_rows_open) == (light, True)
    assert (found.ready_allowed, found.merge_allowed) == (False, False)
    assert not facts.assessment_of(replace(draft, draft=False), NOW, kept).merge_allowed
    assert facts.assessment_of(replace(draft, light_missing=True), NOW, kept).light == ("failed" if red else "missing")
    assert facts.assessment_of(draft, NOW).heavy_rows_open is False
    waiting = replace(draft, checks="pending", red_checks=False, rows_open=True)  # `hubfacts.facts_of`; no red check
    unrun = facts.assessment_of(waiting, NOW, {**kept, checks.ROWS: "open"})
    assert (unrun.light, unrun.heavy_rows_open, unrun.heavy_rows_unjudged) == (light, True, False)
    assert (unrun.ready_allowed, unrun.merge_allowed) == (False, False)
    unjudged = facts.assessment_of(draft, NOW, {**kept, checks.ROWS: "pending"})
    assert unjudged.light == ("failed" if red else "pending")  # a missing verdict lets nothing pass
    assert (unjudged.heavy_rows_open, unjudged.heavy_rows_unjudged) == (False, True)


@pytest.mark.parametrize("rows_open", [False, True])
@pytest.mark.parametrize(
    ("red", "state", "missing", "light"),
    [
        (False, "success", False, "passed"),
        (False, "pending", False, "pending"),
        (False, "pending", True, "missing"),
        (True, "failure", False, "failed"),
    ],
)
def test_a_refused_row_is_no_light_check(*, red: bool, state: str, missing: bool, light: str, rows_open: bool) -> None:
    """ADR-3374 with ADR-3478: the verdict holds Ready and the merge and is named, and the light checks are judged
    without it. Red before: `failed` in each case, so a re-run of green checks was planned and no start was."""
    kept: dict[str, Any] = {checks.ROWS: "success"}
    if rows_open:
        kept = {checks.ROWS: "failure", checks.LIGHT_ALONE: {"red": red, "checks": state}}
    built = hubfacts.Built(HEAD, "develop", {"checks": state, "red_checks": red, **kept}, hubfacts.Checked(True))
    after = ignores.with_reasons(built, [["web", ignores.OWN], ["hub", ignores.CLOSED], ["web 2", ignores.OWN]]).facts
    draft = replace(CLASSED, checks=after["checks"], red_checks=after["red_checks"], light_missing=missing, draft=True)
    found = facts.assessment_of(draft, NOW, after)
    assert (found.light, found.heavy_rows_open, found.heavy_rows_unjudged) == (light, True, False)
    assert found.ignores_refused == (ignores.OWN, ignores.CLOSED)
    assert (found.ready_allowed, found.merge_allowed) == (False, False)


def test_an_entry_that_did_not_read_holds_the_head_and_names_no_refusal() -> None:
    kept = {"checks": "success", "red_checks": False, checks.ROWS: "success"}
    built = hubfacts.Built(HEAD, "develop", kept, hubfacts.Checked(True))
    after = ignores.with_reasons(built, [["a.csv", ignores.UNREAD]]).facts
    found = facts.assessment_of(replace(CLASSED, checks=after["checks"], red_checks=False), NOW, after)
    assert (found.light, found.heavy_rows_open, found.heavy_rows_unjudged) == ("pending", False, True)
    assert (found.ignores_refused, found.merge_allowed) == ((), False)


def test_an_unread_timeline_is_no_hold_and_sends_nothing_back_to_draft() -> None:
    for state in ("unavailable", "pending"):
        found = facts.assessment_of(replace(CLASSED, draft_hold=state), NOW)
        assert (found.holds, found.merge_allowed) == ((), False)


def test_a_members_head_is_neither_merged_nor_taken_out_of_draft_unattended() -> None:
    """The owner's decision of 2026-12-26."""
    found = facts.assessment_of(replace(CLASSED, from_admin=False), NOW)
    assert (found.merge_allowed, found.ready_allowed, found.explanation) == (False, False, "not_admin")
    draft = facts.assessment_of(replace(CLASSED, from_admin=False, draft=True), NOW)
    assert (draft.merge_allowed, draft.ready_allowed) == (False, False)
    # what its session does before that stays the hub's: the reviews and checks read as before
    red = facts.assessment_of(replace(CLASSED, from_admin=False, checks="failure", red_checks=True), NOW)
    assert (red.review1, red.review2, red.light) == ("clean", "clean", "failed")


def test_a_head_in_no_class_is_not_merged_unattended() -> None:
    found = facts.assessment_of(replace(CLASSED, change_class="none"), NOW)
    assert (found.merge_allowed, found.explanation) == (False, "not_eligible")


FORK = replace(CLASSED, fork=True)
ALLOWING = {
    "workflow_approval": True,
    "one_review_author": False,
    "public_ci": True,
    "ci_unchanged": True,
    "enforced": True,
    "reviews_on_head": True,
}
"""The fact `fork_approval` of a fork's head whose held runs may be approved (`hubfacts.FORK_APPROVAL`)."""


def _approval(found: Any = ALLOWING, **changes: Any) -> bool:
    kept = {hubfacts.FORK_APPROVAL: found}
    return facts.assessment_of(replace(FORK, **changes), NOW, kept).fork_approval_allowed


def test_the_held_runs_of_a_fork_may_be_approved_on_the_hub_s_own_facts() -> None:
    assert _approval() is True


def test_an_approval_needs_both_reviews_of_exactly_the_head_for_every_fork() -> None:
    listed = {**ALLOWING, "one_review_author": True}
    assert _approval(listed) is True
    assert _approval(listed, review2="missing") is False  # the one-review waiver of the trusted file stands for none
    assert _approval(listed, review1="missing") is False
    carried = [{"base": "b" * 40, "record": "invented"}]
    kept: dict[str, Any] = {hubfacts.FORK_APPROVAL: ALLOWING, "visual_carried": carried}
    assert facts.assessment_of(FORK, NOW, kept).fork_approval_allowed is False  # a carried review names another head
    # while the switch `records_decide` is off the carry is one of the comments, which only the build's flag names
    assert _approval({**listed, "reviews_on_head": False}) is False
    kept["visual_carried"] = []
    after = facts.assessment_of(replace(FORK, review2="missing"), NOW, kept, review2_after=True)
    assert after.fork_approval_allowed is False  # where Review 2 follows the merge as well


def test_each_condition_of_the_fork_approval_fails_closed() -> None:
    assert _approval(fork=False) is False
    assert _approval(open=False) is False
    assert _approval(review1="defects") is False
    assert _approval(review2="missing") is False
    assert _approval(review2="waived") is False
    for name in ("workflow_approval", "public_ci", "ci_unchanged", "enforced", "reviews_on_head"):
        assert _approval({**ALLOWING, name: False}) is False
        assert _approval({key: value for key, value in ALLOWING.items() if key != name}) is False
        assert _approval({**ALLOWING, name: "true"}) is False
    assert _approval(None) is False
    assert _approval(["workflow_approval"]) is False
    # without the kept facts (the decision's `Facts` carry no `fork_approval`) nothing is approved
    assert facts.assessment_of(FORK, NOW).fork_approval_allowed is False


def _kept_facts() -> dict[str, Any]:
    known = {name: value for name, value in CLASSED.__dict__.items() if name not in ("head_key", "facts_key")}
    known["head_at"] = format_time(known["head_at"])
    known["merge_methods"] = list(known["merge_methods"])
    known.pop("head_sha")
    known[checks.ROWS] = "success"
    known[review_columns.BUILT] = True  # built as a hub of the switch `records_decide` builds them
    return known


def _seed(owner: psycopg.Connection[Any], *, built_ago: timedelta, built_head: str = HEAD) -> store.Pull:
    """A pull request the task of an admin created (`agent_hub.automerge.admins`), with its kept facts."""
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
    task, admin = uuid7(), uuid7()
    owner.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, 'user', 'admin', 0)",
        (ORG, admin),
    )
    owner.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%s, %s, %s, %s, 'idle', now(), now(), now())",
        (task, ORG, uuid7(), admin),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        " VALUES (%s, %s, %s, 7, %s, %s, 'created', 'operation', now())",
        (uuid7(), ORG, repo, task, uuid7()),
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


@pytest.mark.parametrize("records", [False, True])
def test_the_facts_of_a_quiet_head_prove_more_with_every_build_and_renewal(
    owner: psycopg.Connection[Any], records: bool
) -> None:
    """The row of the pull request does not change, so its time stands still; what the build proves counts and, after a
    renewal, what the mirror proves by then, however much later the build was taken: a walk of the ledger over several
    passes leaves any distance between them. A renewal the mirror proves nothing newer for adds nothing, and facts that
    name no such time prove nothing. Red before: a fixed time before the build, longer or shorter than the walk."""
    pull, minute = _seed(owner, built_ago=timedelta(minutes=1)), timedelta(minutes=1)
    row = owner.execute(
        "SELECT now(), GREATEST(read_at, changed_at) FROM hub.core_pull WHERE repo_id = %s", (pull.repo_id,)
    ).fetchone()
    assert row is not None
    at, read = row
    due = hubfacts.Due(pull.repo_id, 7, pull.full_name, read)
    built = hubfacts.Built(HEAD, "develop", _kept_facts(), hubfacts.Checked(read=True))

    def proven() -> datetime | None:
        found = facts.FactsAssessor(records=records).assess(owner, pull)
        assert found is not None
        return found.proven_at

    assert proven() is None  # facts a hub from before the column kept
    for later, proof in ((timedelta(), at - 30 * minute), (5 * minute, at - 4 * minute)):
        assert hubfacts.keep(owner, ORG, due, at + later, built=built, failure=None, proven_at=proof)
        assert proven() == proof
    stood: Any = None
    taken = at + 5 * minute
    seen = unchanged.Seen("", "", HEAD, None, None, True, (), "develop", stood, taken, taken, finished=False)
    for mirror, kept, proof in (
        (at - 5 * minute, taken, at - 4 * minute),
        (at + minute, taken, at + minute),
        (at + 7 * minute, at + 7 * minute, at + 7 * minute),
    ):
        done = unchanged.renew(
            owner, (pull.repo_id, 7), seen, at + 9 * minute, read, proven_at=mirror, aged_s=hubfacts.REBUILD_S
        )
        assert (done, proven()) == (kept, proof)
    assert hubfacts.keep(owner, ORG, due, at + 10 * minute, built=built, failure=None)
    assert proven() is None


@pytest.mark.parametrize("records", [False, True])
def test_a_head_the_reader_counts_no_changed_file_of_is_unchanged(
    owner: psycopg.Connection[Any], records: bool
) -> None:
    """Red before: nothing told the planner what the coordinator waits for. A count of another head says nothing."""
    pull = _seed(owner, built_ago=timedelta(seconds=1))
    owner.execute(RECORDED, (pull.repo_id,))
    for count, head, expected in ((None, None, False), (0, HEAD, True), (0, "b" * 40, False), (1, HEAD, False)):
        owner.execute(
            "UPDATE hub.core_pull SET changed_files = %s, changed_files_head = %s WHERE repo_id = %s AND number = 7",
            (count, head, pull.repo_id),
        )
        found = facts.FactsAssessor(records=records).assess(owner, pull)
        assert found is not None
        assert found.unchanged is expected, (count, head)


def test_the_assessor_reads_the_fork_approval_the_build_kept(owner: psycopg.Connection[Any]) -> None:
    pull = _seed(owner, built_ago=timedelta(seconds=1))
    found = facts.FactsAssessor().assess(owner, pull)
    assert found is not None
    assert found.fork_approval_allowed is False  # a head of the repository itself
    kept = {**_kept_facts(), "fork": True, hubfacts.FORK_APPROVAL: ALLOWING}
    owner.execute(
        "UPDATE hub.core_pull_facts SET facts = %s WHERE repo_id = %s AND number = 7", (json.dumps(kept), pull.repo_id)
    )
    found = facts.FactsAssessor().assess(owner, pull)
    assert found is not None
    assert found.fork_approval_allowed is True


def test_a_fork_whose_facts_allow_it_records_the_approval_of_its_held_runs_once(
    owner: psycopg.Connection[Any],
) -> None:
    """End to end on the shadow job's decision (`jobs.decide`) with the shipped assessor: the facts the build kept for a
    fork's head allow the approval, so `ci_approve` is recorded once for the head and its cycle, in the mode the pass
    records in; a head of the repository itself, or facts that do not allow it, record none."""
    pull = _seed(owner, built_ago=timedelta(seconds=1))
    known = {pull.full_name.lower(): Chain.of(["develop", "main"])}
    now = owner.execute("SELECT now()").fetchone()[0]  # type: ignore[index]

    def keep(**changes: Any) -> None:
        owner.execute(
            "UPDATE hub.core_pull_facts SET facts = %s WHERE repo_id = %s AND number = 7",
            (json.dumps({**_kept_facts(), **changes}), pull.repo_id),
        )

    def approvals() -> list[tuple[str, dict[str, Any], str]]:
        rows = owner.execute(
            "SELECT head_sha, detail, mode FROM hub.core_pull_intent WHERE repo_id = %s AND kind = 'ci_approve'",
            (pull.repo_id,),
        )
        return [(str(row[0]), dict(row[1]), str(row[2])) for row in rows]

    def decide() -> None:
        jobs.decide(
            owner, pull.repo_id, 7, now=now, known=known, budget=10, assessor=facts.FactsAssessor(), mode=store.LIVE
        )

    decide()
    assert approvals() == []  # a head of the repository itself
    keep(fork=True, **{hubfacts.FORK_APPROVAL: {**ALLOWING, "public_ci": False}})
    decide()
    assert approvals() == []
    keep(fork=True, **{hubfacts.FORK_APPROVAL: ALLOWING})
    decide()
    decide()
    assert approvals() == [(HEAD, {"cycle": "0"}, "live")]


def test_old_facts_or_facts_of_another_head_are_no_assessment(owner: psycopg.Connection[Any]) -> None:
    aged = _seed(owner, built_ago=timedelta(seconds=hubfacts.MAX_AGE_S + 60))
    assert facts.FactsAssessor().assess(owner, aged) is None
    other = _seed(owner, built_ago=timedelta(seconds=1), built_head="b" * 40)
    assert facts.FactsAssessor().assess(owner, other) is None


@pytest.mark.parametrize("records", [False, True])
def test_facts_without_the_evidence_a_repository_owes_are_no_assessment(
    owner: psycopg.Connection[Any], records: bool
) -> None:
    """ADR-3826 amendment of 2026-12-29: Ready and the flow take the kept facts of a repository whose light checks the
    platform runs only with the current evidence mark (`hubfacts.evidenced`), as auto-merge's decisions do. Red before:
    the assessor asked `fresh` without the repository, so facts an earlier build judged decided for `MAX_AGE_S`."""
    pull = _seed(owner, built_ago=timedelta(seconds=1))
    assert facts.FactsAssessor(records=records).assess(owner, pull) is not None  # a repository that owes no mark
    owner.execute("UPDATE hub.core_repo SET full_name = 'dfxswiss/backend' WHERE id = %s", (pull.repo_id,))
    assert facts.FactsAssessor(records=records).assess(owner, pull) is None
    for mark, assessed in (("an-earlier-version", False), (hubfacts.EVIDENCE_VERSION, True)):
        _facts_set(owner, [pull.repo_id], {hubfacts.EVIDENCE_CHECK: mark})
        assert (facts.FactsAssessor(records=records).assess(owner, pull) is not None) is assessed, mark


def test_fresh_facts_of_another_base_are_no_assessment(owner: psycopg.Connection[Any]) -> None:
    """A pull request retargeted without a push keeps fresh facts of its old base: they decide nothing (the intent is
    deferred) until the reader builds them for the base the view names."""
    pull = _seed(owner, built_ago=timedelta(seconds=1))
    assert facts.FactsAssessor().assess(owner, pull) is not None
    owner.execute("UPDATE hub.core_pull_facts SET base_ref = 'main' WHERE repo_id = %s", (pull.repo_id,))
    assert facts.FactsAssessor().assess(owner, pull) is None
    assert facts.FactsAssessor().assess(owner, replace(pull, view=replace(pull.view, base="main"))) is not None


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
    _deliver(owner, pull, "status", "agent/light-checks")
    assert facts.FactsAssessor().assess(owner, pull) is not None
    assert decide() == 0
    assert statuses() == ["merge_allowed"]
    _deliver(owner, pull, "check_run", "lint")
    assert facts.FactsAssessor().assess(owner, pull) is None


def test_the_hub_s_own_statuses_through_the_webhook_hand_off_change_nothing(owner: psycopg.Connection[Any]) -> None:
    """The hand-off stores both statuses and leaves them out of the CI rollup (`derive.HUB_STATUSES`; Review 2 of #3240
    for `agent/hub`), so neither moves the class nor `changed_at` and the facts stay fresh; a real check status does."""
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
    assert before[0] == "none"
    for number, context in enumerate(("agent/light-checks", "agent/hub"), start=1):
        for seq, state in enumerate(("pending", "failure", "success"), start=10 * number):
            deliver(context, state, seq)
            assert row() == before
        kept = owner.execute("SELECT conclusion FROM hub.core_check WHERE name = %s", (context,)).fetchall()
        assert kept == [("success",)]
    assert facts.FactsAssessor().assess(owner, pull) is not None
    deliver("ci/lint", "failure", 2)
    assert row()[2] > before[2]
    assert facts.FactsAssessor().assess(owner, pull) is None


def _columns(first: Any = None, first_on: Any = None, second: Any = None, second_on: Any = None) -> Any:
    """A row of `facts._FACTS_RECORDED` with only the review columns (from `row[13]` on)."""
    return (None,) * 13 + (first, first_on, second, second_on)


def test_with_records_the_review_columns_decide_the_reviews() -> None:
    """Switch `records_decide` (docs/platform/pull-request-records.md, "The record decides"): Review 1 and Review 2 of
    the assessment are those of the pull request's review columns, which only the review records set then; the
    review comments the build read decide nothing."""
    assert (facts.from_records(CLASSED, _columns()).review1, CLASSED.review1) == ("missing", "clean")
    found = facts.from_records(CLASSED, _columns("no_defect", True, "defects", True))
    assert (found.review1, found.review2) == ("clean", "defects")
    # a run of another head, an invalid one or an unknown result is no review of the head
    found = facts.from_records(CLASSED, _columns("no_defect", False, "invalid", True))
    assert (found.review1, found.review2) == ("missing", "missing")
    found = facts.from_records(CLASSED, _columns("defects", None, None, None))
    assert (found.review1, found.review2) == ("missing", "missing")
    # `one_review_authors` waives no Review 2 for a merge (ADR-1153): a clean Review 1 alone leaves Review 2 missing,
    # whoever the author is, so the merge is not allowed
    found = facts.from_records(CLASSED, _columns("no_defect", True))
    assert (found.review1, found.review2) == ("clean", "missing")
    assert facts.assessment_of(found, NOW).merge_allowed is False


def test_with_records_the_assessor_reads_the_review_columns(owner: psycopg.Connection[Any]) -> None:
    pull = _seed(owner, built_ago=timedelta(seconds=1))
    built = facts.FactsAssessor().assess(owner, pull)
    recorded = facts.FactsAssessor(records=True).assess(owner, pull)
    assert built is not None
    assert recorded is not None
    assert (built.review1, built.review2, built.merge_allowed) == ("clean", "clean", True)
    # the seed's row has no review of the head: without a record nothing is reviewed and nothing is merged
    assert (recorded.review1, recorded.review2, recorded.merge_allowed) == ("missing", "missing", False)


RECORDED = (
    "UPDATE hub.core_pull SET review1_result = 'no_defect', review1_on_head = true, review2_result = 'no_defect',"
    " review2_on_head = true WHERE repo_id = %s"
)
"""The review columns of a clean Review 1 and Review 2 of the head, as review records set them (`record_reviews` adds
the records themselves)."""
UNCOMMENTED = {"review1": "missing", "review2": "missing"}
"""The kept facts of a head without a review comment: the build parsed no review."""


def record_reviews(
    owner: psycopg.Connection[Any], repo: UUID, *, head: str = HEAD, number: int = 7, results: tuple[str, ...] = ()
) -> None:
    """The review records of `head` with their rows of `hub.core_review` as `records.store.decide_review` writes them -
    one per run, `results` in the order of the runs (default: both clean) - and the kept facts of the head current
    again: a review row moves the pull request's `changed_at` (trigger `core_review_changed`), and the build that
    follows it would read the same facts. Only with such a record does a run of the review columns count while the
    switch `records_decide` is on (`review_columns.COLUMNS`)."""
    found = owner.execute("SELECT org_id FROM hub.core_repo WHERE id = %s", (repo,)).fetchone()
    assert found is not None
    for run, result in enumerate(results or ("no_defect", "no_defect"), start=1):
        record, blockers = uuid7(), 0 if result == "no_defect" else 1
        owner.execute(
            "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at,"
            " run, passes, models, blockers, todos, hints) VALUES (%s, %s, %s, %s, %s, 'review', %s, %s, %s, now(), %s,"
            " 1, %s, %s, 0, 0)",
            (record, found[0], uuid7(), repo, number, head, uuid7(), uuid7(), run, ["model-one"], blockers),
        )
        owner.execute(
            "INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects,"
            " model, model_read, author, at, read_at, blocks_merge) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
            " true, 'dev-one', now(), now(), %s)",
            (
                uuid7(),
                found[0],
                repo,
                number,
                record,
                run,
                head,
                result,
                blockers,
                "model-one" if run == 2 else None,
                blockers > 0 if run == 2 else None,
            ),
        )
    owner.execute(
        "UPDATE hub.core_pull_facts f SET source_read_at = GREATEST(f.source_read_at, p.changed_at)"
        " FROM hub.core_pull p WHERE p.repo_id = f.repo_id AND p.number = f.number"
        " AND f.repo_id = %s AND f.number = %s",
        (repo, number),
    )


def _facts_set(owner: psycopg.Connection[Any], pulls: list[UUID], values: dict[str, Any]) -> None:
    """Change kept facts of the seeded pull requests as a build would have kept them."""
    owner.execute(
        "UPDATE hub.core_pull_facts SET facts = facts || %s::jsonb WHERE repo_id = ANY(%s)", (json.dumps(values), pulls)
    )


def _record_only(owner: psycopg.Connection[Any]) -> tuple[store.Pull, store.Pull]:
    """Two seeded pull requests: one reviewed only by comments, one only by records (its review columns and the records
    of its head)."""
    comment_only = _seed(owner, built_ago=timedelta(seconds=1))
    record_only = _seed(owner, built_ago=timedelta(seconds=1))
    owner.execute(RECORDED, (record_only.repo_id,))
    record_reviews(owner, record_only.repo_id)
    _facts_set(owner, [record_only.repo_id], UNCOMMENTED)
    return comment_only, record_only


def test_the_switch_off_reads_the_statements_from_before_the_switch() -> None:
    """Review 2 of #2296, defect 4: with the switch off every assessor reads exactly its statement from before the
    switch, but for the columns both statements got since (`last`); only with it on the same statement with the review
    columns (`review_columns.COLUMNS`, `NAMED`)."""
    asked: list[str] = []

    def execute(statement: str, _values: object) -> Any:
        asked.append(statement)
        return SimpleNamespace(fetchone=lambda: None)

    connection = SimpleNamespace(execute=execute)
    for records in (False, True):
        assert facts.FactsAssessor(records=records).read(connection, UUID(int=1), 7, "develop") is None
    assert asked == [facts._FACTS, facts._FACTS_RECORDED]
    columns, rest = facts._FACTS.split(" FROM hub.core_pull p ", 1)
    assert "review" not in columns.replace(holds.FACTS, "")  # the setting of the merge names Review 2
    # the time of the proof and the repository's name last, read from the end of both (`facts._PROVEN`, `facts._REPO`)
    last = f", {coordinator.UNCHANGED}, f.proven_at, r.full_name"
    assert columns.endswith(last)
    columns = columns.removesuffix(last) + ", " + review_columns.COLUMNS
    scope = ", (r.unlisted_at IS NULL AND r.coordinated)"
    assert columns + scope + last + " FROM hub.core_pull p " + rest == facts._FACTS_RECORDED
    off, on = hubfacts._KEPT_MANY, hubfacts._KEPT_MANY_RECORDED
    assert "review" not in off.replace(holds.FACTS, "").split(" FROM ", 1)[0]
    assert (
        on.replace(" " + review_columns.NAMED + ",", "").replace(
            ", k.review1_result, k.review1_on_head, k.review2_result, k.review2_on_head, k.review1_class,"
            " k.review2_class, k.review1_at",
            "",
        )
        == off
    )


def test_with_records_a_run_the_columns_name_without_a_record_of_the_head_counts_for_nothing(
    owner: psycopg.Connection[Any],
) -> None:
    """Review 2 of #2296, defect 1: the review columns alone authorize nothing while the switch is on. A row whose
    columns the reader counted from comments before the switch reads as missing until a record of exactly the head
    carries the run with the same result; a record of another head does not. A record of the head with a merge blocker
    holds whatever the columns say (ADR-1153, amendment of 2026-12-27)."""
    pull = _seed(owner, built_ago=timedelta(seconds=1))
    owner.execute(RECORDED, (pull.repo_id,))

    def reviews() -> tuple[str, str]:
        found = facts.FactsAssessor(records=True).assess(owner, pull)
        assert found is not None
        return found.review1, found.review2

    assert reviews() == ("missing", "missing")
    record_reviews(owner, pull.repo_id, head="b" * 40)
    assert reviews() == ("missing", "missing")
    record_reviews(owner, pull.repo_id, results=("no_defect", "defects"))
    assert reviews() == ("clean", "defects")


def test_the_default_assessor_follows_the_switch_of_the_process(
    owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 pass 3 of #2296: every caller that builds `FactsAssessor()` - the live re-check, Ready (H3e),
    auto-merge's Ready and the flow's Ready pass - follows `records_decide` as the hub's start bound it
    (`review_columns.records`); off, the comments the build parsed decide, as before."""
    comment_only, record_only = _record_only(owner)

    def reviews(pull: store.Pull) -> tuple[str, str]:
        found = facts.FactsAssessor().assess(owner, pull)
        assert found is not None
        return found.review1, found.review2

    monkeypatch.setattr(review_columns, "_BOUND", [False])
    assert reviews(comment_only) == ("clean", "clean")
    assert reviews(record_only) == ("missing", "missing")
    monkeypatch.setattr(review_columns, "_BOUND", [True])
    assert reviews(comment_only) == ("missing", "missing")
    assert reviews(record_only) == ("clean", "clean")
    # an explicit switch of a caller that reads its own switches wins over the process's
    found = facts.FactsAssessor(records=False).assess(owner, comment_only)
    assert found is not None
    assert found.review1 == "clean"


def test_the_live_re_check_of_a_dispatch_follows_the_switch(
    owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 pass 3 of #2296, defect 1: the live job re-checks a planned `ci_dispatch` with the shipped assessor
    (`jobs.ASSESSOR`, `live._revalidated`). With `records_decide` on, the dispatch a Review 1 record planned for a head
    without a review comment is carried out, not `stale`, and a head with only a comment is stale; off, the comment
    decides, as before."""
    comment_only, record_only = _record_only(owner)
    # the light checks of the head have not run: the dispatch is wanted while Review 1 is clean
    named = {"config": {"lifecycle": {"light_workflows": [".github/workflows/pr-check.yml"]}}}
    changed = {"checks": "pending", "light_missing": True, "merge_policy": named}
    _facts_set(owner, [comment_only.repo_id, record_only.repo_id], changed)

    planned = datetime(2026, 11, 21, 12, tzinfo=UTC)

    def outcome(pull: store.Pull) -> str:
        row: tuple[Any, ...] = (ORG, pull.repo_id, 7, HEAD, "ci_dispatch", f"key-{pull.repo_id}", {}, planned)
        found = live._revalidated(owner, row, jobs.ASSESSOR[0], planned + timedelta(seconds=live.GATE_SECONDS))
        return found if isinstance(found, str) else found.kind

    monkeypatch.setattr(review_columns, "_BOUND", [False])
    assert (outcome(comment_only), outcome(record_only)) == ("ci_dispatch", "stale")
    monkeypatch.setattr(review_columns, "_BOUND", [True])
    assert (outcome(comment_only), outcome(record_only)) == ("stale", "ci_dispatch")


def test_with_records_the_passes_plan_the_light_checks_again_by_themselves(owner: psycopg.Connection[Any]) -> None:
    """The second net with `records_decide` on (the order of #2440: auto-merge and the label `ci` start no gate then).
    The passes of the shadow job (`jobs.decide` with the assessor `sweep` takes while the switch is on) plan the start
    of the light checks of a head with a clean Review 1 record and no light run by themselves - also when no record
    planned it (the record before the switch or before the head's facts) -, and after a start that brought no run
    within `plan.CI_WAIT_SECONDS` (lost, failed, never carried out) one recovery, then the question to a person
    (`ask`, `ci_lost`), then nothing more for the head and its cycle. A head reviewed only by a comment gets none."""
    comment_only, record_only = _record_only(owner)
    _facts_set(owner, [comment_only.repo_id, record_only.repo_id], {"checks": "pending", "light_missing": True})
    planned, begin = _planner(owner, (comment_only, record_only))
    wait = plan.CI_WAIT_SECONDS
    # the starts are marked and `live` (`plan.hub_starts`), and `prflow.dispatch` claims each when it runs it
    assert planned(record_only, 0, records=True) == [("ci_dispatch", None, "live", "true")]
    _claim_all(owner, record_only, begin)
    assert planned(record_only, wait - 1, records=True) == []  # the start is waited for
    assert planned(record_only, wait, records=True) == [("ci_recover", None, "live", "true")]
    _claim_all(owner, record_only, begin + timedelta(seconds=wait))
    assert planned(record_only, 2 * wait, records=True) == [("ask", "ci_lost", "shadow", None)]
    assert planned(record_only, 3 * wait, records=True) == []  # bounded: once per head and cycle
    assert planned(comment_only, 0, records=True) == []


def test_a_start_the_hub_never_ran_is_planned_again_after_the_live_window(
    owner: psycopg.Connection[Any],
) -> None:
    """Limit 3 of the order of #2441: a marked start `prflow.dispatch` holds (no provider, another organization, the
    scope unknown) is never claimed; two minutes after it was planned the missing start is an error (`ask`,
    `light_not_started`, `start.overdue`). Once `store.LIVE_WINDOW` ends it never left the hub, so the planner records
    the start again, each window once, as long as the head still wants it; red before 2026-12-27, when it counted as
    carried out (`ci_recover`, then `ci_lost`) and a repository without a recovery got no start at all."""
    _comment_only, record_only = _record_only(owner)
    _facts_set(owner, [record_only.repo_id], {"checks": "pending", "light_missing": True})
    planned, _start = _planner(owner, (record_only,))
    window = int(store.LIVE_WINDOW.total_seconds())
    assert planned(record_only, 0, records=True) == [("ci_dispatch", None, "live", "true")]
    assert planned(record_only, start.START_SECONDS - 1, records=True) == []
    assert planned(record_only, start.START_SECONDS, records=True) == [("ask", start.NOT_STARTED, "shadow", None)]
    assert planned(record_only, window - 1, records=True) == []  # held: the job may still run it
    again = [("ci_dispatch", None, "live", "true")]
    assert planned(record_only, window + 1, records=True) == again
    assert planned(record_only, 2 * window, records=True) == []  # the second one is held as well
    assert planned(record_only, 2 * window + 2, records=True) == again


def test_a_head_planned_in_the_shadow_before_the_switch_gets_its_start_after_it(
    owner: psycopg.Connection[Any],
) -> None:
    """Limit 2 of the order of #2441: a head whose start the passes recorded in the shadow before `records_decide` -
    a record nothing carried out - gets the marked start after the switch on the next pass, without a new push, since
    the start before the switch never stands for one after it (`store.read_done` with `records`); off again, the
    passes plan as before and ignore the marked start."""
    _comment_only, record_only = _record_only(owner)
    _facts_set(owner, [record_only.repo_id], {"checks": "pending", "light_missing": True})
    planned, _start = _planner(owner, (record_only,))
    assert planned(record_only, 0, records=False) == [("ci_dispatch", None, "shadow", None)]
    assert planned(record_only, 60, records=False) == []  # off: the shadow record stands for the start
    assert planned(record_only, 120, records=True) == [("ci_dispatch", None, "live", "true")]
    assert planned(record_only, 180, records=True) == []  # once
    # off again: the shadow start of before is the one that counts, and its recovery follows its time as before
    assert planned(record_only, plan.CI_WAIT_SECONDS, records=False) == [("ci_recover", None, "shadow", None)]


def _planner(owner: psycopg.Connection[Any], pulls: tuple[store.Pull, ...]) -> tuple[Any, Any]:
    """A pass of the shadow job over one pull request at `waited` seconds after the start, with the switch
    `records_decide` as given (`jobs.sweep`: the assessor with the review columns and `records`), which answers the
    starts, recoveries and questions it recorded then, as (kind, reason, mode, mark); and the start."""
    known = {pull.full_name.lower(): Chain.of(["develop", "main"]) for pull in pulls}
    begin = owner.execute("SELECT now()").fetchone()[0]  # type: ignore[index]

    def planned(pull: store.Pull, waited: int, *, records: bool) -> list[tuple[str, str | None, str, str | None]]:
        now = begin + timedelta(seconds=waited)
        assessor = facts.FactsAssessor(records=True)
        jobs.decide(owner, pull.repo_id, 7, now=now, known=known, budget=10, assessor=assessor, records=records)
        rows = owner.execute(
            "SELECT kind, detail->>'reason', mode, detail->>'records' FROM hub.core_pull_intent WHERE repo_id = %s"
            " AND kind IN ('ci_dispatch', 'ci_recover', 'ask') AND recorded_at = %s ORDER BY kind",
            (pull.repo_id, now),
        )
        return [(str(row[0]), row[1], str(row[2]), row[3]) for row in rows]

    return planned, begin


def _claim_all(owner: psycopg.Connection[Any], pull: store.Pull, at: Any) -> None:
    """The claim `prflow.dispatch` records at `at` for every `live` intent of the pull request it has not run
    (`live._claim`)."""
    rows = owner.execute(
        "SELECT org_id, key FROM hub.core_pull_intent i WHERE repo_id = %s AND mode = 'live' AND NOT EXISTS"
        " (SELECT 1 FROM hub.core_pull_intent_run r WHERE r.org_id = i.org_id AND r.key = i.key)",
        (pull.repo_id,),
    ).fetchall()
    for org, key in rows:
        owner.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at)"
            " VALUES (%s, %s, %s, 'claimed', %s)",
            (uuid7(), org, key, at),
        )


def test_ready_follows_the_switch(owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 pass 3 of #2296, defect 2: Ready of a session (H3e, `readying._reason`) and auto-merge's Ready
    (`readying.ordered`) assess the head with `FactsAssessor()`. With `records_decide` on, a draft whose reviews are
    only records passes and a draft whose reviews are only comments is refused (`review1_missing`); off, the comments
    decide, as before."""
    monkeypatch.setattr(readying, "writes_for", lambda _org: True)
    draft = {"draft": True, hubfacts.REVIEW2_MODEL_READ: True, hubfacts.READY_HOLD: {"state": "none"}}
    comment_only, record_only = _record_only(owner)
    pulls = [comment_only.repo_id, record_only.repo_id]
    owner.execute("UPDATE hub.core_pull SET draft = true WHERE repo_id = ANY(%s)", (pulls,))
    _facts_set(owner, pulls, draft)

    def reasons(repo: UUID) -> tuple[str | None, str]:
        pull = store.read_pull(owner, repo, 7)
        assert pull is not None
        kept = readying._reason(owner, pull, HEAD, None)
        found = readying.ordered(owner, repo, 7, HEAD, head_key=f"head-{repo}", now=NOW)
        return kept, found

    monkeypatch.setattr(review_columns, "_BOUND", [False])
    assert reasons(comment_only.repo_id) == (None, readying.RECORDED)
    assert reasons(record_only.repo_id) == ("review1_missing", readying.NOT_NOW)
    monkeypatch.setattr(review_columns, "_BOUND", [True])
    assert reasons(comment_only.repo_id) == ("review1_missing", readying.NOT_NOW)
    assert reasons(record_only.repo_id) == (None, readying.RECORDED)


def test_with_records_a_repository_outside_the_switch_s_scope_keeps_its_comments(
    owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The switch acts only on a listed coordinated repository: one the hub reads only for the overview keeps the
    reviews of its comments, also with the switch on and also for a caller that names it."""
    monkeypatch.setattr(review_columns, "_BOUND", [True])
    pull = _seed(owner, built_ago=timedelta(seconds=1))
    owner.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", (pull.repo_id,))
    for assessor in (facts.FactsAssessor(), facts.FactsAssessor(records=True)):
        found = assessor.assess(owner, pull)
        assert found is not None
        assert (found.review1, found.review2) == ("clean", "clean")


def test_a_pull_request_the_reader_no_longer_keeps_is_no_assessment(owner: psycopg.Connection[Any]) -> None:
    pull = _seed(owner, built_ago=timedelta(seconds=1))
    gone = replace(pull, repo_id=UUID(int=1))
    assert facts.FactsAssessor().assess(owner, gone) is None


PERSON, SESSION = 5, 4242
"""The GitHub accounts of a person and of a session, both users of GitHub."""
READY_AT = datetime(2026, 12, 18, 10, tzinfo=UTC)


def _draft(account: int, minute: int) -> dict[str, Any]:
    """The timeline's event of `account` setting the pull request to draft, `minute` minutes after `READY_AT`."""
    actor = {"type": "User", "login": f"user-{account}", "id": account}
    at = format_time(READY_AT + timedelta(minutes=minute))
    return {"event": "convert_to_draft", "actor": actor, "created_at": at, "id": 1}


def _out(by: str, minute: int = 0) -> dict[str, Any]:
    """The timeline's event of a Ready of the hub's App, a person or another bot."""
    event = _draft(PERSON, minute) | {"event": "ready_for_review"}
    if by != "person":
        event["actor"] = {"type": "Bot", "login": "dfx-agent[bot]" if by == "hub" else "other[bot]", "id": 9}
    return event


@pytest.mark.parametrize(
    ("events", "expected"),
    [
        ([_out("other"), _draft(PERSON, -5)], True),
        ([_out("person"), _draft(PERSON, -5)], False),  # a person's Ready ends every older hold
        ([_out("hub"), _draft(PERSON, -5)], None),  # the hub's records say it, not the facts
        # the pull request is out of draft, but the newest event is a draft: the Ready after it is missing
        ([_draft(PERSON, 60), _out("hub")], None),
        ([_draft(PERSON, 60), _out("other")], None),
        ([_draft(PERSON, 60), _out("person")], None),
        ([_draft(PERSON, 60)], None),
        (None, None),
    ],
)
def test_only_a_bot_s_ready_newer_than_the_hold_is_undone_by_the_facts_alone(events: Any, expected: Any) -> None:
    """Review 1 of 6b57e260: GitHub's timeline may lag the webhook. The hub's Ready at 09:00, a person's draft at 10:00
    and Ready at 10:30: while the timeline misses the last one, the newest it names is the draft, and the hub never
    takes a person's Ready back for it - whoever the newest Ready it knows is from."""
    kept = {hubfacts.READY_HOLD: draft_hold.ready_hold(events)}
    found = replace(CLASSED, draft=False, draft_hold="held")
    held = facts.assessment_of(found, NOW, kept)
    assert (held.holds, held.send_back) == (("draft_hold:held",), expected)
    assert facts.assessment_of(replace(found, draft_hold="none"), NOW, kept).send_back is False
    older = {name: value for name, value in kept[hubfacts.READY_HOLD].items() if name != "newest"}
    before = facts.assessment_of(found, NOW, {hubfacts.READY_HOLD: older}).send_back
    assert before is (False if expected is False else None)  # facts built before the key
    assert facts.assessment_of(found, NOW, {}).send_back is None


def _hub_ready(owner: psycopg.Connection[Any], pull: store.Pull, seconds: int, outcome: str, **detail: Any) -> None:
    """A Ready of the hub (`readying.record`) of another head of the pull request, run `seconds` after `READY_AT`."""
    key, at = UUID(str(uuid7())).hex * 2, READY_AT + timedelta(seconds=seconds)
    owner.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " VALUES (%s, %s, %s, 7, %s, 'ready', %s, 'hub', %s, %s)",
        (uuid7(), ORG, pull.repo_id, "b" * 40, key, json.dumps(detail), at - timedelta(minutes=1)),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
        (uuid7(), ORG, key, outcome, at),
    )


@pytest.mark.parametrize(
    ("events", "readies", "expected"),
    [
        # auto-merge's Ready names no account: it passes over no hold it reads, so it had not seen this one
        ([_out("hub"), _draft(PERSON, -5)], [(-1, "claimed", {})], True),
        ([_out("hub"), _draft(PERSON, -5)], [(-1, "claimed", {"actor": SESSION})], True),
        # the session's own draft, which the Ready rule let pass (ADR-1905 section 1)
        ([_out("hub"), _draft(SESSION, -5)], [(-1, "claimed", {"actor": SESSION})], False),
        ([_out("hub"), _draft(SESSION, -5), _draft(PERSON, -9)], [(-1, "claimed", {"actor": SESSION})], True),
        ([_out("hub"), _draft(SESSION, -5)], [(-1, "claimed", {})], True),
        # the newest claim at or before GitHub's time decides, five seconds of two clocks allowed
        ([_out("hub"), _draft(SESSION, -5)], [(-90, "claimed", {}), (3, "claimed", {"actor": SESSION})], False),
        ([_out("hub"), _draft(SESSION, -5)], [(-90, "claimed", {}), (6, "claimed", {"actor": SESSION})], True),
        # the hub's records name no Ready that ran
        ([_out("hub"), _draft(PERSON, -5)], [], None),
        ([_out("hub"), _draft(PERSON, -5)], [(-1, "stale", {})], None),
        ([_out("hub"), _draft(PERSON, -5)], [(-3 * 3600, "claimed", {})], None),
        # the timeline misses the Ready after the draft, whatever the hub recorded
        ([_draft(PERSON, 60), _out("hub")], [(-1, "claimed", {})], None),
    ],
)
def test_the_hub_s_own_ready_is_undone_only_for_a_hold_its_request_had_not_judged(
    owner: psycopg.Connection[Any], events: Any, readies: Any, *, expected: bool | None
) -> None:
    """The one hold the hub plans over its own Ready, decided from its own records (`facts._judged`), and what the
    planner makes of it: a `draft_hold` for exactly that case."""
    pull = _seed(owner, built_ago=timedelta(seconds=1))
    _facts_set(owner, [pull.repo_id], {"draft_hold": "held", hubfacts.READY_HOLD: draft_hold.ready_hold(events)})
    for seconds, outcome, detail in readies:
        _hub_ready(owner, pull, seconds, outcome, **detail)
    found = facts.FactsAssessor().assess(owner, pull)
    assert found is not None
    assert (found.holds, found.send_back) == (("draft_hold:held",), expected)
    now = owner.execute("SELECT now()").fetchone()[0]  # type: ignore[index]
    known = {pull.full_name.lower(): Chain.of(["develop", "main"])}
    jobs.decide(
        owner, pull.repo_id, 7, now=now, known=known, budget=10, assessor=facts.FactsAssessor(), mode=store.LIVE
    )
    rows = owner.execute(
        "SELECT count(*) FROM hub.core_pull_intent WHERE repo_id = %s AND kind = 'draft_hold'", (pull.repo_id,)
    ).fetchone()
    assert rows == (1 if expected is True else 0,)


def _changes(owner: psycopg.Connection[Any], pull: store.Pull, *changes: tuple[int, str]) -> None:
    """The draft changes the reader recorded of the pull request, each `seconds` after `READY_AT` to the value."""
    for seconds, value in changes:
        owner.execute(
            "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
            " VALUES (%s, %s, %s, 7, %s, 'draft', %s, %s, 'read')",
            (
                uuid7(),
                ORG,
                pull.repo_id,
                READY_AT + timedelta(seconds=seconds),
                "false" if value == "true" else "true",
                value,
            ),
        )


def _held_again(owner: psycopg.Connection[Any], by: str) -> store.Pull:
    """A pull request out of draft whose timeline names a person's draft and, after it, a Ready of a bot or of the hub
    at `READY_AT` as its newest event."""
    pull = _seed(owner, built_ago=timedelta(seconds=1))
    events = draft_hold.ready_hold([_out(by), _draft(PERSON, -5)])
    _facts_set(owner, [pull.repo_id], {"draft_hold": "held", hubfacts.READY_HOLD: events})
    if by == "hub":
        _hub_ready(owner, pull, -1, "claimed")
    return pull


@pytest.mark.parametrize("by", ["other", "hub"])
def test_a_person_s_ready_the_timeline_misses_together_with_the_draft_before_it_is_never_undone(
    owner: psycopg.Connection[Any], by: str
) -> None:
    """The to-do of #2801: GitHub's timeline names neither the draft set after the older Ready of a bot or the hub nor
    the person's Ready after that. The reader recorded both, so who took the pull request out of draft is unknown: no
    `draft_hold` is planned."""
    pull = _held_again(owner, by)
    now = owner.execute("SELECT now()").fetchone()[0]  # type: ignore[index]
    known = {pull.full_name.lower(): Chain.of(["develop", "main"])}

    def holds() -> int:
        jobs.decide(
            owner, pull.repo_id, 7, now=now, known=known, budget=10, assessor=facts.FactsAssessor(), mode=store.LIVE
        )
        rows = owner.execute(
            "SELECT count(*) FROM hub.core_pull_intent WHERE repo_id = %s AND kind = 'draft_hold'", (pull.repo_id,)
        ).fetchone()
        assert rows is not None
        return int(rows[0])

    before = facts.FactsAssessor().assess(owner, pull)
    assert before is not None
    assert before.send_back is True  # without the reader's changes the older Ready is the newest
    _changes(owner, pull, (2, "false"), (600, "true"), (900, "false"))
    assessed = facts.FactsAssessor().assess(owner, pull)
    assert assessed is not None
    assert (assessed.holds, assessed.send_back) == (("draft_hold:held",), None)
    assert holds() == 0


@pytest.mark.parametrize("by", ["other", "hub"])
@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ([], True),  # the reader recorded none yet: the timeline is all there is
        ([(2, "false")], True),  # that Ready itself
        ([(-3, "false")], True),  # by two clocks
        ([(600, "false")], True),  # read by the reconciliation
        ([(-300, "true"), (2, "false")], True),  # the draft the hold is about
        ([(-3, "true"), (2, "false")], True),  # the same draft, set right before that Ready
        ([(0, "true"), (2, "false")], True),
        ([(-600, "false"), (-300, "true"), (2, "false")], True),  # older changes say nothing
        ([(601, "false")], None),  # too late for that Ready: another one
        ([(60, "true")], None),  # a draft since: the Ready after it is missing here as well
        ([(2, "false"), (60, "true"), (90, "false")], None),
        ([(2, "false"), (90, "false")], None),  # two Readies: a draft between them was not recorded
    ],
)
def test_a_draft_or_ready_change_newer_than_the_newest_event_makes_the_answer_unknown(
    owner: psycopg.Connection[Any], by: str, changes: list[tuple[int, str]], *, expected: bool | None
) -> None:
    pull = _held_again(owner, by)
    _changes(owner, pull, *changes)
    found = facts.FactsAssessor().assess(owner, pull)
    assert found is not None
    assert found.send_back is expected


def test_the_assessment_carries_the_holds_of_the_ready_rule() -> None:
    """WP-29b (Review 1 of #1939, ADR-1905): the assessment carries the Ready rule's hold from the kept facts as built
    (read for a request by `draft_hold.hold_for`); kept facts that do not name it (built before it) read as unknown,
    which the rule refuses."""
    from agent_hub.automerge import hubfacts  # noqa: PLC0415

    assert facts.assessment_of(CLASSED, NOW).ready_hold is None
    fact = {"state": "held", "holder": 4242, "else": "none"}
    assert facts.assessment_of(CLASSED, NOW, {hubfacts.READY_HOLD: fact}).ready_hold == fact
    assert facts.assessment_of(CLASSED, NOW, {hubfacts.READY_HOLD: "held"}).ready_hold is None
    assert facts.assessment_of(CLASSED, NOW).review2_model_read is None
    assert facts.assessment_of(CLASSED, NOW, {hubfacts.REVIEW2_MODEL_READ: True}).review2_model_read is True
    assert facts.assessment_of(CLASSED, NOW, {hubfacts.REVIEW2_MODEL_READ: False}).review2_model_read is False
    # a missing summary block of the text (ADR-702, amendment of 2026-12-26); facts built before it hold nothing
    assert facts.assessment_of(CLASSED, NOW).summary_both is True
    assert facts.assessment_of(replace(CLASSED, summary_both=False), NOW).summary_both is False


def _red_check(
    owner: psycopg.Connection[Any], pull: store.Pull, name: str, ident: int, kind: str = "check_run"
) -> None:
    status, conclusion = ("completed", "cancelled") if kind == "check_run" else ("failure", "failure")
    owner.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, now())",
        (uuid7(), ORG, pull.repo_id, HEAD, kind, name, status, conclusion, ident),
    )


def test_a_head_is_timed_out_only_when_the_time_limit_ended_every_red_check(owner: psycopg.Connection[Any]) -> None:
    """`facts.time_limited` on the kept fact `check_details`: every red run is one a time limit stopped; a helper job,
    the hub's own status and a green check do not count, another red check or status does."""
    pull = _seed(owner, built_ago=timedelta(minutes=1))
    kept: dict[str, Any] = {
        "check_details": {"not_started": [], "helpers": ["cancel older runs"], "time_limit": [41, 42]}
    }

    def limited(found: dict[str, Any] = kept) -> tuple[int, ...]:
        return facts.time_limited(owner, pull.repo_id, HEAD, "develop", found)

    assert limited() == ()  # nothing is red
    _deliver(owner, pull, "check_run", "lint")
    _red_check(owner, pull, "unit 1", 42)
    _red_check(owner, pull, "unit 2", 41)
    _red_check(owner, pull, "cancel older runs", 43)
    _red_check(owner, pull, "agent/hub", 44, kind="status")
    _red_check(owner, pull, "agent/light-checks", 46, kind="status")
    _red_check(owner, pull, checks.HEAVY_ROWS, 47, kind="status")
    assert limited() == (41, 42)
    assert limited({}) == ()  # a build that names none
    assert limited({"check_details": {"time_limit": [41]}}) == ()  # another red run beside it
    # a runner or GitHub ended one of them, the time limit the other one (`check_details.runner`)
    helpers = {"helpers": ["cancel older runs"]}
    assert limited({"check_details": {**helpers, "time_limit": [41], "runner": [42]}}) == (41, 42)
    assert limited({"check_details": {**helpers, "runner": [41, 42]}}) == (41, 42)
    assert limited({"check_details": {**helpers, "runner": [42]}}) == ()
    _red_check(owner, pull, "types", 45)
    assert limited() == ()
    assert limited({"check_details": {"runner": [41, 42]}}) == ()


def _led(owner: psycopg.Connection[Any], repo_id: UUID, number: int) -> None:
    """The pull request's responsible task is one of a workgroup that leads its pull requests (`hub.wg_hub_leads`,
    `store.Pull.leads`)."""
    task, wg = uuid7(), uuid7()
    owner.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " SELECT %s, org_id, %s, %s, 'working', now(), now(), now() FROM hub.core_repo WHERE id = %s",
        (task, wg, uuid7(), repo_id),
    )
    owner.execute(
        "UPDATE hub.core_pull SET responsible_task = %s WHERE repo_id = %s AND number = %s", (task, repo_id, number)
    )
    owner.execute(
        "INSERT INTO hub.wg_hub_leads (wg_id, org_id, enabled, set_by, set_at)"
        " SELECT %s, org_id, true, %s, now() FROM hub.core_repo WHERE id = %s",
        (wg, uuid7(), repo_id),
    )


@pytest.mark.parametrize("ended", ["time_limit", "runner"])
def test_the_passes_start_a_light_run_a_limit_or_a_runner_ended_once_more_and_then_order_the_fix(
    owner: psycopg.Connection[Any], ended: str
) -> None:
    """End to end on `jobs.decide` while the hub leads: one marked `ci_recover` with the reason `time_limit`, live;
    nothing while it is waited for, no `ci_lost`, and the fix job once it had its time. Red before for `runner`: the
    fix job at once, for a check the change did not break."""
    _comment_only, record_only = _record_only(owner)
    details = {"not_started": [], "helpers": [], "time_limit": [], ended: [41]}
    _facts_set(owner, [record_only.repo_id], {"checks": "failure", "red_checks": True, "check_details": details})
    _red_check(owner, record_only, "unit", 41)
    # the check's row is a change of the pull request: the facts are those of a build after it
    owner.execute(
        "UPDATE hub.core_pull_facts SET built_at = now(), source_read_at = now() WHERE repo_id = %s",
        (record_only.repo_id,),
    )
    known = {record_only.full_name.lower(): Chain.of(["develop", "main"])}
    start = owner.execute("SELECT now()").fetchone()[0]  # type: ignore[index]
    _led(owner, record_only.repo_id, 7)

    def planned(waited: int) -> list[tuple[str, str | None, str]]:
        now = start + timedelta(seconds=waited)
        assessor = facts.FactsAssessor(records=True)
        jobs.decide(owner, record_only.repo_id, 7, now=now, known=known, budget=10, assessor=assessor, records=True)
        rows = owner.execute(
            "SELECT kind, detail->>'reason', mode FROM hub.core_pull_intent WHERE repo_id = %s"
            " AND kind <> 'status' AND recorded_at = %s ORDER BY kind",
            (record_only.repo_id, now),
        )
        return [(str(row[0]), row[1], str(row[2])) for row in rows]

    assert planned(0) == [("ci_recover", "time_limit", "live")]
    _claim_all(owner, record_only, start)
    assert planned(plan.RERUN_WAIT_SECONDS - 1) == []
    assert [kind for kind, _reason, _mode in planned(plan.RERUN_WAIT_SECONDS)] == ["fix_checks"]


class _Annotated:
    """GitHub's answer to the read of one check run's annotations."""

    def __init__(self, *messages: str) -> None:
        self.notes = [{"message": message} for message in messages]

    async def get(self, _path: str, _params: Any = None) -> Any:
        return self.notes


LIMIT = "The job has exceeded the maximum execution time of 20 minutes."
BY_A_PERSON = "The run was canceled by @dev-one."


@pytest.mark.parametrize(
    ("messages", "kind"),
    [((LIMIT,), "ci_recover"), ((LIMIT, BY_A_PERSON), "fix_checks"), ((BY_A_PERSON, LIMIT), "fix_checks")],
)
def test_a_run_a_person_cancelled_is_not_started_again_for_its_time_limit(
    owner: psycopg.Connection[Any], messages: tuple[str, ...], kind: str
) -> None:
    """From the annotations through the kept fact to the plan of `jobs.decide`. Red before with both annotations: a
    `ci_recover`, which started again what a person had cancelled."""
    run = {"id": 41, "name": "unit", "status": "completed", "conclusion": "cancelled"}
    ended = asyncio.run(red_checks.ended_outside(_Annotated(*messages), "o/r", [run], frozenset()))
    _comment_only, record_only = _record_only(owner)
    details = {"not_started": [], "helpers": [], **ended}
    _facts_set(owner, [record_only.repo_id], {"checks": "failure", "red_checks": True, "check_details": details})
    _red_check(owner, record_only, "unit", 41)
    # the check's row is a change of the pull request: the facts are those of a build after it
    owner.execute(
        "UPDATE hub.core_pull_facts SET built_at = now(), source_read_at = now() WHERE repo_id = %s",
        (record_only.repo_id,),
    )
    _led(owner, record_only.repo_id, 7)
    now = owner.execute("SELECT now()").fetchone()[0]  # type: ignore[index]
    known = {record_only.full_name.lower(): Chain.of(["develop", "main"])}
    assessor = facts.FactsAssessor(records=True)
    jobs.decide(owner, record_only.repo_id, 7, now=now, known=known, budget=10, assessor=assessor, records=True)
    rows = owner.execute(
        "SELECT kind FROM hub.core_pull_intent WHERE repo_id = %s AND kind <> 'status'", (record_only.repo_id,)
    )
    assert [str(row[0]) for row in rows] == [kind]


def test_a_review_2_that_follows_the_merge_holds_neither_ready_nor_the_merge() -> None:
    """ADR-1153, amendment of 2026-12-24: without the flag the same head misses its Review 2."""
    unreviewed = replace(CLASSED, review2="missing")
    after = facts.assessment_of(unreviewed, NOW, review2_after=True)
    assert (after.review2, after.review2_after, after.merge_allowed) == ("missing", True, True)
    assert facts.assessment_of(replace(unreviewed, draft=True), NOW, review2_after=True).ready_allowed
    assert not facts.assessment_of(unreviewed, NOW).merge_allowed
    # a merge blocker of a Review 2 that is there holds both (amendment of 2026-12-27)
    blocked = facts.assessment_of(replace(unreviewed, review2="defects"), NOW, review2_after=True)
    assert (blocked.merge_allowed, blocked.explanation) == (False, "review2")
    draft = replace(unreviewed, review2="defects", draft=True)
    assert not facts.assessment_of(draft, NOW, review2_after=True).ready_allowed
