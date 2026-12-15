"""U-DBL-github (ADR-552): the GitHub double serves the runs of GitHub Actions, their jobs and the plain text logs
behind GitHub's redirect, and re-runs a finished run like GitHub: every job (`…/rerun`) or the failed ones
(`…/rerun-failed-jobs`), refused for a run that has not finished, a run without a failed job and a user who may only
read the repository; an App token needs the installation permission `actions`."""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from agent_doubles.github.repos import WorkflowJob, WorkflowRun, WorkflowStep
from tests.platform.doubles.github.test_mergeable import REPO, head, seed

READER = "double-reader-token"  # not a secret: the double only compares it


def actions_seed(permissions: dict[str, str] | None = None) -> dict[str, Any]:
    data = copy.deepcopy(seed())
    data["installations"][0]["permissions"] = {"actions": "write"} if permissions is None else permissions
    data["users"].append({"login": "reader", "id": 202, "personal_tokens": [READER], "readonly": ["octo-org/hello"]})
    return data


def runs(gh: Any) -> list[WorkflowRun]:
    repo = gh.double.world.repo("octo-org", "hello")
    feature = head(gh, "feature")
    first = WorkflowRun(11, "ci", feature, "feature", created=1)
    first.jobs = [
        WorkflowJob(21, "lint", log="ok\n"),
        WorkflowJob(22, "tests", conclusion="failure", log="E   assert 1 == 2\n", steps=[WorkflowStep("Run tests")]),
        WorkflowJob(23, "old", conclusion="failure", log=None),
    ]
    second = WorkflowRun(12, "static", head(gh, "main"), "main", status="in_progress", conclusion=None, created=2)
    clean = WorkflowRun(13, "ci", feature, "feature", conclusion="success", created=3)
    clean.jobs = [WorkflowJob(24, "lint")]
    repo.workflow_runs.extend([first, second, clean])
    return [first, second, clean]


def test_runs_jobs_and_logs(start_github: Callable[..., Any]) -> None:
    gh = start_github(actions_seed())
    first, _second, _clean = runs(gh)
    listed = gh.get(f"{REPO}/actions/runs")
    assert listed["total_count"] == 3
    assert [run["id"] for run in listed["workflow_runs"]] == [13, 12, 11]  # newest first
    feature = gh.get(f"{REPO}/actions/runs?head_sha={first.head_sha}&per_page=1")
    assert (feature["total_count"], [run["id"] for run in feature["workflow_runs"]]) == (2, [13])
    one = gh.get(f"{REPO}/actions/runs/11")
    assert (one["head_branch"], one["run_attempt"], one["pull_requests"]) == ("feature", 1, [])
    assert one["head_repository"]["full_name"] == "octo-org/hello"
    assert gh.api("GET", f"{REPO}/actions/runs/99").status == 404
    jobs = gh.get(f"{REPO}/actions/runs/11/jobs")
    assert [(job["id"], job["conclusion"]) for job in jobs["jobs"]] == [
        (21, "success"),
        (22, "failure"),
        (23, "failure"),
    ]
    assert jobs["jobs"][1]["steps"] == [
        {"name": "Run tests", "status": "completed", "conclusion": "success", "number": 1}
    ]

    redirect = gh.api("GET", f"{REPO}/actions/jobs/22/logs")
    assert redirect.status == 302
    target = urlsplit(redirect.headers["location"])
    assert target.path == "/actions-logs/octo-org/hello/22"
    text = gh.client.request("GET", f"{target.path}?{target.query}", None, {})
    assert (text.status, text.body) == (200, b"E   assert 1 == 2\n")
    assert gh.api("GET", f"{REPO}/actions/jobs/23/logs").status == 410  # GitHub no longer has it
    assert gh.api("GET", f"{REPO}/actions/jobs/99/logs").status == 404
    # another job's token, no token, an unknown repository: not found
    assert gh.client.request("GET", f"/actions-logs/octo-org/hello/21?{target.query}", None, {}).status == 404
    assert gh.client.request("GET", "/actions-logs/octo-org/hello/22", None, {}).status == 404
    assert gh.client.request("GET", f"/actions-logs/octo-org/nothing/22?{target.query}", None, {}).status == 404
    assert gh.double.failures == []
    # a token forwarded across the redirect is a failure of the client
    gh.client.request("GET", f"{target.path}?{target.query}", None, {"authorization": "Bearer double-user-token"})
    assert gh.double.failures == ["job log request carries an Authorization header (credential forwarded on redirect)"]


def test_re_runs(start_github: Callable[..., Any]) -> None:
    gh = start_github(actions_seed())
    first, second, clean = runs(gh)
    assert gh.api("POST", f"{REPO}/actions/runs/12/rerun", {}).status == 403  # not finished
    assert gh.api("POST", f"{REPO}/actions/runs/13/rerun-failed-jobs", {}).status == 403  # nothing failed
    assert gh.api("POST", f"{REPO}/actions/runs/11/rerun", {}, token=READER).status == 403  # may only read
    failed = gh.api("POST", f"{REPO}/actions/runs/11/rerun-failed-jobs", {})
    assert (failed.status, failed.json()) == (201, {})
    assert (first.status, first.conclusion, first.run_attempt) == ("queued", None, 2)
    assert [job.status for job in first.jobs] == ["completed", "queued", "queued"]
    whole = gh.api("POST", f"{REPO}/actions/runs/13/rerun", {})
    assert whole.status == 201
    assert (clean.run_attempt, [job.status for job in clean.jobs]) == (2, ["queued"])
    assert second.run_attempt == 1
    assert gh.api("POST", f"{REPO}/actions/runs/99/rerun", {}).status == 404


def test_a_dispatch_resolves_its_ref_as_github_does(start_github: Callable[..., Any]) -> None:
    """ADR-1259 (Review 1 of #1259): `refs/heads/x` is branch `x`, `refs/tags/x` tag `x`, and a bare name a tag before
    a branch of the same name (git's order) - why the platform names the full ref."""
    data = actions_seed()
    branches = data["repositories"][0]["branches"]
    workflows = {".github/workflows/visual.yml": "on: workflow_dispatch\n"}
    for branch in branches:
        branch["commits"].append({"files": copy.deepcopy(workflows)})
    data["repositories"][0]["tags"] = {"feature": "main"}  # a tag named like the branch, on another commit
    gh = start_github(data)
    repo = gh.double.world.repo("octo-org", "hello")
    route = f"{REPO}/actions/workflows/visual.yml/dispatches"
    for ref, sha, name in (
        ("refs/heads/feature", head(gh, "feature"), "feature"),
        ("refs/tags/feature", head(gh, "main"), "feature"),
        ("feature", head(gh, "main"), "feature"),  # the bare name: the tag wins
        ("main", head(gh, "main"), "main"),
    ):
        assert gh.api("POST", route, {"ref": ref}).status == 204, ref
        run = repo.workflow_runs[-1]
        assert (run.head_sha, run.head_branch) == (sha, name), ref
    assert head(gh, "feature") != head(gh, "main")
    for ref in ("refs/heads/nope", "refs/tags/nope", "refs/remotes/feature"):
        assert gh.api("POST", route, {"ref": ref}).status == 422, ref


def test_workflow_dispatches(start_github: Callable[..., Any]) -> None:
    """ADR-1259: a queued run of the branch's tip, with its ID when the body asks `return_run_details`, else `204`;
    `422` for a missing branch, a workflow that is not on it or names no `workflow_dispatch`; `403` for a user who may
    only read the repository and for an App without `actions: write`."""
    data = actions_seed()
    feature = next(branch for branch in data["repositories"][0]["branches"] if branch["name"] == "feature")
    workflows = {".github/workflows/visual.yml": "on: workflow_dispatch\n", ".github/workflows/push.yml": "on: push\n"}
    feature["commits"].append({"files": workflows})
    gh = start_github(data)
    repo = gh.double.world.repo("octo-org", "hello")
    route = f"{REPO}/actions/workflows/visual.yml/dispatches"
    detailed = gh.api("POST", route, {"ref": "feature", "return_run_details": True})
    run = repo.workflow_runs[-1]
    assert (detailed.status, detailed.json()) == (
        200,
        {
            "workflow_run_id": run.id,
            "run_url": f"{gh.double.urls.api}/repos/octo-org/hello/actions/runs/{run.id}",
            "html_url": f"{gh.double.urls.web}/octo-org/hello/actions/runs/{run.id}",
        },
    )
    assert (run.name, run.head_sha, run.head_branch, run.event, run.status) == (
        "visual.yml",
        head(gh, "feature"),
        "feature",
        "workflow_dispatch",
        "queued",
    )
    plain = gh.api("POST", route, {"ref": "feature", "inputs": {"update": "all"}})
    assert plain.status == 204
    assert repo.workflow_runs[-1].id == run.id + 1
    assert repo.workflow_runs[-1].created == run.created + 1
    for body in ({"ref": "nope"}, {"ref": 7}, {"ref": "main"}):  # no branch; main has no workflow file
        assert gh.api("POST", route, body).status == 422, body
    no_trigger = gh.api("POST", f"{REPO}/actions/workflows/push.yml/dispatches", {"ref": "feature"})
    assert no_trigger.status == 422
    assert no_trigger.json()["message"] == "Workflow does not have 'workflow_dispatch' trigger"
    assert gh.api("POST", route, {"ref": "feature"}, token=READER).status == 403
    assert len(repo.workflow_runs) == 2
    # the cancel of a run: once, not for a reader, not for a finished or unknown run
    cancel = f"{REPO}/actions/runs/{run.id}/cancel"
    assert gh.api("POST", cancel, {}, token=READER).status == 403
    done = gh.api("POST", cancel, {})
    assert (done.status, done.json(), run.status, run.conclusion) == (202, {}, "completed", "cancelled")
    assert gh.api("POST", cancel, {}).status == 409
    assert gh.api("POST", f"{REPO}/actions/runs/1/cancel", {}).status == 404
    gh = start_github(actions_seed(permissions={"actions": "read"}))
    assert gh.api("POST", route, {"ref": "feature"}).status == 403


def test_an_app_needs_the_actions_permission(start_github: Callable[..., Any]) -> None:
    gh = start_github(actions_seed(permissions={"actions": "read"}))
    runs(gh)
    assert gh.api("GET", f"{REPO}/actions/runs").status == 200
    refused = gh.api("POST", f"{REPO}/actions/runs/11/rerun", {})
    assert (refused.status, refused.json()["message"]) == (403, "Resource not accessible by integration")
    gh = start_github(actions_seed(permissions={}))
    runs(gh)
    for path in ("actions/runs", "actions/runs/11", "actions/runs/11/jobs", "actions/jobs/22/logs"):
        assert gh.api("GET", f"{REPO}/{path}").status == 403, path
    assert gh.get(f"{REPO}/pulls/1")["number"] == 1  # every other read needs no more than before
