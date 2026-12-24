"""`pr ci-start` and `pr ci-starts` in the agent tool (`agent_platform.cistart`) against the hub double: the switch,
the start of exactly one head as the hub answers it, the names checked before anything is sent, and the hub's refusals
as they come. Nothing here talks to GitHub: every path the tool asks is one of the hub's `/v1/` routes."""

from __future__ import annotations

import json
import shlex
from typing import Any

import pytest

from agent_platform import cistart, cli, lookup
from agent_platform.errors import NEXT_FOR_REASON
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .hubfake import HubFake, User
from .seeding import default_wg
from .test_pr_merge import Scene, row, tasked

HEAD = "a" * 40
TIME = "2026-12-23T18:00:00.000Z"
PULL = "DFXswiss/agent#42"


def start(**changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "id": uuid7(),
        "repo": "dfxswiss/agent",
        "number": 42,
        "head_sha": HEAD,
        "checks": [],
        "actor_id": uuid7(),
        "state": "open",
        "reason": None,
        "created_at": TIME,
        "ended_at": None,
        "device_id": None,
    }
    return {**found, **changes}


def serve(hub: HubFake, method: str, path: str, status: int, answer: Any) -> None:
    hub.hooks[(method, path)] = lambda body, request: (status, answer)


@pytest.fixture
def wg(hub: HubFake, account: User) -> str:
    hub.features = {cistart.FEATURE: True}
    return default_wg(hub, account)


def test_every_command_ends_while_the_switch_is_off(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    for features in (None, {}, {cistart.FEATURE: False}, {cistart.FEATURE: "true"}):
        hub.features = features
        for argv in (
            ("pr", "ci-start", PULL, "--head", HEAD, "--wg", wg),
            ("pr", "ci-starts", PULL, "--wg", wg),
        ):
            before = len(hub.requests)
            found = tool.run(*argv)[1]
            assert (found["error"], found["reason"]) == ("hub_refused", cistart.SWITCHED_OFF), (features, argv)
            assert found["next"] == NEXT_FOR_REASON[("hub_refused", cistart.SWITCHED_OFF)]
            asked = [r.path for r in hub.requests[before:]]
            assert "/v1/config" in asked
            assert not [path for path in asked if "ci-starts" in path], asked


def test_a_start_is_asked_once_with_its_sorted_names(tool: Tool, hub: HubFake, wg: str) -> None:
    stored = start(checks=["browser", "e2e"])
    serve(hub, "POST", f"/v1/workgroups/{wg}/ci-starts", 200, stored)
    found = tool.run("pr", "ci-start", PULL, "--head", HEAD, "--check", "e2e", "--check", "browser", "--wg", wg)[1]
    assert (found["ok"], found["start"], found["wg_id"]) == (True, stored, wg)
    sent = [json.loads(r.raw) for r in hub.requests if r.method == "POST" and r.path.endswith("/ci-starts")]
    assert sent == [{"repo": "dfxswiss/agent", "number": 42, "head_sha": HEAD, "checks": ["browser", "e2e"]}]


def test_the_documented_example_runs_with_every_placeholder_filled_in(tool: Tool, hub: HubFake, wg: str) -> None:
    """Each placeholder of the example means one thing: `<name>` is the repository's, never also the check's, so
    filling every placeholder in once gives a command that starts the check."""
    [example] = [entry.doc.example for entry in lookup.entries(cli.build_parser()) if entry.command == "pr ci-start"]
    values = {"<owner>": "DFXswiss", "<name>": "Agent", "<n>": "42", "<sha>": HEAD, "<check>": "browser"}
    for placeholder, value in values.items():
        example = example.replace(placeholder, value)
    assert "<" not in example, example
    program, *argv = shlex.split(example)
    assert program == "agent-platform"
    serve(hub, "POST", f"/v1/workgroups/{wg}/ci-starts", 200, start(checks=["browser"]))
    assert tool.run(*argv, "--wg", wg)[1]["ok"] is True
    sent = [json.loads(r.raw) for r in hub.requests if r.method == "POST" and r.path.endswith("/ci-starts")]
    assert sent == [{"repo": "dfxswiss/agent", "number": 42, "head_sha": HEAD, "checks": ["browser"]}]


@pytest.mark.parametrize(
    ("argv", "reason"),
    [
        (("--head", "nothex"), "head"),
        (("--head", HEAD, "--check", "Bad Name"), "check"),
    ],
)
def test_a_bad_head_or_name_is_refused_before_anything_is_sent(
    tool: Tool, hub: HubFake, wg: str, argv: tuple[str, ...], reason: str
) -> None:
    found = tool.run("pr", "ci-start", PULL, *argv, "--wg", wg)[1]
    assert (found["error"], found["reason"]) == ("invalid_argument", reason)
    assert not [r for r in hub.requests if r.path.endswith("/ci-starts")]


@pytest.mark.parametrize("reason", ["not_open", "not_the_head", "review1_missing", "duplicate"])
def test_the_hubs_refusal_comes_as_it_is(tool: Tool, hub: HubFake, wg: str, reason: str) -> None:
    serve(
        hub,
        "POST",
        f"/v1/workgroups/{wg}/ci-starts",
        409,
        {"error": "conflict", "detail": {"reason": reason}},
    )
    found = tool.run("pr", "ci-start", PULL, "--head", HEAD, "--wg", wg)[1]
    assert found["ok"] is False
    assert reason in json.dumps(found)
    shown = (found["error"], found["hub_error"], found["status"], found["reason"])
    assert shown == ("hub_refused", "conflict", 409, reason)


def test_the_starts_are_listed_with_the_reason_of_a_refused_one(tool: Tool, hub: HubFake, wg: str) -> None:
    refused = start(state="refused", reason="unknown_check", checks=["nope"], ended_at=TIME, device_id=uuid7())
    serve(hub, "GET", f"/v1/workgroups/{wg}/ci-starts", 200, {"starts": [refused, start()], "cut": False})
    found = tool.run("pr", "ci-starts", PULL, "--wg", wg)[1]
    assert (found["ok"], found["cut"], len(found["starts"])) == (True, False, 2)
    assert found["lines"] == [
        f"refused: {HEAD[:12]} checks=nope reason=unknown_check",
        f"open: {HEAD[:12]} checks=heavy",
    ]
    assert found["next"] is None


def test_a_cut_page_names_the_next_and_the_next_page_is_asked_before_it(tool: Tool, hub: HubFake, wg: str) -> None:
    newer, older = start(), start(state="not_the_head")
    serve(hub, "GET", f"/v1/workgroups/{wg}/ci-starts", 200, {"starts": [newer, older], "cut": True})
    found = tool.run("pr", "ci-starts", PULL, "--wg", wg)[1]
    assert (found["cut"], found["next"]) == (True, older["id"])
    hint = f"  > older starts: pr ci-starts DFXswiss/agent#42 --wg {wg} --before {older['id']}"
    assert found["lines"][-1] == hint
    assert tool.run(*hint.removeprefix("  > older starts: ").split())[1]["ok"] is True  # the command as printed
    asked = [r.query for r in hub.requests if r.method == "GET" and r.path.endswith("/ci-starts")]
    assert asked == [
        {"repo": "dfxswiss/agent", "number": "42"},
        {"repo": "dfxswiss/agent", "number": "42", "before": older["id"]},
    ]


def test_a_before_that_is_no_start_is_refused_before_anything_is_sent(tool: Tool, hub: HubFake, wg: str) -> None:
    found = tool.run("pr", "ci-starts", PULL, "--wg", wg, "--before", "nope")[1]
    assert found["error"] == "invalid_argument"
    assert not [r for r in hub.requests if r.path.endswith("/ci-starts")]


@pytest.fixture
def scene(hub: HubFake, account: User) -> Scene:
    """The hub keeps `DFXswiss/agent` for the account's organization (`test_pr_merge.Scene`), with the switch on."""
    found = Scene(hub, account)
    hub.features = {cistart.FEATURE: True}
    return found


def test_without_wg_the_workgroup_is_that_of_the_pull_requests_task(tool: Tool, scene: Scene) -> None:
    task = uuid7()
    scene.keep(row(task={"id": task}))
    tasked(scene, task)
    stored = start()
    serve(scene.hub, "POST", f"/v1/workgroups/{scene.wg}/ci-starts", 200, stored)
    serve(scene.hub, "GET", f"/v1/workgroups/{scene.wg}/ci-starts", 200, {"starts": [stored], "cut": False})
    found = tool.run("pr", "ci-start", PULL, "--head", HEAD)[1]
    assert (found["ok"], found["wg_id"], found["start"]) == (True, scene.wg, stored)
    assert tool.run("pr", "ci-starts", PULL)[1]["wg_id"] == scene.wg
    asked = [(r.method, r.path) for r in scene.hub.requests if r.path.endswith("/ci-starts")]
    assert asked == [
        ("POST", f"/v1/workgroups/{scene.wg}/ci-starts"),
        ("GET", f"/v1/workgroups/{scene.wg}/ci-starts"),
    ]


def test_the_next_page_of_a_resolved_workgroup_names_it_and_reads_the_same_list(tool: Tool, scene: Scene) -> None:
    """Without `--wg` the workgroup is that of the pull request's task; the printed command of the next page names it,
    and run as printed it reads the same workgroup's list."""
    task = uuid7()
    scene.keep(row(task={"id": task}))
    tasked(scene, task)
    newer, older = start(), start(state="taken")
    serve(scene.hub, "GET", f"/v1/workgroups/{scene.wg}/ci-starts", 200, {"starts": [newer, older], "cut": True})
    found = tool.run("pr", "ci-starts", PULL)[1]
    hint = found["lines"][-1]
    assert hint == f"  > older starts: pr ci-starts DFXswiss/agent#42 --wg {scene.wg} --before {older['id']}"
    assert tool.run(*hint.removeprefix("  > older starts: ").split())[1]["wg_id"] == scene.wg
    asked = [(r.path, r.query) for r in scene.hub.requests if r.method == "GET" and r.path.endswith("/ci-starts")]
    assert asked == [
        (f"/v1/workgroups/{scene.wg}/ci-starts", {"repo": "dfxswiss/agent", "number": "42"}),
        (f"/v1/workgroups/{scene.wg}/ci-starts", {"repo": "dfxswiss/agent", "number": "42", "before": older["id"]}),
    ]


@pytest.mark.parametrize(
    ("ref", "reason"),
    [("DFXswiss/other#1", "ci_start_not_kept"), (PULL, "ci_start_no_task")],
)
def test_without_wg_a_pull_request_without_a_kept_row_or_a_task_is_refused(
    tool: Tool, scene: Scene, ref: str, reason: str
) -> None:
    scene.keep(row())  # kept, without a task
    for argv in (("pr", "ci-start", ref, "--head", HEAD), ("pr", "ci-starts", ref)):
        found = tool.run(*argv)[1]
        assert (found["error"], found["reason"]) == ("hub_refused", reason), argv
        assert found["next"] == NEXT_FOR_REASON[("hub_refused", reason)]
    assert not [r for r in scene.hub.requests if r.path.endswith("/ci-starts")]
