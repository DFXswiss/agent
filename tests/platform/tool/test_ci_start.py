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
from .fakes.sessions import add_session, device_event
from .hubfake import HubFake, User
from .seeding import assign_device, default_wg, new_task
from .test_pr_merge import Scene, row, tasked
from .test_task_ci import body as ci_body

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


@pytest.mark.parametrize("reason", ["not_open", "review1_missing", "duplicate", "other_workgroup"])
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


def test_a_refused_session_is_told_who_may_start_checks(tool: Tool, hub: HubFake, wg: str) -> None:
    """ADR-4405: the refusal of an agent acting as a session names the way the user's own agents have."""
    serve(hub, "POST", f"/v1/workgroups/{wg}/ci-starts", 403, {"error": "mode_needs_instruction"})
    found = tool.run("pr", "ci-start", PULL, "--head", HEAD, "--past-review", "--wg", wg)[1]
    shown = (found["error"], found["hub_error"], found["status"], found["reason"])
    assert shown == ("hub_refused", "mode_needs_instruction", 403, cistart.SESSION)
    told = NEXT_FOR_REASON[("hub_refused", cistart.SESSION)]
    assert found["next"] == told
    assert all(word in told for word in ("local agent", "hosted orchestrator", "--past-review", "ci.rerun"))
    serve(hub, "POST", f"/v1/workgroups/{wg}/ci-starts", 403, {"error": "forbidden"})
    assert "reason" not in tool.run("pr", "ci-start", PULL, "--head", HEAD, "--wg", wg)[1]


def test_a_start_that_waits_for_its_head_says_so(tool: Tool, hub: HubFake, wg: str) -> None:
    path = f"/v1/workgroups/{wg}/ci-starts"
    for awaits, words in ((True, "takes it once the hub keeps this head"), (False, "takes it on its next poll")):
        serve(hub, "POST", path, 200, start(awaits_head=awaits))
        assert words in tool.run("pr", "ci-start", PULL, "--head", HEAD, "--wg", wg)[1]["lines"][1]
        serve(hub, "GET", path, 200, {"starts": [start(awaits_head=awaits)], "cut": False})
        [line] = tool.run("pr", "ci-starts", PULL, "--wg", wg)[1]["lines"]
        assert line.endswith(" awaits_head") is awaits


def test_an_admins_start_past_the_review_rule(tool: Tool, hub: HubFake, wg: str) -> None:
    """ADR-4405: the flag is sent only when it is given, never beside `--rerun`, and the answer says what it passed
    over - nothing where the Review 1 was there."""
    path = f"/v1/workgroups/{wg}/ci-starts"
    base = ("pr", "ci-start", PULL, "--head", HEAD, "--past-review", "--wg", wg)
    assert tool.run(*base, "--rerun", "--check", "flow")[1]["reason"] == "past_review"
    for passed in (True, False):
        serve(hub, "POST", path, 200, start(past_review=passed))
        found = tool.run(*base)[1]
        assert ("past the missing Review 1" in found["lines"][0]) is passed
    sent = [json.loads(r.raw) for r in hub.requests if r.method == "POST" and r.path.endswith("/ci-starts")]
    assert [body["past_review"] for body in sent] == [True, True]
    serve(hub, "GET", path, 200, {"starts": [start(past_review=True)], "cut": False})
    assert tool.run("pr", "ci-starts", PULL, "--wg", wg)[1]["lines"] == [f"open: {HEAD[:12]} checks=heavy past_review"]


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


def test_a_start_of_another_workgroup_names_where_to_start_the_checks(tool: Tool, hub: HubFake, wg: str) -> None:
    """ADR-4405: the hub refuses it at once, or the controller ends it; both name the workgroup to use."""
    path = f"/v1/workgroups/{wg}/ci-starts"
    serve(hub, "POST", path, 409, {"error": "conflict", "detail": {"reason": "other_workgroup"}})
    told = tool.run("pr", "ci-start", PULL, "--head", HEAD, "--wg", wg)[1]["next"]
    assert told == NEXT_FOR_REASON[("hub_refused", "other_workgroup")]
    assert "agent-platform wg list" in told
    ended = start(state="refused", reason="other_workgroup", ended_at=TIME, device_id=uuid7())
    serve(hub, "GET", path, 200, {"starts": [ended, start()], "cut": False})
    lines = tool.run("pr", "ci-starts", PULL, "--wg", wg)[1]["lines"]
    assert lines[0] == f"refused: {HEAD[:12]} checks=heavy reason=other_workgroup"
    assert f"pr ci-start {PULL} --head <sha> --wg <wg_id>" in lines[-1]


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


@pytest.mark.parametrize("named", [True, False], ids=["workgroup", "older-hub"])
def test_a_pull_request_outside_the_core_repositories_finds_the_workgroup_of_its_row(
    tool: Tool, scene: Scene, named: bool
) -> None:
    """ADR-4405: the row names its workgroup, also where the user cannot read the task; an older hub names the task
    alone. Red on the old state: `ci_start_not_kept` for a repository no organization lists."""
    task = uuid7()
    tasked(scene, task)
    pull = {"task_id": task, **({"wg_id": scene.wg} if named else {})}
    records = f"/v1/orgs/{scene.org}/pulls/dfxswiss/other/7/records"
    serve(scene.hub, "GET", records, 200, {"records": [], "next": None, "pull": pull, "head_records": []})
    serve(scene.hub, "POST", f"/v1/workgroups/{scene.wg}/ci-starts", 200, start(repo="dfxswiss/other", number=7))
    found = tool.run("pr", "ci-start", "DFXswiss/other#7", "--head", HEAD)[1]
    assert (found["ok"], found["wg_id"]) == (True, scene.wg), found
    serve(scene.hub, "GET", records, 503, {"error": "unavailable"})
    assert tool.run("pr", "ci-start", "DFXswiss/other#7", "--head", HEAD)[1]["ok"] is False
    serve(scene.hub, "GET", records, 200, {"records": [], "next": None})  # a hub that keeps no such rows
    assert tool.run("pr", "ci-start", "DFXswiss/other#7", "--head", HEAD)[1]["reason"] == "ci_start_not_kept"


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


def _run(tool: Tool, hub: HubFake, account: User) -> tuple[str, str, str]:
    """A task with one platform CI run: `coverage` failed, `flow` never started, `lint` passed, `unit` still runs."""
    _org, wg, device = assign_device(tool, hub, account)
    hub.features = {cistart.FEATURE: True}
    task = new_task(tool, wg)
    session = add_session(hub, task, device=device)
    run = uuid7()
    for number, (check, state, reason) in enumerate(
        (
            ("coverage", "failed", None),
            ("flow", "error", "runner_restarted"),
            ("lint", "passed", None),
            ("unit", "running", None),
        )
    ):
        found = ci_body(check, state, check_id=f"ck-{number + 1:012x}", reason=reason)
        device_event(hub, account, device, "ci.check", found, wg=wg, task=task, session=session, ref=run)
    return wg, task, run


@pytest.mark.parametrize(
    ("argv", "names"),
    [
        ((), ["coverage", "flow"]),
        (("--all",), ["coverage", "flow", "lint"]),
        (("--check", "lint", "--check", "flow"), ["flow", "lint"]),
    ],
)
def test_a_run_s_ended_checks_run_again(
    tool: Tool, hub: HubFake, account: User, argv: tuple[str, ...], names: list[str]
) -> None:
    """`task ci-rerun` takes the pull request, the head and the names from the run's own events."""
    wg, task, run = _run(tool, hub, account)
    serve(hub, "POST", f"/v1/workgroups/{wg}/ci-starts", 200, start(checks=names, rerun=True))
    found = tool.run("task", "ci-rerun", "--task", task, "--run", run, *argv)[1]
    assert (found["ok"], found["run"], found["wg_id"]) == (True, run, wg)
    (sent,) = [json.loads(r.raw) for r in hub.requests if r.method == "POST" and r.path.endswith("/ci-starts")]
    head = ci_body("lint", "passed")
    asked = {"repo": head["repo"].lower(), "number": head["number"], "head_sha": head["sha"], "checks": names}
    assert sent == {**asked, "rerun": True}


@pytest.mark.parametrize(
    ("argv", "reason"),
    [
        (("--check", "unit"), "check"),
        (("--check", "nope"), "check"),
        (("--check", "lint", "--all"), "check"),
        (("--run", "01930000-0000-7000-8000-0000000000ff"), "run_unknown"),
    ],
)
def test_a_rerun_of_nothing_sends_nothing(
    tool: Tool, hub: HubFake, account: User, argv: tuple[str, ...], reason: str
) -> None:
    _wg, task, run = _run(tool, hub, account)
    found = tool.run("task", "ci-rerun", "--task", task, "--run", run, *argv)[1]
    assert (found["error"], found["reason"]) == ("invalid_argument", reason)
    assert not [r for r in hub.requests if r.path.endswith("/ci-starts")]


def test_a_named_rerun_needs_no_readable_run(tool: Tool, hub: HubFake, wg: str) -> None:
    serve(hub, "POST", f"/v1/workgroups/{wg}/ci-starts", 200, start(checks=["flow"], rerun=True))
    base = ("pr", "ci-start", PULL, "--head", HEAD, "--rerun", "--wg", wg)
    assert tool.run(*base)[1]["reason"] == "check"
    assert tool.run(*base, "--check", "flow")[1]["ok"] is True
    (sent,) = [json.loads(r.raw) for r in hub.requests if r.method == "POST" and r.path.endswith("/ci-starts")]
    assert (sent["checks"], sent["rerun"]) == (["flow"], True)
