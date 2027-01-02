"""U-HUB-prflow plan: the intents of the hub's pull request orchestration and the release chains (ADR-1661 sections 4
and 5; `agent_hub.prflow.plan`, `agent_hub.prflow.routes`), without a database."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any
from uuid import UUID

import pytest

from agent_hub.coordinator import light, machine
from agent_hub.prflow import measured, runs, store, unled
from agent_hub.prflow import plan as planner
from agent_hub.prflow.events import View, fold, parse
from agent_hub.prflow.plan import Assessment, Done, intent_key, plan
from agent_hub.prflow.routes import Chain, classify

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
REPO = "invented-org/invented-core"
HEAD = "a" * 40
OLD = "b" * 40
FULL = Chain.of(["develop", "staging", "main"])
SHORT = Chain.of(["develop", "main"])
MAIN_ONLY = Chain.of(["main"])


def view(**changes: Any) -> View:
    base = View(
        repo=REPO,
        number=7,
        head_sha=HEAD,
        base="develop",
        head_ref="feature",
        state="open",
        draft=True,
        fork=False,
        labels=(),
        at=NOW,
    )
    return replace(base, **changes)


def assessment(**changes: Any) -> Assessment:
    base = Assessment(
        head_sha=HEAD,
        review1="clean",
        review2="clean",
        light="passed",
        ready_allowed=True,
        merge_allowed=True,
    )
    return replace(base, **changes)


def kinds(
    current: View,
    verdict: Assessment | None,
    chain: Chain = FULL,
    done: Done | None = None,
    *,
    now: datetime = NOW,
    budget: int = 10,
) -> list[str]:
    return [intent.kind for intent in plan(current, verdict, chain, done or Done(), now=now, budget=budget).intents]


def test_review_1_is_ordered_first() -> None:
    assert kinds(view(), assessment(review1="missing", light="missing", review2="missing")) == ["review_1", "status"]


@pytest.mark.parametrize("review1", ["missing", "invalid"])
def test_a_head_without_a_change_gets_no_review_1_until_it_has_one(review1: Any) -> None:
    """Red before: a head that added nothing to its base got an order for a Review 1 the coordinator never gives. What
    was recorded meanwhile holds back no later order: neither at a new head nor at the same one once it has a change."""
    empty = assessment(review1=review1, light="missing", review2="missing", ready_allowed=False, merge_allowed=False)
    empty = replace(empty, unchanged=True)
    waiting = plan(view(), empty, FULL, Done(), now=NOW, budget=10)
    assert [intent.kind for intent in waiting.intents] == ["status"]
    assert waiting.explanation == planner.NO_CHANGE == machine.NO_CHANGE_YET
    done = Done(keys=frozenset(intent.key for intent in waiting.intents), status=planner.NO_CHANGE, status_writes=1)
    changed = replace(empty, unchanged=False)
    pushed = view(head_sha=OLD), replace(changed, head_sha=OLD)
    for current, found in ((view(), changed), pushed):
        assert kinds(current, found, done=done) == ["review_1", "status"]
        assert plan(current, found, FULL, done, now=NOW, budget=10).explanation == f"review1_{review1}"
    # what comes before the reviews still does
    assert kinds(view(conflict=True), empty) == ["conflict", "status"]


@pytest.mark.parametrize("draft", [True, False])
@pytest.mark.parametrize(
    "found", [{}, {"review1": "defects"}, {"light": "missing"}, {"light": "failed"}, {"review2": "missing"}]
)
def test_a_review_of_a_head_without_a_change_leads_to_no_further_step(found: dict[str, Any], draft: bool) -> None:
    """Red before: a clean Review 1 of an empty commit started the light checks, then Ready and the merge."""
    empty = assessment(**found, unchanged=True)
    result = plan(view(draft=draft), empty, FULL, Done(), now=NOW, budget=10)
    assert ([intent.kind for intent in result.intents], result.explanation) == (["status"], planner.NO_CHANGE)


def test_review_1_defects_are_fixed_before_anything_else() -> None:
    assert kinds(view(), assessment(review1="defects", light="missing")) == ["fix_review", "status"]


@pytest.mark.parametrize("draft", [True, False])
def test_a_review_2_that_follows_the_merge_holds_it_only_with_defects(draft: bool) -> None:
    """Red before for `defects`: Ready and the merge were planned over a recorded merge blocker (ADR-1153, amendment of
    2026-12-27); a missing Review 2 is still only ordered beside them."""
    write = "ready" if draft else "merge_request"
    missing = assessment(review2="missing", review2_after=True)
    assert kinds(view(draft=draft), missing) == ["review_2", write, "status"]
    blocked = plan(view(draft=draft), replace(missing, review2="defects"), FULL, Done(), now=NOW, budget=10)
    assert [intent.kind for intent in blocked.intents] == ["fix_review", "status"]
    assert blocked.explanation == "review2_defects"


def test_light_checks_are_dispatched_once_after_a_clean_review_1() -> None:
    verdict = assessment(light="missing", review2="missing")
    assert kinds(view(), verdict) == ["ci_dispatch", "status"]
    dispatched = intent_key(REPO, 7, HEAD, "ci_dispatch")
    done = Done(keys=frozenset({dispatched}), dispatched_at=NOW)
    assert kinds(view(), verdict, done=done) == ["status"]


def test_a_lost_start_is_recovered_once_where_retries_are_a_person_s() -> None:
    """Only on facts proven until the start had its time to show, marked as the start of a head without a run, and so
    the question after it. Red before: the question `ci_lost`, which nobody carries out."""
    current, waited = view(repo="DFXswiss/agent"), timedelta(seconds=planner.CI_WAIT_SECONDS)
    at = NOW - waited

    def found(proven_at: datetime | None, **done: Any) -> list[planner.Intent]:
        missing = assessment(light="missing", review2="missing", proven_at=proven_at)
        kept = Done(**{"records": True, "dispatched_at": at, **done})
        return [i for i in plan(current, missing, FULL, kept, now=NOW, budget=9).intents if i.kind != "status"]

    for early in (None, at - timedelta(hours=1), at + runs.KNOWN_AFTER - timedelta(seconds=1)):
        assert found(early) == []  # such facts prove nothing: wait for the next build
        assert found(early, recovered=True) == []  # nor that the recovery brought no run
    [recover] = found(at + runs.KNOWN_AFTER)
    marks = {"cycle": "0", "records": "true", planner.NO_RUN: "true"}
    proven = (at + runs.KNOWN_AFTER).isoformat()
    assert (recover.kind, recover.detail) == ("ci_recover", {**marks, planner.PROVEN: proven})
    [later] = found(NOW)  # it keeps what its own facts prove, not only what the start asks for
    assert (later.key, later.detail) == (recover.key, {**marks, planner.PROVEN: NOW.isoformat()})
    assert found(NOW, dispatched_at=at + timedelta(seconds=1)) == []  # the start still has its time
    [asked] = found(at + runs.KNOWN_AFTER, recovered=True)
    assert (asked.kind, asked.detail["reason"]) == ("ask", "ci_lost")
    # a run that exists and is red is no lost start
    red = assessment(light="failed", light_rerunnable=True, proven_at=NOW)
    assert kinds(current, red, done=Done(records=True, dispatched_at=at)) == ["fix_checks", "status"]
    # elsewhere the recovery needs no such proof and carries no mark
    missing, done = assessment(light="missing", review2="missing"), Done(records=True, dispatched_at=at)
    elsewhere = plan(view(), missing, FULL, done, now=NOW, budget=9).intents[0]
    assert (elsewhere.kind, elsewhere.detail) == ("ci_recover", {"cycle": "0", "records": "true"})


def test_agent_budget_allows_the_first_dispatch_but_no_retry_and_no_recovery_without_the_records() -> None:
    current = view(repo="DFXswiss/agent")
    missing = assessment(light="missing", review2="missing")
    assert kinds(current, missing) == ["ci_dispatch", "status"]
    lost = Done(dispatched_at=NOW - timedelta(seconds=planner.CI_WAIT_SECONDS))
    assert kinds(current, missing, done=lost) == ["ask", "status"]
    assert kinds(current, assessment(light="failed")) == ["fix_checks", "status"]
    assert kinds(current, assessment(light="pending")) == ["status"]


@pytest.mark.parametrize("repo", ["DFXswiss/backend", "dfxswiss/BACKEND"])
def test_where_the_platform_runs_the_light_checks_no_workflow_is_started_recovered_or_re_run(repo: str) -> None:
    """#7172 of DFXswiss/backend: the platform runs its light checks itself (`light.PLATFORM`; the CI controller starts
    them on the clean Review 1 record) and no runner takes its GitHub workflows. The planner plans no dispatch, no
    recovery and no `ci_lost` for missing light checks, also while the records decide, and a red one is fixed, never
    re-run on GitHub."""
    current = view(repo=repo)
    missing = assessment(light="missing", review2="missing")
    assert kinds(current, missing) == ["status"]
    assert kinds(current, missing, done=Done(records=True)) == ["status"]
    dispatched = Done(dispatched_at=NOW - timedelta(hours=1), records=True)  # a start recorded before this change
    assert kinds(current, missing, done=dispatched) == ["status"]
    assert kinds(current, missing, done=replace(dispatched, recovered=True)) == ["status"]
    assert kinds(current, assessment(light="failed", light_rerunnable=True)) == ["fix_checks", "status"]
    assert kinds(current, assessment(light="pending")) == ["status"]
    assert kinds(current, assessment(light="unreadable")) == ["ask", "status"]
    assert kinds(view(), assessment(light="failed", light_rerunnable=True)) == ["ci_rerun", "status"]  # elsewhere


def test_the_platform_runs_the_light_checks_only_of_the_listed_repositories() -> None:
    assert light.platform_runs("DFXswiss/Backend")
    assert not light.platform_runs("DFXswiss/agent")  # its light workflows run on GitHub's runners
    assert not light.platform_runs(REPO)


def test_a_re_run_keeps_the_runs_its_triage_names() -> None:
    """All of them or none, within the octets the column of the detail takes; the key does not depend on them. Where the
    triage names only later attempts the list is empty, not absent: an absent one asks for every red run."""

    def rerun(*named: int) -> planner.Intent:
        red = assessment(light="failed", light_rerunnable=True, light_reruns=named)
        [found] = [i for i in plan(view(), red, FULL, Done(), now=NOW, budget=9).intents if i.kind == "ci_rerun"]
        return found

    assert rerun().detail == {planner.RERUNS: ""}
    assert rerun(41, 42).detail == {planner.RERUNS: "41,42"}
    assert rerun(41).key == rerun(41, 42).key
    largest = [2**63 - 1] * planner.RERUNS_LIMIT
    assert len(json.dumps({**rerun(*largest).detail, planner.TRY: "1000"})) <= 1024  # the check of `detail`
    assert rerun(*largest, 1).detail == {}


def test_a_lost_dispatch_is_recovered_once_after_the_wait() -> None:
    verdict = assessment(light="missing", review2="missing")
    done = Done(dispatched_at=NOW - timedelta(seconds=planner.CI_WAIT_SECONDS - 1))
    assert kinds(view(), verdict, done=done) == ["status"]
    done = Done(dispatched_at=NOW - timedelta(seconds=planner.CI_WAIT_SECONDS))
    assert kinds(view(), verdict, done=done) == ["ci_recover", "status"]
    done = Done(dispatched_at=NOW - timedelta(seconds=planner.CI_WAIT_SECONDS), recovered=True)
    assert kinds(view(), verdict, done=done) == ["ask", "status"]


def test_a_seen_run_that_is_gone_is_recovered_after_the_wait() -> None:
    """The light run of the head was seen and is missing again (cancelled or deleted): recover, then ask."""
    verdict = assessment(light="missing", review2="missing")
    waiting = Done(dispatched_at=NOW - timedelta(seconds=planner.CI_WAIT_SECONDS - 1), light_seen=True)
    assert kinds(view(), verdict, done=waiting) == ["status"]
    gone = Done(dispatched_at=NOW - timedelta(hours=1), light_seen=True)
    assert kinds(view(), verdict, done=gone) == ["ci_recover", "status"]
    lost = replace(gone, recovered=True)
    assert kinds(view(), verdict, done=lost) == ["ask", "status"]


def test_ci_lost_is_asked_only_after_the_recovery_had_its_wait() -> None:
    """`Done.recovered` means carried out; a recovery recorded but not carried out is waited for, never asked about."""
    verdict = assessment(light="missing", review2="missing")
    recover = intent_key(REPO, 7, HEAD, "ci_recover")
    recorded = Done(keys=frozenset({recover}), dispatched_at=NOW - timedelta(hours=1))
    assert kinds(view(), verdict, done=recorded) == ["status"]
    carried_out = replace(recorded, recovered=True, dispatched_at=NOW - timedelta(seconds=planner.CI_WAIT_SECONDS - 1))
    assert kinds(view(), verdict, done=carried_out) == ["status"]
    waited = replace(carried_out, dispatched_at=NOW - timedelta(seconds=planner.CI_WAIT_SECONDS))
    result = plan(view(), verdict, FULL, waited, now=NOW, budget=10)
    assert [(intent.kind, intent.detail.get("reason")) for intent in result.intents] == [
        ("ask", "ci_lost"),
        ("status", None),
    ]


def test_a_reopened_pull_request_gets_new_ci_attempts_on_the_same_head() -> None:
    """Closed (its runs cancelled) and reopened on the same head: a new dispatch, recovery, ask and cancel."""
    verdict = assessment(light="missing", review2="missing")
    first = plan(view(), verdict, FULL, Done(), now=NOW, budget=10)
    closed = plan(view(state="closed"), verdict, FULL, Done(), now=NOW, budget=10)
    keys = frozenset(intent.key for intent in (*first.intents, *closed.intents))
    reopened = view(cycle=1)
    after = plan(reopened, verdict, FULL, Done(keys=keys), now=NOW, budget=10)
    dispatch = [intent for intent in after.intents if intent.kind == "ci_dispatch"]
    assert dispatch[0].key == intent_key(REPO, 7, HEAD, "ci_dispatch", "cycle1")
    assert dispatch[0].detail == {"cycle": "1"}
    assert dispatch[0].key not in keys
    late = Done(keys=keys, dispatched_at=NOW - timedelta(hours=1))
    assert "ci_recover" in kinds(reopened, verdict, done=late)
    asked = plan(reopened, verdict, FULL, replace(late, recovered=True), now=NOW, budget=10)
    ask = [intent for intent in asked.intents if intent.kind == "ask"]
    assert ask[0].key == intent_key(REPO, 7, HEAD, "ask", "ci_lostcycle1")
    closed_again = plan(view(state="closed", cycle=1), verdict, FULL, Done(keys=keys), now=NOW, budget=10)
    assert [intent.kind for intent in closed_again.intents] == ["ci_cancel"]
    assert closed_again.intents[0].key == intent_key(REPO, 7, HEAD, "ci_cancel", "cycle1pull_closed")


def test_a_reopen_never_cancels_the_same_departure_again() -> None:
    """A to B (A cancelled), closed at B and reopened: the departure from A keeps its one key in the new open cycle; a
    new departure from B in that cycle is a new cancel."""
    verdict = assessment(review1="missing")
    moved = view(head_sha=OLD, previous_head=HEAD, left=(HEAD,))
    first = plan(moved, verdict, FULL, Done(), now=NOW, budget=10).intents
    reopened = replace(moved, cycle=1)
    again = plan(reopened, verdict, FULL, Done(), now=NOW, budget=10).intents
    cancels = [(intent.key, intent.detail) for intent in again if intent.kind == "ci_cancel"]
    assert cancels == [(intent_key(REPO, 7, HEAD, "ci_cancel"), {"reason": "head_moved", "cycle": "1"})]
    assert cancels[0][0] in {intent.key for intent in first}
    left_again = replace(reopened, head_sha=SHA_C, previous_head=OLD, left=(HEAD, OLD))
    later = plan(left_again, verdict, FULL, Done(), now=NOW, budget=10).intents
    assert [intent.key for intent in later if intent.kind == "ci_cancel"] == [intent_key(REPO, 7, OLD, "ci_cancel")]


def test_a_fork_gets_no_ci() -> None:
    assert kinds(view(fork=True), assessment(light="missing", review2="missing")) == ["status"]


def test_review_2_waits_for_the_light_checks() -> None:
    assert kinds(view(), assessment(light="pending", review2="missing")) == ["status"]
    assert kinds(view(), assessment(light="failed", review2="missing")) == ["ci_rerun", "status"]
    assert kinds(view(), assessment(review2="missing")) == ["review_2", "status"]
    assert kinds(view(), assessment(review2="defects")) == ["fix_review", "status"]


def test_the_heavy_runs_come_after_green_light_checks_and_before_review_2() -> None:
    """ADR-3478: the rows make a new head, so this one gets no Review 2, no Ready and no merge; nothing is re-run."""
    rows = assessment(heavy_rows_open=True, review2="missing")
    assert kinds(view(), rows) == ["fix_checks", "status"]
    [fix, status] = plan(view(), rows, FULL, Done(), now=NOW, budget=10).intents
    assert status.detail["description"] == planner.HEAVY_ROWS
    assert fix.key != _key("fix_checks")
    assert kinds(view(), assessment(heavy_rows_open=True)) == ["fix_checks", "status"]
    assert kinds(view(draft=False), assessment(heavy_rows_open=True)) == ["fix_checks", "status"]
    assert kinds(view(fork=True), rows) == ["status"]
    # rows nobody judged ask for nothing: the light checks count as pending until the verdict is there
    assert kinds(view(), assessment(heavy_rows_unjudged=True, light="pending", review2="missing")) == ["status"]
    # before the light checks are green nothing asks for a heavy run
    assert kinds(view(), assessment(heavy_rows_open=True, light="pending")) == ["status"]
    assert kinds(view(), assessment(heavy_rows_open=True, light="failed")) == ["ci_rerun", "status"]


def test_a_refused_row_is_fixed_and_its_reasons_are_the_explanation() -> None:
    """ADR-3374: no re-run, no Review 2 and no Ready; before the light checks passed, they say what the head waits for,
    and their start goes out."""
    refused: dict[str, Any] = {"heavy_rows_open": True, "ignores_refused": ("ignore_own_task", "ignore_task_closed")}
    rows = assessment(review2="missing", **refused)
    [fix, status] = plan(view(), rows, FULL, Done(), now=NOW, budget=10).intents
    assert (fix.kind, fix.key) == ("fix_checks", intent_key(REPO, 7, HEAD, "fix_checks", planner.HEAVY_ROWS))
    assert status.detail["description"] == "heavy_test_rows:ignore_own_task,ignore_task_closed"
    assert kinds(view(), assessment(light="missing", **refused)) == ["ci_dispatch", "status"]


def test_a_red_light_check_is_rerun_once_then_fixed() -> None:
    """ADR-1467 section 2: the fix comes only for a newer red attempt or after the wait, never on the old red run."""
    verdict = assessment(light="failed", review2="missing")
    rerun = intent_key(REPO, 7, HEAD, "ci_rerun")
    assert kinds(view(), verdict) == ["ci_rerun", "status"]
    recorded = Done(keys=frozenset({rerun}), status="light_failed", status_writes=1)
    assert kinds(view(), verdict, done=recorded) == []
    ran = replace(recorded, rerun_at=NOW - timedelta(seconds=60))
    assert kinds(view(), verdict, done=ran) == []
    assert kinds(view(), replace(verdict, light_red_after_rerun=True), done=ran) == ["fix_checks"]
    waited = replace(ran, rerun_at=NOW - timedelta(seconds=planner.RERUN_WAIT_SECONDS))
    assert kinds(view(), verdict, done=waited) == ["fix_checks"]
    fixed = intent_key(REPO, 7, HEAD, "fix_checks")
    assert kinds(view(), verdict, done=replace(waited, keys=frozenset({rerun, fixed}))) == []
    assert kinds(view(fork=True), verdict) == ["status"]


def _key(kind: planner.IntentKind) -> str:
    """The key of the first attempt of a live write."""
    found = planner.standing_key(view(), HEAD, kind, "", Done(live=True))
    assert found is not None
    return found


def test_a_live_write_has_a_key_no_shadow_record_stands_for() -> None:
    fork, verdict = view(fork=True), assessment(fork_approval_allowed=True, light="pending")
    shadow = Done(keys=frozenset(intent.key for intent in plan(fork, verdict, FULL, Done(), now=NOW, budget=9).intents))
    assert kinds(fork, verdict, done=shadow) == []
    assert "ci_approve" in kinds(fork, verdict, done=replace(shadow, live=True))
    assert "ci_approve" not in kinds(fork, verdict, done=Done(live=True, keys=frozenset({_key("ci_approve")})))
    # a marked start keeps its key: it has a path of its own
    missing = assessment(light="missing", review2="missing")
    marked = [plan(view(), missing, FULL, Done(records=True, live=live), now=NOW, budget=9) for live in (False, True)]
    starts = [[intent.key for intent in found.intents if intent.kind == "ci_dispatch"] for found in marked]
    assert starts[0] == starts[1] != []


def test_a_draft_hold_is_a_record_with_one_key_whether_or_not_the_hub_writes() -> None:
    """Review 2 of #3240: no write of a hold is bound to the Ready it was judged on, so `prflow.live` carries out none:
    the record of before stands while the hub writes, and none gets a further attempt."""
    held = assessment(holds=("draft_hold:held",))
    assert "draft_hold" not in planner.CARRIED
    plans = [plan(view(draft=False), held, FULL, Done(live=live), now=NOW, budget=9) for live in (False, True)]
    [plain, live] = [[i.key for i in found.intents if i.kind == "draft_hold"] for found in plans]
    assert plain == live == [intent_key(REPO, 7, HEAD, "draft_hold", "0")]


def test_a_lost_live_write_gets_its_next_attempt_and_the_attempts_end() -> None:
    fork, verdict = view(fork=True), assessment(fork_approval_allowed=True, light="pending")
    lost: set[str] = set()
    for _ in range(planner.TRIES):
        done = Done(live=True, keys=frozenset(lost), lost=frozenset(lost))
        [again] = [i.key for i in plan(fork, verdict, FULL, done, now=NOW, budget=9).intents if i.kind == "ci_approve"]
        assert again not in lost
        # planned and not lost yet: it is waited for
        assert "ci_approve" not in kinds(fork, verdict, done=replace(done, keys=frozenset({*lost, again})))
        lost.add(again)
    done = Done(live=True, keys=frozenset(lost), lost=frozenset(lost))
    assert "ci_approve" not in kinds(fork, verdict, done=done)


def test_a_lost_rerun_is_planned_again_and_then_fixed_and_one_that_was_sent_never_again() -> None:
    verdict = assessment(light="failed", review2="missing")
    lost: set[str] = set()
    for _ in range(planner.RERUN_TRIES):
        found = Done(live=True, status="light_failed", status_writes=1, keys=frozenset(lost), lost=frozenset(lost))
        [again] = plan(view(), verdict, FULL, found, now=NOW, budget=9).intents
        assert (again.kind, again.key in lost) == ("ci_rerun", False)
        sent = replace(found, keys=frozenset({*lost, again.key}), rerun_at=NOW - timedelta(seconds=60))
        assert kinds(view(), verdict, done=sent) == []
        lost.add(again.key)
    given_up = Done(live=True, status="light_failed", status_writes=1, keys=frozenset(lost), lost=frozenset(lost))
    assert kinds(view(), verdict, done=given_up) == ["fix_checks"]


def _attempts(done: Done, times: int, *, unsent: bool) -> Done:
    """`done` after `times` more attempts of the fork's approval that were lost, `unsent` or expired."""
    fork, verdict = view(fork=True), assessment(fork_approval_allowed=True, light="pending")
    for _ in range(times):
        [key] = [i.key for i in plan(fork, verdict, FULL, done, now=NOW, budget=9).intents if i.kind == "ci_approve"]
        sent = frozenset() if not unsent else frozenset({key})
        done = replace(done, keys=done.keys | {key}, lost=done.lost | {key}, unsent=done.unsent | sent)
    return done


def test_attempts_that_never_left_the_hub_use_up_none() -> None:
    """An outage of any length loses no write; the attempts that expired still end, whatever lies between them."""
    fork, verdict = view(fork=True), assessment(fork_approval_allowed=True, light="pending")
    done = _attempts(Done(live=True), 3 * planner.TRIES, unsent=True)
    assert "ci_approve" in kinds(fork, verdict, done=done)
    done = _attempts(_attempts(done, planner.TRIES - 1, unsent=False), 2, unsent=True)
    assert "ci_approve" in kinds(fork, verdict, done=done)
    assert "ci_approve" not in kinds(fork, verdict, done=_attempts(done, 1, unsent=False))


def test_the_wait_after_attempts_that_never_left_the_hub_grows_to_its_bound() -> None:
    minutes = [planner.unsent_wait(count) / timedelta(minutes=1) for count in (1, 2, 3, 4, 5, 6, 7, 500)]
    assert minutes == [1, 2, 4, 8, 16, 30, 30, 30]


@pytest.mark.parametrize(
    ("kind", "verdict", "current"),
    [
        ("ci_approve", assessment(fork_approval_allowed=True, light="pending"), view(fork=True)),
        ("status", assessment(light="pending"), view()),
        ("ci_rerun", assessment(light="failed", review2="missing"), view()),
        ("ci_dispatch", assessment(light="missing", review2="missing"), view()),
    ],
)
def test_a_kind_whose_last_write_never_left_the_hub_waits(kind: str, verdict: Assessment, current: View) -> None:
    until = NOW + timedelta(minutes=2)
    done = Done(live=True, waits={(HEAD, kind): until})
    others = set(kinds(current, verdict, done=Done(live=True))) - {kind}
    assert set(kinds(current, verdict, done=done)) == others  # the other kinds go on
    assert kind in kinds(current, verdict, done=done, now=until)
    assert kind in kinds(current, verdict, done=Done(live=True, waits={(OLD, kind): until}))


def test_the_marked_start_of_the_light_checks_waits_only_for_its_own_attempts() -> None:
    """The wait of the same kind of `prflow.live` does not hold it."""
    missing, until = assessment(light="missing", review2="missing"), NOW + timedelta(minutes=2)
    of_live = Done(live=True, records=True, waits={(HEAD, planner.wait_name("ci_dispatch", marked=False)): until})
    assert "ci_dispatch" in kinds(view(), missing, done=of_live)
    own = replace(of_live, waits={(HEAD, planner.wait_name("ci_dispatch", marked=True)): until})
    assert "ci_dispatch" not in kinds(view(), missing, done=own)
    assert "ci_dispatch" in kinds(view(), missing, done=own, now=until)


class Kept:
    """The rows of `store._DONE` as a connection answers them, the newest first."""

    def __init__(self) -> None:
        self.rows: list[tuple[Any, ...]] = []

    def execute(self, _statement: str, _params: Any) -> Kept:
        return self

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.rows[::-1]


@pytest.mark.parametrize(
    ("repo", "refused", "minutes"),
    [
        ("DFXswiss/agent", 1, [0, 1, 11]),  # the quota is back: one more start, then its one recovery
        ("DFXswiss/agent", 99, [0, 1, 3, 7, 15, 31, 61, 71]),
        ("DFXswiss/app", 99, [0, 1, 3, 7, 15, 31, 61, 71]),
    ],
)
def test_a_start_the_rate_limit_refused_is_repeated_a_bounded_number_of_times(
    repo: str, refused: int, minutes: list[int]
) -> None:
    """A pass a minute over two hours, on what `store.read_done` makes of the recorded starts; the first `refused` of
    them end `store.LIMITED`. Red before: every one counted as carried out, so the head got one start."""
    kept: Any = Kept()
    current, missing = view(repo=repo), assessment(light="missing", review2="missing")
    pull = store.Pull(UUID(int=1), UUID(int=2), repo, None, current, light_seen=False)
    started: list[int] = []
    for minute in range(120):
        now = NOW + timedelta(minutes=minute)
        done = store.read_done(kept, pull, now, records=True)
        built = replace(missing, proven_at=now)  # the most a build of this moment proves: GitHub itself was asked
        for intent in plan(current, built, FULL, done, now=now, budget=9).intents:
            if planner.hub_starts(intent):
                limited = len(started) < refused
                row = (intent.key, intent.kind, HEAD, dict(intent.detail), now, now, True, store.LIVE)
                kept.rows.append((*row, False, False, limited, False))
                started.append(minute)
    assert started == minutes
    assert len(started) <= planner.LIMITED_TRIES + 2


Attempt = tuple[planner.Intent, datetime, str]
"""A recorded start, when, and what became of it: `unsent`, `expired`, `stale`, `limited`, or `done` without a run."""
ENDS = ("unsent", "expired", "stale", "limited", "done")
OFFSETS = (0, 1, 2, 4, 8, 10, 16, 30, 60)
"""The minutes after a start at which something can follow it: the waits, `CI_WAIT_SECONDS` and `store.LIVE_WINDOW`."""


def _recorded(attempts: list[Attempt], now: datetime) -> Any:
    """The attempts as `store._DONE` reads them at `now`."""
    kept = Kept()
    for intent, at, end in attempts:
        late = at <= now - store.LIVE_WINDOW
        ran = at if end != "expired" or late else None
        good = end in ("limited", "done") or (end == "expired" and not late)
        row = (intent.key, intent.kind, HEAD, dict(intent.detail), at, ran, good, store.LIVE)
        kept.rows.append((*row, end == "unsent", False, end == "limited", end == "stale"))
    return kept


def _follows(repo: str, attempts: list[Attempt]) -> tuple[planner.Intent, datetime]:
    """What the passes after the last attempt plan first: the next start, or the question `ci_lost`."""
    current, missing = view(repo=repo), assessment(light="missing", review2="missing")
    pull = store.Pull(UUID(int=1), UUID(int=2), repo, None, current, light_seen=False)
    last = attempts[-1][1] if attempts else NOW
    for minutes in OFFSETS:
        now = last + timedelta(minutes=minutes)
        done = store.read_done(_recorded(attempts, now), pull, now, records=True)
        built = replace(missing, proven_at=now)  # the most a build of this moment proves: GitHub itself was asked
        for intent in plan(current, built, FULL, done, now=now, budget=9).intents:
            if planner.hub_starts(intent) or intent.detail.get("reason") == "ci_lost":
                return intent, now
    pytest.fail(f"{repo}: nothing follows {[(intent.kind, end) for intent, _, end in attempts]}")


def _after(repo: str, *ends: str) -> tuple[list[Attempt], str]:
    """The starts that ended `ends`, one after the other, and the kind of what follows them."""
    attempts: list[Attempt] = []
    for end in ends:
        intent, at = _follows(repo, attempts)
        assert planner.hub_starts(intent), (len(attempts), end)
        attempts.append((intent, at, end))
    return attempts, _follows(repo, attempts)[0].kind


BOTH = pytest.mark.parametrize("repo", ["DFXswiss/agent", "DFXswiss/app"])


@BOTH
def test_every_sequence_of_lost_starts_ends_in_a_start_a_recovery_or_the_question(
    monkeypatch: pytest.MonkeyPatch, repo: str
) -> None:
    """Every sequence there is, with smaller budgets and at most one unsent and one stale start, which use up nothing.
    Red before: a refusal by the limit as the last of `TRIES`, and `TRIES` starts that expired, left the head in
    silence."""
    tries, limited = 2, 2
    monkeypatch.setitem(planner.standing_key.__kwdefaults__ or {}, "tries", tries)
    monkeypatch.setattr(store, "LIMITED_TRIES", limited)
    waiting: list[list[Attempt]] = [[]]
    asked: set[tuple[str, ...]] = set()
    while waiting:
        attempts = waiting.pop()
        ends = tuple(end for _, _, end in attempts)
        intent, at = _follows(repo, attempts)
        if intent.kind == "ask":
            asked.add(ends)
            continue
        assert len(ends) < 2 * tries + limited + 3, ends  # one spent start of each kind, one unsent, one stale
        free = ("unsent", "stale")
        waiting += [[*attempts, (intent, at, end)] for end in ENDS if end not in free or end not in ends]
    assert {("expired", "expired"), ("expired", "limited", "unsent", "stale", "expired")} <= asked
    assert ("expired", "stale") not in asked
    assert (("done",) in asked, ("done", "done") in asked) == (False, True)  # one recovery in both repositories
    assert ("done", "expired", "limited", "limited", "expired") in asked
    assert (("limited",) * 3 in asked, ("limited",) * 4 in asked) == (False, True)


@BOTH
def test_a_start_that_ended_stale_uses_up_nothing_and_the_first_is_followed_at_once(repo: str) -> None:
    """Review 2 of #3780. Red before: `TRIES` of them ended in the question `ci_lost` for ever."""
    attempts, follows = _after(repo, *["stale"] * (planner.TRIES + 1))
    assert follows == "ci_dispatch"
    waits = [(after[1] - at) / timedelta(minutes=1) for (_, at, _), after in pairwise(attempts)]
    assert waits == [0, 1, 2, 4, 8, 16, *[30] * (planner.TRIES - 6)]
    assert _after(repo, "stale", "stale", *["expired"] * planner.TRIES)[1] == "ask"


@BOTH
def test_a_refusal_by_the_limit_after_starts_that_expired_is_repeated(repo: str) -> None:
    """The dispatcher was down for a day, then the quota was used up. Red before: the refusal took the last of `TRIES`
    and counted as not carried out, so nothing followed it, also with the quota back."""
    expired = ["expired"] * (planner.TRIES - 1)
    attempts, follows = _after(repo, *expired, "limited")
    assert follows == "ci_dispatch"
    assert _follows(repo, attempts)[1] - attempts[-1][1] == timedelta(minutes=1)
    assert _after(repo, *expired, "limited", "expired")[1] == "ask"
    assert _after(repo, "limited", *expired)[1] == "ci_dispatch"


def test_a_recovery_refused_by_the_limit_after_others_that_expired_is_repeated() -> None:
    expired = ["expired"] * (planner.TRIES - 1)
    assert _after("DFXswiss/app", "done", *expired, "limited")[1] == "ci_recover"
    assert _after("DFXswiss/app", "done", *expired, "expired")[1] == "ask"


@pytest.mark.parametrize("dispatches", range(planner.LIMITED_TRIES + 1))
@pytest.mark.parametrize("between", ["done", "expired"])
def test_the_waits_after_the_limit_outlast_the_hourly_quota_however_they_are_shared(
    dispatches: int, between: str
) -> None:
    """Red before: three refusals of the dispatch and three of its recovery waited 14 minutes in all."""
    ends = [*["limited"] * dispatches, between, *["limited"] * (planner.LIMITED_TRIES - dispatches), "done"]
    attempts, _ = _after("DFXswiss/app", *ends)
    waits = [after[1] - at for (_, at, end), after in pairwise(attempts) if end == "limited"]
    assert [wait / timedelta(minutes=1) for wait in waits] == [1, 2, 4, 8, 16, 30]


def test_the_question_of_a_head_without_a_review_is_kept_and_nothing_else_of_a_person() -> None:
    """`measured` and `unled`: red before, their heads ended in silence once every start was lost or none came."""
    lost = planner.Intent("ask", "a", HEAD, {"reason": "ci_lost"})
    late = planner.Intent("ask", "e", HEAD, {"reason": "light_not_started"})
    other = planner.Intent("ask", "b", HEAD, {"reason": "light_unreadable"})
    start, review = planner.Intent("ci_dispatch", "c", HEAD), planner.Intent("review_1", "d", HEAD)
    given = [lost, late, other, start, review]
    assert measured.kept(given) == unled.kept(given) == (lost, late, start)


def test_a_status_that_never_left_the_hub_does_not_count_toward_the_limit_of_a_head() -> None:
    spent = Done(live=True, status="light_failed", status_writes=planner.STATUS_LIMIT)
    assert "status" not in kinds(view(), assessment(light="pending"), done=spent)
    assert "status" in kinds(view(), assessment(light="pending"), done=replace(spent, status_unsent=1))


@pytest.mark.parametrize("live", [False, True])
@pytest.mark.parametrize("send_back", [True, False, None])
def test_a_hold_is_planned_only_while_the_assessment_sends_the_pull_request_back(
    *, live: bool, send_back: bool | None
) -> None:
    held = assessment(holds=("draft_hold:held",), send_back=send_back)
    assert ("draft_hold" in kinds(view(draft=False), held, done=Done(live=live))) is (send_back is True)


def test_a_red_run_that_may_not_be_rerun_is_fixed_at_once() -> None:
    verdict = assessment(light="failed", review2="missing", light_rerunnable=False)
    assert kinds(view(), verdict) == ["fix_checks", "status"]


def test_a_recorded_rerun_that_never_ran_still_reaches_the_fix_once_the_run_may_not_be_rerun() -> None:
    """The re-run was recorded but not carried out, and the run reached its third attempt meanwhile."""
    rerun = intent_key(REPO, 7, HEAD, "ci_rerun")
    verdict = assessment(light="failed", review2="missing", light_rerunnable=False)
    assert kinds(view(), verdict, done=Done(keys=frozenset({rerun}))) == ["fix_checks", "status"]


def test_a_recorded_rerun_waits_while_a_red_run_goes_and_is_fixed_after_its_time() -> None:
    going = assessment(light="failed", review2="missing", light_rerunnable=False, light_rerun_waits=True)
    recorded = Done(keys=frozenset({intent_key(REPO, 7, HEAD, "ci_rerun")}))
    assert kinds(view(), going, done=recorded) == ["status"]
    over = replace(recorded, rerun_at=NOW - timedelta(seconds=planner.RERUN_WAIT_SECONDS))
    assert kinds(view(), going, done=replace(over, rerun_at=NOW)) == ["status"]
    assert kinds(view(), going, done=over) == ["fix_checks", "status"]


def test_an_unreadable_light_state_asks_a_person() -> None:
    assert kinds(view(), assessment(light="unreadable", review2="missing")) == ["ask", "status"]


def test_a_conflict_orders_the_base_merge_and_nothing_else() -> None:
    result = plan(view(conflict=True), assessment(light="missing"), FULL, Done(), now=NOW, budget=10)
    assert [intent.kind for intent in result.intents] == ["conflict", "status"]
    assert result.explanation == "conflict"
    release = view(head_ref="develop", base="staging", conflict=True, draft=False)
    assert kinds(release, assessment()) == ["status"]


def test_a_resolved_conflict_on_a_new_head_orders_no_second_base_merge() -> None:
    conflicted = view(conflict=True)
    pushed = fold(
        conflicted,
        parse(
            {
                "delivery": "merge-push",
                "kind": "pull_request",
                "repo": REPO,
                "number": 7,
                "at": NOW + timedelta(seconds=30),
                "head_sha": OLD,
                "state": "open",
                "draft": True,
                "base": "develop",
                "head_ref": "feature",
                "fork": False,
                "labels": [],
            },
            now=NOW + timedelta(seconds=30),
        ),
    ).view
    assert pushed.conflict is False
    assert "conflict" not in kinds(pushed, assessment(head_sha=OLD, review1="missing"))


def test_a_tied_view_plans_nothing() -> None:
    result = plan(view(tied=True, previous_head=OLD), assessment(), FULL, Done(), now=NOW, budget=10)
    assert (result.intents, result.deferred, result.explanation) == ((), (), "tied_awaiting_reconciliation")


def test_a_stacked_pull_request_into_a_feature_branch_is_off_route() -> None:
    stacked = view(base="feature-base", head_ref="feature-top")
    result = plan(stacked, assessment(review1="missing"), FULL, Done(), now=NOW, budget=10)
    assert [intent.kind for intent in result.intents] == ["status"]
    assert result.explanation == "not_a_route_of_the_chain"


def test_ready_and_merge_request() -> None:
    assert kinds(view(), assessment()) == ["ready", "status"]
    assert kinds(view(), assessment(ready_allowed=False)) == ["status"]
    assert kinds(view(draft=False), assessment()) == ["merge_request", "status"]
    assert kinds(view(draft=False), assessment(merge_allowed=False)) == ["status"]


def test_a_hold_returns_a_ready_pull_request_to_draft_and_plans_nothing_else() -> None:
    assert kinds(view(draft=False), assessment(holds=("hard_fail",))) == ["draft_hold", "status"]
    assert kinds(view(), assessment(holds=("waits_for",), light="missing")) == ["status"]


def test_a_moved_head_cancels_the_runs_of_the_head_it_left() -> None:
    result = plan(view(previous_head=OLD), assessment(review1="missing"), FULL, Done(), now=NOW, budget=10)
    assert [(intent.kind, intent.head_sha) for intent in result.intents][:1] == [("ci_cancel", OLD)]


def test_a_closed_pull_request_cancels_and_plans_nothing_else() -> None:
    assert kinds(view(state="closed"), assessment()) == ["ci_cancel"]
    assert kinds(view(state="merged", previous_head=OLD), assessment()) == ["ci_cancel", "ci_cancel"]


SHA_C = "c" * 40


def moved(current: View, head: str, *, seconds: int, state: str = "open") -> View:
    """`current` after a pull request event `seconds` after `NOW` with `head` and `state`."""
    fields = {
        "delivery": f"move-{seconds}",
        "kind": "pull_request",
        "repo": REPO,
        "number": 7,
        "at": NOW + timedelta(seconds=seconds),
        "head_sha": head,
        "state": state,
        "draft": True,
        "base": "develop",
        "head_ref": "feature",
        "fork": False,
        "labels": [],
    }
    return fold(current, parse(fields, now=NOW + timedelta(seconds=seconds))).view


def cancels(path: list[View]) -> list[tuple[str, str]]:
    """The `ci_cancel` intents (head, reason) planned along `path`, each pass recording what the one before planned."""
    keys: frozenset[str] = frozenset()
    found: list[tuple[str, str]] = []
    for current in path:
        verdict = assessment(head_sha=current.head_sha, review1="missing")
        result = plan(current, verdict, FULL, Done(keys=keys), now=NOW, budget=10)
        keys |= {intent.key for intent in result.intents}
        found += [(intent.head_sha, intent.detail["reason"]) for intent in result.intents if intent.kind == "ci_cancel"]
    return found


def test_a_head_the_branch_returns_to_and_leaves_again_is_cancelled_again() -> None:
    """A, B, A, C: the second departure from A is a new cancel; the first keeps the key it always had."""
    b = moved(view(), OLD, seconds=1)
    back = moved(b, HEAD, seconds=2)
    c = moved(back, SHA_C, seconds=3)
    assert c.left == (HEAD, OLD, HEAD)
    assert cancels([b, back, c, c]) == [(HEAD, "head_moved"), (OLD, "head_moved"), (HEAD, "head_moved")]
    first = plan(b, assessment(head_sha=OLD), FULL, Done(), now=NOW, budget=10).intents[0]
    assert first.key == intent_key(REPO, 7, HEAD, "ci_cancel")
    again = plan(c, assessment(head_sha=SHA_C), FULL, Done(), now=NOW, budget=10).intents[0]
    assert again.key == intent_key(REPO, 7, HEAD, "ci_cancel", "return1")


def test_a_head_the_branch_returns_to_is_cancelled_when_the_pull_request_closes() -> None:
    """A, B, A, closed: the close cancels A although A's departure was cancelled before."""
    b = moved(view(), OLD, seconds=1)
    back = moved(b, HEAD, seconds=2)
    closed = moved(back, HEAD, seconds=3, state="closed")
    assert cancels([b, back, closed, closed]) == [
        (HEAD, "head_moved"),
        (OLD, "head_moved"),
        (HEAD, "pull_closed"),
    ]
    last = plan(closed, assessment(), FULL, Done(), now=NOW, budget=10).intents
    assert [intent.key for intent in last] == [
        intent_key(REPO, 7, OLD, "ci_cancel"),
        intent_key(REPO, 7, HEAD, "ci_cancel", "pull_closedreturn1"),
    ]
    assert plan(view(state="merged"), assessment(), FULL, Done(), now=NOW, budget=10).intents[0].key == intent_key(
        REPO, 7, HEAD, "ci_cancel", "pull_merged"
    )


def test_the_runs_of_a_chain_branch_are_never_cancelled() -> None:
    release = view(head_ref="develop", base="staging", state="closed", previous_head=OLD)
    assert kinds(release, assessment()) == []


def test_a_stale_assessment_plans_only_the_status() -> None:
    result = plan(view(), assessment(head_sha=OLD), FULL, Done(), now=NOW, budget=10)
    assert [intent.kind for intent in result.intents] == ["status"]
    assert result.explanation == "assessment_pending"
    assert kinds(view(), None) == ["status"]


def test_the_release_step_goes_to_a_person() -> None:
    release = view(head_ref="develop", base="staging", draft=False)
    result = plan(release, assessment(), FULL, Done(), now=NOW, budget=10)
    merge = [intent for intent in result.intents if intent.kind == "merge_request"]
    assert merge[0].detail == {"needs_person": "true", "route": "release_develop_to_staging"}
    assert result.explanation == "release_needs_person"


def test_clean_reviews_wait_for_green_light_checks_before_ready_or_merge() -> None:
    release = view(head_ref="develop", base="staging", draft=False)
    assert kinds(release, assessment(light="pending")) == ["status"]
    assert kinds(view(), assessment(light="pending")) == ["status"]


def test_a_release_step_orders_no_review_runs_or_dispatch() -> None:
    release = view(head_ref="staging", base="main")
    assert kinds(release, assessment(review1="missing", light="missing")) == ["status"]


def test_a_repository_without_staging_releases_develop_to_main() -> None:
    release = view(head_ref="develop", base="main", draft=False)
    assert kinds(release, assessment(), SHORT) == ["merge_request", "status"]
    assert kinds(view(head_ref="feature", base="main"), assessment(), SHORT) == ["status"]


def test_a_main_only_repository_without_ci() -> None:
    ordinary = view(base="main", draft=False)
    assert kinds(ordinary, assessment(light="not_required"), MAIN_ONLY) == ["merge_request", "status"]
    assert kinds(view(base="main"), assessment(light="not_required", review2="missing"), MAIN_ONLY) == [
        "review_2",
        "status",
    ]


def test_an_off_route_pull_request_gets_its_explanation_only() -> None:
    result = plan(view(base="main", draft=False), assessment(), FULL, Done(), now=NOW, budget=10)
    assert [intent.kind for intent in result.intents] == ["status"]
    assert result.explanation == "not_a_route_of_the_chain"


def test_the_budget_defers_writes_in_priority_order() -> None:
    current = view(previous_head=OLD, draft=False)
    result = plan(current, assessment(holds=("hard_fail",)), FULL, Done(), now=NOW, budget=1)
    assert [intent.kind for intent in result.intents] == ["ci_cancel"]
    assert [intent.kind for intent in result.deferred] == ["draft_hold", "status"]
    nothing = plan(current, assessment(review1="missing"), FULL, Done(), now=NOW, budget=0)
    assert [intent.kind for intent in nothing.intents] == ["review_1"]


def test_planning_twice_is_idempotent() -> None:
    first = plan(view(), assessment(light="missing", review2="missing"), FULL, Done(), now=NOW, budget=10)
    done = Done(keys=frozenset(intent.key for intent in first.intents), dispatched_at=NOW)
    second = plan(view(), assessment(light="missing", review2="missing"), FULL, done, now=NOW, budget=10)
    assert second.intents == ()


@pytest.mark.parametrize("wait", ["waits_for", "earlier_open"])
def test_the_status_names_what_a_finished_pull_request_waits_for(wait: str) -> None:
    held = assessment(ready_allowed=False, merge_allowed=False, waits=wait)
    for draft in (True, False):
        assert plan(view(draft=draft), held, FULL, Done(), now=NOW, budget=10).explanation == wait


def test_the_status_names_a_pull_request_the_hub_does_not_merge_by_itself() -> None:
    """The owner's decision of 2026-12-26: once nothing else is missing, the status says a person merges it; what its
    session still has to do comes first."""
    held = assessment(ready_allowed=False, merge_allowed=False, explanation="not_admin")
    for draft in (True, False):
        result = plan(view(draft=draft), held, FULL, Done(), now=NOW, budget=10)
        assert result.explanation == "not_admin"
        assert not {"ready", "merge"} & {intent.kind for intent in result.intents}
    missing = replace(held, review2="missing")
    assert plan(view(), missing, FULL, Done(), now=NOW, budget=10).explanation == "review2_missing"


def test_a_changed_explanation_is_a_new_status() -> None:
    first = plan(view(), assessment(review1="missing"), FULL, Done(), now=NOW, budget=10)
    done = Done(keys=frozenset(intent.key for intent in first.intents))
    second = plan(view(), assessment(review2="missing"), FULL, done, now=NOW, budget=10)
    assert [intent.kind for intent in second.intents] == ["review_2", "status"]


def test_an_explanation_that_returns_is_written_again() -> None:
    """A -> B -> A: the head shows B, so A is a new status, not a key already recorded."""
    first = plan(view(), assessment(review1="missing"), FULL, Done(), now=NOW, budget=10)
    keys = {intent.key for intent in first.intents}
    done = Done(keys=frozenset(keys), status="review1_missing", status_writes=1)
    second = plan(view(), assessment(review1="defects"), FULL, done, now=NOW, budget=10)
    keys |= {intent.key for intent in second.intents}
    assert [intent.kind for intent in second.intents] == ["fix_review", "status"]
    done = Done(keys=frozenset(keys), status="review1_defects", status_writes=2)
    third = plan(view(), assessment(review1="missing"), FULL, done, now=NOW, budget=10)
    assert [(intent.kind, intent.detail.get("description")) for intent in third.intents] == [
        ("status", "review1_missing")
    ]
    unchanged = Done(keys=frozenset(keys), status="review1_missing", status_writes=3)
    assert plan(view(), assessment(review1="missing"), FULL, unchanged, now=NOW, budget=10).intents == ()


def test_hold_clear_hold_on_one_head() -> None:
    """Ready, held back to draft, released, held again: every transition is a new intent of the same head."""
    keys: set[str] = set()
    last: Any = None
    steps = [
        (view(), assessment(), "ready"),
        (view(draft=False), assessment(holds=("hard_fail",)), "draft_hold"),
        (view(), assessment(), "ready"),
        (view(draft=False), assessment(holds=("hard_fail",)), "draft_hold"),
    ]
    for transitions, (current, verdict, kind) in enumerate(steps):
        done = Done(keys=frozenset(keys), transitions=transitions, last_transition=last)
        result = plan(current, verdict, FULL, done, now=NOW, budget=10)
        assert kind in [intent.kind for intent in result.intents]
        keys |= {intent.key for intent in result.intents}
        last = kind


@pytest.mark.parametrize(
    ("current", "verdict", "kind"),
    [
        (view(), assessment(), "ready"),
        (view(draft=False), assessment(holds=("hard_fail",)), "draft_hold"),
    ],
)
def test_a_view_that_has_not_caught_up_gets_no_second_transition(current: View, verdict: Assessment, kind: Any) -> None:
    """The transition was recorded, the view still shows the state before it: no further intent on any pass."""
    first = plan(current, verdict, FULL, Done(), now=NOW, budget=10)
    keys = frozenset(intent.key for intent in first.intents)
    for _ in range(3):
        done = Done(keys=keys, transitions=1, last_transition=kind, status=first.explanation, status_writes=1)
        again = plan(current, verdict, FULL, done, now=NOW, budget=10)
        assert again.intents == ()


def test_a_second_ready_click_on_a_held_head_is_returned_to_draft_again() -> None:
    """The hold was recorded and the view showed the draft; a person marks the same held head Ready again."""
    held = assessment(holds=("hard_fail",))
    first = plan(view(draft=False), held, FULL, Done(), now=NOW, budget=10)
    keys = frozenset(intent.key for intent in first.intents)
    recorded = Done(keys=keys, transitions=1, last_transition="draft_hold", status=first.explanation, status_writes=1)
    assert plan(view(draft=False), held, FULL, recorded, now=NOW, budget=10).intents == ()
    shown = replace(recorded, transition_shown=True)
    assert plan(view(), held, FULL, shown, now=NOW, budget=10).intents == ()
    again = plan(view(draft=False), held, FULL, shown, now=NOW, budget=10)
    assert [(intent.kind, intent.key) for intent in again.intents] == [
        ("draft_hold", intent_key(REPO, 7, HEAD, "draft_hold", "1"))
    ]
    assert again.intents[0].key not in keys


def test_a_shown_ready_is_not_repeated_after_a_person_returns_to_draft() -> None:
    done = Done(transitions=1, last_transition="ready", transition_shown=True)
    assert "ready" not in kinds(view(), assessment(), done=done)


def test_keys_name_pull_request_head_kind_and_attempt() -> None:
    keys = {
        intent_key(REPO, 7, HEAD, "status", "a"),
        intent_key(REPO, 7, HEAD, "status", "b"),
        intent_key(REPO, 7, OLD, "status", "a"),
        intent_key(REPO, 8, HEAD, "status", "a"),
        intent_key("invented-org/other", 7, HEAD, "status", "a"),
    }
    assert len(keys) == 5


def test_the_held_runs_of_a_fork_are_approved_once_per_head_and_open_cycle() -> None:
    """`ci_approve` (ADR-1661 step 5): once per head and cycle, after the head's other intents and before the status."""
    fork = view(fork=True, draft=False)
    allowed = assessment(light="missing", review2="missing", merge_allowed=False, fork_approval_allowed=True)
    result = plan(fork, allowed, FULL, Done(), now=NOW, budget=10)
    assert [intent.kind for intent in result.intents] == ["ci_approve", "status"]
    approve = result.intents[0]
    assert approve.key == intent_key(REPO, 7, HEAD, "ci_approve")
    assert (approve.head_sha, dict(approve.detail)) == (HEAD, {"cycle": "0"})
    assert "ci_approve" in planner.WRITES
    assert kinds(fork, allowed, done=Done(keys=frozenset({approve.key}))) == ["status"]
    # reopened on the same head: a new open cycle approves the runs GitHub holds again
    reopened = plan(replace(fork, cycle=1), allowed, FULL, Done(keys=frozenset({approve.key})), now=NOW, budget=10)
    again = [intent for intent in reopened.intents if intent.kind == "ci_approve"]
    assert [(intent.key, dict(intent.detail)) for intent in again] == [
        (intent_key(REPO, 7, HEAD, "ci_approve", "cycle1"), {"cycle": "1"})
    ]
    # a fork's own branch named like a chain branch is the fork's, on the ordinary route
    assert "ci_approve" in kinds(replace(fork, head_ref="develop"), allowed)
    # a write beyond the budget is deferred, never dropped
    deferred = plan(fork, allowed, FULL, Done(), now=NOW, budget=0)
    assert [intent.kind for intent in deferred.deferred] == ["ci_approve", "status"]


def test_the_held_runs_are_never_approved_without_the_assessment_s_word_or_off_a_fork() -> None:
    fork = view(fork=True, draft=False)
    allowed = assessment(light="missing", review2="missing", merge_allowed=False, fork_approval_allowed=True)
    assert "ci_approve" not in kinds(view(draft=False), allowed)  # a head of the repository itself
    assert "ci_approve" not in kinds(fork, replace(allowed, fork_approval_allowed=False))
    assert "ci_approve" not in kinds(fork, None)
    assert "ci_approve" not in kinds(fork, replace(allowed, head_sha=OLD))
    assert "ci_approve" not in kinds(replace(fork, base="staging"), allowed)  # off the route
    assert "ci_approve" not in kinds(replace(fork, state="closed"), allowed)
    assert kinds(fork, replace(allowed, holds=("draft_hold:held",))) == ["draft_hold", "status"]
    # Review 2 of #2494: where the platform runs the light checks itself no runner takes the runs an approval releases
    assert "ci_approve" in kinds(fork, allowed)
    assert "ci_approve" not in kinds(replace(fork, repo="DFXswiss/backend"), allowed)


@pytest.mark.parametrize(
    ("chain", "head_ref", "base", "fork", "kind"),
    [
        (FULL, "feature", "develop", False, "ordinary"),
        (FULL, "develop", "staging", False, "release"),
        (FULL, "staging", "main", False, "release"),
        (FULL, "develop", "main", False, "off_route"),
        (FULL, "develop", "staging", True, "off_route"),
        (FULL, "Develop", "staging", False, "off_route"),
        (FULL, "feature", "staging", False, "off_route"),
        (FULL, "staging", "develop", False, "off_route"),
        (FULL, "develop", "develop", True, "ordinary"),
        (SHORT, "develop", "main", False, "release"),
        (MAIN_ONLY, "feature", "main", False, "ordinary"),
        (MAIN_ONLY, "Main", "main", False, "off_route"),
    ],
)
def test_classify(chain: Chain, head_ref: str, base: str, fork: bool, kind: str) -> None:
    assert classify(chain, head_ref=head_ref, base=base, fork=fork).kind == kind


def test_a_chain_names_each_branch_once() -> None:
    with pytest.raises(ValueError, match="once"):
        Chain.of(["develop", "develop"])
    with pytest.raises(ValueError, match="once"):
        Chain.of([])


def test_a_light_run_only_its_time_limit_ended_is_started_once_more_while_the_hub_leads() -> None:
    """ADR-1661, amended 2026-12-24 (while the hub leads, `hub.wg_hub_leads`): one `ci_recover` of its own per head
    and cycle, also where the other retries are a person's (DFXswiss/agent); then the wait for it, then the fix as
    before."""
    current = view(repo="DFXswiss/agent")
    limited = assessment(light="failed", light_timed_out=True)
    leading = Done(leads=True, records=True)
    planned = plan(current, limited, FULL, leading, now=NOW, budget=10).intents
    [recover] = [intent for intent in planned if intent.kind == "ci_recover"]
    assert (recover.detail["reason"], recover.detail["records"]) == (planner.TIME_LIMIT, "true")
    recorded = replace(leading, keys=frozenset({recover.key}))
    assert kinds(current, limited, done=recorded) == ["status"]  # recorded, not carried out yet
    waited = replace(recorded, restarted_at=NOW - timedelta(seconds=planner.RERUN_WAIT_SECONDS - 1))
    assert kinds(current, limited, done=waited) == ["status"]
    over = replace(recorded, restarted_at=NOW - timedelta(seconds=planner.RERUN_WAIT_SECONDS))
    assert kinds(current, limited, done=over) == ["fix_checks", "status"]
    # that start is the head's one retry, also in a repository whose red runs the hub re-runs
    rerunnable = assessment(light="failed", light_rerunnable=True)
    assert kinds(view(), rerunnable, done=leading) == ["ci_rerun", "status"]
    assert kinds(view(), rerunnable, done=over) == ["fix_checks", "status"]
    # as before: a red check of its own, the switch off, the comments deciding, and the platform's own light checks
    for verdict, done, repo in (
        (assessment(light="failed"), leading, "DFXswiss/agent"),
        (limited, Done(records=True), "DFXswiss/agent"),
        (limited, Done(leads=True), "DFXswiss/agent"),
        (limited, leading, "DFXswiss/backend"),
    ):
        assert kinds(view(repo=repo), verdict, done=done) == ["fix_checks", "status"]


def test_a_workflow_lost_after_the_second_start_left_it_out_gets_one_further_start() -> None:
    """Red before: the head's one second start was spent, so a workflow that still ran then and lost its runner later
    was left to a fix nothing in the change needs."""
    current = view(repo="DFXswiss/agent")
    restarted = NOW - timedelta(hours=1)
    proven = restarted + timedelta(seconds=planner.CI_WAIT_SECONDS)
    leading = Done(leads=True, records=True)
    later = assessment(light="failed", light_timed_out=True, light_first_loss=True, proven_at=proven)
    [first] = [i for i in plan(current, later, FULL, leading, now=NOW, budget=9).intents if i.kind == "ci_recover"]
    assert planner.PROVEN not in first.detail
    done = replace(leading, keys=frozenset({first.key}), restarted_at=restarted, restarts=1)
    [further] = [i for i in plan(current, later, FULL, done, now=NOW, budget=9).intents if i.kind == "ci_recover"]
    assert further.key != first.key
    assert (further.detail["reason"], further.detail[planner.PROVEN]) == (planner.TIME_LIMIT, proven.isoformat())
    # a workflow that had its start already, and facts that may not show the run of that start yet
    early = replace(later, proven_at=proven - timedelta(seconds=1))
    for found in (replace(later, light_first_loss=False), early, replace(later, proven_at=None)):
        assert kinds(current, found, done=done) == ["fix_checks", "status"]
    recorded = replace(done, keys=done.keys | {further.key})
    assert kinds(current, later, done=recorded) == ["status"]  # recorded, not carried out yet
    # no third one, whatever the facts say
    spent = replace(recorded, restarted_at=NOW - timedelta(minutes=1), restarts=planner.RESTARTS)
    assert kinds(current, later, done=spent) == ["status"]
    over = replace(spent, restarted_at=NOW - timedelta(seconds=planner.RERUN_WAIT_SECONDS))
    assert kinds(current, later, done=over) == ["fix_checks", "status"]


def test_the_end_of_the_wait_for_the_newest_second_start_is_longer_while_the_further_one_is_due() -> None:
    """The end the coordinator keeps to as well (`coordinator.machine._second_end`)."""
    usual = NOW + timedelta(seconds=planner.RERUN_WAIT_SECONDS)
    longer = usual + timedelta(seconds=planner.CI_WAIT_SECONDS)
    for restarts, first_loss, end in ((1, False, usual), (1, True, longer), (planner.RESTARTS, True, usual)):
        assert planner.restart_end(NOW, restarts, first_loss=first_loss) == end


def test_the_further_start_waits_for_a_run_of_the_second_start_that_shows_late() -> None:
    """Red before: two minutes after the second start its workflow still counted as lost for the first time while its
    run had not shown yet, so the further start sent the same workflow again."""
    current = view(repo="DFXswiss/agent")
    leading = Done(leads=True, records=True)
    lost = assessment(light="failed", light_timed_out=True, light_first_loss=True, proven_at=NOW)
    [first] = [i for i in plan(current, lost, FULL, leading, now=NOW, budget=9).intents if i.kind == "ci_recover"]

    def after(waited: timedelta) -> Done:
        return replace(leading, keys=frozenset({first.key}), restarted_at=NOW - waited, restarts=1)

    wait = timedelta(seconds=planner.CI_WAIT_SECONDS)
    for waited in (runs.KNOWN_AFTER, wait - timedelta(seconds=1)):
        assert kinds(current, lost, done=after(waited)) == ["status"]
    # its run showed meanwhile and was lost as well: the workflow had its start, and the fix follows as before
    shown = replace(lost, light_first_loss=False)
    assert kinds(current, shown, done=after(wait)) == ["status"]
    over = after(timedelta(seconds=planner.RERUN_WAIT_SECONDS))
    assert kinds(current, shown, done=over) == ["fix_checks", "status"]
    # no run by then, or only a workflow that still ran at the second start was lost: the further one
    assert kinds(current, lost, done=after(wait)) == ["ci_recover", "status"]


def test_the_further_start_needs_facts_proven_until_the_end_of_its_wait_and_that_wait_ends() -> None:
    """Red before: ten minutes after the second start, facts proven only through its second minute still planned the
    further one, so a run that began at minute five and whose webhook came late was started twice."""
    current = view(repo="DFXswiss/agent")
    leading = Done(leads=True, records=True)
    lost = assessment(light="failed", light_timed_out=True, light_first_loss=True, proven_at=NOW)
    [first] = [i for i in plan(current, lost, FULL, leading, now=NOW, budget=9).intents if i.kind == "ci_recover"]
    second, wait = timedelta(seconds=1), timedelta(seconds=planner.CI_WAIT_SECONDS)
    end = wait + timedelta(seconds=planner.RERUN_WAIT_SECONDS)

    def wanted(waited: timedelta, proven: timedelta | None, **changes: Any) -> list[str]:
        """What is planned `waited` after the second start by facts proven until `proven` after it."""
        begun = NOW - waited
        done = replace(leading, keys=frozenset({first.key}), restarted_at=begun, restarts=1)
        found = replace(lost, proven_at=None if proven is None else begun + proven, **changes)
        return kinds(current, found, done=done)

    for proven in (None, runs.KNOWN_AFTER, wait - second):
        for waited in (wait, timedelta(seconds=planner.RERUN_WAIT_SECONDS), end - second):
            assert wanted(waited, proven) == ["status"]  # neither the start nor the fix yet
        assert wanted(end, proven) == ["fix_checks", "status"]  # the proof never came: the wait ends
    # the proof came late, also after the time a re-run has: the further start, and no fix beside it
    for waited in (wait + second, end - second):
        assert wanted(waited, wait) == ["ci_recover", "status"]
    # the late run shows in the facts: the workflow had its start, and the fix follows at its usual time
    usual = timedelta(seconds=planner.RERUN_WAIT_SECONDS)
    assert wanted(usual - second, wait, light_first_loss=False) == ["status"]
    assert wanted(usual, wait, light_first_loss=False) == ["fix_checks", "status"]


def test_a_second_start_whose_attempts_were_all_lost_leaves_the_head_to_the_fix() -> None:
    current, limited = view(repo="DFXswiss/agent"), assessment(light="failed", light_timed_out=True)
    done = Done(leads=True, records=True)
    for _ in range(planner.TRIES):
        [key] = [i.key for i in plan(current, limited, FULL, done, now=NOW, budget=9).intents if i.kind == "ci_recover"]
        assert key not in done.lost
        done = replace(done, keys=done.keys | {key}, lost=done.lost | {key})
    assert kinds(current, limited, done=done) == ["fix_checks", "status"]


@pytest.mark.parametrize(
    ("live", "status", "writes", "wanted"),
    [
        (False, "light_pending", 500, True),  # a record writes nothing on GitHub: every explanation, as before
        (True, None, 0, True),
        (True, "light_pending", 1, False),  # facts that are read again never replace the explanation the head carries
        (True, planner.PENDING, 1, False),
    ],
)
def test_the_pending_status_never_replaces_an_explanation_while_the_hub_writes(
    live: bool, status: str | None, writes: int, wanted: bool
) -> None:
    done = Done(live=live, status=status, status_writes=writes)
    assert ("status" in kinds(view(), None, done=done)) is wanted


@pytest.mark.parametrize(
    ("unknown", "writes", "wanted"),
    [(True, 2, True), (False, 2, False), (True, planner.STATUS_LIMIT, False)],
)
def test_the_explanation_a_head_carried_is_written_again_after_a_newer_one_that_may_have_arrived(
    unknown: bool, writes: int, wanted: bool
) -> None:
    done = Done(live=True, status="review1_missing", status_unknown=unknown, status_writes=writes)
    assert ("status" in kinds(view(), assessment(review1="missing", light="missing"), done=done)) is wanted
    assert "status" not in kinds(view(), None, done=done)  # facts that are read again replace nothing


def test_a_head_gets_a_bounded_number_of_statuses_while_the_hub_writes() -> None:
    """GitHub takes 1000 statuses per commit and context: an explanation that flaps stops at `STATUS_LIMIT`."""
    wanted = [
        "status" in kinds(view(), assessment(), done=Done(live=live, status="light_pending", status_writes=writes))
        for live, writes in (
            (True, planner.STATUS_LIMIT - 1),
            (True, planner.STATUS_LIMIT),
            (False, planner.STATUS_LIMIT),
        )
    ]
    assert wanted == [True, False, True]


def test_facts_that_come_and_go_write_each_explanation_of_a_head_once() -> None:
    """`assessment_pending` and back, many times over: one status while the hub writes, not two per change."""
    status, writes = None, 0
    for turn in range(50):
        verdict = assessment(review1="missing", light="missing") if turn % 2 else None
        done = Done(live=True, status=status, status_writes=writes)
        for intent in plan(view(), verdict, FULL, done, now=NOW, budget=10).intents:
            if intent.kind == "status":
                status, writes = str(intent.detail["description"]), writes + 1
    assert (status, writes) == ("review1_missing", 2)
