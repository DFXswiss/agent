"""No automatic CI on staging that is not automatic on develop (owner rule of 2026-12-21, ADR-1921).

The owner's words: "auf staging darf es keine automatischen ci läufe geben die nicht auch auf develop automatisch sind".
In English: no CI run may start automatically for staging unless it also starts automatically for develop.

The test reads the triggers of every workflow of `.github/workflows` (PyYAML reads the key `on` as `True`) and compares
them trigger by trigger: every automatic event that starts the workflow for the branch `staging` must start it for the
branch `develop` too. A workflow that reaches develop by one event and staging by another (a push to develop and a
pull request into staging) breaks the rule. Per event:

- `push`: the branch filters `branches` / `branches-ignore` (one string or a list, `filter_entries`) with GitHub's
  filter patterns (`pattern`; `!` negation, the last matching pattern decides); no branch filter means every branch,
  a filter of `tags` alone means no branch;
- `pull_request`, `pull_request_target`, `merge_group`: the same filters against the base branch;
- `workflow_run`: its `branches` filter against the branch of the run that triggers it, every branch without one;
- `schedule`, `issue_comment` and every other automatic event without a branch filter: they are not tied to a branch,
  so they count for both (a schedule runs on the default branch, develop);
- `workflow_dispatch` and `workflow_call` are no automatic start (a called workflow runs as part of its caller, whose
  triggers decide).

The gate `ci-after-review-1.yml` dispatches the light workflows of its `LIGHT` table for every pull request into
develop after Review 1: for them that dispatch is the automatic pull-request start for develop, so it counts as
`pull_request` and `pull_request_target` for develop. Job conditions (`if:`) are not read: a trigger that reaches
staging counts even when a job then skips, since the run starts. A release-process workflow that runs no test and
starts for staging alone is allowed by name (`ALLOWED`), and only while it really does.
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
    "platform-release-source.yml": "fails a pull request into staging that the release bot did not open; no test",
}
"""Release-process workflows allowed to start automatically for staging alone, each with its reason.
`auto-release-pr.yaml` and `platform-release-gate.yml` need no entry: every trigger of theirs that reaches staging
reaches develop too."""

MANUAL = frozenset({"workflow_dispatch", "workflow_call"})
BASE_EVENTS = frozenset({"push", "pull_request", "pull_request_target", "merge_group"})
GATE_EVENTS = frozenset({"pull_request", "pull_request_target"})
"""The events the gate's dispatch after Review 1 stands for on develop."""
SPECIAL = frozenset("*?+[]!\\")


def pattern(glob: str) -> re.Pattern[str]:
    """A branch pattern of GitHub's filter syntax: `*` zero or more characters but `/`, `**` zero or more of any
    character, `?` zero or one of the preceding character, `+` one or more of the preceding character, `[...]` one
    character of the class (a range with `-`), and every other character itself. A leading `!` (negation) belongs to
    the filter list, not to the pattern; any other use of `!`, a `\\`, a `?` or `+` with nothing before it, and an
    unclosed `[` raise `ValueError`, so a pattern the test cannot read fails loudly."""
    tokens: list[str] = []
    index = 0
    while index < len(glob):
        char = glob[index]
        if glob.startswith("**", index):
            tokens.append(".*")
            index += 2
        elif char == "*":
            tokens.append("[^/]*")
            index += 1
        elif char in "?+":
            if not tokens or tokens[-1].endswith(("*", "?", "+")):
                raise ValueError(f"{glob!r}: {char!r} with no character before it")
            tokens[-1] = f"(?:{tokens[-1]}){char}"
            index += 1
        elif char == "[":
            end = glob.find("]", index + 1)
            if end <= index + 1:
                raise ValueError(f"{glob!r}: an empty or unclosed character class")
            body = glob[index + 1 : end]
            if any(part in SPECIAL - {"-"} for part in body) or body.startswith("-") or body.endswith("-"):
                raise ValueError(f"{glob!r}: a character class the test does not read")
            tokens.append("[" + "".join("-" if part == "-" else re.escape(part) for part in body) + "]")
            index = end + 1
        elif char in SPECIAL:
            raise ValueError(f"{glob!r}: {char!r} is no pattern character the test reads here")
        else:
            tokens.append(re.escape(char))
            index += 1
    return re.compile("".join(tokens))


def filter_entries(value: Any) -> list[str]:
    """The patterns of a branch filter: GitHub takes one string or a list of strings; anything else raises
    `ValueError`, so a filter the test cannot read fails loudly instead of matching no branch."""
    if isinstance(value, str):
        return [value]
    if value is None:
        return []
    if isinstance(value, list) and all(isinstance(entry, str) for entry in value):
        return value
    raise ValueError(f"{value!r}: a branch filter is one string or a list of strings")


def branch_matches(spec: Any, branch: str, include: str = "branches", exclude: str = "branches-ignore") -> bool:
    """Whether a trigger's branch filters let `branch` start it."""
    spec = spec if isinstance(spec, dict) else {}
    if include in spec:
        matched = False
        for entry in filter_entries(spec[include]):
            negated = entry.startswith("!")
            if pattern(entry.removeprefix("!")).fullmatch(branch):
                matched = not negated
        return matched
    if exclude in spec:
        return not any(pattern(entry).fullmatch(branch) for entry in filter_entries(spec[exclude]))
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


def staging_only(name: str, data: dict[Any, Any], gate_light: frozenset[str]) -> list[str]:
    """The automatic events that start the workflow for staging and not for develop."""
    develop = set(starts_for(data, "develop")) | (GATE_EVENTS if name in gate_light else set())
    return [event for event in starts_for(data, "staging") if event not in develop]


def breaches(files: dict[str, dict[Any, Any]], allowed: Iterable[str], gate_light: frozenset[str]) -> list[str]:
    """Every workflow with an automatic event that starts it for staging and not for develop."""
    found = []
    for name, data in sorted(files.items()):
        events = staging_only(name, data, gate_light)
        if events and name not in allowed:
            found.append(f"{name}: starts automatically for staging ({', '.join(events)}) but not for develop")
    return found


def test_no_workflow_starts_automatically_for_staging_alone() -> None:
    assert breaches(workflows(), ALLOWED, dispatched_after_review_1()) == []


def test_every_allowed_workflow_exists_has_a_reason_and_needs_its_entry() -> None:
    files, gate_light = workflows(), dispatched_after_review_1()
    for name, reason in ALLOWED.items():
        assert name in files, name
        assert reason.strip(), name
        assert staging_only(name, files[name], gate_light), f"{name} starts for staging alone by no event: drop it"


def test_the_light_workflows_run_on_staging_and_on_develop() -> None:
    """The owner-verified state: platform-static and platform-pr-check start for staging and for develop."""
    files = workflows()
    for name in ("platform-static.yml", "platform-pr-check.yml"):
        assert "push" in starts_for(files[name], "staging"), name
        assert "push" in starts_for(files[name], "develop"), name


@pytest.mark.parametrize(
    "name",
    [
        "due-tests.yml",
        "heavy-results.yml",
        "platform-guest-linux.yml",
        "platform-heavy-results-check.yml",
        "platform-hub-volume.yml",
        "platform-runner.yml",
        "platform-web-e2e.yml",
        "platform-web.yml",
        "test.yml",
    ],
)
def test_the_heavy_suites_start_by_hand_only(name: str) -> None:
    """Nor does an event start their common run or the check of their results for staging (ADR-2559)."""
    assert set(triggers(workflows()[name])) <= MANUAL


@pytest.mark.parametrize(
    ("spec", "branch", "starts"),
    [
        (None, "staging", True),
        ({"branches": ["develop"]}, "staging", False),
        ({"branches": ["staging"]}, "staging", True),
        ({"branches": ["stag*"]}, "staging", True),
        ({"branches": ["*"]}, "release/x", False),
        ({"branches": ["release/*"]}, "release/x/y", False),
        ({"branches": ["release/**"]}, "release/x/y", True),
        ({"branches": ["**"]}, "staging", True),
        ({"branches": ["stagi?ng"]}, "staging", True),  # `?`: zero or one `i`
        ({"branches": ["stagi?ng"]}, "stagng", True),
        ({"branches": ["stagi?ng"]}, "stagiing", False),
        ({"branches": ["stag+ing"]}, "stagging", True),  # `+`: one or more `g`
        ({"branches": ["stag+ing"]}, "staing", False),
        ({"branches": ["[s]taging"]}, "staging", True),
        ({"branches": ["[a-r]taging"]}, "staging", False),
        ({"branches": ["[a-z]taging"]}, "staging", True),
        ({"branches": ["[d-e]*"]}, "develop", True),
        ({"branches": ["**", "!staging"]}, "staging", False),
        ({"branches": ["**", "!staging"]}, "develop", True),
        ({"branches": ["!staging", "**"]}, "staging", True),
        ({"branches-ignore": ["staging", "main"]}, "staging", False),
        ({"branches-ignore": ["main"]}, "staging", True),
        ({"branches-ignore": ["stag*"]}, "staging", False),
        ({"tags": ["v*"]}, "staging", False),
        ({"paths": ["src/**"]}, "staging", True),
        ({"branches": "staging"}, "staging", True),  # one string is one pattern, not its characters
        ({"branches": "develop"}, "staging", False),
        ({"branches-ignore": "develop"}, "staging", True),
        ({"branches-ignore": "staging"}, "staging", False),
        ({"branches": None}, "staging", False),
    ],
)
def test_the_branch_filters_are_read_as_github_reads_them(spec: Any, branch: str, starts: bool) -> None:
    assert branch_matches(spec, branch) is starts


@pytest.mark.parametrize("glob", ["?staging", "+x", "*?", "**+", "[staging", "[]x", "[-a]", "a\\b", "st!aging"])
def test_a_pattern_the_test_cannot_read_fails_loudly(glob: str) -> None:
    with pytest.raises(ValueError, match=re.escape(repr(glob))):
        pattern(glob)


@pytest.mark.parametrize("value", [{"a": "b"}, ["staging", 1], 7])
def test_a_branch_filter_of_another_shape_fails_loudly(value: Any) -> None:
    with pytest.raises(ValueError, match="one string or a list of strings"):
        branch_matches({"branches": value}, "staging")
    with pytest.raises(ValueError, match="one string or a list of strings"):
        branch_matches({"branches-ignore": value}, "staging")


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
        ({"push": {"branches": "staging"}}, "push"),
        ({"pull_request": {"branches": "staging"}}, "pull_request"),
        ({"workflow_run": {"workflows": ["x"], "branches": "staging"}}, "workflow_run"),
        ({"push": {"branches-ignore": "develop"}}, "push"),
        # the mixed shape: develop by a push, staging by a pull request - the triggers differ, so it is a breach
        ({"push": {"branches": ["develop"]}, "pull_request": {"branches": ["staging"]}}, "pull_request"),
        ({"push": {"branches": ["develop", "staging"]}, "pull_request": {"branches": ["staging"]}}, "pull_request"),
        ({"push": {"branches": ["develop", "staging"]}, "pull_request": None}, ""),
        ({"schedule": [{"cron": "0 0 * * *"}]}, ""),
        ({"push": None}, ""),
        ({"push": {"branches": ["main", "develop"]}}, ""),
        ({"workflow_dispatch": None, "workflow_call": None}, ""),
    ],
)
def test_the_rule_finds_a_start_for_staging_alone(on: dict[str, Any], events: str) -> None:
    expected = [f"x.yml: starts automatically for staging ({events}) but not for develop"] if events else []
    assert breaches({"x.yml": {True: on}}, (), frozenset()) == expected


def test_the_gate_s_dispatch_is_the_pull_request_start_of_a_light_workflow_for_develop() -> None:
    files = {"light.yml": {True: {"pull_request": {"branches": ["staging"]}, "workflow_dispatch": None}}}
    assert breaches(files, (), frozenset({"light.yml"})) == []
    assert breaches(files, (), frozenset()) != []
    pushed = {"light.yml": {True: {"push": {"branches": ["staging"]}, "workflow_dispatch": None}}}
    assert breaches(pushed, (), frozenset({"light.yml"})) != []  # the dispatch stands for no push to develop


def test_an_allowed_workflow_is_left_out_only_by_name() -> None:
    files = {"x.yml": {True: {"pull_request": {"branches": ["staging"]}}}}
    assert breaches(files, ("x.yml",), frozenset()) == []
    assert breaches(files, ("y.yml",), frozenset()) != []
