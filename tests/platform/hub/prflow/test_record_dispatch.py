"""U-HUB-prflow record dispatch (docs/platform/pull-request-records.md, "What follows a record instead of a comment",
switch `records_decide`; `agent_hub.prflow.plan.record_dispatch`), without a database: the dispatch of the light checks
a clean Review 1 record starts is the one the planner's own transitions plan for a clean Review 1, with its key and
detail, and none where the planner would plan none - also while the assessment holds the pull request or its light
checks are not `missing`."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from agent_hub.prflow import plan as planner
from agent_hub.prflow.plan import Assessment, Done, intent_key, plan
from tests.platform.hub.prflow.test_plan import FULL, HEAD, NOW, OLD, REPO, assessment, view

BEFORE = assessment(review1="missing", review2="missing", light="missing", ready_allowed=False, merge_allowed=False)
"""The assessment of the head before its Review 1 record: no review, no light check run."""


def dispatch(
    found: Assessment | None = BEFORE, head: str = HEAD, *, light_seen: bool = False, **changes: Any
) -> planner.Intent | None:
    return planner.record_dispatch(view(**changes), FULL, head, found, now=NOW, light_seen=light_seen)


def test_a_clean_review_1_record_dispatches_what_the_planner_plans() -> None:
    """The record decides, so its dispatch is the marked start the hub carries out itself (`plan.hub_starts`)."""
    found = dispatch()
    key = intent_key(REPO, 7, HEAD, "ci_dispatch", "records")
    assert found == planner.Intent("ci_dispatch", key, HEAD, {"cycle": "0", "records": "true"})
    assert planner.hub_starts(found)
    done = Done(records=True)  # a pass while the records decide (`store.read_done` with `records`)
    planned = plan(view(), assessment(light="missing", review2="missing"), FULL, done, now=NOW, budget=10)
    assert found in planned.intents  # the same key: a later pass finds it recorded and plans it no second time
    reopened = dispatch(cycle=1)
    assert reopened is not None
    assert (reopened.key, reopened.detail) == (
        intent_key(REPO, 7, HEAD, "ci_dispatch", "cycle1records"),
        {"cycle": "1", "records": "true"},
    )


def test_off_the_planner_plans_the_start_exactly_as_before() -> None:
    """With `records_decide` off (`Done()`) the start carries neither the mark nor its attempt: the keys, the details
    and the mode of every intent stay those before the switch existed."""
    planned = plan(view(), assessment(light="missing", review2="missing"), FULL, Done(), now=NOW, budget=10)
    started = [intent for intent in planned.intents if intent.kind == "ci_dispatch"]
    assert started == [planner.Intent("ci_dispatch", intent_key(REPO, 7, HEAD, "ci_dispatch"), HEAD, {"cycle": "0"})]
    assert not planner.hub_starts(started[0])


@pytest.mark.parametrize(
    ("changes", "head", "light_seen"),
    [
        ({"tied": True}, HEAD, False),
        ({"state": "closed"}, HEAD, False),
        ({"conflict": True}, HEAD, False),
        ({}, OLD, False),  # the record names another head than the pull request's
        ({"fork": True}, HEAD, False),
        ({"fork": None}, HEAD, False),  # an unknown fork counts as one
        ({}, HEAD, True),  # a light check of the head was seen: they run already
        ({"head_ref": "develop", "base": "staging"}, HEAD, False),  # a release step, not the ordinary route
        ({"head_ref": "staging", "base": "develop"}, HEAD, False),  # a branch of the chain
        ({"repo": "DFXswiss/backend"}, HEAD, False),  # the platform runs its light checks itself (`light.PLATFORM`)
    ],
)
def test_no_dispatch_where_the_planner_plans_none(changes: dict[str, object], head: str, light_seen: bool) -> None:
    assert dispatch(BEFORE, head, light_seen=light_seen, **changes) is None


@pytest.mark.parametrize(
    "found",
    [
        replace(BEFORE, holds=("draft_hold:held",)),  # a person's hold
        replace(BEFORE, light="not_required"),  # no light check for the base (a change of Markdown only)
        replace(BEFORE, light="passed"),
        replace(BEFORE, light="pending"),
        replace(BEFORE, light="failed"),
        replace(BEFORE, light="unreadable"),
    ],
)
def test_no_dispatch_where_the_planners_transitions_plan_none(found: Assessment) -> None:
    """The planner's own conditions: its transitions plan no `ci_dispatch` for a clean Review 1 while the assessment
    holds the pull request or its light checks are anything but `missing`, and neither does the record."""
    assert dispatch(found) is None
    planned = plan(view(), replace(found, review1="clean"), FULL, Done(), now=NOW, budget=10)
    assert "ci_dispatch" not in [intent.kind for intent in planned.intents]


def test_no_dispatch_without_an_assessment_of_the_head() -> None:
    """Without an assessment of exactly the head (missing or stale facts) the planner plans nothing; the passes plan
    the dispatch once the facts are built again."""
    assert dispatch(None) is None
    assert dispatch(replace(BEFORE, head_sha=OLD)) is None
