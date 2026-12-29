"""A dispatched run shows on the pull request as a commit status (ADR-2111).

GitHub lists no check run of a `workflow_dispatch` run in a pull request's checks section, so the gate
`ci-after-review-1.yml` posts `pending` right before each dispatch, every light job posts `pending` right after its
fail-closed head check and its result last, and every heavy suite posts one status per suite (`platform-web`: one per
job) in its existing jobs; a suite with an aggregator gains the one job `cancelled`, which ends that status after a run
cancelled before the aggregator started (ADR-2111, amendment of 2026-12-23). These tests read the workflow files and
run the status script under bash with a fake `gh`; tests/platform/dispatch_status.py pins every step, and
tests/platform/test_ci_start_rule.py pins the gate's script and lets the light jobs' last step run after a failure only
in exactly its pinned form.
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

from tests.platform import dispatch_status as ds

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
LIGHT_FILES = sorted({name for name, _job in ds.LIGHT_CONTEXTS})
CALLER = "heavy-results.yml"
GATE = "ci-after-review-1.yml"
RELEASE_GATE = "platform-release-gate.yml"
HEAD = "a" * 40
COMMIT = "c" * 40

JOBS = {
    "platform-pr-check.yml": ["platform", "web", "check"],
    "platform-static.yml": ["static"],
    "test.yml": ["shard", "pytest", "cancelled"],
    "platform-runner.yml": ["plan", "runner", "realhub", "guest-linux", "combine", "cancelled"],
    "platform-guest-linux.yml": ["guest-linux", "linux-root"],
    "platform-web.yml": ["web", "vitest", "e2e-static"],
    "platform-web-e2e.yml": ["vitest", "shard", "merge", "cancelled"],
}
"""The jobs of every workflow this change touches: the statuses are steps of the existing jobs, except the job
`cancelled` after the aggregator of a suite (ADR-2111, amendment of 2026-12-23), one short job of a heavy suite, which
only a person starts (CONTRIBUTING.md, "Default CI budget"). platform-pr-check runs its parts on runners of their own
and posts its one status from its first part (`pending`) and its last job `check` (the result) (ADR-1998, amendment on
runners of their own)."""


def load(name: str) -> dict[Any, Any]:
    data: dict[Any, Any] = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    return data


def status_steps(job: dict[str, Any]) -> list[dict[str, Any]]:
    """Every step of a job that posts the status of a run (its script names the statuses endpoint); the step of the two
    lists of the release gate posts verdicts (`LISTS_STEP`, tests/platform/test_list_checks.py), the light result of a
    head of develop has three steps of its own (`DEVELOP_STEPS`), and the release source check shows a replaced head as
    not judged (`RELEASE_SOURCE_OUTDATED_STEP`)."""
    others = {ds.LISTS_STEP, *ds.DEVELOP_STEPS, ds.RELEASE_SOURCE_OUTDATED_STEP}
    return [
        step
        for step in job.get("steps") or []
        if "/statuses/" in str(step.get("run") or "") and step.get("name") not in others
    ]


def test_the_light_result_of_a_head_of_develop_has_exactly_its_three_steps() -> None:
    """ADR-957, addendum: the release automation posts `pending` last, the part `platform` again when a run starts,
    before the checkout, and the job `check` the result, also after a failed or cancelled part; no other step posts the
    context, and it is no check run's name, no required check and no context of a dispatched run, so it never holds a
    merge through a ruleset."""
    found = [
        (path.name, job_name, step["name"])
        for path in sorted(WORKFLOWS.glob("*.y*ml"))
        for job_name, job in (load(path.name).get("jobs") or {}).items()
        for step in job.get("steps") or []
        if (step.get("env") or {}).get("CONTEXT") == ds.DEVELOP_CONTEXT or step.get("name") in ds.DEVELOP_STEPS
    ]
    assert found == [
        (*ds.DEVELOP_OPEN, ds.DEVELOP_OPEN_STEP),
        (*ds.DEVELOP_START, ds.DEVELOP_START_STEP),
        (*ds.DEVELOP_RESULT, ds.DEVELOP_RESULT_STEP),
    ]
    name, job_name = ds.DEVELOP_RESULT
    assert ds.develop_result() in load(name)["jobs"][job_name]["steps"]
    name, job_name = ds.DEVELOP_START
    steps = load(name)["jobs"][job_name]["steps"]
    index = steps.index(ds.develop_start())
    assert index > 0
    assert not any("uses" in step for step in steps[: index + 1])
    assert "uses" in steps[index + 1]
    names = _check_run_names() | _required_contexts() | ds.all_contexts()
    assert ds.DEVELOP_CONTEXT not in names
    assert not any(ds.DEVELOP_CONTEXT.startswith(f"{required} / ") for required in _required_contexts())
    for path in (ROOT / "docs" / "platform" / "runbooks" / "ci-rules").glob("*.json"):
        assert ds.DEVELOP_CONTEXT not in path.read_text(encoding="utf-8"), path.name


def test_only_the_part_platform_has_the_step_of_the_two_lists() -> None:
    found = [
        (path.name, job_name)
        for path in WORKFLOWS.glob("*.y*ml")
        for job_name, job in (load(path.name).get("jobs") or {}).items()
        for step in job.get("steps") or []
        if step.get("name") == ds.LISTS_STEP
    ]
    assert found == [("platform-pr-check.yml", "platform")]
    # neither context is a check run's name, a required check or one of a dispatched run
    names = _check_run_names() | _required_contexts() | ds.all_contexts()
    assert not {*ds.LISTS_CONTEXTS, ds.ROWS_CONTEXT} & names


def test_the_jobs_of_each_workflow_are_exactly_these() -> None:
    for name, jobs in JOBS.items():
        assert list(load(name)["jobs"]) == jobs, name


@pytest.mark.parametrize("name", LIGHT_FILES)
def test_a_light_job_posts_pending_after_its_head_check_and_its_result_last(name: str) -> None:
    """The first job of a light workflow posts `pending` for each of its contexts right after its head check and before
    the checkout, in the order of `LIGHT_CONTEXTS`, and the job of each context posts its result last: in
    platform-pr-check the job `check` the run's, the part `platform` the one of its static checks (ADR-2775). Every
    other job of the workflow, a part of platform-pr-check, starts with the same head check and posts nothing."""
    jobs = load(name)["jobs"]
    first = jobs[ds.LIGHT_START_JOBS[name]]
    owners = [job_name for file, job_name in ds.LIGHT_CONTEXTS if file == name]
    starts = [ds.light_start(name, job_name) for job_name in owners]
    assert first["steps"][1 : 1 + len(starts)] == starts
    finals = [ds.light_final(name, job_name) for job_name in owners]
    assert [jobs[job_name]["steps"][-1] for job_name in owners] == finals
    posted = [step for job in jobs.values() for step in status_steps(job)]
    assert len(posted) == len(starts) + len(finals)
    assert all(step in posted for step in starts + finals)
    # the checkout comes after the pending posts, that of a head of develop included: nothing of the head runs before it
    if (name, ds.LIGHT_START_JOBS[name]) == ds.DEVELOP_START:
        starts.append(ds.develop_start())
        assert first["steps"][len(starts)] == starts[-1]
    assert str(first["steps"][1 + len(starts)].get("uses") or "").startswith("actions/checkout@")
    for job_id, job in jobs.items():
        assert job["steps"][0]["name"] == "The event, branch and head are the ones this job may run for", job_id
        posts = job is first or job_id in owners
        assert job["permissions"] == (ds.LIGHT_PERMISSIONS if posts else ds.PART_PERMISSIONS), job_id
    assert load(name)["permissions"] == {"contents": "read"}


def test_platform_static_posts_no_status_and_the_part_platform_posts_its_context() -> None:
    """ADR-2775: the static checks run in the part `platform` of platform-pr-check, which posts their context
    `pending` before them and their result last. platform-static keeps its triggers and its job `static` for the
    readers of its run, posts no status and names no context, so the gate posts none for it either (its `reports`
    finds no line `CONTEXT: <context>`); its job runs the head check and one shell step and reads nothing of the
    head."""
    name, job_name = ds.QUIET_LIGHT
    data = load(name)
    job = data["jobs"][job_name]
    assert list(data["jobs"]) == [job_name]
    assert status_steps(job) == []
    # the line the gate's `reports` looks for, exactly as it reads it
    line = f"CONTEXT: {ds.STATIC_CONTEXT}"
    quiet = (WORKFLOWS / name).read_text(encoding="utf-8").splitlines()
    posting = (WORKFLOWS / "platform-pr-check.yml").read_text(encoding="utf-8").splitlines()
    assert not any(text.strip() == line for text in quiet)
    assert sum(text.strip() == line for text in posting) == 2
    assert job["permissions"] == ds.PART_PERMISSIONS
    assert job["steps"][0]["name"] == "The event, branch and head are the ones this job may run for"
    assert len(job["steps"]) == 2
    assert "uses" not in job["steps"][1]
    assert job["steps"][1]["run"].startswith("echo ")
    platform = load("platform-pr-check.yml")["jobs"]["platform"]["steps"]
    static = next(index for index, step in enumerate(platform) if step.get("id") == "static")
    assert platform[static]["run"] == (
        "make -j2 --output-sync=target PYTHON=python3 MYPY_WORKERS=2 platform-types platform-lint"
    )
    assert ds.light_final("platform-pr-check.yml", "platform")["env"]["RESULT"] == ds.STATIC_RESULT
    assert ds.GATE_CONTEXTS[name] == ds.STATIC_CONTEXT


HEAVY = [(name, job_name) for name, jobs in sorted(ds.HEAVY_STEPS.items()) for job_name in jobs]


@pytest.mark.parametrize(("name", "job_name"), HEAVY)
def test_a_heavy_job_posts_its_suite_s_status_first_and_last(name: str, job_name: str) -> None:
    job = load(name)["jobs"][job_name]
    _context, kinds = ds.HEAVY_STEPS[name][job_name]
    workdir = ds.needs_workdir(job)
    expected = {kind: ds.heavy_step(name, job_name, kind, workdir=workdir) for kind in kinds}
    steps = job["steps"]
    if "start" in expected:
        assert steps[0] == expected["start"]
    last = [kind for kind in kinds if kind != "start"]
    assert len(last) == 1
    assert steps[-1] == expected[last[0]]
    assert status_steps(job) == [expected[kind] for kind in kinds]
    assert job["permissions"] == ds.PERMISSIONS
    assert load(name)["permissions"] == {"contents": "read"}


@pytest.mark.parametrize("name", sorted(ds.HEAVY_STEPS))
def test_every_job_of_a_heavy_suite_takes_part_and_its_aggregator_decides(name: str) -> None:
    jobs = load(name)["jobs"]
    callers = {job_name for (file, job_name) in ds.CALLERS if file == name}
    assert set(jobs) == set(ds.HEAVY_STEPS[name]) | callers
    finals = [job for job, (_context, kinds) in ds.HEAVY_STEPS[name].items() if "final" in kinds]
    starts = [job for job, (_context, kinds) in ds.HEAVY_STEPS[name].items() if "start" in kinds]
    contexts = {context for context, _kinds in ds.HEAVY_STEPS[name].values()}
    if len(contexts) == 1 and len(jobs) > 1:
        # one context per suite: its aggregator posts the result, needs every other job and runs unless cancelled
        (aggregator,) = finals
        assert aggregator == ds.AGGREGATORS[name]
        assert jobs[aggregator]["if"] == "${{ !cancelled() }}"
        assert set(jobs[aggregator]["needs"]) == set(jobs) - {aggregator, ds.CANCELLED_JOB}
        # a run cancelled before the aggregator started skips it: the job after it posts `error` then (ADR-2111,
        # amendment of 2026-12-23); it runs in every dispatched run, so it never stands skipped next to a passed suite
        assert jobs[ds.CANCELLED_JOB] == ds.cancelled_job(name)
        # every job without `needs` posts pending, so the status shows as soon as the suite starts
        assert {job for job, body in jobs.items() if "needs" not in body} <= set(starts)
        # every other job posts `error` when the run is cancelled, so a cancelled run leaves no pending status where a
        # job ran
        others = set(ds.HEAVY_STEPS[name]) - {aggregator}
        assert all("cancel" in ds.HEAVY_STEPS[name][job][1] for job in others - {ds.CANCELLED_JOB})
        assert ds.HEAVY_STEPS[name][ds.CANCELLED_JOB][1] == ("not_run",)
        # the step reads the aggregator's result: `cancelled()` in a job that starts after the cancel is false
        ended = f"(needs.{aggregator}.result == 'skipped' || needs.{aggregator}.result == 'cancelled')"
        whole = "inputs.storage_comparison == '' && " if name == "platform-runner.yml" else ""
        assert jobs[ds.CANCELLED_JOB]["steps"][0]["if"] == f"{ended} && {whole}{ds.DISPATCH}"
        assert jobs[ds.CANCELLED_JOB]["steps"][0]["env"]["RESULT"] == "cancelled"
    else:
        # one context per job: each posts pending first and its own result last
        assert all(set(kinds) == {"start", "final"} for _context, kinds in ds.HEAVY_STEPS[name].values())
        assert len(contexts) == len(ds.HEAVY_STEPS[name])


def test_a_storage_comparison_posts_no_status_of_the_suite() -> None:
    """It runs a few named files and always ends red: its status would stand on the commit as the suite's result. Every
    status step of the workflow asks for a run without the input, and no other workflow has the input."""
    steps = [step for job in load("platform-runner.yml")["jobs"].values() for step in status_steps(job)]
    assert len(steps) == 6
    for step in steps:
        assert step["if"].endswith("inputs.storage_comparison == '' && github.event_name == 'workflow_dispatch'")
    assert ds.suite_condition("test.yml", ds.DISPATCH) == ds.DISPATCH
    for path in WORKFLOWS.glob("*.y*ml"):
        assert ("storage_comparison" in path.read_text(encoding="utf-8")) is (path.name == "platform-runner.yml")


def test_a_called_suite_gets_the_right_to_post_its_status() -> None:
    """A called workflow gets no more rights than its calling job (GitHub's reusable workflows); without
    `statuses: write` on the caller the run would fail at its start."""
    for (name, job_name), uses in ds.CALLERS.items():
        job = load(name)["jobs"][job_name]
        assert job["uses"] == uses
        assert job["permissions"] == ds.PERMISSIONS
    caller = load(CALLER)
    assert caller["permissions"] == {"contents": "read"}
    posting = {name for name, job in caller["jobs"].items() if Path(str(job.get("uses"))).name in ds.HEAVY_STEPS}
    assert {f"{name}.yml" for name in posting} == ds.HEAVY_STEPS.keys() - {"platform-guest-linux.yml"}
    for job_name in posting:
        assert caller["jobs"][job_name]["permissions"] == ds.PERMISSIONS, job_name


def test_every_status_step_is_one_of_the_pinned_steps_and_posts_only_on_a_dispatch() -> None:
    """A push or merge queue run posts nothing: every status step holds the dispatch condition (in a called run the
    event is the caller's, the dispatch of `heavy-results.yml`). The heavy results check starts by hand alone and posts
    a verdict, not its own result: exactly one step, which tests/platform/test_release_gate.py runs."""
    file, only = ds.RESULTS_CHECK
    check = load(file)
    assert list(check[True] if True in check else check["on"]) == ["workflow_dispatch"]
    assert list(check["jobs"]) == [only]
    assert status_steps(check["jobs"][only]) == [check["jobs"][only]["steps"][-1]]
    found = 0
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        if path.name in (GATE, RELEASE_GATE, file):
            continue
        for job in (load(path.name).get("jobs") or {}).values():
            for step in status_steps(job):
                found += 1
                light = path.name in LIGHT_FILES
                assert step["run"] == (ds.LIGHT_RUN if light else ds.STATUS_RUN), path.name
                conditions = {ds.suite_condition(path.name, condition) for _n, condition, _r in ds.STEPS.values()}
                conditions |= {ds.not_run_condition(name) for name in ds.AGGREGATORS if name == path.name}
                if path.name == ds.RELEASE_SOURCE[0]:
                    conditions = {ds.RELEASE_SOURCE_FINAL}
                assert step["if"] in conditions, path.name
                assert step["if"].endswith(ds.DISPATCH), path.name
    expected = 2 * len(ds.LIGHT_CONTEXTS) + sum(
        len(kinds) for jobs in ds.HEAVY_STEPS.values() for _c, kinds in jobs.values()
    )
    # and the one last step of the release source check
    assert found == expected + 1


def test_the_dispatched_release_source_check_posts_its_result_as_the_required_status() -> None:
    """GitHub does not evaluate the check run of a `workflow_dispatch` run for a required check, so the release source
    check, which the release automation dispatches, posts its result last as the status of the required check itself; a
    `pull_request` run posts nothing for a head it judges and reports through its check run. A run for a replaced head
    posts `pending` in the second step and no result."""
    name, job_name = ds.RELEASE_SOURCE
    data = load(name)
    job = data["jobs"][job_name]
    assert job["name"] == ds.RELEASE_SOURCE_CONTEXT
    assert job["steps"][-1] == ds.release_source_final()
    assert status_steps(job) == [job["steps"][-1]]
    assert job["steps"][-1]["if"] == ds.RELEASE_SOURCE_FINAL
    assert job["steps"][-1]["env"]["RESULT"] == "${{ job.status }}"
    assert [step for step in job["steps"] if step.get("name") == ds.RELEASE_SOURCE_OUTDATED_STEP] == [job["steps"][1]]
    assert job["steps"][1] == ds.release_source_outdated()
    assert job["permissions"] == ds.RELEASE_SOURCE_PERMISSIONS
    assert data["permissions"] == {"contents": "read", "pull-requests": "read"}
    # YAML 1.1 reads the key `on` as True
    on: dict[str, Any] = data[True] if True in data else data["on"]
    assert "workflow_dispatch" in on
    main = json.loads((ROOT / "docs" / "platform" / "runbooks" / "ci-rules" / "main.json").read_text("utf-8"))
    required = main["rules"][0]["parameters"]["required_status_checks"]
    assert {"context": ds.RELEASE_SOURCE_CONTEXT, "integration_id": 15368} in required
    assert ds.RELEASE_SOURCE_CONTEXT not in ds.all_contexts()


def test_the_status_script_takes_every_value_from_env() -> None:
    assert "${{" not in ds.STATUS_RUN
    assert "${{" not in ds.LIGHT_RUN
    for name, _condition, result in ds.STEPS.values():
        assert "${{" not in name
        assert result in ("pending", "cancelled", "${{ job.status }}")


def _gate_contexts() -> dict[str, str]:
    script = load(GATE)["jobs"]["dispatch"]["steps"][0]["run"]
    namespace: dict[str, Any] = {"__name__": "gate"}
    exec(compile(script, GATE, "exec"), namespace)  # the committed gate script of this repository
    assert set(namespace["CONTEXTS"]) == set(namespace["LIGHT"])
    contexts: dict[str, str] = namespace["CONTEXTS"]
    return contexts


def test_the_gate_posts_the_context_of_the_job_it_dispatches() -> None:
    assert _gate_contexts() == ds.GATE_CONTEXTS
    gate = load(GATE)
    assert gate["permissions"]["statuses"] == "write"
    env = gate["jobs"]["dispatch"]["steps"][0]["env"]
    assert env["RUN_URL"] == "${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ github.run_id }}"


def _check_run_names() -> set[str]:
    """Every name a check run of this repository's workflows can carry: each job's ID and name, a called suite's jobs
    as `<caller> / <job>`, and matrix names with their expressions left in."""
    names: set[str] = set()
    workflows = {path.name: load(path.name) for path in WORKFLOWS.glob("*.y*ml")}
    for data in workflows.values():
        for job_name, job in (data.get("jobs") or {}).items():
            own = str(job.get("name") or job_name)
            names |= {job_name, own}
            called = Path(str(job.get("uses") or "")).name
            for inner_name, inner in ((workflows.get(called) or {}).get("jobs") or {}).items():
                names.add(f"{own} / {inner.get('name') or inner_name}")
    return names


def _required_contexts() -> set[str]:
    """The required checks: the light jobs of `.github/pr-guard.json`, the contexts of the rule file of main and
    the release gate's status. Those of develop and staging hold no rule (tests/platform/test_develop_merge_gate.py)."""
    guard = json.loads((ROOT / ".github" / "pr-guard.json").read_text(encoding="utf-8"))
    required = {name for names in guard["lifecycle"]["required_checks"].values() for name in names}
    for path in sorted((ROOT / "docs" / "platform" / "runbooks" / "ci-rules").glob("*.json")):
        for rule in json.loads(path.read_text(encoding="utf-8"))["rules"]:
            for check in (rule.get("parameters") or {}).get("required_status_checks") or []:
                required.add(check["context"])
    return required | {"release gate", "release source branch"}


def test_no_context_is_a_check_run_name_or_a_required_check() -> None:
    """A status of a check run's name would count for that check, and one under a required name or `<required> / ...`
    (the hub's `check_matches`) would count for a required check: no context may be either, and none is a release gate
    context (`release gate` or `release gate / <item>`)."""
    contexts = ds.all_contexts()
    assert len(contexts) == len(set(ds.LIGHT_CONTEXTS.values())) + len(
        {context for jobs in ds.HEAVY_STEPS.values() for context, _kinds in jobs.values()}
    )
    names = _check_run_names()
    required = _required_contexts()
    gate_text = (WORKFLOWS / RELEASE_GATE).read_text(encoding="utf-8")
    assert 'CONTEXT = "release gate"' in gate_text
    for context in contexts:
        assert context.endswith(" (workflow_dispatch)"), context
        assert context not in names, context
        assert not any(context == name or context.startswith(f"{name} / ") for name in required), context
        assert not context.startswith("release gate"), context
        assert len(context) <= 100, context
    # each context belongs to one workflow file
    owners: dict[str, set[str]] = {}
    for (name, _job), context in ds.LIGHT_CONTEXTS.items():
        owners.setdefault(context, set()).add(name)
    for name, jobs in ds.HEAVY_STEPS.items():
        for context, _kinds in jobs.values():
            owners.setdefault(context, set()).add(name)
    assert all(len(files) == 1 for files in owners.values())


# --- the status script under bash with a fake `gh` ------------------------------------------------------------------

FAKE_GH = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_LOG"
if [ -n "$FAKE_FAIL" ]; then exit 1; fi
exit 0
"""


def run_status(tmp_path: Path, env: dict[str, str], *, fail: bool = False) -> tuple[int, list[str], str]:
    """The script as a step runs it (`bash -e`), its `gh` and `sleep` fakes; the exit code, the `gh` calls and the
    output."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(FAKE_GH, encoding="utf-8")
    (bin_dir / "sleep").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    for tool in ("gh", "sleep"):
        (bin_dir / tool).chmod(0o755)
    log = tmp_path / "log"
    full = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
        "FAKE_LOG": str(log),
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_REPOSITORY": "DFXswiss/agent",
        "GITHUB_RUN_ID": "42",
        "CONTEXT": "platform-static / static (workflow_dispatch)",
        "COMMIT": COMMIT,
    } | env
    if fail:
        full["FAKE_FAIL"] = "1"
    done = subprocess.run(["bash", "-e", "-c", ds.STATUS_RUN], env=full, capture_output=True, text=True, check=False)
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return done.returncode, calls, done.stdout + done.stderr


def _call(sha: str, state: str, description: str) -> str:
    return (
        f"api -X POST repos/DFXswiss/agent/statuses/{sha} -f state={state} "
        f"-f context=platform-static / static (workflow_dispatch) -f description={description} "
        "-f target_url=https://github.com/DFXswiss/agent/actions/runs/42"
    )


@pytest.mark.parametrize(
    ("result", "state", "description"),
    [
        ("pending", "pending", "running"),
        ("success", "success", "passed"),
        ("failure", "failure", "failed"),
        ("cancelled", "error", "cancelled"),
        ("skipped", "error", "unknown result"),
        ("", "error", "unknown result"),
    ],
)
def test_the_script_posts_the_state_of_the_result(tmp_path: Path, result: str, state: str, description: str) -> None:
    code, calls, _output = run_status(tmp_path, {"RESULT": result, "HEAD_INPUT": HEAD})
    assert code == 0
    assert calls == [_call(HEAD, state, description)]


@pytest.mark.parametrize(
    ("head_input", "sha"),
    [
        (HEAD, HEAD),
        ("", COMMIT),
        ("A" * 40, COMMIT),
        ("a" * 39, COMMIT),
        ("a" * 41, COMMIT),
        ("a" * 40 + "\n", COMMIT),
        ("$(touch x)", COMMIT),
    ],
    ids=["head", "none", "upper-case", "short", "long", "newline", "shell-text"],
)
def test_the_head_input_counts_only_as_a_full_lower_case_sha(tmp_path: Path, head_input: str, sha: str) -> None:
    code, calls, _output = run_status(tmp_path, {"RESULT": "success", "HEAD_INPUT": head_input})
    assert code == 0
    assert calls == [_call(sha, "success", "passed")]
    assert not (tmp_path / "x").exists()


def test_a_heavy_suite_without_the_head_input_posts_on_its_commit(tmp_path: Path) -> None:
    code, calls, _output = run_status(tmp_path, {"RESULT": "failure"})
    assert code == 0
    assert calls == [_call(COMMIT, "failure", "failed")]


def test_a_pending_that_is_not_posted_only_warns(tmp_path: Path) -> None:
    code, calls, output = run_status(tmp_path, {"RESULT": "pending", "HEAD_INPUT": HEAD}, fail=True)
    assert code == 0
    assert calls == [_call(HEAD, "pending", "running")] * 3
    assert (
        "::warning::the commit status platform-static / static (workflow_dispatch) (pending) was not posted" in output
    )


@pytest.mark.parametrize("result", ["success", "failure", "cancelled"])
def test_a_result_that_is_not_posted_fails_the_step(tmp_path: Path, result: str) -> None:
    code, calls, output = run_status(tmp_path, {"RESULT": result, "HEAD_INPUT": HEAD}, fail=True)
    assert code == 1
    assert len(calls) == 3
    assert "::error::the commit status" in output


# --- the light jobs' script under bash with a fake `gh` that answers each read --------------------------------------

FAKE_LIGHT_GH = """#!/bin/bash
if [ "$2" = -X ]; then
  printf '%s\\n' "$*" >> "$FAKE_LOG"
  if [ -n "$FAKE_FAIL" ]; then exit 1; fi
  exit 0
fi
printf 'read %s\\n' "$2" >> "$FAKE_LOG"
if [ -n "$FAKE_READ_FAIL" ]; then exit 1; fi
case "$2" in
  */jobs)
    case "$4" in
      *started_at*) echo "$FAKE_START ${FAKE_IDS-77}" ;;
      *) if [ "$JOB_ID" = 77 ]; then echo "$FAKE_PART"; fi ;;
    esac ;;
  */check-runs/*/annotations)
    want="repos/DFXswiss/agent/check-runs/${FAKE_LIMIT_JOB:-77}/annotations"
    if [ "$2" = "$want" ]; then echo "$FAKE_LIMIT"; else echo 0; fi
    ;;
  */runs\\?*) echo "$FAKE_USUAL" ;;
  */git/ref/*) echo "$FAKE_TIP" ;;
esac
"""
"""The reads answer with the value the step's `--jq` filter would give: the earliest start of the attempt's jobs
(epoch seconds, or `none`) and the IDs of all its jobs (`FAKE_IDS`), the first failed step of the job whose ID the step
hands over in `JOB_ID` (none for another job; the step takes this job's own ID from `OWN_JOB`, 77 unless a test says
otherwise), the count of a job's time limit annotations
(`FAKE_LIMIT` for the job `FAKE_LIMIT_JOB`, 0 for every other), the usual minutes and the branch's tip; the jq filters
themselves run on GitHub's runner, shown on #2526."""


def run_light(tmp_path: Path, env: dict[str, str]) -> tuple[int, list[str], str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(FAKE_LIGHT_GH, encoding="utf-8")
    (bin_dir / "sleep").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    for tool in ("gh", "sleep"):
        (bin_dir / tool).chmod(0o755)
    log = tmp_path / "log"
    full = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
        "FAKE_LOG": str(log),
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_REPOSITORY": "DFXswiss/agent",
        "GITHUB_RUN_ID": "42",
        "GITHUB_RUN_ATTEMPT": "1",
        "BRANCH": "feature",
        "GITHUB_WORKFLOW": "platform-pr-check",
        "GITHUB_WORKFLOW_REF": "DFXswiss/agent/.github/workflows/platform-pr-check.yml@refs/heads/feature",
        "CONTEXT": "platform-pr-check / check (workflow_dispatch)",
        "COMMIT": COMMIT,
        "HEAD_INPUT": HEAD,
        "FAKE_TIP": HEAD,
        "FAKE_START": _ago(0),
        "OWN_JOB": "77",
    } | env
    if "AGO" in full:
        full["FAKE_START"] = _ago(int(full.pop("AGO")))
    done = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", ds.LIGHT_RUN], env=full, capture_output=True, text=True, check=False
    )
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return done.returncode, calls, done.stdout + done.stderr


def _posted(calls: list[str]) -> list[str]:
    return [call for call in calls if call.startswith("api -X POST")]


def _ago(seconds: int) -> str:
    return str(int(subprocess.run(["date", "-u", "+%s"], capture_output=True, text=True, check=True).stdout) - seconds)


@pytest.mark.parametrize(
    ("env", "state", "description"),
    [
        ({"RESULT": "success", "AGO": "308"}, "success", "passed in 5:0"),
        ({"RESULT": "failure", "FAKE_PART": "Static checks for this branch"}, "failure", "failed: Static checks for"),
        ({"RESULT": "failure", "FAKE_PART": ""}, "failure", "failed"),
        ({"RESULT": "cancelled", "FAKE_TIP": "b" * 40}, "error", "cancelled by a newer commit"),
        ({"RESULT": "cancelled", "FAKE_LIMIT": "1"}, "error", "cancelled by the time limit"),
        ({"RESULT": "cancelled", "FAKE_LIMIT": "0"}, "error", "cancelled"),
        ({"RESULT": "skipped"}, "error", "unknown result"),
    ],
    ids=["passed", "failed-step", "failed", "newer-commit", "time-limit", "cancelled", "unknown"],
)
def test_the_light_script_says_what_happened(tmp_path: Path, env: dict[str, str], state: str, description: str) -> None:
    code, calls, _output = run_light(tmp_path, env)
    assert code == 0
    (post,) = _posted(calls)
    assert post.startswith(f"api -X POST repos/DFXswiss/agent/statuses/{HEAD} -f state={state} ")
    assert f"-f description={description}" in post
    assert post.endswith(" -f target_url=https://github.com/DFXswiss/agent/actions/runs/42")
    if description == "cancelled":
        assert "-f description=cancelled -f target_url" in post


def test_a_running_light_job_says_since_when_and_how_long_it_usually_takes(tmp_path: Path) -> None:
    start = _ago(10)
    clock = subprocess.run(["date", "-u", "-d", f"@{start}", "+%H:%M"], capture_output=True, text=True, check=True)
    code, calls, _output = run_light(tmp_path, {"RESULT": "pending", "FAKE_START": start, "FAKE_USUAL": "5"})
    assert code == 0
    assert f"-f description=running since {clock.stdout.strip()} UTC, usually about 5 min -f" in _posted(calls)[0]
    reads = [call for call in calls if call.startswith("read ")]
    assert reads == [
        "read repos/DFXswiss/agent/actions/runs/42/attempts/1/jobs",
        "read repos/DFXswiss/agent/actions/workflows/platform-pr-check.yml/runs?event=workflow_dispatch&status=success"
        "&per_page=10",
    ]


@pytest.mark.parametrize(
    "context",
    [
        ds.STATIC_CONTEXT,
        # a context of another workflow whose name starts like this one's names no time either
        "platform-pr-check-next / check (workflow_dispatch)",
    ],
)
def test_the_static_context_of_the_part_platform_names_no_usual_time(tmp_path: Path, context: str) -> None:
    """The usual minutes are those of whole runs of platform-pr-check (`GITHUB_WORKFLOW_REF`), not of its static checks:
    the context `platform-static / static (workflow_dispatch)` that its part `platform` posts (ADR-2775) says since when
    it runs and reads no runs of the workflow."""
    start = _ago(10)
    clock = subprocess.run(["date", "-u", "-d", f"@{start}", "+%H:%M"], capture_output=True, text=True, check=True)
    code, calls, _output = run_light(
        tmp_path, {"RESULT": "pending", "FAKE_START": start, "FAKE_USUAL": "5", "CONTEXT": context}
    )
    assert code == 0
    (post,) = _posted(calls)
    assert f"-f description=running since {clock.stdout.strip()} UTC -f target_url=" in post
    assert "usually" not in post
    assert [call for call in calls if call.startswith("read ")] == [
        "read repos/DFXswiss/agent/actions/runs/42/attempts/1/jobs"
    ]


def test_the_usual_time_needs_the_name_of_the_workflow(tmp_path: Path) -> None:
    """Without `GITHUB_WORKFLOW` the context is no context of a known workflow: no usual time, never a wrong one."""
    code, calls, _output = run_light(tmp_path, {"RESULT": "pending", "FAKE_USUAL": "5", "GITHUB_WORKFLOW": ""})
    assert code == 0
    assert "usually" not in _posted(calls)[0]


@pytest.mark.parametrize("result", ["pending", "success", "failure", "cancelled"])
def test_a_failed_read_only_shortens_the_light_text(tmp_path: Path, result: str) -> None:
    code, calls, _output = run_light(tmp_path, {"RESULT": result, "FAKE_READ_FAIL": "1"})
    assert code == 0
    (post,) = _posted(calls)
    # never a time it could not read (#2526, Review 2): no `running since <now>`, no `passed in 0:00`
    short = {"pending": "running", "success": "passed", "failure": "failed", "cancelled": "cancelled"}
    assert f"-f description={short[result]} -f target_url=" in post


def test_a_branch_name_with_an_at_sign_keeps_the_usual_duration(tmp_path: Path) -> None:
    ref = "DFXswiss/agent/.github/workflows/platform-pr-check.yml@refs/heads/fix@2"
    code, calls, _output = run_light(tmp_path, {"RESULT": "pending", "GITHUB_WORKFLOW_REF": ref, "FAKE_USUAL": "4"})
    assert code == 0
    assert ", usually about 4 min -f" in _posted(calls)[0]
    assert "read repos/DFXswiss/agent/actions/workflows/platform-pr-check.yml/runs?" in "\n".join(calls)


@pytest.mark.parametrize("own", ["78", "", "none", "77x", "$(touch y)"])
def test_a_failed_step_is_named_only_from_the_own_job(tmp_path: Path, own: str) -> None:
    """The step hands its own job's ID to the filter; the fake has a failed step only in job 77, and this job is
    another one, or its ID is no number: then no step is named and nothing is run."""
    assert "select((.id | tostring) == $ENV.JOB_ID)" in ds.LIGHT_RUN
    code, calls, _output = run_light(tmp_path, {"RESULT": "failure", "FAKE_PART": "Lint", "OWN_JOB": own})
    assert code == 0
    assert "-f description=failed -f target_url=" in _posted(calls)[0]
    assert not (tmp_path / "y").exists()


def test_the_own_job_is_the_job_context_s_check_run_id_not_a_runner_match() -> None:
    """Review 2 of #2602: a match by `runner_name` named the job by a value two jobs of an attempt could share in
    principle; the job context's `check_run_id` is this job's own ID in the jobs API (ADR-2111, amendment of
    2026-12-24), so the script reads no runner or job name at all."""
    assert ds.light_final("platform-pr-check.yml", "platform")["env"]["OWN_JOB"] == "${{ job.check_run_id }}"
    assert 'job="${OWN_JOB:-}"\n' in ds.LIGHT_RUN
    for word in ("runner_name", "RUNNER_NAME", ".name =="):
        assert word not in ds.LIGHT_RUN, word


def test_the_own_job_names_the_failed_step_of_exactly_that_job(tmp_path: Path) -> None:
    """With `OWN_JOB` 77, the job of the fake that has the failed step, the description names it."""
    code, calls, _output = run_light(tmp_path, {"RESULT": "failure", "FAKE_PART": "Lint"})
    assert code == 0
    assert "-f description=failed: Lint -f target_url=" in _posted(calls)[0]


@pytest.mark.parametrize(("result", "word"), [("pending", "running"), ("success", "passed")])
@pytest.mark.parametrize("start", ["none", "12x", "9999999999"])
def test_a_start_that_was_not_read_gives_no_time(tmp_path: Path, result: str, word: str, start: str) -> None:
    """No job of the attempt has started, the read gave no number or a time after now: the word alone."""
    code, calls, _output = run_light(tmp_path, {"RESULT": result, "FAKE_START": start})
    assert code == 0
    (post,) = _posted(calls)
    assert f"-f description={word} -f target_url" in post


def test_the_failed_part_the_job_check_names_comes_first(tmp_path: Path) -> None:
    """The job `check` of platform-pr-check names the part that failed (`FAILED_PART`, fixed words); the step then
    reads no failed step."""
    env = {
        "RESULT": "failure",
        "FAILED_PART": "web checks and release build",
        "FAKE_PART": "Every part that had to run passed",
    }
    code, calls, _output = run_light(tmp_path, env)
    assert code == 0
    assert "-f description=failed: web checks and release build -f" in _posted(calls)[0]
    assert [call for call in calls if call.startswith("read ")] == [
        "read repos/DFXswiss/agent/actions/runs/42/attempts/1/jobs"
    ]


@pytest.mark.parametrize(
    ("ids", "job", "description"),
    [
        # the time limit of a part, not of the job that posts
        ("77 78 79", "78", "cancelled by the time limit"),
        ("77 78 79", "79", "cancelled by the time limit"),
        ("77 78 79", "80", "cancelled"),
        # no job IDs read, or text that is no ID: no annotation is read for it, and nothing of it runs
        ("", "77", "cancelled"),
        ("$(touch y) 78", "78", "cancelled by the time limit"),
    ],
)
def test_the_time_limit_of_any_job_of_the_attempt_counts(tmp_path: Path, ids: str, job: str, description: str) -> None:
    env = {"RESULT": "cancelled", "FAKE_IDS": ids, "FAKE_LIMIT_JOB": job, "FAKE_LIMIT": "1"}
    code, calls, _output = run_light(tmp_path, env)
    assert code == 0
    assert f"-f description={description} -f target_url" in _posted(calls)[0]
    assert not (tmp_path / "y").exists()
    reads = [call for call in calls if call.startswith("read ") and "/check-runs/" in call]
    assert all(re.fullmatch(r"read repos/DFXswiss/agent/check-runs/\d+/annotations", read) for read in reads)


def test_a_light_text_from_the_reads_is_cut_to_what_github_keeps(tmp_path: Path) -> None:
    code, calls, _output = run_light(tmp_path, {"RESULT": "failure", "FAKE_PART": "x" * 300})
    assert code == 0
    description = _posted(calls)[0].split(" -f description=")[1].split(" -f target_url=")[0]
    assert description == ("failed: " + "x" * 300)[:140]


def test_a_light_result_that_is_not_posted_fails_the_step(tmp_path: Path) -> None:
    code, calls, output = run_light(tmp_path, {"RESULT": "success", "FAKE_FAIL": "1"})
    assert code == 1
    assert len(_posted(calls)) == 3
    assert "::error::the commit status" in output


def test_the_light_head_input_counts_only_as_a_full_lower_case_sha(tmp_path: Path) -> None:
    code, calls, _output = run_light(tmp_path, {"RESULT": "success", "HEAD_INPUT": "$(touch x)"})
    assert code == 0
    assert _posted(calls)[0].startswith(f"api -X POST repos/DFXswiss/agent/statuses/{COMMIT} ")
    assert not (tmp_path / "x").exists()


def test_the_descriptions_are_short_fixed_words() -> None:
    words = re.findall(r"description=(\w+|\"[^\"$]*\")", ds.STATUS_RUN)
    assert words == ["running", "passed", "failed", "cancelled", '"unknown result"']
    gate = load(GATE)["jobs"]["dispatch"]["steps"][0]["run"]
    for text in ("dispatched after Review 1; waiting for the run", "the gate's dispatch failed"):
        assert f'"{text}"' in gate
        assert len(text) <= 140
