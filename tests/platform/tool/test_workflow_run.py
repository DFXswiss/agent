"""`workflow-run start|rerun|list|show` in the agent tool (`agent_platform.workflowruns`) against the hub double: what
is sent, the forms checked before anything is sent, the organization that keeps the repository, and the hub's refusals
as they come. Every path the tool asks is one of the hub's `/v1/` routes, none of GitHub's."""

from __future__ import annotations

import json
from typing import Any

import pytest

from agent_platform import prmerge
from agent_platform.errors import NEXT_FOR_REASON
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .hubfake import HubFake, User
from .test_pr_merge import Scene

TIME = "2026-12-26T10:00:00.000Z"
REPO = "DFXswiss/agent"
START = ("workflow-run", "start", "--repo", REPO, "--workflow", "platform-web.yml", "--branch", "develop")
RERUN = ("workflow-run", "rerun", "--repo", REPO, "--run", "123")


def made(**changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "id": uuid7(),
        "repo": "dfxswiss/agent",
        "action": "start",
        "workflow": "platform-web.yml",
        "branch": "develop",
        "number": None,
        "head_sha": "a" * 40,
        "run_id": None,
        "failed_only": None,
        "actor_id": uuid7(),
        "state": "queued",
        "reason": None,
        "created_at": TIME,
        "ended_at": None,
        "run": None,
    }
    return {**found, **changes}


@pytest.fixture
def scene(hub: HubFake, account: User) -> Scene:
    """The hub keeps `DFXswiss/agent` for the account's organization."""
    return Scene(hub, account)


def serve(scene: Scene, method: str, path: str, status: int, answer: Any, *, org: str | None = None) -> None:
    """The hub's answer on a route of `org`, by default the scene's organization."""
    scene.hub.hooks[(method, f"/v1/orgs/{org or scene.org}/{path}")] = lambda body, request: (status, answer)


def sent(scene: Scene) -> list[dict[str, Any]]:
    return [json.loads(r.raw) for r in scene.hub.requests if r.path.endswith("/workflow-run-requests")]


def test_a_start_is_asked_with_a_key_of_its_own_and_shown_as_stored(tool: Tool, scene: Scene) -> None:
    stored = made()
    serve(scene, "POST", "workflow-run-requests", 200, stored)
    found = tool.run(*START)[1]
    assert (found["ok"], found["org_id"], found["request"]) == (True, scene.org, stored)
    assert found["lines"] == [
        "queued: start platform-web.yml on develop",
        f"  > the hub sends it within seconds: workflow-run show {stored['id']} --org {scene.org}",
    ]
    again = tool.run(*START, "--key", "start-0001", "--org", scene.org)[1]
    assert again["idempotency_key"] == "start-0001"
    first, second = sent(scene)
    body = {"action": "start", "repo": "dfxswiss/agent", "workflow": "platform-web.yml", "branch": "develop"}
    assert first == {**body, "idempotency_key": found["idempotency_key"]}
    assert second == {**body, "idempotency_key": "start-0001"}
    assert first["idempotency_key"] != second["idempotency_key"]


@pytest.mark.parametrize(("argv", "every"), [((), False), (("--all",), True)])
def test_a_rerun_names_the_run_and_which_jobs(tool: Tool, scene: Scene, argv: tuple[str, ...], every: bool) -> None:
    serve(scene, "POST", "workflow-run-requests", 200, made(action="rerun", run_id=123, failed_only=not every))
    found = tool.run(*RERUN, *argv)[1]
    assert found["ok"] is True
    [body] = sent(scene)
    assert {key: body[key] for key in ("action", "repo", "run_id", "all")} == {
        "action": "rerun",
        "repo": "dfxswiss/agent",
        "run_id": 123,
        "all": every,
    }


@pytest.mark.parametrize(
    ("argv", "reason"),
    [
        (("start", "--repo", "agent", "--workflow", "a.yml", "--branch", "develop"), "repo"),
        (("start", "--repo", REPO, "--workflow", ".github/workflows/a.yml", "--branch", "develop"), "workflow"),
        (("start", "--repo", REPO, "--workflow", "a.yml", "--branch", "a b"), "branch"),
        (("start", "--repo", REPO, "--workflow", "a.yml", "--branch", "develop", "--key", "short"), "key"),
        (("rerun", "--repo", REPO, "--run", "0"), "run"),
        (("list", "--repo", "agent"), "repo"),
        (("list", "--repo", REPO, "--branch", "a b"), "branch"),
    ],
)
def test_an_argument_out_of_form_is_refused_before_anything_is_sent(
    tool: Tool, scene: Scene, argv: tuple[str, ...], reason: str
) -> None:
    found = tool.run("workflow-run", *argv)[1]
    assert (found["error"], found["reason"]) == ("invalid_argument", reason)
    assert not [r for r in scene.hub.requests if "/workflow-run" in r.path]


@pytest.mark.parametrize(
    ("status", "error", "detail"),
    [
        (409, "conflict", {"reason": "run_active", "run_id": 5}),
        (409, "conflict", {"reason": "run_active", "request": "0193002d-0000-7000-8000-000000000001"}),
        (409, "conflict", {"reason": "runs_unknown"}),
        (409, "conflict", {"reason": "not_permitted"}),
        (409, "conflict", {"reason": "inputs_unknown"}),
        (
            409,
            "conflict",
            {
                "reason": "led_by_other",
                "holder": {"agent_id": "0193002d-0000-7000-8000-000000000002", "name": "release-lead"},
                "until": TIME,
            },
        ),
        (403, "forbidden", {"reason": "org_admin"}),
        (409, "conflict", {"reason": "start_outside"}),
    ],
)
def test_the_hubs_refusal_comes_with_its_reason_and_what_is_in_the_way(
    tool: Tool, scene: Scene, status: int, error: str, detail: dict[str, Any]
) -> None:
    serve(scene, "POST", "workflow-run-requests", status, {"error": error, "detail": detail})
    for argv in (START, RERUN):
        found = tool.run(*argv)[1]
        assert (found["error"], found["hub_error"], found["status"]) == ("hub_refused", error, status)
        assert {key: found[key] for key in detail} == detail
        step = NEXT_FOR_REASON.get(("hub_refused", detail["reason"]))
        assert step is None or found["next"] == step


def test_a_sessions_agent_is_told_the_way_that_works(tool: Tool, scene: Scene) -> None:
    serve(scene, "POST", "workflow-run-requests", 403, {"error": "mode_needs_instruction"})
    found = tool.run(*START)[1]
    assert (found["ok"], found["hub_error"]) == (False, "mode_needs_instruction")
    assert found["next"] == NEXT_FOR_REASON[("hub_refused", "workflow_run_session")]
    assert "github.rerun" in found["next"]


def test_any_other_refusal_comes_as_it_is(tool: Tool, scene: Scene) -> None:
    serve(scene, "POST", "workflow-run-requests", 429, {"error": "rate_limited"})
    found = tool.run(*START)[1]
    assert (found["ok"], found["hub_error"]) == (False, "rate_limited")


def test_a_repository_no_organization_keeps_is_refused(tool: Tool, scene: Scene) -> None:
    found = tool.run("workflow-run", "list", "--repo", "DFXswiss/other")[1]
    assert (found["error"], found["reason"]) == ("hub_refused", "workflow_run_not_kept")
    assert found["next"] == NEXT_FOR_REASON[("hub_refused", "workflow_run_not_kept")]


OUTSIDE = "DFXswiss/other"
AGAIN = ("workflow-run", "rerun", "--repo", OUTSIDE, "--run", "123")
OTHER_ORG = "0193002d-0000-7000-8000-0000000000aa"


def outside(**changes: Any) -> dict[str, Any]:
    return made(action="rerun", repo="dfxswiss/other", run_id=123, failed_only=True, outside=True, **changes)


def test_a_rerun_outside_the_kept_repositories_is_asked_of_the_only_organization(tool: Tool, scene: Scene) -> None:
    """Red before: the tool itself refused it as `workflow_run_not_kept`, and the hub was never asked."""
    unseen = outside(workflow=None, branch=None, head_sha=None)
    serve(scene, "POST", "workflow-run-requests", 200, unseen)
    found = tool.run(*AGAIN)[1]
    assert (found["ok"], found["org_id"]) == (True, scene.org)
    assert found["lines"][0] == "queued: rerun run 123 of dfxswiss/other"
    [body] = sent(scene)
    assert (body["repo"], body["run_id"], body["all"]) == ("dfxswiss/other", 123, False)


def test_an_end_outside_names_what_github_said(tool: Tool, scene: Scene) -> None:
    ident = uuid7()
    ended = outside(id=ident, workflow="release.yaml", state="refused", reason="http_404")
    serve(scene, "GET", f"workflow-run-requests/{ident}", 200, ended)
    [line] = tool.run("workflow-run", "show", ident)[1]["lines"]
    assert line == (
        "refused: rerun run 123 of dfxswiss/other release.yaml develop reason=http_404"
        " (GitHub knows no such run in this repository)"
    )


def test_a_repository_the_hub_does_not_reach_is_named_as_such(tool: Tool, scene: Scene) -> None:
    serve(scene, "POST", "workflow-run-requests", 404, {"error": "not_found"})
    for argv in (AGAIN, (*AGAIN, "--org", scene.org)):
        found = tool.run(*argv)[1]
        assert (found["error"], found["hub_error"], found["reason"]) == (
            "hub_refused",
            "not_found",
            "workflow_run_not_kept",
        )


def test_of_several_organizations_the_first_that_answers_is_asked(
    tool: Tool, scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(prmerge, "_orgs", lambda account, wg: [OTHER_ORG, scene.org])
    listed = {"repo": "dfxswiss/other", "workflows": [], "runs": [], "current": True, "cut": False, "outside": True}
    serve(scene, "GET", "workflow-runs", 200, listed)
    serve(scene, "POST", "workflow-run-requests", 200, outside())
    refusals = [(404, {"error": "not_found"}), (403, {"error": "forbidden", "detail": {"reason": "org_admin"}})]
    for answer in refusals:
        serve(scene, "GET", "workflow-runs", *answer, org=OTHER_ORG)
        assert tool.run(*AGAIN)[1]["org_id"] == scene.org
        serve(scene, "GET", "workflow-runs", *answer)
        found = tool.run(*AGAIN)[1]
        assert (found["error"], found["reason"]) == ("hub_refused", "workflow_run_not_kept")
        serve(scene, "GET", "workflow-runs", 200, listed)
    serve(scene, "GET", "workflow-runs", 429, {"error": "rate_limited"}, org=OTHER_ORG)
    assert tool.run(*AGAIN)[1]["hub_error"] == "rate_limited"


def test_the_list_outside_says_what_it_can_miss(tool: Tool, scene: Scene) -> None:
    listed = {"repo": "dfxswiss/other", "workflows": [], "runs": [], "current": True, "cut": False, "outside": True}
    serve(scene, "GET", "workflow-runs", 200, listed)
    [line] = tool.run("workflow-run", "list", "--repo", OUTSIDE)[1]["lines"]
    assert "older ones may be missing" in line
    serve(scene, "GET", "workflow-runs", 403, {"error": "forbidden", "detail": {"reason": "org_admin"}})
    found = tool.run("workflow-run", "list", "--repo", OUTSIDE)[1]
    assert (found["error"], found["reason"]) == ("hub_refused", "org_admin")


def test_the_list_shows_what_is_permitted_and_the_newest_runs(tool: Tool, scene: Scene) -> None:
    run = {
        "id": 5,
        "attempt": 2,
        "workflow": "platform-web.yml",
        "kind": "heavy",
        "branch": "develop",
        "head_sha": "a" * 40,
        "status": "completed",
        "conclusion": "failure",
        "created_at": TIME,
    }
    answer = {
        "repo": "dfxswiss/agent",
        "workflows": [
            {"workflow": "platform-web.yml", "kind": "heavy", "start": ["develop", "main"], "rerun": ["develop"]},
            {"workflow": "none.yml", "kind": "light", "start": [], "rerun": []},
        ],
        "runs": [run, {**run, "id": 4, "attempt": 1, "status": "queued", "conclusion": None}],
        "current": True,
        "cut": False,
    }
    serve(scene, "GET", "workflow-runs", 200, answer)
    found = tool.run("workflow-run", "list", "--repo", REPO, "--branch", "develop")[1]
    assert {key: found[key] for key in answer} == answer
    assert found["lines"] == [
        "platform-web.yml (heavy): start on develop, main; re-run on develop",
        "none.yml (light): start on none; re-run on none",
        "5/2 platform-web.yml on develop aaaaaaaaaaaa failure",
        "4/1 platform-web.yml on develop aaaaaaaaaaaa queued",
    ]
    serve(scene, "GET", "workflow-runs", 200, {**answer, "current": False})
    assert "not current" in tool.run("workflow-run", "list", "--repo", REPO)[1]["lines"][-1]
    asked = [r.query for r in scene.hub.requests if r.path.endswith("/workflow-runs")]
    assert asked == [{"repo": "dfxswiss/agent", "branch": "develop"}, {"repo": "dfxswiss/agent"}]


def test_a_request_is_shown_with_its_reason_and_its_run(tool: Tool, scene: Scene) -> None:
    run = {"id": 5, "attempt": 1, "status": "in_progress", "conclusion": None}
    ident = uuid7()
    path = f"workflow-run-requests/{ident}"
    serve(scene, "GET", path, 200, made(id=ident, state="sent", run=run))
    assert tool.run("workflow-run", "show", ident)[1]["lines"] == [
        "sent: start platform-web.yml on develop run=5/1 in_progress"
    ]
    serve(scene, "GET", path, 200, made(id=ident, state="unsettled", reason="timeout"))
    found = tool.run("workflow-run", "show", ident, "--org", scene.org)[1]
    assert found["lines"] == ["unsettled: start platform-web.yml on develop reason=timeout"]


def test_a_request_no_organization_holds_is_unknown(tool: Tool, scene: Scene) -> None:
    ident = uuid7()
    serve(scene, "GET", f"workflow-run-requests/{ident}", 404, {"error": "not_found"})
    found = tool.run("workflow-run", "show", ident)[1]
    assert (found["error"], found["reason"]) == ("hub_refused", "workflow_run_request_unknown")
    serve(scene, "GET", f"workflow-run-requests/{ident}", 403, {"error": "forbidden"})
    assert tool.run("workflow-run", "show", ident, "--org", scene.org)[1]["hub_error"] == "forbidden"
