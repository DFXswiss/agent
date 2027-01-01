"""What the hub's own merge decision holds is no pull request ready to merge (ADR-1869 section 7,
contracts/changes/PULL-MERGE-HOLD.md): the list and its filters, one pull request, the counts of the summary and of the
page of a GitHub owner say the same and name the condition, for every state the stored decision can have.

Red on the old state: every answer followed the row alone, so each held pull request below was `merge_ready`."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.decisions import EARLIER, FAILED, UNJUDGED, UNREAD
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
FROZEN: Json = {"kind": "no_freeze", "found": {"code": "frozen", "values": {}}}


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
        ({"verdict": "blocked", "blockers": ["frozen", "checks"], "hold": FROZEN}, FROZEN),
        ({"verdict": "unknown", "blockers": ["assessment_failed"]}, FAILED),
        # a decision of a hub from before it kept the condition: judged again within a cycle of the job
        ({"verdict": "wait", "blockers": ["checks"]}, UNJUDGED),
        ({"built_at": timedelta(seconds=600)}, None),
        ({"built_at": timedelta(seconds=601)}, UNREAD),
    ],
    ids=["aggregate_earlier", "frozen", "failed", "no_condition_kept", "just_fresh", "stale"],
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
    shows(desk, hold)


def test_an_ignored_one_that_is_held_changes_no_count(desk: Desk, seed: Seed) -> None:
    """The summary subtracts what the caller ignores by the same condition: a held one was never counted."""
    repo = world(seed)
    seed.judge(repo, 2, verdict="wait", blockers=["checks"], hold=EARLIER)
    ignore = {"repo": "invented/one", "number": 2}
    assert desk.scene.reader.browser.post(f"/v1/orgs/{desk.scene.org}/pulls/ignores", json=ignore).status_code == 200
    counts = get(desk, "/pulls/summary")["repos"][0]["counts"]
    assert (counts["open"], counts["merge_ready"]) == (2, 1)
    [held] = get(desk, "/pulls", ignored="1")["pulls"]
    assert (held["number"], held["merge_ready"], held["merge_hold"]) == (2, False, EARLIER)
