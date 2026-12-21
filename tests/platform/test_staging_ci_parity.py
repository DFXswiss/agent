"""No automatic CI on staging that is not automatic on develop (owner rule of 2026-12-21, ADR-1921).

The owner's words: "auf staging darf es keine automatischen ci läufe geben die nicht auch auf develop automatisch sind".
In English: no CI run may start automatically for staging unless it also starts automatically for develop.

The test reads the triggers of every workflow of `.github/workflows` (PyYAML reads the key `on` as `True`) and asks,
per event, whether it starts the workflow for the branch `staging` and for the branch `develop`:

- `push`: the branch filters `branches` / `branches-ignore` with GitHub's patterns (`*`, `**`, `!` negation, the last
  matching pattern decides); no branch filter means every branch, a filter of `tags` alone means no branch;
- `pull_request`, `pull_request_target`, `merge_group`: the same filters against the base branch;
- `workflow_run`: its `branches` filter against the branch of the run that triggers it, every branch without one;
- `schedule`, `issue_comment` and every other automatic event without a branch filter: they are not tied to a branch,
  so they count for both (a schedule runs on the default branch, develop);
- `workflow_dispatch` and `workflow_call` are no automatic start (a called workflow runs as part of its caller, whose
  triggers decide).

A workflow also starts automatically for develop when the gate `ci-after-review-1.yml` dispatches it after Review 1
(its `LIGHT` table). Job conditions (`if:`) are not read: a trigger that reaches staging counts even when a job then
skips, since the run starts. The release-process workflows that judge but run no tests are allowed by name
(`ALLOWED`).
"""

from __future__ import annotations

import ast
import re
import textwrap
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
GATE = "ci-after-review-1.yml"

ALLOWED: dict[str, str] = {
    "platform-release-gate.yml": "judges the release pull request staging -> main from its head's runs; no test",
    "platform-release-source.yml": "fails a pull request into staging or main that the release bot did not open",
    "auto-release-pr.yaml": "opens the release pull requests after a push to develop or staging; no test",
}
"""Release-process workflows allowed to start automatically for staging alone, each with its reason."""

MANUAL = frozenset({"workflow_dispatch", "workflow_call"})
BASE_EVENTS = frozenset({"push", "pull_request", "pull_request_target", "merge_group"})


def pattern(glob: str) -> re.Pattern[str]:
    """A branch pattern of GitHub's filter syntax: `**` any characters, `*` any but `/`, `?` one character."""
    out, index = "", 0
    while index < len(glob):
        if glob.startswith("**", index):
            out, index = out + ".*", index + 2
        elif glob[index] == "*":
            out, index = out + "[^/]*", index + 1
        elif glob[index] == "?":
            out, index = out + ".", index + 1
        else:
            out, index = out + re.escape(glob[index]), index + 1
    return re.compile(out)


def branch_matches(spec: Any, branch: str, include: str = "branches", exclude: str = "branches-ignore") -> bool:
    """Whether a trigger's branch filters let `branch` start it."""
    spec = spec if isinstance(spec, dict) else {}
    if include in spec:
        matched = False
        for entry in spec[include] or []:
            negated = str(entry).startswith("!")
            if pattern(str(entry).removeprefix("!")).fullmatch(branch):
                matched = not negated
        return matched
    if exclude in spec:
        return not any(pattern(str(entry)).fullmatch(branch) for entry in spec[exclude] or [])
    # a push filtered by tags alone starts for no branch push
    return not (include == "branches" and ("tags" in spec or "tags-ignore" in spec))


def triggers(data: dict[Any, Any]) -> dict[str, Any]:
    on = data.get(True, data.get("on"))
    if isinstance(on, str):
        return {on: None}
    if isinstance(on, list):
        return dict.fromkeys(on)
    return dict(on or {})


def starts_for(data: dict[Any, Any], branch: str) -> list[str]:
    """The automatic events of a workflow that start it for `branch`."""
    found = []
    for event, spec in triggers(data).items():
        if event in MANUAL:
            continue
        if event in BASE_EVENTS or event == "workflow_run":
            if branch_matches(spec, branch):
                found.append(event)
        else:
            found.append(event)  # no branch filter exists for it: it is no more staging's than develop's
    return found


def dispatched_after_review_1() -> frozenset[str]:
    """The light workflows the gate `ci-after-review-1.yml` dispatches after Review 1 (its `LIGHT` table)."""
    data = yaml.safe_load((WORKFLOWS / GATE).read_text(encoding="utf-8"))
    steps = [step for job in data["jobs"].values() for step in job["steps"]]
    (script,) = [step["run"] for step in steps if "\nLIGHT = {" in "\n" + str(step.get("run"))]
    for node in ast.parse(textwrap.dedent(script)).body:
        if isinstance(node, ast.Assign) and [ast.unparse(t) for t in node.targets] == ["LIGHT"]:
            return frozenset(ast.literal_eval(node.value))
    raise AssertionError(f"{GATE} assigns no LIGHT")


def workflows() -> dict[str, dict[Any, Any]]:
    return {path.name: yaml.safe_load(path.read_text(encoding="utf-8")) for path in sorted(WORKFLOWS.glob("*.y*ml"))}


def breaches(files: dict[str, dict[Any, Any]], allowed: Iterable[str], gate_light: frozenset[str]) -> list[str]:
    """Every workflow that starts automatically for staging and not for develop, with the events that do it."""
    found = []
    for name, data in sorted(files.items()):
        if name in allowed:
            continue
        staging = starts_for(data, "staging")
        if staging and not starts_for(data, "develop") and name not in gate_light:
            found.append(f"{name}: starts automatically for staging ({', '.join(staging)}) but not for develop")
    return found


def test_no_workflow_starts_automatically_for_staging_alone() -> None:
    assert breaches(workflows(), ALLOWED, dispatched_after_review_1()) == []


def test_every_allowed_workflow_exists_and_has_a_reason() -> None:
    for name, reason in ALLOWED.items():
        assert (WORKFLOWS / name).is_file(), name
        assert reason.strip(), name


def test_the_light_workflows_run_on_staging_and_on_develop() -> None:
    """The owner-verified state: platform-static and platform-pr-check start for staging and for develop."""
    files = workflows()
    for name in ("platform-static.yml", "platform-pr-check.yml"):
        assert "push" in starts_for(files[name], "staging"), name
        assert "push" in starts_for(files[name], "develop"), name


@pytest.mark.parametrize("name", ["test.yml", "platform-runner.yml", "platform-web.yml", "platform-web-e2e.yml"])
def test_the_heavy_suites_start_by_hand_only(name: str) -> None:
    assert set(triggers(workflows()[name])) <= MANUAL


@pytest.mark.parametrize(
    ("spec", "branch", "starts"),
    [
        (None, "staging", True),
        ({"branches": ["develop"]}, "staging", False),
        ({"branches": ["staging"]}, "staging", True),
        ({"branches": ["stag*"]}, "staging", True),
        ({"branches": ["release/*"]}, "release/x/y", False),
        ({"branches": ["release/**"]}, "release/x/y", True),
        ({"branches": ["**", "!staging"]}, "staging", False),
        ({"branches": ["**", "!staging"]}, "develop", True),
        ({"branches": ["!staging", "**"]}, "staging", True),
        ({"branches-ignore": ["staging", "main"]}, "staging", False),
        ({"branches-ignore": ["main"]}, "staging", True),
        ({"tags": ["v*"]}, "staging", False),
        ({"paths": ["src/**"]}, "staging", True),
    ],
)
def test_the_branch_filters_are_read_as_github_reads_them(spec: Any, branch: str, starts: bool) -> None:
    assert branch_matches(spec, branch) is starts


@pytest.mark.parametrize(
    ("on", "events"),
    [
        ({"push": {"branches": ["staging"]}}, "push"),
        ({"push": {"branches-ignore": ["develop"]}}, "push"),
        ({"pull_request": {"branches": ["staging"]}}, "pull_request"),
        ({"pull_request_target": {"branches": ["stag*"]}}, "pull_request_target"),
        ({"pull_request_target": None, "push": {"branches": ["develop"]}}, ""),
        ({"merge_group": {"branches": ["staging"]}}, "merge_group"),
        ({"workflow_run": {"workflows": ["x"], "branches": ["staging"]}}, "workflow_run"),
        ({"schedule": [{"cron": "0 0 * * *"}]}, ""),
        ({"push": None}, ""),
        ({"push": {"branches": ["main", "develop"]}}, ""),
        ({"workflow_dispatch": None, "workflow_call": None}, ""),
    ],
)
def test_the_rule_finds_a_start_for_staging_alone(on: dict[str, Any], events: str) -> None:
    expected = [f"x.yml: starts automatically for staging ({events}) but not for develop"] if events else []
    assert breaches({"x.yml": {True: on}}, (), frozenset()) == expected


def test_a_light_workflow_of_the_gate_counts_for_develop() -> None:
    files = {"light.yml": {True: {"push": {"branches": ["staging"]}, "workflow_dispatch": None}}}
    assert breaches(files, (), frozenset({"light.yml"})) == []
    assert breaches(files, (), frozenset()) != []
