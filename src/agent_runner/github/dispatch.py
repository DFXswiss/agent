"""`github.workflow_dispatch`: start an allowed GitHub Actions workflow on the head branch of a pull request of the task
(ADR-1259; 03-api.md section 9; 05-runner.md section 12.1).

Since ADR-552 a public repository's tests run only on GitHub's runners, and some artefacts only a workflow produces
(the visual baselines of `DFXswiss/app`, the Flutter goldens of `RealUnitCH/app`). This type starts such a workflow
with the token the platform already uses for the task's GitHub operations, built like `github.rerun` (`actions`).

The formal checks (`checks.TYPES`, `dispatch_policy.check`) have refused every workflow that is not on the allowlist,
every name of the hard deny and every release branch, tag or SHA before the pre-check runs.

Pre-check `check` (after the identity resolution):

1. `GET /repos/{r}` (access, `access.repository`);
2. `ref` must be the head branch of an **open** pull request of the session's own task in the same repository: one its
   `github.create_pull_request` operations opened or found (`results.task_pulls`; this device first, the hub's
   registration of the task's operations on other devices only when none of them matches), read at GitHub (`GET
   /pulls/{n}`): state `open`, head repository the repository itself (in any case; a fork's branch never matches, nor a
   deleted fork's `null`) and head branch exactly `ref`. Otherwise `rights_denied` (`NOT_OWN`): another task's pull
   request, a fork's branch, a closed pull request and a branch without a pull request alike. The pull request's head
   commit is the dispatch's `head_sha`;
3. the workflow file must exist on that commit (`GET /contents/.github/workflows/{workflow}?ref=<head_sha>`; `404` or
   a directory -> `not_found`, `NO_WORKFLOW`) and declare the trigger `workflow_dispatch` outside a comment
   (`declares`; else `rights_denied`, `NO_TRIGGER`);
4. the same path on the pull request's base branch (`?ref=<base>`) must hold the same blob (GitHub's `sha` of both
   answers): the allowlist names a file, so a session that rewrote the workflow on its branch would run its own code
   with the repository's secrets. A file the base does not have is `rights_denied` (`NEW`), another blob
   `rights_denied` (`CHANGED`); a person dispatches such a workflow.
   A refusal of these reads that is an access refusal keeps its next step (`reach.refusal`).

The dedupe fields are `repo`, `workflow`, `ref`, `head_sha` (read by the pre-check) and the digest of `inputs` (10
minutes, `contracts/ops/dedupe-fields.json`): a repeated request for the same head with the same inputs within the
window is a duplicate, a new head or other inputs a new operation.

Executor `dispatch`: `POST /repos/{r}/actions/workflows/{workflow}/dispatches` with `ref`, `inputs` (when given) and
`return_run_details: true`. GitHub answers `200` with `workflow_run_id` and the run's `html_url`; an answer without them
(`204`, a GitHub that does not know the flag) leaves `run_id` `null` with `note` (`NO_RUN_ID`) and the workflow's page
as `html_url`. GitHub's refusal - `403` without an access step of `reach`, `409`, `422` (for example an input the
workflow does not declare) - is `rights_denied` (`REFUSED`); an access refusal keeps its next step
(`repo_not_accessible`, `ops.executor`). Result `{run_id, html_url, workflow, ref, head_sha, note?}`.

The run's status and conclusion are read with `github.get_job_logs` (`run_id`: its `runs[0]`) or `github.get_checks`
(`ref` = `head_sha`); no type of its own reads them.
"""

from __future__ import annotations

import base64
import binascii
import re
from typing import Any, cast

from agent_runner.github import access, ops, reach
from agent_runner.github.actions import _same
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.operations import results, rules
from agent_runner.operations.extensions import (
    CheckFailed,
    OperationContext,
    OperationFailed,
    PrecheckRequest,
    PrecheckResult,
)
from agent_runner.sync.runtime import SyncRuntime, runtime

WORKFLOWS = ".github/workflows"
COMMENT_RE = re.compile(r"(^|\s)#.*$", re.MULTILINE)
TRIGGER_RE = re.compile(r"(?<![A-Za-z0-9_-])workflow_dispatch(?![A-Za-z0-9_-])")
NOT_OWN = (
    "The branch is not the head branch of an open pull request of this task in this repository:"
    " github.workflow_dispatch runs a workflow only on the head branch of a pull request this task opened or found"
    " with github.create_pull_request (not a fork's branch)."
)
NO_WORKFLOW = "The workflow file does not exist below .github/workflows on the head of the branch."
NO_TRIGGER = "The workflow does not declare the trigger workflow_dispatch on the head of the branch."
CHANGED = "The workflow file on the branch differs from the one on {base}; a person dispatches a changed workflow."
NEW = "The workflow file does not exist on {base}; a person dispatches a new workflow."
REFUSED = (
    "GitHub refused to start the workflow (for example an input the workflow does not declare, or the account may not"
    " write the repository's actions)."
)
NO_RUN_ID = (
    "GitHub started the workflow but named no run; find it with github.get_checks on head_sha or on the workflow's"
    " page."
)


def declares(text: str) -> bool:
    """Whether the workflow's text names the trigger `workflow_dispatch` outside a comment (any form of `on:`)."""
    return TRIGGER_RE.search(COMMENT_RE.sub("", text)) is not None


async def _own_head(
    github: GitHubClient, repo: str, ref: str, pulls: set[tuple[str, int]]
) -> tuple[int, str, str] | None:
    """The number, head commit and base branch of the first open pull request of `pulls` in `repo` whose head is
    branch `ref` of `repo` itself (module docstring, step 2), else None."""
    for number in sorted(number for name, number in pulls if name == repo.lower()):
        answer = await github.request("GET", f"/repos/{repo}/pulls/{number}")
        pull = ops.obj(answer.data)
        head = ops.obj(pull.get("head"))
        named = head.get("repo")
        head_repo = named.get("full_name") if isinstance(named, dict) else None
        if pull.get("state") == "open" and _same(head_repo, repo, fold=True) and _same(head.get("ref"), ref):
            base = ops.obj(pull.get("base")).get("ref")
            if not isinstance(base, str) or not rules.branch_valid(base):
                raise ops.invalid()
            return number, ops.text(head.get("sha"), ops.SHA_RE), base
    return None


async def _workflow_file(github: GitHubClient, repo: str, workflow: str, ref: str) -> dict[str, Any] | None:
    """GitHub's answer for the workflow file at `ref` (a commit or a branch), None when there is no such file (`404`,
    or a directory of that name, whose listing is a list); an access refusal keeps its next step."""
    path = f"/repos/{repo}/contents/{WORKFLOWS}/{workflow}"
    try:
        answer = await github.request("GET", path, params={"ref": ref})
    except GitHubError as error:
        if error.kind == "not_found":
            return None
        refused = reach.refusal(github, repo, error)
        if refused is not None:
            raise refused from None
        raise
    found = answer.data
    return found if isinstance(found, dict) and found.get("type") == "file" else None


def _text(found: dict[str, Any]) -> str:
    """The text of a workflow file; empty for a file GitHub sends without its content (above 1 MB) or one that is no
    UTF-8 text."""
    content = found.get("content")
    if not isinstance(content, str):
        return ""
    try:
        return base64.b64decode(content).decode("utf-8")
    except (binascii.Error, ValueError):
        return ""


async def check(request: PrecheckRequest) -> PrecheckResult:
    params = request.params
    repo, ref, workflow = str(params["repo"]), str(params["ref"]), str(params["workflow"])
    session = request.session
    storage_key = cast(SyncRuntime, runtime(request.context)).storage_key
    pool = request.context.pool
    async with access.client(request) as github:
        await access.repository(github, repo)
        local = await results.task_pulls(
            request.context, pool, session.task_id, wg_id=session.wg_id, storage_key=storage_key
        )
        head = await _own_head(github, repo, ref, local)
        if head is None:
            every = await results.task_pulls(
                request.context, pool, session.task_id, wg_id=session.wg_id, storage_key=storage_key, hub=True
            )
            head = await _own_head(github, repo, ref, every - local)
        if head is None:
            raise CheckFailed("rights_denied", message=NOT_OWN)
        number, sha, base = head
        found = await _workflow_file(github, repo, workflow, sha)
        if found is None:
            raise CheckFailed("not_found", message=NO_WORKFLOW)
        if not declares(_text(found)):
            raise CheckFailed("rights_denied", message=NO_TRIGGER)
        on_base = await _workflow_file(github, repo, workflow, base)
    if on_base is None:
        raise CheckFailed("rights_denied", message=NEW.format(base=base))
    if ops.text(found.get("sha"), ops.SHA_RE) != ops.text(on_base.get("sha"), ops.SHA_RE):
        raise CheckFailed("rights_denied", message=CHANGED.format(base=base))
    return PrecheckResult(dedupe={"head_sha": sha}, data={"head_sha": sha, "number": number})


async def dispatch(ctx: OperationContext, github: GitHubClient) -> dict[str, Any]:
    repo, ref, workflow = str(ctx.params["repo"]), str(ctx.params["ref"]), str(ctx.params["workflow"])
    body: dict[str, object] = {"ref": ref, "return_run_details": True}
    if "inputs" in ctx.params:
        body["inputs"] = dict(ctx.params["inputs"])
    try:
        answer = await github.request("POST", f"/repos/{repo}/actions/workflows/{workflow}/dispatches", body=body)
    except GitHubError as error:
        # an access refusal (its next step) or a permission a company account's App lacks (its own sentence) is
        # the executor's (`ops._refused`, `reach.refusal`)
        passed_on = reach.refusal(github, repo, error) is not None
        if error.kind not in ("forbidden", "unprocessable", "conflict") or passed_on:
            raise
        raise OperationFailed("rights_denied", message=REFUSED) from None
    result: dict[str, Any] = {
        "run_id": None,
        "html_url": f"{github.web_url}/{repo}/actions/workflows/{workflow}",
        "workflow": workflow,
        "ref": ref,
        "head_sha": str(ctx.data["head_sha"]),
    }
    found = answer.data
    if isinstance(found, dict) and found.get("workflow_run_id") is not None:
        result["run_id"] = ops.integer(found["workflow_run_id"])
        result["html_url"] = ops.text(found.get("html_url"), ops.URL_RE)
    else:
        result["note"] = NO_RUN_ID
    return result


execute = ops.executor(dispatch)
