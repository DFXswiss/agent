"""U-HUB-automerge, owner decision of 2026-12-15: the workgroup's auto-merge was switched off at 04:40 UTC because the
hub merged DFXswiss/app#1983 and #2026 with only a Review 1 comment on the head, with no check but a skipped
`cancel older run` (its opener is not in `one_review_authors`), and no `pr.auto_merge` row `merged` was written.

Each test reads the facts of such a pull request with the device's own reader (`agent_runner.github.automerge`:
`read_facts` and the guard's readers of `guard_sync`) from GitHub's answers in their shapes (the recorded fake of
`tests/platform/runner/github/test_automerge.py`), reports them to the hub on a real PostgreSQL and checks the hub's
decision and its audit rows.

Red on develop (2839c66): a counted second run that names an older head (an ancestor the guard lets the review cover)
or whose `defects` is `false` was `review2` `clean`; a head whose only check was skipped, or that carried no check but
the verdicts on it, was `checks` `success`; and a `merged` outcome of an attempt the hub no longer held was dropped
without its audit row."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest

from agent_cli import a38_review
from agent_hub.automerge import store
from agent_runner.github import automerge, migration_numbers
from tests.platform.hub.automerge.test_decision import decided, events, merge_item, outcome, ready
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.tasks.support import audit_rows
from tests.platform.runner.github import test_automerge as device

PARSE = a38_review.parse_review_block
"""The guard's own parser of a review block (`device.guard_world` replaces it; these tests put it back)."""
OPENER = "app-author"
"""The opener of DFXswiss/app#1983, who is not in `one_review_authors` of the trusted file."""
APP_CONFIG: dict[str, Any] = {
    "schema": "pr-guard/v1",
    "a38": {"enforce": [], "exclude": ["main"], "default": "enforce"},
    "auto_merge": {"bases": ["develop"]},
    "one_review_authors": ["solo"],
}
"""DFXswiss/app's trusted `.github/pr-guard.json` as far as auto-merge reads it: no lifecycle, so no workflow or check
is required by name, and a one-review list without the opener."""


def review_comment(head: str, defects: Any, *, user: int, created: str = "2026-12-11T11:00:00Z") -> dict[str, Any]:
    """A review comment as GitHub lists it: its body carries the A38 machine block naming `head` and `defects`, with the
    pass lanes of the model the shipped policy names for `develop` (ADR-1153, `review_rule.central_model`)."""
    block = json.dumps({"schema": "a38-review/v2", "head": head, "defects": defects, "lanes": device.FABLE_LANES})
    body = f"{a38_review.REVIEW_BEGIN}\n```json\n{block}\n```\n{a38_review.REVIEW_END}"
    return {"body": body, "created_at": created, "user": {"id": user}}


REVIEW_1 = review_comment(device.HEAD, 0, user=device.AUTHOR_ID)
"""The clean Review 1 comment on the head that the guard counts."""


def device_facts(
    monkeypatch: pytest.MonkeyPatch,
    *,
    second: tuple[str, dict[str, Any] | None],
    runs: list[dict[str, Any]],
    merge_runs: list[dict[str, Any]] | None = None,
    statuses: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The facts the device reports for DFXswiss/app#5 at `device.HEAD`: GitHub answers the pull request, the trusted
    file, the check runs and statuses of the head (`runs`, `statuses`) and of GitHub's merge commit (`merge_runs`);
    the guard counts `REVIEW_1` and selects `second` as its second run (`_second_run_selection`: a status and the
    comment)."""
    api: Any = device.StubApi()
    device.guard_world(
        monkeypatch,
        fetch_pull=replace(device.SNAP, author_login=OPENER),
        collect_comments=[REVIEW_1, *([] if second[1] is None else [second[1]])],
        select=(REVIEW_1, []),
        second=second,
    )
    monkeypatch.setattr(a38_review, "parse_review_block", PARSE)
    monkeypatch.setattr(
        automerge,
        "guard_sync",
        lambda _api, repo, number, head, config: device.GUARD_SYNC(api, repo, number, head, config),
    )

    async def series(client: Any, repo: str, ref: str) -> Any:
        return device.HUB_SERIES

    monkeypatch.setattr(migration_numbers, "read_series", series)
    verdicts = [device.status(device.A38), device.status("agent/migrations")]
    client = device.FakeClient(
        device.routes(
            config=APP_CONFIG,
            runs=runs,
            statuses=verdicts if statuses is None else statuses,
            merge_runs=[] if merge_runs is None else merge_runs,
        )
    )
    client.routes[device.REPO_ROUTE] = {"default_branch": "main", **device.EVERY_SETTING}
    client.routes[device.RULES_ROUTE] = []
    return dict(device.facts_read(client, device.FINISHED).facts)


def held(checkpoints: Checkpoints, found: dict[str, Any], reason: str) -> None:
    """The hub orders no merge on `found`, shows `reason` and never audits an order or a merge."""
    assert decided(checkpoints, merge_item(found)) == [{"state": "waiting", "reason": reason, "attempt": None}]
    assert [event for event, _reason, _code in events(checkpoints)] == ["waiting"]


@pytest.mark.parametrize(
    "second",
    [
        # no second run at all, and the opener is not in `one_review_authors`: nothing waives Review 2
        ("absent", None),
        # a clean second run of an older head the guard lets cover the current head (`covered_at`)
        ("clear", review_comment(device.OTHER, 0, user=device.REVIEWER_ID)),
        # a second run on the head whose `defects` is no integer (`false == 0` in Python)
        ("clear", review_comment(device.HEAD, False, user=device.REVIEWER_ID)),
        # only a stale second run, and the opener may not do with one review
        ("review is stale: aaaaaaa -> bbbbbbb", None),
    ],
)
def test_a_head_with_only_review_1_is_not_merged(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, second: tuple[str, dict[str, Any] | None]
) -> None:
    """DFXswiss/app#1983: Review 1 on the head, no Review 2 that names exactly the head with defects 0, no waiver."""
    ready(checkpoints)
    monkeypatch.setattr(a38_review, "is_stale_review_reason", lambda reason: str(reason).startswith("review is stale"))
    found = device_facts(monkeypatch, second=second, runs=[device.run("build")])
    assert (found["review1"], found["review2"], found["checks"]) == ("clean", "missing", "success")
    held(checkpoints, found, "review2")


@pytest.mark.parametrize(
    ("runs", "merge_runs", "checks"),
    [
        # no check ran on the head or GitHub's merge commit; only the verdicts on it (the guard, the migrations)
        ([], [], "none"),
        # DFXswiss/app#1983: the only check was skipped
        ([device.run("cancel older run", "skipped")], [], "failure"),
        ([device.run("cancel older run", "skipped")], [device.run("cancel older run", "skipped")], "failure"),
        # neutral and cancelled are no pass either, also beside a check that passed
        ([device.run("build"), device.run("lint", "neutral")], [], "failure"),
        ([device.run("build"), device.run("lint", "cancelled")], [], "failure"),
        # only the placeholder of a matrix job that never expanded, the one skip the guard documents: nothing ran
        ([device.run("Analyze (${{ matrix.language }})", "skipped")], [], "none"),
    ],
)
def test_a_head_with_no_check_or_only_skipped_checks_is_not_merged(
    checkpoints: Checkpoints,
    monkeypatch: pytest.MonkeyPatch,
    runs: list[dict[str, Any]],
    merge_runs: list[dict[str, Any]],
    checks: str,
) -> None:
    """Both reviews of the head are clean; the checks decide alone. Develop's reading (`merge.checks_state`, which
    takes skipped and neutral as green and counts the guard's own status as a check) made each of them `success`."""
    ready(checkpoints)
    second = ("clear", review_comment(device.HEAD, 0, user=device.REVIEWER_ID))
    found = device_facts(monkeypatch, second=second, runs=runs, merge_runs=merge_runs)
    assert (found["review1"], found["review2"], found["checks"]) == ("clean", "clean", checks)
    held(checkpoints, found, "checks")


def merged_rows(checkpoints: Checkpoints) -> list[dict[str, Any]]:
    """The details of the `pr.auto_merge` audit rows `merged`, checked against their contract."""
    return [row[3] for row in audit_rows(checkpoints.outbox.desk, store.AUDIT) if row[3]["event"] == "merged"]


@pytest.mark.parametrize("held_by_the_hub", [True, False])
def test_every_merge_writes_its_merged_audit_row(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, held_by_the_hub: bool
) -> None:
    """A finished head - both reviews clean on it, a check that ran and passed - is ordered; the device's `merged`
    outcome of that attempt writes exactly one row `merged` naming the attempt, also when the hub's state no longer
    holds the attempt when the outcome comes (`held_by_the_hub` false: the state moved on meanwhile, which develop
    answered by dropping the outcome without a row). A repeated report of the merge writes none twice."""
    ready(checkpoints)
    second = ("clear", review_comment(device.HEAD, 0, user=device.REVIEWER_ID))
    found = device_facts(monkeypatch, second=second, runs=[device.run("build")], merge_runs=[device.run("test")])
    assert (found["review1"], found["review2"], found["checks"]) == ("clean", "clean", "success")
    [answer] = decided(checkpoints, merge_item(found))
    assert (answer["state"], answer["reason"]) == ("merging", None), answer
    attempt = dict(answer["attempt"])
    if not held_by_the_hub:
        checkpoints.outbox.desk.execute(
            "UPDATE hub.auto_merge_state SET state = 'waiting', reason = 'outdated', attempt = NULL, method = NULL"
            " WHERE attempt = %s",
            attempt["id"],
        )
    merged = merge_item(None, outcome(attempt, "merged"))
    assert decided(checkpoints, merged) == [{"state": "merged", "reason": None, "attempt": None}]
    assert decided(checkpoints, merged) == [{"state": "merged", "reason": None, "attempt": None}]  # once only
    assert [row["attempt"] for row in merged_rows(checkpoints)] == [attempt["id"]]
    assert [event for event, _reason, _code in events(checkpoints)] == ["ordered", "merged"]
