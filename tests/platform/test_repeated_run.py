"""A run repeated on the same commit is not red while it goes (ADR-3794 point 6).

A commit status stays until another one of its context takes its place, and GitHub deletes none. So the red result of
the run before stood on the commit until the repeated run ended, on GitHub's page and for every reader of the hub, since
a failed status decides first. These tests run the first step of the workflow files themselves under bash with a fake
`gh` that keeps the statuses of the commit, and give what then stands there to the readers: Ready's state
(`checks_state`, `red_checks`), the coordinator (`checks_of`) and the hub's stored CI (`rollup`).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from agent_hub.automerge.rules.checks import checks_state, red_checks
from agent_hub.coordinator.store import checks_of
from agent_hub.pulls.derive import rollup
from tests.platform import dispatch_status as ds

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
HEAD = "a" * 40
RUN = "https://github.com/DFXswiss/agent/actions/runs/42"
CHECK = "platform-pr-check / check (workflow_dispatch)"
RUNNER = "platform-runner (workflow_dispatch)"
VALUES = {
    "github.token": "invented",
    "github.sha": HEAD,
    "inputs.commit || github.sha": HEAD,
    "inputs.head": HEAD,
    "inputs.suite": "",
}
GH = """#!/usr/bin/env python3
# `gh api` on the combined status of a commit, kept in FAKE_STATE ({context: [state, url]}); FAKE_FAIL fails each call
# of that kind, `read` or `post`.
import json, os, subprocess, sys
from pathlib import Path

args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write("post\\n" if "POST" in args else "read\\n")
path = Path(os.environ["FAKE_STATE"])
standing = json.loads(path.read_text())
if os.environ["FAKE_FAIL"] == ("post" if "POST" in args else "read"):
    sys.exit(1)
target = next(one for one in args if one.startswith("repos/DFXswiss/agent/"))
if "POST" in args:
    assert target == "repos/DFXswiss/agent/statuses/" + "a" * 40
    fields = dict(one.split("=", 1) for one in args if "=" in one)
    assert len(fields["description"]) <= 140
    standing[fields["context"]] = [fields["state"], fields["target_url"]]
    path.write_text(json.dumps(standing))
else:
    assert target == "repos/DFXswiss/agent/commits/" + "a" * 40 + "/status?per_page=100" and "--paginate" in args
    answer = json.dumps({"statuses": [{"context": name, "state": one[0]} for name, one in standing.items()]})
    subprocess.run(["jq", "-r", args[args.index("--jq") + 1]], input=answer, text=True, check=True)
"""


def replacing(name: str, job: str) -> list[dict[str, Any]]:
    """The steps of the job `job` of the workflow file `name` that take an earlier result off."""
    steps = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))["jobs"][job]["steps"]
    return [step for step in steps if step.get("name") in (ds.REPLACE_STEP, ds.DEVELOP_REPLACE_STEP)]


def run(
    tmp: Path, step: dict[str, Any], standing: dict[str, str], *, fail: str = "", suite: str = ""
) -> tuple[dict[str, list[str]], list[str], str]:
    """The step under bash on a commit with the statuses `standing`: what stands after it, the calls and the output. It
    never fails the job."""
    for name, text in (("gh", GH), ("sleep", "#!/bin/sh\nexit 0\n")):
        (tmp / name).write_text(text, encoding="utf-8")
        (tmp / name).chmod(0o755)
    (tmp / "log").write_text("", encoding="utf-8")
    earlier = {
        context: [state, "https://github.com/DFXswiss/agent/actions/runs/41"] for context, state in standing.items()
    }
    (tmp / "state").write_text(json.dumps(earlier), encoding="utf-8")
    values = VALUES | {"inputs.suite": suite}
    env = {
        name: re.sub(r"\$\{\{ (.*?) \}\}", lambda found: values[found[1]], text) for name, text in step["env"].items()
    }
    env |= {
        "PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}",
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_REPOSITORY": "DFXswiss/agent",
        "GITHUB_RUN_ID": "42",
        "FAKE_LOG": str(tmp / "log"),
        "FAKE_STATE": str(tmp / "state"),
        "FAKE_FAIL": fail,
    }
    done = subprocess.run(
        ["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True, check=False, timeout=60
    )
    assert done.returncode == 0, done.stderr
    calls = (tmp / "log").read_text(encoding="utf-8").split()
    return json.loads((tmp / "state").read_text(encoding="utf-8")), calls, done.stdout


def read(standing: dict[str, list[str]]) -> tuple[str, bool, str, str]:
    """What Ready, auto-merge, the coordinator and the hub's stored CI make of the commit."""
    statuses = [{"context": context, "state": state} for context, (state, _url) in standing.items()]
    red = red_checks([], statuses, frozenset())
    facts = {"red_checks": red, "checks": checks_state([], statuses), "light_missing": False}
    results = [None if one["state"] == "pending" else one["state"] for one in statuses]
    return checks_state([], statuses), red, checks_of(facts), rollup(results)[0]


FIRST = [
    (name, job, context)
    for name, jobs in sorted(ds.HEAVY_STEPS.items())
    for job, (context, _kinds) in jobs.items()
    if job in ds.BRANCH_JOBS[name]
]
FIRST += [("platform-pr-check.yml", "platform", context) for context in ds.LIGHT_CONTEXTS.values()]


@pytest.mark.parametrize("earlier", ["failure", "error"])
@pytest.mark.parametrize(("name", "job", "context"), FIRST)
def test_a_repeated_run_is_not_red_while_it_goes(
    tmp_path: Path, name: str, job: str, context: str, earlier: str
) -> None:
    """Red before: every reader said `failure` until the run ended."""
    others = {"platform-web / other (workflow_dispatch)": "success", "agent/approval": "success"}
    assert read({name: [state, ""] for name, state in ({context: earlier} | others).items()}) == (
        *("failure", True, "failure", "failure"),
    )
    step, *_develop = replacing(name, job)
    after, _calls, out = run(tmp_path, step, {context: earlier} | others)
    assert after[context] == ["pending", RUN], out
    assert {name: after[name][0] for name in others} == others
    assert read(after) == ("pending", False, "pending", "pending")


@pytest.mark.parametrize(("name", "job", "context"), FIRST)
def test_a_first_run_posts_nothing(tmp_path: Path, name: str, job: str, context: str) -> None:
    """GitHub draws every `pending` as waiting, and the run shows as running by its check run."""
    step, *_develop = replacing(name, job)
    for standing in ({}, {context: "pending"}, {f"{context} of another": "failure", "test": "failure"}):
        after, calls, out = run(tmp_path, step, standing)
        assert ({name: one[0] for name, one in after.items()}, calls) == (standing, ["read"]), out


def test_a_green_result_does_not_stand_for_the_repeated_run_either(tmp_path: Path) -> None:
    after, _calls, _out = run(tmp_path, replacing("test.yml", "shard")[0], {"test (workflow_dispatch)": "success"})
    assert read(after) == ("pending", False, "pending", "pending")


def test_the_part_platform_takes_both_results_off_and_on_develop_the_light_result(tmp_path: Path) -> None:
    dispatched, develop = replacing("platform-pr-check.yml", "platform")
    after, _calls, _out = run(tmp_path, dispatched, {CHECK: "failure", ds.STATIC_CONTEXT: "failure"})
    assert {state for state, _url in after.values()} == {"pending"}
    after, _calls, _out = run(tmp_path, develop, {ds.DEVELOP_CONTEXT: "failure", CHECK: "failure"})
    assert {name: state for name, (state, _url) in after.items()} == {ds.DEVELOP_CONTEXT: "pending", CHECK: "failure"}


def test_a_repeat_of_the_failed_jobs_alone_takes_the_result_off(tmp_path: Path) -> None:
    """It starts in a job that waits for others, which are not repeated: there the step asks for a second attempt."""
    for name, jobs in ds.HEAVY_STEPS.items():
        for job in jobs.keys() - {ds.CANCELLED_JOB, *ds.BRANCH_JOBS[name]}:
            (step,) = replacing(name, job)
            assert step["if"].startswith("github.run_attempt > 1 && "), (name, job)
            after, _calls, _out = run(tmp_path, step, {jobs[job][0]: "failure"})
            assert after[jobs[job][0]] == ["pending", RUN], (name, job)
    for step in replacing("platform-pr-check.yml", "web"):
        assert step["if"].startswith("steps.need.outputs.needed == 'yes' && github.run_attempt > 1 && ")
    # the guest tests run by themselves and as a part of the runner suite, whose result they then take off
    (step,) = replacing("platform-guest-linux.yml", "guest-linux")
    after, _calls, _out = run(tmp_path, step, {RUNNER: "failure"})
    assert after[RUNNER][0] == "failure"
    after, _calls, _out = run(tmp_path, step, {RUNNER: "failure"}, suite=RUNNER)
    assert after[RUNNER][0] == "pending"


def holds(condition: str, values: dict[str, Any]) -> bool:
    """What GitHub makes of the condition of a step of an aggregator; a value `values` does not name is empty."""
    text = condition.replace("always()", "True").replace("&&", "and").replace("||", "or")
    text = re.sub(r"\b(?:github|inputs|needs)\.[\w.-]+", lambda found: repr(values.get(found[0], "")), text)
    return bool(eval(text, {"__builtins__": {}}))  # a pinned condition of this repository's own workflow files


@pytest.mark.parametrize(("name", "job"), sorted(ds.AGGREGATORS.items()))
def test_a_refused_repeat_leaves_the_earlier_result(name: str, job: str) -> None:
    """The aggregator runs also after its first jobs refused the branch, and then posts no result (ADR-3794 point 9). So
    its first step must not post `pending` either: nothing would ever replace it."""
    (step,) = replacing(name, job)
    final = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))["jobs"][job]["steps"][-1]

    def posts(attempt: int, *outcomes: str) -> tuple[bool, bool]:
        values = {"github.event_name": "workflow_dispatch", "github.run_attempt": attempt}
        asked = {
            f"needs.{first}.outputs.branch": outcome
            for first, outcome in zip(ds.BRANCH_JOBS[name], outcomes, strict=True)
        }
        return holds(step["if"], values | asked), holds(final["if"], values | asked)

    count = len(ds.BRANCH_JOBS[name])
    assert posts(1, *["failure"] * count) == (False, False)
    assert posts(2, *["failure"] * count) == (False, False)
    # `skipped`: a run heavy-results.yml calls; empty: a first job cut off before it asked
    for outcome in ("success", "skipped", ""):
        assert posts(1, *[outcome] * count) == (False, True), outcome
        assert posts(2, *[outcome] * count) == (True, True), outcome
        # one first job that was not refused ran, so the run has a result
        if count > 1:
            assert posts(2, "failure", *[outcome] * (count - 1)) == (True, True), outcome


@pytest.mark.parametrize(("fail", "calls"), [("read", ["read"] * 3), ("post", ["read"] + ["post"] * 3)])
def test_a_status_github_does_not_give_or_take_never_stops_the_run(tmp_path: Path, fail: str, calls: list[str]) -> None:
    step = replacing("test.yml", "shard")[0]
    after, made, out = run(tmp_path, step, {"test (workflow_dispatch)": "failure"}, fail=fail)
    assert after["test (workflow_dispatch)"][0] == "failure"
    assert made == calls
    assert out.count("::warning::") == 1
