"""`pr ci-start` and `pr ci-starts` in the agent tool (`agent_platform.cistart`) against the hub double: the switch,
the start of exactly one head as the hub answers it, the names checked before anything is sent, and the hub's refusals
as they come. Nothing here talks to GitHub: every path the tool asks is one of the hub's `/v1/` routes."""

from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any

import pytest

from agent_hub.cistart import store
from agent_platform import cistart, cli, lookup
from agent_platform.errors import NEXT_FOR_REASON
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.sessions import add_session, device_event
from .hubfake import HubFake, User
from .seeding import assign_device, default_wg, new_task
from .test_pr_merge import Scene, row, tasked
from .test_task_ci import body as ci_body

ROOT = Path(__file__).resolve().parents[3]
HEAD = "a" * 40
TIME = "2026-12-23T18:00:00.000Z"
PULL = "DFXswiss/agent#42"
NAMED = ("--head", HEAD, "--check", "unit")
"""The arguments of a start of one light check (ADR-4552: at least one name)."""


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
            ("pr", "ci-start", PULL, *NAMED, "--wg", wg),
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
        (("--head", HEAD, *(word for n in range(cistart.CHECKS_MAX + 1) for word in ("--check", f"c{n}"))), "check"),
        (("--head", HEAD), "check"),  # no name once meant every heavy check, and none runs in the CI (ADR-4552)
        (("--head", HEAD, "--rerun"), "check"),
        (("--head", HEAD, "--past-review"), "check"),
    ],
    ids=["head", "form", "too-many", "no-name", "rerun-no-name", "past-review-no-name"],
)
def test_a_bad_head_or_name_is_refused_before_anything_is_sent(
    tool: Tool, hub: HubFake, wg: str, argv: tuple[str, ...], reason: str
) -> None:
    found = tool.run("pr", "ci-start", PULL, *argv, "--wg", wg)[1]
    assert (found["error"], found["reason"]) == ("invalid_argument", reason)
    assert not [r for r in hub.requests if r.path.endswith("/ci-starts")]


def test_every_start_the_list_advises_names_a_check() -> None:
    """A command a hint prints is one the tool takes. Red before: two hints named `pr ci-start` without `--check`,
    which ends `invalid_argument` since ADR-4552."""
    advised = [told for told in cistart.TOLD.values() if "pr ci-start {pull}" in told]
    assert len(advised) == 3
    assert [told for told in advised if "--check <check>" not in told.split("pr ci-start {pull}")[1]] == []


REFUSALS = [
    *((409, "conflict", reason, reason) for reason in cistart.REASONS),
    *((403, "forbidden", reason, reason) for reason in cistart.FORBIDDEN),
    (403, "mode_needs_instruction", None, "ci_start_session"),
    (404, "not_found", None, "ci_start_unknown"),
]
"""Every refusal of the hub on this path: status, code, its reason, and the reason the command shows."""


@pytest.mark.parametrize(("status", "code", "reason", "shown"), REFUSALS)
def test_every_refusal_of_the_hub_names_its_reason_and_what_to_do(
    tool: Tool, hub: HubFake, wg: str, *, status: int, code: str, reason: str | None, shown: str
) -> None:
    """ADR-4463: red on the old state, where `404`, `403` and a refused session came without a step."""
    detail = {} if reason is None else {"detail": {"reason": reason}}
    serve(hub, "POST", f"/v1/workgroups/{wg}/ci-starts", status, {"error": code, **detail})
    found = tool.run("pr", "ci-start", PULL, *NAMED, "--wg", wg)[1]
    assert found["ok"] is False
    assert (found["error"], found["hub_error"], found["status"], found["reason"]) == (
        "hub_refused",
        code,
        status,
        shown,
    )
    assert found["next"] == NEXT_FOR_REASON[("hub_refused", f"ci_start_{shown.removeprefix('ci_start_')}")]


@pytest.mark.parametrize(("status", "code"), [(409, "conflict"), (403, "forbidden")], ids=["conflict", "forbidden"])
def test_a_refusal_with_a_reason_the_tool_does_not_know_prints_nothing_of_it(
    tool: Tool, hub: HubFake, wg: str, *, status: int, code: str
) -> None:
    """Only a reason of the closed lists is shown; another one keeps its code and status and shows no detail."""
    detail = {"reason": "invented_reason", "wg_id": "invented_wg", "more": "invented_more"}
    serve(hub, "POST", f"/v1/workgroups/{wg}/ci-starts", status, {"error": code, "detail": detail})
    found = tool.run("pr", "ci-start", PULL, *NAMED, "--wg", wg)[1]
    assert (found["ok"], found["error"], found["hub_error"], found["status"]) == (False, "hub_refused", code, status)
    assert "invented" not in json.dumps(found)


def test_the_reasons_of_a_refusal_are_those_of_the_hub() -> None:
    """The tool carries a copy; a reason added at the hub alone would be lost without a word."""
    assert cistart.REASONS == store.HUB_REASONS


def test_the_contract_names_every_reason_of_a_refusal() -> None:
    """Red on `9fa28bff`: the hub answered four reasons the closed list of `contracts/common.json` did not have."""
    common = json.loads((ROOT / "contracts" / "common.json").read_text(encoding="utf-8"))
    known = common["$defs"]["error"]["properties"]["detail"]["properties"]["reason"]["enum"]
    assert {*cistart.REASONS, *cistart.FORBIDDEN} - set(known) == set()


STEPS = {
    "ci_start_not_kept": ("Check the reference", "GitHub"),
    "ci_start_no_access": ("--wg <wg_id>", "admin"),
    "ci_start_unknown": ("wg list --org <org_id>", "--wg"),
    "ci_start_not_coordinated": ("workflow-run rerun", "--own-account"),
    "ci_start_no_task": ("takes it over", "--rerun --check <check> --wg <wg_id>"),
    "ci_start_other_workgroup": ("--wg", "wg list --org <org_id>"),
    "ci_start_not_open": ("Reopen it",),
    "ci_start_not_the_head": ("pr show <pull>", "again in a few minutes", "half an hour", "review.verdict"),
    "ci_start_review1_missing": ("review.verdict", "--past-review"),
    "ci_start_unknown_check": ("--check", "kind light", "heavy runs"),
    "ci_start_duplicate": ("pr ci-starts <pull> --wg <wg_id>", "Where this answer has a `wg_id`", "run again"),
    "ci_start_session": ("ci.rerun", "local agent", "hosted orchestrator", "--past-review"),
    "ci_start_wg_write": ("admin", "write access"),
    "ci_start_org_admin": ("without `--past-review`", "an admin runs"),
    "ci_start_wg_archived": ("GitHub", "live workgroup"),
}
"""What the step of each refusal has to name."""


def test_every_refusal_of_this_path_has_a_step_that_names_the_way() -> None:
    known = {reason for (_error, reason) in NEXT_FOR_REASON if reason.startswith("ci_start_")}
    assert known - {cistart.SWITCHED_OFF} == set(STEPS)
    for reason, words in STEPS.items():
        told = NEXT_FOR_REASON[("hub_refused", reason)]
        assert [word for word in words if word not in told] == [], reason


@pytest.mark.parametrize("named", [True, False], ids=["readable", "hidden"])
@pytest.mark.parametrize("given", [False, True], ids=["found", "--wg"])
def test_a_duplicate_names_the_workgroup_whose_list_shows_the_start(
    tool: Tool, scene: Scene, given: bool, named: bool
) -> None:
    """A pull request linked in two workgroups: the start waits in the other one. The command shows the workgroup the
    hub names and sends nothing there; without a name it guesses none. Red on `4fd86805`, which named the workgroup the
    start was sent to, whose list is empty."""
    task, other = uuid7(), uuid7()
    tasked(scene, task)
    ref = _kept_outside(scene, task)
    detail = {"reason": "duplicate", **({"wg_id": other} if named else {})}
    serve(scene.hub, "POST", f"/v1/workgroups/{scene.wg}/ci-starts", 409, {"error": "conflict", "detail": detail})
    found = tool.run("pr", "ci-start", ref, *NAMED, *(("--wg", scene.wg) if given else ()))[1]
    assert (found["ok"], found["reason"], found.get("wg_id")) == (False, "duplicate", other if named else None)
    assert "pr ci-starts <pull> --wg <wg_id>" in found["next"]
    assert len([r for r in scene.hub.requests if r.path.endswith("/ci-starts")]) == 1


def test_the_help_of_the_start_names_the_admins_way() -> None:
    [told] = [entry.doc.summary for entry in lookup.entries(cli.build_parser()) if entry.command == "pr ci-start"]
    assert ("admin role" in told, "--past-review" in told) == (True, True)


def test_another_failure_of_the_hub_comes_as_it_is(tool: Tool, hub: HubFake, wg: str) -> None:
    serve(hub, "POST", f"/v1/workgroups/{wg}/ci-starts", 503, {"error": "unavailable"})
    found = tool.run("pr", "ci-start", PULL, *NAMED, "--wg", wg)[1]
    assert (found["ok"], "reason" in found) == (False, False)


def test_an_admins_start_past_the_review_rule(tool: Tool, hub: HubFake, wg: str) -> None:
    """ADR-4463: the flag is sent only when it is given, never beside `--rerun`, and the answer says what it passed
    over - nothing where the Review 1 was there."""
    path = f"/v1/workgroups/{wg}/ci-starts"
    base = ("pr", "ci-start", PULL, *NAMED, "--past-review", "--wg", wg)
    assert tool.run(*base, "--rerun")[1]["reason"] == "past_review"
    for passed in (True, False):
        serve(hub, "POST", path, 200, start(past_review=passed))
        found = tool.run(*base)[1]
        assert ("past the missing Review 1" in found["lines"][0]) is passed
    sent = [json.loads(r.raw) for r in hub.requests if r.method == "POST" and r.path.endswith("/ci-starts")]
    assert [(body["past_review"], body["checks"]) for body in sent] == [(True, ["unit"])] * 2
    # a stored start without names, from before ADR-4552, still reads as the heavy checks it asked for
    serve(hub, "GET", path, 200, {"starts": [start(past_review=True)], "cut": False})
    assert tool.run("pr", "ci-starts", PULL, "--wg", wg)[1]["lines"] == [f"open: {HEAD[:12]} checks=heavy past_review"]


@pytest.mark.parametrize(
    ("changes", "line", "hint"),
    [
        ({"state": "refused", "reason": "other_workgroup"}, "reason=other_workgroup", "--wg <wg_id>"),
        ({"state": "refused", "reason": "not_from_session"}, "reason=not_from_session", "--own-account"),
        ({"state": "refused", "reason": "unknown_check"}, "reason=unknown_check", ".agent/ci.json on the base branch"),
        ({"state": "refused", "reason": "unknown_check"}, "reason=unknown_check", "a heavy check never runs in the CI"),
        ({"state": "refused", "reason": "pull_request_left"}, "reason=pull_request_left", "--past-review"),
        ({"waiting": "head_not_synced"}, " waiting=head_not_synced", "the label ci"),
        ({"waiting": "head_not_synced", "state": "expired"}, " waiting=head_not_synced", "expires"),
        ({"unserved": True}, " unserved", "--own-account"),
        ({"unserved": True, "state": "expired"}, " unserved", "--own-account"),
    ],
)
def test_a_start_that_starts_nothing_says_what_to_do(
    tool: Tool, hub: HubFake, wg: str, *, changes: dict[str, Any], line: str, hint: str
) -> None:
    serve(hub, "GET", f"/v1/workgroups/{wg}/ci-starts", 200, {"starts": [start(**changes), start()], "cut": False})
    lines = tool.run("pr", "ci-starts", PULL, "--wg", wg)[1]["lines"]
    assert lines[0].endswith(line)
    assert (len(lines), hint in lines[-1]) == (3, True)


def test_a_start_another_controller_took_needs_no_hint(tool: Tool, hub: HubFake, wg: str) -> None:
    taken = start(unserved=True, waiting="head_not_synced", state="taken")
    serve(hub, "GET", f"/v1/workgroups/{wg}/ci-starts", 200, {"starts": [taken], "cut": False})
    assert len(tool.run("pr", "ci-starts", PULL, "--wg", wg)[1]["lines"]) == 1


def test_the_starts_are_listed_with_the_reason_of_a_refused_one(tool: Tool, hub: HubFake, wg: str) -> None:
    refused = start(state="refused", reason="unknown_check", checks=["nope"], ended_at=TIME, device_id=uuid7())
    serve(hub, "GET", f"/v1/workgroups/{wg}/ci-starts", 200, {"starts": [refused, start()], "cut": False})
    found = tool.run("pr", "ci-starts", PULL, "--wg", wg)[1]
    assert (found["ok"], found["cut"], len(found["starts"])) == (True, False, 2)
    assert found["lines"][:2] == [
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
    found = tool.run("pr", "ci-start", PULL, *NAMED)[1]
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


def _kept_outside(scene: Scene, task: str | None) -> str:
    """`DFXswiss/other#7`, in a repository no organization lists, as the hub's row names its task; its reference."""
    records = f"/v1/orgs/{scene.org}/pulls/dfxswiss/other/7/records"
    kept = {} if task is None else {"pull": {"task_id": task}}
    serve(scene.hub, "GET", records, 200, {"records": [], "next": None, "head_records": [], **kept})
    return "DFXswiss/other#7"


def test_a_pull_request_outside_the_core_repositories_finds_the_workgroup_of_its_task(tool: Tool, scene: Scene) -> None:
    """The incident of 2026-12-28 (DFXServer/server#4212): kept for a task, in a repository the organization does not
    list. Red on the old state: `ci_start_not_kept`."""
    task = uuid7()
    tasked(scene, task)
    ref = _kept_outside(scene, task)
    serve(scene.hub, "POST", f"/v1/workgroups/{scene.wg}/ci-starts", 200, start(repo="dfxswiss/other", number=7))
    found = tool.run("pr", "ci-start", ref, *NAMED)[1]
    assert (found["ok"], found["wg_id"]) == (True, scene.wg), found
    _kept_outside(scene, None)  # a hub that keeps no such row
    assert tool.run("pr", "ci-start", ref, *NAMED)[1]["reason"] == "ci_start_not_kept"
    serve(scene.hub, "GET", f"/v1/orgs/{scene.org}/pulls/dfxswiss/other/7/records", 503, {"error": "unavailable"})
    assert tool.run("pr", "ci-start", ref, *NAMED)[1]["ok"] is False


def test_a_task_the_user_may_not_read_is_no_missing_pull_request(tool: Tool, scene: Scene) -> None:
    ref = _kept_outside(scene, uuid7())
    found = tool.run("pr", "ci-start", ref, *NAMED)[1]
    assert (found["error"], found["reason"]) == ("hub_refused", "ci_start_no_access")
    assert found["next"] == NEXT_FOR_REASON[("hub_refused", "ci_start_no_access")]


@pytest.mark.parametrize("given", [False, True], ids=["found", "--wg"])
def test_the_workgroup_the_hub_names_is_asked_once_unless_the_user_named_one(
    tool: Tool, scene: Scene, given: bool
) -> None:
    """A session of another workgroup created the pull request, so its checks belong there; `--wg` is taken at its
    word, and the refusal names the workgroup."""
    task, other = uuid7(), uuid7()
    tasked(scene, task)
    ref = _kept_outside(scene, task)
    elsewhere = {"error": "conflict", "detail": {"reason": "other_workgroup", "wg_id": other}}
    serve(scene.hub, "POST", f"/v1/workgroups/{scene.wg}/ci-starts", 409, elsewhere)
    serve(scene.hub, "POST", f"/v1/workgroups/{other}/ci-starts", 200, start(repo="dfxswiss/other", number=7))
    found = tool.run("pr", "ci-start", ref, *NAMED, *(("--wg", scene.wg) if given else ()))[1]
    assert (found["ok"], found["wg_id"]) == (not given, other)
    if not given:  # the start stands in the list of the workgroup it went to, not in that of the task's
        shown = f"pr ci-starts {ref} --wg {other}"
        assert found["lines"][-1].endswith(shown)
        serve(scene.hub, "GET", f"/v1/workgroups/{other}/ci-starts", 200, {"starts": [start()], "cut": False})
        assert len(tool.run(*shown.split())[1]["starts"]) == 1  # the command as printed
    serve(scene.hub, "POST", f"/v1/workgroups/{other}/ci-starts", 409, elsewhere)
    before = len(scene.hub.requests)
    assert tool.run("pr", "ci-start", ref, *NAMED)[1]["reason"] == "other_workgroup"
    assert len([r for r in scene.hub.requests[before:] if r.path.endswith("/ci-starts")]) == 2


@pytest.mark.parametrize(
    ("ref", "reason"),
    [("DFXswiss/other#1", "ci_start_not_kept"), (PULL, "ci_start_no_task")],
)
def test_without_wg_a_pull_request_without_a_kept_row_or_a_task_is_refused(
    tool: Tool, scene: Scene, ref: str, reason: str
) -> None:
    scene.keep(row())  # kept, without a task
    for argv in (("pr", "ci-start", ref, *NAMED), ("pr", "ci-starts", ref)):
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
