"""ADR-1921: the hub's light-check rule of a merge (`agent_hub.automerge.rules.light`) with this repository's own
trusted `.github/pr-guard.json` requires both light jobs the release gate judges, `check` of `platform-pr-check` and
`static` of `platform-static`, on exactly the head. #1892 and #1913 reached develop with `check` alone; a head whose
`static` is missing, skipped, cancelled or still running is refused like one whose `check` is."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.automerge.rules import checks, gate, light, policy

ROOT = Path(__file__).resolve().parents[5]
TRUSTED: dict[str, Any] = json.loads((ROOT / ".github" / "pr-guard.json").read_text("utf-8"))
PR_CHECK = ".github/workflows/platform-pr-check.yml"
STATIC = ".github/workflows/platform-static.yml"


def wf(path: str, conclusion: str | None, ident: int) -> dict[str, Any]:
    status = "completed" if conclusion else "in_progress"
    item = {"id": ident, "path": path, "status": status, "conclusion": conclusion}
    return light.workflow_run_of({**item, "created_at": f"2026-12-21T13:00:{ident:02d}Z"})


def cr(name: str, conclusion: str | None, ident: int) -> dict[str, Any]:
    return {"id": ident, "name": name, "status": "completed" if conclusion else "in_progress", "conclusion": conclusion}


def refused(workflows: list[dict[str, Any]], runs: Sequence[Mapping[str, Any]]) -> str:
    """The code of the refusal, empty when the head may merge."""
    found = light.refusal(light.light_of(TRUSTED, "develop", frozenset()), workflows, gate.app_runs_of([*runs]))
    return "" if found is None else found.removeprefix(light.PREFIX).split(":", 1)[0]


def test_the_trusted_file_requires_both_light_jobs() -> None:
    assert light.light_of(TRUSTED, "develop", frozenset()) == light.Light((PR_CHECK, STATIC), ("check", "static"), ())
    assert checks.required_lifecycle(TRUSTED, "develop", frozenset()) == ((PR_CHECK, STATIC), ("check", "static"))


CHECK_GREEN = [wf(PR_CHECK, "success", 1)], [cr("check", "success", 11)]


@pytest.mark.parametrize(
    ("static_workflow", "static_run", "code"),
    [
        (None, None, "light_missing"),  # the incident: `static` never ran on the head
        ("success", None, "light_missing"),  # a workflow run without the job `static`
        (None, "success", "light_missing"),  # a check run alone is no workflow run of platform-static
        ("skipped", "skipped", "light_failed"),
        ("cancelled", "cancelled", "light_failed"),
        ("failure", "failure", "light_failed"),
        (None, "skipped", "light_failed"),  # a skipped check run is no pass, and a failure is named first
        ("in_progress", "in_progress", "light_pending"),
        ("success", "success", ""),
    ],
)
def test_static_is_required_like_check(static_workflow: str | None, static_run: str | None, code: str) -> None:
    workflows, runs = list(CHECK_GREEN[0]), list(CHECK_GREEN[1])
    if static_workflow is not None:
        workflows.append(wf(STATIC, None if static_workflow == "in_progress" else static_workflow, 2))
    if static_run is not None:
        runs.append(cr("static", None if static_run == "in_progress" else static_run, 12))
    assert refused(workflows, runs) == code


@pytest.mark.parametrize("conclusion", ["failure", None], ids=["failed", "running"])
@pytest.mark.parametrize("ident", [None, 0, -1, "7", True, 2**63])
def test_a_run_without_an_id_is_never_hidden_by_a_newer_green_one(ident: Any, conclusion: str | None) -> None:
    """Of the two workflow runs of the same second, and of the two check runs of one name. Red before for both: the one
    without an ID in form sorted as the oldest."""
    code, green = "light_pending" if conclusion is None else "light_failed", wf(STATIC, "success", 2)
    status = "in_progress" if conclusion is None else "completed"
    item = {"id": ident, "path": STATIC, "status": status, "conclusion": conclusion}
    odd = light.workflow_run_of({**item, "created_at": "2026-12-21T13:00:02Z"})
    runs = [*CHECK_GREEN[1], cr("static", "success", 12)]
    assert refused([*CHECK_GREEN[0], green], runs) == ""
    for flows in ([odd, green], [green, odd]):
        assert refused([*CHECK_GREEN[0], *flows], runs) == code
    unnamed = {**cr("static", conclusion, 0), "id": ident, "external_id": "0123456789ab"}
    for listed in ([unnamed, *runs], [*runs, unnamed]):
        assert refused([*CHECK_GREEN[0], green], listed) == code


@pytest.mark.parametrize("ident", [None, 0, 2**63])
def test_a_green_run_without_an_id_hides_no_failed_one(ident: int | None) -> None:
    """Red before for `2**63`, which is no ID the hub keeps and sorted as the newest, of the check runs as well as of
    the workflow runs of one second."""
    runs = [*CHECK_GREEN[1], {**cr("static", "success", 0), "id": ident}, cr("static", "failure", 12)]
    assert refused([*CHECK_GREEN[0], wf(STATIC, "success", 2)], runs) == "light_failed"
    item = {"id": ident, "path": STATIC, "status": "completed", "conclusion": "success"}
    green = light.workflow_run_of({**item, "created_at": "2026-12-21T13:00:02Z"})
    passed = [*CHECK_GREEN[1], cr("static", "success", 12)]
    assert refused([*CHECK_GREEN[0], green, wf(STATIC, "failure", 2)], passed) == "light_failed"
    named = [{**run, checks.OWN: True} for run in runs[1:]]
    assert checks.with_own_run("static", named, [])[0]["state"] == "failure"


@pytest.mark.parametrize("value", [1, 2**63 - 1])
def test_an_id_of_github_is_a_whole_number_the_hub_can_keep(value: int) -> None:
    assert checks.github_id(value) == value
    for odd in (0, -1, 2**63, True, 1.0, "1", None):
        assert checks.github_id(odd) is None


@pytest.mark.parametrize("ident", [0, 2**63, True, None])
def test_an_approval_without_an_id_never_stands_as_the_newest(ident: Any) -> None:
    """Red before for `2**63`: the green approval hid the later red one."""
    form = {"name": "approval", "status": "completed", "app": {"id": 5}}
    runs = [{**form, "id": ident, "conclusion": "success"}, {**form, "id": 7, "conclusion": "failure"}]

    async def items(*_: Any, **_named: Any) -> list[Any]:
        return runs

    read: Any = SimpleNamespace(items=items)
    asked: Any = SimpleNamespace(check_name="approval", check_app_id=5)
    assert asyncio.run(policy.approval_state(read, "o/r", "a" * 40, asked)) == "failure"


@pytest.mark.parametrize("conclusion", ["failure", None], ids=["failed", "running"])
def test_a_green_status_of_the_app_hides_no_run_without_an_id(conclusion: str | None) -> None:
    """Both of one context. Red before: the statuses stood in front of every check run, so the green one counted."""
    raw = json.dumps({"checks": [{"name": "lint", "command": "x", "cpus": 4, "kind": "light"}]}).encode()
    described = {"description": f"[{gate.version_of(raw)}] ok", "creator": {"login": "dfx-agent[bot]"}}
    green = gate.status_of({"context": "agent/lint", "state": "success", **described})
    odd = {**cr("agent/lint", conclusion, 0), "id": None, "app": {"slug": "dfx-agent"}}
    found = gate.found_of((green,), [odd])
    state = "pending" if conclusion is None else "failure"
    assert gate.refusal([], [], found, "dfx-agent[bot]", raw) == gate.GATE.format(state=state)
    # a run with an ID stands behind the status as on the device, and a green one without an ID holds nothing
    for run in ({**odd, "id": 5}, {**odd, "status": "completed", "conclusion": "success"}):
        assert gate.refusal([], [], gate.found_of((green,), [run]), "dfx-agent[bot]", raw) is None


def test_an_unplaced_check_run_counts_under_every_definition() -> None:
    """A red run without an ID holds the gate of agent CI too, also where it names an earlier definition."""
    raw = json.dumps({"checks": [{"name": "lint", "command": "x", "cpus": 4, "kind": "light"}]}).encode()
    app, login = {"app": {"slug": "dfx-agent"}}, "dfx-agent[bot]"
    green = {**cr("agent/lint", "success", 5), **app, "external_id": gate.version_of(raw)}
    for stamp in (gate.version_of(raw), "0123456789ab"):
        odd = {**cr("agent/lint", "failure", 0), **app, "id": None, "external_id": stamp}
        assert gate.refusal([], [], gate.app_runs_of([green]), login, raw) is None
        for listed in ([green, odd], [odd, green]):
            found = gate.app_runs_of([*listed])
            assert gate.refusal([], [], found, login, raw) == gate.GATE.format(state="failure")


NO_TIMES = (
    "9999-13-01T00:00:00Z",
    "9999-02-30T00:00:00Z",
    "9999-12-31T25:00:00Z",
    "9999-12-31T24:00:00Z",
    "9999-12-31T00:60:00Z",
    "9999-12-31T00:00:60Z",
)
"""Texts in the form of a time no calendar or clock has."""


@pytest.mark.parametrize("created", [None, "", "2026", "9999", 5, *NO_TIMES])
def test_a_run_without_a_time_in_form_is_judged_beside_the_newest(created: Any) -> None:
    """Nothing orders such a run. Red before: it counted as the oldest, or, with a text that sorts last, as the newest
    one and hid a failed one; for `NO_TIMES` red while only the form of the text was judged."""

    def undated(conclusion: str, ident: int) -> dict[str, Any]:
        item = {"id": ident, "path": STATIC, "status": "completed", "conclusion": conclusion, "created_at": created}
        return light.workflow_run_of(item)

    for first, second in (("failure", "success"), ("success", "failure"), ("failure", "failure")):
        flows = [undated(first, 1), wf(STATIC, second, 2)]
        for listed in (flows, flows[::-1]):
            assert checks.workflows_state((STATIC,), listed) == "failure"
    assert checks.workflows_state((STATIC,), [undated("success", 1), wf(STATIC, "success", 2)]) == "success"
    assert checks.workflows_state((STATIC,), [undated("success", 1)]) == "success"  # the only one needs no order


def test_check_stays_required() -> None:
    workflows = [wf(STATIC, "success", 2)]
    runs = [cr("static", "success", 12)]
    assert refused(workflows, runs) == "light_missing"
    assert refused([*workflows, wf(PR_CHECK, "cancelled", 1)], [*runs, cr("check", "cancelled", 11)]) == "light_failed"
