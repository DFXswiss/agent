"""The CI start rule (CONTRIBUTING.md "CI start rule", ADR-889) in this repository's GitHub workflows and
`.agent/ci.json`.

A draft without the label `ci` starts no CI job; the label `ci` or a pull request that is not a draft starts only the
light checks; a heavy suite starts only by hand (`workflow_dispatch`, or `workflow_call` from a manual run); a newer
commit cancels the run of the older one. The allowlists below are explicit: a new workflow or job has to be named in
one of them before it may start on an automatic trigger.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from agent_runner.ci.definition import HEAVY, LIGHT, parse

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"

LIGHT_JOBS = frozenset({("platform-static.yml", "static"), ("platform-pr-check.yml", "check")})
"""Light jobs: format, lint, types, build, unit tests without services; under about five minutes on the runner."""
CONTROL = frozenset({"a38-guard.yml", "a38-pr-event.yml", "platform-release-source.yml", "auto-release-pr.yaml"})
"""Control workflows: no build and no test; they may keep their own triggers."""
DEPLOY = frozenset({"agent-core-dev.yaml", "agent-core-prd.yaml"})
"""Deploy workflows: unchanged, with their own serialization."""
SERIALIZED = frozenset({"a38-guard.yml", "auto-release-pr.yaml"})
"""Control workflows serialized on purpose (`cancel-in-progress: false`): a guard run or a release step must finish."""
MANUAL = frozenset({"workflow_dispatch", "workflow_call"})
TYPES = ["opened", "synchronize", "reopened", "ready_for_review", "labeled"]
GATE = (
    "github.event_name != 'pull_request' || !github.event.pull_request.draft || "
    "contains(github.event.pull_request.labels.*.name, 'ci')"
)
"""The exact job condition of a light job of a pull-request workflow (whitespace-normalised). It has no clause on the
event's label: every `labeled` event of a non-draft pull request (or of a draft with `ci`) runs the light checks again,
so a skipped run never becomes the newest suite of a mergeable head - GitHub counts only the newest suite of a workflow
for required checks, and a job skipped by `if:` reports success."""
GROUP = "${{ github.workflow }}-${{ github.event.pull_request.number || github.ref }}"
"""The exact concurrency group of a light pull-request workflow: no group of its own for a label event."""
DOCKER = re.compile(r"\bdocker(?:-compose|\s+(?:build|compose|buildx))\b")
LABEL_LITERAL = re.compile(r"label\.name\s*[!=]=\s*'([^']*)'|labels\.\*\.name\s*,\s*'([^']*)'")


def normal(text: str) -> str:
    return " ".join(text.split())


def load(path: Path) -> dict[Any, Any]:
    data: dict[Any, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data


def triggers(data: dict[Any, Any]) -> dict[str, Any]:
    on = data[True] if True in data else data["on"]  # YAML 1.1 reads the key `on` as True
    if isinstance(on, str):
        return {on: None}
    if isinstance(on, list):
        return dict.fromkeys(on)
    return dict(on)


def _workflow_breaches(name: str, data: dict[Any, Any]) -> list[str]:
    """The rules c), d) and e) on the workflow level."""
    found: list[str] = []
    on = triggers(data)
    pull = "pull_request" in on or "pull_request_target" in on
    # e) schedule and workflow_run only in control workflows
    if {"schedule", "workflow_run"} & set(on) and name not in CONTROL:
        found.append(f"{name}: schedule/workflow_run outside CONTROL")
    # c) the pull_request types
    for event in ("pull_request", "pull_request_target"):
        if event in on and name not in CONTROL and (on[event] or {}).get("types") != TYPES:
            found.append(f"{name}: {event} types {(on[event] or {}).get('types')} are not {TYPES}")
    concurrency = data.get("concurrency")
    concurrency = concurrency if isinstance(concurrency, dict) else {}
    group = concurrency.get("group")
    cancels = concurrency.get("cancel-in-progress") is True
    # d) a newer commit cancels the older run
    if ({"pull_request", "pull_request_target", "push"} & set(on)) and name not in DEPLOY | SERIALIZED:
        if not isinstance(group, str):
            found.append(f"{name}: no concurrency group")
        else:
            if pull and "github.event.pull_request.number" not in group:
                found.append(f"{name}: concurrency group not keyed by the pull request number")
            if "push" in on and "github.ref" not in group:
                found.append(f"{name}: concurrency group not keyed by github.ref")
            if not cancels:
                found.append(f"{name}: concurrency without cancel-in-progress: true")
            if pull and name not in CONTROL and normal(group) != GROUP:
                found.append(f"{name}: concurrency group is not {GROUP}")
    # a heavy (manual) workflow: a newer manual start on the same ref cancels the older one
    if set(on) == {"workflow_dispatch"} and not (isinstance(group, str) and "github.ref" in group and cancels):
        found.append(f"{name}: manual workflow without a cancelling concurrency group keyed by github.ref")
    return found


def _job_breaches(name: str, job_name: str, job: dict[str, Any], on: dict[str, Any]) -> list[str]:
    """The rules a), b), c) and e) on the job level."""
    found: list[str] = []
    where = f"{name}/{job_name}"
    light = (name, job_name) in LIGHT_JOBS
    automatic = set(on) - MANUAL
    condition = str(job.get("if") or "")
    # a) only allowlisted jobs start on an automatic trigger
    if automatic and not light and name not in CONTROL | DEPLOY:
        found.append(f"{where}: starts on {sorted(automatic)} but is not LIGHT, CONTROL or DEPLOY")
    # b) a light job has no service, container or Docker build
    if light and ("services" in job or "container" in job):
        found.append(f"{where}: light job with services or a container")
    for step in job.get("steps") or [] if light else []:
        uses = str(step.get("uses") or "")
        if DOCKER.search(str(step.get("run") or "")) or uses.startswith(("docker/", "./.github/actions/docker")):
            found.append(f"{where}: light job with a Docker build or compose step")
    # c) the exact gate on every job of a pull-request workflow outside CONTROL
    pull = "pull_request" in on or "pull_request_target" in on
    if pull and name not in CONTROL and normal(condition) != normal(GATE):
        found.append(f"{where}: lacks the CI start rule gate")
    # e) no label other than `ci` in a job condition
    for match in LABEL_LITERAL.finditer(condition):
        label = match.group(1) if match.group(1) is not None else match.group(2)
        if label != "ci":
            found.append(f"{where}: names the label {label!r}")
    return found


def violations(workflows: dict[str, dict[Any, Any]]) -> list[str]:
    """Every breach of the rule in `workflows` (file name -> parsed workflow), as `<file>[/<job>]: <rule>`."""
    found: list[str] = []
    for name, data in sorted(workflows.items()):
        found += _workflow_breaches(name, data)
        for job_name, job in (data.get("jobs") or {}).items():
            found += _job_breaches(name, job_name, job, triggers(data))
    return found


def committed() -> dict[str, dict[Any, Any]]:
    return {path.name: load(path) for path in sorted(WORKFLOWS.glob("*.y*ml"))}


def test_the_committed_workflows_keep_the_ci_start_rule() -> None:
    assert violations(committed()) == []


def test_every_allowlisted_workflow_exists() -> None:
    names = set(committed())
    assert {name for name, _job in LIGHT_JOBS} | CONTROL | DEPLOY <= names


def test_the_heavy_suites_start_only_by_hand() -> None:
    for name in ("test.yml", "platform-runner.yml", "platform-web.yml", "platform-web-e2e.yml"):
        assert set(triggers(load(WORKFLOWS / name))) == {"workflow_dispatch"}, name
    assert set(triggers(load(WORKFLOWS / "platform-guest-linux.yml"))) == MANUAL


# --- each rule fails on a breach (the test of the test) ----------------------------------------------------------


def _light() -> dict[Any, Any]:
    return load(WORKFLOWS / "platform-static.yml")


@pytest.mark.parametrize(
    ("name", "change", "expected"),
    [
        # a) a heavy job on a pull request
        ("test.yml", lambda d: d.update({True: {"pull_request": {"types": TYPES}}}), "is not LIGHT"),
        # a) a heavy job on a push
        ("platform-runner.yml", lambda d: d.update({True: {"push": {"branches": ["develop"]}}}), "is not LIGHT"),
        # b) a service in a light job
        ("platform-static.yml", lambda d: d["jobs"]["static"].update({"services": {"db": {}}}), "services"),
        # b) a Docker build in a light job
        (
            "platform-static.yml",
            lambda d: d["jobs"]["static"]["steps"].append({"run": "docker build ."}),
            "Docker build",
        ),
        # c) the gate missing
        ("platform-static.yml", lambda d: d["jobs"]["static"].pop("if"), "lacks the CI start rule gate"),
        # c) the former label clause: a foreign label would skip the job and hide a red run from branch protection
        (
            "platform-pr-check.yml",
            lambda d: d["jobs"]["check"].update(
                {"if": f"({GATE}) && (github.event.action != 'labeled' || github.event.label.name == 'ci')"}
            ),
            "lacks the CI start rule gate",
        ),
        # d) the former group of its own for a label event
        (
            "platform-static.yml",
            lambda d: d["concurrency"].update(
                {
                    "group": GROUP
                    + "${{ github.event.action == 'labeled' && format('-label-{0}', github.run_id) || '' }}"
                }
            ),
            "concurrency group is not",
        ),
        # c) ready_for_review missing
        (
            "platform-pr-check.yml",
            lambda d: d[True]["pull_request"].update({"types": ["opened", "synchronize", "reopened", "labeled"]}),
            "types",
        ),
        # c) an extra type
        (
            "platform-pr-check.yml",
            lambda d: d[True]["pull_request"].update({"types": [*TYPES, "edited"]}),
            "types",
        ),
        # d) no cancel
        ("platform-static.yml", lambda d: d["concurrency"].update({"cancel-in-progress": False}), "cancel"),
        # d) not keyed by the pull request
        ("platform-pr-check.yml", lambda d: d["concurrency"].update({"group": "x-${{ github.ref }}"}), "number"),
        # e) a schedule outside control
        ("platform-static.yml", lambda d: d[True].update({"schedule": [{"cron": "0 * * * *"}]}), "schedule"),
        # e) another label in a job condition
        (
            "platform-static.yml",
            lambda d: d["jobs"]["static"].update({"if": "github.event.label.name == 'CI-heavy'"}),
            "names the label",
        ),
    ],
)
def test_a_breach_is_found(name: str, change: Any, expected: str) -> None:
    workflows = committed()
    change(workflows[name])
    assert any(expected in line and line.startswith(name) for line in violations(workflows)), violations(workflows)


def test_an_unknown_workflow_on_a_pull_request_is_a_breach() -> None:
    workflows = committed()
    workflows["new.yml"] = {True: {"pull_request": {"types": TYPES}}, "jobs": {"build": {"if": GATE}}}
    assert any(line.startswith("new.yml/build") and "is not LIGHT" in line for line in violations(workflows))


# --- .agent/ci.json ------------------------------------------------------------------------------------------------


def test_every_check_of_the_definition_names_its_kind() -> None:
    raw = (ROOT / ".agent" / "ci.json").read_bytes()
    for item in json.loads(raw)["checks"]:
        assert item.get("kind") in (LIGHT, HEAVY), item["name"]
    kinds = {check.name: check.kind for check in parse(raw)}
    assert kinds["platform"] == HEAVY
    assert kinds["legacy"] == HEAVY
    assert kinds["web"] == HEAVY  # 4 to 7 minutes on GitHub's runners: borderline is heavy (ADR-889)
    assert kinds["static"] == LIGHT
