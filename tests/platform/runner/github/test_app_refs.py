"""U-RUN-github (ADR-681 section 2): every move of a ref by a company account's GitHub App asks for `workflows: write`
exactly when the move brings a change below `.github/workflows/` - the branch keeper's merge of a base that changed a
workflow, `github.merge` of a pull request that changes one, `github.create_branch` at a commit that differs there
from the default branch and the forced move of `github.rebase` - (the keeper writes nothing and leaves the merge to the
session when the installation lacks `workflows`) and `github.rebase` of an App through the pipeline: the upstream read
with a token of its own (with the operation's token when the App is not installed on it), and a retried attempt that
takes the commits the earlier attempt wrote.
Against the GitHub double, whose installation tokens are refused such moves without `workflows` (and with
`workflows` granted to the installation here, unless a test says otherwise)."""

from __future__ import annotations

import copy
import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_doubles.github.repos import CheckRun, CommitStatus
from agent_runner.ci.definition import stamped
from agent_runner.github import app, keeper, ops, rebase
from agent_runner.operations.extensions import OperationContext
from agent_runner.sessions import records as session_records

from ..credentials.identity_kit import ORG_A, choose, operation_of
from ..credentials.kit import ALICE
from ..operations.kit import TASK, WG
from .conftest import REPO, GitHub
from .run10_kit import R10, run10
from .run10_kit import world as run10_world
from .test_app_pipeline import BOT, Kit, app_world
from .test_keeper import MINE, THEIRS, guest, item, ready
from .test_merge import BASE_CHECKS, VERSION
from .test_merge import BOT as CI_BOT
from .test_merge_base import advance, files_of, repo
from .test_merge_base import world as keeper_base

pytestmark = pytest.mark.usefixtures("main_is_no_release")

WORKFLOW = ".github/workflows/ci.yml"
FORK = "octo-org/hello-fork"


def with_app(
    data: dict[str, Any], *, workflows: bool = True, extra: tuple[str, ...] = (), only: tuple[str, ...] = ()
) -> dict[str, Any]:
    """`data` with the organization's App installed for `hello` (and `extra`) - or for `only` when given -, granted
    `workflows` unless told not."""
    found = app_world({"workflows": "write"} if workflows else None)
    installation = {**found["installations"][-1], "repositories": list(only) or [REPO, *extra]}
    return {**data, "apps": found["apps"], "installations": [*data["installations"], installation]}


def minted(github: GitHub) -> list[dict[str, Any]]:
    """The bodies of the App's access-token requests (installation 41)."""
    records = github.double.journal.records()
    return [r["body"] or {} for r in records if r["path"] == "/app/installations/41/access_tokens"]


def asked_workflows(github: GitHub) -> bool:
    return any(body.get("permissions", {}).get("workflows") == "write" for body in minted(github))


# --- the branch keeper -------------------------------------------------------------------------------------


def test_the_keepers_merge_of_a_base_that_changed_a_workflow_asks_for_workflows(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """The base took the branch's migration number (the keeper merges) and changed a workflow: the App's merge commit
    and the move of the branch use a token with `workflows: write`; the commit is GitHub's, the bot's, with the person
    as co-author."""
    github = start_github(world=with_app(keeper_base(**{MINE: "CREATE TABLE mine ();\n"})))
    advance(github, "main", {**THEIRS, WORKFLOW: "on: push\n"})
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        sid, deliverer = await ready(r)
        await choose(kit.env.pool, defaults=[("wg", WG, company)], session_id=sid, task_id=TASK)
        assert await keeper.keep(deliverer, item(sid)) == keeper.MERGED
        merged = repo(github).refs["refs/heads/feature"]
        made = repo(github).objects.commit(merged)
        assert (made.author.name, made.committer.name) == (BOT, BOT)
        assert made.message.endswith("Co-authored-by: octo-user <101+octo-user@users.noreply.github.com>\n")
        assert files_of(github, merged)[WORKFLOW][1] == b"on: push\n"
        verification = repo(github).verification(merged)
        assert (verification.verified, verification.reason) == (True, "valid")

    run10(store_dsn, github, tmp_path, body, guest=files)
    assert asked_workflows(github)


def test_the_keepers_merge_of_a_workflow_change_the_installation_lacks_workflows_for_writes_nothing(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """The base changed a workflow but the installation does not grant `workflows`: GitHub would refuse the move, so
    the keeper writes no blob, tree or commit and leaves the merge to the session (`behind`, as for a merge it may not
    make)."""
    github = start_github(world=with_app(keeper_base(**{MINE: "CREATE TABLE mine ();\n"}), workflows=False))
    advance(github, "main", {**THEIRS, WORKFLOW: "on: push\n"})
    head = repo(github).refs["refs/heads/feature"]
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        sid, deliverer = await ready(r)
        await choose(kit.env.pool, defaults=[("wg", WG, company)], session_id=sid, task_id=TASK)
        assert await keeper.keep(deliverer, item(sid)) == keeper.BEHIND
        async with kit.env.pool.connection() as conn:
            row = await keeper.stored(conn, item(sid), repo(github).refs["refs/heads/main"])
        assert row is not None
        assert (row.outcome, row.conflicts) == (keeper.BEHIND, [".github/workflows/"])
        (notice,) = [prompt[2] for prompt in files.prompts]
        assert "may not write workflow files in this repository" in notice
        assert "workspace holds work" not in notice

    run10(store_dsn, github, tmp_path, body, guest=files)
    assert repo(github).refs["refs/heads/feature"] == head
    writes = [path for path in github.paths() if path.startswith(("POST", "PATCH"))]
    assert not [path for path in writes if "/git/" in path]
    assert not asked_workflows(github)  # the installation lacks it: the token was minted without


def test_the_keepers_merge_without_a_workflow_change_asks_for_no_workflows(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=with_app(keeper_base(**{MINE: "CREATE TABLE mine ();\n"})))
    advance(github, "main", THEIRS)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        sid, deliverer = await ready(r)
        await choose(kit.env.pool, defaults=[("wg", WG, company)], session_id=sid, task_id=TASK)
        assert await keeper.keep(deliverer, item(sid)) == keeper.MERGED

    run10(store_dsn, github, tmp_path, body, guest=files)
    assert not asked_workflows(github)


# --- github.merge ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("workflows", [True, False])
def test_an_apps_merge_of_a_workflow_change_asks_for_workflows(
    store_dsn: str, start_github: Any, tmp_path: Path, workflows: bool
) -> None:
    """Pull request #1 changes a workflow: the App merges it with `workflows: write`; an installation that does not
    grant it is refused by GitHub (the merge fails, nothing is merged)."""
    github = start_github(world=with_app(run10_world(), workflows=workflows))
    head = advance(github, "feature", {WORKFLOW: "on: push\n"})

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        await r.ok.settings([REPO], protected=[])
        sid = await kit.started()
        op = await r.run(sid, "github.merge", {"repo": REPO, "number": 1, "head_sha": head, "github_identity": company})
        if workflows:
            assert op.state == "succeeded", op.answer
            assert repo(github).pulls[1].state == "closed"
        else:
            assert (op.state, op.error_code) == ("failed", "upstream_error")
            assert repo(github).pulls[1].state == "open"

    run10(store_dsn, github, tmp_path, body)
    assert asked_workflows(github) is workflows


def test_an_apps_merge_without_a_workflow_change_asks_for_no_workflows(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=with_app(run10_world()))
    head = repo(github).refs["refs/heads/feature"]

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        await r.ok.settings([REPO], protected=[])
        sid = await kit.started()
        op = await r.run(sid, "github.merge", {"repo": REPO, "number": 1, "head_sha": head, "github_identity": company})
        assert op.state == "succeeded", op.answer

    run10(store_dsn, github, tmp_path, body)
    assert not asked_workflows(github)


# --- github.rebase and github.create_branch of an App --------------------------------------------------------


def fork_world(*, fork_only: bool = False, workflows: bool = True) -> dict[str, Any]:
    """The RUN-10 world with the organization's fork `octo-org/hello-fork` of `hello`; the App reaches both - or, with
    `fork_only`, the fork alone, and `hello` is public -, granted `workflows` unless told not."""
    data = copy.deepcopy(run10_world())
    data["repositories"].append({"full_name": FORK, "fork_of": REPO})
    if fork_only:
        data["repositories"][0]["private"] = False
        return with_app(data, only=(FORK,), workflows=workflows)
    return with_app(data, extra=(FORK,), workflows=workflows)


def test_an_apps_new_branch_and_rebase_of_a_workflow_change_fail_when_the_installation_lacks_workflows(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """The installation does not grant `workflows`: a new branch at a commit that differs from the default branch in a
    workflow is refused by GitHub and not created, and the forced move of a rebase onto an upstream that changed a
    workflow is refused and leaves the branch where it was; neither token asks for `workflows`."""
    github = start_github(world=fork_world(workflows=False))

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        sid = await kit.started()
        named = {"github_identity": company}
        ok(await r.run(sid, "github.create_branch", {"repo": FORK, "branch": "work", "from": "main", **named}))
        assert ok(await r.run(sid, "github.checkout", {"repo": FORK, **named}))
        (r.guest.work(sid) / "repos" / "octo-org" / "hello-fork" / "README.md").write_text("changed in the fork\n")
        made = ok(await r.run(sid, "github.commit", {"repo": FORK, "branch": "work", "message": "Change.", **named}))
        mine = made["commit_sha"]
        ok(await r.run(sid, "github.push", {"repo": FORK, "branch": "work", "commit_sha": mine, **named}))
        advance(github, "main", {WORKFLOW: "on: push\n"})  # the upstream changed a workflow
        moved = await r.run(sid, "github.rebase", {"repo": FORK, "branch": "work", "onto": "main", **named})
        assert moved.state == "failed", moved.answer
        fork_repo: Any = github.double.world.repo("octo-org", "hello-fork")
        assert fork_repo.refs["refs/heads/work"] == mine
        # a new branch of the fork at the upstream's tip, which differs from the fork's default branch in a workflow
        tip = repo(github).refs["refs/heads/main"]
        created = await r.run(sid, "github.create_branch", {"repo": FORK, "branch": "wf", "from": tip, **named})
        assert created.state == "failed", created.answer
        assert "refs/heads/wf" not in fork_repo.refs

    run10(store_dsn, github, tmp_path, body, allowed=(REPO, FORK))
    assert not asked_workflows(github)


def ok(op: Any) -> dict[str, Any]:
    assert op.state == "succeeded", op.answer
    assert op.result is not None
    result: dict[str, Any] = op.result
    return result


def test_an_apps_rebase_reads_the_upstream_moves_with_workflows_and_a_retry_takes_its_commits(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=fork_world())

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        sid = await kit.started()
        named = {"github_identity": company}
        ok(await r.run(sid, "github.create_branch", {"repo": FORK, "branch": "work", "from": "main", **named}))
        assert ok(await r.run(sid, "github.checkout", {"repo": FORK, **named}))
        root = r.guest.work(sid) / "repos" / "octo-org" / "hello-fork"
        (root / "README.md").write_text("changed in the fork\n")
        made = ok(await r.run(sid, "github.commit", {"repo": FORK, "branch": "work", "message": "Change.", **named}))
        mine = made["commit_sha"]
        ok(await r.run(sid, "github.push", {"repo": FORK, "branch": "work", "commit_sha": mine, **named}))
        tip = advance(github, "main", {WORKFLOW: "on: push\n"})  # the upstream changed a workflow
        params = {"repo": FORK, "branch": "work", "onto": "main", **named}
        op = await r.run(sid, "github.rebase", params)
        first = ok(op)
        assert (first["old_sha"], first["base_sha"], first["commits"], first["up_to_date"]) == (mine, tip, 1, False)
        fork_repo: Any = github.double.world.repo("octo-org", "hello-fork")
        new = fork_repo.refs["refs/heads/work"]
        assert new == first["new_sha"] != mine
        made_again = fork_repo.objects.commit(new)
        assert (made_again.author.name, made_again.parents) == (BOT, (tip,))
        assert first["written"] == [{"sha": new, "verification": {"verified": True, "reason": "valid"}}]
        # a retried attempt (its answer was lost after the branch moved): the same commits, the branch not moved again
        assert op.checked is not None
        async with kit.env.pool.connection() as conn:
            local = await session_records.get(conn, sid)
        assert local is not None
        ctx = OperationContext(kit.env.context, op, local, op.params, op.checked["data"], 2, kit.env)
        async with ops.data_client(ctx.context, ctx.operation, ctx.data) as client:
            again = await rebase.rebase(ctx, client)
        assert (again["new_sha"], again["commits"]) == (new, 1)
        assert fork_repo.refs["refs/heads/work"] == new
        # a branch at the rebased line differs from the fork's default branch in a workflow: created with workflows
        ok(await r.run(sid, "github.create_branch", {"repo": FORK, "branch": "copy", "from": "work", **named}))
        assert fork_repo.refs["refs/heads/copy"] == new

    run10(store_dsn, github, tmp_path, body, allowed=(REPO, FORK))
    paths = github.paths()
    assert f"GET /repos/{REPO}/git/ref/heads/main" in paths  # the upstream's tip, read with a token of the upstream
    assert asked_workflows(github)
    narrowed = [body.get("repositories") for body in minted(github)]
    assert ["hello"] in narrowed
    assert ["hello-fork"] in narrowed


def test_an_apps_rebase_of_a_branch_that_changes_a_workflow_writes_its_trees_with_workflows(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """The branch's own commit writes a workflow file (its commit and push ask for `workflows: write`); the upstream
    moved elsewhere. Replaying it writes a tree with that entry, which GitHub refuses an App token without `workflows`:
    the rebase writes it with the widened token and succeeds, the workflow file on the new line."""
    github = start_github(world=fork_world())

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        sid = await kit.started()
        named = {"github_identity": company}
        ok(await r.run(sid, "github.create_branch", {"repo": FORK, "branch": "work", "from": "main", **named}))
        assert ok(await r.run(sid, "github.checkout", {"repo": FORK, **named}))
        root = r.guest.work(sid) / "repos" / "octo-org" / "hello-fork"
        (root / ".github" / "workflows").mkdir(parents=True)
        (root / WORKFLOW).write_text("on: pull_request\n")
        made = ok(await r.run(sid, "github.commit", {"repo": FORK, "branch": "work", "message": "CI.", **named}))
        mine = made["commit_sha"]
        ok(await r.run(sid, "github.push", {"repo": FORK, "branch": "work", "commit_sha": mine, **named}))
        tip = advance(github, "main", {"NEWS.md": "upstream\n"})  # the upstream moved, not in a workflow
        result = ok(await r.run(sid, "github.rebase", {"repo": FORK, "branch": "work", "onto": "main", **named}))
        assert (result["old_sha"], result["base_sha"], result["commits"]) == (mine, tip, 1)
        fork_repo: Any = github.double.world.repo("octo-org", "hello-fork")
        new = fork_repo.refs["refs/heads/work"]
        assert fork_repo.objects.commit(new).parents == (tip,)
        assert fork_repo.objects.files(fork_repo.objects.commit(new).tree)[WORKFLOW] is not None

    run10(store_dsn, github, tmp_path, body, allowed=(REPO, FORK))
    assert {"repositories": ["hello-fork"], "permissions": {**app.BRANCH, "workflows": "write"}} in minted(github)


def test_an_apps_rebase_reads_an_upstream_it_is_not_installed_on_with_the_operations_token(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """The App is installed on the fork only and the upstream is public: no token of the upstream can be minted, so the
    upstream's tip is read with the operation's own token of the fork (as before ADR-681), and the rebase succeeds
    instead of ending `repo_not_accessible`."""
    github = start_github(world=fork_world(fork_only=True))

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        sid = await kit.started()
        named = {"github_identity": company}
        ok(await r.run(sid, "github.create_branch", {"repo": FORK, "branch": "work", "from": "main", **named}))
        assert ok(await r.run(sid, "github.checkout", {"repo": FORK, **named}))
        root = r.guest.work(sid) / "repos" / "octo-org" / "hello-fork"
        (root / "README.md").write_text("changed in the fork\n")
        made = ok(await r.run(sid, "github.commit", {"repo": FORK, "branch": "work", "message": "Change.", **named}))
        mine = made["commit_sha"]
        ok(await r.run(sid, "github.push", {"repo": FORK, "branch": "work", "commit_sha": mine, **named}))
        tip = advance(github, "main", {"NEWS.md": "upstream\n"})
        result = ok(await r.run(sid, "github.rebase", {"repo": FORK, "branch": "work", "onto": "main", **named}))
        assert (result["old_sha"], result["base_sha"], result["commits"]) == (mine, tip, 1)
        fork_repo: Any = github.double.world.repo("octo-org", "hello-fork")
        assert fork_repo.objects.commit(fork_repo.refs["refs/heads/work"]).parents == (tip,)

    run10(store_dsn, github, tmp_path, body, allowed=(REPO, FORK))
    paths = github.paths()
    assert f"GET /repos/{REPO}/installation" in paths  # asked for the upstream's installation: there is none
    assert ["hello"] not in [body.get("repositories") for body in minted(github)]
    assert f"GET /repos/{REPO}/git/ref/heads/main" in paths  # read with the fork's token


# --- the permissions each path needs (ADR-681 section 2) ------------------------------------------------------


def with_checks(data: dict[str, Any]) -> dict[str, Any]:
    """`data` whose App installation also grants `checks` and `statuses` read."""
    installation = data["installations"][-1]
    installation["permissions"] = {**installation.get("permissions", {}), "checks": "read", "statuses": "read"}
    return data


def with_base_checks(data: dict[str, Any]) -> dict[str, Any]:
    """`data` whose base branch `main` defines the checks of agent CI in `.agent/ci.json` (`test_merge.BASE_CHECKS`):
    the merge gate takes its required checks from there (#574)."""
    main = data["repositories"][0]["branches"][0]
    main["commits"].append({"message": "Checks.", "files": {".agent/ci.json": BASE_CHECKS}})
    return data


def agent_ci_green(github: GitHub, head: str) -> None:
    """The app "DFX Agent" posted every check the base defines green on `head`, under the digest of that definition."""
    statuses = repo(github).statuses
    for name in ("unit", "lint"):
        statuses.append(
            CommitStatus(910 + len(statuses), head, f"agent/{name}", "success", CI_BOT, stamped(VERSION, "x"))
        )


def gated(r: R10, tmp_path: Path) -> None:
    """Agent CI's merge gate on for `hello` (spec 16 section 18.5, as in `test_merge.py`), with the app its controller
    named to the running CI area: only that app's statuses count."""
    home = tmp_path / "home"
    r.ok.env.context.config.home = home  # the harness's daemon configuration has no home of its own
    (home / "ci").mkdir(parents=True, exist_ok=True)
    area = {"socket": "/run/agent-ci/ci.sock", "gid": 0, "merge_gate": [REPO]}
    (home / "ci" / "area.json").write_text(json.dumps(area), encoding="utf-8")
    r.ok.env.context.ci_area = SimpleNamespace(app_login=CI_BOT)


@pytest.mark.parametrize("gate", ["checks_green", "agent_ci"])
def test_an_apps_merge_reads_the_checks_its_gate_needs(
    store_dsn: str, start_github: Any, tmp_path: Path, gate: str
) -> None:
    """`github.merge` of an App where the workgroup requires green checks, or agent CI gates the merge: its token holds
    `checks` and `statuses` read, so the gate reads the head's check runs and status (GitHub refused them before:
    `upstream_error`), `contents: write` for the merge itself and `pull_requests` read for the pull request - no
    `pull_requests: write`, which the merge does not need."""
    data = with_checks(with_app(run10_world()))
    github = start_github(world=with_base_checks(data) if gate == "agent_ci" else data)
    head = repo(github).refs["refs/heads/feature"]
    repo(github).check_runs.append(CheckRun(902, "ci", head, "completed", "success"))
    repo(github).statuses.append(CommitStatus(904, head, "agent/unit", "success"))
    if gate == "agent_ci":
        agent_ci_green(github, head)

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        criteria = {"checks_green": True} if gate == "checks_green" else {}
        await r.ok.settings([REPO], protected=[], merge_criteria=criteria)
        if gate == "agent_ci":
            gated(r, tmp_path)
        sid = await kit.started()
        op = await r.run(sid, "github.merge", {"repo": REPO, "number": 1, "head_sha": head, "github_identity": company})
        assert op.state == "succeeded", op.answer
        assert repo(github).pulls[1].state == "closed"

    run10(store_dsn, github, tmp_path, body)
    merging = {**app.CHECKS, **app.ON_BRANCH}  # the pull request, the merge, and its gate's check runs and status
    assert {"repositories": ["hello"], "permissions": merging} in minted(github)
    assert all(body["permissions"].get("pull_requests") != "write" for body in minted(github))


def test_an_apps_brief_pull_request_answer_has_its_checks_and_background_reads_stay_read_only(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """`github.get_pull_request` with `brief` of an App reads the head's checks with `checks` and `statuses` read (they
    were dropped silently before); a background reader's type (`ops.READ_PULLS`) mints only what its path reads."""
    github = start_github(world=with_checks(with_app(run10_world())))
    head = repo(github).refs["refs/heads/feature"]
    repo(github).check_runs.append(CheckRun(903, "ci", head, "completed", "success"))

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        sid = await kit.started()
        params = {"repo": REPO, "number": 1, "brief": True, "github_identity": company}
        found = ok(await r.run(sid, "github.get_pull_request", params))
        assert found["checks"] == {"state": "success"}
        # a background read for the keeper's stand-in (`github.push`), scoped as every background reader scopes it
        operation = ops.on_repo(operation_of(ALICE, keeper.STAND_IN_TYPE), REPO, ops.READ_PULLS)
        data = {"github_identity": company, "identity_owner": ORG_A, "identity_kind": "org", "identity_primary": False}
        async with ops.identity_client(kit.env.context, operation, data) as client:
            await client.request("GET", f"/repos/{REPO}/pulls/1")

    run10(store_dsn, github, tmp_path, body)
    bodies = [body["permissions"] for body in minted(github)]
    assert {**app.PULLS, **app.CHECKS} in bodies  # the brief answer: the pull request and the head's checks
    assert dict(app.PULLS) in bodies  # the background read of the pull request


def test_the_keepers_watch_of_a_pull_request_from_a_fork_reads_with_a_read_only_token(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """ADR-497 step 7 for a company account's App: the keeper only watches a pull request from a fork (it never merges
    into a fork), so its round's client holds a token without `contents: write`."""
    github = start_github(world=with_app(keeper_base(**{MINE: "CREATE TABLE mine ();\n"})))
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        sid, deliverer = await ready(r)
        await choose(kit.env.pool, defaults=[("wg", WG, company)], session_id=sid, task_id=TASK)
        watched = dataclasses.replace(item(sid), fork="someone/hello")
        assert await keeper.keep(deliverer, watched) is None  # it merges: nothing to tell

    run10(store_dsn, github, tmp_path, body, guest=files)
    assert f"GET /repos/{REPO}/pulls/1" in github.paths()
    assert minted(github)
    # the pull request (`pull_requests` read) and the base's ref (`contents` read), nothing to write; the reads go with
    # the repository's read token, which writes nothing either
    bodies = [body["permissions"] for body in minted(github)]
    assert {**app.CONTENTS, "pull_requests": "read"} in bodies
    assert all(set(found.values()) == {"read"} for found in bodies)
