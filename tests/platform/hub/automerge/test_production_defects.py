"""U-HUB-automerge, owner decision of 2026-12-15: the workgroup's auto-merge was switched off at 04:40 UTC because the
hub merged DFXswiss/app#1983 and #2026 with only a Review 1 comment on the head, with no check but a skipped
`cancel older run` (its opener is not in `one_review_authors`), and no `pr.auto_merge` row `merged` was written.

Each test reads the facts of such a pull request with the device's reader as it was (`rules.device_original`, a frozen
copy of `agent_runner.github.automerge` before ADR-1316 P5 removed the read from the device:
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
from agent_runner.github import migration_numbers
from tests.platform.hub.automerge import test_decision
from tests.platform.hub.automerge.rules import device_original as automerge
from tests.platform.hub.automerge.support import device_attempt
from tests.platform.hub.automerge.test_decision import decided, events, full, merge_item, outcome, ready
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.tasks.support import audit_rows
from tests.platform.runner.github import test_automerge as device

PARSE = a38_review.parse_review_block
"""The guard's own parser of a review block (`device.guard_world` replaces it; these tests put it back)."""
OPENER = "app-author"
"""The opener of DFXswiss/app#1983, who is not in `one_review_authors` of the trusted file."""
PR_YML = ".github/workflows/pr.yml"
APP_CONFIG: dict[str, Any] = {
    "schema": "pr-guard/v1",
    "public_ci_on_github": True,
    "a38": {"enforce": ["develop"], "exclude": ["staging", "main"], "default": "enforce"},
    "one_review_authors": ["maintainer-one", "maintainer-two", "maintainer-bot"],
    "held_run_drain": {"enabled": True},
    "workflow_approval": {
        "enabled": True,
        "workflows": [
            PR_YML,
            ".github/workflows/pr-review-bot.yml",
            ".github/workflows/handbook-check.yaml",
            ".github/workflows/release-source-branch.yml",
        ],
    },
    "lifecycle": {
        "enabled": True,
        "auto_ready": True,
        "required_workflows": [PR_YML],
        "ignored_workflows": [
            ".github/workflows/a38-guard.yml",
            ".github/workflows/a38-pr-event.yml",
            ".github/workflows/ci-after-review-1.yml",
            ".github/workflows/light-cancel-pr-ci.yml",
            ".github/workflows/heavy-cancel-codeql.yml",
            ".github/workflows/heavy-cancel-pr-review-bot.yml",
            ".github/workflows/heavy-cancel-visual.yml",
            ".github/workflows/heavy-cancel-visual-update.yml",
            ".github/workflows/heavy-cancel-handbook-check.yml",
            ".github/workflows/heavy-cancel-full-stack-e2e.yml",
            ".github/workflows/visual-update.yml",
            ".github/workflows/release-gate-main.yml",
        ],
        "required_checks": {PR_YML: ["Lint and Markdown format", "Build and test"]},
    },
}
"""DFXswiss/app's trusted `.github/pr-guard.json` on its default branch `develop` as of 2026-12-15: its lifecycle
requires the workflow `pr.yml` with the checks `Lint and Markdown format` and `Build and test`. Its logins in
`one_review_authors` are neutral placeholders: the tests only need the opener outside the list. The opener of the tests
(`OPENER`) is not in its `one_review_authors`; since ADR-1153 the list waives no Review 2 for a merge anyway."""
APP_CHECKS = [device.run("Lint and Markdown format"), device.run("Build and test")]
"""The check runs of `pr.yml` on a head where it ran and passed."""
GATE_ROUTE = ("ITEMS", f"/repos/{device.REPO}/commits/{device.HEAD}/check-runs?check_name=agent/approval&filter=all")
"""The read of the approval gate's check run on the head (`device_original.approval_state`)."""
GATE_PASSED = [{**device.run("agent/approval"), "id": 1, "app": {"id": device.APPROVAL_APP}}]
"""The gate's check run on the head, passed. The shipped approval policy names DFXswiss/app in `a38.guard_removed`
(#1685), so the fact `guard` is the gate's verdict (`guard_source` `approval`) instead of the guard's status; it passes,
as the guard's status did before, so the hub decides the condition each test is about."""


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
    workflows: list[dict[str, Any]] | None = None,
    config: dict[str, Any] = APP_CONFIG,
) -> dict[str, Any]:
    """The facts the device reports for DFXswiss/app#5 at `device.HEAD`: GitHub answers the pull request, the trusted
    file, the check runs and statuses of the head (`runs`, `statuses`) and of GitHub's merge commit (`merge_runs`), and
    the workflow runs of the head (`workflows`, default: `pr.yml` ran and passed);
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
            config=config,
            runs=runs,
            statuses=verdicts if statuses is None else statuses,
            merge_runs=[] if merge_runs is None else merge_runs,
        )
    )
    client.routes[device.REPO_ROUTE] = {"default_branch": "main", **device.EVERY_SETTING}
    client.routes[device.RULES_ROUTE] = []
    ran = [device.wf(PR_YML)] if workflows is None else workflows
    client.routes[("ITEMS", f"/repos/{device.REPO}/actions/runs?head_sha={device.HEAD}")] = ran
    client.routes[("ITEMS", f"/repos/{device.REPO}/actions/runs?head_sha={device.MERGE}")] = []
    client.routes[("ITEMS", f"/repos/{device.REPO}/commits/{device.HEAD}/check-runs?filter=all")] = runs
    client.routes[GATE_ROUTE] = GATE_PASSED
    # a head in a class (ADR-1276), so the hub decides the conditions these tests are about: the order reads no class
    # (`device.FINISHED` has no `by_class`), and the class itself is proved in the device's and the hub's own tests
    return {**device.facts_read(client, device.FINISHED).facts, "change_class": "tests"}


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
    found = device_facts(monkeypatch, second=second, runs=APP_CHECKS)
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
@pytest.mark.parametrize("lifecycle", [True, False])
def test_a_head_with_no_check_or_only_skipped_checks_is_not_merged(
    checkpoints: Checkpoints,
    monkeypatch: pytest.MonkeyPatch,
    *,
    runs: list[dict[str, Any]],
    merge_runs: list[dict[str, Any]],
    checks: str,
    lifecycle: bool,
) -> None:
    """Both reviews of the head are clean; the checks decide alone, and `pr.yml` never ran on the head. Develop's
    reading (`merge.checks_state`, which takes skipped and neutral as green and counts the guard's own status as a
    check) made each of them `success`. With DFXswiss/app's real lifecycle (`lifecycle`) the missing `pr.yml` holds
    the head as `failure` already and the hub has the light checks started once (`dispatched`) unless a check is red;
    without a lifecycle - a repository that requires nothing by name - only `ran_state` holds it, as each case names."""
    ready(checkpoints)
    second = ("clear", review_comment(device.HEAD, 0, user=device.REVIEWER_ID))
    config = APP_CONFIG if lifecycle else {k: v for k, v in APP_CONFIG.items() if k != "lifecycle"}
    found = device_facts(monkeypatch, second=second, runs=runs, merge_runs=merge_runs, workflows=[], config=config)
    assert (found["review1"], found["review2"], found["checks"]) == (
        "clean",
        "clean",
        "failure" if lifecycle else checks,
    )
    assert decided(checkpoints, merge_item(found)) == [{"state": "waiting", "reason": "checks", "attempt": None}]
    audited = [event for event, _reason, _code in events(checkpoints)]
    assert audited == (["dispatched", "waiting"] if lifecycle and found["red_checks"] is False else ["waiting"])


CANCEL_YML = ".github/workflows/light-cancel-pr-ci.yml"
"""DFXswiss/app's canceller of `pr.yml` (ADR-957), listed in the trusted lifecycle's `ignored_workflows`."""


def suite(found: dict[str, Any], ident: int) -> dict[str, Any]:
    """A check run as GitHub lists it with its check suite."""
    return {**found, "check_suite": {"id": ident}}


@pytest.mark.parametrize(
    ("build", "checks"),
    [
        ("success", "success"),  # the light jobs passed beside the skipped canceller: the head merges
        ("cancelled", "failure"),  # a cancelled light job is no pass, whatever the canceller did
    ],
)
def test_the_skipped_canceller_of_a_dfxswiss_app_head_is_no_result(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, build: str, checks: str
) -> None:
    """Review 2 of #1228 at 92738b7: a DFXswiss/app head carries its `cancel older run`, skipped by design and a run of
    `light-cancel-pr-ci.yml`, which the trusted lifecycle ignores. Its check suite leaves it out (`ran_state`), so the
    light jobs of `pr.yml` decide; before, the skip held every head as `failure` and the hub told every task a red
    check."""
    ready(checkpoints)
    second = ("clear", review_comment(device.HEAD, 0, user=device.REVIEWER_ID))
    runs = [
        suite(device.run("Lint and Markdown format"), 21),
        suite(device.run("Build and test", build), 21),
        suite(device.run("cancel older run", "skipped"), 22),
    ]
    workflows = [
        {**device.wf(PR_YML, "success" if build == "success" else "cancelled", ident=1), "check_suite_id": 21},
        {**device.wf(CANCEL_YML, "skipped", ident=2), "check_suite_id": 22},
    ]
    found = device_facts(monkeypatch, second=second, runs=runs, workflows=workflows)
    assert (found["review1"], found["review2"], found["checks"]) == ("clean", "clean", checks)
    [decision] = decided(checkpoints, merge_item(found))
    # every condition holds only with green checks: then for the hub's executor only (WP-29a), not run here
    assert (decision["state"], decision["reason"] == "executor_unavailable") == ("waiting", checks == "success")


def merged_rows(checkpoints: Checkpoints) -> list[dict[str, Any]]:
    """The details of the `pr.auto_merge` audit rows `merged`, checked against their contract."""
    return [row[3] for row in audit_rows(checkpoints.outbox.desk, store.AUDIT) if row[3]["event"] == "merged"]


@pytest.mark.parametrize("held_by_the_hub", [True, False])
def test_every_merge_writes_its_merged_audit_row(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, held_by_the_hub: bool
) -> None:
    """A finished head - both reviews clean on it, a check that ran and passed - holds every condition; the `merged`
    outcome a device reports of the attempt a hub before WP-29a ordered it writes exactly one row `merged` naming the
    attempt, also when the hub's state no longer
    holds the attempt when the outcome comes (`held_by_the_hub` false: the state moved on meanwhile, which develop
    answered by dropping the outcome without a row). A repeated report of the merge writes none twice."""
    ready(checkpoints)
    second = ("clear", review_comment(device.HEAD, 0, user=device.REVIEWER_ID))
    found = device_facts(monkeypatch, second=second, runs=APP_CHECKS, merge_runs=[device.run("test")])
    assert (found["review1"], found["review2"], found["checks"]) == ("clean", "clean", "success")
    [answer] = decided(checkpoints, merge_item(found))
    # every condition holds: the hub orders no device (WP-29a); the attempt a hub before it ordered a device
    assert (answer["state"], answer["reason"], answer["attempt"]) == ("waiting", "executor_unavailable", None)
    attempt = device_attempt(checkpoints, TAG, facts_key=str(found["facts_key"]))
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
    assert [event for event, _reason, _code in events(checkpoints)] == ["waiting", "merged"]
    # the hub knows the attempt from the link's own row (`ordered`), not from a read of the audit (ADR-1191 section 6)
    desk = checkpoints.outbox.desk
    assert desk.rows("SELECT state, attempt, ordered::text FROM hub.auto_merge_state") == [
        ("merged", None, attempt["id"])
    ]


@pytest.mark.parametrize("review2", ["waived", "missing", "defects"])
def test_a_head_without_a_clean_review_2_is_never_told_finished(checkpoints: Checkpoints, review2: str) -> None:
    """The notices `merged`, `readied` and `waiting` say that no review holds the head: where Review 2 does not follow
    the merge the hub tells them only for a head whose Review 2 is `clean` (`store.finished_reviews`). `waived`, the
    word of an older runner for an opener of `one_review_authors`, is no clean Review 2 (ADR-1153): a red guard - a
    reason the hub tells, checked before Review 2 - is told for a head with both reviews clean, and for no other head;
    the head is never marked ready."""
    ready(checkpoints)
    red = {"guard": "failure", "review1": "clean", "red_checks": True}
    [held_head] = full(checkpoints, merge_item(test_decision.facts(**red, review2=review2)))
    assert (held_head["state"], held_head["reason"], held_head["tell"], held_head["ready"]) == (
        "waiting",
        "guard",
        None,
        None,
    )
    [clean] = full(
        checkpoints, merge_item(test_decision.facts(**red, review2="clean", head_key=test_decision.NEW_HEAD))
    )
    assert (clean["reason"], clean["tell"]["event"], clean["tell"]["reason"]) == ("guard", "waiting", "guard")


def test_a_merge_of_a_link_without_a_state_row_changes_nothing_and_tells_nothing(checkpoints: Checkpoints) -> None:
    """A `merged` outcome of a link the hub holds no state row of: the hub never ordered an attempt for it (`_merged`),
    so nothing is merged, audited or told - the link is decided on the hub's facts as any candidate (here none of its
    head yet: `not_read_yet`), and the answer's `tell` names only that reason, no merge."""
    ready(checkpoints)
    stranger = {"id": "01930005-0000-7000-8000-0000000000aa"}
    [answer] = full(checkpoints, merge_item(None, outcome(stranger, "merged")))
    assert (answer["state"], answer["reason"], answer["attempt"]) == ("waiting", "not_read_yet", None)
    assert answer["tell"] == {
        "event": "waiting",
        "reason": "not_read_yet",
        "code": None,
        "head_key": None,
        "detail": {},
    }
    assert merged_rows(checkpoints) == []
    assert [event for event, _reason, _code in events(checkpoints)] == ["waiting"]
