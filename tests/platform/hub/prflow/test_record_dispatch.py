"""U-HUB-prflow record dispatch (docs/platform/pull-request-records.md, "What follows a record instead of a comment",
switch `records_decide`; `agent_hub.prflow.plan.record_dispatch`), without a database: the dispatch of the light checks
a clean Review 1 record starts is the one the planner plans for a clean Review 1, with its key and detail, and none
where the planner would plan none."""

from __future__ import annotations

import pytest

from agent_hub.prflow import plan as planner
from agent_hub.prflow.plan import Done, intent_key, plan
from tests.platform.hub.prflow.test_plan import FULL, HEAD, NOW, OLD, REPO, assessment, view


def test_a_clean_review_1_record_dispatches_what_the_planner_plans() -> None:
    found = planner.record_dispatch(view(), FULL, HEAD, light_seen=False)
    assert found == planner.Intent("ci_dispatch", intent_key(REPO, 7, HEAD, "ci_dispatch"), HEAD, {"cycle": "0"})
    planned = plan(view(), assessment(light="missing", review2="missing"), FULL, Done(), now=NOW, budget=10)
    assert found in planned.intents  # the same key: a later pass finds it recorded and plans it no second time
    reopened = planner.record_dispatch(view(cycle=1), FULL, HEAD, light_seen=False)
    assert reopened is not None
    assert (reopened.key, reopened.detail) == (intent_key(REPO, 7, HEAD, "ci_dispatch", "cycle1"), {"cycle": "1"})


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
    ],
)
def test_no_dispatch_where_the_planner_plans_none(changes: dict[str, object], head: str, light_seen: bool) -> None:
    assert planner.record_dispatch(view(**changes), FULL, head, light_seen=light_seen) is None
