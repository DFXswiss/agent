"""`due-tests.yml`: exactly the heavy test runs a branch touches, one after the other on one hosted runner, started by a
person (ADR-2968), and only on the head branch of an open pull request (ADR-3794).

These tests hold its preparation to the workflows of the suites and run the scripts of its steps under bash with a
stand-in for `scripts/due_tests.py`, whose own tests are in `test_due_tests.py`. What only a run on GitHub shows is not
tested here: the installations, the databases and the artifact.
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
DEFINITION = json.loads((ROOT / "tests" / "platform" / "heavy-suites.json").read_text(encoding="utf-8"))
SUITES = {suite["name"]: suite["workflow"] for suite in DEFINITION["suites"]}
ONE, TWO, THREE = "hub/one", "runner/two: slots, sizing", "web/three"
LINE = '{"schema": "heavy-run/v1", "test": "%s", "duration_seconds": "1.500", "result": "%s"}'
STAND_IN = """import sys
assert sys.argv[1] == "run"
for name in sys.argv[2:]:
    print("output of the tests of", name, file=sys.stderr)
    if name == "hub/one":
        print('%s')
    elif name.startswith("runner/"):
        print(f"{name}: no result, the program x is missing", file=sys.stderr)
    else:
        break
sys.exit(2)
""" % (LINE % (ONE, "pass"))


def load(name: str) -> dict[Any, Any]:
    data: dict[Any, Any] = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    return data


JOB: dict[str, Any] = load("due-tests.yml")["jobs"]["due-tests"]
STEPS: list[dict[str, Any]] = JOB["steps"]


def step(start: str) -> dict[str, Any]:
    """The one step whose name starts with `start`."""
    [found] = [step for step in STEPS if str(step.get("name") or "").startswith(start)]
    return found


def text(steps: list[dict[str, Any]]) -> str:
    return "\n".join(str(step.get("run") or "") for step in steps)


def prepared(suite: str) -> str:
    """The commands of the steps that run for the runs of `suite`."""
    conditions = [(str(step.get("if") or ""), step) for step in STEPS]
    return text([step for condition, step in conditions if "suites" not in condition or f"'{suite}'" in condition])


def of_suite(suite: str) -> list[dict[str, Any]]:
    """The jobs of the workflow of `suite`."""
    return list(load(SUITES[suite])["jobs"].values())


def test_it_holds_no_right_to_write_and_posts_nothing() -> None:
    data = load("due-tests.yml")
    assert data["permissions"] == {"contents": "read", "pull-requests": "read"}
    assert list(data["jobs"]) == ["due-tests"]
    assert "permissions" not in JOB
    # the token reaches the first step alone, which runs before any code of the branch is there
    assert STEPS[0]["env"] == {"GH_TOKEN": "${{ github.token }}", "LEADS": ""}
    rest = yaml.safe_dump({**data, "jobs": {"due-tests": {**JOB, "steps": STEPS[1:]}}})
    assert not re.search(r"secrets\.|github\.token|GH_TOKEN|git push|gh api", rest)
    # what a person or the branch names reaches a script only through its environment
    assert "${{" not in text(STEPS)


def test_the_conditions_name_every_suite_and_no_other() -> None:
    named = set(re.findall(r"suites\), '([^']+)'", " ".join(str(step.get("if") or "") for step in STEPS)))
    assert named == set(SUITES)


@pytest.mark.parametrize("suite", SUITES)
def test_it_prepares_what_the_workflow_of_the_suite_prepares(suite: str) -> None:
    own, here = text([step for job in of_suite(suite) for step in job.get("steps") or []]), prepared(suite)
    for extras in re.findall(r'pip install (?:-q )?-e "\.\[([^\]]*)\]"', own):
        [ours] = re.findall(r'pip install -e "\.\[([^\]]*)\]"', here)
        assert set(extras.split(",")) <= set(ours.split(","))
    for packages in re.findall(r"--no-install-recommends (.*)", own):
        [ours] = re.findall(r"--no-install-recommends (.*)", here)
        assert set(packages.split()) <= set(ours.split())
    for command in (
        "npm ci --prefix contracts",
        "find /usr/lib/postgresql -mindepth 2",
        "python -m playwright install --with-deps chromium",
        "npx playwright install --with-deps chromium",
        "pip install --no-index --no-deps .opaque-wheel/agent_opaque-*.whl",
        "packages.microsoft.com",
    ):
        assert command not in own or command in here, command
    if suite.startswith("platform-web"):
        assert "npm ci" in own
        assert "npm ci --prefix web" in here


@pytest.mark.parametrize("suite", SUITES)
def test_the_databases_are_the_ones_of_the_suite(suite: str) -> None:
    """The addresses and the image of the workflow, and a server behind each address a run of the suite needs."""
    here = prepared(suite)
    for job in of_suite(suite):
        env = job.get("env") or {}
        for name in ("AGENT_TEST_PG", "AGENT_CORE_TEST_POSTGRES", "A38_TEST_DOCKER", "AGENT_HUB_TEST_POSTGRES"):
            assert name not in env or env[name] == JOB["env"][name]
        images = {service["image"] for service in (job.get("services") or {}).values()}
        assert images <= {"postgres:16"}
    needs = {need for kind in DEFINITION["kinds"] if kind["suite"] == suite for need in kind["needs"]}
    assert ("port=55432" in here) == ("AGENT_HUB_TEST_POSTGRES" in needs)
    assert ("for port in 5432 5433" in here) == ("AGENT_TEST_PG" in needs)
    assert {need for need in needs if need.isupper()} <= set(JOB["env"])


def test_a_vm_of_a_measuring_run_has_the_same_environment() -> None:
    """`scripts/measuring_setup.sh` prepares the same runs without this workflow (ADR-2852)."""
    setup = (ROOT / "scripts/measuring_setup.sh").read_text("utf-8")
    given = set(re.findall(r"^ *echo \"export (\w+)=", setup, re.MULTILINE))
    assert set(JOB["env"]) <= given
    assert "PYTHONPATH=deploy/monitoring" in setup
    assert JOB["env"]["PYTHONPATH"] == "deploy/monitoring"
    assert "refs/remotes/origin/develop" in setup
    assert "useradd --create-home --shell /bin/bash --groups docker measuring" in setup
    lists = json.loads((ROOT / ".agent/measuring.json").read_text("utf-8"))["lists"]
    assert "runuser -u measuring -- python3" in lists["test-results"]["run"]  # no root, as here


def test_its_actions_are_the_pinned_ones_of_the_other_workflows() -> None:
    known = {
        step.get("uses")
        for name in (*SUITES.values(), "heavy-results.yml")
        for job in load(name)["jobs"].values()
        for step in job.get("steps") or []
    }
    assert {step["uses"] for step in STEPS if "uses" in step} <= known


def test_the_runs_end_before_the_job_and_their_lines_are_always_published() -> None:
    assert JOB["timeout-minutes"] == 360
    assert step("Run them")["timeout-minutes"] == 330
    published = STEPS[STEPS.index(step("Run them")) + 1 :]
    assert len(published) == 2
    assert {step["if"] for step in published} == {"always() && steps.select.outcome == 'success'"}
    assert published[1]["with"]["path"] == "${{ runner.temp }}/due-tests.jsonl"


def bash(start: str, tmp_path: Path, **env: str) -> subprocess.CompletedProcess[str]:
    """The script of a step as GitHub starts it (`bash -e`)."""
    full = {
        "PATH": os.environ["PATH"],
        "RUNNER_TEMP": str(tmp_path / "temp"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
        "GITHUB_REF_NAME": "fix/a",
        "GITHUB_SHA": "0" * 40,
        **env,
    }
    script = step(start)["run"]
    command = ["bash", "-e", "-c", script]
    return subprocess.run(command, cwd=tmp_path, env=full, capture_output=True, text=True, check=False)


REFUSE = "Refuse a branch"
REPOSITORY = "DFXswiss/agent"
HEAD = {"ref": "fix/a", "repo": {"full_name": REPOSITORY}}


def refuses(tmp_path: Path, answer: str, fails: int = 0, **env: str) -> subprocess.CompletedProcess[str]:
    """The first step against a stand-in for `gh`, which filters `answer` with the step's own `--jq` as `gh` does,
    after `fails` questions without an answer."""
    tools = tmp_path / "tools"
    tools.mkdir()
    (tmp_path / "answer").write_text(answer, encoding="utf-8")
    (tools / "gh").write_text(
        '#!/bin/bash\nprintf "%s\\n" "$@" > asked\necho >> count\n'
        '[ "$(wc -l < count)" -gt "$STAND_IN_FAILS" ] || exit 1\n'
        'while [ "$1" != --jq ]; do shift; done\njq -r "$2" answer\n',
        encoding="utf-8",
    )
    (tools / "sleep").write_text("#!/bin/bash\n", encoding="utf-8")
    for tool in ("gh", "sleep"):
        (tools / tool).chmod(0o755)
    full = {
        "PATH": f"{tools}:{os.environ['PATH']}",
        "GH_TOKEN": "none",
        "GITHUB_REF": "refs/heads/fix/a",
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_REPOSITORY_OWNER": "DFXswiss",
        "GITHUB_WORKFLOW": "due-tests",
        "LEADS": "",
        "STAND_IN_FAILS": str(fails),
        **env,
    }
    return bash(REFUSE, tmp_path, **full)


def pull(**changed: Any) -> str:
    return json.dumps([{"number": 3588, "state": "open", "head": HEAD, **changed}])


def test_the_branch_of_an_open_pull_request_is_let_through(tmp_path: Path) -> None:
    done = refuses(tmp_path, pull())
    assert (done.returncode, done.stdout) == (0, "Open pull request: 3588\n"), done.stderr
    asked = (tmp_path / "asked").read_text(encoding="utf-8")
    assert asked.startswith(
        "api\n--method\nGET\nrepos/DFXswiss/agent/pulls\n-f\nstate=open\n-f\nhead=DFXswiss:fix/a\n--jq\n"
    )


def test_a_question_without_an_answer_is_asked_again(tmp_path: Path) -> None:
    done = refuses(tmp_path, pull(), fails=2)
    assert (done.returncode, done.stdout) == (0, "Open pull request: 3588\n"), done.stderr


@pytest.mark.parametrize("lead", ["develop", "staging", "main"])
def test_a_suite_starts_on_a_long_lived_branch_without_a_pull_request_and_due_tests_does_not(
    lead: str, tmp_path: Path
) -> None:
    """The one script of every heavy workflow (`dispatch_status.BRANCH_RUN`); only the names in `LEADS` differ."""
    ref = {"GITHUB_REF": f"refs/heads/{lead}", "GITHUB_REF_NAME": lead}
    (tmp_path / "suite").mkdir()
    done = refuses(tmp_path / "suite", "[]", 0, LEADS=ds.LEADS, **ref)
    assert done.returncode == 0, done.stdout
    assert not (tmp_path / "suite" / "asked").exists()  # nothing is asked
    (tmp_path / "due").mkdir()
    assert refuses(tmp_path / "due", "[]", 0, **ref).returncode == 1
    # a branch or a tag whose name only holds one of them is none of them
    for number, other in enumerate((f"refs/heads/{lead}-x", f"refs/tags/{lead}")):
        folder = tmp_path / f"other{number}"
        folder.mkdir()
        name = other.split("/", 2)[2]
        assert refuses(folder, "[]", LEADS=ds.LEADS, GITHUB_REF=other, GITHUB_REF_NAME=name).returncode == 1


def test_one_branch_may_be_the_head_of_two_pull_requests(tmp_path: Path) -> None:
    two = json.dumps([*json.loads(pull()), *json.loads(pull(number=3589))])
    done = refuses(tmp_path, two)
    assert (done.returncode, done.stdout) == (0, "Open pull request: 3588, 3589\n"), done.stderr


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param("[]", id="no pull request"),
        pytest.param(pull(state="closed"), id="a closed one"),
        pytest.param(pull(head={**HEAD, "ref": "fix/a-helper"}), id="another branch"),
        pytest.param(pull(head={**HEAD, "ref": "Fix/a"}), id="another case"),
        pytest.param(pull(head={**HEAD, "repo": {"full_name": "someone/agent"}}), id="the branch of a fork"),
        pytest.param(pull(head={**HEAD, "repo": None}), id="a deleted fork"),
        pytest.param("", id="an empty answer"),
        pytest.param('{"message": "Not Found"}', id="no list"),
        pytest.param("<html>", id="no JSON"),
    ],
)
def test_every_other_branch_is_refused(answer: str, tmp_path: Path) -> None:
    """A run on a helper branch is on no head of a pull request, so nobody would see it there (ADR-3794)."""
    done = refuses(tmp_path, answer)
    assert done.returncode == 1
    assert done.stdout.startswith("::error::")
    assert "Start due-tests on the branch of the pull request itself (ADR-3794)." in done.stdout


def test_a_failed_question_and_a_tag_are_refused(tmp_path: Path) -> None:
    (tmp_path / "one").mkdir()
    done = refuses(tmp_path / "one", pull(), fails=3)
    assert (done.returncode, done.stdout.partition(" did not say")[0]) == (1, "::error::GitHub")
    for number, ref in enumerate(("refs/tags/fix/a", "refs/pull/3588/merge", "")):
        folder = tmp_path / f"ref{number}"
        folder.mkdir()
        done = refuses(folder, pull(), GITHUB_REF=ref)
        assert (done.returncode, done.stdout.partition(" is no branch")[0]) == (1, f"::error::{ref}")
        assert not (folder / "asked").exists()


def test_the_refusal_comes_before_everything_else() -> None:
    """The first step, without a condition, and nothing that lets the job go on after it."""
    first = STEPS[0]
    assert first == step(REFUSE)
    assert set(first) == {"name", "env", "run"}
    assert not {"continue-on-error", "defaults", "if", "container"} & set(JOB)
    assert "defaults" not in load("due-tests.yml")
    after = {str(step.get("if") or "") for step in STEPS[1:]}
    # a later step runs after a failed one only behind the step `select`, which a refused run never reaches
    assert all("steps.select.outcome == 'success'" in condition for condition in after if "always()" in condition)
    assert not any(word in condition for condition in after for word in ("failure()", "cancelled()"))


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    (tmp_path / "temp").mkdir()
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "due_tests.py").write_text(STAND_IN, encoding="utf-8")
    return tmp_path


def test_a_run_without_a_result_is_named_and_the_lines_of_the_others_are_published(checkout: Path) -> None:
    runs = json.dumps([ONE, TWO, THREE])
    done = bash("Run them", checkout, RUNS=runs)
    assert done.returncode == 2  # the exit code of the script, through the pipe
    assert f"output of the tests of {TWO}" in done.stdout
    line = LINE % (ONE, "pass")
    assert (checkout / "temp" / "due-tests.jsonl").read_text(encoding="utf-8") == f"{line}\n"
    published = bash("Publish", checkout, RUNS=runs)
    assert published.returncode == 0, published.stderr
    summary = (checkout / "summary.md").read_text(encoding="utf-8")
    assert published.stdout == summary
    assert summary.splitlines() == [
        f"### Heavy test runs of `fix/a` at `{'0' * 40}`",
        "",
        f"- {ONE}: pass in 1.500 s",
        f"- {TWO}: no result, the program x is missing",
        f"- {THREE}: no result, it did not finish",
        "",
        "Enter these lines (also in the artifact `due-tests`) with `python3 scripts/due_tests.py enter`:",
        "",
        "```json",
        line,
        "```",
    ]


def test_a_branch_that_touches_no_run_says_so(checkout: Path) -> None:
    done = bash("Publish", checkout, RUNS="[]")
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines()[2:] == ["The branch touches no heavy test run."]


def test_the_input_reaches_the_selection_as_one_word(checkout: Path) -> None:
    source = 'import json, sys\nprint("runs=" + json.dumps(sys.argv[1:]))\n'
    (checkout / "scripts" / "due_tests.py").write_text(source, encoding="utf-8")
    named = f"{TWO}; $(touch hit) `touch hit`"
    done = bash("The runs to start", checkout, RUNS=named, GITHUB_OUTPUT=str(checkout / "output"))
    assert done.returncode == 0, done.stderr
    expected = ["select", "--base", "origin/develop", "--runs", named]
    assert (checkout / "output").read_text(encoding="utf-8") == f"runs={json.dumps(expected)}\n"
    assert not (checkout / "hit").exists()
