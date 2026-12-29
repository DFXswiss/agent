"""U-RUN-github (ADR-552): `github.get_job_logs` and `github.rerun` through the operation pipeline - a real PostgreSQL,
the GitHub double with workflow runs, jobs and their plain text logs behind GitHub's redirect.

- the failed jobs of one run, of the newest runs of a pull request's head or of a ref, each with the steps that did not
  succeed and the excerpts of its log around the failure lines; a log GitHub no longer has, a job filter, the bounds of
  runs, jobs, bytes and the read of one log;
- a re-run only of a finished run of the head of a pull request of the task (its failed jobs, or every job), also when
  the task opened the pull request on another device; refused for another branch, a fork's run of the same branch name,
  a run that has not finished, a task without a pull request;
- the answers of GitHub the double does not give (`MockDouble`): a list of runs that does not fit, refusals of the
  logs, the runs and the re-run, a re-run an earlier attempt started already.
"""

from __future__ import annotations

import asyncio
import copy
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_doubles.github.repos import WorkflowJob, WorkflowRun, WorkflowStep
from agent_guest.schema import SchemaSet
from agent_runner import bulkio
from agent_runner.github import actions, joblogs, ops, reach, rerun_facts
from agent_runner.github.client import GitHubClient, GitHubError, GitHubOptions, RateGate, log_allowed
from agent_runner.operations import records
from agent_runner.operations.extensions import OperationContext, OperationFailed

from ..operations.kit import pull
from ..queries.kit import TASK, TaskHub, task_row
from ..reconcile.rig import seal
from ..sessions.kit import ORG, WG
from ..sync.fakehub import CONTRACTS
from .conftest import REPO, GitHub
from .run10_kit import R10, MockDouble, known_user, refused, run10, world
from .test_joblogs import PYTEST, SETUP, log

SCHEMAS = SchemaSet(CONTRACTS)
PULL = {"repo": REPO, "head": "feature", "base": "main", "title": "Feature", "body": "Adds the feature."}


def actions_world(permissions: dict[str, str] | None = None) -> dict[str, Any]:
    """The RUN-10 world; the installation of `octo-org` may read and write its Actions (or `permissions`)."""
    data = copy.deepcopy(world())
    data["installations"][0]["permissions"] = {"actions": "write"} if permissions is None else permissions
    return data


def hello(github: GitHub) -> Any:
    found = github.double.world.repo("octo-org", "hello")
    assert found is not None
    return found


def ok(op: Any, op_type: str) -> dict[str, Any]:
    assert op.state == "succeeded", op.answer
    assert op.result is not None
    assert SCHEMAS.errors(f"ops/{op_type}.result.json", op.result) == []
    result: dict[str, Any] = op.result
    return result


def failed(op: Any) -> str:
    """The code of an operation that failed at execution."""
    assert op.state == "failed", op.answer
    code: str = op.error_code
    return code


def pytest_log() -> str:
    return log(*SETUP, *PYTEST).decode("utf-8")


def runs_of_feature(github: GitHub) -> tuple[str, WorkflowRun]:
    repo = hello(github)
    sha = repo.branch("feature")
    steps = [
        WorkflowStep("Run actions/checkout@v4"),
        WorkflowStep("Run tests", conclusion="failure"),
        WorkflowStep("Post Run actions/checkout@v4", status="queued", conclusion=None),
    ]
    failing = WorkflowRun(
        9001,
        "platform-runner",
        sha,
        "feature",
        created=20,
        jobs=[
            WorkflowJob(7001, "lint", log="all good\n"),
            WorkflowJob(7002, "platform tests 1/2", conclusion="failure", log=pytest_log(), steps=steps),
            WorkflowJob(7003, "platform tests 2/2", conclusion="timed_out", log=None),
            WorkflowJob(7004, "e2e", status="in_progress", conclusion=None),
        ],
    )
    older = WorkflowRun(9000, "platform-static", sha, "feature", conclusion="success", created=10)
    older.jobs.append(WorkflowJob(7000, "static"))
    other = WorkflowRun(8000, "platform-static", str(repo.branch("topic")), "topic", created=30)
    repo.workflow_runs.extend([older, failing, other])
    return sha, failing


def test_the_failed_jobs_of_a_run_a_pull_request_and_a_ref(
    store_dsn: str, start_github: Callable[..., GitHub], tmp_path: Path
) -> None:
    github = start_github(world=actions_world())
    sha, _run = runs_of_feature(github)

    async def body(r: R10) -> None:
        sid = await r.session()
        found = ok(await r.run(sid, "github.get_job_logs", {"repo": REPO, "number": 1}), "github.get_job_logs")
        assert found["head_sha"] == sha
        assert found["truncated"] is False
        assert [(run["id"], run["conclusion"]) for run in found["runs"]] == [(9001, "failure"), (9000, "success")]
        assert [(job["id"], job["log"], job["cut"]) for job in found["jobs"]] == [
            (7002, "read", False),
            (7003, "missing", False),
        ]
        tests = found["jobs"][0]
        assert tests["steps"] == [{"name": "Run tests", "conclusion": "failure"}]
        assert tests["html_url"] == "https://github.example/octo-org/hello/actions/runs/9001/job/7002"
        text = "\n".join(item["text"] for item in tests["excerpts"])
        assert "FAILED tests/platform/runner/test_b.py::test_rounds_up - assert 2 == 3" in text
        assert text.endswith("##[error]Process completed with exit code 1.")
        # the log came from GitHub's redirect without the token (the double fails a request that carries one)
        assert any(line.startswith("GET /actions-logs/octo-org/hello/7002") for line in r.journal())

        by_ref = ok(await r.run(sid, "github.get_job_logs", {"repo": REPO, "ref": "feature"}), "github.get_job_logs")
        assert by_ref == found
        one = await r.run(sid, "github.get_job_logs", {"repo": REPO, "run_id": 9001, "job": "2/2"})
        assert [job["id"] for job in ok(one, "github.get_job_logs")["jobs"]] == [7003]
        assert ok(one, "github.get_job_logs")["runs"][0]["id"] == 9001

        assert failed(await r.run(sid, "github.get_job_logs", {"repo": REPO, "ref": "nope"})) == "not_found"
        assert failed(await r.run(sid, "github.get_job_logs", {"repo": REPO, "run_id": 1})) == "not_found"
        both = await r.run(sid, "github.get_job_logs", {"repo": REPO, "run_id": 9001, "number": 1})
        assert refused(both) == "params_invalid"

    run10(store_dsn, github, tmp_path, body)


def test_the_bounds_of_runs_jobs_and_bytes(store_dsn: str, start_github: Callable[..., GitHub], tmp_path: Path) -> None:
    github = start_github(world=actions_world())
    repo = hello(github)
    sha = str(repo.branch("topic"))
    big = WorkflowRun(5000, "platform-runner", sha, "topic", created=100)
    for n in range(actions.JOBS_SHOWN + 1):
        lines = [f"FAILED tests/platform/test_{n}_{m}.py::test_case - assert {m} == 0 " + "x" * 60 for m in range(300)]
        big.jobs.append(WorkflowJob(6000 + n, f"platform tests {n}", conclusion="failure", log=log(*lines).decode()))
    repo.workflow_runs.append(big)
    repo.workflow_runs.extend(
        WorkflowRun(5001 + n, "static", sha, "topic", created=n) for n in range(actions.RUNS_SHOWN)
    )

    async def body(r: R10) -> None:
        sid = await r.session()
        found = ok(await r.run(sid, "github.get_job_logs", {"repo": REPO, "ref": "topic"}), "github.get_job_logs")
        assert found["truncated"] is True
        assert len(found["runs"]) == actions.RUNS_SHOWN
        assert found["runs"][0]["id"] == 5000
        assert len(found["jobs"]) == actions.JOBS_SHOWN
        logs = [job["log"] for job in found["jobs"]]
        assert logs[0] == "read"
        assert logs[-1] == "skipped"
        assert all(job["cut"] for job in found["jobs"])
        size = sum(len(item["text"].encode("utf-8")) + 1 for job in found["jobs"] for item in job["excerpts"])
        assert size <= actions.TOTAL_BYTES

    run10(store_dsn, github, tmp_path, body)


def test_a_long_log_is_read_up_to_its_bound(
    store_dsn: str, start_github: Callable[..., GitHub], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(actions, "LOG_BYTES", 2000)
    github = start_github(world=actions_world())
    _sha, _run = runs_of_feature(github)

    async def body(r: R10) -> None:
        sid = await r.session()
        found = ok(await r.run(sid, "github.get_job_logs", {"repo": REPO, "run_id": 9001}), "github.get_job_logs")
        tests = found["jobs"][0]
        assert (tests["log"], tests["cut"]) == ("read", True)
        assert "exit code" not in "\n".join(item["text"] for item in tests["excerpts"])  # the end was not read

    run10(store_dsn, github, tmp_path, body)


def test_an_app_without_the_actions_permission_names_the_step(
    store_dsn: str, start_github: Callable[..., GitHub], tmp_path: Path
) -> None:
    github = start_github(world=actions_world(permissions={}))
    runs_of_feature(github)

    async def body(r: R10) -> None:
        sid = await r.session()
        assert failed(await r.run(sid, "github.get_job_logs", {"repo": REPO, "run_id": 9001})) == "repo_not_accessible"
        # the re-run's pre-check reads the run: the same refusal with its next step, before anything is posted
        held = await r.run(sid, "github.rerun", {"repo": REPO, "run_id": 9001})
        assert (held.state, held.held_reason) == ("received", "github_access")
        assert [run.run_attempt for run in hello(github).workflow_runs if run.id == 9001] == [1]

    run10(store_dsn, github, tmp_path, body)


def test_a_rerun_of_the_task_s_own_pull_request(
    store_dsn: str, start_github: Callable[..., GitHub], tmp_path: Path
) -> None:
    github = start_github(world=actions_world())
    sha, run = runs_of_feature(github)
    repo = hello(github)
    fork = copy.copy(repo)
    fork.owner = "other-user"
    same_name = WorkflowRun(9100, "platform-runner", "e" * 40, "feature", head_repo=fork, created=40)
    by_sha = WorkflowRun(9200, "platform-runner", sha, "renamed", created=50)
    by_sha.jobs.append(WorkflowJob(7200, "tests", conclusion="failure"))
    busy = WorkflowRun(9300, "platform-runner", sha, "feature", status="in_progress", conclusion=None, created=60)
    repo.workflow_runs.extend([same_name, by_sha, busy])

    async def body(r: R10) -> None:
        sid = await r.session()
        # a task without a pull request re-runs nothing
        lonely = await r.run(sid, "github.rerun", {"repo": REPO, "run_id": 9001})
        assert refused(lonely) == "rights_denied"
        assert "does not belong to a pull request of this task" in lonely.answer["error"]["message"]  # type: ignore[index]
        opened = ok(await r.run(sid, "github.create_pull_request", PULL), "github.create_pull_request")
        assert opened["number"] == 1

        done = ok(await r.run(sid, "github.rerun", {"repo": REPO, "run_id": 9001}), "github.rerun")
        assert done == {
            "run_id": 9001,
            "run_attempt": 2,
            "failed_only": True,
            "html_url": "https://github.example/octo-org/hello/actions/runs/9001",
        }
        assert (run.status, run.run_attempt) == ("queued", 2)
        assert [job.status for job in run.jobs] == ["completed", "queued", "queued", "in_progress"]
        # the same request again: the run has not finished (its new attempt runs)
        again = await r.run(sid, "github.rerun", {"repo": REPO, "run_id": 9001}, key="again")
        assert refused(again) == "rights_denied"
        assert "has not finished" in again.answer["error"]["message"]  # type: ignore[index]

        run.status, run.conclusion = "completed", "failure"
        whole = ok(
            await r.run(sid, "github.rerun", {"repo": REPO, "run_id": 9001, "failed_only": False}), "github.rerun"
        )
        assert (whole["run_attempt"], whole["failed_only"], run.run_attempt) == (3, False, 3)
        assert all(job.status == "queued" for job in run.jobs[:3])

        # the head commit of the pull request under another branch name is the pull request's head
        assert ok(await r.run(sid, "github.rerun", {"repo": REPO, "run_id": 9200}), "github.rerun")["run_attempt"] == 2
        # a fork's branch of the same name, another branch, a run that has not finished, an unknown run
        assert refused(await r.run(sid, "github.rerun", {"repo": REPO, "run_id": 9100})) == "rights_denied"
        assert refused(await r.run(sid, "github.rerun", {"repo": REPO, "run_id": 8000})) == "rights_denied"
        assert refused(await r.run(sid, "github.rerun", {"repo": REPO, "run_id": 9300})) == "rights_denied"
        assert refused(await r.run(sid, "github.rerun", {"repo": REPO, "run_id": 1})) == "not_found"
        assert (same_name.run_attempt, busy.run_attempt) == (1, 1)

    run10(store_dsn, github, tmp_path, body)


def test_a_session_that_moved_devices_re_runs_the_run_of_its_pull_request(
    store_dsn: str, start_github: Callable[..., GitHub], tmp_path: Path
) -> None:
    """The task opened its pull request on another device; the hub registered that operation with its result event,
    which this device keeps: the run of its head is the task's. Without the registration it is refused."""
    github = start_github(world=actions_world())
    _sha, run = runs_of_feature(github)

    async def body(r: R10) -> None:
        env = r.ok.env
        sid = await r.session()
        made = await r.run(sid, "github.create_pull_request", PULL)
        ok(made, "github.create_pull_request")
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.operation WHERE type = 'github.create_pull_request'")
        org = env.world.orgs[ORG]
        result = {"operation_id": made.id, "status": "succeeded", "result": made.result}
        env.world.add_event(
            WG, 1000, seal(org, "rdev", "operation.result", label="moved", body=result, ref=made.id, task=TASK)
        )
        await pull(env)
        rows = await env.rows("SELECT event_id::text FROM runner.operation_result WHERE operation_id = %s", made.id)
        hub = TaskHub(env, tasks=[task_row(TASK)])
        hub.install()
        assert refused(await r.run(sid, "github.rerun", {"repo": REPO, "run_id": 9001})) == "rights_denied"
        hub.operations[TASK] = [
            {
                "id": made.id,
                "type": "github.create_pull_request",
                "state": "succeeded",
                "error_code": None,
                "result_event_id": str(rows[0][0]),
            }
        ]
        moved = await r.run(sid, "github.rerun", {"repo": REPO, "run_id": 9001}, key="moved")
        assert ok(moved, "github.rerun")["run_attempt"] == 2 == run.run_attempt

    run10(store_dsn, github, tmp_path, body)


# -- answers the double does not give --------------------------------------------------------------------------------


def run_answer(**changes: Any) -> dict[str, Any]:
    return {
        "id": 9001,
        "name": "ci",
        "event": "push",
        "status": "completed",
        "conclusion": "failure",
        "run_attempt": 1,
        "html_url": "https://github.example/octo-org/hello/actions/runs/9001",
        "head_sha": "a" * 40,
        **changes,
    }


def test_answers_of_github_that_break_the_contract_or_refuse(store_dsn: str, tmp_path: Path) -> None:
    calls: list[str] = []
    answers: dict[str, httpx.Response] = {
        "/repos/octo-org/hello": httpx.Response(200, json={"full_name": REPO, "default_branch": "main"}),
        "/repos/octo-org/hello/commits/main": httpx.Response(200, json={"sha": "a" * 40}),
        "/repos/octo-org/hello/commits/bad": httpx.Response(403, json={"message": "Forbidden"}),
        "/repos/octo-org/hello/actions/runs": httpx.Response(200, json={"workflow_runs": "x", "total_count": 1}),
        "/repos/octo-org/hello/actions/runs/7": httpx.Response(403, json={"message": "Forbidden"}),
        "/repos/octo-org/hello/actions/runs/9001": httpx.Response(200, json=run_answer()),
        "/repos/octo-org/hello/actions/runs/9001/jobs": httpx.Response(
            200,
            json={
                "total_count": 1,
                "jobs": [
                    {
                        "id": 7002,
                        "name": "tests",
                        "status": "completed",
                        "conclusion": "failure",
                        "html_url": "https://github.example/octo-org/hello/actions/runs/9001/job/7002",
                        "steps": None,
                    }
                ],
            },
        ),
        "/repos/octo-org/hello/actions/jobs/7002/logs": httpx.Response(403, json={"message": "Forbidden"}),
    }

    def handle(request: httpx.Request) -> httpx.Response | None:
        calls.append(request.url.path)
        return answers.get(request.url.path, httpx.Response(404, json={"message": "Not Found"}))

    github = MockDouble()

    async def body(r: R10) -> None:
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(handle))
        sid = await r.session()
        assert failed(await r.run(sid, "github.get_job_logs", {"repo": REPO, "ref": "main"})) == "upstream_error"
        assert failed(await r.run(sid, "github.get_job_logs", {"repo": REPO, "ref": "bad"})) == "upstream_error"
        assert failed(await r.run(sid, "github.get_job_logs", {"repo": REPO, "run_id": 7})) == "upstream_error"
        assert failed(await r.run(sid, "github.get_job_logs", {"repo": REPO, "run_id": 9001})) == "upstream_error"
        assert "/repos/octo-org/hello/actions/jobs/7002/logs" in calls
        refused_run = await r.run(sid, "github.rerun", {"repo": REPO, "run_id": 7})
        assert refused(refused_run) == "upstream_error"

    run10(store_dsn, github, tmp_path, body)


class Context:
    """The executor's view of a re-run (`OperationContext` without the pipeline)."""

    def __init__(self, params: dict[str, Any], checked: int) -> None:
        self.ctx = OperationContext(None, None, None, params, {"run_attempt": checked}, 1, None)  # type: ignore[arg-type]


def client(handle: Callable[[httpx.Request], httpx.Response]) -> GitHubClient:
    async def sleep(_seconds: float) -> None:
        return None

    return GitHubClient(
        api_url="https://api.github.example",
        web_url="https://github.example",
        token="double-user-token",
        wall=time.time,
        sleep=sleep,
        gate=RateGate(),
        transport=httpx.MockTransport(handle),
    )


def rerun_with(
    run: dict[str, Any],
    answer: httpx.Response,
    *,
    checked: int = 1,
    failed_only: bool = True,
    company_app: str | None = None,
) -> Any:
    """The executor of a re-run against `run` and the answer `answer` to its post; `company_app` makes the client one of
    a company account's App (`ops.executor` is left out: the error the body raises is returned)."""
    posted: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            posted.append(request.url.path)
            return answer
        return httpx.Response(200, json=run)

    async def main() -> Any:
        async with client(handle) as github:
            github.company_app = company_app
            params = {"repo": REPO, "run_id": 9001, "failed_only": failed_only}
            return await actions.rerun(Context(params, checked).ctx, github)

    try:
        return asyncio.run(main()), posted
    except (OperationFailed, GitHubError) as error:
        return error, posted


def test_the_executor_of_a_rerun() -> None:
    done, posted = rerun_with(run_answer(), httpx.Response(201, json={}))
    assert done["run_attempt"] == 2
    assert posted == ["/repos/octo-org/hello/actions/runs/9001/rerun-failed-jobs"]
    # an earlier attempt of the operation started the re-run and its answer was lost: nothing is posted again
    done, posted = rerun_with(run_answer(run_attempt=2, status="queued"), httpx.Response(201, json={}))
    assert (done["run_attempt"], posted) == (2, [])
    # the run started again meanwhile (another person re-ran it): it has not finished
    error, posted = rerun_with(run_answer(status="in_progress"), httpx.Response(201, json={}))
    assert (error.code, posted) == ("rights_denied", [])
    for status, message in ((403, "Must have admin rights to Repository."), (422, "no failed jobs"), (409, "x")):
        error, posted = rerun_with(run_answer(), httpx.Response(status, json={"message": message}), failed_only=False)
        assert isinstance(error, OperationFailed), status
        assert error.code == "rights_denied"
        assert posted == ["/repos/octo-org/hello/actions/runs/9001/rerun"]
        assert error.message == actions.REFUSED
    # an access refusal keeps its next step (the executor names it), a server error stays GitHub's
    refusal = httpx.Response(403, json={"message": "Resource not accessible by integration"})
    error, _posted = rerun_with(run_answer(), refusal)
    assert isinstance(error, GitHubError)
    assert error.kind == "forbidden"
    # a company account's App without `actions: write`: passed on, so the executor names the permission
    error, _posted = rerun_with(run_answer(), refusal, company_app="octo-agent")
    assert isinstance(error, GitHubError)
    assert error.kind == "forbidden"
    ctx: Any = SimpleNamespace(params={"repo": REPO})
    app_client = client(lambda _request: httpx.Response(500))
    app_client.company_app = "octo-agent"
    named = ops._refused(app_client, ctx, error)
    assert named is not None
    assert (named.code, named.message) == (
        "upstream_error",
        reach.PERMISSION_UNASKED.format(slug="octo-agent", owner="octo-org", repo=REPO),
    )
    asyncio.run(app_client.aclose())
    error, _posted = rerun_with(run_answer(), httpx.Response(500, json={}))
    assert isinstance(error, GitHubError)
    assert error.kind == "server_error"


def test_the_log_sink_feeds_pieces_off_the_loop_up_to_its_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bulkio, "PIECE_BYTES", 64)
    fed: list[int] = []
    excerpt = joblogs.Excerpt()
    feed = excerpt.feed

    def counted(data: bytes) -> None:
        fed.append(len(data))
        feed(data)

    monkeypatch.setattr(excerpt, "feed", counted)
    sink = actions.LogSink(excerpt, 200)

    async def main() -> None:
        await sink.write(b"x" * 30)  # kept
        await sink.write(b"y" * 40)  # 70 >= 64: fed
        await sink.write(b"z" * 20)
        with pytest.raises(actions.LogFull):
            await sink.write(b"w" * 200)  # 110 more fit, the rest is not taken
        await sink.flush()

    asyncio.run(main())
    assert fed == [70, 130, 0]
    assert sink.taken == 200


def test_a_job_log_is_followed_only_to_https_without_credentials() -> None:
    assert log_allowed("https://github.com", "https://results.blob.example/log.txt?sig=abc")
    assert not log_allowed("https://github.com", "http://results.blob.example/log.txt")
    assert not log_allowed("https://github.com", "https://user:pw@results.blob.example/log.txt")
    assert not log_allowed("https://github.com", "https:///log.txt")
    assert not log_allowed("https://github.com", "")


def test_a_run_and_a_job_of_github_s_answers() -> None:
    assert actions.run_entry(run_answer(name=None, conclusion=None))["name"] == "workflow"
    with pytest.raises(GitHubError):
        actions.run_entry(run_answer(event="Push!"))
    job = {"id": 1, "name": "", "status": "completed", "conclusion": "cancelled", "html_url": "https://x.example/j"}
    steps = [
        {"name": "", "status": "completed", "conclusion": "cancelled"},
        {"name": "ok", "status": "completed", "conclusion": "success"},
    ]
    found = actions._failed({**job, "steps": steps}, 9, None)
    assert found is not None
    assert found["name"] == "job"
    assert found["steps"] == [{"name": "step", "conclusion": "cancelled"}]
    assert actions._failed({**job, "conclusion": "skipped"}, 9, None) is None
    assert actions._failed(job, 9, "other") is None


def own(run: dict[str, Any], head: dict[str, Any], pulls: set[tuple[str, int]] | None = None) -> bool:
    """`_own_pull` of `run` against pull request 1 of `REPO` whose head GitHub answers as `head`."""

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/octo-org/hello/pulls/1"
        return httpx.Response(200, json={"number": 1, "head": head})

    async def main() -> bool:
        async with client(handle) as github:
            return await actions._own_pull(github, REPO, run, {(REPO, 1)} if pulls is None else pulls)

    return asyncio.run(main())


def test_a_run_matches_a_pull_request_only_by_names_both_sides_have() -> None:
    """A deleted fork's repository is `null` at GitHub, on the run and on the pull request alike: two missing names
    never match, so a branch name alone (`patch-1`) never makes another account's run the task's; neither do two
    missing branches or commits."""
    mine = {"full_name": "Octo-Org/Hello"}
    branch = {"head_branch": "patch-1", "head_sha": "a" * 40}
    assert own({**branch, "head_repository": None}, {"repo": None, "ref": "patch-1", "sha": "b" * 40}) is False
    assert own({**branch, "head_repository": {"full_name": None}}, {"repo": {}, "ref": "patch-1"}) is False
    assert own({**branch, "head_repository": mine}, {"repo": None, "ref": "patch-1"}) is False
    assert own({**branch, "head_repository": None}, {"repo": {"full_name": REPO}, "ref": "patch-1"}) is False
    nothing = {"head_repository": mine, "head_branch": None, "head_sha": None}
    assert own(nothing, {"repo": {"full_name": REPO}, "ref": None, "sha": None}) is False
    assert own({**nothing, "head_branch": ""}, {"repo": {"full_name": REPO}, "ref": ""}) is False
    # the same repository (in any case) and the same branch, or the same commit under another branch name
    assert own({**branch, "head_repository": mine}, {"repo": {"full_name": REPO}, "ref": "patch-1"}) is True
    same_commit = {"repo": {"full_name": REPO}, "ref": None, "sha": "a" * 40}
    assert own({**branch, "head_repository": mine, "head_branch": None}, same_commit) is True
    assert own({**branch, "head_repository": mine}, {"repo": {"full_name": REPO}, "ref": "x"}, set()) is False


def test_a_run_of_a_deleted_fork_is_not_the_task_s(store_dsn: str, tmp_path: Path) -> None:
    """The task's pull request #1 comes from a fork that was deleted, and so does run 9001: GitHub names neither head
    repository (`null`) and both branches are `patch-1` - refused `rights_denied`, nothing is posted."""
    posted: list[str] = []
    deleted_head = {"repo": None, "ref": "patch-1", "sha": "b" * 40}

    def handle(request: httpx.Request) -> httpx.Response | None:
        path = request.url.path
        if request.method == "POST":
            posted.append(path)
            return httpx.Response(201, json={})
        if path == "/repos/octo-org/hello":
            return httpx.Response(200, json={"full_name": REPO, "default_branch": "main"})
        if path == "/repos/octo-org/hello/actions/runs/9001":
            return httpx.Response(200, json=run_answer(head_branch="patch-1", head_repository=None))
        if path == "/repos/octo-org/hello/pulls/1":
            return httpx.Response(200, json={"number": 1, "head": deleted_head})
        return httpx.Response(404, json={"message": "Not Found"})

    async def body(r: R10) -> None:
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(handle))
        sid = await r.session()
        opened = await r.ok.request(sid, "github.create_pull_request", {**PULL, "head": "patch-1"})
        result = {"number": 1, "url": "https://github.example/octo-org/hello/pull/1", "id": 5, "draft": True}
        async with r.ok.env.pool.connection() as conn:
            await records.update(conn, opened, state="succeeded", result=result)
        denied = await r.run(sid, "github.rerun", {"repo": REPO, "run_id": 9001})
        assert refused(denied) == "rights_denied"
        assert denied.answer is not None
        assert denied.answer["error"]["message"] == rerun_facts.NOT_OWN  # the kit's hub names no `limits.api`
        assert posted == []

    run10(store_dsn, MockDouble(), tmp_path, body)
