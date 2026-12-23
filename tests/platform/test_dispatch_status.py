"""A dispatched run shows on the pull request as a commit status (ADR-2111).

GitHub lists no check run of a `workflow_dispatch` run in a pull request's checks section, so the gate
`ci-after-review-1.yml` posts `pending` right before each dispatch, every light job posts `pending` right after its
fail-closed head check and its result last, and every heavy suite posts one status per suite (`platform-web`: one per
job) without a new job. These tests read the workflow files and run the status script under bash with a fake `gh`;
tests/platform/dispatch_status.py pins every step, and tests/platform/test_ci_start_rule.py pins the gate's script and
lets the light jobs' last step run after a failure only in exactly its pinned form.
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
SUITES = "platform-release-suites.yml"
GATE = "ci-after-review-1.yml"
RELEASE_GATE = "platform-release-gate.yml"
HEAD = "a" * 40
COMMIT = "c" * 40

JOBS = {
    "platform-pr-check.yml": ["check"],
    "platform-static.yml": ["static"],
    "test.yml": ["shard", "timing", "pytest"],
    "platform-runner.yml": ["plan", "runner", "realhub", "timing", "guest-linux", "combine"],
    "platform-guest-linux.yml": ["guest-linux"],
    "platform-web.yml": ["web", "vitest", "e2e-static"],
    "platform-web-e2e.yml": ["vitest", "shard", "merge"],
    SUITES: [
        "test",
        "platform-runner",
        "platform-web",
        "platform-web-e2e",
        "report-test",
        "report-platform-runner",
        "report-platform-web",
        "report-platform-web-e2e",
    ],
}
"""The jobs of every workflow this change touches, unchanged: the statuses are steps of the existing jobs, so no job and
no runner minute is added (CONTRIBUTING.md, "Default CI budget")."""


def load(name: str) -> dict[Any, Any]:
    data: dict[Any, Any] = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    return data


def status_steps(job: dict[str, Any]) -> list[dict[str, Any]]:
    """Every step of a job that posts a commit status (its script names the statuses endpoint)."""
    return [step for step in job.get("steps") or [] if "/statuses/" in str(step.get("run") or "")]


def test_no_job_is_added() -> None:
    for name, jobs in JOBS.items():
        assert list(load(name)["jobs"]) == jobs, name


@pytest.mark.parametrize(("name", "job_name"), sorted(ds.LIGHT_CONTEXTS))
def test_a_light_job_posts_pending_after_its_head_check_and_its_result_last(name: str, job_name: str) -> None:
    job = load(name)["jobs"][job_name]
    steps = job["steps"]
    assert steps[0]["name"] == "The event, branch and head are the ones this job may run for"
    assert steps[1] == ds.light_start(name, job_name)
    assert steps[-1] == ds.light_final(name, job_name)
    assert status_steps(job) == [steps[1], steps[-1]]
    # the checkout comes after the pending post: nothing of the head runs before it
    assert str(steps[2].get("uses") or "").startswith("actions/checkout@")
    assert job["permissions"] == ds.PERMISSIONS
    assert load(name)["permissions"] == {"contents": "read"}


HEAVY = [(name, job_name) for name, jobs in sorted(ds.HEAVY_STEPS.items()) for job_name in jobs]


@pytest.mark.parametrize(("name", "job_name"), HEAVY)
def test_a_heavy_job_posts_its_suite_s_status_first_and_last(name: str, job_name: str) -> None:
    job = load(name)["jobs"][job_name]
    context, kinds = ds.HEAVY_STEPS[name][job_name]
    workdir = ds.needs_workdir(job)
    expected = {kind: ds.status_step(kind, context, workdir=workdir) for kind in kinds}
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
        assert jobs[aggregator]["if"] == "${{ !cancelled() }}"
        assert set(jobs[aggregator]["needs"]) == set(jobs) - {aggregator}
        # every job without `needs` posts pending, so the status shows as soon as the suite starts
        assert {job for job, body in jobs.items() if "needs" not in body} <= set(starts)
        # every other job posts `error` when the run is cancelled, so a cancelled run leaves no pending status where a
        # job ran
        others = set(ds.HEAVY_STEPS[name]) - {aggregator}
        assert all("cancel" in ds.HEAVY_STEPS[name][job][1] for job in others)
    else:
        # one context per job: each posts pending first and its own result last
        assert all(set(kinds) == {"start", "final"} for _context, kinds in ds.HEAVY_STEPS[name].values())
        assert len(contexts) == len(ds.HEAVY_STEPS[name])


def test_a_called_suite_gets_the_right_to_post_its_status() -> None:
    """A called workflow gets no more rights than its calling job (GitHub's reusable workflows); without
    `statuses: write` on the caller the run would fail at its start."""
    for (name, job_name), uses in ds.CALLERS.items():
        job = load(name)["jobs"][job_name]
        assert job["uses"] == uses
        assert job["permissions"] == ds.PERMISSIONS
    suites = load(SUITES)
    assert suites["permissions"] == {"contents": "read"}
    for job_name, job in suites["jobs"].items():
        if "uses" in job:
            assert job["permissions"] == ds.PERMISSIONS, job_name
            assert Path(job["uses"]).name in ds.HEAVY_STEPS, job_name
        else:
            assert job["permissions"] == ds.REPORT_PERMISSIONS, job_name


def test_every_status_step_is_one_of_the_pinned_steps_and_posts_only_on_a_dispatch() -> None:
    """A push or merge queue run posts nothing: every status step holds the dispatch condition (in a called run the
    event is the caller's, the release suites' dispatch)."""
    found = 0
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        if path.name in (GATE, RELEASE_GATE):
            continue
        for job in (load(path.name).get("jobs") or {}).values():
            for step in status_steps(job):
                if step["run"] == ds.CLEANUP_RUN:
                    # the cleanup of a report job of the release suites, pinned by
                    # test_each_report_job_turns_its_suite_s_pending_status_final
                    assert path.name == SUITES
                    continue
                found += 1
                assert step["run"] == ds.STATUS_RUN, path.name
                assert step["if"] in {condition for _name, condition, _result in ds.STEPS.values()}, path.name
                assert step["if"].endswith(ds.DISPATCH), path.name
    expected = 2 * len(ds.LIGHT_CONTEXTS) + sum(
        len(kinds) for jobs in ds.HEAVY_STEPS.values() for _c, kinds in jobs.values()
    )
    assert found == expected


def test_the_status_script_takes_every_value_from_env() -> None:
    assert "${{" not in ds.STATUS_RUN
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
    """The required checks: the light jobs of `.github/pr-guard.json`, the contexts of the rulesets of staging and main
    and the release gate's status."""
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


def test_the_descriptions_are_short_fixed_words() -> None:
    words = re.findall(r"description=(\w+|\"[^\"$]*\")", ds.STATUS_RUN)
    assert words == ["running", "passed", "failed", "cancelled", '"unknown result"']
    gate = load(GATE)["jobs"]["dispatch"]["steps"][0]["run"]
    for text in ("dispatched after Review 1; waiting for the run", "the gate's dispatch failed"):
        assert f'"{text}"' in gate
        assert len(text) <= 140


# --- a cancelled release suites run leaves no pending status (ADR-2111, amendment of 2026-12-23) ----------------------

RUN_URL = "https://github.com/DFXswiss/agent/actions/runs/42"
OTHER_URL = "https://github.com/DFXswiss/agent/actions/runs/41"
CALLED = {Path(target).name for target in ds.CALLERS.values()}
REPORTED = {f"report-{name.removesuffix('.yml')}": name for name in sorted(ds.HEAVY_STEPS) if name not in CALLED}
"""The report job of each heavy suite the release suites call (a suite a suite calls has none of its own)."""


@pytest.mark.parametrize(("job_name", "name"), sorted(REPORTED.items()))
def test_each_report_job_turns_its_suite_s_pending_status_final(job_name: str, name: str) -> None:
    """The moment of the defect: every job before the aggregator ended, then the run was cancelled; the aggregator is
    skipped (`!cancelled()`) and no job of the suite is left to post. The report job runs after the suite also in a
    cancelled run (`always()`), so its second step, after the gate's dispatch, turns the suite's pending statuses of
    this run final; it holds every context the suite posts, a called suite's included."""
    job = load(SUITES)["jobs"][job_name]
    suite = name.removesuffix(".yml")
    assert job["needs"] == [suite]
    assert job["if"].startswith("${{ always() && ")
    assert len(job["steps"]) == 2
    assert job["steps"][1] == ds.cleanup_step(name)
    assert job["permissions"] == ds.REPORT_PERMISSIONS
    contexts = ds.suite_contexts(name)
    assert set(contexts) == {
        context
        for file in (name, *[Path(t).name for (caller, _j), t in ds.CALLERS.items() if caller == name])
        for context, _kinds in ds.HEAVY_STEPS[file].values()
    }
    assert job["steps"][1]["env"]["CONTEXTS"].splitlines() == contexts
    # every aggregator still skips a cancelled run: the report job is what ends its pending status
    jobs = load(name)["jobs"]
    for job_id, (_context, kinds) in ds.HEAVY_STEPS[name].items():
        if "final" in kinds and len(jobs) > 1 and len({c for c, _k in ds.HEAVY_STEPS[name].values()}) == 1:
            assert jobs[job_id]["if"] == "${{ !cancelled() }}"


def test_the_platform_runner_report_ends_the_guest_tests_status_as_well() -> None:
    assert ds.suite_contexts("platform-runner.yml") == [
        "platform-runner (workflow_dispatch)",
        "platform-guest-linux / guest-linux (workflow_dispatch)",
    ]
    assert len(ds.suite_contexts("platform-web.yml")) == 3


CLEANUP_GH = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_LOG"
case "$*" in
  *"-X POST"*) if [ -n "$FAKE_POST_FAIL" ]; then exit 1; fi; exit 0 ;;
esac
if [ -n "$FAKE_READ_FAIL" ]; then exit 1; fi
printf '%s' "$FAKE_STATUSES"
"""


def run_cleanup(
    tmp_path: Path,
    statuses: list[tuple[str, str, str]],
    *,
    contexts: list[str],
    result: str = "cancelled",
    read_fail: bool = False,
    post_fail: bool = False,
) -> tuple[int, list[str], str]:
    """The cleanup script as a step runs it (`bash -eo pipefail`), with a fake `gh` whose read answers `statuses` as
    the step's `--jq` would print them (context, state, link per line, tab-separated)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(CLEANUP_GH, encoding="utf-8")
    (bin_dir / "sleep").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    for tool in ("gh", "sleep"):
        (bin_dir / tool).chmod(0o755)
    log = tmp_path / "log"
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
        "FAKE_LOG": str(log),
        "FAKE_STATUSES": "".join(f"{c}\t{s}\t{u}\n" for c, s, u in statuses),
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_REPOSITORY": "DFXswiss/agent",
        "GITHUB_RUN_ID": "42",
        "CONTEXTS": "".join(f"{context}\n" for context in contexts),
        "RESULT": result,
        "COMMIT": COMMIT,
    }
    if read_fail:
        env["FAKE_READ_FAIL"] = "1"
    if post_fail:
        env["FAKE_POST_FAIL"] = "1"
    done = subprocess.run(
        ["bash", "-eo", "pipefail", "-c", ds.CLEANUP_RUN], env=env, capture_output=True, text=True, check=False
    )
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return done.returncode, calls, done.stdout + done.stderr


READ = (
    f"api repos/DFXswiss/agent/commits/{COMMIT}/status?per_page=100 "
    "--jq .statuses[] | [.context, .state, .target_url] | @tsv"
)


def _error(context: str, description: str = "cancelled") -> str:
    return (
        f"api -X POST repos/DFXswiss/agent/statuses/{COMMIT} -f state=error -f context={context} "
        f"-f description={description} -f target_url={RUN_URL}"
    )


def test_a_pending_status_of_this_run_becomes_error_cancelled(tmp_path: Path) -> None:
    """The case of the defect: `test (workflow_dispatch)` still `pending` with this run's link after the cancel."""
    code, calls, _output = run_cleanup(
        tmp_path, [("test (workflow_dispatch)", "pending", RUN_URL)], contexts=["test (workflow_dispatch)"]
    )
    assert code == 0
    assert calls == [READ, _error("test (workflow_dispatch)")]


def test_only_the_suite_s_pending_statuses_of_this_run_change(tmp_path: Path) -> None:
    """A final status of this run (a platform-web job that passed), a pending status of another run (a newer run of the
    suite on the same head) and a context of another suite stay as they are."""
    web = ds.suite_contexts("platform-web.yml")
    statuses = [
        (web[0], "success", RUN_URL),
        (web[1], "pending", RUN_URL),
        (web[2], "pending", OTHER_URL),
        ("test (workflow_dispatch)", "pending", RUN_URL),
        ("release gate", "pending", RUN_URL),
    ]
    code, calls, _output = run_cleanup(tmp_path, statuses, contexts=web)
    assert code == 0
    assert calls == [READ, _error(web[1])]


def test_a_head_without_a_status_of_the_suite_gets_none(tmp_path: Path) -> None:
    """A run cancelled before any job of the suite began posted nothing, so nothing is turned."""
    code, calls, _output = run_cleanup(tmp_path, [], contexts=ds.suite_contexts("platform-runner.yml"))
    assert code == 0
    assert calls == [READ]


def test_every_pending_context_of_the_suite_is_turned(tmp_path: Path) -> None:
    contexts = ds.suite_contexts("platform-runner.yml")
    code, calls, _output = run_cleanup(tmp_path, [(c, "pending", RUN_URL) for c in contexts], contexts=contexts)
    assert code == 0
    assert calls == [READ, *[_error(c) for c in contexts]]


@pytest.mark.parametrize("result", ["failure", "skipped", ""])
def test_a_suite_that_ended_otherwise_is_error_without_a_result(tmp_path: Path, result: str) -> None:
    code, calls, _output = run_cleanup(
        tmp_path,
        [("test (workflow_dispatch)", "pending", RUN_URL)],
        contexts=["test (workflow_dispatch)"],
        result=result,
    )
    assert code == 0
    assert calls == [READ, _error("test (workflow_dispatch)", "ended without a result")]


def test_a_failed_read_fails_the_step_after_three_tries(tmp_path: Path) -> None:
    code, calls, output = run_cleanup(tmp_path, [], contexts=["test (workflow_dispatch)"], read_fail=True)
    assert code == 1
    assert calls == [READ] * 3
    assert "::error::the commit statuses of the head were not read" in output


def test_a_failed_post_fails_the_step_and_the_other_contexts_are_still_posted(tmp_path: Path) -> None:
    contexts = ds.suite_contexts("platform-runner.yml")
    code, calls, output = run_cleanup(
        tmp_path, [(c, "pending", RUN_URL) for c in contexts], contexts=contexts, post_fail=True
    )
    assert code == 1
    assert calls == [READ, *[_error(c) for c in contexts for _try in range(3)]]
    assert output.count("::error::the commit status") == 2


def test_the_cleanup_takes_every_value_from_env_and_posts_fixed_words() -> None:
    assert "${{" not in ds.CLEANUP_RUN
    assert re.findall(r"description=(\w+|\"[^\"$]*\")", ds.CLEANUP_RUN) == ["cancelled", '"ended without a result"']
    # the only state it posts is `error`: a final state that never counts as passed
    assert re.findall(r"state=(\w+)", ds.CLEANUP_RUN) == ["error"]
