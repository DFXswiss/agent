"""GitHub Actions: the logs of failed jobs and the re-run of a run (ADR-552; 03-api.md section 9; 05-runner.md
section 12.1).

The checks of a public repository's pull request run on GitHub's runners (ADR-552). The log of a job needs a sign-in at
GitHub (its web page and the log endpoints), and so does a re-run; these two types give a session both with the token
the platform already uses for the task's GitHub operations.

`github.get_job_logs` (read; pre-check `precheck.repo_access`, so read access to the repository is enough):

1. the runs: `run_id` -> `GET /repos/{r}/actions/runs/{run_id}`; `number` -> the head commit of the pull request
   (`GET /pulls/{n}`), `ref` -> the commit it names (`GET /commits/{ref}`; `404`/`422` -> `not_found`), then the runs
   of that commit, newest first (`GET /actions/runs?head_sha=<sha>`; at most `RUNS_SHOWN`, `truncated` when there were
   more) - the runs of a pull request from a fork are in the repository the pull request goes to. For `number` and
   `ref` the hub's mirror is asked first (`mirror.runs`, ADR-2032 S9e): while it keeps the runs current it names the
   commit, its runs and which of them have a failed job, and step 2 reads the jobs of those alone;
2. the jobs of each run (`GET /actions/runs/{id}/jobs`, the latest attempt) and of them the **failed** ones: finished
   with a conclusion other than `success`, `neutral` or `skipped` (as `github.get_checks` counts a failure), and
   whose name contains `job` (any case) when it is given; at most `JOBS_SHOWN` (`truncated`). A job names its steps
   that did not succeed (`steps`, a step that ran out of time is `timed_out` or `cancelled`);
3. the log of each failed job: `GET /actions/jobs/{id}/logs`, which GitHub answers with a redirect to the plain text
   log; the client follows it without the token (`client.log_allowed`) and streams the log through `LogSink` into
   `joblogs.Excerpt` (off the event loop, `bulkio.run`), at most `LOG_BYTES` (a longer log is read up to there: `cut`).
   A log GitHub no longer has (`404`, `410`) is `log: "missing"`. The excerpts of all jobs together hold at most
   `TOTAL_BYTES` (each job at most `joblogs.JOB_BYTES`, the later ones what is left); a job whose turn finds less than
   `MIN_BYTES` left is not read (`log: "skipped"`, `truncated`).

Result `{head_sha, runs: [{id, name, event, status, conclusion, run_attempt, html_url}], jobs: [{id, run_id, name,
conclusion, html_url, steps: [{name, conclusion}], log, excerpts: [{line, text}], cut}], truncated}`.

`github.rerun` (write; pre-check `rerun_check` after the identity resolution):

1. `GET /repos/{r}` (access, `access.repository`; no fork: the runs are the repository's own) and the run (`GET
   /actions/runs/{run_id}`, `404` -> `not_found`); a run that has not finished (`status` other than `completed`) is
   `rights_denied` (`RUNNING`);
2. the run's facts for the hub, which decides whether a session may re-run it (`rerun_facts`, ADR-3800; rule E-76,
   check H4d); the device refuses nothing by them, except towards a hub before `limits.api` 20, where only a run of
   the task's own is re-run (`rerun_facts.older_hub`). `own`: the run belongs to a pull request of the session's
   own task, one its `github.create_pull_request` operations
   opened or found (`results.task_pulls`; this device first, the hub's registration of the task's operations on
   other devices only when none of them matches). Each such pull request of `repo` is read at GitHub (`GET
   /pulls/{n}`): its head repository must be the run's (`head_repository.full_name`) and its head branch the run's
   (`head_branch`) or its head commit the run's (`head_sha`), so also an earlier run of that branch counts. A side
   without a value never matches (GitHub answers `null` for the repository of a deleted fork; two missing names are
   no match). The run's own `pull_requests` list is never trusted (GitHub leaves it empty for a fork, and anybody may
   push a branch of that name elsewhere). For another run whose branch name could be a tag's the refs of that name
   are read (`GET /git/ref/tags/{b}`, then `GET /git/ref/heads/{b}`, `_tag`). The pre-check data names the run's
   attempt; the dedupe fields are `repo`, `run_id`, `run_attempt` and `jobs` (`failed` for `failed_only`, the
   default, else `all`; 24 h): a repeated request for the same attempt is a duplicate, the re-run of a later attempt
   a new operation.

Executor: the run is read again. An attempt above the pre-check's means that an earlier attempt of this operation
started the re-run and its answer was lost: success. Otherwise a run that is no longer finished is `rights_denied`
(`RUNNING`), else `POST /actions/runs/{id}/rerun-failed-jobs` (`failed_only`, the default) or `.../rerun`. GitHub's
refusal - `403` without an access step of `reach` (the run cannot be re-run, or the account may not write the
repository's actions), `409`, `422` - is `rights_denied` (`REFUSED`); an access refusal keeps its next step
(`repo_not_accessible`, `ops.executor`). Result `{run_id, run_attempt, failed_only, html_url}`: the attempt the re-run
starts.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, cast
from urllib.parse import quote

from agent_runner import bulkio
from agent_runner.github import access, joblogs, mirror, objects, ops, reach, rerun_facts
from agent_runner.github.client import GitHubClient, GitHubError, log_allowed, refused_here
from agent_runner.github.merge import GOOD_CONCLUSIONS, NAME_LENGTH, WORD_RE
from agent_runner.operations import results
from agent_runner.operations.extensions import (
    CheckFailed,
    OperationContext,
    OperationFailed,
    PrecheckRequest,
    PrecheckResult,
)
from agent_runner.sync.runtime import SyncRuntime, runtime

RUNS_SHOWN = 20
JOBS_SHOWN = 20
STEPS_SHOWN = 20
TOTAL_BYTES = 8 * joblogs.JOB_BYTES
MIN_BYTES = joblogs.JOB_BYTES // 4
LOG_BYTES = 64 * 1024 * 1024
"""How much of one job log is read; GitHub keeps the logs of a job far below this in practice."""
EVENT_RE = re.compile(r"^[a-z_]{1,64}$")
RUNNING = "The run has not finished yet; wait for it (github.get_checks) and re-run it when it has finished."
REFUSED = (
    "GitHub refused the re-run (the run cannot be re-run, for example it has no failed jobs or is too old, or the"
    " account may not write the repository's actions)."
)
NO_RUN = "The workflow run does not exist in the repository."
NO_REF = "The ref does not exist in the repository."


class LogFull(Exception):
    """The log reached `LOG_BYTES`; the rest is not read."""


class LogSink:
    """Takes the pieces of one job log and feeds them to its `Excerpt` in pieces of `bulkio.PIECE_BYTES`, each off the
    event loop (`bulkio.run`), at most `LOG_BYTES` in all (`LogFull` then)."""

    def __init__(self, excerpt: joblogs.Excerpt, limit: int) -> None:
        self.excerpt, self.limit = excerpt, limit
        self.buffer = bytearray()
        self.taken = 0

    async def write(self, chunk: bytes) -> None:
        piece = chunk[: self.limit - self.taken]
        self.taken += len(piece)
        self.buffer += piece
        if len(piece) < len(chunk):
            await self.flush()
            raise LogFull
        if len(self.buffer) >= bulkio.PIECE_BYTES:
            await self.flush()

    async def flush(self) -> None:
        data = bytes(self.buffer)
        self.buffer.clear()
        await bulkio.run(self.excerpt.feed, data)


def _conclusion(value: object) -> str | None:
    return None if value is None else ops.text(value, WORD_RE)


def run_entry(value: object) -> dict[str, Any]:
    """A run of GitHub's answer in the result's form (an answer that does not fit is `invalid_response`)."""
    run = ops.obj(value)
    return {
        "id": ops.integer(run.get("id")),
        "name": str(run.get("name") or "")[:NAME_LENGTH] or "workflow",
        "event": ops.text(run.get("event"), EVENT_RE),
        "status": ops.text(run.get("status"), WORD_RE),
        "conclusion": _conclusion(run.get("conclusion")),
        "run_attempt": ops.integer(run.get("run_attempt")),
        "html_url": ops.text(run.get("html_url"), ops.URL_RE),
    }


async def read_run(github: GitHubClient, repo: str, run_id: int, failure: Callable[..., Exception]) -> dict[str, Any]:
    """`GET /actions/runs/{run_id}`; a run GitHub does not know is `failure("not_found")`."""
    try:
        answer = await github.request("GET", f"/repos/{repo}/actions/runs/{run_id}")
    except GitHubError as error:
        if error.kind == "not_found":
            raise failure("not_found", message=NO_RUN) from None
        raise
    return ops.obj(answer.data)


async def _head(github: GitHubClient, repo: str, params: Any) -> str:
    """The commit whose runs are read: the head of pull request `number`, or the commit `ref` names."""
    if "number" in params:
        answer = await github.request("GET", f"/repos/{repo}/pulls/{int(params['number'])}")
        return ops.text(ops.obj(ops.obj(answer.data).get("head")).get("sha"), ops.SHA_RE)
    try:
        return await objects.commit_sha(github, repo, str(params["ref"]))
    except GitHubError as error:
        if error.kind in ("not_found", "unprocessable"):
            raise OperationFailed("not_found", message=NO_REF) from None
        raise


async def _runs(
    ctx: OperationContext, github: GitHubClient, repo: str
) -> tuple[str, list[dict[str, Any]], bool, set[int]]:
    """The head commit, its runs (newest first, at most `RUNS_SHOWN`), whether there were more, and the runs whose jobs
    are read: every run, or of the hub's (`mirror.runs`) those with a failed job."""
    params = ctx.params
    if "run_id" in params:
        run = await read_run(github, repo, int(params["run_id"]), OperationFailed)
        found_run = run_entry(run)
        return ops.text(run.get("head_sha"), ops.SHA_RE), [found_run], False, {found_run["id"]}
    named = int(params["number"]) if "number" in params else str(params["ref"])
    kept = await mirror.runs(mirror.Asker(ctx, github), repo, named)
    if kept is not None:
        listed_here = [ops.obj(item) for item in kept["runs"]]
        runs = [run_entry(item) for item in listed_here[:RUNS_SHOWN]]
        failed = {run["id"] for run, item in zip(runs, listed_here, strict=False) if item.get("failed") is not False}
        return ops.text(kept.get("head_sha"), ops.SHA_RE), runs, ops.integer(kept.get("total")) > len(runs), failed
    sha = await _head(github, repo, params)
    query: dict[str, str | int] = {"head_sha": sha, "per_page": 100}
    answer = await github.request("GET", f"/repos/{repo}/actions/runs", params=query)
    found = ops.obj(answer.data)
    listed, total = found.get("workflow_runs"), found.get("total_count")
    if not isinstance(listed, list) or not isinstance(total, int):
        raise ops.invalid()
    runs = [run_entry(item) for item in listed[:RUNS_SHOWN]]
    return sha, runs, total > len(runs), {run["id"] for run in runs}


def _steps(value: object) -> list[dict[str, Any]]:
    """The steps of a job that did not succeed (`STEPS_SHOWN`)."""
    found = []
    for item in value if isinstance(value, list) else []:
        step = ops.obj(item)
        conclusion = _conclusion(step.get("conclusion"))
        if step.get("status") == "completed" and conclusion not in GOOD_CONCLUSIONS:
            found.append({"name": str(step.get("name") or "")[:NAME_LENGTH] or "step", "conclusion": conclusion})
    return found[:STEPS_SHOWN]


def _failed(value: object, run_id: int, wanted: str | None) -> dict[str, Any] | None:
    """A failed job of GitHub's answer in the result's form (without its log), None for any other job."""
    job = ops.obj(value)
    name = str(job.get("name") or "")[:NAME_LENGTH] or "job"
    conclusion = _conclusion(job.get("conclusion"))
    if job.get("status") != "completed" or conclusion in GOOD_CONCLUSIONS:
        return None
    if wanted is not None and wanted.casefold() not in name.casefold():
        return None
    return {
        "id": ops.integer(job.get("id")),
        "run_id": run_id,
        "name": name,
        "conclusion": conclusion,
        "html_url": ops.text(job.get("html_url"), ops.URL_RE),
        "steps": _steps(job.get("steps")),
    }


async def _log(github: GitHubClient, repo: str, job: dict[str, Any], size: int) -> None:
    """Read the log of `job` and add `log`, `excerpts` and `cut` to it (module docstring, step 3)."""
    excerpt = joblogs.Excerpt(size=size)
    sink = LogSink(excerpt, LOG_BYTES)
    path = f"/repos/{repo}/actions/jobs/{job['id']}/logs"
    try:
        await github.download(path, sink.write, max_bytes=2 * LOG_BYTES, allowed=log_allowed)
        await sink.flush()
    except LogFull:
        excerpt.cut = True
    except GitHubError as error:
        if error.kind not in ("not_found", "gone"):
            raise
        job.update(log="missing", excerpts=[], cut=False)
        return
    excerpts, cut = excerpt.finish()
    job.update(log="read", excerpts=excerpts, cut=cut)


async def get_job_logs(ctx: OperationContext, github: GitHubClient) -> dict[str, Any]:
    repo = str(ctx.params["repo"])
    wanted = ctx.params.get("job")
    sha, runs, truncated, failed = await _runs(ctx, github, repo)
    jobs: list[dict[str, Any]] = []
    for run in runs:
        if run["id"] not in failed:
            continue
        for item in await github.items(f"/repos/{repo}/actions/runs/{run['id']}/jobs", key="jobs"):
            found = _failed(item, run["id"], wanted)
            if found is not None:
                jobs.append(found)
    truncated = truncated or len(jobs) > JOBS_SHOWN
    jobs = jobs[:JOBS_SHOWN]
    left = TOTAL_BYTES
    for job in jobs:
        size = min(joblogs.JOB_BYTES, left)
        if size < MIN_BYTES:
            job.update(log="skipped", excerpts=[], cut=True)
            truncated = True
            continue
        await _log(github, repo, job, size)
        left -= sum(len(item["text"].encode("utf-8")) + 1 for item in job["excerpts"])
    return {"head_sha": sha, "runs": runs, "jobs": jobs, "truncated": truncated}


def _named(value: object) -> str | None:
    """A non-empty text of GitHub's answer, else None (a deleted fork's repository is `null`)."""
    return value if isinstance(value, str) and value else None


def _same(left: object, right: object, *, fold: bool = False) -> bool:
    """Both sides name the same non-empty text (`fold`: without case, for repository names); a missing side never
    matches, so two missing values are no match."""
    first, second = _named(left), _named(right)
    if first is None or second is None:
        return False
    return first.lower() == second.lower() if fold else first == second


async def _own_pull(github: GitHubClient, repo: str, run: dict[str, Any], pulls: set[tuple[str, int]]) -> bool:
    """Whether the run belongs to one of `pulls` (module docstring, `github.rerun` step 2): the same head repository,
    and the same head branch or head commit - each only when both sides name one."""
    found = run.get("head_repository")
    run_repo = found.get("full_name") if isinstance(found, dict) else None
    for number in sorted(number for name, number in pulls if name == repo.lower()):
        answer = await github.request("GET", f"/repos/{repo}/pulls/{number}")
        head = ops.obj(ops.obj(answer.data).get("head"))
        named = head.get("repo")
        pull_repo = named.get("full_name") if isinstance(named, dict) else None
        if not _same(pull_repo, run_repo, fold=True):
            continue
        if _same(head.get("ref"), run.get("head_branch")) or _same(head.get("sha"), run.get("head_sha")):
            return True
    return False


async def _ref(github: GitHubClient, repo: str, kind: str, name: str) -> bool | None:
    """Whether the ref `kind` (`tags`, `heads`) of that name exists; None when GitHub does not let the account see
    it. Another failure is the pre-check's (`access.client`)."""
    try:
        await github.request("GET", f"/repos/{repo}/git/ref/{kind}/{quote(name, safe='/')}")
    except GitHubError as error:
        if error.kind == "not_found":
            return False
        if error.kind == "forbidden":
            return None
        raise
    return True


async def _tag(github: GitHubClient, repo: str, name: str) -> bool | None:
    """Whether a tag has the name of the run's branch: GitHub names a tag's run by it as well. False only when the
    branch exists and no tag does, None when neither is known (`rerun_facts`)."""
    tag = await _ref(github, repo, "tags", name)
    if tag is not False:
        return tag
    return False if await _ref(github, repo, "heads", name) else None


async def rerun_check(request: PrecheckRequest) -> PrecheckResult:
    repo, run_id = str(request.params["repo"]), int(request.params["run_id"])
    session = request.session
    storage_key = cast(SyncRuntime, runtime(request.context)).storage_key
    pool = request.context.pool
    async with access.client(request) as github:
        await access.repository(github, repo)
        try:
            run = await read_run(github, repo, run_id, CheckFailed)
        except GitHubError as error:  # an App without the Actions permission: the access refusal with its next step
            refused = reach.refusal(github, repo, error)
            if refused is not None:
                try:
                    raise refused from None
                finally:  # no cycle with its traceback (`GitHubClient._ask`)
                    del refused
            raise
        attempt = ops.integer(run.get("run_attempt"))
        if run.get("status") != "completed":
            raise CheckFailed("rights_denied", message=RUNNING)
        local = await results.task_pulls(
            request.context, pool, session.task_id, wg_id=session.wg_id, storage_key=storage_key
        )
        own = await _own_pull(github, repo, run, local)
        if not own:
            every = await results.task_pulls(
                request.context, pool, session.task_id, wg_id=session.wg_id, storage_key=storage_key, hub=True
            )
            own = await _own_pull(github, repo, run, every - local)
        found = rerun_facts.facts(repo, run, own=own)
        if rerun_facts.reads_tag(found):
            found["tag"] = await _tag(github, repo, found["branch"])
        elif rerun_facts.of_pull(found["event"]):
            found["tag"] = False
    return PrecheckResult(dedupe={"run_attempt": attempt}, data={"run_attempt": attempt, rerun_facts.DATA: found})


async def rerun(ctx: OperationContext, github: GitHubClient) -> dict[str, Any]:
    repo, run_id = str(ctx.params["repo"]), int(ctx.params["run_id"])
    failed_only = ctx.params.get("failed_only", True) is True
    checked = int(ctx.data["run_attempt"])
    run = await read_run(github, repo, run_id, OperationFailed)
    url = ops.text(run.get("html_url"), ops.URL_RE)
    result = {"run_id": run_id, "run_attempt": checked + 1, "failed_only": failed_only, "html_url": url}
    if ops.integer(run.get("run_attempt")) > checked:
        return result  # an earlier attempt of this operation started the re-run; its answer was lost
    if run.get("status") != "completed":
        raise OperationFailed("rights_denied", message=RUNNING)
    action = "rerun-failed-jobs" if failed_only else "rerun"
    try:
        await github.request("POST", f"/repos/{repo}/actions/runs/{run_id}/{action}", body={})
    except GitHubError as error:
        # an access refusal (its next step) or a permission a company account's App lacks (its own sentence) is
        # the executor's (`ops._refused`, `reach.refusal`)
        passed_on = refused_here(error) or reach.refusal(github, repo, error) is not None
        if error.kind not in ("forbidden", "unprocessable", "conflict") or passed_on:
            raise
        raise OperationFailed("rights_denied", message=REFUSED) from None
    return result


execute_get_job_logs = ops.executor(get_job_logs)
execute_rerun = ops.executor(rerun)
