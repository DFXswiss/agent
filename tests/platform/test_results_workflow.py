"""`heavy-results.yml`: every heavy suite on one commit of develop, its reports entered in the result file, one pull
request with that file alone.

These tests read the workflow files, and run the scripts of the steps under bash with a local git repository and
stand-ins for `gh` and the two result scripts. What only a run on GitHub shows is not tested here: the artifacts, the
rights of the workflow token and GitHub's signature on the commit.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.platform import dispatch_status as ds

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
NAME = "heavy-results.yml"
MOST_JOBS = 12
"""The most hosted jobs one run of `heavy-results.yml` takes at the same time; the organization has 20 for all of its
repositories, and the light checks need the others. The one place of the number besides the texts that state it."""
CALLED = {
    "platform-runner": "platform-runner.yml",
    "test": "test.yml",
    "platform-web": "platform-web.yml",
    "platform-web-e2e": "platform-web-e2e.yml",
    "platform-hub-volume": "platform-hub-volume.yml",
}
"""The calling jobs, each named like its suite; `platform-runner.yml` calls `platform-guest-linux.yml` itself."""
SUITES = (*CALLED.values(), "platform-guest-linux.yml")
DEFINITION = ROOT / "tests" / "platform" / "heavy-suites.json"
RESULTS = "docs/platform/test-results.csv"
HEADER = "test,last_run,duration_seconds,cpu_cores,result"


def load(name: str) -> dict[Any, Any]:
    data: dict[Any, Any] = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    return data


def step(job: str, start: str) -> dict[str, Any]:
    """The one step of `job` whose name starts with `start`."""
    [found] = [step for step in load(NAME)["jobs"][job]["steps"] if str(step.get("name") or "").startswith(start)]
    return dict(found)


def bash(script: str, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """`script` as a step runs it (`bash -e`)."""
    path = os.environ.get("PATH", "/usr/bin:/bin")
    full = {"PATH": path, "HOME": str(cwd), "GIT_CONFIG_NOSYSTEM": "1"} | env
    return subprocess.run(["bash", "-e", "-c", script], cwd=cwd, env=full, capture_output=True, text=True, check=False)


# --- the workflow file ----------------------------------------------------------------------------------------------


def test_only_a_person_starts_it_and_one_run_goes_at_a_time() -> None:
    data = load(NAME)
    # YAML 1.1 reads the key `on` as True
    assert set(data[True]) == {"workflow_dispatch"}
    assert set(data[True]["workflow_dispatch"]["inputs"]) == {"commit"}
    assert data[True]["workflow_dispatch"]["inputs"]["commit"]["default"] == ""
    assert data["concurrency"] == {"group": "heavy-results", "cancel-in-progress": False}
    assert data["permissions"] == {"contents": "read"}


WAITS = {
    "test": ["platform-runner"],
    "platform-web": ["platform-runner"],
    "platform-web-e2e": ["test", "platform-web"],
}
"""The order of the suites: each waits for the end of these, never for their success."""


def test_it_calls_every_heavy_suite_at_the_one_commit_and_a_failed_one_stops_none() -> None:
    jobs = load(NAME)["jobs"]
    assert list(jobs) == ["commit", *CALLED, "enter"]
    for name, file in CALLED.items():
        volume = name == "platform-hub-volume"
        assert jobs[name] == {
            "needs": ["commit", *WAITS.get(name, [])],
            **({"if": "${{ !cancelled() && needs.commit.result == 'success' }}"} if name in WAITS else {}),
            # a called workflow gets no more rights than its caller; the volume suite posts no commit status
            "permissions": {"contents": "read"} if volume else ds.PERMISSIONS,
            "uses": f"./.github/workflows/{file}",
            "with": {"commit": "${{ needs.commit.outputs.commit }}"},
        }
    enter = jobs["enter"]
    assert enter["needs"] == ["commit", *CALLED]
    assert enter["if"] == "${{ !cancelled() && needs.commit.result == 'success' }}"
    assert enter["permissions"] == {"actions": "read", "contents": "write", "pull-requests": "write"}


def most_jobs(name: str) -> int:
    """The most jobs of the workflow file `name` on hosted runners at the same time: the largest sum over jobs of which
    none waits for another one. A matrix counts with its `max-parallel`, a call with the most jobs of its workflow."""
    jobs = load(name)["jobs"]
    size: dict[str, int] = {}
    for job_name, job in jobs.items():
        limit = 1
        if "strategy" in job:
            limit = job["strategy"].get("max-parallel", 0)
            # GitHub takes an absent limit, and a 0, as none
            assert isinstance(limit, int), (name, job_name)
            assert limit > 0, f"{name}/{job_name}: a matrix without max-parallel"
        uses = job.get("uses")
        size[job_name] = limit * (most_jobs(uses.removeprefix("./.github/workflows/")) if uses else 1)

    def before(job_name: str) -> set[str]:
        needs = jobs[job_name].get("needs") or []
        direct = {needs} if isinstance(needs, str) else set(needs)
        return direct.union(*(before(one) for one in direct))

    earlier = {job_name: before(job_name) for job_name in jobs}

    def largest(left: list[str]) -> int:
        if not left:
            return 0
        first, *others = left
        beside = [one for one in others if one not in earlier[first] and first not in earlier[one]]
        return max(size[first] + largest(beside), largest(others))

    return largest(list(jobs))


def test_a_run_leaves_hosted_jobs_for_the_light_checks() -> None:
    """GitHub has no shared number for the limits of several matrices, so this computes what they add up to."""
    alone = {name: most_jobs(name) for name in SUITES}
    assert alone == {
        "platform-runner.yml": 11,
        "test.yml": 5,
        "platform-web.yml": 3,
        "platform-web-e2e.yml": 11,
        "platform-hub-volume.yml": 1,
        "platform-guest-linux.yml": 2,
    }
    assert most_jobs(NAME) == MOST_JOBS
    comment = (WORKFLOWS / NAME).read_text(encoding="utf-8").partition("\nname: ")[0].replace("\n# ", " ")
    assert f"At most {MOST_JOBS} hosted jobs of one run go at the same time" in comment
    for name, count in alone.items():
        assert re.search(rf"{name.removesuffix('.yml')}(?: alone)? \(?{count}\b", comment), name


def test_the_most_jobs_are_counted_along_the_needs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.modules[__name__], "WORKFLOWS", tmp_path)
    matrix = {"max-parallel": 3, "matrix": {"part": "${{ fromJSON(needs.plan.outputs.parts) }}"}}
    inner: dict[str, Any] = {"plan": {}, "parts": {"needs": "plan", "strategy": matrix}, "end": {"needs": ["parts"]}}
    outer = {
        "first": {"uses": "./.github/workflows/inner.yml"},
        "second": {},
        "third": {"needs": ["second"], "strategy": {"max-parallel": 2}},
        "last": {"needs": ["first", "third"], "strategy": {"max-parallel": 4}},
    }
    (tmp_path / "inner.yml").write_text(json.dumps({"jobs": inner}), encoding="utf-8")
    (tmp_path / "outer.yml").write_text(json.dumps({"jobs": outer}), encoding="utf-8")
    assert (most_jobs("inner.yml"), most_jobs("outer.yml")) == (3, 5)
    del matrix["max-parallel"]
    (tmp_path / "inner.yml").write_text(json.dumps({"jobs": inner}), encoding="utf-8")
    with pytest.raises(AssertionError, match=r"inner\.yml/parts: a matrix without max-parallel"):
        most_jobs("outer.yml")


def test_the_called_suites_are_the_ones_of_the_definition() -> None:
    """`tests/platform/heavy-suites.json` is the one list."""
    suites = json.loads(DEFINITION.read_text(encoding="utf-8"))["suites"]
    assert {suite["name"]: suite["workflow"] for suite in suites if suite["called_by"] is None} == CALLED
    assert {suite["workflow"] for suite in suites} == set(SUITES)


@pytest.mark.parametrize("name", SUITES)
def test_a_suite_tests_the_given_commit_in_every_job(name: str) -> None:
    data = load(name)
    given = data[True]["workflow_call"]["inputs"]
    assert set(given) == {"commit"}
    assert {key: given["commit"][key] for key in ("required", "default", "type")} == {
        "required": False,
        "default": "",
        "type": "string",
    }
    ref = "${{ inputs.commit || inputs.ref }}" if name == "platform-hub-volume.yml" else "${{ inputs.commit }}"
    checkouts = [
        found["with"]["ref"]
        for job in data["jobs"].values()
        for found in job.get("steps") or []
        if str(found.get("uses") or "").startswith("actions/checkout@")
    ]
    assert checkouts
    assert set(checkouts) == {ref}
    # the suite passes it on to the one it calls
    for job in data["jobs"].values():
        if str(job.get("uses") or "").startswith("./"):
            assert job["with"] == {"commit": "${{ inputs.commit }}"}


# --- the reports of the suites --------------------------------------------------------------------------------------


def report_uploads() -> dict[str, tuple[str, dict[str, Any], dict[str, Any]]]:
    """Every upload of a report for `heavy-results.yml` by its name: the workflow file, the job and the step."""
    found: dict[str, tuple[str, dict[str, Any], dict[str, Any]]] = {}
    for file in SUITES:
        for job in load(file)["jobs"].values():
            for entry in job.get("steps") or []:
                name = str((entry.get("with") or {}).get("name") or "")
                if str(entry.get("uses") or "").startswith("actions/upload-artifact@") and name.startswith("results-"):
                    assert name not in found, name
                    found[name] = (file, job, entry)
    return found


def test_every_job_that_runs_pytest_or_vitest_uploads_its_report_also_after_a_failure() -> None:
    uploads = report_uploads()
    assert {name: file for name, (file, _job, _step) in uploads.items()} == {
        "results-test-${{ matrix.shard }}": "test.yml",
        "results-test-timing": "test.yml",
        "results-runner-${{ matrix.shard }}": "platform-runner.yml",
        "results-runner-realhub-${{ matrix.part }}": "platform-runner.yml",
        "results-timing-${{ matrix.part }}": "platform-runner.yml",
        "results-guest-linux": "platform-guest-linux.yml",
        "results-linux-root": "platform-guest-linux.yml",
        "results-vitest": "platform-web.yml",
        "results-hub-volume": "platform-hub-volume.yml",
    }
    for name, (_file, job, entry) in uploads.items():
        assert entry["if"] == "always()", name
        assert entry["with"]["if-no-files-found"] == "warn", name
        runs = "\n".join(f"{one.get('run')}\n{one.get('env')}" for one in job["steps"] if one.get("run"))
        if name == "results-vitest":
            assert f"web/{job['env']['VITEST_RESULTS']}" == entry["with"]["path"]
        else:
            assert f"--junitxml={entry['with']['path']}" in runs, name


def test_no_job_of_a_suite_runs_pytest_without_a_report() -> None:
    reporting = [job for _file, job, _step in report_uploads().values()]
    for file in SUITES:
        for job_name, job in load(file)["jobs"].items():
            runs = "\n".join(str(one.get("run") or "") for one in job.get("steps") or [])
            if re.search(r"^pytest |-m pytest |make platform-volume", runs, re.MULTILINE):
                assert job in reporting, (file, job_name)


def test_the_second_vitest_run_does_not_write_over_the_report_of_the_first() -> None:
    script = json.loads((ROOT / "web" / "package.json").read_text(encoding="utf-8"))["scripts"]["test:coverage"]
    assert script == "vitest run --coverage && VITEST_RESULTS= npm run test:local"
    config = (ROOT / "web" / "vitest.config.ts").read_text(encoding="utf-8")
    assert "const RESULTS = process.env.VITEST_RESULTS;" in config
    assert "outputFile: { json: RESULTS }" in config


def test_every_linux_test_outside_of_the_guest_tests_runs_in_the_root_job() -> None:
    """The other jobs of the suites leave the marker `linux` out, so a file with it that this job does not name runs
    nowhere."""
    marked = {
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "tests" / "platform").rglob("test_*.py")
        if "guest_linux" not in path.parts and re.search(r"^(@| +)pytest\.mark\.linux\b", path.read_text("utf-8"), re.M)
    }
    [run] = [
        str(entry["run"])
        for entry in load("platform-guest-linux.yml")["jobs"]["linux-root"]["steps"]
        if "-m pytest" in str(entry.get("run"))
    ]
    assert " -m linux " in run
    assert set(re.findall(r"tests/platform/\S+\.py", run)) == marked


# --- the job `commit` -----------------------------------------------------------------------------------------------


def git(cwd: Path, *args: str) -> str:
    who = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    done = subprocess.run(["git", *who, *args], cwd=cwd, capture_output=True, text=True, check=True)
    return done.stdout.strip()


@pytest.fixture
def origin(tmp_path: Path) -> dict[str, str]:
    """A repository with two commits on develop and one on another branch."""
    repo = tmp_path / "origin"
    repo.mkdir()
    git(repo, "init", "--quiet", "--initial-branch=develop")
    git(repo, "config", "uploadpack.allowFilter", "true")
    commits: dict[str, str] = {}
    for name in ("older", "newest"):
        git(repo, "commit", "--quiet", "--allow-empty", "-m", name)
        commits[name] = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "--quiet", "-b", "feature")
    git(repo, "commit", "--quiet", "--allow-empty", "-m", "feature")
    commits["feature"] = git(repo, "rev-parse", "HEAD")
    return commits


def fix_commit(tmp_path: Path, commit: str) -> tuple[subprocess.CompletedProcess[str], str]:
    work = tmp_path / "work"
    work.mkdir()
    output = tmp_path / "output"
    output.touch()
    env = {
        "REPO": "DFXswiss/agent",
        "COMMIT": commit,
        "GITHUB_OUTPUT": str(output),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        # the local repository in place of the one on GitHub
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"url.file://{tmp_path / 'origin'}.insteadOf",
        "GIT_CONFIG_VALUE_0": "https://github.com/DFXswiss/agent.git",
    }
    done = bash(step("commit", "The newest commit")["run"], work, env)
    return done, output.read_text(encoding="utf-8")


@pytest.mark.parametrize(("given", "tested"), [("", "newest"), ("newest", "newest"), ("older", "older")])
def test_the_tested_commit_is_the_newest_of_develop_or_the_given_one(
    tmp_path: Path, origin: dict[str, str], given: str, tested: str
) -> None:
    done, output = fix_commit(tmp_path, origin.get(given, ""))
    assert done.returncode == 0, done.stderr
    assert output == f"commit={origin[tested]}\n"


@pytest.mark.parametrize("given", ["feature", "develop", "0" * 40, "$(touch x)"])
def test_a_commit_that_is_not_on_develop_is_refused(tmp_path: Path, origin: dict[str, str], given: str) -> None:
    done, output = fix_commit(tmp_path, origin.get(given, given))
    assert done.returncode == 1
    assert "::error::" in done.stdout
    assert output == ""
    assert not list((tmp_path / "work").glob("x"))


# --- the job `enter` ------------------------------------------------------------------------------------------------

FAKE_ENTRY = """import sys
arguments = sys.argv[1:]
with open("calls", "a") as calls:
    print(*arguments, file=calls)
if any("bad" in argument for argument in arguments):
    sys.exit("a report the script refuses")
"""


def test_a_refused_report_holds_back_only_itself_and_no_older_result_stays(tmp_path: Path) -> None:
    reports, lists = tmp_path / "reports", tmp_path / "lists"
    good = [
        "e2e-shard-main-1/report.json",
        "jobs.json",
        "results-test-1/results.xml",
        "results-vitest/vitest-results.json",
    ]
    for name in (*good, "results-bad/results.xml", "e2e-shard-main-1/coverage/other.json"):
        (reports / name).parent.mkdir(parents=True, exist_ok=True)
        (reports / name).touch()
    lists.mkdir()
    (lists / "legacy.txt").touch()
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "last_test_results.py").write_text(FAKE_ENTRY, encoding="utf-8")
    file = tmp_path / RESULTS
    file.parent.mkdir(parents=True)
    launcher = "launcher/cmd::TestRuns,2026-12-01T00:00:00Z,0.1,4,pass"
    outside = "e2e/platform/specs/a.spec.ts > opens,2026-12-01T00:00:00Z,0.1,4,pass"
    older = "tests/test_a.py::test_b,2026-12-01T00:00:00Z,0.1,4,pass"
    file.write_text(f"{HEADER}\n{outside}\n{launcher}\n{older}\n", encoding="utf-8")
    env = {"RESULTS": RESULTS, "REPORTS": str(reports), "LISTS": str(lists), "RUNNER_TEMP": str(tmp_path)}
    done = bash(step("enter", "Enter the reports")["run"], tmp_path, env)
    assert done.returncode == 0, done.stderr
    assert file.read_text(encoding="utf-8") == f"{HEADER}\n{outside}\n{launcher}\n"
    assert done.stdout.count("::warning::") == 1
    assert "::warning::results-bad/results.xml cannot be entered" in done.stdout
    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    # all at once, each one alone, then those the script takes; always with the lists
    assert len(calls) == 1 + len(good) + 1 + 1
    assert all(call.startswith("--cores ") and call.endswith("/lists/legacy.txt") for call in calls)
    entered = [word.removeprefix(f"{reports}/") for word in calls[-1].split()[2:-1]]
    assert entered == sorted(good)
    assert not any("other.json" in call for call in calls)


FAKE_CHECK = """import pathlib, sys
if "--list" in sys.argv:
    pathlib.Path(sys.argv[-1]).touch()
print("Heavy tests: 1 failed")
sys.exit({code})
"""


@pytest.mark.parametrize(("code", "ends"), [(0, 0), (1, 0), (2, 1)])
def test_a_red_verdict_is_a_result_but_a_file_that_cannot_be_judged_is_not(
    tmp_path: Path, code: int, ends: int
) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "last_test_results.py").write_text(FAKE_ENTRY, encoding="utf-8")
    (tmp_path / "scripts" / "heavy_results_check.py").write_text(FAKE_CHECK.format(code=code), encoding="utf-8")
    summary = tmp_path / "summary"
    env = {"RUNNER_TEMP": str(tmp_path), "GITHUB_STEP_SUMMARY": str(summary)}
    done = bash(step("enter", "Drop the rows")["run"], tmp_path, env)
    assert done.returncode == ends, done.stderr
    if ends == 0:
        assert (tmp_path / "calls").read_text(encoding="utf-8") == f"--prune {tmp_path / 'source.csv'}\n"
        assert summary.read_text(encoding="utf-8") == "Heavy tests: 1 failed\n"


FAKE_GH = """#!/bin/sh
printf '%s\\n' "$*" >> "$CALLS"
case "$*" in
  "pr create"*) echo https://github.com/DFXswiss/agent/pull/9 ;;
  "pr list"*) printf '5 heavy-results/6-1\\n9 heavy-results/7-1\\n11 heavy-results-run\\n' ;;
esac
"""


def test_it_opens_one_draft_with_the_result_file_alone_and_closes_the_older_one(tmp_path: Path) -> None:
    if subprocess.run(["bash", "-c", "command -v jq"], capture_output=True, check=False).returncode:
        pytest.skip("needs jq, as the runner images have it")
    file = tmp_path / RESULTS
    file.parent.mkdir(parents=True)
    file.write_text("before\n", encoding="utf-8")
    git(tmp_path, "init", "--quiet")
    git(tmp_path, "add", RESULTS)
    git(tmp_path, "commit", "--quiet", "-m", "tested")
    commit, blob = git(tmp_path, "rev-parse", "HEAD"), git(tmp_path, "rev-parse", f"HEAD:{RESULTS}")
    file.write_text("after\n", encoding="utf-8")
    (tmp_path / "check.md").write_text("Heavy tests: 1 failed\n\n# Heavy results check: not passed\n", "utf-8")
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "gh").write_text(FAKE_GH, encoding="utf-8")
    (tools / "gh").chmod(0o755)
    run = "https://github.com/DFXswiss/agent/actions/runs/7"
    env = {
        "PATH": f"{tools}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
        "CALLS": str(tmp_path / "calls"),
        "COMMIT": commit,
        "RESULTS": RESULTS,
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "GITHUB_RUN_ID": "7",
        "GITHUB_RUN_ATTEMPT": "1",
        "GH_REPO": "DFXswiss/agent",
        "RUN_URL": run,
    }
    done = bash(step("enter", "Open the pull request")["run"], tmp_path, env)
    assert done.returncode == 0, done.stderr
    title = f"Heavy test results of develop {commit[:8]} (run 7)"
    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    assert calls[0] == f"api repos/DFXswiss/agent/git/refs -f ref=refs/heads/heavy-results/7-1 -f sha={commit}"
    assert calls[1] == f"api -X PUT repos/DFXswiss/agent/contents/{RESULTS} --input {tmp_path / 'commit.json'}"
    assert json.loads((tmp_path / "commit.json").read_text(encoding="utf-8")) == {
        "message": title,
        "branch": "heavy-results/7-1",
        "sha": blob,
        "content": "YWZ0ZXIK",
    }
    body = tmp_path / "body.md"
    head = "--base develop --head heavy-results/7-1"
    assert calls[2] == f"pr create --draft {head} --title {title} --body-file {body}"
    assert calls[3].startswith("pr list --state open --base develop ")
    # the older one of this kind alone, neither its own nor another branch
    assert [call.split()[2] for call in calls[4:]] == ["5"]
    assert calls[4].startswith("pr close 5 --comment ")
    text = body.read_text(encoding="utf-8")
    assert commit in text.splitlines()[0]
    assert f"- Run: {run} (attempt 1)\n" in text
    assert "- Verdict of the heavy results check: Heavy tests: 1 failed\n" in text
    assert text.index("## Production impact") < text.index("## Depends on") < text.index("<details>")
