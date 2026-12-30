"""U-HUB-dfx-app (ADR-3794; `agent_hub.dfx_app.display`): the check runs of the App that only show a run on the page of
a pull request. Which check run is one, which names one never carries, which bodies the provider sends, and that no
reader of the checks of a head takes one for a check: neither the hub's nor the device's."""

from __future__ import annotations

import asyncio
import itertools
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
        ({"id": 6080269}, "test", True),
        ({"id": 6080269, "slug": "other-ci"}, "test", False),
        ({"id": 777, "slug": "dfx-agent"}, "test", False),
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


PARTS_OF_ID = ["absent", None, 6080269, 777, 0, -1, True, 6080269.0, "6080269"]
PARTS_OF_SLUG = ["absent", None, "dfx-agent", "other-ci", "", 5]
SUITES = ["absent", None, {}, APP, {"id": 6080269}, {"id": 6080269, "slug": "other-ci"}, {"id": 0}, ACTIONS, "x"]


def test_only_what_names_the_app_in_every_part_there_is_a_display_for_the_hub_and_the_device() -> None:
    """Raw rows, every part of the run's and its suite's App right, missing, null, another App's or unreadable: a part
    that is there and wrong is never taken for a missing one."""
    for app_id, slug, suite in itertools.product(PARTS_OF_ID, PARTS_OF_SLUG, SUITES):
        app = {key: part for key, part in (("id", app_id), ("slug", slug)) if part != "absent"}
        run = {**run_("test", "failure", app), "check_suite": {} if suite == "absent" else {"app": suite}}
        named = [part for part in app.values() if part is not None]
        right = bool(named) and all(repr(part) in ("6080269", "'dfx-agent'") for part in named)
        shown = right and suite in ("absent", None, {}, APP, {"id": 6080269})
        assert (display.is_display(run), merge.is_display(run)) == (shown, shown), run
        assert not (display.is_display(run) and display.contested(run))
    no_objects: list[Any] = ["dfx-agent", [], 5]
    for broken in no_objects:  # where the App or the suite stands
        for run in ({"name": "test", "app": broken}, {"name": "test", "app": APP, "check_suite": broken}):
            assert (display.is_display(run), merge.is_display(run)) == (False, False)


@pytest.mark.parametrize("app", [{"id": 0, "slug": "dfx-agent"}, {"id": 6080269, "slug": ""}, {"id": 0}])
def test_a_failure_with_an_unreadable_app_is_a_check_of_the_gate_and_of_the_device(app: Run) -> None:
    read: Any = Listing([run_("build", "failure", app), run_("test", "success", ACTIONS)])
    assert asyncio.run(merge.checks_of(read, REPO, HEAD))["state"] == "failure"
    runs, _statuses = asyncio.run(gate.checks_of(read, REPO, HEAD))
    assert [(run["name"], run["conclusion"]) for run in runs] == [("build", "failure"), ("test", "success")]
    assert checks.marked(run_("build", "failure", app)) == {}


@pytest.mark.parametrize(
    ("one", "other", "same"),
    [
        ((1, "a"), (1, "a"), True),
        ((1, "a"), (1, None), True),
        ((1, None), (1, None), True),
        ((1, "a"), (None, "a"), True),
        ((None, "a"), (None, "a"), True),
        ((1, "a"), (2, "b"), False),
        ((1, None), (2, "b"), False),
        ((None, "a"), (2, "b"), False),
        ((1, "a"), (1, "b"), None),
        ((1, "a"), (2, "a"), None),
        ((1, None), (None, "a"), None),
        ((1, "a"), (None, None), None),
        ((None, None), (None, None), None),
        ((1, "a"), (1, ""), None),
        ((1, "a"), (0, "a"), None),
        ((1, "a"), (0, None), False),
        ((1, None), (True, None), False),
        ((1, None), (1.0, None), False),
    ],
)
def test_two_apps_are_the_same_only_where_nothing_contradicts_it(
    one: tuple[Any, Any], other: tuple[Any, Any], same: bool | None
) -> None:
    assert display.same_app(one, other) is display.same_app(other, one) is same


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
