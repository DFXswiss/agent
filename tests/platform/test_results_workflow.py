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
LONGEST = 360
"""The minutes GitHub allows a job on its hosted runners: a heavy suite has no limit of its own below them."""
SHA = "0123456789abcdef0123456789abcdef01234567"


def load(name: str) -> dict[Any, Any]:
    data: dict[Any, Any] = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    return data


def step(job: str, start: str) -> dict[str, Any]:
    """The one step of `job` whose name starts with `start`."""
    [found] = [step for step in load(NAME)["jobs"][job]["steps"] if str(step.get("name") or "").startswith(start)]
    return dict(found)


def needs_jq() -> None:
    if subprocess.run(["bash", "-c", "command -v jq"], capture_output=True, check=False).returncode:
        pytest.skip("needs jq, as the runner images have it")


def stand_in(cwd: Path, name: str, script: str) -> str:
    """The program `name` for a step: the `PATH` that finds `script` first."""
    tools = cwd / "bin"
    tools.mkdir(exist_ok=True)
    (tools / name).write_text(script, encoding="utf-8")
    (tools / name).chmod(0o755)
    return f"{tools}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}"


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
    opens = jobs["open"]
    assert opens["needs"] == ["commit", "enter"]
    # `success()` alone would skip it after a failed suite
    assert opens["if"] == "${{ !cancelled() && needs.enter.result == 'success' }}"


def test_the_job_that_runs_the_tested_commit_cannot_write_and_the_one_that_writes_runs_none_of_it() -> None:
    jobs = load(NAME)["jobs"]
    assert jobs["enter"]["permissions"] == {"actions": "read", "contents": "read"}
    assert jobs["open"]["permissions"] == {"contents": "write", "pull-requests": "write"}
    assert [name for name, job in jobs.items() if "write" in (job.get("permissions") or {}).values()] == [
        *(name for name in CALLED if name != "platform-hub-volume"),
        "open",
    ]
    [download, script] = jobs["open"]["steps"]
    assert download["uses"].startswith("actions/download-artifact@")
    assert download["with"] == {"name": "${{ needs.enter.outputs.artifact }}", "path": "entered"}
    assert not re.search(r"\b(python3?|npm|npx|pip|git)\b(?!/)|scripts/", script["run"])
    [upload] = [one for one in jobs["enter"]["steps"] if str(one.get("uses")).startswith("actions/upload-artifact@")]
    assert upload["with"]["name"] == jobs["enter"]["outputs"]["artifact"]
    # nothing of an expression stands in a script: each value reaches it through the environment
    for job in ("commit", "enter", "open"):
        assert not any("${{" in str(one.get("run") or "") for one in jobs[job]["steps"]), job


def test_no_heavy_suite_has_a_time_limit_below_the_one_of_github() -> None:
    for name in (*SUITES, NAME):
        for job_name, job in load(name)["jobs"].items():
            if "uses" in job:
                continue
            small = {"cancelled": 2} | ({"commit": 2, "open": 10} if name == NAME else {})
            assert job["timeout-minutes"] == small.get(job_name, LONGEST), (name, job_name)


@pytest.mark.parametrize("name", sorted(CALLED.values()))
def test_a_suite_of_a_run_shares_no_group_with_another_start(name: str) -> None:
    """The run itself goes one at a time (above), so its suites never meet in their own group."""
    concurrency = load(name)["concurrency"]
    key = "${{ inputs.commit && 'heavy-results' || github.ref }}"
    assert concurrency == {
        "group": f"{name.removesuffix('.yml')}-{key}",
        "cancel-in-progress": "${{ !inputs.commit }}",
    }


def test_contributing_says_what_a_second_start_does_and_how_long_a_run_takes() -> None:
    text = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    assert "A running heavy run is never cancelled: a second start waits for its end, and a third start " in text
    assert "no job of a heavy suite has a time limit below the 360 minutes" in text
    assert f"At most {MOST_JOBS} hosted jobs of one run go at the same time" in text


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


def of_the_run(name: str, commit: str = "github.sha") -> str:
    """The name of a report's artifact: which attempt of the run and which commit it is of."""
    return f"{name}-attempt-${{{{ github.run_attempt }}}}-${{{{ inputs.commit || {commit} }}}}"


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


def test_every_job_that_runs_tests_uploads_its_report_also_after_a_failure() -> None:
    uploads = report_uploads()
    assert {name: file for name, (file, _job, _step) in uploads.items()} == {
        of_the_run("results-test-${{ matrix.shard }}"): "test.yml",
        of_the_run("results-test-timing"): "test.yml",
        of_the_run("results-runner-${{ matrix.shard }}"): "platform-runner.yml",
        of_the_run("results-runner-realhub-${{ matrix.part }}"): "platform-runner.yml",
        of_the_run("results-timing-${{ matrix.part }}"): "platform-runner.yml",
        of_the_run("results-guest-linux"): "platform-guest-linux.yml",
        of_the_run("results-linux-root"): "platform-guest-linux.yml",
        of_the_run("results-vitest"): "platform-web.yml",
        of_the_run("results-e2e-${{ matrix.shard }}"): "platform-web-e2e.yml",
        # by hand it tests a ref a person names, whose name may hold what an artifact's may not
        of_the_run("results-hub-volume", "'ref'"): "platform-hub-volume.yml",
    }
    for name, (_file, job, entry) in uploads.items():
        assert entry["if"] == "always()", name
        assert entry["with"]["if-no-files-found"] == "warn", name
        runs = "\n".join(f"{one.get('run')}\n{one.get('env')}" for one in job["steps"] if one.get("run"))
        if name.startswith("results-vitest-"):
            assert f"web/{job['env']['VITEST_RESULTS']}" == entry["with"]["path"]
        elif name.startswith("results-e2e-"):
            # where `web/e2e/shards/run.ts` writes it
            assert entry["with"]["path"] == "web/shard-out/report.json"
            assert "node e2e/shards/run.ts" in runs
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


def test_the_reports_are_those_of_the_attempt_that_fixed_the_commit() -> None:
    """A re-run of the failed jobs keeps the outputs of the passed job `commit`, so also its attempt."""
    jobs = load(NAME)["jobs"]
    assert jobs["commit"]["outputs"] == {
        "commit": "${{ steps.commit.outputs.commit }}",
        "attempt": "${{ github.run_attempt }}",
    }
    enter = jobs["enter"]
    assert enter["env"]["ATTEMPT"] == "${{ needs.commit.outputs.attempt }}"
    [download] = [one for one in enter["steps"] if str(one.get("uses")).startswith("actions/download-artifact@")]
    assert download["with"]["pattern"] == "results-*-attempt-${{ needs.commit.outputs.attempt }}-*"


@pytest.mark.parametrize("given", ["feature", "develop", "0" * 40, "$(touch x)"])
def test_a_commit_that_is_not_on_develop_is_refused(tmp_path: Path, origin: dict[str, str], given: str) -> None:
    done, output = fix_commit(tmp_path, origin.get(given, given))
    assert done.returncode == 1
    assert "::error::" in done.stdout
    assert output == ""
    assert not list((tmp_path / "work").glob("x"))


# --- the job `enter` ------------------------------------------------------------------------------------------------

FAKE_JOBS = """#!/bin/sh
printf '%s\\n' "$*" >> "$CALLS"
[ "$(wc -l < "$CALLS")" -gt "$FAILS" ] || exit 1
cat "$PAGES"
"""


def read_jobs(cwd: Path, pages: Any, fails: int = 0) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    needs_jq()
    (cwd / "pages").write_text(json.dumps(pages), encoding="utf-8")
    (cwd / "reports").mkdir()
    env = {
        "PATH": stand_in(cwd, "gh", FAKE_JOBS),
        "CALLS": str(cwd / "calls"),
        "FAILS": str(fails),
        "PAGES": str(cwd / "pages"),
        "REPORTS": str(cwd / "reports"),
        "RUNNER_TEMP": str(cwd),
        "GITHUB_REPOSITORY": "DFXswiss/agent",
        "GITHUB_RUN_ID": "7",
        "ATTEMPT": "2",
    }
    stand_in(cwd, "sleep", "#!/bin/sh\n")
    done = bash(step("enter", "The jobs of this run")["run"], cwd, env)
    return done, (cwd / "calls").read_text(encoding="utf-8").splitlines()


def job(name: str, conclusion: str) -> dict[str, str]:
    at = "2026-12-24T09:00:00Z"
    return {"name": name, "workflow_name": "", "started_at": at, "completed_at": at, "conclusion": conclusion}


PAGES = [
    {"total_count": 3, "jobs": [job("test / pytest", "success"), job("the tested commit", "success")]},
    {"total_count": 3, "jobs": [job("platform-runner / combine", "failure")]},
]


def test_the_jobs_are_read_in_small_pages_again_after_an_error_and_the_script_knows_them(tmp_path: Path) -> None:
    """With the real script: the file the step writes is a list of jobs to it, not a report of tests."""
    done, calls = read_jobs(tmp_path, PAGES, fails=2)
    assert done.returncode == 0, done.stderr
    [url] = {call.split()[-1] for call in calls}
    assert (len(calls), url) == (3, "repos/DFXswiss/agent/actions/runs/7/attempts/2/jobs?per_page=30")
    table = tmp_path / "table.csv"
    script = [sys.executable, str(ROOT / "scripts" / "last_test_results.py"), "--cores", "4", "--file", str(table)]
    entered = subprocess.run([*script, str(tmp_path / "reports" / "jobs.json")], capture_output=True, check=False)
    assert entered.returncode == 0, entered.stderr
    at = "2026-12-24T09:00:00Z"
    assert table.read_text(encoding="utf-8").splitlines() == [
        HEADER,
        f"job::platform-runner/combine,{at},0.000,4,fail",
        f"job::test/pytest,{at},0.000,4,pass",
    ]


@pytest.mark.parametrize(("pages", "fails"), [(PAGES, 9), (PAGES[:1], 0)])
def test_without_the_whole_list_of_jobs_the_reports_are_still_entered(tmp_path: Path, pages: Any, fails: int) -> None:
    done, calls = read_jobs(tmp_path, pages, fails)
    assert done.returncode == 0, done.stderr
    assert len(calls) == 4
    assert "::warning::the jobs of the run cannot be read" in done.stdout
    assert not list((tmp_path / "reports").iterdir())


FAKE_ENTRY = """import sys
arguments = sys.argv[1:]
with open("calls", "a") as calls:
    print(*arguments, file=calls)
if any("bad" in argument for argument in arguments):
    sys.exit("a report the script refuses")
"""
FAKE_CHECK = """import json, pathlib, sys
arguments = dict(zip(sys.argv[1::2], sys.argv[2::2]))
if "--list" in arguments:
    pathlib.Path(arguments["--list"]).write_text("named")
{before}
print({line!r}, "# Heavy results check", sep="\\n\\n")
if "--json" in arguments:
    pathlib.Path(arguments["--json"]).write_text(json.dumps({{"verdict": {verdict!r}, "message": {message!r}}}))
sys.exit({code})
"""
MESSAGE = "Heavy tests: 1 failed"


def fake_check(verdict: str = "failed", code: int = 1, line: str = MESSAGE, before: str = "") -> str:
    return FAKE_CHECK.format(verdict=verdict, code=code, line=line, before=before, message=MESSAGE)


def fake_scripts(cwd: Path, check: str) -> None:
    (cwd / "scripts").mkdir()
    (cwd / "scripts" / "last_test_results.py").write_text(FAKE_ENTRY, encoding="utf-8")
    (cwd / "scripts" / "heavy_results_check.py").write_text(check, encoding="utf-8")


def enter_reports(cwd: Path, reports: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
    """The step `Enter the reports` over empty files of these names, for the attempt 2 of the commit `SHA`."""
    folder, lists = cwd / "reports", cwd / "lists"
    for name in reports:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).touch()
    lists.mkdir()
    (lists / "legacy.txt").touch()
    env = {"RESULTS": RESULTS, "REPORTS": str(folder), "LISTS": str(lists), "RUNNER_TEMP": str(cwd)}
    return bash(step("enter", "Enter the reports")["run"], cwd, env | {"ATTEMPT": "2", "COMMIT": SHA})


def test_a_refused_report_holds_back_only_itself_and_no_older_result_stays(tmp_path: Path) -> None:
    end = f"-attempt-2-{SHA}"
    good = (
        "jobs.json",
        f"results-e2e-main-1{end}/report.json",
        f"results-test-1{end}/results.xml",
        f"results-vitest{end}/vitest-results.json",
    )
    fake_scripts(tmp_path, fake_check())
    file = tmp_path / RESULTS
    file.parent.mkdir(parents=True)
    launcher = "launcher/cmd::TestRuns,2026-12-01T00:00:00Z,0.1,4,pass"
    outside = "e2e/platform/specs/a.spec.ts > opens,2026-12-01T00:00:00Z,0.1,4,pass"
    older = "tests/test_a.py::test_b,2026-12-01T00:00:00Z,0.1,4,pass"
    file.write_text(f"{HEADER}\n{outside}\n{launcher}\n{older}\n", encoding="utf-8")
    done = enter_reports(tmp_path, (*good, f"results-bad{end}/results.xml", f"results-test-1{end}/other.json"))
    assert done.returncode == 0, done.stderr
    assert file.read_text(encoding="utf-8") == f"{HEADER}\n{outside}\n{launcher}\n"
    assert done.stdout.count("::warning::") == 1
    assert f"::warning::results-bad{end}/results.xml cannot be entered" in done.stdout
    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    # all at once, each one alone, then those the script takes; always with the lists and the tests of the source
    assert len(calls) == 1 + len(good) + 1 + 1
    named = f"/lists/legacy.txt {tmp_path / 'named.csv'}"
    assert all(call.startswith("--cores ") and call.endswith(named) for call in calls)
    entered = [word.removeprefix(f"{tmp_path / 'reports'}/") for word in calls[-1].split()[2:-2]]
    assert entered == sorted(good)
    assert not any("other.json" in call for call in calls)


@pytest.mark.parametrize("other", [f"-attempt-1-{SHA}", f"-attempt-2-{'f' * 40}", f"-attempt-12-{SHA}", ""])
def test_a_report_of_another_attempt_or_commit_is_never_entered(tmp_path: Path, other: str) -> None:
    fake_scripts(tmp_path, fake_check())
    (tmp_path / RESULTS).parent.mkdir(parents=True)
    (tmp_path / RESULTS).write_text(f"{HEADER}\n", encoding="utf-8")
    own = f"results-test-1-attempt-2-{SHA}/results.xml"
    done = enter_reports(tmp_path, (own, f"results-test-2{other}/results.xml"))
    assert done.returncode == 0, done.stderr
    assert f"::warning::results-test-2{other} is of another attempt or commit" in done.stdout
    [call] = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    assert own in call
    assert "results-test-2" not in call


FAKE_PYTHON = """#!/bin/sh
echo "a list of $*"
exit "$CODE"
"""


@pytest.mark.parametrize(("code", "ends"), [(0, 0), (2, 0), (1, 1), (4, 4)])
def test_a_test_file_that_does_not_load_leaves_the_other_tests_listed(tmp_path: Path, code: int, ends: int) -> None:
    """Exit code 2 of pytest is an error while collecting; any other failure is one of the job."""
    (tmp_path / "web").mkdir()
    stand_in(tmp_path, "npx", "#!/bin/sh\n")
    path = stand_in(tmp_path, "python", FAKE_PYTHON)
    env = {"PATH": path, "CODE": str(code), "LISTS": str(tmp_path / "lists"), "REPORTS": str(tmp_path / "reports")}
    done = bash(step("enter", "The lists of the tests")["run"], tmp_path, env)
    assert done.returncode == ends, done.stderr
    assert done.stdout.count("::warning::a test file of the list") == (3 if code == 2 else 0)
    if ends == 0:
        written = {path.name: path.read_text(encoding="utf-8") for path in (tmp_path / "lists").iterdir()}
        assert set(written) == {"legacy.txt", "platform.txt", "volume.txt"}
        assert all("--collect-only -q" in text for text in written.values())


CRASH = "if '--list' not in arguments: raise RuntimeError('Python ends with exit code 1')"


@pytest.mark.parametrize(
    ("check", "ends"),
    [
        (fake_check("passed", 0), 0),
        (fake_check(), 0),
        (fake_check("error", 2), 1),
        (fake_check(code=2), 1),
        (fake_check("passed", 1), 1),
        (fake_check(line="Traceback (most recent call last):"), 1),
        (fake_check(line=""), 1),
        ("import sys\nsys.exit(1)\n", 1),
        # the first call writes a verdict, the second one crashes
        (fake_check(before=CRASH), 1),
    ],
)
def test_a_red_verdict_is_a_result_but_a_check_without_a_verdict_is_not(tmp_path: Path, check: str, ends: int) -> None:
    needs_jq()
    fake_scripts(tmp_path, check)
    (tmp_path / RESULTS).parent.mkdir(parents=True)
    (tmp_path / RESULTS).write_text(f"{HEADER}\n", encoding="utf-8")
    summary = tmp_path / "summary"
    env = {"RESULTS": RESULTS, "RUNNER_TEMP": str(tmp_path), "GITHUB_STEP_SUMMARY": str(summary)}
    done = bash(step("enter", "Drop the rows")["run"], tmp_path, env)
    assert done.returncode == ends, done.stderr
    if ends:
        assert "::error::the heavy results check gave no verdict" in done.stdout
        assert not (tmp_path / "entered").exists()
        return
    assert (tmp_path / "calls").read_text(encoding="utf-8") == f"--prune {tmp_path / 'source.csv'}\n"
    assert summary.read_text(encoding="utf-8").startswith(f"{MESSAGE}\n")
    entered = {path.name: path.read_text(encoding="utf-8") for path in (tmp_path / "entered").iterdir()}
    assert entered == {"test-results.csv": f"{HEADER}\n", "verdict.txt": f"{MESSAGE}\n"}


# --- the job `open` -------------------------------------------------------------------------------------------------

FAKE_GH = """#!/bin/sh
printf '%s\\n' "$*" >> "$CALLS"
case "$*" in
  "pr create"*) echo https://github.com/DFXswiss/agent/pull/9 ;;
  *"/pulls?state=open"*) cat "$PULLS" ;;
  *DELETE*) exit "$DELETED" ;;
esac
"""
BOT = "github-actions[bot]"
RUN = "https://github.com/DFXswiss/agent/actions/runs/7"


def pull(number: int, head: str, title: str, login: str = BOT, repo: str = "DFXswiss/agent") -> dict[str, Any]:
    return {
        "number": number,
        "title": title,
        "user": {"login": login},
        "head": {"ref": head, "repo": {"full_name": repo}},
    }


def open_pull(cwd: Path, pulls: list[list[dict[str, Any]]], deleted: int = 0) -> subprocess.CompletedProcess[str]:
    needs_jq()
    (cwd / "entered").mkdir(exist_ok=True)
    if not (cwd / "entered" / "test-results.csv").exists():
        (cwd / "entered" / "test-results.csv").write_text(f"{HEADER}\n", encoding="utf-8")
    if not (cwd / "entered" / "verdict.txt").exists():
        (cwd / "entered" / "verdict.txt").write_text(f"{MESSAGE}\n", encoding="utf-8")
    (cwd / "pulls").write_text(json.dumps(pulls), encoding="utf-8")
    env = {
        "PATH": stand_in(cwd, "gh", FAKE_GH),
        "CALLS": str(cwd / "calls"),
        "PULLS": str(cwd / "pulls"),
        "DELETED": str(deleted),
        "COMMIT": SHA,
        "ATTEMPT": "1",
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


TITLE = f"{SHA[:8]} - Heavy test results of develop (run 7)"


def test_it_opens_one_draft_with_the_result_file_alone(tmp_path: Path) -> None:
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
    body = tmp_path / "body.md"
    head = "--base develop --head heavy-results/7-2"
    assert calls[2] == f"pr create --draft {head} --title {TITLE} --body-file {body}"
    assert len(calls) == 4
    text = body.read_text(encoding="utf-8")
    assert f"- Tested commit: {SHA}\n- Run: {RUN} (attempt 1)\n" in text
    assert f"- Verdict of the heavy results check: `{MESSAGE}`\n" in text


def test_its_title_and_text_keep_the_rule_of_every_pull_request(tmp_path: Path) -> None:
    """`github.merge` refuses a pull request whose title or text breaks the rule of `CONTRIBUTING.md`, and only the
    release pull requests are exempt from it (`pull_text.release_of`)."""
    done = open_pull(tmp_path, [[]])
    assert done.returncode == 0, done.stderr
    rule = text_rules.repo_rule((ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8"), "CONTRIBUTING.md")
    assert rule is not None
    assert rule.title_prefix
    assert rule.sections
    text = (tmp_path / "body.md").read_text(encoding="utf-8")
    assert text_rules.pull_request(TITLE, text, rule, markdown_only=False, release=False) == []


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
            pull(13, "heavy-results/6-1-more", ours),
            pull(14, "heavy-results/6-1", "0a1b2c3d - The heavy results run"),
        ],
        [pull(4, "heavy-results/3-1", "Heavy test results of develop 0a1b2c3d (run 3)")],
    ]
    done = open_pull(tmp_path, pulls, deleted)
    assert done.returncode == 0, done.stderr
    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()[4:]
    comment = "--comment Closed: https://github.com/DFXswiss/agent/pull/9 holds the results of a newer run."
    delete = "api -X DELETE repos/DFXswiss/agent/git/refs/heads"
    assert calls == [
        f"pr close 5 {comment}",
        f"{delete}/heavy-results/6-1",
        f"pr close 4 {comment}",
        f"{delete}/heavy-results/3-1",
    ]
    assert done.stdout.count("::warning::the branch") == 2 * deleted


ROW = "tests/test_a.py::test_b,2026-12-24T09:00:00Z,0.100,4,pass"
TOO_LARGE = 20_000_001


def hand_over(cwd: Path, name: str, content: bytes) -> None:
    (cwd / "entered").mkdir()
    (cwd / "entered" / name).write_bytes(content)


@pytest.mark.parametrize(
    ("content", "why"),
    [
        (b"something else\n", "its first line is not the header"),
        (b"", "its first line is not the header"),
        (f"{HEADER}\0\n{ROW}\n".encode(), "its first line is not the header"),
        (HEADER.encode() + b"\n" + b"a" * TOO_LARGE, "it is larger than 20 MB"),
        *(
            (f"{HEADER}\n{ROW}\n{row}".encode(), "a row has another form")
            for row in (
                "a,,,\n",
                "a,,,,,\n",
                ",,,,\n",
                "\n",
                "a,,,,skip\n",
                "a,,,,pass \n",
                "a,today,,,\n",
                "a,,fast,,\n",
                "a,,,many,\n",
                'a"b,,,,\n',
                '"a"b",,,,\n',
                "a\tb,,,,\n",
                "a\x1b[2Jb,,,,\n",
                "a\0b,,,,\n",
                "a\u0085b,,,,\n",
                "a,,,,pass\r\n",
                f"{HEADER}\n",
                # cut off in the middle of a row
                ROW,
            )
        ),
        (f"{HEADER}\n".encode() + b"a\xffb,,,,\n", "a row has another form"),
    ],
)
def test_a_file_that_is_no_result_file_opens_nothing(tmp_path: Path, content: bytes, why: str) -> None:
    hand_over(tmp_path, "test-results.csv", content)
    done = open_pull(tmp_path, [[]])
    assert done.returncode == 1
    assert done.stdout == f"::error::the job enter handed over no result file: {why}\n"
    assert not (tmp_path / "calls").exists()


def test_the_result_file_of_the_repository_and_every_form_of_a_row_are_taken(tmp_path: Path) -> None:
    rows = ["a,,,,", ROW, '"web/a.test.ts > ""é"", \U0001f600",,,,', "job::a/b,,,4,fail"]
    whole = (ROOT / RESULTS).read_text(encoding="utf-8") + "".join(f"{row}\n" for row in rows)
    hand_over(tmp_path, "test-results.csv", whole.encode())
    done = open_pull(tmp_path, [[]])
    assert done.returncode == 0, done.stdout + done.stderr
    written = json.loads((tmp_path / "commit.json").read_text(encoding="utf-8"))
    assert base64.b64decode(written["content"]).decode() == whole


@pytest.mark.parametrize(
    ("verdict", "shown"),
    [
        ("Heavy tests: 1 failed: test_a_b (2), c\nmore", "Heavy tests: 1 failed: test_a_b (2), c"),
        ("x` #12 @someone <b> [a](//b) **c** \\ é\x1b", "x 12 someone b a(//b) c  "),
        ("a" * 5000, "a" * 140),
        ("`#@\n", "none"),
        ("", "none"),
    ],
)
def test_the_verdict_reaches_the_text_as_plain_characters_in_bounds(tmp_path: Path, verdict: str, shown: str) -> None:
    hand_over(tmp_path, "verdict.txt", verdict.encode())
    done = open_pull(tmp_path, [[]])
    assert done.returncode == 0, done.stderr
    text = (tmp_path / "body.md").read_text(encoding="utf-8")
    assert f"- Verdict of the heavy results check: `{shown}`\n" in text
