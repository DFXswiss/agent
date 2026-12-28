"""U-HUB-operations (ADR-3800, rule E-76): check H4d of `POST /v1/device/operations` - the hub decides from the facts of
the run the device names (`rerun_target`) which run beside those of the task's own pull requests a session re-runs: any
branch of the repository itself, no fork, no release to production, and nothing in a repository the hub coordinates.
Every refusal answers its reason, also on a repetition. The decision is at most one probe of `hub.core_repo`
(ADR-1191)."""

from __future__ import annotations

import time
from typing import Any

import pytest

from agent_hub.operations import rerun
from agent_hub.operations.device_state import API
from agent_hub.operations.rerun import RerunFacts
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.operations.support import NO_IDENTITY, Ops
from tests.platform.hub.operations.test_pullpage import REPO, TYPED, seed
from tests.platform.hub.orgs.support import new_id

OUTSIDE = "Invented-Org/Not-Listed"
BY_FILE = ("workflow_dispatch", "workflow_run", "repository_dispatch", "schedule", "pull_request")
"""Events whose run the name of its workflow file judges: every one but `push`."""


def facts(**changes: Any) -> dict[str, Any]:
    """The measured case: a push on `develop` whose workflow file is named `release.yml`."""
    found: dict[str, Any] = {
        "repo": OUTSIDE,
        "own": False,
        "fork": False,
        "event": "push",
        "branch": "develop",
        "tag": False,
        "workflow": "release.yml",
    }
    return found | changes


def decide(ops: Ops, named: dict[str, Any] | None) -> tuple[dict[str, Any], dict[str, Any]]:
    _task, session = ops.session()
    body = ops.request(session, rerun.TYPE, rerun_target=named)
    response = ops.register(body)
    assert response.status_code == 200, response.text
    return body, dict(response.json())


def test_the_hub_takes_the_facts_from_limits_api_20() -> None:
    assert API >= 20  # the runner names `rerun_target` only to a hub with `limits.api` 20 or more


@pytest.mark.parametrize(
    "named",
    [
        None,  # a runner before the field refused every other run itself
        facts(),
        facts(workflow="deploy-prd.yml"),  # a push run is judged by its branch
        facts(workflow=None),
        facts(branch="feature/x"),
        *(facts(event=event, workflow="tests.yml") for event in BY_FILE),
        facts(branch="feature/x", event="workflow_run", workflow="tests.yml"),
        # the task's own run passes as before, whatever it is
        facts(own=True, fork=True, event=None, branch=None, tag=None, workflow=None),
        facts(own=True, repo=TYPED),
    ],
)
def test_a_run_the_platform_does_not_hold_is_accepted(ops: Ops, named: dict[str, Any] | None) -> None:
    seed(ops)
    body, answer = decide(ops, named)
    assert answer == {"state": "accepted"}
    assert ops.register(body).json() == {"state": "accepted", "replayed": True}


REFUSED = [
    (facts(fork=True), "fork"),
    (facts(event="release"), "release_event"),
    (facts(event="deployment"), "release_event"),
    (facts(event="deployment_status"), "release_event"),
    (facts(tag=True, branch="v1.0.0"), "tag"),
    (facts(event=None), "unknown"),
    (facts(branch=None), "unknown"),
    (facts(tag=None), "unknown"),
    *((facts(event=event, workflow=None), "unknown") for event in BY_FILE),
    (facts(branch="main"), "release_branch"),
    (facts(branch="Master"), "release_branch"),
    (facts(branch="staging", event="pull_request"), "release_branch"),
    *((facts(branch=branch), "release_branch") for branch in ("production", "prod", "PRD", "release/1.2", "deploy/eu")),
    (facts(branch="production", workflow="tests.yml"), "release_branch"),
    *((facts(event=event), "release_workflow") for event in BY_FILE),
    *((facts(event=event, workflow="Deploy-PRD.yaml"), "release_workflow") for event in BY_FILE),
    (facts(repo=TYPED, workflow="tests.yml"), "coordinated"),
]


@pytest.mark.parametrize(("named", "reason"), REFUSED)
def test_a_run_the_platform_holds_is_rejected_with_its_reason(ops: Ops, named: dict[str, Any], reason: str) -> None:
    seed(ops)
    body, answer = decide(ops, named)
    refused = {"state": "rejected", "error_code": "rights_denied", "rerun_target": {"refused": reason}}
    assert answer == refused
    operation = str(body["operation_id"])
    assert ops.operation(operation)[:2] == ("rejected", "rights_denied")
    (audit,) = ops.audit(operation)
    assert audit[:2] == ("operation.rejected", "rejected")
    assert audit[4] == {
        "type": rerun.TYPE,
        "error_code": "rights_denied",
        "duplicate_of": None,
        "local_check": "passed",
        **NO_IDENTITY,
    }
    contracts_registry().validate("audit/operation.rejected.json", audit[4])
    assert ops.register(body).json() == {**refused, "replayed": True}


@pytest.mark.parametrize("branch", ["develop", "feature/x", "main", "production", "v1.0.0", None])
@pytest.mark.parametrize("tag", [True, False, None])
def test_a_release_after_another_run_is_refused_whatever_branch_github_names(
    ops: Ops, branch: str | None, tag: bool | None
) -> None:
    """GitHub names the default branch or that of the triggering run as the branch of a `workflow_run` run."""
    named = RerunFacts.model_validate(facts(event="workflow_run", workflow="deploy-prd.yml", branch=branch, tag=tag))
    with ops.hub.pool.connection() as connection:
        reason = rerun.decide(connection, rerun.TYPE, named, org=ops.desk.org)
    assert reason in {"tag", "unknown", "release_branch", "release_workflow"}
    if branch in ("develop", "feature/x") and tag is False:
        assert reason == "release_workflow"


def test_every_reason_is_one_of_the_contract() -> None:
    assert {reason for _named, reason in REFUSED} == set(rerun.REASONS)


@pytest.mark.parametrize("case", ["uncoordinated", "unlisted", "foreign"])
def test_only_a_coordinated_repository_of_the_organization_holds_the_run(ops: Ops, case: str) -> None:
    seed(ops, coordinated=case != "uncoordinated", listed=case != "unlisted")
    named = RerunFacts.model_validate(facts(repo=REPO))
    with ops.hub.pool.connection() as connection:
        org = new_id() if case == "foreign" else ops.desk.org
        assert rerun.decide(connection, rerun.TYPE, named, org=org) is None, case


def test_a_repetition_names_no_reason_once_the_facts_would_pass(ops: Ops) -> None:
    """The stored refusal stands; the repository left the hub's list in between, so the reason is not true any more."""
    seed(ops)
    body, answer = decide(ops, facts(repo=TYPED))
    assert answer["rerun_target"] == {"refused": "coordinated"}
    ops.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE full_name = %s", REPO)
    assert ops.register(body).json() == {"state": "rejected", "error_code": "rights_denied", "replayed": True}


@pytest.mark.parametrize(
    ("op_type", "named", "pointer"),
    [
        ("github.comment", facts(), "/rerun_target"),
        (rerun.TYPE, facts(event="Push!"), "/rerun_target/event"),
        (rerun.TYPE, facts(repo="no-owner"), "/rerun_target/repo"),
    ],
)
def test_another_type_or_form_is_refused(ops: Ops, op_type: str, named: dict[str, Any], pointer: str) -> None:
    _task, session = ops.session()
    body = ops.request(session, op_type, rerun_target=named)
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == {"pointers": [pointer]}


def test_a_refusal_the_device_decided_names_no_facts(ops: Ops) -> None:
    _task, session = ops.session()
    named = {"local_check": "rejected", "error_code": "rights_denied"}
    body = ops.request(session, rerun.TYPE, rerun_target=facts(), **named)  # type: ignore[arg-type]
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert response.status_code == 400
    assert response.json()["detail"] == {"pointers": ["/rerun_target"]}


@pytest.mark.timing
def test_the_one_statement_stays_below_100_ms_in_every_run(ops: Ops) -> None:
    """ADR-1191: the probe of `hub.core_repo` with 2,000 listed repositories in the organization; every single decision
    is timed, for a coordinated repository and for one outside the list."""
    with ops.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private,"
            " coordinated) SELECT gen_random_uuid(), %s, 'invented-org/repo-' || n, now(), 'ok', 60, false, true"
            " FROM generate_series(1, 2000) AS n",
            (ops.desk.org,),
        )
        connection.execute("ANALYZE hub.core_repo")
    seed(ops)
    for repo, reason in ((REPO, "coordinated"), (OUTSIDE, None)):
        named = RerunFacts.model_validate(facts(repo=repo))
        times: list[float] = []
        with ops.hub.pool.connection() as connection:
            for _ in range(100):
                started = time.perf_counter()
                assert rerun.decide(connection, rerun.TYPE, named, org=ops.desk.org) == reason
                times.append((time.perf_counter() - started) * 1000)
        print(f"rerun.decide {repo}: max {max(times):.2f} ms of {len(times)}")
        assert max(times) < 100, (repo, times)
