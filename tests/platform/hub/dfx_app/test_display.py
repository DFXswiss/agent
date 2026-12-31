"""U-HUB-dfx-app (ADR-3794; `agent_hub.dfx_app.display`): the check runs of the App that only show a run on the page of
a pull request. Which check run is one, which names one never carries, which bodies the provider sends, and that no
reader of the checks of a head takes one for a check: neither the hub's nor the device's."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.automerge.rules import checks, gate
from agent_hub.dfx_app import display, identity
from agent_hub.mergepolicy import inputs
from agent_hub.pulls import graphql
from agent_runner.github import merge, pullquery
from tests.platform.hub.mergepolicy.test_inputs import GATED, HEAD, REPO, FakeRead, _answers
from tests.platform.hub.pulls.github_double import check_run

APPROVAL = frozenset({"agent/approval"})
APP = {"id": 6080269, "slug": "dfx-agent"}
ACTIONS = {"id": 15368, "slug": "github-actions"}
BODY: dict[str, Any] = {
    "name": "test",
    "head_sha": "a" * 40,
    "status": "in_progress",
    "details_url": "https://github.com/DFXswiss/agent/actions/runs/1",
    "output": {"title": "running", "summary": "running"},
}
Run = dict[str, Any]


def run_(name: str, conclusion: str | None = "success", app: Run | None = None) -> Run:
    """A check run as GitHub's REST API lists it, by default of the hub's App."""
    status = "in_progress" if conclusion is None else "completed"
    return {"id": 7, "name": name, "status": status, "conclusion": conclusion, "app": APP if app is None else app}


@pytest.mark.parametrize(
    ("app", "name", "shown"),
    [
        (APP, "test", True),
        (APP, "run of release gate", True),
        (APP, "agent/light-checks", True),
        (APP, "agent/approval", False),
        (APP, "Agent/Approval ", False),
        (APP, "agent/ci", False),
        ({"slug": "dfx-agent"}, "test", True),
        (ACTIONS, "test", False),
        (ACTIONS, "agent/light-checks", False),
        ({}, "test", False),
        (None, "test", False),
    ],
)
def test_a_display_is_a_check_run_of_the_app_without_a_verdict_s_name(app: Run | None, name: str, shown: bool) -> None:
    run = {"name": name, "app": app}
    assert display.is_display(run) is shown
    assert merge.is_display(run) is shown


@pytest.mark.parametrize(
    ("app", "name", "verdict"),
    [
        (APP, "agent/ci", True),
        (APP, "agent/migrations", True),
        ({"slug": "dfx-agent"}, "agent/ci", True),
        (APP, "test", False),
        (APP, "agent/light-checks", False),
        ({"id": 1, "slug": "dfx-agent"}, "agent/ci", False),
        (ACTIONS, "agent/ci", False),
        ({}, "agent/ci", False),
        (None, "agent/ci", False),
    ],
)
def test_a_verdict_is_a_check_run_of_the_app_that_is_no_display(app: Run | None, name: str, verdict: bool) -> None:
    run = {"name": name, "app": app}
    assert display.is_verdict(run) is verdict
    assert (checks.marked(run) == {checks.OWN: True}) is verdict


def _named(conclusion: str | None, ident: int, app: Run = APP) -> Run:
    found = {**run_("agent/migrations", conclusion, app), "id": ident}
    return {**found, **checks.marked(found)}


@pytest.mark.parametrize(
    ("runs", "states", "found"),
    [
        ([], [], []),
        ([], ["success"], ["success"]),
        ([_named("success", 1)], [], ["success"]),
        ([_named(None, 1)], [], ["pending"]),
        ([_named("cancelled", 1)], [], ["failure"]),
        ([_named(None, 1), _named("success", 2)], [], ["success"]),
        ([_named(None, 2), _named("success", 1)], [], ["pending"]),
        ([_named("failure", 1, ACTIONS)], ["success"], ["success"]),
        ([_named("success", 1)], ["success"], ["success"]),
        ([_named("success", 1)], ["pending"], ["pending"]),
        ([_named(None, 1)], ["success"], ["pending"]),
        ([_named("failure", 1)], ["success"], ["failure"]),
        ([_named("success", 1)], ["error"], ["failure"]),
    ],
)
def test_the_app_s_newest_own_run_reads_as_a_status_and_the_worse_of_both_counts(
    runs: list[Run], states: list[str], found: list[str]
) -> None:
    other = {"context": "agent/format", "state": "pending"}
    statuses = [other, *({"context": "agent/migrations", "state": state} for state in states)]
    merged = checks.with_own_run("agent/migrations", runs, statuses)
    assert [status["state"] for status in merged if status["context"] == "agent/migrations"] == found
    assert other in merged


@pytest.mark.parametrize(
    ("app", "suite", "shown"),
    [
        ({"id": 6080269}, None, True),
        ({"id": 6080269}, {"slug": "dfx-agent"}, True),
        ({"slug": "dfx-agent"}, {"id": 6080269}, True),
        (APP, APP, True),
        ({"id": 6080269, "slug": "other-ci"}, None, False),
        ({"id": 6080269, "slug": ""}, None, False),
        ({"id": 777, "slug": "dfx-agent"}, None, False),
        ({"id": "x", "slug": "dfx-agent"}, None, False),
        ({"id": 6080269}, {"id": 6080269, "slug": "other-ci"}, False),
        (APP, {"slug": "other-ci"}, False),
        (APP, {"id": 777}, False),
        (APP, ACTIONS, False),
    ],
)
def test_a_check_run_that_names_another_app_anywhere_is_a_check(app: Run, suite: Run | None, shown: bool) -> None:
    """The ID or the slug alone names the hub's App; what contradicts it, on the run or on its suite, makes a check, and
    no verdict of the App."""
    run = {"name": "test", "app": app, "check_suite": {"id": 5, "app": suite}}
    assert display.is_display(run) is shown
    assert merge.is_display(run) is shown
    assert not display.is_verdict(run)
    assert display.is_verdict({**run, "name": "agent/ci"}) is shown


@pytest.mark.parametrize(
    ("app", "suite", "apart"),
    [
        (APP, APP, False),
        ({"slug": "dfx-agent"}, None, False),
        (ACTIONS, ACTIONS, False),
        (ACTIONS, None, False),
        ({"slug": "other-ci"}, ACTIONS, False),
        (None, None, True),
        ({}, {}, True),
        (None, ACTIONS, False),
        ({"id": 6080269, "slug": "other-ci"}, None, True),
        ({"id": 777, "slug": "dfx-agent"}, None, True),
        (APP, ACTIONS, True),
        (ACTIONS, APP, True),
        ({"slug": "other-ci"}, None, True),
    ],
)
def test_a_run_stands_apart_where_nothing_proves_who_posted_it(app: Run | None, suite: Run | None, apart: bool) -> None:
    run = {"name": "test", "app": app, "check_suite": {"id": 5, "app": suite}}
    assert display.apart(run) is apart
    other = {checks.DISPLAY: True} if display.is_display(run) else {}
    assert checks.marked(run) == ({checks.APART: True} if apart else other)


@pytest.mark.parametrize(
    ("app", "unproven"),
    [
        ((6080269, "dfx-agent"), False),
        ((6080269, None), False),
        ((None, "dfx-agent"), False),
        ((777, "other-ci"), False),
        ((777, None), False),
        ((6080269, "other-ci"), True),
        ((777, "dfx-agent"), True),
        ((None, "other-ci"), True),
        ((None, None), True),
    ],
)
def test_a_stored_app_that_contradicts_itself_or_names_no_id_is_unproven(
    app: tuple[int | None, str | None], unproven: bool
) -> None:
    assert display.unproven(*app) is unproven


@pytest.mark.parametrize("doubted", [40, 41])
def test_a_required_check_is_not_green_by_a_run_that_replaces_another_app_s_failure(doubted: int) -> None:
    """Review 2 of #4535, at a release's inputs: only the newest run of a name counted, whoever posted it."""
    apps = {40: ACTIONS, 41: ACTIONS} | {doubted: {"id": 6080269, "slug": "other-ci"}}
    ended = {40: "failure", 41: "success"}
    runs = [{**run_("check", conclusion, apps[ident]), "id": ident} for ident, conclusion in ended.items()]
    rules = [{"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "check"}]}}]
    read = FakeRead(_answers(rules=rules, runs=runs))
    assert asyncio.run(inputs.release_gate(read, REPO, "main", HEAD, gated=())) == "failure"
    # a pass that proves no poster stands in for nothing
    lists = [{**runs[1], checks.APART: True}]
    assert inputs.gate_state(("check",), lists, []) == "missing"


@pytest.mark.parametrize(("app", "state"), [(None, "missing"), ({}, "missing"), (ACTIONS, "success")])
def test_a_pass_without_any_app_never_satisfies_a_release_gate(app: Run | None, state: str) -> None:
    """Review 2 of #4560: such a run read as an ordinary one, so its pass alone met a required check."""
    runs = [{**run_("check", "success", ACTIONS), "app": app, "id": 41}]
    rules = [{"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "check"}]}}]
    read = FakeRead(_answers(rules=rules, runs=runs))
    assert asyncio.run(inputs.release_gate(read, REPO, "main", HEAD, gated=())) == state


def test_the_device_and_the_command_line_know_the_one_app() -> None:
    from agent_cli import pr_lifecycle  # noqa: PLC0415 - the tool's own copy

    found = identity.load()
    own = (found.app_id, found.slug)
    assert display.app() == own
    assert own == (merge.APP_ID, merge.APP_SLUG)
    assert own == (pr_lifecycle.DISPLAY_APP, pr_lifecycle.DISPLAY_SLUG)


@pytest.mark.parametrize(
    "name",
    [
        *sorted(display.VERDICTS),
        "agent/approval",
        "agent/anything",
        "Release Gate",
        "release gate / source",
        "PR CI / Quality",
    ],
)
def test_a_workflow_named_like_a_verdict_shows_under_another_name(name: str) -> None:
    required = ("pr ci",)
    assert display.reserved(name, required)
    assert display.name_of(name, required) == f"run of {name}"
    assert not display.reserved(display.name_of(name, required), required)


def test_a_name_is_one_printable_line_of_bounded_length() -> None:
    assert display.name_of("  due\ttests\n ") == "due tests"
    assert display.name_of("\n") == "workflow"
    assert len(display.name_of("x" * 5000)) == len(display.name_of("agent/" + "x" * 5000)) == display.NAME_MAX
    assert display.name_of("release gates") == "release gates"


def test_a_name_never_ends_like_the_context_of_a_run_s_own_result() -> None:
    end = " (workflow_dispatch)"
    assert display.name_of(f"platform-web / web{end}") == "platform-web / web"
    assert display.name_of(f"a38{end}{end.upper()}") == "run of a38"
    assert not display.reserved(display.name_of("w" * (display.NAME_MAX - len(end)) + end))


def _without(*names: str) -> Run:
    return {key: value for key, value in BODY.items() if key not in names}


ENDED = {**BODY, "status": "completed", "conclusion": "failure"}


@pytest.mark.parametrize(
    ("method", "body"),
    [
        ("POST", BODY),
        ("POST", {**BODY, "status": "queued", "external_id": "1:1", "started_at": "2026-12-28T10:00:00Z"}),
        ("POST", {**ENDED, "completed_at": "2026-12-28T10:00:00Z"}),
        ("PATCH", _without("head_sha")),
    ],
)
def test_a_display_in_its_form_is_sent(method: str, body: Run) -> None:
    assert display.refusal(method, body, APPROVAL) is None


@pytest.mark.parametrize(
    ("method", "body"),
    [
        ("POST", None),
        ("POST", [BODY]),
        ("POST", _without("head_sha")),
        ("POST", _without("details_url")),
        ("POST", {**BODY, "head_sha": "develop"}),
        ("POST", {**BODY, "actions": []}),
        ("PATCH", BODY),
        ("POST", {**BODY, "name": "n" * 201}),
        ("POST", {**BODY, "name": "a\nb"}),
        ("POST", {**BODY, "status": "waiting"}),
        ("POST", {**BODY, "status": []}),
        ("POST", {**BODY, "conclusion": "success"}),
        ("POST", {**BODY, "status": "completed"}),
        ("POST", {**ENDED, "conclusion": "stale"}),
        ("POST", {**ENDED, "conclusion": None}),
        ("POST", {**BODY, "output": "running"}),
        ("POST", {**BODY, "output": {"title": "running"}}),
        ("POST", {**BODY, "output": {"title": "", "summary": "x"}}),
        ("POST", {**BODY, "output": {"title": "x", "summary": "x" * 1025}}),
        ("POST", {**BODY, "details_url": "http://github.com"}),
        ("POST", {**BODY, "external_id": 7}),
    ],
)
def test_every_other_form_is_refused(method: str, body: Any) -> None:
    assert display.refusal(method, body, APPROVAL) == "body_refused"


# --- no reader of the checks of a head takes a display for a check ----------------------------------------------------

STATES = [None, "success", "failure", "cancelled"]
"""What a shown run may say: that it goes, and each kind of end."""


@pytest.mark.parametrize("conclusion", STATES)
def test_the_rules_of_ready_and_the_merge_count_no_display(conclusion: str | None) -> None:
    shown = {**run_("test", conclusion), **checks.marked(run_("test", conclusion))}
    real = {"name": "test", "status": "completed", "conclusion": "success"}
    assert checks.marked(run_("test", conclusion, ACTIONS)) == {}
    assert checks.judged([shown, real]) == [real]
    assert checks.checks_state([shown], []) == "none"  # it turns no head green
    assert checks.checks_state([shown, real], []) == "success"  # and holds none
    # GitHub counts it in its word `unstable`, which the hub then takes for its own doing alone
    assert checks.only_hub_statuses_open([shown, real], [])
    assert not checks.only_hub_statuses_open([shown, {**real, "conclusion": "failure"}], [])
    assert not checks.only_hub_statuses_open([real], [])


@pytest.mark.parametrize(
    ("app", "suite", "own"),
    [
        (APP, None, True),
        (APP, APP, True),
        ({"id": 777, "slug": "dfx-agent"}, None, False),
        ({"id": 6080269, "slug": "other-ci"}, None, False),
        (APP, ACTIONS, False),
        (ACTIONS, None, False),
        ({}, None, False),
        (None, APP, False),
    ],
)
def test_only_a_heavy_run_of_the_controller_s_own_app_is_left_out(
    app: Run | None, suite: Run | None, own: bool
) -> None:
    """ADR-4552, with `reports` `both` or `check_runs`: a red run of the controller for a heavy check is no check of the
    head; the same name from another App, or from none, is, and so is the controller's other check."""
    heavy = frozenset({"agent/coverage"})

    def listed(name: str) -> Run:
        run = {**run_(name, "failure"), "app": app, "check_suite": {"id": 5, "app": suite}}
        return {**run, **checks.marked(run)}

    red, light = listed("agent/coverage"), listed("agent/format")
    assert checks.without_heavy_runs([red, light], heavy) == ([light] if own else [red, light])
    assert checks.without_heavy_runs([red], frozenset()) == [red]
    assert checks.only_hub_statuses_open([red], [], heavy) is own
    assert not checks.only_hub_statuses_open([red, light], [], heavy)


@pytest.mark.parametrize("conclusion", STATES)
def test_a_display_stands_in_for_no_release_gate_and_no_required_check(conclusion: str | None) -> None:
    """Not even one called like the gate: the provider refuses such a name, and the reader does not rely on it."""
    rules = [{"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "check"}]}}]
    statuses = [{"context": "release gate", "state": "success"}]
    found = [run_("release gate", conclusion), run_("check", conclusion)]

    def state(runs: list[Run]) -> str | None:
        read = FakeRead(_answers(rules=rules, runs=runs, statuses=statuses))
        return asyncio.run(inputs.release_gate(read, REPO, "main", HEAD, gated=GATED))

    assert state(found) == state([]) == "missing"
    assert state([*found, run_("check", "success", ACTIONS)]) == "success"


class Listing:
    """The reads of the approval gate and of the device's merge check: the check runs and statuses of a commit."""

    def __init__(self, runs: list[Run]) -> None:
        self.runs = runs

    async def items(self, *_args: Any, **_kwargs: Any) -> list[Run]:
        return self.runs

    async def get(self, *_args: Any, **_kwargs: Any) -> Run:
        return {"sha": HEAD, "statuses": [], "total_count": 0}

    async def request(self, *_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(data=await self.get())


@pytest.mark.parametrize("conclusion", STATES)
def test_the_approval_gate_and_the_device_read_no_display(conclusion: str | None) -> None:
    shown = [run_("test", conclusion), run_("agent/light-checks", conclusion)]
    real = [run_("test", "success", ACTIONS), run_("agent/approval", "success")]
    read: Any = Listing([*shown, *real])
    device = asyncio.run(merge.checks_of(read, REPO, HEAD))
    assert (device["state"], [run["name"] for run in device["check_runs"]]) == ("success", ["test", "agent/approval"])
    runs, statuses = asyncio.run(gate.checks_of(read, REPO, HEAD))
    assert ([run["name"] for run in runs], statuses) == (["test", "agent/approval"], [])
    alone: Any = Listing(shown)
    assert asyncio.run(merge.checks_of(alone, REPO, HEAD))["state"] == "none"
    assert asyncio.run(gate.checks_of(alone, REPO, HEAD)) == ([], [])


def test_the_pull_reader_stores_no_display_and_not_its_suite() -> None:
    shown = check_run("test", 1, status="IN_PROGRESS", conclusion=None, workflow=None, suite_id=5)
    shown["checkSuite"]["app"] = {"databaseId": 6080269, "name": "DFX Agent"}
    verdict = check_run("agent/approval", 2, workflow=None, suite_id=5)
    verdict["checkSuite"]["app"] = {"databaseId": 6080269, "name": "DFX Agent"}
    assert graphql.parse_checks([shown]) == []
    found = graphql.parse_checks([shown, verdict, check_run("test", 3)])
    assert [check.name for check in found if check.kind == "check_run"] == ["agent/approval", "test"]
    assert "databaseId name" in graphql._CHECK_FIELDS


def test_the_device_s_brief_read_counts_no_display() -> None:
    def suite(ident: int, name: str, conclusion: str | None) -> Run:
        status = "IN_PROGRESS" if conclusion is None else "COMPLETED"
        nodes = [{"name": name, "status": status, "conclusion": conclusion}]
        return {
            "app": {"databaseId": ident},
            "checkRuns": {"pageInfo": {"hasNextPage": False}, "nodes": nodes},
        }

    def runs(*suites: Run) -> Any:
        return pullquery._runs({"checkSuites": {"pageInfo": {"hasNextPage": False}, "nodes": list(suites)}})

    assert "app { databaseId }" in pullquery.QUERY
    assert runs(suite(6080269, "test", None), suite(6080269, "agent/light-checks", "FAILURE")) == []
    assert len(runs(suite(6080269, "agent/approval", "SUCCESS"), suite(15368, "test", "SUCCESS"))) == 2
