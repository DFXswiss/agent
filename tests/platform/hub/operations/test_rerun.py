"""U-HUB-operations (ADR-3800, rule E-76): check H4d of `POST /v1/device/operations` - the hub decides from the facts of
the run the device names (`rerun_target`) and the deliveries it keeps which run beside those of the task's own pull
requests a session re-runs: any branch of the repository itself, no fork, no tag, no release to production, and nothing
in a repository the hub coordinates. Every refusal answers its reason, also on a repetition. The decision is at most
six statements, each by an index (ADR-1191). Which branches release is the organization's setting (amendment of
2026-12-29, `tests/platform/hub/workflowruns/test_release_branches.py`); what proves a branch is
`agent_hub.workflowruns.origin` (`tests/platform/hub/workflowruns/test_origin.py`)."""

from __future__ import annotations

import json
import time
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.device.features import RERUN_HEAVY
from agent_hub.http import maximum, timing
from agent_hub.operations import rerun
from agent_hub.operations.device_state import API
from agent_hub.operations.rerun import RerunFacts
from agent_hub.workflowruns import origin, releasebranches
from tests.platform.hub.conftest import HubDatabase, contracts_registry
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.operations.support import NO_IDENTITY, Ops
from tests.platform.hub.operations.test_pullpage import REPO, TYPED, seed
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.quiet import quiet

OUTSIDE = "Invented-Org/Not-Listed"
BY_FILE = ("workflow_dispatch", "workflow_run", "repository_dispatch", "schedule", "pull_request")
"""Events whose run the name of its workflow file judges: every one but `push`."""
RUN, TAGGED, BESIDE, UNSEEN = 9001, 9002, 9003, 9004
"""Push runs: on `develop` and on `feature/x` (`BESIDE`), of the tag `v1.0.0`, and one the hub does not keep."""
GITHUB = 4713
HEAD = "d" * 40


def facts(**changes: Any) -> dict[str, Any]:
    """The measured case: a push on `develop` whose workflow file is named `release.yml`."""
    found: dict[str, Any] = {
        "repo": OUTSIDE,
        "run_id": RUN,
        "own": False,
        "fork": False,
        "event": "push",
        "branch": "develop",
        "workflow": "release.yml",
    }
    return found | changes


def delivered(ops: Ops) -> None:
    """What the hub keeps of GitHub's deliveries of `OUTSIDE`, whose default branch is `develop`: the runs above and the
    push that started each; and that GitHub's list of the deliveries was compared after them, without a gap."""
    now, name = ops.hub.clock(), OUTSIDE.lower()
    owner = name.partition("/")[0]
    ops.desk.execute(
        "INSERT INTO hub.gh_hook_health (hook, kind, created_at, updated_at, compared_at, first_floor)"
        " VALUES ('app:1', 'app', %s, %s, %s, %s)",
        now,
        now,
        now + origin.LISTED,
        now - timedelta(days=1),
    )
    ops.desk.execute(
        "INSERT INTO hub.gh_repo (id, owner, owner_id, owner_login, full_name, private, fork, archived, default_ref,"
        " fact_digest, seq, as_of, written_at, source) VALUES (%s, %s, 70, %s, %s, false, false, false, 'develop',"
        " sha256('a'), 1, %s, %s, 'delivery')",
        GITHUB,
        owner,
        owner,
        name,
        now,
        now,
    )
    pushed = ((RUN, "develop", "heads"), (TAGGED, "v1.0.0", "tags"), (BESIDE, "feature/x", "heads"))
    for run, branch, kind in pushed:
        ops.desk.execute(
            "INSERT INTO hub.gh_workflow_run (id, owner, repository_id, head_sha, attempt, status, conclusion, event,"
            " linked_numbers, created_at, head_branch, head_repository_id, fact_digest, as_of, written_at, source)"
            " VALUES (%s, %s, %s, %s, 1, 'completed', 'failure', 'push', '{}', %s, %s, %s, sha256('a'), %s, %s,"
            " 'read')",
            run,
            owner,
            GITHUB,
            HEAD,
            now,
            branch,
            GITHUB,
            now,
            now,
        )
        body = json.dumps({"ref": f"refs/{kind}/{branch}", "before": "0" * 40, "after": HEAD}).encode()
        ops.desk.execute(
            "INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, owner, repository, headers, body,"
            " size, digest, received_at) VALUES (%s, gen_random_uuid()::text, gen_random_uuid(), 'push', %s, %s, '{}',"
            " %s, %s, sha256('a'), %s)",
            run,
            owner,
            name,
            body,
            len(body),
            now - timedelta(seconds=2),
        )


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
        facts(branch="feature/x", run_id=BESIDE),
        *(facts(event=event, workflow="tests.yml") for event in BY_FILE if event != "workflow_dispatch"),
        # its pull request proves the branch, whatever the hub keeps
        facts(event="pull_request", branch="feature/y", workflow="tests.yml", run_id=UNSEEN, repo="other/any"),
        # the task's own run passes as before, whatever it is
        facts(own=True, fork=True, event=None, branch=None, workflow=None, run_id=UNSEEN),
        facts(own=True, repo=TYPED),
    ],
)
def test_a_run_the_platform_does_not_hold_is_accepted(ops: Ops, named: dict[str, Any] | None) -> None:
    seed(ops)
    delivered(ops)
    body, answer = decide(ops, named)
    assert answer == {"state": "accepted"}
    assert ops.register(body).json() == {"state": "accepted", "replayed": True}


REFUSED = [
    (facts(fork=True), "fork"),
    (facts(event="release"), "release_event"),
    (facts(event="deployment"), "release_event"),
    (facts(event="deployment_status"), "release_event"),
    (facts(branch="v1.0.0", run_id=TAGGED), "tag"),
    (facts(event=None), "unknown"),
    (facts(branch=None), "unknown"),
    (facts(run_id=UNSEEN), "unknown"),  # nothing the hub keeps tells what started it
    (facts(run_id=BESIDE), "unknown"),  # the hub keeps it on another branch
    (facts(repo="other/any"), "unknown"),
    (facts(event="workflow_run", branch="v1.0.0", workflow="tests.yml"), "unknown"),  # not the default branch
    *((facts(event=event, workflow="tests.yml"), "unknown") for event in ("workflow_dispatch", "create")),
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
    delivered(ops)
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
def test_a_release_after_another_run_is_refused_whatever_branch_github_names(ops: Ops, branch: str | None) -> None:
    delivered(ops)
    named = RerunFacts.model_validate(facts(event="workflow_run", workflow="deploy-prd.yml", branch=branch))
    with ops.hub.pool.connection() as connection:
        reason = rerun.decide(connection, rerun.TYPE, named, org=ops.desk.org)
    expected = {None: "unknown", "main": "release_branch", "production": "release_branch"}
    assert reason == expected.get(branch, "release_workflow")


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        (["main", "master", "staging", "trunk"], {"trunk": "release_branch", "main": "release_branch"}),
        (["main", "staging"], {"master": None, "Staging": "release_branch", "production": "release_branch"}),
        ([], {"main": None, "trunk": None, "release/1.2": "release_branch", "prod": "release_branch"}),
        (None, {"main": "release_branch", "trunk": "release_branch", "develop": "release_branch"}),
    ],
)
def test_the_release_branches_are_the_setting_of_the_organization(
    ops: Ops, migrated_db: HubDatabase, names: list[str] | None, expected: dict[str, str | None]
) -> None:
    """Amendment of 2026-12-29: the names an admin set hold, in any case, and no name of the code beside them but the
    words of the hard deny; without a row every branch is held. Red on the old state: a constant named three."""
    if names is None:  # no right of the writer deletes a row
        with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
            owner.execute("DELETE FROM hub.org_release_branches WHERE org_id = %s", (ops.desk.org,))
    else:
        ops.desk.execute("UPDATE hub.org_release_branches SET branches = %s WHERE org_id = %s", names, ops.desk.org)
    with ops.hub.pool.connection() as connection:
        found = {}
        for branch in expected:
            named = RerunFacts.model_validate(facts(event="pull_request", branch=branch, workflow="tests.yml"))
            found[branch] = rerun.decide(connection, rerun.TYPE, named, org=ops.desk.org)
    assert found == expected


def test_the_list_of_another_organization_holds_nothing_here(ops: Ops) -> None:
    ops.desk.execute(
        "INSERT INTO hub.org_release_branches (org_id, branches, set_at) VALUES (%s, %s, now())", new_id(), ["trunk"]
    )
    _body, answer = decide(ops, facts(event="pull_request", branch="trunk", workflow="tests.yml"))
    assert answer == {"state": "accepted"}


def test_every_reason_is_one_of_the_contract() -> None:
    assert {reason for _named, reason in REFUSED} | {rerun.HEAVY_WORKFLOW} == set(rerun.REASONS)


HEAVY_RUNS = [
    facts(repo="DFXswiss/app", own=True, event="workflow_dispatch", branch="feature/x", workflow="visual-update.yml"),
    facts(repo="dfxswiss/APP", branch="staging", workflow="visual.yml", run_id=UNSEEN),
    facts(repo="DFXswiss/wallet-api", own=True, event="pull_request", branch="main", workflow="wallet-api-heavy.yml"),
    facts(repo="DFXswiss/agent", fork=True, event=None, branch=None, workflow="test.yml"),
]


@pytest.mark.parametrize("named", HEAVY_RUNS)
def test_a_heavy_run_is_refused_also_of_the_task_s_own_pull_request(ops: Ops, named: dict[str, Any]) -> None:
    """ADR-3800, amendment of 2026-12-31. A device that announced `rerun.heavy` reads the reason, an older one, whose
    parser takes no reason it does not know, the same refusal without it; both also on a repetition."""
    refused = {"state": "rejected", "error_code": "rights_denied"}
    body, answer = decide(ops, named)
    assert answer == refused
    assert ops.register(body).json() == {**refused, "replayed": True}
    ops.desk.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", RERUN_HEAVY, ops.device.id
    )
    body, answer = decide(ops, named)
    assert answer == {**refused, "rerun_target": {"refused": "heavy_workflow"}}
    assert ops.register(body).json() == {**answer, "replayed": True}


def test_a_light_run_of_the_task_s_own_pull_request_is_accepted(ops: Ops) -> None:
    """The light check of the app, and one that has the name of another repository's heavy workflow."""
    for repo, workflow in (("DFXswiss/app", "pr.yml"), ("DFXswiss/front-api", "test.yml")):
        _body, answer = decide(ops, facts(repo=repo, own=True, workflow=workflow))
        assert answer == {"state": "accepted"}, repo


@pytest.mark.parametrize("case", ["uncoordinated", "unlisted", "foreign"])
def test_only_a_coordinated_repository_of_the_organization_holds_the_run(ops: Ops, case: str) -> None:
    seed(ops, coordinated=case != "uncoordinated", listed=case != "unlisted")
    named = RerunFacts.model_validate(facts(repo=REPO, event="pull_request", workflow="tests.yml"))
    with ops.hub.pool.connection() as connection:
        org = ops.desk.org
        if case == "foreign":
            org = new_id()
            connection.execute("INSERT INTO hub.org_release_branches (org_id, set_at) VALUES (%s, now())", (org,))
        assert rerun.decide(connection, rerun.TYPE, named, org=org) is None, case


def test_a_repetition_names_no_reason_once_the_run_would_pass(ops: Ops) -> None:
    """The stored refusal stands; the repository left the hub's list in between, so the reason is not true any more."""
    seed(ops)
    body, answer = decide(ops, facts(repo=TYPED, event="pull_request", workflow="tests.yml"))
    assert answer["rerun_target"] == {"refused": "coordinated"}
    ops.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE full_name = %s", REPO)
    assert ops.register(body).json() == {"state": "rejected", "error_code": "rights_denied", "replayed": True}


@pytest.mark.parametrize(
    ("op_type", "named", "pointer"),
    [
        ("github.comment", facts(), "/rerun_target"),
        (rerun.TYPE, facts(event="Push!"), "/rerun_target/event"),
        (rerun.TYPE, facts(repo="no-owner"), "/rerun_target/repo"),
        (rerun.TYPE, facts(run_id=0), "/rerun_target/run_id"),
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


DELIVERIES, RUNS, REPOSITORIES, GAPS = 60_000, 100_000, 2_000, 100_000
ORGANIZATIONS = 50_000
"""The organizations with their release branches beside the one of the run."""
NEAR = 2_400
"""The deliveries around the run: half more than arrive in 15 minutes at the measured peak."""


def volume(ops: Ops, database: HubDatabase) -> None:
    """The deliveries, runs and repositories of a served hub: `NEAR` deliveries in the ten minutes before the run, every
    20th a push of the run's repository with a body of 20 kB. And `GAPS` deliveries the hub once missed, at other times,
    each kind a quarter: of the repository or of none, a push or of no named event."""
    name = OUTSIDE.lower()
    values = {"now": ops.hub.clock(), "org": ops.desk.org, "name": name, "owner": name.partition("/")[0]}
    values |= {"near": NEAR, "deliveries": DELIVERIES, "runs": RUNS, "repositories": REPOSITORIES, "github": GITHUB}
    values |= {"gaps": GAPS, "organizations": ORGANIZATIONS}
    with database.connect(database.owner_role, autocommit=True) as connection:
        connection.execute(
            "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private,"
            " coordinated) SELECT gen_random_uuid(), %(org)s, 'invented-org/repo-' || n, now(), 'ok', 60, false, true"
            " FROM generate_series(1, %(repositories)s) AS n",
            values,
        )
        connection.execute(
            "INSERT INTO hub.gh_repo (id, owner, owner_id, owner_login, full_name, private, fork, archived,"
            " default_ref, fact_digest, seq, as_of, written_at, source) SELECT 700000 + n, %(owner)s, 70, %(owner)s,"
            " %(owner)s || '/repo-' || n, false, false, false, 'develop', sha256('a'), 1, %(now)s, %(now)s, 'delivery'"
            " FROM generate_series(1, %(repositories)s) AS n",
            values,
        )
        connection.execute(
            "INSERT INTO hub.gh_workflow_run (id, owner, repository_id, head_sha, attempt, status, conclusion, event,"
            " linked_numbers, created_at, head_branch, head_repository_id, fact_digest, as_of, written_at, source)"
            " SELECT 1000000 + n, %(owner)s, %(github)s, lpad(to_hex(n), 40, '0'), 1, 'completed', 'failure', 'push',"
            " '{}', %(now)s, 'develop', %(github)s, sha256('a'), %(now)s, %(now)s, 'read'"
            " FROM generate_series(1, %(runs)s) AS n",
            values,
        )
        connection.execute(
            "INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, owner, repository, headers, body,"
            " size, digest, received_at) SELECT 100000 + n, 'volume-' || n, gen_random_uuid(),"
            " CASE WHEN n %% 20 = 1 THEN 'push' ELSE 'check_run' END, %(owner)s, %(name)s, '{}', b.body,"
            " octet_length(b.body), sha256('a'), CASE WHEN n <= %(near)s THEN %(now)s - n * interval '0.2 seconds'"
            " ELSE %(now)s - interval '1 hour' - n * interval '1 second' END"
            " FROM generate_series(1, %(deliveries)s) AS n, LATERAL (SELECT convert_to(CASE WHEN n %% 20 = 1 THEN"
            ' \'{"ref":"refs/heads/branch-\' || n || \'","before":"\' || repeat(\'0\', 40) || \'","after":"\''
            " || repeat('e', 40) || '\",\"text\":\"' || CASE WHEN n <= %(near)s THEN (SELECT"
            " string_agg(md5((n * k)::text), '') FROM generate_series(1, 625) k) ELSE '' END"
            " || '\"}' ELSE '{}' END, 'UTF8')) AS b (body)",
            values,
        )
        connection.execute(
            "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,"
            " closed_at, closed_by, repository_id) SELECT 'app:1', 'gap-' || n, CASE WHEN n %% 2 = 0 THEN 'push' END,"
            " 500, 'failed', t.at, t.at, t.at, 'stored', CASE WHEN n %% 4 < 2 THEN %(github)s END"
            " FROM generate_series(1, %(gaps)s) AS n,"
            " LATERAL (SELECT %(now)s - interval '1 hour' - n * interval '1 second' AS at) AS t",
            values,
        )
        connection.execute(
            "INSERT INTO hub.org_release_branches (org_id, set_at) SELECT gen_random_uuid(), %(now)s"
            " FROM generate_series(1, %(organizations)s)",
            values,
        )
    mirror = ("hub.gh_repo", "hub.gh_workflow_run", "hub.github_delivery_raw")
    quiet(database, "hub.core_repo", *mirror, "hub.gh_delivery_gap", "hub.gh_hook_health", "hub.org_release_branches")


@pytest.mark.timing
def test_every_statement_stays_below_the_maximum_in_every_run(ops: Ops, migrated_db: HubDatabase) -> None:
    """ADR-1191: the whole decision at the volume of a served hub, 100 times for a coordinated repository, a branch's
    run, a tag's and an unknown one, every single one below the maximum; each statement of the proof goes by an index,
    but for the few rows of the webhooks."""
    seed(ops)
    delivered(ops)
    volume(ops, migrated_db)
    cases = {
        "coordinated": facts(repo=REPO),
        "tag": facts(branch="v1.0.0", run_id=TAGGED),
        "unknown": facts(run_id=UNSEEN),
        None: facts(),
    }
    since = ops.hub.clock()
    values = {"repo": OUTSIDE.lower(), "owner": OUTSIDE.lower().partition("/")[0], "github": GITHUB, "run": RUN}
    values |= {"branch": "develop", "since": since - origin.BEFORE, "until": since + origin.AFTER}
    values |= {"look": origin.LOOK, "most": origin.MOST + 1, "head": origin.HEAD, "listed": since + origin.LISTED}
    values |= {"org": ops.desk.org}
    names = ("REPOSITORY", "PUSH_RUN", "PUSHES", "COMPLETE")
    statements = {name: getattr(origin, name) for name in names} | {"BRANCHES": releasebranches.READ}
    over: dict[str, float] = {}
    with ops.hub.pool.connection() as connection:
        for name, sql in statements.items():
            plan = "\n".join(str(row[0]) for row in connection.execute("EXPLAIN " + sql, values).fetchall())
            assert "Seq Scan" not in plan.replace("Seq Scan on gh_hook_health", ""), (name, plan)
            assert plan.count("gh_delivery_gap_push") == (4 if name == "COMPLETE" else 0), (name, plan)
            over[name] = _longest(lambda sql=sql: connection.execute(sql, values).fetchall())
        for reason, named in cases.items():
            found = RerunFacts.model_validate(named)

            def decided(found: RerunFacts = found, reason: str | None = reason) -> None:
                assert rerun.decide(connection, rerun.TYPE, found, org=ops.desk.org) == reason

            over[f"decide {reason}"] = _longest(decided)
    print("ms max", {name: round(value, 2) for name, value in over.items()})
    assert max(over.values()) < maximum.DEFAULT_MS, over


ROUTE = "POST /v1/device/operations"
ROUNDS = 20


@pytest.mark.timing
def test_every_registration_of_a_re_run_stays_below_the_maximum(
    ops: Ops, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191: the registration of a `github.rerun` with its facts at the volume of a served hub, `ROUNDS` times
    accepted, refused for each reason that reads the database, and repeated; every single request and every statement of
    the route, `COMPLETE` among them, holds the bound at the hub (`agent_hub.http.timing`)."""
    seed(ops)
    delivered(ops)
    volume(ops, migrated_db)
    _task, session = ops.session()
    cases = {
        "accepted": facts(),
        "coordinated": facts(repo=REPO),
        "tag": facts(branch="v1.0.0", run_id=TAGGED),
        "unknown": facts(run_id=UNSEEN),
    }

    def round_() -> None:
        for case, named in cases.items():
            body = ops.request(session, rerun.TYPE, rerun_target=named)
            expected: dict[str, Any] = {"state": "accepted"}
            if case != "accepted":
                expected = {"state": "rejected", "error_code": rerun.CODE, "rerun_target": {"refused": case}}
            assert ops.register(body).json() == expected, case
            assert ops.register(body).json() == {**expected, "replayed": True}, case

    round_()  # the warm-up, not measured
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    for _ in range(ROUNDS):
        round_()
    found = figures.snapshot()
    (route,) = [kept for kept in found.routes if f"{kept.method} {kept.route}" == ROUTE]
    statements = sorted((kept for kept in found.statements if kept.owner == ROUTE), key=lambda kept: -kept.largest)
    (complete,) = [kept for kept in statements if kept.shape == timing.shape_of(origin.COMPLETE)]
    print(f"{ROUTE} (github.rerun): {route.count} requests, ms max {route.largest * 1000:.1f}")
    print(f"COMPLETE: {complete.count} times, ms max {complete.largest * 1000:.2f}")
    for kept in statements[:5]:
        print(f"statement ms max {kept.largest * 1000:.2f} x{kept.count}: {kept.shape.text[:150]}")
    assert found.failures == 0
    assert route.count == ROUNDS * len(cases) * 2
    assert route.largest < maximum.of_seconds(ROUTE), route
    assert statements[0].largest < maximum.DEFAULT_SECONDS, statements[0]


def _longest(call: Any) -> float:
    """The longest of 100 calls, in ms."""
    times = []
    for _ in range(100):
        started = time.perf_counter()
        call()
        times.append((time.perf_counter() - started) * 1000)
    return max(times)
