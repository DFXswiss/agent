"""U-RUN-github (ADR-1259): `github.workflow_dispatch` - the formal rules, the pre-check, the executor and the pipeline
(a real PostgreSQL, the GitHub double, and a mock transport for the answers the double does not give).

- the allowlist (a hit, a miss in the repository and in the workflow), the hard deny no entry lifts, the release
  branches in any case, a tag, a full ref name and a SHA, the parameter rules of `workflow` and `inputs`;
- the pre-check: only the head branch of an open pull request of the task in the repository itself (refused before the
  task found its pull request, for a branch without a pull request, a missing branch, a closed pull request, a fork's
  branch), a workflow file that is missing, a directory, too big to send or without the trigger;
- the dispatch with GitHub's run details, without them (`run_id` null with a note) and GitHub's refusals; the run's
  status read with `github.get_job_logs`;
- the rights profiles that allow the type, its dedupe fields and its windows.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_hub.operations import types as hub_types
from agent_hub.profiles import model as profiles
from agent_runner.github import dispatch, dispatch_policy
from agent_runner.github.client import GitHubError, GitHubOptions
from agent_runner.operations import checks, records
from agent_runner.operations import dedupe as op_dedupe
from agent_runner.operations.extensions import CheckFailed, OperationContext, OperationFailed

from ..operations.test_checks import SETTINGS, request
from .conftest import REPO, GitHub
from .run10_kit import R10, MockDouble, known_user, refused, run10
from .test_actions import PULL, actions_world, client, failed, hello, ok

VISUAL = "visual-update.yml"
TRIGGERED = "on:\n  pull_request:\n  workflow_dispatch:\n    inputs:\n      update:\n        type: string\n"
COMMENTED = "on: [push]  # workflow_dispatch is not wanted here\n# workflow_dispatch:\njobs: {}\n"
OWN = {"repo": REPO, "workflow": VISUAL, "ref": "feature"}
LISTED = {
    REPO: frozenset(
        {VISUAL, "lint.yml", "missing.yml", "nested.yml", "big.yml", "binary.yml", "changed.yml", "fresh.yml"}
    )
}


@pytest.fixture
def listed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The allowlist names the workflows of `octo-org/hello` the tests start."""
    monkeypatch.setattr(dispatch_policy, "ALLOWED", LISTED)


# -- the formal rules ------------------------------------------------------------------------------------------------

ALL = replace(SETTINGS, repositories=frozenset({"dfxswiss/app", "realunitch/app", "octo-org/hello"}))
APP = {"repo": "DFXswiss/app", "workflow": VISUAL, "ref": "feat/x"}


def checked(params: dict[str, Any], **changes: Any) -> dict[str, Any]:
    return checks.check(request("github.workflow_dispatch", params, **{"settings": ALL, **changes}))


def refusal(params: dict[str, Any], **changes: Any) -> CheckFailed:
    with pytest.raises(CheckFailed) as caught:
        checked(params, **changes)
    return caught.value


def test_the_allowlist_names_the_workflows_of_the_two_apps() -> None:
    """The initial entries (ADR-1259 section 2): the visual baselines of DFXswiss/app and the goldens of
    RealUnitCH/app, the repository in any case, the file name exactly; no entry falls under the hard deny."""
    found = checked({**APP, "ref": "refs/heads/feat/x", "inputs": {"update": "all", "_b-2": ""}})
    assert found == {**APP, "inputs": {"update": "all", "_b-2": ""}}
    assert checked({"repo": "RealUnitCH/app", "workflow": "golden-regenerate.yaml", "ref": "fix-goldens"})
    assert dispatch_policy.listed("dfxswiss/APP", VISUAL)
    for repo, workflow in (
        ("DFXswiss/app", "golden-regenerate.yaml"),
        ("DFXswiss/app", "Visual-Update.yml"),
        ("DFXswiss/app", "ci.yml"),
        ("RealUnitCH/app", VISUAL),
        ("octo-org/hello", VISUAL),
    ):
        miss = refusal({**APP, "repo": repo, "workflow": workflow})
        assert (miss.code, miss.message) == ("rights_denied", dispatch_policy.NOT_LISTED), (repo, workflow)
    assert not any(dispatch_policy.denied(name) for names in dispatch_policy.ALLOWED.values() for name in names)


@pytest.mark.parametrize(
    "workflow",
    ["deploy-preview.yml", "Release.yaml", "app-prd.yml", "prod-smoke.yml", "PRODUCTION.yml", "publish_docs.yaml"],
)
def test_the_hard_deny_holds_whatever_the_allowlist_says(monkeypatch: pytest.MonkeyPatch, workflow: str) -> None:
    monkeypatch.setattr(dispatch_policy, "ALLOWED", {"dfxswiss/app": frozenset({workflow})})
    denied = refusal({**APP, "workflow": workflow})
    assert (denied.code, denied.message) == ("rights_denied", dispatch_policy.DENIED)


@pytest.mark.parametrize(
    ("ref", "message"),
    [
        ("develop", dispatch_policy.RELEASE_REF),
        ("Develop", dispatch_policy.RELEASE_REF),
        ("STAGING", dispatch_policy.RELEASE_REF),
        ("main", dispatch_policy.RELEASE_REF),
        ("refs/heads/Main", dispatch_policy.RELEASE_REF),
        ("mAsTeR", dispatch_policy.RELEASE_REF),
        ("refs/tags/v1.2.3", dispatch_policy.NOT_BRANCH),
        ("abc1234", dispatch_policy.NOT_BRANCH),
        ("A" * 40, dispatch_policy.NOT_BRANCH),
    ],
)
def test_a_dispatch_never_names_a_release_branch_a_tag_or_a_sha(ref: str, message: str) -> None:
    found = refusal({**APP, "ref": ref})
    assert (found.code, found.message) == ("rights_denied", message)


def test_the_other_formal_rules_of_a_dispatch() -> None:
    """A protected branch of the workgroup, a repository outside its list, no GitHub connection."""
    assert refusal({**APP, "ref": "release/1.2"}).code == "branch_protected"
    narrow = replace(SETTINGS, repositories=frozenset({"example-org/example-repo"}))
    assert refusal(APP, settings=narrow).code == "repo_not_allowed"
    assert refusal(APP, connected=False).code == "github_not_connected"


@pytest.mark.parametrize(
    ("changes", "pointer"),
    [
        ({"workflow": ".github/workflows/visual-update.yml"}, "/params/workflow"),
        ({"workflow": "sub/visual-update.yml"}, "/params/workflow"),
        ({"workflow": "visual-update.json"}, "/params/workflow"),
        ({"workflow": "-x.yml"}, "/params/workflow"),
        ({"workflow": "x" * 96 + ".yml"}, "/params/workflow"),
        ({"workflow": 7}, "/params/workflow"),
        ({"ref": "a..b"}, "/params/ref"),
        ({"inputs": {f"k{n}": "v" for n in range(dispatch_policy.MAX_INPUTS + 1)}}, "/params/inputs"),
        ({"inputs": {"k": "v" * (dispatch_policy.MAX_INPUT_LENGTH + 1)}}, "/params/inputs"),
        ({"inputs": {"k": 1}}, "/params/inputs"),
        ({"inputs": {"1k": "v"}}, "/params/inputs"),
        ({"inputs": {"k k": "v"}}, "/params/inputs"),
        ({"inputs": ["k"]}, "/params/inputs"),
        ({"run_id": 1}, "/params/run_id"),
    ],
)
def test_the_parameters_of_a_dispatch(changes: dict[str, Any], pointer: str) -> None:
    found = refusal({**APP, **changes})
    assert (found.code, found.pointers) == ("params_invalid", [pointer])


def test_the_bounds_of_the_inputs() -> None:
    most = {f"k{n}": "v" * dispatch_policy.MAX_INPUT_LENGTH for n in range(dispatch_policy.MAX_INPUTS)}
    assert checked({**APP, "inputs": most})["inputs"] == most
    assert checked({**APP, "inputs": {}})["inputs"] == {}


def test_the_trigger_is_read_outside_comments() -> None:
    assert dispatch.declares(TRIGGERED)
    assert dispatch.declares("on: [push, workflow_dispatch]\n")
    assert dispatch.declares("on: workflow_dispatch")
    assert not dispatch.declares(COMMENTED)
    assert not dispatch.declares("on:\n  my_workflow_dispatcher:\n  workflow_dispatch-x:\n")
    assert not dispatch.declares("")


# -- the pull request of the task ------------------------------------------------------------------------------------


def own(head: dict[str, Any], *, state: str = "open", pulls: set[tuple[str, int]] | None = None) -> Any:
    """`_own_head` of branch `feature` against pull request 1 of `REPO` whose head GitHub answers as `head`."""

    def handle(http: httpx.Request) -> httpx.Response:
        assert http.url.path == "/repos/octo-org/hello/pulls/1"
        return httpx.Response(200, json={"number": 1, "state": state, "head": head, "base": {"ref": "feature-a"}})

    async def main() -> Any:
        async with client(handle) as github:
            return await dispatch._own_head(github, REPO, "feature", {(REPO, 1)} if pulls is None else pulls)

    return asyncio.run(main())


def test_only_the_head_branch_of_an_open_pull_request_of_the_repository_itself() -> None:
    sha = "b" * 40
    mine = {"repo": {"full_name": "Octo-Org/Hello"}, "ref": "feature", "sha": sha}
    assert own(mine) == (1, sha)  # the base of the pull request plays no part
    assert own(mine, state="closed") is None
    assert own({**mine, "repo": {"full_name": "other-user/hello"}}) is None  # a fork's branch of the same name
    assert own({**mine, "repo": None}) is None  # a deleted fork
    assert own({**mine, "ref": "Feature"}) is None
    assert own(mine, pulls={("octo-org/second", 1)}) is None  # another repository's pull request is not read
    with pytest.raises(GitHubError):
        own({**mine, "sha": "not-a-sha"})


def test_the_comparison_is_with_the_repository_s_default_branch() -> None:
    assert dispatch._default_branch({"default_branch": "develop"}) == "develop"
    for broken in ({}, {"default_branch": 7}, {"default_branch": "a..b"}):
        with pytest.raises(GitHubError):
            dispatch._default_branch(broken)


# -- the executor ----------------------------------------------------------------------------------------------------


CHECKED = "b" * 40
CANCELS: list[str] = []
"""The runs the last `dispatch_with` cancelled."""


def dispatch_with(
    answer: httpx.Response,
    *,
    company_app: str | None = None,
    tip: tuple[int, Any] = (200, {"ref": "refs/heads/feature", "object": {"sha": CHECKED, "type": "commit"}}),
    run: tuple[int, Any] = (200, {"id": 77, "head_sha": CHECKED}),
    cancel: tuple[int, Any] = (202, {}),
    **params: Any,
) -> Any:
    """The executor against the branch's tip `tip`, the answer `answer` to its post, the run `run` GitHub reads back
    and the answer `cancel` to a cancel; the posted dispatch bodies are kept, the cancels in `CANCELS` (`ops.executor`
    is left out: the error the body raises is returned)."""
    posted: list[bytes] = []
    CANCELS.clear()
    path = "/repos/octo-org/hello/actions/workflows/visual-update.yml/dispatches"
    routes = {
        ("GET", "/repos/octo-org/hello/git/ref/heads/feature"): tip,
        ("GET", "/repos/octo-org/hello/actions/runs/77"): run,
        ("POST", "/repos/octo-org/hello/actions/runs/77/cancel"): cancel,
    }

    def handle(http: httpx.Request) -> httpx.Response:
        if (http.method, http.url.path) == ("POST", path):
            posted.append(http.content)
            return answer
        if http.url.path.endswith("/cancel"):
            CANCELS.append(http.url.path)
        status, payload = routes[(http.method, http.url.path)]
        return httpx.Response(status, json=payload)

    data = {"head_sha": CHECKED}
    context = OperationContext(None, None, None, {**OWN, **params}, data, 1, None)  # type: ignore[arg-type]

    async def main() -> Any:
        async with client(handle) as github:
            github.company_app = company_app
            return await dispatch.dispatch(context, github)

    try:
        return asyncio.run(main()), posted
    except (OperationFailed, GitHubError) as error:
        return error, posted


def test_the_executor_of_a_dispatch() -> None:
    url = "https://github.example/octo-org/hello/actions/runs/77"
    found, posted = dispatch_with(
        httpx.Response(200, json={"workflow_run_id": 77, "run_url": "https://api.x/77", "html_url": url}),
        inputs={"update": "all"},
    )
    assert found == {"run_id": 77, "html_url": url, "workflow": VISUAL, "ref": "feature", "head_sha": "b" * 40}
    assert posted == [b'{"ref":"feature","return_run_details":true,"inputs":{"update":"all"}}']
    # a GitHub without the run details: the dispatch went through, the run is not named
    for answer in (httpx.Response(204), httpx.Response(200, json={"workflow_run_id": None})):
        found, posted = dispatch_with(answer)
        assert found["run_id"] is None
        assert found["note"] == dispatch.NO_RUN_ID
        assert found["html_url"] == "https://github.example/octo-org/hello/actions/workflows/visual-update.yml"
        assert posted == [b'{"ref":"feature","return_run_details":true}']
    # GitHub's refusal: an input the workflow does not declare, a conflict, a 403 that is no access refusal
    for status, message in ((422, "Unexpected inputs provided"), (409, "x"), (403, "Must have admin rights")):
        error, _posted = dispatch_with(httpx.Response(status, json={"message": message}))
        assert isinstance(error, OperationFailed), status
        assert (error.code, error.message) == ("rights_denied", dispatch.REFUSED)
    # an access refusal and a company App's missing permission are passed on (the executor names the step)
    refusal_403 = httpx.Response(403, json={"message": "Resource not accessible by integration"})
    for app in (None, "octo-agent"):
        error, _posted = dispatch_with(refusal_403, company_app=app)
        assert isinstance(error, GitHubError)
        assert error.kind == "forbidden"
    error, _posted = dispatch_with(httpx.Response(500, json={}))
    assert (type(error), error.kind) == (GitHubError, "server_error")
    error, _posted = dispatch_with(httpx.Response(200, json={"workflow_run_id": 77, "html_url": "http://x"}))
    assert (type(error), error.kind) == (GitHubError, "invalid_response")
    assert CANCELS == []


def test_the_executor_holds_the_checked_head() -> None:
    """ADR-1259 section 4: the dispatch names the branch and GitHub runs its tip, so a push after the check must never
    run a workflow file nobody checked."""
    url = "https://github.example/octo-org/hello/actions/runs/77"
    started = httpx.Response(200, json={"workflow_run_id": 77, "html_url": url})
    # the tip moved before the post, or the branch is gone: nothing is started
    for tip in ((200, {"object": {"sha": "c" * 40}}), (404, {"message": "Not Found"})):
        error, posted = dispatch_with(started, tip=tip)
        assert isinstance(error, OperationFailed)
        assert (error.code, error.message, posted) == ("rights_denied", dispatch.MOVED, [])
    error, posted = dispatch_with(started, tip=(500, {}))
    assert (type(error), error.kind, posted) == (GitHubError, "server_error", [])
    # a push between the read of the tip and the post: GitHub ran the other head, the run is cancelled
    error, posted = dispatch_with(started, run=(200, {"id": 77, "head_sha": "c" * 40}))
    assert isinstance(error, OperationFailed)
    assert (error.code, error.message) == ("rights_denied", dispatch.OTHER_HEAD.format(run_id=77, head="c" * 40))
    assert (len(posted), CANCELS) == (1, ["/repos/octo-org/hello/actions/runs/77/cancel"])
    # the cancel fails: the operation still fails and names the run to cancel by hand
    error, _posted = dispatch_with(started, run=(200, {"id": 77, "head_sha": "c" * 40}), cancel=(409, {"message": "x"}))
    assert isinstance(error, OperationFailed)
    assert error.message == dispatch.NOT_CANCELLED.format(run_id=77, head="c" * 40, url=url)
    # the run's head cannot be read (no run, no head): cancelled as well
    for run in ((404, {"message": "Not Found"}), (200, {"id": 77, "head_sha": None})):
        error, _posted = dispatch_with(started, run=run)
        assert isinstance(error, OperationFailed)
        assert error.message == dispatch.OTHER_HEAD.format(run_id=77, head="an unreadable head")
        assert CANCELS == ["/repos/octo-org/hello/actions/runs/77/cancel"]
    # a GitHub without the run details (204): only the read of the tip holds the head, no run is read or cancelled
    found, posted = dispatch_with(httpx.Response(204), run=(500, {}))
    assert (found["run_id"], found["note"], len(posted), CANCELS) == (None, dispatch.NO_RUN_ID, 1, [])


# -- the pipeline with the GitHub double -----------------------------------------------------------------------------


def dispatch_world() -> dict[str, Any]:
    """The world of `test_actions`; `main` carries the workflows `visual-update.yml` (with the trigger), `lint.yml`
    (the trigger only in comments) and `changed.yml`, which `feature` (pull request #1) and `topic` (no pull request)
    take from it; `feature` changes `changed.yml` and adds `fresh.yml`, both with the trigger."""
    data = actions_world()
    files = {
        f".github/workflows/{VISUAL}": TRIGGERED,
        ".github/workflows/lint.yml": COMMENTED,
        ".github/workflows/changed.yml": TRIGGERED,
    }
    for branch in data["repositories"][0]["branches"]:
        if branch["name"] == "main":
            branch["commits"].append({"files": copy.deepcopy(files)})
        if branch["name"] == "feature":
            changed = {
                ".github/workflows/changed.yml": TRIGGERED + "jobs: {}\n",
                ".github/workflows/fresh.yml": TRIGGERED,
            }
            branch["commits"].append({"files": changed})
    # a branch stacked on `feature`: it takes the changed `changed.yml` from there unchanged
    stacked = {"name": "stacked", "from": "feature", "commits": [{"files": {"docs/stacked.md": "stacked\n"}}]}
    data["repositories"][0]["branches"].append(stacked)
    return data


def message(op: Any) -> str:
    text: str = op.answer["error"]["message"]
    return text


def test_a_dispatch_on_the_head_branch_of_the_task_s_pull_request(
    store_dsn: str, start_github: Callable[..., GitHub], tmp_path: Path, listed: None
) -> None:
    github = start_github(world=dispatch_world())
    repo = hello(github)
    sha = repo.branch("feature")

    async def body(r: R10) -> None:
        sid = await r.session()
        # a task without a pull request starts nothing
        lonely = await r.run(sid, "github.workflow_dispatch", OWN)
        assert (refused(lonely), message(lonely)) == ("rights_denied", dispatch.NOT_OWN)
        ok(await r.run(sid, "github.create_pull_request", PULL), "github.create_pull_request")

        params = {**OWN, "inputs": {"update": "all"}}
        started = ok(await r.run(sid, "github.workflow_dispatch", params), "github.workflow_dispatch")
        run = repo.workflow_runs[-1]
        assert started == {
            "run_id": run.id,
            "html_url": f"https://github.example/octo-org/hello/actions/runs/{run.id}",
            "workflow": VISUAL,
            "ref": "feature",
            "head_sha": sha,
        }
        assert (run.event, run.head_branch, run.head_sha, run.status) == ("workflow_dispatch", "feature", sha, "queued")
        # the run's status and conclusion: github.get_job_logs with its ID
        status = ok(await r.run(sid, "github.get_job_logs", {"repo": REPO, "run_id": run.id}), "github.get_job_logs")
        state = status["runs"][0]
        assert (status["head_sha"], state["status"], state["conclusion"]) == (sha, "queued", None)

        count = len(repo.workflow_runs)
        # a branch without a pull request, a branch that does not exist
        for ref in ("topic", "nope"):
            other = await r.run(sid, "github.workflow_dispatch", {**OWN, "ref": ref})
            assert (refused(other), message(other)) == ("rights_denied", dispatch.NOT_OWN), ref
        # the trigger only in comments, a workflow that is not on the branch
        lint = await r.run(sid, "github.workflow_dispatch", {**OWN, "workflow": "lint.yml"})
        assert (refused(lint), message(lint)) == ("rights_denied", dispatch.NO_TRIGGER)
        missing = await r.run(sid, "github.workflow_dispatch", {**OWN, "workflow": "missing.yml"})
        assert (refused(missing), message(missing)) == ("not_found", dispatch.NO_WORKFLOW)
        # the branch changed the workflow, or added it: only a person dispatches it
        changed = await r.run(sid, "github.workflow_dispatch", {**OWN, "workflow": "changed.yml"})
        assert (refused(changed), message(changed)) == ("rights_denied", dispatch.CHANGED.format(base="main"))
        fresh = await r.run(sid, "github.workflow_dispatch", {**OWN, "workflow": "fresh.yml"})
        assert (refused(fresh), message(fresh)) == ("rights_denied", dispatch.NEW.format(base="main"))
        # a pull request stacked on `feature`: its base holds the same changed file, the default branch does not
        on_feature = {**PULL, "head": "stacked", "base": "feature", "title": "Stacked"}
        ok(await r.run(sid, "github.create_pull_request", on_feature), "github.create_pull_request")
        stacked = await r.run(sid, "github.workflow_dispatch", {**OWN, "ref": "stacked", "workflow": "changed.yml"})
        assert (refused(stacked), message(stacked)) == ("rights_denied", dispatch.CHANGED.format(base="main"))
        # refused before the pre-check: a workflow outside the allowlist, a release branch
        unlisted = await r.run(sid, "github.workflow_dispatch", {**OWN, "workflow": "other.yml"})
        assert (refused(unlisted), message(unlisted)) == ("rights_denied", dispatch_policy.NOT_LISTED)
        main = await r.run(sid, "github.workflow_dispatch", {**OWN, "ref": "Main"})
        assert (refused(main), message(main)) == ("rights_denied", dispatch_policy.RELEASE_REF)
        # the pull request was closed: its branch is no longer the task's to run on
        repo.pulls[1].state = "closed"
        closed = await r.run(sid, "github.workflow_dispatch", OWN, key="closed")
        assert (refused(closed), message(closed)) == ("rights_denied", dispatch.NOT_OWN)
        assert len(repo.workflow_runs) == count

    run10(store_dsn, github, tmp_path, body)


# (a company App's token without `contents`, whose read of the workflow file is held with the step to install the
# permission, is `test_app_minimal.test_a_workflow_dispatch_needs_each_permission_of_its_set`)


# -- answers the double does not give --------------------------------------------------------------------------------


def test_workflow_files_github_answers_in_other_forms(store_dsn: str, tmp_path: Path, listed: None) -> None:
    """A directory of that name, a file too big for its content, a content that is no base64 UTF-8 text, a read GitHub
    refuses, and a dispatch GitHub answers without run details (`204`): the operation succeeds with `run_id` null."""
    posted: list[str] = []
    sha = "b" * 40
    head = {"repo": {"full_name": REPO}, "ref": "feature", "sha": sha}

    def contents(text: bytes | None, blob: str = "f" * 40) -> tuple[int, Any]:
        payload: dict[str, Any] = {"type": "file", "encoding": "base64", "sha": blob}
        if text is not None:
            payload["content"] = base64.b64encode(text).decode()
        return 200, payload

    files = {
        "nested.yml": (200, [{"type": "file", "name": "a.yml"}]),
        "big.yml": contents(None),
        "binary.yml": contents(b"\xff\xfe workflow_dispatch"),
        "lint.yml": (403, {"message": "Forbidden"}),
        VISUAL: contents(TRIGGERED.encode()),
    }

    def handle(http: httpx.Request) -> httpx.Response:
        path = http.url.path
        if http.method == "POST":
            posted.append(path)
            return httpx.Response(204)
        if path == "/repos/octo-org/hello":
            return httpx.Response(200, json={"full_name": REPO, "default_branch": "main"})
        if path == "/repos/octo-org/hello/pulls/1":
            return httpx.Response(200, json={"number": 1, "state": "open", "head": head, "base": {"ref": "main"}})
        if path == "/repos/octo-org/hello/git/ref/heads/feature":
            return httpx.Response(200, json={"object": {"sha": sha, "type": "commit"}})
        prefix = "/repos/octo-org/hello/contents/.github/workflows/"
        if path.startswith(prefix) and http.url.params.get("ref") in (sha, "main"):
            status, payload = files[path.removeprefix(prefix)]
            return httpx.Response(status, json=payload)
        return httpx.Response(404, json={"message": "Not Found"})

    async def body(r: R10) -> None:
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(handle))
        sid = await r.session()
        opened = await r.ok.request(sid, "github.create_pull_request", PULL)
        result = {"number": 1, "url": "https://github.example/octo-org/hello/pull/1", "id": 5, "draft": True}
        async with r.ok.env.pool.connection() as conn:
            await records.update(conn, opened, state="succeeded", result=result)
        nested = await r.run(sid, "github.workflow_dispatch", {**OWN, "workflow": "nested.yml"})
        assert (refused(nested), message(nested)) == ("not_found", dispatch.NO_WORKFLOW)
        for name in ("big.yml", "binary.yml"):
            unread = await r.run(sid, "github.workflow_dispatch", {**OWN, "workflow": name})
            assert (refused(unread), message(unread)) == ("rights_denied", dispatch.NO_TRIGGER), name
        forbidden = await r.run(sid, "github.workflow_dispatch", {**OWN, "workflow": "lint.yml"})
        assert refused(forbidden) == "upstream_error"
        assert posted == []
        started = ok(await r.run(sid, "github.workflow_dispatch", OWN), "github.workflow_dispatch")
        assert (started["run_id"], started["note"], started["head_sha"]) == (None, dispatch.NO_RUN_ID, sha)
        assert posted == ["/repos/octo-org/hello/actions/workflows/visual-update.yml/dispatches"]

    run10(store_dsn, MockDouble(), tmp_path, body)


def test_a_stacked_pull_request_is_compared_with_the_default_branch(
    store_dsn: str, tmp_path: Path, listed: None
) -> None:
    """Pull request #1 goes from `feature` into `feature-a`, a branch that changed the workflow: the head's file is the
    same blob as on `feature-a`, but not as on the default branch `main` - refused, nothing is posted."""
    sha = "d" * 40
    posted: list[str] = []
    blobs = {sha: "1" * 40, "feature-a": "1" * 40, "main": "2" * 40}

    def handle(http: httpx.Request) -> httpx.Response:
        path = http.url.path
        if http.method == "POST":
            posted.append(path)
            return httpx.Response(204)
        if path == "/repos/octo-org/hello":
            return httpx.Response(200, json={"full_name": REPO, "default_branch": "main"})
        if path == "/repos/octo-org/hello/pulls/1":
            head = {"repo": {"full_name": REPO}, "ref": "feature", "sha": sha}
            return httpx.Response(200, json={"number": 1, "state": "open", "head": head, "base": {"ref": "feature-a"}})
        content = base64.b64encode(TRIGGERED.encode()).decode()
        blob = blobs[str(http.url.params.get("ref"))]
        return httpx.Response(200, json={"type": "file", "encoding": "base64", "content": content, "sha": blob})

    async def body(r: R10) -> None:
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(handle))
        sid = await r.session()
        opened = await r.ok.request(sid, "github.create_pull_request", {**PULL, "base": "feature-a"})
        result = {"number": 1, "url": "https://github.example/octo-org/hello/pull/1", "id": 5, "draft": True}
        async with r.ok.env.pool.connection() as conn:
            await records.update(conn, opened, state="succeeded", result=result)
        op = await r.run(sid, "github.workflow_dispatch", OWN)
        assert (refused(op), message(op)) == ("rights_denied", dispatch.CHANGED.format(base="main"))
        assert posted == []

    run10(store_dsn, MockDouble(), tmp_path, body)


def test_a_refused_dispatch_fails_with_its_sentence(store_dsn: str, tmp_path: Path, listed: None) -> None:
    """GitHub refuses the dispatch itself (`422`): the operation fails `rights_denied` after the pre-check passed."""
    sha = "c" * 40

    def handle(http: httpx.Request) -> httpx.Response:
        path = http.url.path
        if http.method == "POST":
            return httpx.Response(422, json={"message": 'Unexpected inputs provided: ["x"]'})
        if path == "/repos/octo-org/hello":
            return httpx.Response(200, json={"full_name": REPO, "default_branch": "main"})
        if path == "/repos/octo-org/hello/pulls/1":
            head = {"repo": {"full_name": REPO}, "ref": "feature", "sha": sha}
            return httpx.Response(200, json={"number": 1, "state": "open", "head": head, "base": {"ref": "develop"}})
        if path == "/repos/octo-org/hello/git/ref/heads/feature":
            return httpx.Response(200, json={"object": {"sha": sha, "type": "commit"}})
        content = base64.b64encode(TRIGGERED.encode()).decode()
        payload = {"type": "file", "encoding": "base64", "content": content, "sha": "e" * 40}
        return httpx.Response(200, json=payload)

    async def body(r: R10) -> None:
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(handle))
        sid = await r.session()
        opened = await r.ok.request(sid, "github.create_pull_request", PULL)
        result = {"number": 1, "url": "https://github.example/octo-org/hello/pull/1", "id": 5, "draft": True}
        async with r.ok.env.pool.connection() as conn:
            await records.update(conn, opened, state="succeeded", result=result)
        op = await r.run(sid, "github.workflow_dispatch", {**OWN, "inputs": {"x": "1"}})
        assert failed(op) == "rights_denied"
        assert message(op) == dispatch.REFUSED

    run10(store_dsn, MockDouble(), tmp_path, body)


# -- rights, dedupe and windows --------------------------------------------------------------------------------------


def test_the_profiles_that_allow_a_dispatch() -> None:
    """Class write: only the development role allows it; read_only, review, merge, security, the analysis, the
    coordinating writes of an orchestrator session (ADR-1012 section 2, ADR-1259 section 5: a dispatch runs code) and
    the hosted orchestrator do not."""
    assert profiles.CLASSES["github.workflow_dispatch"] == profiles.WRITE == profiles.CLASSES["github.rerun"]
    for role, classes in profiles.ROLE_CLASSES.items():
        allowed = "github.workflow_dispatch" in profiles.of_classes(classes)
        assert allowed == (role == "development"), role
    assert "github.workflow_dispatch" not in profiles.COORDINATION_WRITES
    assert "github.rerun" in profiles.COORDINATION_WRITES
    assert "github.workflow_dispatch" not in profiles.ORCHESTRATOR_OPERATIONS


def dispatch_fields(**changes: Any) -> Any:
    params = {**OWN, "repo": "Octo-Org/Hello", "ref": "refs/heads/feature", **changes}
    return op_dedupe.fields_for(
        "github.workflow_dispatch",
        {key: value for key, value in params.items() if value is not None},
        session_id="01930005-0000-7000-8000-000000000001",
        task_id="01930004-0000-7000-8000-000000000001",
        idempotency_key=None,
        extra={"head_sha": "B" * 40},
    )


def test_a_dispatch_is_a_duplicate_only_for_the_same_head_and_inputs_within_ten_minutes() -> None:
    """The coordinator's decision of ADR-1259 section 3: the inputs are a dedupe field, as the digest of their body
    JSON (sorted keys), `{}` when left out."""
    fields = dispatch_fields(inputs={"update": "all", "a": "ü"})
    digest = hashlib.sha256('{"a":"ü","update":"all"}'.encode()).hexdigest()
    assert fields == {"repo": REPO, "workflow": VISUAL, "ref": "feature", "head_sha": "b" * 40, "inputs": digest}
    assert dispatch_fields(inputs={"a": "ü", "update": "all"}) == fields  # the order of the names does not count
    assert dispatch_fields(inputs={"update": "changed"})["inputs"] != digest
    empty = hashlib.sha256(b"{}").hexdigest()
    assert dispatch_fields()["inputs"] == dispatch_fields(inputs={})["inputs"] == empty
    assert op_dedupe.WINDOWS["github.workflow_dispatch"] == hub_types.WINDOWS["github.workflow_dispatch"] == 600
    assert "github.workflow_dispatch" in hub_types.OPERATION_TYPES
