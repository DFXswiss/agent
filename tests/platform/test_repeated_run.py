"""A run repeated on the same commit is not red while it goes (ADR-3794 point 6).

A commit status stays until another one of its context takes its place, and GitHub deletes none. So the red result of
the run before stood on the commit until the repeated run ended, on GitHub's page and for every reader of the hub, since
a failed status decides first. These tests run the first step of the workflow files themselves under bash with a fake
`gh` that keeps the statuses of the commit, and give what then stands there to the readers: Ready's state
(`checks_state`, `red_checks`), the coordinator (`checks_of`) and the hub's stored CI (`rollup`).
"""

from __future__ import annotations

import itertools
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
FIRST += [("platform-pr-check.yml", ds.BEGIN, context) for context in (CHECK, ds.STATIC_CONTEXT)]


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


def test_the_first_job_takes_both_results_off_and_on_develop_the_light_result(tmp_path: Path) -> None:
    dispatched, develop = replacing("platform-pr-check.yml", ds.BEGIN)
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
    # the parts of the light checks hold no token that writes, since they run code of the branch: until the job `check`
    # begins, which every repeat of a failed part runs again, the earlier result stays, a red one of the same run
    for part in ("platform", "web"):
        assert replacing("platform-pr-check.yml", part) == []
    # the job `check`, after a failed part or alone, for example after its last step could not post the result
    dispatched, develop = replacing("platform-pr-check.yml", "check")
    for step, context in ((dispatched, CHECK), (develop, ds.DEVELOP_CONTEXT)):
        assert step["if"].startswith("github.run_attempt > 1 && ")
        after, _calls, _out = run(tmp_path, step, {context: "failure", ds.STATIC_CONTEXT: "success"})
        assert (after[context], after[ds.STATIC_CONTEXT][0]) == (["pending", RUN], "success")
    # the guest tests run by themselves and as a part of the runner suite, whose result they then take off
    (step,) = replacing("platform-guest-linux.yml", "guest-linux")
    after, _calls, _out = run(tmp_path, step, {RUNNER: "failure"})
    assert after[RUNNER][0] == "failure"
    after, _calls, _out = run(tmp_path, step, {RUNNER: "failure"}, suite=RUNNER)
    assert after[RUNNER][0] == "pending"


def holds(condition: str, values: dict[str, Any]) -> bool:
    """What GitHub makes of the condition of a step of an aggregator."""
    return bool(worth(condition, values))


def worth(expression: str, values: dict[str, Any]) -> Any:
    """The value of an expression of a workflow file; a value `values` does not name is empty."""
    text = expression.replace("always()", "True").replace("&&", "and").replace("||", "or")
    text = text.replace("${{", "").replace("}}", "").replace("!cancelled()", "True").replace("cancelled()", "True")
    text = re.sub(r"\b(?:github|inputs|needs|steps)\.[\w.-]+", lambda found: repr(values.get(found[0], "")), text)
    return eval(text.strip(), {"__builtins__": {}})  # a pinned text of this repository's own workflow files


CALLED = "called"
"""The step for the branch in a run `heavy-results.yml` calls: skipped, and the run names its commit."""
CUT = ("", "skipped")
"""The outcomes of the step in a job that ended before it asked: in the setup of its runner, or by a cancel."""


def after_the_first_jobs(name: str, *asked: tuple[str, ...], **values: Any) -> dict[str, Any]:
    """What the later jobs of the suite file `name` read: per first job the outcomes of its step for the branch, in a
    job with a matrix one a shard. GitHub keeps the output of the last shard that says something."""
    found: dict[str, Any] = {"github.event_name": "workflow_dispatch", "github.run_attempt": 1, **values}
    for first, outcomes in zip(ds.BRANCH_JOBS[name], asked, strict=True):
        outputs = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))["jobs"][first]["outputs"]
        for output in outputs.keys() & {"branch", "accepted"}:
            for outcome in outcomes:
                step = {"steps.branch.outcome": outcome}
                if outcome == CALLED:
                    step = {"steps.branch.outcome": "skipped", "inputs.commit": HEAD}
                key = f"needs.{first}.outputs.{output}"
                found[key] = worth(outputs[output], step) or found.get(key, "")
    return found


@pytest.mark.parametrize(("name", "job"), sorted(ds.AGGREGATORS.items()))
def test_a_refused_repeat_leaves_the_earlier_result(name: str, job: str) -> None:
    """The aggregator runs also after its first jobs refused the branch, and then posts no result (ADR-3794 point 9). So
    its first step must not post `pending` either: nothing would ever replace it. Nor does the last job post `error`
    when such a run is cancelled before the aggregator."""
    jobs = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))["jobs"]
    (step,) = replacing(name, job)
    last = jobs[ds.CANCELLED_JOB]["steps"][0]

    def posts(attempt: int, *asked: tuple[str, ...]) -> tuple[bool, bool, bool]:
        values = after_the_first_jobs(name, *asked) | {"github.run_attempt": attempt}
        cut = values | {f"needs.{job}.result": "skipped"}
        return holds(step["if"], values), holds(jobs[job]["steps"][-1]["if"], values), holds(last["if"], cut)

    count = len(ds.BRANCH_JOBS[name])
    assert posts(1, *[("failure",)] * count) == (False, False, False)
    assert posts(2, *[("failure",)] * count) == (False, False, False)
    # a run whose first jobs all ended before they asked was not refused, so it posts its red as well
    for outcome in ("success", CALLED, *CUT):
        assert posts(1, *[(outcome,)] * count) == (False, True, True), outcome
        assert posts(2, *[(outcome,)] * count) == (True, True, True), outcome
        # one first job accepted the branch and ran, so the run has a result; one that never asked is no acceptance
        if count > 1:
            told = (outcome not in CUT,) * 3
            assert posts(2, ("failure",), *[(outcome,)] * (count - 1)) == told, outcome
            assert posts(2, *[(outcome,)] * (count - 1), ("failure",)) == told, outcome
    # one shard ran and took the earlier result off, and a later one was refused: the run posts its result
    if ds.says_accepted(name):
        refused = [("failure",)] * (count - 1)
        assert posts(1, *refused, ("success", "failure")) == (False, True, True)
        assert posts(2, *refused, ("failure", "success", "failure")) == (True, True, True)
        # a shard cut off before it asked ran nothing either, so the refusal of the others stands
        for cut in CUT:
            for others in (refused, [(cut,)] * (count - 1)):
                assert posts(2, *others, (cut, "failure")) == (False, False, False), (cut, others)
                assert posts(2, *others, ("failure", cut)) == (False, False, False), (cut, others)


def test_a_refused_repeat_of_one_shard_alone_ends_red() -> None:
    """The one case ADR-3794 point 9 names in which a refused repeat replaces the earlier result: GitHub keeps the
    output of the first jobs that are not repeated, here `vitest` of the first attempt, so the run counts as accepted.
    It ends red, never green: `merge` asks for the success of every shard."""
    name, job = "platform-web-e2e.yml", "merge"
    jobs = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))["jobs"]
    values = after_the_first_jobs(name, ("success",), ("failure",)) | {"github.run_attempt": 2}
    (step,) = replacing(name, job)
    assert holds(step["if"], values)
    assert holds(jobs[job]["steps"][-1]["if"], values)
    (passed,) = [one for one in jobs[job]["steps"] if one.get("name") == "Every shard and the Vitest coverage passed"]
    assert "always()" in passed["if"]
    for shard, code in (("failure", 1), ("success", 0)):
        script = passed["run"].replace("${{ needs.vitest.result }}", "success")
        script = script.replace("${{ needs.shard.result }}", shard)
        assert "${{" not in script
        assert subprocess.run(["bash", "-e", "-c", script], check=False, timeout=60).returncode == code, shard


def test_nothing_of_a_refused_branch_is_checked_out_or_run() -> None:
    """Red before: `merge` of platform-web-e2e.yml checked the branch out and ran its `npm ci`, and the guest tests of
    platform-runner.yml, which ask again, could take the earlier result off although `combine` posts none."""
    refused = {"needs.plan.outputs.branch": "failure"}
    guests = yaml.safe_load((WORKFLOWS / "platform-runner.yml").read_text(encoding="utf-8"))["jobs"]["guest-linux"]
    assert not holds(guests["if"], refused)
    assert holds(guests["if"], {"needs.plan.outputs.branch": "success"})
    assert not holds(guests["if"], {"needs.plan.outputs.guest_linux": "false"})
    for (name, job), outcome in itertools.product(ds.AGGREGATORS.items(), ("failure", *CUT)):
        steps = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))["jobs"][job]["steps"]
        values = after_the_first_jobs(name, *[(outcome,)] * len(ds.BRANCH_JOBS[name]))
        values |= {f"needs.{first}.result": "failure" for first in ds.BRANCH_JOBS[name]}
        out = next(index for index, step in enumerate(steps) if str(step.get("uses")).startswith("actions/checkout@"))
        stops = [step for step in steps[:out] if step["run"].rstrip().endswith("exit 1") and holds(step["if"], values)]
        assert len(stops) == 1, name
        # every later step waits for the ones before it, or runs nothing of the branch
        own = [step for step in steps[out:] if "always()" in str(step.get("if"))]
        assert all("uses" not in step and "npm" not in step["run"] for step in own), name
    merge = yaml.safe_load((WORKFLOWS / "platform-web-e2e.yml").read_text(encoding="utf-8"))["jobs"]["merge"]["steps"]
    stop = next(step for step in merge if step.get("name") == "A job before this one accepted the branch")
    assert stop["if"] == ds.none_accepted("platform-web-e2e.yml")
    # red before: a job without an output, here one that failed in the setup of its runner, counted as accepted
    silent = ("failure", *CUT)
    for vitest, shard in itertools.product(silent, silent):
        assert holds(stop["if"], after_the_first_jobs("platform-web-e2e.yml", (vitest,), (shard,))), (vitest, shard)
    for yes, no in itertools.product(("success", CALLED), silent):
        for asked in (((yes,), (no,)), ((no,), (yes,)), ((no,), (yes, no)), ((no,), (no, yes))):
            assert not holds(stop["if"], after_the_first_jobs("platform-web-e2e.yml", *asked)), asked


@pytest.mark.parametrize("name", sorted(ds.HEAVY_STEPS))
def test_a_first_job_posts_only_after_it_accepted_the_branch(name: str) -> None:
    """Red before: a job cancelled before it asked posted `error`, also when every job that asked was refused, and no
    later job takes a status back. A suite without an aggregator has the same condition."""
    jobs = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))["jobs"]
    for first in ds.BRANCH_JOBS[name]:
        condition = jobs[first]["steps"][-1]["if"]
        values = {"github.event_name": "workflow_dispatch"}
        assert holds(condition, values | {"steps.branch.outcome": "success"}), first
        assert holds(condition, values | {"steps.branch.outcome": "skipped", "inputs.commit": HEAD}), first
        for outcome in ("failure", "cancelled", *CUT):
            assert not holds(condition, values | {"steps.branch.outcome": outcome}), (first, outcome)


@pytest.mark.parametrize("name", sorted(ds.AGGREGATORS))
def test_a_cancel_before_any_answer_is_left_to_the_last_job(name: str) -> None:
    """One refusal and a cancel before the other jobs asked: nobody posts. No answer at all: the last job alone does."""
    last = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))["jobs"][ds.CANCELLED_JOB]["steps"][0]
    ended = {f"needs.{ds.AGGREGATORS[name]}.result": "skipped"}
    count = len(ds.BRANCH_JOBS[name])
    for cut in ("cancelled", *CUT):
        assert holds(last["if"], after_the_first_jobs(name, *[(cut,)] * count, **ended)), cut
        if not ds.says_accepted(name):
            continue
        shards = [(cut,)] * (count - 1)
        assert not holds(last["if"], after_the_first_jobs(name, *shards, ("failure", cut), **ended)), cut
        assert not holds(last["if"], after_the_first_jobs(name, *shards, (cut, "failure"), **ended)), cut


@pytest.mark.parametrize(("fail", "calls"), [("read", ["read"] * 3), ("post", ["read"] + ["post"] * 3)])
def test_a_status_github_does_not_give_or_take_never_stops_the_run(tmp_path: Path, fail: str, calls: list[str]) -> None:
    step = replacing("test.yml", "shard")[0]
    after, made, out = run(tmp_path, step, {"test (workflow_dispatch)": "failure"}, fail=fail)
    assert after["test (workflow_dispatch)"][0] == "failure"
    assert made == calls
    assert out.count("::warning::") == 1
