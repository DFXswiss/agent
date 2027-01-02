"""No job of the light checks that runs code of the branch holds a token that writes, and no job with one runs any.

A step cannot protect its token from an earlier step of its job: what that step writes to `GITHUB_ENV` and `GITHUB_PATH`
decides which shell functions and commands the later one has, before its first line runs, and a process it leaves behind
reads the environment of the later one. So the jobs are apart (ADR-2559, amendment of 2026-12-27, point 3): `begin` and
`check` of platform-pr-check post and neither check out nor install, and the parts between them only read.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
LIGHT = ("platform-pr-check.yml", "platform-static.yml")
POSTING = {"platform-pr-check.yml": {"begin", "check"}, "platform-static.yml": set()}
STEP_KEYS = {"name", "id", "if", "env", "run"}
"""The only keys of a step beside a token: no action, shell or working directory."""
JOB_KEYS = {"name", "needs", "if", "runs-on", "permissions", "timeout-minutes", "steps"}
"""The only keys of a job with a token: no container, service, environment, default shell or output."""
COMMAND = re.compile(
    r"(?:^|[;&|(]|\b(?:then|do|else|if|while|!))\s*(?:\w+=\S*\s+)*"
    r"(?:git|npm|npx|node|pip3?|python3?|uv|make|curl|wget|docker|source|eval|exec|sudo|apt(?:-get)?|chmod|bash|sh)(?=\s)"
    r"|(?:^|;|&&|\|\|)\s*\.(?=\s)",
    re.MULTILINE,
)
"""A command that fetches, installs or runs something, where a command may stand. A single dot is one only at the start
of a line or after `;`, `&&` or `||`: elsewhere it is jq's."""
FILES = re.compile(r"\./|\.\./|scripts/|GITHUB_PATH|GITHUB_WORKSPACE|BASH_ENV")
TOKEN = re.compile(r"github\.token|secrets|GH_TOKEN|GITHUB_TOKEN|ACTIONS_RUNTIME_TOKEN")


def load(name: str) -> dict[Any, Any]:
    data: dict[Any, Any] = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    return data


def writes(scope: Any) -> bool:
    """Whether a `permissions` value lets the token write; none at all takes the repository's default."""
    return scope is None or scope == "write-all" or (isinstance(scope, dict) and "write" in scope.values())


def code_of(run: str) -> str:
    """The script without its comments."""
    return "\n".join(line for line in run.splitlines() if not line.lstrip().startswith("#"))


def breaches(name: str, data: dict[Any, Any]) -> list[str]:
    """What breaks the rule in the workflow `name`: a job without a writing token needs no further look but that no step
    is handed one."""
    found = [f"{name}: the workflow's token writes"] if writes(data.get("permissions")) else []
    for job_name, job in data["jobs"].items():
        steps = job["steps"]
        if not writes(job.get("permissions", data.get("permissions"))):
            for step in steps:
                named = step.get("name") or step.get("uses") or step.get("run")
                if TOKEN.search(json.dumps({key: value for key, value in step.items() if key != "run"})):
                    found.append(f"{job_name}: the step {named} is handed a token")
                if (
                    str(step.get("uses")).startswith("actions/checkout@")
                    and (step.get("with") or {}).get("persist-credentials") is not False
                ):
                    found.append(f"{job_name}: the checkout keeps its token")
            continue
        if set(job) - JOB_KEYS:
            found.append(f"{job_name}: posts and has {sorted(set(job) - JOB_KEYS)}")
        for step in steps:
            if set(step) - STEP_KEYS:
                found.append(f"{job_name}: posts and its step {step.get('name')} has {sorted(set(step) - STEP_KEYS)}")
            code = code_of(str(step.get("run")))
            for hit in [*COMMAND.finditer(code), *FILES.finditer(code)]:
                found.append(f"{job_name}: posts and runs {hit[0].strip()}")
    return found


@pytest.mark.parametrize("name", LIGHT)
def test_a_job_that_posts_neither_checks_out_nor_installs_and_the_others_hold_no_token(name: str) -> None:
    """Red before: `platform` and `web` held `statuses: write` and ran the branch's own scripts and packages."""
    data = load(name)
    assert breaches(name, data) == []
    posting = {job_name for job_name, job in data["jobs"].items() if writes(job.get("permissions"))}
    assert posting == POSTING[name]


def test_the_parts_that_run_code_of_the_branch_are_among_the_jobs_without_a_token() -> None:
    """The rule is not empty: every part checks the branch out, installs its package and runs its files."""
    jobs = load("platform-pr-check.yml")["jobs"]
    for part in ("platform", "tests1", "tests2", "web"):
        text = json.dumps(jobs[part]["steps"])
        assert "actions/checkout@" in text
        assert "pip install -q -e" in text
        assert "scripts/" in text
        assert jobs[part]["permissions"] == {"contents": "read"}


CHECKOUT = {"uses": "actions/checkout@v7", "with": {"persist-credentials": False}}


@pytest.mark.parametrize(
    ("job", "edit", "said"),
    [
        ("platform", lambda job: job["permissions"].update({"statuses": "write"}), "platform: posts and runs"),
        ("web", lambda job: job["permissions"].update({"checks": "write"}), "web: posts and runs"),
        ("web", lambda job: job.pop("permissions"), None),
        ("platform", lambda job: job["steps"][-1]["env"].update({"X": "${{ github.token }}"}), "is handed a token"),
        ("platform", lambda job: job["steps"][-1]["env"].update({"X": "${{ secrets.X }}"}), "is handed a token"),
        ("web", lambda job: job["steps"][2].pop("with"), "the checkout keeps its token"),
        ("check", lambda job: job["steps"].insert(1, CHECKOUT), "has ['uses', 'with']"),
        ("begin", lambda job: job["steps"].append({"run": "pip install -q -e ."}), "posts and runs pip"),
        ("check", lambda job: job["steps"].append({"run": "if true; then python3 x.py; fi"}), "posts and runs"),
        ("check", lambda job: job["steps"].append({"run": "bash scripts/x.sh"}), "posts and runs scripts/"),
        ("check", lambda job: job["steps"].append({"run": "true && . x.sh"}), "posts and runs && ."),
        ("begin", lambda job: job.update({"container": "node:22"}), "has ['container']"),
    ],
)
def test_the_rule_catches_each_way_back(job: str, edit: Any, said: str | None) -> None:
    data = copy.deepcopy(load("platform-pr-check.yml"))
    edit(data["jobs"][job])
    found = breaches("platform-pr-check.yml", data)
    if said is None:  # a job without its own rights takes those of the workflow, which only read
        assert found == []
        data["permissions"] = "write-all"
        assert "platform-pr-check.yml: the workflow's token writes" in breaches("platform-pr-check.yml", data)
        return
    assert any(said in line for line in found), found
