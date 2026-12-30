"""ADR-1191: `GET /v1/device/core-reviews/{owner}/{name}/{head}` answers every single call within the maximum in the
hub's process, and every database statement of it stays within the maximum, on a real PostgreSQL, for a pull request of
a core repository (`agent_hub.pulls.device_reviews`, switch `records_decide`). Every statement of the route runs: the
repository by its key, the pull request by its key (`?number=`) and by its head (without a number), the review rows of
the head (`store.HEAD_REVIEWS`) and, for the Review 2 of another model than the policy's, the fallback of the pull
request (`store.fallback_of`). No volume is seeded, as for the local CI read of the same records
(`test_core_local_ci_read_timing.py`): each statement reads by a key or a unique index.

Each call is measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI
stack (`Timer`); every statement of the route is taken from the hub's own figures (`agent_hub.http.timing.TIMINGS`, a
fresh instance for the test): its largest single duration under the route's owner. The 99th percentile and the median
are printed only as an aid for reports (`docs/platform/hub-call-inventory.md`). Marked `timing`: it runs only in a
measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import gc

import pytest

from agent_hub.automerge.rules import policy
from agent_hub.http import limits, timing
from agent_hub.pulls import store
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.contexts.test_core_pull_task import (  # the fixtures by name, as pytest finds them here
    SHA,
    CoreOrg,
    core_org,  # noqa: F401
    fresh_budget,  # noqa: F401
    ops,  # noqa: F401
    pull_row,
    repo,
)
from tests.platform.hub.contexts.test_core_reviews_read import NUMBER, path, record
from tests.platform.hub.contexts.test_pr_involvement import REPO
from tests.platform.hub.operations.support import Ops

CALLS, WARM = 200, 20
POLICY, OTHER, FALLBACK = "model-policy", "model-other", "model-fallback"
"""The model the approval policy names for the base, the model of the head's Review 2 (another one, so every call also
reads the fallback of the pull request) and the fallback the policy names for the base."""


@pytest.mark.timing
def test_the_reviews_of_a_head_and_each_statement_stay_below_the_maximum(
    ops: Ops,  # noqa: F811
    core_org: CoreOrg,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    monkeypatch.setattr(store, "review2_model", lambda repo_name, base: POLICY)
    # the policy names a fallback for the base, so `store.fallback_of` reads whether the task fell back (it did not)
    monkeypatch.setattr(policy.Policy, "review2_fallback", lambda _self, _repo, _base: FALLBACK)
    repo_id = repo(ops, REPO.lower())
    pull_row(ops, repo_id, NUMBER, "01a2a5cf - The reviews of a head")
    core_org(ops.scene.org)
    record(ops, repo_id, SHA, 1)
    record(ops, repo_id, SHA, 2, model=OTHER)
    figures_now = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures_now)
    timer = Timer(ops.hub.app.middleware_stack)
    monkeypatch.setattr(ops.hub.app, "middleware_stack", timer)
    client = ops.fleet.client(ops.device)
    asked = [path(), path(number=None)]

    def call(index: int) -> float:
        """One call: with the number, then by the head alone; both name the pull request and its two runs."""
        before = len(timer.seen)
        response = client.get(asked[index % len(asked)])
        assert response.status_code == 200, response.text
        found = response.json()
        assert found["records"] is True
        assert found["pull"] == {"number": NUMBER, "head_sha": SHA}
        assert found["review1"]["counts"] is True
        assert (found["review2"]["model"], found["review2"]["counts"]) == (OTHER, False)
        assert len(timer.seen) == before + 1
        return timer.seen[-1]

    for index in range(WARM):
        call(index)
    gc.collect()
    durations = [call(index) for index in range(CALLS)]
    print("ms max/p99/median", [round(value, 1) for value in figures(durations)])
    statements = [item for item in figures_now.snapshot().statements if "core-reviews" in item.owner]
    assert statements, [item.owner for item in figures_now.snapshot().statements]
    for item in statements:
        print("statement ms largest", round(item.largest * 1000, 1), item.count, item.shape.text[:80])
    assert [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS] == []
    slow = [(item.shape.text[:80], round(item.largest * 1000, 1)) for item in statements]
    assert [found for found, item in zip(slow, statements, strict=True) if item.largest >= BOUND_SECONDS] == []
