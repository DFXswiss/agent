"""The CI start rule (CONTRIBUTING.md "CI start rule", ADR-889) in this repository's GitHub workflows and
`.agent/ci.json`.

A draft without the label `ci` starts no CI job - only the pure control workflows of `CONTROL` (the A38 signal, the
guard, the release steps) run there too, by the owner's exemption, and they build and test nothing; the label `ci` or a
pull request that is not a draft starts only the light checks; leaving draft starts nothing; a heavy suite starts only
by hand (`workflow_dispatch`, or `workflow_call` from a manual run); a newer commit cancels the run of the older one.
The allowlists below are explicit: a new workflow or job has to be named in one of them before it may start on an
automatic trigger, and what a light, control or deploy job may run is pinned (a control workflow's triggers and jobs
exactly, `CONTROL_PINS`).
"""

from __future__ import annotations

import hashlib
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
LIGHT_FILES = frozenset(name for name, _job in LIGHT_JOBS)
CONTROL = frozenset({"a38-guard.yml", "a38-pr-event.yml", "platform-release-source.yml", "auto-release-pr.yaml"})
"""Control workflows (ADR-889, "Control workflows are exempt from rule 1"): no build and no test; they run also on a
draft without `ci`, so their triggers and jobs are pinned exactly (`CONTROL_PINS`)."""
CONTROL_PINS = {
    "a38-guard.yml": "0e70049fd26731c49afb4933be4efad2db2bd80d660cf80ae42912a019f52896",
    "a38-pr-event.yml": "5015cb550abaa4f384179188f17fd26224ce9ad285fb783117e4c4d5a4016413",
    "auto-release-pr.yaml": "13bc03d7de1ec3e827c324588ae5da6dd31eede6a76f787bd19ac3efbb95d72b",
    "platform-release-source.yml": "7d54c94d67f83b0db0dcc455dc34aed395ed471d12366631497a88e8229b9d5e",
}
"""SHA-256 of the triggers and the jobs of each control workflow (`pin`): a new trigger (the guard's included), a new
step, command, action, runner or job fails until the owner's exemption covers it and the pin is updated here."""
CONTROL_SCRIPTS = {
    "scripts/release-ancestry.sh": "fb132af1dc9c9b83ee1089e2b758ff312e95c13421eebf35c1f2b557957041d7",
}
"""SHA-256 of every repository script a control job runs, and of every script such a script names (Review 2 of #895):
the pin of `CONTROL_PINS` covers the workflow file, not the script a control job runs from the pull request's head, so
a heavy command appended to it would pass. A changed or new script fails until the pin is updated here."""
SCRIPT = re.compile(
    r"(?<![\w./-])(?:\./)?((?:scripts|\.github|tools|ci|bin)/[\w./-]+\.(?:sh|bash|py|js|mjs|ts|rb|pl))\b"
)
"""A path of a repository script in a command."""
RUNNERS = frozenset({"ubuntu-latest"})
"""The only runner of an automatically started light or control job: a standard GitHub runner, no larger size."""
CONTROL_USES = {
    "a38-guard.yml": ("DFXswiss/agent/.github/actions/a38-guard@",),
    "auto-release-pr.yaml": ("actions/checkout@",),
    # the release ancestry check reads the history of a release pull request's head (git only, no build or test)
    "platform-release-source.yml": ("actions/checkout@",),
}
"""The only actions a control job may use (pinned per file; any other `uses` fails)."""
DEPLOY = frozenset({"agent-core-dev.yaml", "agent-core-prd.yaml"})
"""Deploy workflows: unchanged, with their own serialization (today: no concurrency group)."""
SERIALIZED_GROUPS: dict[str, str | None] = {
    "a38-guard.yml": (
        "${{ ((github.event_name == 'issue_comment' && github.event.comment.user.type == 'Bot' && "
        "contains(github.event.comment.body, '<!-- PR-GUARD:')) || (github.event_name == 'workflow_run' && "
        "(github.event.workflow_run.conclusion == 'cancelled' || github.event.workflow_run.conclusion == 'skipped' || "
        "(github.event.workflow_run.event == 'push' && github.event.workflow_run.head_branch == "
        "github.event.repository.default_branch && !github.event.workflow_run.pull_requests[0])))) && "
        "format('a38-pr-guard-idle-{0}', github.run_id) || (github.event_name == 'schedule' || "
        "(github.event_name == 'workflow_dispatch' && inputs.all_open)) && format('a38-pr-guard-sweep-{0}', "
        "github.repository) || format('a38-pr-guard-pr-{0}-{1}', github.repository, github.event.issue.number || "
        "github.event.workflow_run.pull_requests[0].number || github.event.inputs.pr || "
        "(github.event.workflow_run.head_repository.full_name && format('{0}:{1}', "
        "github.event.workflow_run.head_repository.full_name, github.event.workflow_run.head_branch)) || "
        "github.run_id) }}"
    ),
    "auto-release-pr.yaml": "auto-release-pr",
    "agent-core-dev.yaml": None,
    "agent-core-prd.yaml": None,
}
"""Workflows serialized on purpose and today's group (None: no concurrency at all): a guard run, a release step and a
deploy must finish, so none of them may get `cancel-in-progress: true` or another group."""
MANUAL = frozenset({"workflow_dispatch", "workflow_call"})
LIGHT_TRIGGERS = frozenset({"pull_request", "push", "workflow_dispatch", "workflow_call"})
BRANCHES = frozenset({"develop", "staging", "main"})
TYPES = ["opened", "synchronize", "reopened", "labeled"]
"""The exact `pull_request` types of every non-control workflow. No `ready_for_review` - the shared CI start rule
(ADR-889): leaving draft starts no CI, the light run of a draft comes from the label `ci`. Where a guard marks Ready
with a GitHub App token, a run started by its Ready would return Triage and fork pull requests to draft without end;
this repository's guard uses `GITHUB_TOKEN`, whose events start no run. The control signal `a38-pr-event.yml` keeps
the type."""
GATE = (
    "github.event_name != 'pull_request' || !github.event.pull_request.draft || "
    "contains(github.event.pull_request.labels.*.name, 'ci')"
)
"""The exact job condition of a light job of a pull-request workflow (whitespace-normalised). It has no clause on the
event's label: every `labeled` event of a non-draft pull request (or of a draft with `ci`) runs the light checks again,
so a skipped run never becomes the newest suite of a mergeable head - GitHub counts only the newest suite of a workflow
for required checks, and a job skipped by `if:` reports success."""
GROUP = "${{ github.workflow }}-${{ github.event.pull_request.number || github.ref }}"
"""The exact concurrency group of every non-serialized workflow with a pull request trigger."""
REF_GROUP = "${{ github.workflow }}-${{ github.ref }}"
"""The exact concurrency group of every non-serialized workflow without one (push-only, or a manual heavy suite)."""
DOCKER = re.compile(r"\bdocker(?:-compose|\s+(?:build|compose|buildx|run))\b")
DOCKER_USES = re.compile(r"^docker(?:/|://)")
"""A Docker action or a container image as a step (`docker/build-push-action`, `docker://postgres:16`)."""
SERVICE = re.compile(r"\bsystemctl\s+start\b|\bservice\s+\S+\s+start\b|\bpg_ctl\b|\binitdb\b")
"""A step that starts a service (the platform tests need PostgreSQL: that is why they are heavy)."""
BROWSER = re.compile(r"playwright\s+install|playwright\s+test|puppeteer|cypress", re.IGNORECASE)
TOOLS = re.compile(r"(?:^|[\s;&|(`])(?:npm|npx|node|pip3?|pytest|make|docker|python3?\s+-m\s+pytest)\b")
"""What a control step may not call: a build, a test or a container."""
STARTS = re.compile(r"gh\s+workflow\s+run|/dispatches\b|gh\s+run\s+rerun|/rerun\b")
"""A step that starts another workflow run."""
HEAVY_COMMAND = re.compile(
    r"\bpytest\b|python3?\s+-m\s+pytest|agent_ci_check\.py\s+(?:platform|legacy|web)\b|test:e2e|playwright\s+test"
    r"|\bmake\b[^\n]*\bplatform-(?:test|ci|e2e|web)\S*"
    r"|\b(?:npm|pnpm|yarn)\s+(?:run\s+)?test\b"
    r"|\bvitest\b"
)
"""The commands of the heavy suites (`make PYTHON=python3 platform-lint platform-types` stays light)."""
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


def _light_trigger_breaches(name: str, on: dict[str, Any]) -> list[str]:
    """D and H: a light workflow has exactly the shared triggers."""
    found = [f"{name}: trigger {event} not allowed in a light workflow" for event in sorted(set(on) - LIGHT_TRIGGERS)]
    if "workflow_dispatch" not in on:
        found.append(f"{name}: light workflow without workflow_dispatch")
    push = on.get("push") if "push" in on else None
    branches = (push or {}).get("branches") if isinstance(push, dict) else None
    if "push" not in on:
        found.append(f"{name}: light workflow without push")
    elif not isinstance(branches, list) or set(branches) != BRANCHES:
        found.append(f"{name}: push of a light workflow must name exactly the branches {sorted(BRANCHES)}")
    return found


def _concurrency_breaches(name: str, data: dict[Any, Any], on: dict[str, Any]) -> list[str]:
    """E and K: the group and the cancel of every workflow."""
    concurrency = data.get("concurrency")
    group = normal(str(concurrency.get("group"))) if isinstance(concurrency, dict) else None
    cancel = concurrency.get("cancel-in-progress") if isinstance(concurrency, dict) else None
    found: list[str] = []
    if name in SERIALIZED_GROUPS:
        pinned = SERIALIZED_GROUPS[name]
        if pinned is None and concurrency is not None:
            found.append(f"{name}: serialized workflow got a concurrency group")
        elif pinned is not None and group != normal(pinned):
            found.append(f"{name}: serialized workflow's group changed")
        elif pinned is not None and cancel is not False:
            found.append(f"{name}: serialized workflow must keep cancel-in-progress: false")
    elif not ("workflow_call" in on and not set(on) - MANUAL):  # only a workflow run by hand or called by one runs
        # in its caller's group; one with an automatic trigger next to `workflow_call` needs its own
        want = GROUP if ("pull_request" in on or "pull_request_target" in on) else REF_GROUP
        if group != want:
            found.append(f"{name}: concurrency group is not {want}")
        elif cancel is not True:
            found.append(f"{name}: concurrency without cancel-in-progress: true")
    return found


def _workflow_file(uses: str) -> str:
    """The file name a `uses` names (`./.github/workflows/x.yml` or `owner/repo/.../x.yml@ref` -> `x.yml`)."""
    return uses.rsplit("/", maxsplit=1)[-1].split("@", maxsplit=1)[0]


def _light_workflow(uses: str) -> bool:
    """A `uses` that names a light workflow of this repository: a local path only - a remote reusable workflow of the
    same file name (`owner/repo/.github/workflows/platform-static.yml@ref`) is another workflow."""
    return uses.startswith("./.github/workflows/") and _workflow_file(uses) in LIGHT_FILES


def pin(data: dict[Any, Any]) -> str:
    """The digest of a workflow's triggers and jobs (`CONTROL_PINS`)."""
    text = json.dumps({"on": triggers(data), "jobs": data.get("jobs")}, sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()


def _workflow_breaches(name: str, data: dict[Any, Any]) -> list[str]:
    """The rules c, D, E, H, K and e on the workflow level."""
    found: list[str] = []
    on = triggers(data)
    # e) schedule, workflow_run and pull_request_target only in control workflows
    for event in ("schedule", "workflow_run", "pull_request_target"):
        if event in on and name not in CONTROL:
            found.append(f"{name}: {event} outside CONTROL")
    # c) the pull_request types: exactly the four of TYPES, in any order, none twice
    types = (on.get("pull_request") or {}).get("types")
    exact = isinstance(types, list) and len(types) == len(TYPES) and set(types) == set(TYPES)
    if "pull_request" in on and name not in CONTROL and not exact:
        found.append(f"{name}: pull_request types {types} are not {TYPES}")
    if name in LIGHT_FILES:
        found += _light_trigger_breaches(name, on)
    # the exemption of the control workflows from rule 1 is closed: their triggers and jobs are pinned exactly
    if name in CONTROL and pin(data) != CONTROL_PINS.get(name):
        found.append(f"{name}: control workflow changed its triggers or jobs (pin {pin(data)})")
    found += _concurrency_breaches(name, data, on)
    return found


def _step_breaches(where: str, step: dict[str, Any], *, kind: str, name: str, automatic: set[str]) -> list[str]:
    """b, G, J and L for one step of an automatically started job of `kind` light, control or deploy."""
    found: list[str] = []
    run, uses = str(step.get("run") or ""), str(step.get("uses") or "")
    manual_only = normal(str(step.get("if") or "")) in (
        "github.event_name == 'workflow_dispatch'",
        "github.event_name != 'push'" if automatic == {"push"} else "-",
    )
    if STARTS.search(run) and not manual_only:
        found.append(f"{where}: a step starts another workflow run")
    if "/.github/workflows/" in uses and not _light_workflow(uses):
        found.append(f"{where}: a step uses the workflow {uses}")
    if HEAVY_COMMAND.search(run):
        found.append(f"{where}: a step runs a heavy suite's command")
    if kind == "deploy":
        return found
    if DOCKER.search(run) or DOCKER_USES.search(uses) or uses.startswith("./.github/actions/docker"):
        found.append(f"{where}: {kind} job with a Docker build or compose step")
    if SERVICE.search(run):
        found.append(f"{where}: {kind} job starts a service")
    if BROWSER.search(run) or BROWSER.search(uses) or uses.startswith("browser-actions/"):
        found.append(f"{where}: {kind} job with a browser")
    if kind == "control":
        if TOOLS.search(run):
            found.append(f"{where}: control job calls a build, test or container tool")
        if uses and not uses.startswith(CONTROL_USES.get(name, ())):
            found.append(f"{where}: control job uses {uses}")
    return found


def _job_breaches(name: str, job_name: str, job: dict[str, Any], on: dict[str, Any]) -> list[str]:
    """The rules a, b, c, e, G, J and L on the job level."""
    found: list[str] = []
    where = f"{name}/{job_name}"
    light = (name, job_name) in LIGHT_JOBS
    automatic = set(on) - MANUAL
    condition = str(job.get("if") or "")
    # a) only allowlisted jobs start on an automatic trigger
    if automatic and not light and name not in CONTROL | DEPLOY:
        found.append(f"{where}: starts on {sorted(automatic)} but is not LIGHT, CONTROL or DEPLOY")
    if automatic:
        # b, J) no service or container in any automatically started job
        if "services" in job or "container" in job:
            found.append(f"{where}: automatic job with services or a container")
        uses = str(job.get("uses") or "")
        if uses and not _light_workflow(uses):
            found.append(f"{where}: an automatic job calls the workflow {uses}")
        kind = "light" if light else "control" if name in CONTROL else "deploy"
        if kind == "deploy" and "pull_request" in on:
            kind = "control"  # a deploy job on a pull request is held to the control rules
        # one standard runner per job: no matrix of parallel runners and no larger runner size
        if kind != "deploy" and "strategy" in job:
            found.append(f"{where}: automatic {kind} job with a strategy (matrix)")
        if kind != "deploy" and not uses and job.get("runs-on") not in RUNNERS:
            found.append(f"{where}: automatic {kind} job runs on {job.get('runs-on')!r}, not {sorted(RUNNERS)}")
        for step in job.get("steps") or []:
            found += _step_breaches(where, step, kind=kind, name=name, automatic=automatic)
    # K) the workflow's group decides what a newer commit cancels: a job's own group would keep the older run
    if "concurrency" in job:
        found.append(f"{where}: job-level concurrency")
    # c) the exact gate on every job of a pull-request workflow outside CONTROL
    if "pull_request" in on and name not in CONTROL and normal(condition) != normal(GATE):
        found.append(f"{where}: lacks the CI start rule gate")
    # e) no label other than `ci` in a job condition
    for match in LABEL_LITERAL.finditer(condition):
        label = match.group(1) if match.group(1) is not None else match.group(2)
        if label != "ci":
            found.append(f"{where}: names the label {label!r}")
    return found


def read_script(path: str) -> bytes:
    return (ROOT / path).read_bytes()


def _script_breaches(name: str, data: dict[Any, Any], read: Any) -> list[str]:
    """The repository scripts a control workflow runs - and the scripts they name, in turn - are pinned exactly
    (`CONTROL_SCRIPTS`)."""
    steps = [step for job in (data.get("jobs") or {}).values() for step in job.get("steps") or []]
    runs = " ".join(str(step.get("run") or "") for step in steps)
    todo, seen = set(SCRIPT.findall(runs)), set()
    found: list[str] = []
    while todo:
        path = min(todo)
        todo.discard(path)
        seen.add(path)
        if path not in CONTROL_SCRIPTS:
            found.append(f"{name}: control job runs the unpinned script {path}")
            continue
        content = read(path)
        if hashlib.sha256(content).hexdigest() != CONTROL_SCRIPTS[path]:
            found.append(f"{name}: control script {path} changed (pin {hashlib.sha256(content).hexdigest()})")
        todo |= set(SCRIPT.findall(content.decode(errors="replace"))) - seen
    return found


def violations(workflows: dict[str, dict[Any, Any]], read: Any = read_script) -> list[str]:
    """Every breach of the rule in `workflows` (file name -> parsed workflow), as `<file>[/<job>]: <rule>`; `read`
    reads a repository script (`CONTROL_SCRIPTS`)."""
    found: list[str] = []
    for name, data in sorted(workflows.items()):
        found += _workflow_breaches(name, data)
        if name in CONTROL:
            found += _script_breaches(name, data, read)
        for job_name, job in (data.get("jobs") or {}).items():
            found += _job_breaches(name, job_name, job, triggers(data))
    return found


def committed() -> dict[str, dict[Any, Any]]:
    return {path.name: load(path) for path in sorted(WORKFLOWS.glob("*.y*ml"))}


def test_the_committed_workflows_keep_the_ci_start_rule() -> None:
    assert violations(committed()) == []


def test_every_allowlisted_workflow_exists() -> None:
    names = set(committed())
    assert LIGHT_FILES | CONTROL | DEPLOY | set(SERIALIZED_GROUPS) <= names


def test_the_heavy_suites_start_only_by_hand() -> None:
    for name in ("test.yml", "platform-runner.yml", "platform-web.yml", "platform-web-e2e.yml"):
        assert set(triggers(load(WORKFLOWS / name))) == {"workflow_dispatch"}, name
    assert set(triggers(load(WORKFLOWS / "platform-guest-linux.yml"))) == MANUAL


# --- each rule fails on a breach (the mutations of the committed workflows) --------------------------------------


def _step(job: dict[str, Any], step: dict[str, Any]) -> None:
    job.setdefault("steps", []).append(step)


def _rename_trigger(data: dict[Any, Any], old: str, new: str) -> None:
    data[True] = {new if key == old else key: value for key, value in data[True].items()}


OLD_LABEL_GROUP = "${{ github.event.action == 'labeled' && format('-label-{0}', github.run_id) || '' }}"
"""The former group of its own for a label event (ADR-863), which let a skipped suite hide a red one."""

BREACHES: list[tuple[str, str, Any, str]] = [
    # a) a heavy job on a pull request or a push
    ("a-heavy-on-pr", "test.yml", lambda d: d.update({True: {"pull_request": {"types": TYPES}}}), "is not LIGHT"),
    ("a-heavy-on-push", "platform-runner.yml", lambda d: d.update({True: {"push": None}}), "is not LIGHT"),
    # b) a service, a Docker build or a browser in a light job
    ("b-service", "platform-static.yml", lambda d: d["jobs"]["static"].update({"services": {"db": {}}}), "services"),
    ("b-docker", "platform-static.yml", lambda d: _step(d["jobs"]["static"], {"run": "docker build ."}), "Docker"),
    (
        "L-playwright",
        "platform-static.yml",
        lambda d: _step(d["jobs"]["static"], {"run": "npx playwright install --with-deps chromium"}),
        "browser",
    ),
    # c) the gate and the exact pull request types
    ("c-gate-removed", "platform-static.yml", lambda d: d["jobs"]["static"].pop("if"), "lacks the CI start rule"),
    (
        "c-old-label-clause",
        "platform-pr-check.yml",
        lambda d: d["jobs"]["check"].update(
            {"if": f"({GATE}) && (github.event.action != 'labeled' || github.event.label.name == 'ci')"}
        ),
        "lacks the CI start rule",
    ),
    (
        "C-drop-labeled",
        "platform-static.yml",
        lambda d: d[True]["pull_request"].update({"types": ["opened", "synchronize", "reopened"]}),
        "types",
    ),
    (
        "C-drop-labeled-pr-check",
        "platform-pr-check.yml",
        lambda d: d[True]["pull_request"].update({"types": ["opened", "synchronize", "reopened"]}),
        "types",
    ),
    # leaving draft must start no light run: the shared CI start rule (ADR-889; with an App-token guard it would loop)
    (
        "C-readd-ready_for_review",
        "platform-pr-check.yml",
        lambda d: d[True]["pull_request"].update({"types": [*TYPES, "ready_for_review"]}),
        "types",
    ),
    (
        "C-readd-ready_for_review-static",
        "platform-static.yml",
        lambda d: d[True]["pull_request"].update({"types": [*TYPES, "ready_for_review"]}),
        "types",
    ),
    (
        "C-ready_for_review-instead-of-labeled",
        "platform-static.yml",
        lambda d: d[True]["pull_request"].update({"types": ["opened", "synchronize", "reopened", "ready_for_review"]}),
        "types",
    ),
    (
        "c-duplicate-type",
        "platform-static.yml",
        lambda d: d[True]["pull_request"].update({"types": [*TYPES, "opened"]}),
        "types",
    ),
    (
        "c-extra-type",
        "platform-pr-check.yml",
        lambda d: d[True]["pull_request"].update({"types": [*TYPES, "edited"]}),
        "types",
    ),
    # D) only the shared triggers in a light workflow
    (
        "D-push-without-branches",
        "platform-static.yml",
        lambda d: d[True].update({"push": None}),
        "must name exactly the branches",
    ),
    (
        "f-push-main-only",
        "platform-static.yml",
        lambda d: d[True].update({"push": {"branches": ["main"]}}),
        "must name exactly the branches",
    ),
    (
        "f-push-develop-only",
        "platform-pr-check.yml",
        lambda d: d[True].update({"push": {"branches": ["develop"]}}),
        "must name exactly the branches",
    ),
    (
        "M2-docker-image-step",
        "platform-static.yml",
        lambda d: _step(d["jobs"]["static"], {"uses": "docker://postgres:16"}),
        "Docker",
    ),
    (
        "M2-systemctl-start",
        "platform-pr-check.yml",
        lambda d: _step(d["jobs"]["check"], {"run": "sudo systemctl start postgresql"}),
        "starts a service",
    ),
    (
        "M2-initdb",
        "platform-static.yml",
        lambda d: _step(d["jobs"]["static"], {"run": "initdb -D /tmp/pg && pg_ctl -D /tmp/pg start"}),
        "starts a service",
    ),
    ("D-issue-comment", "platform-pr-check.yml", lambda d: d[True].update({"issue_comment": None}), "issue_comment"),
    (
        "D-pull-request-target",
        "platform-static.yml",
        lambda d: _rename_trigger(d, "pull_request", "pull_request_target"),
        "pull_request_target outside CONTROL",
    ),
    # H) the shared triggers are required
    ("H-no-dispatch", "platform-static.yml", lambda d: d[True].pop("workflow_dispatch"), "without workflow_dispatch"),
    ("H-no-push", "platform-pr-check.yml", lambda d: d[True].pop("push"), "without push"),
    # E) serialized workflows keep their group and never cancel
    (
        "E-release-cancels",
        "auto-release-pr.yaml",
        lambda d: d["concurrency"].update({"cancel-in-progress": True}),
        "cancel-in-progress: false",
    ),
    (
        "E-guard-cancels",
        "a38-guard.yml",
        lambda d: d["concurrency"].update({"cancel-in-progress": True}),
        "cancel-in-progress: false",
    ),
    (
        "E-deploy-group",
        "agent-core-dev.yaml",
        lambda d: d.update({"concurrency": {"group": REF_GROUP, "cancel-in-progress": True}}),
        "got a concurrency group",
    ),
    # G) control jobs run no build, test or container
    (
        "G-pytest-in-signal",
        "a38-pr-event.yml",
        lambda d: _step(d["jobs"]["event"], {"run": "python -m pytest tests"}),
        "control job calls",
    ),
    (
        "G-docker-in-release-source",
        "platform-release-source.yml",
        lambda d: _step(d["jobs"]["source"], {"run": "docker build ."}),
        "Docker",
    ),
    (
        "G-postgres-in-release-source",
        "platform-release-source.yml",
        lambda d: d["jobs"]["source"].update({"services": {"postgres": {"image": "postgres:16"}}}),
        "services",
    ),
    (
        "G-foreign-action",
        "a38-pr-event.yml",
        lambda d: _step(d["jobs"]["event"], {"uses": "actions/setup-node@v4"}),
        "control job uses",
    ),
    # J) no automatic job starts a workflow or a heavy suite
    (
        "J-guard-dispatches",
        "a38-guard.yml",
        lambda d: _step(d["jobs"]["guard"], {"run": "gh workflow run platform-runner.yml"}),
        "starts another workflow run",
    ),
    (
        "J-signal-dispatches",
        "a38-pr-event.yml",
        lambda d: _step(d["jobs"]["event"], {"run": "gh workflow run platform-runner.yml --ref develop"}),
        "starts another workflow run",
    ),
    (
        "J-rerun",
        "auto-release-pr.yaml",
        lambda d: _step(d["jobs"]["create-release-pr"], {"run": "gh run rerun 1"}),
        "starts another workflow run",
    ),
    (
        "J-full-pytest-in-light",
        "platform-static.yml",
        lambda d: _step(d["jobs"]["static"], {"run": "python3 -m pytest tests/platform"}),
        "heavy suite's command",
    ),
    *[
        (
            f"J-{command.replace(' ', '-')}",
            "platform-static.yml",
            lambda d, command=command: _step(d["jobs"]["static"], {"run": command}),
            "heavy suite's command",
        )
        for command in (
            "make PYTHON=python3 platform-test",
            "make platform-ci",
            "make platform-test-runner",
            "make platform-e2e",
            "npm test",
            "npm run test",
            "npx vitest run",
        )
    ],
    (
        "J-agent-ci-check-platform",
        "platform-pr-check.yml",
        lambda d: _step(d["jobs"]["check"], {"run": "python3 -I scripts/agent_ci_check.py platform"}),
        "heavy suite's command",
    ),
    (
        "J-calls-heavy-workflow",
        "platform-pr-check.yml",
        lambda d: d["jobs"].update({"guest": {"if": GATE, "uses": "./.github/workflows/platform-guest-linux.yml"}}),
        "calls the workflow",
    ),
    # K) exact groups
    (
        "K-signal-group-run-id",
        "a38-pr-event.yml",
        lambda d: d["concurrency"].update({"group": GROUP + "-${{ github.run_id }}"}),
        "concurrency group is not",
    ),
    (
        "K-old-label-group",
        "platform-static.yml",
        lambda d: d["concurrency"].update({"group": GROUP + OLD_LABEL_GROUP}),
        "concurrency group is not",
    ),
    (
        "K-heavy-group",
        "platform-web.yml",
        lambda d: d["concurrency"].update({"group": "platform-web-${{ github.sha }}"}),
        "concurrency group is not",
    ),
    ("K-no-cancel", "platform-static.yml", lambda d: d["concurrency"].update({"cancel-in-progress": False}), "cancel"),
    # Review 2 of #889, finding 2.8: the gaps of these rules
    # - the control exemption is closed: triggers (the guard's too) and jobs are pinned, not checked by a tool list
    (
        "P-guard-new-trigger",
        "a38-guard.yml",
        lambda d: d[True].update({"pull_request": {"types": ["ready_for_review"]}}),
        "control workflow changed",
    ),
    (
        "P-guard-follows-a-light-workflow",
        "a38-guard.yml",
        lambda d: d[True]["workflow_run"].update({"workflows": ["a38 pr event", "platform static"]}),
        "control workflow changed",
    ),
    (
        "P-tool-outside-the-list",
        "a38-pr-event.yml",
        lambda d: _step(d["jobs"]["event"], {"run": "cargo test --workspace"}),
        "control workflow changed",
    ),
    (
        "P-script-in-release-source",
        "platform-release-source.yml",
        lambda d: _step(d["jobs"]["source"], {"run": "bash scripts/ci.sh"}),
        "control workflow changed",
    ),
    # - a light workflow that may also be called keeps the group of rule K
    (
        "K-light-with-workflow-call",
        "platform-static.yml",
        lambda d: (d[True].update({"workflow_call": None}), d["concurrency"].update({"group": "static"})),
        "concurrency group is not",
    ),
    # - no group of a job's own
    (
        "K-job-concurrency",
        "platform-static.yml",
        lambda d: d["jobs"]["static"].update({"concurrency": {"group": "static", "cancel-in-progress": False}}),
        "job-level concurrency",
    ),
    # - a remote reusable workflow is no light workflow, whatever its file name
    (
        "J-remote-reusable-job",
        "platform-pr-check.yml",
        lambda d: d["jobs"].update(
            {"remote": {"if": GATE, "uses": "example-org/other/.github/workflows/platform-static.yml@main"}}
        ),
        "calls the workflow",
    ),
    (
        "J-remote-reusable-step",
        "platform-static.yml",
        lambda d: _step(d["jobs"]["static"], {"uses": "example-org/other/.github/workflows/platform-static.yml@v1"}),
        "a step uses the workflow",
    ),
    # - one standard runner: no matrix, no larger runner
    (
        "M-matrix",
        "platform-static.yml",
        lambda d: d["jobs"]["static"].update({"strategy": {"matrix": {"python": ["3.12", "3.13"]}}}),
        "strategy (matrix)",
    ),
    (
        "M-larger-runner",
        "platform-pr-check.yml",
        lambda d: d["jobs"]["check"].update({"runs-on": "ubuntu-latest-16-cores"}),
        "runs on",
    ),
    (
        "M-larger-runner-control",
        "a38-pr-event.yml",
        lambda d: d["jobs"]["event"].update({"runs-on": "ubuntu-latest-16-cores"}),
        "runs on",
    ),
    # e) schedule outside control; another label in a job condition
    ("e-schedule", "platform-static.yml", lambda d: d[True].update({"schedule": [{"cron": "0 * * * *"}]}), "schedule"),
    (
        "e-other-label",
        "platform-static.yml",
        lambda d: d["jobs"]["static"].update({"if": "github.event.label.name == 'CI-heavy'"}),
        "names the label",
    ),
]


@pytest.mark.parametrize(("case", "name", "change", "expected"), BREACHES, ids=[case for case, *_ in BREACHES])
def test_a_breach_is_found(case: str, name: str, change: Any, expected: str) -> None:
    workflows = committed()
    change(workflows[name])
    found = violations(workflows)
    assert any(expected in line and line.startswith(name) for line in found), (case, found)


def test_a_changed_control_script_is_found() -> None:
    """Review 2 of #895, finding 4: a heavy command appended to the script `platform-release-source.yml` runs from the
    pull request's head fails the rule, so does a script that script names, and a script the pin does not know."""
    workflows = committed()

    def appended(path: str) -> bytes:
        return read_script(path) + (b"\nmake platform-test\n" if path == "scripts/release-ancestry.sh" else b"")

    changed = violations(workflows, appended)
    assert any("control script scripts/release-ancestry.sh changed" in line for line in changed), changed
    assert any(line.startswith("platform-release-source.yml") for line in changed)
    assert any(line.startswith("auto-release-pr.yaml") for line in changed)

    def naming(path: str) -> bytes:
        extra = b"\nbash scripts/other-check.sh\n" if path == "scripts/release-ancestry.sh" else b""
        return read_script(path) + extra

    assert any("unpinned script scripts/other-check.sh" in line for line in violations(committed(), naming))
    workflows = committed()
    _step(workflows["a38-pr-event.yml"]["jobs"]["event"], {"run": "bash ./scripts/heavy.sh"})
    unpinned = "a38-pr-event.yml: control job runs the unpinned script scripts/heavy.sh"
    assert unpinned in violations(workflows)


def test_a_push_only_workflow_takes_the_ref_group() -> None:
    """K for a push-only workflow that is not serialized: exactly `${{ github.workflow }}-${{ github.ref }}`."""
    job = {"if": GATE, "runs-on": "ubuntu-latest", "steps": [{"run": "true"}]}
    base = {True: {"push": {"branches": ["develop"]}}, "jobs": {"build": job}}
    good = {**base, "concurrency": {"group": REF_GROUP, "cancel-in-progress": True}}
    bad = {**base, "concurrency": {"group": REF_GROUP + "-${{ github.sha }}", "cancel-in-progress": True}}
    assert not any("concurrency" in line for line in violations({"push-only.yml": good}))
    assert any("concurrency group is not" in line for line in violations({"push-only.yml": bad}))


def test_an_unknown_workflow_on_a_pull_request_is_a_breach() -> None:
    workflows = committed()
    workflows["new.yml"] = {True: {"pull_request": {"types": TYPES}}, "jobs": {"build": {"if": GATE}}}
    assert any(line.startswith("new.yml/build") and "is not LIGHT" in line for line in violations(workflows))


def test_a_deploy_dispatch_only_on_a_manual_run_is_allowed() -> None:
    """The deploy workflow's notification of another repository runs only on a manual run (`github.event_name !=
    'push'` in a push-and-dispatch workflow); the same step without that condition fails."""
    workflows = committed()
    assert not violations(workflows)
    job = workflows["agent-core-dev.yaml"]["jobs"]["build-and-push"]
    step = next(step for step in job["steps"] if "/dispatches" in str(step.get("run")))
    step.pop("if")
    assert any("starts another workflow run" in line for line in violations(workflows))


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
