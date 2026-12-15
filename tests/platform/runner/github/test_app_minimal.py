"""U-RUN-github (ADR-681 section 2): every permission a company account's App token is minted with is needed. For each
`github.*` type, each parameter variant (a brief pull request, a pull request's body, an A38 review comment), each gate
of `github.merge`, the keeper's merge and each background reader, its real path runs through the GitHub double -
which refuses an installation token every route its permissions do not cover, as GitHub's "Permissions required for
GitHub Apps" lists them - once with each single permission of its set left out, which must fail, and once with the
whole set, which must succeed. `metadata` is not left out: GitHub grants it to every installation token, and a token
without repository holds it alone.

The App's installation grants every permission the table names, so nothing is narrowed by the installation.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_cli.a38_review import REVIEW_BEGIN, REVIEW_END, render_review_record
from agent_doubles.github.repos import CheckRun, CommitStatus, Review, WorkflowJob, WorkflowRun, WorkflowStep
from agent_runner.github import app, issues, keeper, merge_base, migration_numbers, ops, pulls, push
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.queries import device_api

from ..credentials.identity_kit import ORG_A, choose, operation_of
from ..credentials.kit import ALICE
from ..operations.kit import TASK, WG
from .comment_texts import FIRST_RUN, SECOND_RUN, example
from .conftest import REPO
from .run10_kit import R10, hub_links, run10
from .run10_kit import world as run10_world
from .test_a38_models import OPUS, real, record
from .test_app_pipeline import Kit, app_world
from .test_app_refs import WORKFLOW, agent_ci_green, gated, with_app, with_base_checks
from .test_keeper import IDS, MINE, OWN_ID, guest, item, ready
from .test_merge import REVIEW as REVIEW_PROFILE
from .test_merge import profiles, verdict, with_reviews
from .test_merge_base import advance, repo
from .test_merge_base import world as keeper_base
from .test_workflow_dispatch import allow

GRANTS = {"checks": "read", "statuses": "read", "workflows": "write", "actions": "write"}
"""Granted on top of the double's default installation permissions (contents, issues, pull requests write)."""
MIGRATE = "octo-org/migrate"
DROPPED: list[str] = []
"""The permission the next minted tokens leave out (`dropping`)."""


@pytest.fixture(autouse=True)
def dropping(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """`app.wanted` without the permission named in `DROPPED`: every token minted meanwhile lacks it."""
    real = app.wanted

    def wanted(op_type: str | None, extra: frozenset[str] = frozenset(), reads: frozenset[str] = frozenset()) -> Any:
        found = real(op_type, extra, reads)
        for name in DROPPED:
            found.pop(name, None)
        return found

    monkeypatch.setattr(app, "wanted", wanted)
    yield
    DROPPED.clear()


def needed(
    op_type: str, params: dict[str, Any], gates: frozenset[str] = frozenset(), extra: frozenset[str] = frozenset()
) -> list[str]:
    """The permissions of the type's tokens (`app.WANTED`, what the parameters and the gates add to read, what the
    parameters add to write and a ref move that brings a workflow change widens them by: `extra`), `metadata`
    aside."""
    found = app.wanted(op_type, extra | app.writes_of(op_type, params), reads=app.reads_of(op_type, params) | gates)
    return sorted(name for name in found if name != "metadata")


def world_with(*extra: str) -> dict[str, Any]:
    """The RUN-10 world with the App installed for `hello` (and `extra`), granted `GRANTS`."""
    data = app_world(GRANTS)
    data["installations"][-1]["repositories"].extend(extra)
    return data


def done(op: Any, holds: Callable[[dict[str, Any]], bool]) -> bool:
    """The operation did what it is for: it succeeded, and its answer holds what it was asked (`holds`)."""
    return op.state == "succeeded" and op.result is not None and holds(op.result)


def refusals(r: R10, since: int) -> list[str]:
    """The requests the double refused (`403`) since record `since` - also those the path passes over (a brief answer
    without its checks, the A38 guard's file listing)."""
    records = r.github.double.journal.records()[since:]
    return [f"{record['method']} {record['path']}" for record in records if record.get("status") == 403]


async def exact(
    r: R10,
    sid: str,
    company: str,
    op_type: str,
    params: dict[str, Any],
    *,
    gates: frozenset[str] = frozenset(),
    extra: frozenset[str] = frozenset(),
    holds: Callable[[dict[str, Any]], bool] = lambda _result: True,
) -> dict[str, Any]:
    """Without each permission of its set, one at a time, the operation fails or GitHub refuses a request of its path;
    with the whole set it succeeds and GitHub refuses nothing (a brief pull request that goes without its checks has
    not done what it is for: `holds`). `extra`: what the move of a ref widens its token by (`workflows`)."""
    named = {**params, "github_identity": company}
    key = [op_type, params, sorted(extra)]
    variant = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:16]
    for name in needed(op_type, params, gates, extra):
        DROPPED[:] = [name]
        since = len(r.github.double.journal.records())
        op = await r.run(sid, op_type, named, key=f"{variant}:without:{name}")
        assert not done(op, holds) or refusals(r, since), (op_type, params, name, "is not needed")
    DROPPED.clear()
    since = len(r.github.double.journal.records())
    op = await r.run(sid, op_type, named, key=f"{variant}:exact")
    assert done(op, holds), (op_type, params, op.answer)
    assert not refusals(r, since), (op_type, params, refusals(r, since))  # nothing missing either
    assert op.result is not None
    result: dict[str, Any] = op.result
    return result


async def either(r: R10, sid: str, company: str, op_type: str, variants: list[dict[str, Any]]) -> None:
    """A type whose set serves numbers of two kinds (`app.EITHER`: an issue or a pull request): without each permission
    of the set at least one variant fails or GitHub refuses a request of its path, and with the whole set every variant
    succeeds and GitHub refuses nothing."""
    named = [{**params, "github_identity": company} for params in variants]
    sets = {tuple(needed(op_type, params)) for params in variants}
    assert len(sets) == 1, sets  # one set for every variant
    for name in sets.pop():
        DROPPED[:] = [name]
        failed = []
        for index, params in enumerate(named):
            since = len(r.github.double.journal.records())
            op = await r.run(sid, op_type, params, key=f"{op_type}:{index}:without:{name}")
            failed.append(not done(op, lambda _result: True) or bool(refusals(r, since)))
        assert any(failed), (op_type, name, "is not needed")
    DROPPED.clear()
    for index, params in enumerate(named):
        since = len(r.github.double.journal.records())
        op = await r.run(sid, op_type, params, key=f"{op_type}:{index}:exact")
        assert op.state == "succeeded", (op_type, params, op.answer)
        assert not refusals(r, since), (op_type, params, refusals(r, since))


async def no_issue_update_of_a_pull_request(r: R10, sid: str, company: str, params: dict[str, Any]) -> None:
    """`github.update_issue` refuses any field but `state` on a pull request's number before it writes
    (`issues.PULL_REQUEST`): GitHub refuses nothing and nothing is changed."""
    since = len(r.github.double.journal.records())
    on_pull = await r.run(sid, "github.update_issue", {**params, "github_identity": company})
    assert on_pull.state == "failed"
    assert issues.PULL_REQUEST in str(on_pull.answer)
    assert not refusals(r, since)
    assert not [record for record in r.github.double.journal.records()[since:] if record["method"] == "PATCH"]


async def drafts(r: R10, sid: str, company: str, pull: dict[str, Any]) -> None:
    """A draft change and back to ready for review: the GraphQL mutation also needs `contents: write`; Ready needs
    Review 1 and Review 2 of the head by the pull request's author (ADR-1298), whose reads need the comments."""
    drafted = await exact(r, sid, company, "github.update_pull_request", {**pull, "draft": True})
    assert drafted["draft"] is True
    world = r.github.double.world
    found = world.repo(*REPO.split("/"))
    head = str(found.refs["refs/heads/feature"])  # pull request #1: `feature` -> `main`
    for title in (FIRST_RUN, SECOND_RUN):
        world.add_comment(found, pull["number"], example(title, head), found.pulls[pull["number"]].user)
    readied = await exact(r, sid, company, "github.update_pull_request", {**pull, "draft": False})
    assert readied["draft"] is False


def na_review(*, head: str, earlier: str) -> str:
    """A first-run review whose lanes are `n_a` for a markdown-only rebase of the head reviewed at `earlier`."""
    evidence = f"markdown-only rebase, previously approved at {earlier}"
    lanes = [{"id": lane, "result": "n_a", "evidence": evidence} for lane in ("conformity-a", "logic-a")]
    payload = {"schema": "a38-review/v1", "head": head, "passes": 2, "defects": 0, "lanes": lanes}
    visible = (  # an `n_a` run names no model
        "EN:\nFirst review\nReady after 2 review passes.\nThe change is covered.\n\n"
        "DE:\nErster Review\nBereit nach 2 Review-Durchläufen.\nDie Änderung ist abgedeckt.\n\n"
    )
    return (
        visible
        + "<details>\n<summary>Details</summary>\n\n"
        + render_review_record(payload, rules_bound=False)
        + f"{REVIEW_BEGIN}\n```json\n{json.dumps(payload)}\n```\n{REVIEW_END}\n"
    )


# --- every type and parameter variant through the pipeline --------------------------------------------------


async def review_hub(_context: object, target: str) -> dict[str, object]:
    """The platform's record of the task's review subagent (KONZEPT E-80): the model the review record names."""
    task = target.rsplit("/", 1)[-1]
    sessions = [{"session_id": "01a26690-0000-7000-8000-000000000001", "depth": 1, "model_id": OPUS}]
    return {"task": {"task_id": task}, "sessions": sessions}


def test_every_type_needs_each_permission_of_its_set(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world_with())
    monkeypatch.setattr(device_api, "_get", review_hub)
    head = repo(github).refs["refs/heads/feature"]
    repo(github).check_runs.append(CheckRun(902, "ci", head, "completed", "success"))

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        sid = await kit.started()
        pull = {"repo": REPO, "number": 1}
        await exact(r, sid, company, "github.get_pull_request", pull)
        brief = {**pull, "brief": True}
        await exact(r, sid, company, "github.get_pull_request", brief, holds=lambda found: "checks" in found)
        await exact(r, sid, company, "github.list_pull_requests", {"repo": REPO})
        await exact(r, sid, company, "github.list_reviews", pull)
        await exact(r, sid, company, "github.list_commits", pull)
        await exact(r, sid, company, "github.get_checks", {"repo": REPO, "ref": "feature"})
        await exact(r, sid, company, "github.bundle", {"repo": REPO, "ref": "feature", "base": "main"})
        await exact(r, sid, company, "github.list_issues", {"repo": REPO})
        created = await exact(r, sid, company, "github.create_issue", {"repo": REPO, "title": "A bug"})
        # an issue's number needs `issues`, a pull request's `pull_requests`
        issue = {"repo": REPO, "number": created["number"]}
        await either(r, sid, company, "github.get_issue", [issue, pull])
        await no_issue_update_of_a_pull_request(r, sid, company, {**pull, "labels": ["ready"]})
        # a comment on an issue needs `issues: write`, on a pull request `pull_requests: write`
        on_issue = {"repo": REPO, "number": created["number"], "body": "Noted."}
        await either(r, sid, company, "github.comment", [{**pull, "body": "Done."}, on_issue])
        await exact(r, sid, company, "github.update_pull_request", {**pull, "title": "Change", "labels": ["ready"]})
        await exact(r, sid, company, "github.update_pull_request", {**pull, "body": "Closes #17."})
        await drafts(r, sid, company, pull)
        opened = {"repo": REPO, "head": "feature", "base": "main", "title": "Change", "body": "Closes #17."}
        await exact(r, sid, company, "github.create_pull_request", opened)  # #1 exists: found, not opened again
        # the branch writes: a new branch, a commit on it, its push, the merge of the base into the workspace
        await exact(r, sid, company, "github.create_branch", {"repo": REPO, "branch": "work", "from": "main"})
        await exact(r, sid, company, "github.checkout", {"repo": REPO, "ref": "work"})
        kit.change(sid)
        made = await exact(r, sid, company, "github.commit", {"repo": REPO, "branch": "work", "message": "Change."})
        params = {"repo": REPO, "branch": "work", "commit_sha": made["commit_sha"]}
        await exact(r, sid, company, "github.push", params)
        # an A38 review comment: the guard counts only the pull request's own author, here the App's bot
        mine = {"repo": REPO, "head": "work", "base": "main", "title": "Work", "body": "Closes #17."}
        number = (await exact(r, sid, company, "github.create_pull_request", mine))["number"]
        reviewed = made["commit_sha"]
        first = {"repo": REPO, "number": number, "body": record(real(OPUS), head=reviewed)}
        await exact(r, sid, company, "github.comment", first)
        # a markdown-only rebase reviewed `n_a`: counted only when the guard reads the pull request's files and finds it
        # markdown-only (`pull_requests`); without them it is refused as not markdown-only
        kit.change(sid)
        again = await exact(r, sid, company, "github.commit", {"repo": REPO, "branch": "work", "message": "Docs."})
        await exact(r, sid, company, "github.push", {**params, "commit_sha": again["commit_sha"]})
        body = na_review(head=again["commit_sha"], earlier=reviewed)
        await exact(r, sid, company, "github.comment", {"repo": REPO, "number": number, "body": body})
        await exact(r, sid, company, "github.checkout", {"repo": REPO, "ref": "feature"})
        await exact(r, sid, company, "github.merge_base", pull)
        # the state of an issue's number needs `issues: write`, of a pull request's `pull_requests: write` (last: it
        # closes pull request #1)
        await either(
            r, sid, company, "github.update_issue", [{**issue, "state": "closed"}, {**pull, "state": "closed"}]
        )
        assert repo(github).pulls[1].state == "closed"

    run10(store_dsn, github, tmp_path, body)


def test_the_actions_types_need_each_permission_of_their_set(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """`github.get_job_logs` reads the runs, jobs and logs with `actions` (for a pull request's head also
    `pull_requests`, for a ref's commit `contents`); `github.rerun` reads the run and the task's pull request and
    re-runs it with `actions: write` (ADR-552, ADR-681 section 2)."""
    github = start_github(world=world_with())
    head = repo(github).refs["refs/heads/feature"]
    steps = [WorkflowStep("Run tests", conclusion="failure")]
    job = WorkflowJob(7002, "tests", conclusion="failure", log="FAILED tests/test_a.py::test_a - boom\n", steps=steps)
    run = WorkflowRun(9001, "test", head, "feature", jobs=[WorkflowJob(7001, "lint"), job])
    repo(github).workflow_runs.append(run)

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        sid = await kit.started()

        def read(found: dict[str, Any]) -> bool:
            return [entry["id"] for entry in found["jobs"]] == [7002] and bool(found["jobs"][0].get("excerpts"))

        for source in ({"run_id": 9001}, {"number": 1}, {"ref": "feature"}):
            await exact(r, sid, company, "github.get_job_logs", {"repo": REPO, **source}, holds=read)
        # pull request #1 (feature) exists: found, and so a pull request of the task, whose run may be re-run
        opened = {"repo": REPO, "head": "feature", "base": "main", "title": "Change", "body": "Closes #17."}
        found = await r.run(sid, "github.create_pull_request", {**opened, "github_identity": company})
        assert found.state == "succeeded", found.answer
        assert needed("github.rerun", {"repo": REPO, "run_id": 9001}) == ["actions", "pull_requests"]
        await exact(r, sid, company, "github.rerun", {"repo": REPO, "run_id": 9001})
        assert run.run_attempt == 2

    run10(store_dsn, github, tmp_path, body)


def test_a_workflow_dispatch_needs_each_permission_of_its_set(
    store_dsn: str,
    start_github: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """`github.workflow_dispatch` reads the open pull requests of the branch (`pull_requests`; the hub decides which is
    the task's) and the workflow file on its head and on the default branch (`contents`; `feature` takes it unchanged
    from `main`) and starts the workflow with `actions: write` (ADR-1259, ADR-681 section 2)."""
    allow(monkeypatch, tmp_path_factory.mktemp("contract"), {REPO: frozenset({"visual-update.yml"})})
    data = world_with()
    main = next(branch for branch in data["repositories"][0]["branches"] if branch["name"] == "main")
    main["commits"].append({"files": {".github/workflows/visual-update.yml": "on:\n  workflow_dispatch:\n"}})
    github = start_github(world=data)

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        sid = await kit.started()
        opened = {"repo": REPO, "head": "feature", "base": "main", "title": "Change", "body": "Closes #17."}
        found = await r.run(sid, "github.create_pull_request", {**opened, "github_identity": company})
        assert found.state == "succeeded", found.answer
        assert found.result is not None
        hub_links(r, found.result["number"])  # the hub's link of the task decides (ADR-1259 section 3, check H4c)
        params = {"repo": REPO, "workflow": "visual-update.yml", "ref": "feature"}
        assert needed("github.workflow_dispatch", params) == ["actions", "contents", "pull_requests"]
        started = await exact(r, sid, company, "github.workflow_dispatch", params)
        assert started["run_id"] == repo(github).workflow_runs[-1].id

    run10(store_dsn, github, tmp_path, body)


@pytest.mark.parametrize("changed", ["NEWS.md", WORKFLOW])
def test_a_rebase_needs_each_permission_of_its_set(
    store_dsn: str, start_github: Any, tmp_path: Path, changed: str
) -> None:
    """The upstream moved on; when it changed a workflow, the forced move of the rebased branch also needs
    `workflows` (`extra`)."""
    fork = "octo-org/hello-fork"
    data = copy.deepcopy(run10_world())
    data["repositories"].append({"full_name": fork, "fork_of": REPO})
    github = start_github(world=with_app(data, extra=(fork,)))

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        sid = await kit.started()
        named = {"github_identity": company}
        made = await r.run(sid, "github.create_branch", {"repo": fork, "branch": "work", "from": "main", **named})
        assert made.state == "succeeded", made.answer
        assert (await r.run(sid, "github.checkout", {"repo": fork, **named})).state == "succeeded"
        (r.guest.work(sid) / "repos" / "octo-org" / "hello-fork" / "README.md").write_text("changed in the fork\n")
        commit = await r.run(sid, "github.commit", {"repo": fork, "branch": "work", "message": "Change.", **named})
        assert commit.state == "succeeded", commit.answer
        assert commit.result is not None
        push = {"repo": fork, "branch": "work", "commit_sha": commit.result["commit_sha"], **named}
        assert (await r.run(sid, "github.push", push)).state == "succeeded"
        advance(github, "main", {changed: "on: push\n"})  # the upstream moved on
        extra = frozenset({"workflows"}) if changed == WORKFLOW else frozenset()
        await exact(r, sid, company, "github.rebase", {"repo": fork, "branch": "work", "onto": "main"}, extra=extra)

    run10(store_dsn, github, tmp_path, body, allowed=(REPO, fork))


def test_each_ref_move_of_a_workflow_change_needs_workflows(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """A new branch at a commit that differs from the default branch in a workflow, the push of a commit that changes
    one and the merge of a pull request that does: each also needs `workflows` (`extra`), which is left out once like
    every other permission of its set."""
    github = start_github(world=world_with())
    wide = frozenset({"workflows"})

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        await r.ok.settings([REPO], protected=[])
        sid = await kit.started()
        named = {"github_identity": company}
        made = await r.run(sid, "github.create_branch", {"repo": REPO, "branch": "work", "from": "main", **named})
        assert made.state == "succeeded", made.answer
        assert (await r.run(sid, "github.checkout", {"repo": REPO, "ref": "work", **named})).state == "succeeded"
        kit.change(sid, WORKFLOW)
        commit = await exact(r, sid, company, "github.commit", {"repo": REPO, "branch": "work", "message": "CI."})
        pushed = {"repo": REPO, "branch": "work", "commit_sha": commit["commit_sha"]}
        assert needed("github.push", pushed, extra=wide) == ["contents", "workflows"]
        await exact(r, sid, company, "github.push", pushed, extra=wide)
        # the push above already moved `work`: a second branch at the same commit is a new ref with the change
        copy = {"repo": REPO, "branch": "copy", "from": "work"}
        await exact(r, sid, company, "github.create_branch", copy, extra=wide)
        head = advance(github, "feature", {WORKFLOW: "on: pull_request\n"})  # pull request #1 changes a workflow
        await exact(r, sid, company, "github.merge", {"repo": REPO, "number": 1, "head_sha": head}, extra=wide)
        assert repo(github).pulls[1].state == "closed"

    run10(store_dsn, github, tmp_path, body)


# --- the gates of github.merge -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "gate", ["none", "checks_green", "agent_ci", "separate_duties", "passed_verdicts", "github_approvals", "migrations"]
)
def test_a_merge_needs_each_permission_its_gates_read(
    store_dsn: str, start_github: Any, tmp_path: Path, gate: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`migrations`: the base declares a series and the pull request adds a migration, so the migration check of the
    merge (ADR-855) reads the pull request's files (`pull_requests`)."""
    data = world_with()
    github = start_github(world=with_base_checks(data) if gate == "agent_ci" else data)
    if gate == "migrations":
        advance(
            github,
            "main",
            {".agent/migrations.json": '{"series": [{"name": "db", "dir": "db"}]}', "db/0001_a.sql": "x"},
        )
        advance(github, "feature", {"db/0002_b.sql": "y"})
    head = repo(github).refs["refs/heads/feature"]
    repo(github).check_runs.append(CheckRun(902, "ci", head, "completed", "success"))
    repo(github).statuses.append(CommitStatus(904, head, "agent/unit", "success"))
    if gate == "agent_ci":
        agent_ci_green(github, head)
    repo(github).reviews.append(Review(901, 1, "other-user", "APPROVED", head, "", 1_800_000_000))
    criteria = {
        "checks_green": {"checks_green": True},
        "passed_verdicts": {"passed_verdicts": 1},
        "github_approvals": {"github_approvals": 1},
    }.get(gate, {})
    reads = {
        "checks_green": frozenset({"checks", "statuses"}),
        "agent_ci": frozenset({"checks", "statuses"}),
        "separate_duties": frozenset({"pull_requests"}),
        "passed_verdicts": frozenset({"pull_requests"}),  # the pull request's commits, against the verdicts' heads
        "github_approvals": frozenset({"pull_requests"}),
        "migrations": frozenset({"pull_requests"}),
    }.get(gate, frozenset())
    if gate == "passed_verdicts":
        with_reviews(monkeypatch)

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        await r.ok.settings([REPO], protected=[], merge_criteria=criteria, separate_duties=gate == "separate_duties")
        if gate == "agent_ci":
            gated(r, tmp_path)
        if gate == "passed_verdicts":  # a review session's passed verdict on the head (no GitHub request)
            reviewer = await r.session(2)
            await profiles(r, {reviewer: REVIEW_PROFILE})
            given = await r.run(reviewer, "review.verdict", verdict(head))
            assert given.state == "succeeded", given.answer
        sid = await kit.started()
        params = {"repo": REPO, "number": 1, "head_sha": head}
        await exact(r, sid, company, "github.merge", params, gates=reads)
        assert repo(github).pulls[1].state == "closed"

    run10(store_dsn, github, tmp_path, body)


# --- the keeper's merge ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("left_out", [None, "contents", "pull_requests"])
def test_the_keepers_merge_needs_each_permission_of_its_set(
    store_dsn: str, start_github: Any, tmp_path: Path, left_out: str | None
) -> None:
    """The base switched the branch's series to IDs and took the branch's own ID (ADR-504 section 6): the keeper
    converts and restamps in its merge with `keeper.MERGE_TYPE`'s token, reading the other open pull requests of the
    base for the tie-break (`pull_requests`). Each round runs in its own world, so a refused round leaves nothing
    behind for the next."""
    assert needed(keeper.MERGE_TYPE, {}) == ["contents", "pull_requests"]
    own = "-- requires: 0002_mine\nCREATE TABLE own ();\n"
    github = start_github(world=with_app(keeper_base(**{MINE: "CREATE TABLE mine ();\n", OWN_ID: own})))
    advance(github, "main", IDS)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        sid, deliverer = await ready(r)
        await choose(kit.env.pool, defaults=[("wg", WG, company)], session_id=sid, task_id=TASK)
        DROPPED[:] = [left_out] if left_out else []
        try:
            outcome = await keeper.keep(deliverer, item(sid))
        except (GitHubError, keeper.Skip):
            outcome = None
        assert (outcome == keeper.MERGED) is (left_out is None), outcome

    run10(store_dsn, github, tmp_path, body, guest=files)


# --- the background readers ------------------------------------------------------------------------------------


def migrate_repository() -> dict[str, Any]:
    """`octo-org/migrate`: `main` declares the series `db`, #1 adds `db/0002_one.sql` (as in `test_pull_status.py`)."""
    declaration = '{"series": [{"name": "db", "dir": "db"}]}'
    return {
        "full_name": MIGRATE,
        "private": True,
        "branches": [
            {"name": "main", "commits": [{"files": {".agent/migrations.json": declaration, "db/0001_a.sql": "x"}}]},
            {"name": "one", "from": "main", "commits": [{"files": {"db/0002_one.sql": "y"}}]},
        ],
        "pulls": [{"title": "One", "head": "one", "base": "main", "user": "octo-user"}],
    }


Reader = Callable[[GitHubClient], Awaitable[Any]]


async def pull_status(client: GitHubClient) -> None:  # `pull_status._pull_state`, `_migrations`
    await pulls.read_pull(client, MIGRATE, 1)
    assert await migration_numbers.Reader(client).inputs(MIGRATE, 1, "main") is not False


async def outcome(client: GitHubClient) -> None:  # `contexts.outcomes._read`
    await client.request("GET", f"/repos/{REPO}/pulls/1")


async def moved_target(client: GitHubClient) -> None:  # `moved_target.conflicted`
    await pulls.read_pull(client, REPO, 1)


async def fork_watch(client: GitHubClient) -> None:  # `keeper.watch` (and `merge_note`'s git commit)
    await pulls.read_pull(client, REPO, 1)
    await merge_base._tip(client, REPO, "main")


async def upstream_tip(client: GitHubClient) -> None:  # `rebase._upstream_tip` (its read with the upstream's client)
    await push.head(client, REPO, "main")


READERS: list[tuple[str, str, Reader]] = [
    (ops.READ_PULL_STATUS, MIGRATE, pull_status),
    (ops.READ_PULLS, REPO, outcome),
    (ops.READ_PULLS, REPO, moved_target),
    (ops.READ_CONTENTS, REPO, fork_watch),
    (ops.READ_REFS, REPO, upstream_tip),
]


def test_every_background_reader_needs_each_permission_of_its_type(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    data = world_with(MIGRATE)
    data["repositories"].append(migrate_repository())
    github = start_github(world=data)

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        identity = {"github_identity": company, "identity_owner": ORG_A, "identity_kind": "org"}
        data = {**identity, "identity_primary": False}
        for reader_type, target, read in READERS:
            scoped = ops.on_repo(operation_of(ALICE, keeper.STAND_IN_TYPE), target, reader_type)
            for name in needed(reader_type, {}):
                DROPPED[:] = [name]
                with pytest.raises((GitHubError, migration_numbers.SeriesError)):
                    async with ops.identity_client(kit.env.context, scoped, data) as client:
                        await read(client)
            DROPPED.clear()
            async with ops.identity_client(kit.env.context, scoped, data) as client:
                await read(client)

    run10(store_dsn, github, tmp_path, body, allowed=(REPO, MIGRATE))
    # every background reader's type ran
    readers = {ops.READ_PULL_STATUS, ops.READ_PULLS, ops.READ_CONTENTS, ops.READ_REFS}
    assert {reader for reader, _target, _read in READERS} == readers
