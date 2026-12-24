"""`github.workflow_dispatch`: start an allowed GitHub Actions workflow on the head branch of a pull request of the task
(ADR-1259; 03-api.md section 9; 05-runner.md section 12.1).

The checks of a public repository's pull request run on GitHub's runners (ADR-552), and some artefacts only a workflow
produces (the visual baselines of `DFXswiss/app`, the Flutter goldens of `RealUnitCH/app`). This type starts such a
workflow with the token the platform already uses for the task's GitHub operations, built like `github.rerun`
(`actions`).

The formal checks have refused every workflow that is not on the allowlist, every name of the hard deny and every
release branch, `refs/` name or SHA before the pre-check runs (`params_invalid`): these rules are part of the
operation's contract (`contracts/workflow-dispatch.json`), which the runner validates as it is
(`agent_runner.operations.contract`); no rule of this package admits a workflow.

Pre-check `check` (after the identity resolution); it reads facts at GitHub and names them, it decides nothing about
the task (rule E-76, ADR-820):

1. the open pull requests whose head is the branch `ref` of the repository itself (`_open_heads`: `GET
   /repos/{r}/pulls?head=<owner>:<ref>&state=open`, one page; of each answer only state `open`, head repository the
   repository itself in any case - a fork's branch never, nor a deleted fork's `null` - and head branch exactly `ref`;
   an access refusal keeps its next step). The repository's default branch is the `default_branch` of the first one's
   base repository, so no read of `GET /repos/{r}` is needed (Review 2 of #1949, rule E-93).
   Their numbers go to the registration as link tags (`dispatch_facts.registration`): whether one of them is a pull
   request of the session's own task is the **hub's** decision from its own links of the task
   (`agent_hub.operations.dispatch`, H4c), never this device's records - the hub refuses another task's pull request, a
   closed one, a fork's branch and a branch without a pull request alike (`rights_denied`, the pipeline names
   `dispatch_facts.NOT_OWN`). Their head commit is the dispatch's `head_sha` (heads that differ: the branch moved while
   it was read, `rights_denied`, `MOVED`). Without such a pull request nothing more is read: `head_sha` is the branch's
   tip (`not_found`, `NO_BRANCH`, for a branch that does not exist) and the registration names no tag;
2. the workflow file must exist on that commit (`GET /contents/.github/workflows/{workflow}?ref=<head_sha>`; `404` or
   a directory -> `not_found`, `NO_WORKFLOW`) and declare the trigger `workflow_dispatch` outside a comment
   (`declares`; else `rights_denied`, `NO_TRIGGER`);
3. the fact `workflow` of the registration (`_own_change`, `_held`, ADR-1259 amendment of 2026-12-21): GitHub's
   comparison `GET /compare/refs/heads/<default_branch>...<head>` lists the files the head changed since its merge
   base with the default branch; the workflow file among them is `dispatch_facts.NEW` when the branch added it and
   `CHANGED` for any other change. Not among them, the head runs the merge base's file, which is `SAME` only when the
   default branch held it as its own state: the comparison in the other direction (`<head>...refs/heads/<default>`)
   shows that the default branch's tip has the same file, or that its first-parent chain leads to the merge base;
   otherwise (a commit of a branch merged into the default branch) `CHANGED`. These two reads replaced the reads of
   `GET /repos/{r}` and of the file on the default branch's tip, which refused a branch once the default branch
   changed the workflow after the branch left it; the second is made only for a file the branch did not change. A
   comparison that cannot tell fails visibly; no common history is `not_found` (`NO_HISTORY`). The allowlist names a
   file, so a session that
   rewrote the workflow on its branch would run its own YAML with the repository's secrets; never the pull request's
   base, which may be another feature branch that changed the workflow (a stacked pull request: its changes are
   changes since the merge base with the default branch). This device refuses nothing by it: the **hub** refuses a
   changed or new workflow (check H4c, rule E-76; `rights_denied`, the pipeline names
   `dispatch_facts.WORKFLOW_CHANGED` or `WORKFLOW_NEW` by the hub's reason), and a person dispatches such a workflow.
   A refusal of these reads that is an access refusal keeps its next step (`reach.refusal`).
4. a pair of the contract's light checks (`contract.light`, `$defs/light`, ADR-1478) is named as the fact `light`:
   the **hub** admits it only for a task in the working mode `coordinator` while its switch is on (check H4c), and
   this device refuses nothing by it.
5. one start per head of a light check (`_started`): for a pair of `contract.light` GitHub's runs of that workflow on
   the head (`GET /actions/workflows/{workflow}/runs?head_sha=<head_sha>`, as the CI controller's `gate_started` and
   `light_started` read them) are read, and a run that is queued, waiting, requested, pending, in progress or completed
   with the conclusion `success` refuses the dispatch (`rights_denied`, `ALREADY_STARTED`, naming the run). A failed,
   cancelled or timed-out run does not hold a retry. A light check started twice on a head lets the workflow's
   concurrency group cancel the first run, whose commit status then stays `error` (evidence of #2602 and #2725: the
   hub's start through the App and a session's start with a person's account 23 to 31 seconds later). This is a fact of
   GitHub like the trigger (step 2), not a decision about the task. A missing workflow (`404`) has no run, as the
   controller reads it; every other failure of the read fails the pre-check (fail closed), an access refusal with its
   next step.

Every branch name this module sends to GitHub is the full ref (`refs/heads/<name>`, `HEADS`): GitHub resolves a bare
name as git does, a tag of the same name first.

The dedupe fields are `repo`, `workflow`, `ref`, `head_sha` (read by the pre-check) and the digest of `inputs` (10
minutes, `contracts/ops/dedupe-fields.json`): a repeated request for the same head with the same inputs within the
window is a duplicate, a new head or other inputs a new operation.

Executor `dispatch` (the dispatch names a branch, and GitHub runs its tip, so the head the pre-check read is held to):

0. the hub decided: its answer named one of the tags of the registration (`dispatch_facts.carried_out`); otherwise -
   a hub that names none, or an older hub that takes no facts - `upstream_error` with `decision_missing` and nothing is
   read or started;
1. `GET /git/ref/heads/{ref}`: a tip other than the checked `head_sha` (a push after the pre-check, also during a quota
   wait), or a branch that is gone, is `rights_denied` (`MOVED`) before anything is started;
2. `POST /repos/{r}/actions/workflows/{workflow}/dispatches` with `ref` as `refs/heads/<ref>`, `inputs` (when
   given) and `return_run_details: true`. GitHub's refusal - `403` without an access step of `reach`, `409`, `422`
   (for example an input the workflow does not declare) - is `rights_denied` (`REFUSED`); an access refusal keeps its
   next step
   (`repo_not_accessible`, `ops.executor`);
3. GitHub answers `200` with `workflow_run_id` and the run's `html_url`: the run is read once (`GET
   /actions/runs/{id}`); a run of another head (a push between steps 1 and 2) is cancelled (`POST
   /actions/runs/{id}/cancel`) and the operation fails `rights_denied` naming the run (`OTHER_HEAD`, or
   `NOT_CANCELLED` with its URL when the cancel failed). A run whose head GitHub does not name yet is kept and the
   result names it in `note` (`UNCONFIRMED`): the hub judges its head from the runs and checks it synchronizes. An
   answer without a run (`204`, an older GitHub Enterprise Server) leaves `run_id` `null` with `note` (`NO_RUN_ID`)
   and the workflow's page as `html_url`; there only step 1 holds the head, so a push in the moment between steps 1
   and 2 is not caught.

Result `{run_id, html_url, workflow, ref, head_sha, note?}`.

The run's status and conclusion are read with `github.get_job_logs` (`run_id`: its `runs[0]`) or `github.get_checks`
(`ref` = `head_sha`); no type of its own reads them.
"""

from __future__ import annotations

import base64
import binascii
import re
from typing import Any
from urllib.parse import quote

from agent_runner.github import access, actions, dispatch_facts, ops, reach
from agent_runner.github.actions import _same
from agent_runner.github.client import GitHubClient, GitHubError, refused_here
from agent_runner.operations import contract, rules
from agent_runner.operations.extensions import (
    CheckFailed,
    OperationContext,
    OperationFailed,
    PrecheckRequest,
    PrecheckResult,
)

WORKFLOWS = ".github/workflows"
COMMENT_RE = re.compile(r"(^|\s)#.*$", re.MULTILINE)
TRIGGER_RE = re.compile(r"(?<![A-Za-z0-9_-])workflow_dispatch(?![A-Za-z0-9_-])")
MAX_PULLS = 20
"""The most pull requests one registration names (`dispatch_pull.tags`, `maxItems` of the contract)."""
HEADS = "refs/heads/"
"""The prefix of a branch's full ref: every name of a branch this module sends to GitHub is fully qualified."""
NOT_OWN = dispatch_facts.NOT_OWN
CHANGED = dispatch_facts.WORKFLOW_CHANGED
NEW = dispatch_facts.WORKFLOW_NEW
NO_BRANCH = "The branch does not exist in the repository."
NO_WORKFLOW = "The workflow file does not exist below .github/workflows on the head of the branch."
NO_TRIGGER = "The workflow does not declare the trigger workflow_dispatch on the head of the branch."
NO_HISTORY = "The branch shares no history with the repository's default branch."
CUT = (
    "The branch changes too many files to tell whether it changed the workflow file; a person dispatches the workflow."
)
MAX_FILES = 300
"""The most files GitHub lists in a comparison; a list of that length may be cut (`_own_change`)."""
MAX_COMMITS = 100
"""The most commits one page of a comparison lists (`per_page`); more cannot be walked in one read (`_held`)."""
UNTOLD = (
    "The default branch moved more than 100 commits since the branch left it, and changed the workflow file or too many"
    " files to tell, so it cannot be told whether the branch left it at a state it held; merge the default branch into"
    " the branch and ask again."
)
REFUSED = (
    "GitHub refused to start the workflow (for example an input the workflow does not declare, or the account may not"
    " write the repository's actions)."
)
MOVED = "The branch moved after the check (its tip is no longer the head that was checked); ask again."
OTHER_HEAD = "GitHub started run {run_id} on {head} instead of the checked head; the platform cancelled it. Ask again."
NOT_CANCELLED = (
    "GitHub started run {run_id} on {head} instead of the checked head, and cancelling it failed: cancel it by hand"
    " ({url}) and ask again."
)
UNCONFIRMED = (
    "GitHub started run {run_id}, whose head GitHub did not name yet; it was not cancelled. Its checks count for the"
    " head they name, which github.get_checks on head_sha shows."
)
NO_RUN_ID = (
    "GitHub started the workflow but named no run; find it with github.get_checks on head_sha or on the workflow's"
    " page."
)
ALREADY_STARTED = (
    "The light check {workflow} already has a queued, running or passed run on this head ({url}): a light check starts"
    " once per head, and while the review records decide the hub starts it on the clean Review 1 record; only a"
    " failed, cancelled or timed-out run may be started again."
)
MAX_RUNS = 100
"""The most runs of one workflow on one head one read lists (`per_page`, GitHub's largest page; `_started`)."""


def declares(text: str) -> bool:
    """Whether the workflow's text names the trigger `workflow_dispatch` outside a comment (any form of `on:`)."""
    return TRIGGER_RE.search(COMMENT_RE.sub("", text)) is not None


async def _open_heads(github: GitHubClient, repo: str, ref: str) -> tuple[list[tuple[int, str]], dict[str, Any]]:
    """The number and head commit of every open pull request whose head is branch `ref` of `repo` itself (module
    docstring, step 1), at most `MAX_PULLS`, in GitHub's order, and the repository answer of the first one's base (`{}`
    without one), which names the default branch; an access refusal keeps its next step."""
    owner = repo.split("/", 1)[0]
    query: dict[str, str | int] = {"head": f"{owner}:{ref}", "state": "open", "per_page": MAX_PULLS}
    try:
        answer = await github.request("GET", f"/repos/{repo}/pulls", params=query)
    except GitHubError as error:
        refused = reach.refusal(github, repo, error)
        if refused is not None:
            raise refused from None
        raise
    found: list[tuple[int, str]] = []
    base: dict[str, Any] = {}
    for item in answer.data if isinstance(answer.data, list) else []:
        pull = ops.obj(item)
        head = ops.obj(pull.get("head"))
        named = head.get("repo")
        head_repo = named.get("full_name") if isinstance(named, dict) else None
        if pull.get("state") == "open" and _same(head_repo, repo, fold=True) and _same(head.get("ref"), ref):
            found.append((ops.integer(pull.get("number")), ops.text(head.get("sha"), ops.SHA_RE)))
            base = base or ops.obj(ops.obj(pull.get("base")).get("repo"))
    return found[:MAX_PULLS], base


def _default_branch(found: dict[str, Any]) -> str:
    """The repository's default branch of GitHub's answer (`invalid_response` when it names none)."""
    branch = found.get("default_branch")
    if not isinstance(branch, str) or not rules.branch_valid(branch):
        raise ops.invalid()
    return branch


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
    async with access.client(request) as github:
        heads, base = await _open_heads(github, repo, ref)
        if not heads:
            # no pull request of the branch: the hub refuses (no tag); its tip only keys the dedupe slot
            tip = await _tip(github, repo, ref)
            if tip is None:
                raise CheckFailed("not_found", message=NO_BRANCH)
            return PrecheckResult(dedupe={"head_sha": tip}, data={"head_sha": tip, dispatch_facts.DATA: []})
        shas = {sha for _number, sha in heads}
        if len(shas) != 1:
            raise CheckFailed("rights_denied", message=MOVED)
        sha = shas.pop()
        numbers = [number for number, _sha in heads]
        default = _default_branch(base)
        found = await _workflow_file(github, repo, workflow, sha)
        if found is None:
            raise CheckFailed("not_found", message=NO_WORKFLOW)
        if not declares(_text(found)):
            raise CheckFailed("rights_denied", message=NO_TRIGGER)
        compared = await _own_change(github, repo, default, sha, workflow)
        light = contract.light(params)
        started = await _started(github, repo, workflow, sha) if light else None
    if started is not None:
        raise CheckFailed("rights_denied", message=ALREADY_STARTED.format(workflow=workflow, url=started))
    data: dict[str, Any] = {
        "head_sha": sha,
        dispatch_facts.DATA: numbers,
        dispatch_facts.WORKFLOW: compared,
    }
    if light:
        data[dispatch_facts.LIGHT] = True  # a fact for the hub's check H4c (ADR-1478); the mode is the hub's decision
    return PrecheckResult(dedupe={"head_sha": sha}, data={**data, dispatch_facts.BASE: default})


async def _started(github: GitHubClient, repo: str, workflow: str, sha: str) -> str | None:
    """The web address of a run of `workflow` on the commit `sha` that holds a second start (module docstring, step
    5): not completed, or completed with the conclusion `success`; None when every run there failed, was cancelled or
    timed out, or there is none. A state GitHub may add later counts as not completed, so it holds as well (fail
    closed). One page of at most `MAX_RUNS` runs, newest first; a missing workflow (`404`) has none, as the CI
    controller reads it (`gate_started`, `light_started`); an access refusal keeps its next step, any other failure is
    passed on."""
    query: dict[str, str | int] = {"head_sha": sha, "per_page": MAX_RUNS}
    try:
        answer = await github.request("GET", f"/repos/{repo}/actions/workflows/{workflow}/runs", params=query)
    except GitHubError as error:
        if error.kind == "not_found":
            return None
        refused = reach.refusal(github, repo, error)
        if refused is not None:
            raise refused from None
        raise
    runs = ops.obj(answer.data).get("workflow_runs")
    if not isinstance(runs, list):
        raise ops.invalid()
    for item in runs:
        run = ops.obj(item)
        if run.get("status") == "completed" and run.get("conclusion") != "success":
            continue  # failed, cancelled, timed out: a retry may start
        return ops.text(run.get("html_url"), ops.URL_RE)
    return None


async def _own_change(github: GitHubClient, repo: str, default: str, sha: str, workflow: str) -> str:
    """The fact `workflow` (module docstring, step 3).

    - The branch's own change: GitHub's comparison of the default branch with the head `sha`
      (`GET /compare/refs/heads/<default>...<sha>`) lists the files the head changed since its merge base. The workflow
      file among them as `added` or `copied` is `NEW`, with any other status, also as the former name of a rename,
      `CHANGED`; not among them, or only as the source of a copy, the head's file is the merge base's.
    - A state the default branch held (`_held`, Review 2 of #1949): only then the merge base's file is `SAME`; else
      `CHANGED`, because the head runs a file the default branch never held as its own state.

    A comparison that cannot tell is a visible failure, never a fact: without a merge base or a file list
    `invalid_response`, a list GitHub may have cut `size_exceeded`, no common history `not_found`."""
    name = f"{WORKFLOWS}/{workflow}"
    mine = await _compare(github, repo, f"{quote(f'{HEADS}{default}', safe='/')}...{sha}", 1)
    files = _files(mine)
    if files is None:
        raise CheckFailed("size_exceeded", message=CUT)
    for entry in files:
        if entry.get("filename") == name:
            added = entry.get("status") in ("added", "copied")
            return dispatch_facts.NEW if added else dispatch_facts.CHANGED
        if entry.get("previous_filename") == name and entry.get("status") != "copied":
            return dispatch_facts.CHANGED  # renamed away; the source of a copy stays as it was
    return await _held(github, repo, f"{sha}...{quote(f'{HEADS}{default}', safe='/')}", _merge_base(mine), name)


async def _held(github: GitHubClient, repo: str, basehead: str, since: str, name: str) -> str:
    """`SAME` when the merge base's file `name` is a state the default branch held, else `CHANGED` (`_own_change`).

    GitHub's comparison of the head with the default branch (`GET /compare/<sha>...refs/heads/<default>`, the other
    direction) lists what the default branch did since the same merge base `since`. The file not among its files is
    the file of the default branch's tip. Otherwise the merge base must be on the default branch's first-parent chain:
    from the tip, the first parent of each listed commit leads to `since`. A merge base off that chain is a commit of a
    branch merged into the default branch, a state the default branch never held. The walk assumes that every commit
    on that chain was a state of the default branch, which holds for merge commits and squashes; a rebase merge, a
    fast-forward or a direct push of several commits breaks it, and the comparisons cannot tell such a commit apart
    without another read (rule E-93): ADR-1259, amendment of 2026-12-21, names that risk. A list of files that may be
    cut leads to the walk. More commits than one page lists (`total_commits` above `MAX_COMMITS`) fail `size_exceeded`
    (`UNTOLD`); a count that does not match the list, an answer without a unique tip, a first-parent chain that cycles,
    or another merge base fail `invalid_response`."""
    theirs = await _compare(github, repo, basehead, MAX_COMMITS)
    if _merge_base(theirs) != since:
        raise ops.invalid()
    files = _files(theirs)
    if files is not None and all(name not in (item.get("filename"), item.get("previous_filename")) for item in files):
        return dispatch_facts.SAME
    commits = theirs.get("commits")
    total = theirs.get("total_commits")
    if not isinstance(commits, list) or type(total) is not int:
        raise ops.invalid()
    if total > MAX_COMMITS:
        raise CheckFailed("size_exceeded", message=UNTOLD)
    if total != len(commits):
        raise ops.invalid()
    parents: dict[str, list[str]] = {}
    for item in commits:
        commit = ops.obj(item)
        listed = [ops.text(ops.obj(parent).get("sha"), ops.SHA_RE) for parent in commit.get("parents") or []]
        parents[ops.text(commit.get("sha"), ops.SHA_RE)] = listed
    tips = set(parents) - {parent for listed in parents.values() for parent in listed}
    if len(tips) != 1:
        raise ops.invalid()
    current = tips.pop()
    for _step in range(len(parents) + 1):  # a chain visits each listed commit at most once; more is a cycle
        if current == since:
            return dispatch_facts.SAME
        first = parents.get(current)
        if not first:
            return dispatch_facts.CHANGED  # off the first-parent chain: a merged branch's commit
        current = first[0]
    raise ops.invalid()


async def _compare(github: GitHubClient, repo: str, basehead: str, per_page: int) -> dict[str, Any]:
    """GitHub's comparison `basehead` (`GET /compare/{basehead}`, `per_page` commits); no common history is
    `not_found` (`NO_HISTORY`), an access refusal keeps its next step."""
    try:
        answer = await github.request("GET", f"/repos/{repo}/compare/{basehead}", params={"per_page": per_page})
    except GitHubError as error:
        if error.kind == "not_found":
            raise CheckFailed("not_found", message=NO_HISTORY) from None
        refused = reach.refusal(github, repo, error)
        if refused is not None:
            raise refused from None
        raise
    return ops.obj(answer.data)


def _merge_base(compared: dict[str, Any]) -> str:
    """The merge base a comparison names (`invalid_response` without one)."""
    return ops.text(ops.obj(compared.get("merge_base_commit")).get("sha"), ops.SHA_RE)


def _files(compared: dict[str, Any]) -> list[dict[str, Any]] | None:
    """The files a comparison lists, None when GitHub may have cut the list (`MAX_FILES`); `invalid_response` without
    a list."""
    files = compared.get("files")
    if not isinstance(files, list):
        raise ops.invalid()
    return None if len(files) >= MAX_FILES else [ops.obj(item) for item in files]


async def _tip(github: GitHubClient, repo: str, ref: str) -> str | None:
    """The commit branch `ref` points to now (`GET /git/ref/heads/{ref}`), None for a branch that is gone."""
    try:
        answer = await github.request("GET", f"/repos/{repo}/git/ref/heads/{quote(ref, safe='/')}")
    except GitHubError as error:
        if error.kind == "not_found":
            return None
        raise
    return ops.text(ops.obj(ops.obj(answer.data).get("object")).get("sha"), ops.SHA_RE)


async def _cancelled(github: GitHubClient, repo: str, run_id: int) -> bool:
    """Whether GitHub took the cancel of the run (`POST /actions/runs/{id}/cancel`)."""
    try:
        await github.request("POST", f"/repos/{repo}/actions/runs/{run_id}/cancel", body={})
    except GitHubError:
        return False
    return True


async def _guard_run(github: GitHubClient, repo: str, run_id: int, url: str, checked: str) -> str | None:
    """The run GitHub started must be of the checked head: a run of another head is cancelled and the operation fails
    `rights_denied` with a sentence that names the run (module docstring, executor step 3). A run whose head cannot be
    read yet (GitHub answers the dispatch before every replica lists the run: no run, or none with a head) is neither
    refused nor cancelled and the device does not read it again (E-76, E-93): the answer is `UNCONFIRMED` as the
    result's `note`, and the hub judges the run's head from the runs and checks of the head it synchronizes, like every
    check of the head (amendment of 2026-12-23, evidence run of #2149). None for a run of the checked head."""
    try:
        run = await actions.read_run(github, repo, run_id, OperationFailed)
        head = ops.text(run.get("head_sha"), ops.SHA_RE)
    except (GitHubError, OperationFailed):
        return UNCONFIRMED.format(run_id=run_id)
    if head == checked:
        return None
    done = await _cancelled(github, repo, run_id)
    template = OTHER_HEAD if done else NOT_CANCELLED
    raise OperationFailed("rights_denied", message=template.format(run_id=run_id, head=head, url=url))


async def dispatch(ctx: OperationContext, github: GitHubClient) -> dict[str, Any]:
    # the hub decided that the branch belongs to a pull request of the task (ADR-1259 section 3); nothing without it
    dispatch_facts.carried_out(ctx.operation.checked, ctx.operation.registration)
    repo, ref, workflow = str(ctx.params["repo"]), str(ctx.params["ref"]), str(ctx.params["workflow"])
    checked = str(ctx.data["head_sha"])
    if await _tip(github, repo, ref) != checked:  # a push after the pre-check: its workflow file was never checked
        raise OperationFailed("rights_denied", message=MOVED)
    # the full ref: a bare name GitHub may resolve to a tag of the same name (git's order) or to `heads/<name>`
    body: dict[str, object] = {"ref": f"{HEADS}{ref}", "return_run_details": True}
    if "inputs" in ctx.params:
        body["inputs"] = dict(ctx.params["inputs"])
    try:
        answer = await github.request("POST", f"/repos/{repo}/actions/workflows/{workflow}/dispatches", body=body)
    except GitHubError as error:
        # an access refusal (its next step) or a permission a company account's App lacks (its own sentence) is
        # the executor's (`ops._refused`, `reach.refusal`)
        passed_on = refused_here(error) or reach.refusal(github, repo, error) is not None
        if error.kind not in ("forbidden", "unprocessable", "conflict") or passed_on:
            raise
        raise OperationFailed("rights_denied", message=REFUSED) from None
    result: dict[str, Any] = {
        "run_id": None,
        "html_url": f"{github.web_url}/{repo}/actions/workflows/{workflow}",
        "workflow": workflow,
        "ref": ref,
        "head_sha": checked,
    }
    found = answer.data
    if isinstance(found, dict) and found.get("workflow_run_id") is not None:
        result["run_id"] = run_id = ops.integer(found["workflow_run_id"])
        result["html_url"] = url = ops.text(found.get("html_url"), ops.URL_RE)
        unconfirmed = await _guard_run(github, repo, run_id, url, checked)
        if unconfirmed is not None:
            result["note"] = unconfirmed
    else:
        result["note"] = NO_RUN_ID
    return result


execute = ops.executor(dispatch)
