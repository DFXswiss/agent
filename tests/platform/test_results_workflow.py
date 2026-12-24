"""`heavy-results.yml`: every heavy suite on one commit of develop, its reports entered in the result file, one pull
request with that file alone.

These tests read the workflow files, and run the scripts of the steps under bash with a local git repository and
stand-ins for `gh` and the two result scripts. What only a run on GitHub shows is not tested here: the artifacts, the
rights of the workflow token and GitHub's signature on the commit.
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from agent_runner.github import text_rules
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
SHA = "0123456789abcdef0123456789abcdef01234567"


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
    assert list(jobs) == ["commit", *CALLED, "enter", "open"]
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


def test_only_the_job_that_runs_no_code_of_the_tested_commit_may_write() -> None:
    data = load(NAME)
    jobs = data["jobs"]
    assert jobs["enter"]["permissions"] == {"actions": "read", "contents": "read"}
    writes = {
        (name, right)
        for name, job in jobs.items()
        for right, access in job.get("permissions", data["permissions"]).items()
        if access == "write" and right != "statuses"
    }
    assert writes == {("open", "contents"), ("open", "pull-requests")}
    opens = jobs["open"]
    assert opens["needs"] == ["commit", "enter"]
    assert opens["if"] == "${{ !cancelled() && needs.enter.result == 'success' }}"
    assert opens["permissions"] == {"contents": "write", "pull-requests": "write"}
    # nothing but the artifact comes in: no checkout, no cache and no other action
    download, check, write = opens["steps"]
    assert download["uses"].startswith("actions/download-artifact@")
    upload = jobs["enter"]["steps"][-1]
    assert upload["uses"].startswith("actions/upload-artifact@")
    assert download["with"] == {"name": upload["with"]["name"], "path": "entered"}
    # the check of the untrusted file has no token, and no value stands inside a script
    assert set(check) == {"name", "env", "run"}
    assert check["env"] == {"BLOB": "${{ needs.enter.outputs.blob }}"}
    assert set(write) == {"name", "env", "run"}
    for one in (check, write):
        assert "${{" not in one["run"]
        # no program of the workspace: `python3 -I` reads the check of this file alone
        assert not re.search(r"\bgit (clone|fetch|checkout|init)\b|\bpip3? |\bnpm |\bmake |scripts/", one["run"])
    assert re.findall(r"python3?.*", check["run"]) == ["python3 -I - << 'CHECK'"]
    assert "python" not in write["run"]


def test_the_blob_of_the_replaced_file_is_read_before_any_code_of_the_commit_runs() -> None:
    enter = load(NAME)["jobs"]["enter"]
    checkout, blob = enter["steps"][:2]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"]["persist-credentials"] is False
    assert blob["id"] == "blob"
    assert enter["outputs"] == {"blob": "${{ steps.blob.outputs.blob }}"}


def test_the_job_enter_hands_over_the_file_and_the_first_line_of_the_verdict(tmp_path: Path) -> None:
    (tmp_path / RESULTS).parent.mkdir(parents=True)
    (tmp_path / RESULTS).write_text(f"{HEADER}\n", encoding="utf-8")
    (tmp_path / "check.md").write_text(f"{MESSAGE}\n\n# Heavy results check: not passed\n", encoding="utf-8")
    done = bash(step("enter", "Hand over")["run"], tmp_path, {"RESULTS": RESULTS, "RUNNER_TEMP": str(tmp_path)})
    assert done.returncode == 0, done.stderr
    entered = {path.name: path.read_text(encoding="utf-8") for path in (tmp_path / "entered").iterdir()}
    assert entered == {"test-results.csv": f"{HEADER}\n", "verdict.txt": f"{MESSAGE}\n"}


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


def read_blob(repo: Path) -> tuple[subprocess.CompletedProcess[str], str]:
    output = repo / "output"
    output.touch()
    env = {"RESULTS": RESULTS, "GITHUB_OUTPUT": str(output)}
    done = bash(step("enter", "The result file the pull request replaces")["run"], repo, env)
    return done, output.read_text(encoding="utf-8")


def test_the_blob_is_the_one_of_the_committed_result_file(tmp_path: Path) -> None:
    file = tmp_path / RESULTS
    file.parent.mkdir(parents=True)
    file.write_text(f"{HEADER}\n", encoding="utf-8")
    git(tmp_path, "init", "--quiet")
    git(tmp_path, "add", RESULTS)
    git(tmp_path, "commit", "--quiet", "-m", "results")
    blob = git(tmp_path, "hash-object", RESULTS)
    # the file of the commit counts, not the one in the directory
    file.write_text("changed\n", encoding="utf-8")
    done, output = read_blob(tmp_path)
    assert done.returncode == 0, done.stderr
    assert output == f"blob={blob}\n"


def test_a_blob_git_cannot_name_fails_the_step(tmp_path: Path) -> None:
    git(tmp_path, "init", "--quiet")
    git(tmp_path, "commit", "--quiet", "--allow-empty", "-m", "no result file")
    done, output = read_blob(tmp_path)
    assert done.returncode != 0
    assert RESULTS in done.stderr
    assert output == ""


FAKE_ENTRY = """import json, sys
with open("call", "w") as call:
    json.dump(sys.argv[1:], call)
print("hub/tasks: pass")
"""


def test_one_call_enters_every_report_and_no_older_result_stays(tmp_path: Path) -> None:
    reports, lists = tmp_path / "reports", tmp_path / "lists"
    good = [
        "e2e-shard-main-1/report.json",
        "jobs.json",
        "results-test-1/results.xml",
        "results-vitest/vitest-results.json",
    ]
    for name in (*good, "e2e-shard-main-1/coverage/other.json"):
        (reports / name).parent.mkdir(parents=True, exist_ok=True)
        (reports / name).touch()
    lists.mkdir()
    (lists / "legacy.txt").touch()
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "last_test_results.py").write_text(FAKE_ENTRY, encoding="utf-8")
    file = tmp_path / RESULTS
    file.parent.mkdir(parents=True)
    file.write_text(f"{HEADER}\nhub/tasks,2026-12-01T00:00:00Z,0.1,4,pass\n", encoding="utf-8")
    summary = tmp_path / "summary"
    env = {"RESULTS": RESULTS, "REPORTS": str(reports), "LISTS": str(lists), "GITHUB_STEP_SUMMARY": str(summary)}
    done = bash(step("enter", "Enter the reports")["run"], tmp_path, env)
    assert done.returncode == 0, done.stderr
    assert file.read_text(encoding="utf-8") == f"{HEADER}\n"
    option, _cores, leave_out, *given = json.loads((tmp_path / "call").read_text(encoding="utf-8"))
    assert (option, leave_out) == ("--cores", "--leave-out")
    assert given == [*(f"{reports}/{name}" for name in good), f"{lists}/legacy.txt"]
    assert summary.read_text(encoding="utf-8") == "hub/tasks: pass\n"
    (tmp_path / "scripts" / "last_test_results.py").write_text("raise SystemExit(1)", encoding="utf-8")
    assert bash(step("enter", "Enter the reports")["run"], tmp_path, env).returncode == 1


FAKE_CHECK = """import sys
print("Heavy test runs: 1 failed")
sys.exit({code})
"""


@pytest.mark.parametrize(("code", "ends"), [(0, 0), (1, 0), (2, 1)])
def test_a_red_verdict_is_a_result_but_a_file_that_cannot_be_judged_is_not(
    tmp_path: Path, code: int, ends: int
) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "heavy_results_check.py").write_text(FAKE_CHECK.format(code=code), encoding="utf-8")
    summary = tmp_path / "summary"
    env = {"RUNNER_TEMP": str(tmp_path), "GITHUB_STEP_SUMMARY": str(summary)}
    done = bash(step("enter", "Judge the file")["run"], tmp_path, env)
    assert done.returncode == ends, done.stderr
    if ends == 0:
        assert summary.read_text(encoding="utf-8") == "Heavy test runs: 1 failed\n"


# --- the job `open` -------------------------------------------------------------------------------------------------

MESSAGE = "Heavy test runs: 1 failed"
FAKE_GH = """#!/bin/sh
printf '%s\\n' "$*" >> "$CALLS"
[ -z "$FAILS" ] || case "$*" in *"$FAILS"*) exit 1 ;; esac
case "$*" in
  *"/pulls --input"*) echo https://github.com/DFXswiss/agent/pull/9 ;;
  *"/pulls?state=open"*) cat "$PULLS" ;;
  *DELETE*) exit "$DELETED" ;;
esac
"""
BOT = "github-actions[bot]"
RUN = "https://github.com/DFXswiss/agent/actions/runs/7"
TITLE = f"{SHA[:8]} - Heavy test results of develop (run 7)"


def pull(number: int, head: str, title: str, login: str = BOT, repo: str | None = "DFXswiss/agent") -> dict[str, Any]:
    return {
        "number": number,
        "title": title,
        "user": {"login": login},
        # a deleted fork has no repository
        "head": {"ref": head, "repo": None if repo is None else {"full_name": repo}},
    }


def hand_over(cwd: Path, content: bytes = f"{HEADER}\n".encode(), verdict: bytes = f"{MESSAGE}\n".encode()) -> None:
    (cwd / "entered").mkdir()
    (cwd / "entered" / "test-results.csv").write_bytes(content)
    (cwd / "entered" / "verdict.txt").write_bytes(verdict)


def check(cwd: Path, blob: str = "b" * 40) -> subprocess.CompletedProcess[str]:
    return bash(step("open", "Check what")["run"], cwd, {"BLOB": blob})


def open_pull(
    cwd: Path, pulls: list[list[dict[str, Any]]], deleted: int = 0, fails: str = ""
) -> subprocess.CompletedProcess[str]:
    """The step with a stand-in for `gh`, whose call that holds `fails` ends with an error."""
    if subprocess.run(["bash", "-c", "command -v jq"], capture_output=True, check=False).returncode:
        missing = "needs jq, as the runner images have it"
        # GitHub sets `CI`: a skip there would let the job pass without these tests
        if os.environ.get("CI"):
            pytest.fail(missing)
        pytest.skip(missing)
    (cwd / "pulls").write_text(json.dumps(pulls), encoding="utf-8")
    tools = cwd / "bin"
    tools.mkdir()
    (tools / "gh").write_text(FAKE_GH, encoding="utf-8")
    (tools / "gh").chmod(0o755)
    env = {
        "PATH": f"{tools}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
        # as the runner images set it: a character may have several bytes
        "LANG": "C.UTF-8",
        "CALLS": str(cwd / "calls"),
        "PULLS": str(cwd / "pulls"),
        "DELETED": str(deleted),
        "FAILS": fails,
        "COMMIT": SHA,
        "BLOB": "b" * 40,
        "RESULTS": RESULTS,
        "RUNNER_TEMP": str(cwd),
        "GITHUB_STEP_SUMMARY": str(cwd / "summary"),
        "GITHUB_RUN_ID": "7",
        "GITHUB_RUN_ATTEMPT": "2",
        "GH_REPO": "DFXswiss/agent",
        "RUN_URL": RUN,
    }
    return bash(step("open", "Open the pull request")["run"], cwd, env)


def test_it_opens_one_draft_with_the_result_file_alone(tmp_path: Path) -> None:
    hand_over(tmp_path)
    done = open_pull(tmp_path, [[]])
    assert done.returncode == 0, done.stderr
    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    assert calls[0] == f"api repos/DFXswiss/agent/git/refs -f ref=refs/heads/heavy-results/7-2 -f sha={SHA}"
    assert calls[1] == f"api -X PUT repos/DFXswiss/agent/contents/{RESULTS} --input {tmp_path / 'commit.json'}"
    written = json.loads((tmp_path / "commit.json").read_text(encoding="utf-8"))
    assert base64.b64decode(written.pop("content")).decode() == f"{HEADER}\n"
    assert written == {
        "message": f"Enter the heavy test results of develop {SHA[:8]} (run 7).",
        "branch": "heavy-results/7-2",
        "sha": "b" * 40,
    }
    text = (tmp_path / "body.md").read_text(encoding="utf-8")
    # through the API, which needs no checkout
    assert calls[2] == f"api repos/DFXswiss/agent/pulls --input {tmp_path / 'pull.json'} --jq .html_url"
    assert json.loads((tmp_path / "pull.json").read_text(encoding="utf-8")) == {
        "title": TITLE,
        "head": "heavy-results/7-2",
        "base": "develop",
        "draft": True,
        "body": text,
    }
    assert len(calls) == 4
    assert f"- Tested commit: {SHA}\n- Run: {RUN} (attempt 2)\n" in text
    assert f"- Verdict of the heavy results check: `{MESSAGE}`\n" in text


def test_its_title_and_text_keep_the_rule_of_every_pull_request(tmp_path: Path) -> None:
    """`github.merge` refuses a pull request whose title or text breaks the rule of `CONTRIBUTING.md`, and only the
    release pull requests are exempt from it."""
    hand_over(tmp_path)
    done = open_pull(tmp_path, [[]])
    assert done.returncode == 0, done.stderr
    rule = text_rules.repo_rule((ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8"), "CONTRIBUTING.md")
    assert rule is not None
    assert rule.title_prefix
    assert rule.sections
    text = (tmp_path / "body.md").read_text(encoding="utf-8")
    assert text_rules.pull_request(TITLE, text, rule, markdown_only=False, release=False) == []


@pytest.mark.parametrize("deleted", [0, 1])
@pytest.mark.parametrize("fails", ["api -X PUT", "/pulls --input"])
def test_a_run_that_opens_no_pull_request_deletes_the_branch_it_created(
    tmp_path: Path, fails: str, deleted: int
) -> None:
    hand_over(tmp_path)
    older = pull(5, "heavy-results/6-1", "0a1b2c3d - Heavy test results of develop (run 6)")
    done = open_pull(tmp_path, [[older]], deleted, fails)
    assert done.returncode == 1
    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    assert fails in calls[-2]
    assert calls[-1] == "api -X DELETE repos/DFXswiss/agent/git/refs/heads/heavy-results/7-2"
    assert sum("DELETE" in call or "pr close" in call for call in calls) == 1
    assert done.stdout.count("::warning::the branch heavy-results/7-2 of this run was not deleted") == deleted


@pytest.mark.parametrize("fails", ["/git/refs -f", "pr close"])
def test_a_branch_this_run_did_not_create_or_whose_pull_request_is_open_stays(tmp_path: Path, fails: str) -> None:
    hand_over(tmp_path)
    older = pull(5, "heavy-results/6-1", "0a1b2c3d - Heavy test results of develop (run 6)")
    done = open_pull(tmp_path, [[older]], fails=fails)
    assert done.returncode == 1
    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    assert fails in calls[-1]
    assert not any("DELETE" in call for call in calls)


@pytest.mark.parametrize("deleted", [0, 1])
def test_it_closes_only_the_older_pull_requests_it_opened_and_deletes_their_branches(
    tmp_path: Path, deleted: int
) -> None:
    ours = "0a1b2c3d - Heavy test results of develop (run 6)"
    pulls = [
        [
            pull(9, "heavy-results/7-2", TITLE),
            pull(5, "heavy-results/6-1", ours),
            pull(11, "heavy-results/6-1", ours, login="someone"),
            pull(12, "heavy-results/6-1", ours, repo="someone/agent"),
            pull(13, "heavy-results/6-1", ours, repo=None),
            pull(14, "heavy-results/6-1-more", ours),
            pull(15, "heavy-results-run", ours),
            pull(16, "heavy-results/6-1", "0a1b2c3d - The heavy results run"),
            # newer than this run 7 in its attempt 2, which may be a re-run
            pull(17, "heavy-results/8-1", "0a1b2c3d - Heavy test results of develop (run 8)"),
            pull(18, "heavy-results/10-1", "0a1b2c3d - Heavy test results of develop (run 10)"),
            pull(19, "heavy-results/7-3", TITLE),
            pull(6, "heavy-results/7-1", TITLE),
        ],
        # the title before the rule of the prefix
        [pull(4, "heavy-results/3-1", "Heavy test results of develop 0a1b2c3d (run 3)")],
    ]
    hand_over(tmp_path)
    done = open_pull(tmp_path, pulls, deleted)
    assert done.returncode == 0, done.stderr
    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()[4:]
    comment = "--comment Closed: https://github.com/DFXswiss/agent/pull/9 holds the results of a newer run."
    delete = "api -X DELETE repos/DFXswiss/agent/git/refs/heads"
    assert calls == [
        f"pr close 5 {comment}",
        f"{delete}/heavy-results/6-1",
        f"pr close 6 {comment}",
        f"{delete}/heavy-results/7-1",
        f"pr close 4 {comment}",
        f"{delete}/heavy-results/3-1",
    ]
    assert done.stdout.count("::warning::the branch") == 3 * deleted


ROW = "tests/test_a.py::test_b,2026-12-24T09:00:00Z,0.100,4,pass"
CONTROL = "it holds a control or invisible character"
COLUMNS = "line 3 has not the 5 columns of the header"


@pytest.mark.parametrize(
    ("content", "why"),
    [
        (b"", "its last line has no end"),
        # cut off in the middle of a row
        (f"{HEADER}\n{ROW}".encode(), "its last line has no end"),
        (b"something else\n", "its first line is no header"),
        (f"\n{HEADER}\n".encode(), "its first line is no header"),
        (f"{HEADER}\n".encode() + b"a" * 20_000_000, "it is larger than 20 MB"),
        (f"{HEADER}\n".encode() + b"a\xffb,,,,\n", "it is not UTF-8"),
        (f"{HEADER}\r\n{ROW}\r\n".encode(), CONTROL),
        *(
            (f"{HEADER}\n{row}\n".encode(), CONTROL)
            for row in ("a\tb,,,,", "a\x1b[2Jb,,,,", "a\0b,,,,", "a\u0085b,,,,")
        ),
        # bidi override and isolate, zero-width space, byte order mark, line and paragraph separator
        *(
            pytest.param(f"{HEADER}\na{character}b,,,,\n".encode(), CONTROL, id=f"U+{ord(character):04X}")
            for character in "\u202e\u2066\u200b\ufeff\u2028\u2029"
        ),
        *(
            (f"{HEADER}\n{ROW}\n{row}\n".encode(), COLUMNS)
            for row in ("", "a,,,", "a,,,,,", '"a"b,,,,', '"a,,,,', '"a\nb",,,,')
        ),
    ],
)
def test_a_file_that_is_no_table_is_refused(tmp_path: Path, content: bytes, why: str) -> None:
    hand_over(tmp_path, content)
    done = check(tmp_path)
    assert done.returncode == 1, done.stderr
    assert done.stdout == f"::error::the job enter handed over no result file: {why}\n"


@pytest.mark.parametrize("name", ["test-results.csv", "verdict.txt"])
@pytest.mark.parametrize("link", [False, True])
def test_a_missing_file_or_a_link_is_refused(tmp_path: Path, name: str, link: bool) -> None:
    hand_over(tmp_path)
    (tmp_path / "entered" / name).rename(tmp_path / "secret")
    if link:
        (tmp_path / "entered" / name).symlink_to(tmp_path / "secret")
    done = check(tmp_path)
    assert done.returncode == 1, done.stderr
    assert "a file is missing or is no plain file" in done.stdout


@pytest.mark.parametrize("blob", ["", "b" * 39, "B" * 40, "b" * 40 + "\n"])
def test_a_blob_id_of_another_form_is_refused(tmp_path: Path, blob: str) -> None:
    hand_over(tmp_path)
    done = check(tmp_path, blob)
    assert done.returncode == 1, done.stderr
    assert "the replaced file has no blob id" in done.stdout


def test_the_check_takes_the_file_of_the_repository_and_any_other_columns(tmp_path: Path) -> None:
    """The check knows the shape of a table and no name or form of a column, so a change of the rows needs none here."""
    quoted = '"web/a.test.ts > ""é"", \U0001f600",,,,\n'
    contents = ((ROOT / RESULTS).read_bytes() + quoted.encode(), b'suite,test,result\nx,"a, b",\n')
    for number, content in enumerate(contents):
        cwd = tmp_path / str(number)
        cwd.mkdir()
        hand_over(cwd, content)
        done = check(cwd)
        assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize(
    ("verdict", "shown"),
    [
        (f"{MESSAGE}\n".encode(), MESSAGE),
        (b"Heavy tests: 1 failed: test_a_b (2), c\nmore", "Heavy tests: 1 failed: test_a_b (2), c"),
        ("x` #12 @someone <b> [a](//b) **c** \\ é\x1b".encode(), "x 12 someone b a(//b) c  "),
        (b"  a line without an end ", "  a line without an end "),
        (b"a\0b\xc2\x85", "ab"),
        # no UTF-8
        (b"a\xff\xc3b\xe2\x82c\n", "abc"),
        (b"a" * 5000, "a" * 140),
        # the 140 are counted after the other characters are gone
        (b"#" * 500 + b"a" * 200, "a" * 140),
        # nothing after the first 1000 bytes is read, whatever these are
        (b"#" * 999 + b"ab", "a"),
        ("é".encode() * 499 + b"abc", "ab"),
        (b"\0" * 999 + b"ab", "a"),
        (b"\nmore\n", "none"),
        (b"`#@\n", "none"),
        (b"", "none"),
    ],
    ids=[
        "one-line",
        "several-lines",
        "markup",
        "no-line-end",
        "nul-and-control",
        "no-utf-8",
        "long",
        "long-after-others",
        "byte-1000",
        "byte-1000-in-two",
        "byte-1000-nul",
        "empty-first-line",
        "nothing-allowed",
        "empty-file",
    ],
)
def test_the_verdict_reaches_the_text_as_plain_characters_in_bounds(tmp_path: Path, verdict: bytes, shown: str) -> None:
    hand_over(tmp_path, verdict=verdict)
    done = open_pull(tmp_path, [[]])
    assert done.returncode == 0, done.stderr
    assert done.stderr == ""
    text = (tmp_path / "body.md").read_text(encoding="utf-8")
    assert f"- Verdict of the heavy results check: `{shown}`\n" in text


def test_a_verdict_that_cannot_be_read_fails_the_step_before_it_writes(tmp_path: Path) -> None:
    hand_over(tmp_path)
    (tmp_path / "entered" / "verdict.txt").unlink()
    done = open_pull(tmp_path, [[]])
    assert done.returncode == 1
    assert "verdict.txt" in done.stderr
    assert not (tmp_path / "calls").exists()


def test_no_pipe_of_the_workflow_has_a_reader_that_ends_early() -> None:
    """Under `pipefail` a writer whose reader ended first fails the step with 141, now and then."""
    early = re.compile(r"\|\s*(\w+=\S*\s+)*(head\b|grep\s+-\w*[qm])")
    assert early.search("a | LC_ALL=C head -n 1")
    assert early.search("a | grep -Eq b")
    steps = [one for job in load(NAME)["jobs"].values() for one in job.get("steps", [])]
    assert [one["name"] for one in steps if early.search(one.get("run", ""))] == []
