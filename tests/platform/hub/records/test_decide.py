"""U-HUB-records decide on PostgreSQL (docs/platform/pull-request-records.md, "What follows a record instead of a
comment" and "Order of the work", step "The record decides"; switch `records_decide`): a review record stored through
`agent_hub.records.store` decides - in the transaction that stores it, `store.decide_review` writes its row of
`hub.core_review`, the review columns and the derived ones of `hub.core_pull` with their change rows
(`agent_hub.pulls.records`) and records the dispatch of the light checks of a clean Review 1 as the flow's intent
(`agent_hub.prflow.jobs.plan_record` and `record_planned`); the job `evaluation.decide` decides again in its next
cycle, which assesses every open pull request anyway, by the review columns while the switch is on; the reader sets
nothing from a parsed review comment then (`agent_hub.pulls.store.write_pull`). Only in a listed coordinated
repository; switch off, everything is as before: the record decides nothing and the comment decides. Every statement
reads by a key or one index range (ADR-1191)."""

from __future__ import annotations

import json
from dataclasses import asdict, replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub import features
from agent_hub.automerge import review_columns
from agent_hub.crypto.encoding import format_time
from agent_hub.evaluation import decide as evaluation
from agent_hub.prflow import jobs as flow
from agent_hub.prflow import live, plan
from agent_hub.prflow import store as intents
from agent_hub.prflow.routes import Chain
from agent_hub.pulls import graphql, reader
from agent_hub.pulls import records as kept
from agent_hub.pulls import store as pulls
from agent_hub.records import store
from agent_hub.records.store import Finding, NewRecord
from tests.platform.fixtures.a38_review_comments import generate as comments
from tests.platform.hub.conftest import uuid7
from tests.platform.hub.mergepolicy.corpus import REPOS, feature_facts
from tests.platform.hub.records.test_store import (
    HEAD,
    NOW,
    NUMBER,
    OTHER,
    Explaining,
    Scene,
    ci_facts,
    make_scene,
    review,
)

ON = features.Switches("local", frozenset({features.RECORDS_DECIDE}))
OFF = features.Switches("local", frozenset())
FLOW = features.Switches("local", frozenset({features.RECORDS_DECIDE, features.HUB_PR_ORCHESTRATION}))
NAME = "dfxswiss/agent"
APP = REPOS[1]


@pytest.fixture
def scene(writer: psycopg.Connection[Any]) -> Scene:
    return make_scene(writer)


@pytest.fixture(autouse=True)
def _policy(monkeypatch: pytest.MonkeyPatch) -> None:
    """The scene's repository is counted without a Review 2 model of the approval policy, unless a test sets one."""
    monkeypatch.setattr(pulls, "review2_model", lambda repo, base: None)


def decide(
    writer: psycopg.Connection[Any], new: NewRecord, switches: Any = ON, *, now: Any = NOW
) -> tuple[store.Stored, store.Decided]:
    """Store `new` and let it decide, in one transaction, as the registration of a review record does."""
    with writer.transaction():
        stored = store.insert_record(writer, new)
        return stored, store.decide_review(writer, stored, switches=switches, now=now)


def reviews(writer: psycopg.Connection[Any], scene: Scene) -> list[tuple[Any, ...]]:
    rows = writer.execute(
        "SELECT run, head_sha, result, defects, model, blocks_merge, author, comment_id, record_id FROM hub.core_review"
        " WHERE repo_id = %s ORDER BY at, run",
        (scene.repo,),
    ).fetchall()
    return [tuple(row) for row in rows]


def columns(writer: psycopg.Connection[Any], scene: Scene, number: int = NUMBER) -> tuple[Any, ...]:
    row = writer.execute(
        "SELECT review1_count, review1_result, review1_head_sha, review1_on_head, review2_count, review2_result,"
        " review2_head_sha, review2_model, class FROM hub.core_pull WHERE repo_id = %s AND number = %s",
        (scene.repo, number),
    ).fetchone()
    assert row is not None
    return tuple(row)


def changes(writer: psycopg.Connection[Any], scene: Scene) -> list[tuple[str, str]]:
    rows = writer.execute(
        "SELECT kind, cause FROM hub.core_pull_change WHERE repo_id = %s ORDER BY at, kind", (scene.repo,)
    ).fetchall()
    return [(str(row[0]), str(row[1])) for row in rows]


def one_model(new: NewRecord, model: str = "model-one") -> NewRecord:
    return replace(new, models=(model,))


# ------------------------------------------------------------------------------------------------- the switch off


def test_off_a_record_decides_nothing(writer: psycopg.Connection[Any], scene: Scene) -> None:
    before = columns(writer, scene)
    _stored, decided = decide(writer, review(scene), OFF)
    assert decided == store.Decided(False)
    assert (reviews(writer, scene), columns(writer, scene), changes(writer, scene)) == ([], before, [])


@pytest.mark.parametrize("change", ["coordinated = false", "unlisted_at = now()"])
def test_a_repository_the_hub_does_not_coordinate_keeps_its_comments(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], scene: Scene, change: str
) -> None:
    """The switch acts per repository: only where the hub decides Ready, CI and merge (`hub.core_repo.coordinated`,
    listed), the scope of the flow and of the stored decision. A repository the hub reads only for the overview, or
    one no longer listed, decides by its comments as before."""
    before = columns(writer, scene)
    owner.execute(f"UPDATE hub.core_repo SET {change} WHERE id = %s", (scene.repo,))
    _stored, decided = decide(writer, review(scene), FLOW)
    assert decided == store.Decided(False)
    assert (reviews(writer, scene), columns(writer, scene)) == ([], before)


def test_a_record_of_another_kind_decides_nothing(writer: psycopg.Connection[Any], scene: Scene) -> None:
    new = NewRecord(
        org=scene.org,
        wg=scene.wg,
        repo=scene.repo,
        number=NUMBER,
        kind="local_ci",
        head=HEAD,
        session=scene.session,
        task=scene.task,
        at=NOW,
        ci=ci_facts(NOW),
    )
    _stored, decided = decide(writer, new)
    assert decided == store.Decided(False)
    assert reviews(writer, scene) == []


# -------------------------------------------------------------------------------------------- the review facts


def test_a_clean_review_1_record_sets_the_review_facts_once(writer: psycopg.Connection[Any], scene: Scene) -> None:
    stored, decided = decide(writer, review(scene))
    # the review row was written: the registration puts the pull request into the reader's queue (`read`)
    assert decided == store.Decided(True, read=True)
    # the row of the record: no comment, the author of the pull request (the coordinator reads the author's reviews)
    assert reviews(writer, scene) == [(1, HEAD, "no_defect", 0, None, None, "dev-one", None, stored.record.id)]
    assert columns(writer, scene)[:7] == (1, "no_defect", HEAD, True, 0, None, None)
    assert ("review", "read") in changes(writer, scene)
    assert {cause for _kind, cause in changes(writer, scene)} == {"read"}
    # the same record again: its row exists, nothing changes; the columns are as the kept rows count them
    with writer.transaction():
        again = store.decide_review(writer, stored, switches=ON, now=NOW + timedelta(seconds=1))
    assert again == store.Decided(False)
    assert len(reviews(writer, scene)) == 1
    assert not kept.write_reviews(writer, scene.repo, NUMBER, NOW)


def test_a_review_1_with_a_merge_blocker_has_defects_and_starts_no_check(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], scene: Scene, chained: None
) -> None:
    """With the facts and the chain under which a clean Review 1 records its dispatch
    (`test_a_clean_review_1_record_records_the_dispatch_of_the_light_checks`), only the merge blocker keeps it out."""
    facts_of(owner, scene)
    stored, _decided = decide(writer, review(scene, Finding("merge_blocker", "security"), Finding("task_todo")), FLOW)
    assert recorded(writer, scene) == []
    assert reviews(writer, scene) == [(1, HEAD, "defects", 1, None, None, "dev-one", None, stored.record.id)]
    assert columns(writer, scene)[:4] == (1, "defects", HEAD, True)


def test_review_2_records_its_model_only_when_its_lanes_name_one_and_its_block(writer: psycopg.Connection[Any]) -> None:
    blocked = make_scene(writer)
    decide(writer, review(blocked))
    stored, _decided = decide(writer, one_model(review(blocked, Finding("merge_blocker", "data"), run=2)))
    assert reviews(writer, blocked)[1] == (2, HEAD, "defects", 1, "model-one", True, "dev-one", None, stored.record.id)
    assert columns(writer, blocked)[4:7] == (1, "defects", HEAD)
    clean = make_scene(writer)
    stored, _decided = decide(writer, review(clean, Finding("task_todo"), run=2))  # two lanes of two models
    assert reviews(writer, clean) == [(2, HEAD, "no_defect", 0, None, False, "dev-one", None, stored.record.id)]


def test_a_review_2_of_another_model_than_the_policy_s_counts_for_nothing(
    writer: psycopg.Connection[Any], scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As the reader counts a Review 2 comment (`pulls.store.runs`): only the policy's model; the review state stays,
    so no change row of the kind `review` is written, while the columns take the policy's model."""
    monkeypatch.setattr(pulls, "review2_model", lambda repo, base: "model-policy")
    before = columns(writer, scene)
    _stored, decided = decide(writer, one_model(review(scene, run=2)))
    assert decided == store.Decided(True, read=True)
    after = columns(writer, scene)
    assert (after[5:8], after[:4]) == ((None, None, "model-policy"), before[:4])
    assert "review" not in [kind for kind, _cause in changes(writer, scene)]


def test_a_changed_class_is_one_change_row(writer: psycopg.Connection[Any], scene: Scene) -> None:
    writer.execute("UPDATE hub.core_pull SET class = 'draft' WHERE repo_id = %s", (scene.repo,))
    decide(writer, review(scene))
    assert ("class", "read") in changes(writer, scene)
    assert columns(writer, scene)[8] != "draft"


def test_a_listed_author_is_waived_no_review_2_as_the_hand_off_derives_it(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """A record derives as the hand-off does (`handoff.derived`): an author `one_review_authors` lists is waived no
    Review 2 (ADR-1153), so Review 1 alone is not ready to merge, with the list or without it."""
    waived = make_scene(writer)
    writer.execute("UPDATE hub.core_repo SET one_review_authors = ARRAY['DEV-ONE'] WHERE id = %s", (waived.repo,))
    for each in (scene, waived):
        decide(writer, review(each))
    merge_ready = "SELECT merge_ready FROM hub.core_pull WHERE repo_id = %s"
    plain = writer.execute(merge_ready, (scene.repo,)).fetchone()
    listed = writer.execute(merge_ready, (waived.repo,)).fetchone()
    assert (plain, listed) == ((False,), (False,))
    assert columns(writer, waived)[:4] == columns(writer, scene)[:4]


def test_a_pull_request_or_repository_the_hub_does_not_keep_changes_nothing(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    assert not kept.write_reviews(writer, scene.repo, NUMBER + 1, NOW)
    assert not kept.write_reviews(writer, UUID(int=1), NUMBER, NOW)


# ------------------------------------------------------------------------------------------ the stored decision


def test_the_record_assesses_nothing_and_the_jobs_next_cycle_decides_again(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """The record's transaction neither assesses nor queues the stored decision: the job `evaluation.decide` assesses
    every open pull request of a coordinated repository in every cycle, so its next step for the pull request
    (`decide_switched`) decides again, from the review columns (`ON`). The record's review row moves the pull request's
    `changed_at`, as a parsed comment does; that only makes the kept facts of the head stale until they are rebuilt."""

    def stored_decision() -> tuple[Any, ...]:
        row = writer.execute(
            "SELECT d.assessed_at, d.source_changed_at, p.changed_at FROM hub.core_pull_decision d JOIN hub.core_pull p"
            " ON p.repo_id = d.repo_id AND p.number = d.number WHERE d.repo_id = %s AND d.number = %s",
            (scene.repo, NUMBER),
        ).fetchone()
        assert row is not None
        return tuple(row)

    with writer.transaction():
        evaluation.decide_switched(writer, scene.repo, NUMBER, NOW, OFF)  # the job's pass before the record
    assessed, source, changed = stored_decision()
    assert source == changed
    later = NOW + timedelta(minutes=1)
    decide(writer, review(scene), ON, now=later)
    after = stored_decision()
    assert (after[0], after[1]) == (assessed, source)  # nothing assessed in the record's transaction
    assert after[2] == later > source  # the review row moved the pull request's time of change
    with writer.transaction():
        evaluation.decide_switched(writer, scene.repo, NUMBER, later, ON)
    assert stored_decision()[1:] == (later, later)


# ------------------------------------------------------------------------------------------------- the dispatch


def kept_facts(**changes: Any) -> str:
    """The reader's kept facts of the head as `hub.core_pull_facts.facts` holds them: no review comment and no light
    check run of the head yet (`light_missing`), with `changes`."""
    facts = feature_facts(APP, review1="missing", review2="missing", checks="pending", light_missing=True)
    facts = replace(facts, **changes)
    data = asdict(facts)
    for name in ("head_key", "facts_key", "head_sha", "named_checks"):
        data.pop(name)
    data["head_at"] = format_time(facts.head_at)
    data["heavy_rows_v2"] = "success"
    data["merge_methods"] = list(facts.merge_methods or ())
    return json.dumps(data)


def facts_of(owner: psycopg.Connection[Any], scene: Scene, **changes: Any) -> None:
    """The reader's fresh facts of the head, built now (the flow's assessment reads them on the database's clock): the
    flow dispatches only to a head it knows is no fork's, and only as its planner would."""
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, %s, %s, %s, 'develop', %s, true, now(), now())",
        (scene.repo, NUMBER, scene.org, HEAD, kept_facts(**changes)),
    )
    # the reader reads it; a reading reader has its reconciliation period (`core_repo`'s check of `reader = 'ok'`)
    owner.execute("UPDATE hub.core_repo SET reader = 'ok', reconcile_seconds = 60 WHERE id = %s", (scene.repo,))


def recorded(writer: psycopg.Connection[Any], scene: Scene) -> list[tuple[str, str, str, str]]:
    rows = writer.execute(
        "SELECT kind, mode, key, head_sha FROM hub.core_pull_intent WHERE repo_id = %s ORDER BY recorded_at",
        (scene.repo,),
    ).fetchall()
    return [(str(row[0]), str(row[1]), str(row[2]), str(row[3])) for row in rows]


@pytest.fixture
def chained(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(flow, "chains", lambda entries=None: {NAME: Chain.of(["develop", "staging", "main"])})


def test_a_clean_review_1_record_records_the_dispatch_of_the_light_checks(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], scene: Scene, chained: None
) -> None:
    """The intent the planner would plan, with its key, in the record's transaction: the marked start the hub carries
    out itself (`plan.hub_starts`), in the mode `live` for `prflow.dispatch` also while `hub_pr_live` is off. Nothing
    waits for GitHub."""
    facts_of(owner, scene)
    decide(writer, review(scene), FLOW)
    key = plan.intent_key(NAME, NUMBER, HEAD, "ci_dispatch", plan.RECORDS)
    assert recorded(writer, scene) == [("ci_dispatch", intents.LIVE, key, HEAD)]
    with writer.transaction():
        planned = flow.plan_record(writer, scene.repo, NUMBER, HEAD, switches=FLOW, now=NOW)
        assert flow.record_planned(writer, planned, switches=FLOW, now=NOW) == "known"
    assert len(recorded(writer, scene)) == 1


TARGETS = ("platform-web", "platform-pr-check", "platform-runner", "test", "platform-web-e2e", "platform-static")
CHAIN = (
    "cancel older runs / test / platform-runner / platform-web / platform-web-e2e / platform-static / platform-pr-check"
)
CANCELLER = (*(f"cancel older runs ({target}) / nothing to run" for target in TARGETS), f"{CHAIN} / nothing to run")
"""The canceller's skipped runs on every head of DFXswiss/agent (ADR-957), workflow `ci cancel`: the six check runs of
#2474 at e539dff8a and the one row of its chain (ADR-957, addendum "One canceller row"), seen on #2526 at 1bc6fda0."""
Run = tuple[str, str, str, str | None]
"""A check run of the head: its workflow, name, status and conclusion."""


def check_run(owner: psycopg.Connection[Any], scene: Scene, run: Run) -> None:
    """A check run of the scene's head as the reader keeps it (`hub.core_check`), with a GitHub ID of its own."""
    owner.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
        " github_id, read_at) VALUES (%s, %s, %s, %s, 'check_run', %s, %s, %s, %s,"
        " (SELECT count(*) + 1 FROM hub.core_check), now())",
        (uuid7(), scene.org, scene.repo, HEAD, *run),
    )


@pytest.mark.parametrize(
    ("runs", "started"),
    [
        ((), True),  # only the canceller's skipped runs: the start of #2474 that never happened
        ((("platform-static", "static", "completed", "skipped"),), True),  # a light workflow's skipped run is none
        ((("agent-core DEV", "build", "completed", "success"),), True),  # another workflow's run is none
        ((("platform-pr-check", "check", "in_progress", None),), False),  # the light checks run already
        ((("platform-static", "static", "completed", "failure"),), False),
    ],
    ids=["canceller-only", "light-skipped", "other-workflow", "light-running", "light-failed"],
)
@pytest.mark.usefixtures("chained")
def test_the_cancellers_skipped_runs_never_hold_back_the_start_on_the_record(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], scene: Scene, runs: tuple[Run, ...], started: bool
) -> None:
    """Cause 1 of #2474 (develop e539dff8a): the head carried the canceller's six skipped runs, any check run counted as
    a seen light check (`prflow.store.read_pull`), and the clean Review 1 record started nothing. Now only a run of a
    light workflow of the repository (`light.RUNS`) that was not skipped holds the start back."""
    for name in CANCELLER:
        check_run(owner, scene, ("ci cancel", name, "completed", "skipped"))
    for run in runs:
        check_run(owner, scene, run)
    facts_of(owner, scene)  # after the runs, whose rows move the pull request's time of change
    decide(writer, review(scene), FLOW)
    key = plan.intent_key(NAME, NUMBER, HEAD, "ci_dispatch", plan.RECORDS)
    assert recorded(writer, scene) == ([("ci_dispatch", intents.LIVE, key, HEAD)] if started else [])


def test_the_dispatch_is_live_whether_or_not_the_organization_has_a_writer_of_prflow_live(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    scene: Scene,
    chained: None,
) -> None:
    """Step 1.2 of the activation (pull request #2441): the start the record plans is carried out by `prflow.dispatch`
    through the coordinator role, so its mode no longer depends on `hub_pr_live` or on the organization's writer of
    `prflow.live` (`live.WRITER`, which also decides Ready and stays untouched)."""

    class Writer:
        def __init__(self, org: UUID | None) -> None:
            self.org = org

        def available(self) -> bool:
            return True

        def registered(self, org: UUID) -> bool:
            return org == self.org

    facts_of(owner, scene)
    switches = features.Switches("local", frozenset({*FLOW.on, features.HUB_PR_LIVE}))
    writers: Any = live.WRITER
    shipped = writers[0]
    try:
        writers[0] = Writer(uuid7())  # another organization's writer: still `live`, for `prflow.dispatch`
        other = make_scene(writer)
        facts_of(owner, other)
        decide(writer, review(other), switches)
        assert [mode for _kind, mode, _key, _head in recorded(writer, other)] == [intents.LIVE]
        writers[0] = Writer(scene.org)
        decide(writer, review(scene), switches)
        assert [mode for _kind, mode, _key, _head in recorded(writer, scene)] == [intents.LIVE]
    finally:
        writers[0] = shipped


def test_no_dispatch_without_the_flow_its_chain_its_pull_request_or_a_known_head_of_its_own(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    scene: Scene,
    chained: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def planned(number: int = NUMBER, head: str = HEAD, switches: Any = FLOW) -> str:
        with writer.transaction():
            plan_ = flow.plan_record(writer, scene.repo, number, head, switches=switches, now=NOW)
            return flow.record_planned(writer, plan_, switches=switches, now=NOW)

    assert planned(switches=ON) == "off"  # the workflow that listens for the comment still starts the checks
    assert planned(number=NUMBER + 1) == "gone"
    assert planned() == "none"  # no facts of the head: a fork's head is never dispatched to, an unknown one neither
    facts_of(owner, scene, fork=True)
    assert planned() == "none"
    owner.execute("UPDATE hub.core_pull_facts SET facts = %s WHERE repo_id = %s", (kept_facts(), scene.repo))
    assert planned(head=OTHER) == "none"  # the record names a head the pull request has left
    monkeypatch.setattr(flow, "chains", lambda entries=None: {})
    assert planned() == "unchained"
    assert recorded(writer, scene) == []


@pytest.mark.parametrize(
    "changes",
    [
        {"draft_hold": "held"},  # the assessment holds the pull request
        {"checks": "success", "light_missing": False},  # the light checks passed already
        {"built_head": "stale"},  # facts of the head before, whose trusted lifecycle requires no light check
    ],
)
def test_no_dispatch_where_the_planners_transitions_plan_none(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    scene: Scene,
    chained: None,
    changes: dict[str, Any],
) -> None:
    """The record dispatches only as the planner's own transitions would (`plan.record_dispatch`), on the assessment of
    the head before the record's review row: never while it holds the pull request, once its light checks are no
    longer `missing`, or on facts of an earlier head that name no required light check (`prflow.start`)."""
    if changes.get("built_head") == "stale":
        facts_of(owner, scene)
        owner.execute("UPDATE hub.core_pull_facts SET head_sha = %s WHERE repo_id = %s", (OTHER, scene.repo))
    else:
        facts_of(owner, scene, **changes)
    stored, _decided = decide(writer, review(scene), FLOW)
    assert [row[8] for row in reviews(writer, scene)] == [stored.record.id]
    assert recorded(writer, scene) == []


# --------------------------------------------------------------------------------------------------- the reader


def pull_of(*bodies: str) -> graphql.Pull:
    """The scene's pull request as the reader reads it, with review comments on the fixture's head."""
    return graphql.Pull(
        number=NUMBER,
        title="Invented change",
        author="dev-one",
        draft=False,
        labels=(),
        state="open",
        base="develop",
        head="feature/x",
        head_sha=comments.HEAD,
        base_sha=comments.OTHER,
        merged_by=None,
        created_at=NOW,
        updated_at=NOW,
        merged_at=None,
        closed_at=None,
        review_decision=None,
        mergeable="MERGEABLE",
        rollup=None,
        comment_count=len(bodies),
        comments=tuple(
            graphql.Comment(100 + index, "dev-two", NOW + timedelta(minutes=index), body)
            for index, body in enumerate(bodies)
        ),
        comments_cursor=None,
        checks=(),
        checks_cursor=None,
    )


def read(writer: psycopg.Connection[Any], scene: Scene, pull: graphql.Pull, *, records: bool) -> None:
    repo = pulls.Repo(scene.repo, scene.org, NAME, None, "develop", None, "ok", None, None, ())
    context = pulls.Context(frozenset(), records_decide=records)
    with writer.transaction():
        pulls.write_pull(writer, repo, pull, context, cause="read", now=NOW)


def test_off_the_reader_counts_the_review_comments(writer: psycopg.Connection[Any], scene: Scene) -> None:
    read(writer, scene, pull_of(comments.comment(comments.payload())), records=False)
    assert [row[7] for row in reviews(writer, scene)] == [100]
    assert columns(writer, scene)[:4] == (1, "no_defect", comments.HEAD, True)


def test_on_the_reader_sets_nothing_from_a_review_comment(writer: psycopg.Connection[Any], scene: Scene) -> None:
    """The comment decides nothing: no row of `hub.core_review`, no review columns from it. Only the records of the
    head count; a later comment with defects changes nothing."""
    clean = comments.comment(comments.payload())
    read(writer, scene, pull_of(clean), records=True)
    assert reviews(writer, scene) == []
    assert columns(writer, scene)[:2] == (0, None)
    decide(writer, replace(review(scene), head=comments.HEAD))
    assert columns(writer, scene)[:4] == (1, "no_defect", comments.HEAD, True)
    with_defects = comments.comment(comments.payload(defects=2))
    read(writer, scene, pull_of(clean, with_defects), records=True)
    assert columns(writer, scene)[:4] == (1, "no_defect", comments.HEAD, True)
    assert [row[7] for row in reviews(writer, scene)] == [None]


def test_on_the_rows_of_comments_parsed_before_the_switch_authorize_nothing(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """A comment without a record counts for nothing: the reader's first pass with the switch on rewrites the review
    columns from the records alone, so a clean Review 1 parsed from a comment before the switch no longer stands; its
    row stays as history."""
    clean = comments.comment(comments.payload())
    read(writer, scene, pull_of(clean), records=False)
    assert columns(writer, scene)[:4] == (1, "no_defect", comments.HEAD, True)
    read(writer, scene, pull_of(clean, comments.comment(comments.payload(defects=2))), records=True)
    assert columns(writer, scene)[:4] == (0, None, None, False)
    assert [row[7] for row in reviews(writer, scene)] == [100]
    # a record of the head counts, the comment's row still does not
    decide(writer, replace(review(scene), head=comments.HEAD))
    assert columns(writer, scene)[:4] == (1, "no_defect", comments.HEAD, True)


def test_on_the_assessors_read_no_run_of_a_comment_the_reader_counted_before_the_switch(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """Until the reader's next pass rewrites them, the review columns of a pull request may still hold the runs the
    reader counted from comments before the switch; the assessors' columns (`review_columns.COLUMNS`) read such a run
    as not on the head, and a run a record of exactly the head carries as on it."""
    statement = "SELECT " + review_columns.COLUMNS + " FROM hub.core_pull p WHERE p.repo_id = %s AND p.number = %s"
    clean = comments.comment(comments.payload())
    read(writer, scene, pull_of(clean), records=False)
    found = writer.execute(statement, (scene.repo, NUMBER)).fetchone()
    assert found is not None
    assert review_columns.words(found) == ("missing", "missing")
    decide(writer, replace(review(scene), head=comments.HEAD))
    found = writer.execute(statement, (scene.repo, NUMBER)).fetchone()
    assert found is not None
    assert review_columns.words(found) == ("clean", "missing")


def test_on_the_assessors_read_the_blocker_of_a_review_2_that_does_not_count(
    writer: psycopg.Connection[Any], scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Review 2 of another model than the policy's does not count as the clean one a merge needs, but its merge
    blocker holds the head (ADR-1153, amendment of 2026-12-27). Red before: it read as `missing`, which holds nothing
    where Review 2 follows the merge."""
    monkeypatch.setattr(pulls, "review2_model", lambda repo, base: "model-two")
    statement = "SELECT " + review_columns.COLUMNS + " FROM hub.core_pull p WHERE p.repo_id = %s AND p.number = %s"
    decide(writer, review(scene))
    decide(writer, one_model(review(scene, Finding("merge_blocker", "data"), run=2)))
    assert columns(writer, scene)[4:6] == (1, None)
    found = writer.execute(statement, (scene.repo, NUMBER)).fetchone()
    assert found is not None
    assert review_columns.words(found) == ("clean", "defects")


def test_on_a_return_to_an_earlier_head_counts_that_heads_records_again(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """Each run counts the record of the current head, not the newest record of the pull request: A reviewed clean, B
    reviewed with a merge blocker, back to A, and A's record decides again. The counts count every record."""
    decide(writer, review(scene))
    assert columns(writer, scene)[:4] == (1, "no_defect", HEAD, True)
    writer.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s", (OTHER, scene.repo))
    decide(writer, review(scene, Finding("merge_blocker", "security"), head=OTHER, at=NOW + timedelta(minutes=1)))
    assert columns(writer, scene)[:4] == (2, "defects", OTHER, True)
    writer.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s", (HEAD, scene.repo))
    with writer.transaction():
        assert kept.write_reviews(writer, scene.repo, NUMBER, NOW + timedelta(minutes=2))
    assert columns(writer, scene)[:4] == (2, "no_defect", HEAD, True)


def test_on_a_push_without_a_review_2_the_policy_model_orders_no_read(
    writer: psycopg.Connection[Any], scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 pass 2 of #2296: head A has a Review 2 record of the policy's model, head B none. The read of B counts
    A's record (`review2_count` 1) but writes no model, so the stored row of B rests on no model of the policy
    (`reader._review2_of_model`) and its unchanged row orders no read in every reconciliation; A's row does."""
    monkeypatch.setattr(pulls, "review2_model", lambda repo, base: "model-one")
    repo = pulls.Repo(scene.repo, scene.org, NAME, None, "develop", None, "ok", None, None, ())
    decide(writer, review(scene))
    decide(writer, one_model(review(scene, run=2, at=NOW + timedelta(minutes=1))))
    assert columns(writer, scene)[4:8] == (1, "no_defect", HEAD, "model-one")
    row = pulls.stored_pulls(writer, repo)[NUMBER]
    assert reader._review2_of_model(row, True)
    writer.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s", (OTHER, scene.repo))
    with writer.transaction():
        assert kept.write_reviews(writer, scene.repo, NUMBER, NOW + timedelta(minutes=2))
    assert columns(writer, scene)[4:8] == (1, None, None, None)
    row = pulls.stored_pulls(writer, repo)[NUMBER]
    assert row.review2_seen
    assert not reader._review2_of_model(row, True)
    assert reader._review2_of_model(row, False)  # off: as before


# ------------------------------------------------------------------------------------------------ the statements


def test_every_statement_of_the_decision_reads_by_key_or_one_index_range(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], scene: Scene, chained: None
) -> None:
    """ADR-1191: the statements `decide_review` adds to the transaction of a review record each read by a key or one
    index range of the pull request - no scan of a table, no sort. The pull request has many kept review rows, and the
    other pull requests have many review records, as in production: a full scan of the partial index of the records
    (`core_review_record`) is unbounded there and never an expected plan."""
    owner.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, author,"
        " at, read_at) SELECT gen_random_uuid(), %s, %s, %s, n, 1, %s, 'defects', 1, 'dev-one', %s, %s"
        " FROM generate_series(1, 400) AS n",
        (scene.org, scene.repo, NUMBER, OTHER, NOW - timedelta(days=1), NOW),
    )
    # 4000 review records of 2000 other pull requests, each with its review row (`decide_review`'s rows)
    owner.execute(
        "WITH r AS (INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id,"
        " task_id, at, run, passes, models, blockers, todos, hints) SELECT gen_random_uuid(), %(org)s, %(wg)s,"
        " %(repo)s, %(number)s + n, 'review', %(head)s, %(session)s, %(task)s, %(at)s, k, 1, ARRAY['model-one'], 0, 0,"
        " 0 FROM generate_series(1, 2000) AS n, generate_series(1, 2) AS k"
        " RETURNING id, number, run, head_sha, at)"
        " INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects, model,"
        " model_read, author, at, read_at, blocks_merge) SELECT gen_random_uuid(), %(org)s, %(repo)s, r.number, r.id,"
        " r.run, r.head_sha, 'no_defect', 0, NULL, true, 'dev-one', r.at, r.at,"
        " CASE WHEN r.run = 2 THEN false END FROM r",
        {
            "org": scene.org,
            "wg": scene.wg,
            "repo": scene.repo,
            "number": NUMBER,
            "head": OTHER,
            "session": scene.session,
            "task": scene.task,
            "at": NOW - timedelta(days=1),
        },
    )
    owner.execute("ANALYZE hub.core_review, hub.pull_record")
    facts_of(owner, scene)
    with writer.transaction():
        stored = store.insert_record(writer, review(scene))
        for setting in ("enable_seqscan", "enable_bitmapscan"):
            writer.execute(f"SET LOCAL {setting} = off")
        explaining: Any = Explaining(writer)
        store.decide_review(explaining, stored, switches=FLOW, now=NOW)
    assert [kind for kind, _mode, _key, _head in recorded(writer, scene)] == ["ci_dispatch"]
    statements = {query for query, _ in explaining.plans}
    assert {
        store.COORDINATED,
        kept.PULL,
        kept.REPO,
        pulls.HEAD_REVIEWS,
        pulls.RECORD_COUNTS,
        kept.WRITE,
    } <= statements
    expected = {
        # by the primary key, or by the organization's range of its repositories: both one bounded index read
        store.COORDINATED: ("core_repo_pkey", "core_repo_org"),
        kept.PULL: ("core_pull_repo_id_number_key",),
        kept.REPO: ("core_repo_pkey",),
        # the review row of each record of the head by the record's unique key
        pulls.HEAD_REVIEWS: ("core_review_record",),
        pulls.RECORD_COUNTS: ("core_review_number",),
        kept.WRITE: ("core_pull_repo_id_number_key",),
    }
    for query, found in explaining.plans:
        if query in expected:  # the flow's own statements are those of its passes, planned there
            assert "Seq Scan" not in found, found
            assert "Sort" not in found, found
            assert any(index in found for index in expected[query]), found
        if query == pulls.HEAD_REVIEWS:
            # the records of the head: one range of an index of `hub.pull_record` by pull request and head, never the
            # pull request's many kept review rows
            assert "pull_record_review" in found or "pull_record_head" in found, found
            assert "core_review_number" not in found, found
