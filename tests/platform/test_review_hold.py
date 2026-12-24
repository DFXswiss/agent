"""scripts/review_hold.py and the triggers of the CI workflows (ADR-863, ADR-889, ADR-902): the heavy suites run only on
an explicit manual start, also as the release suites a person starts on staging (ADR-1065 section 11), the light
checks start on a pull request only through the gate `ci after review 1` (no label starts them), and every old gate
copy stays held. The whole rule is enforced by test_ci_start_rule.py."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
SPEC = importlib.util.spec_from_file_location("review_hold", ROOT / "scripts" / "review_hold.py")
assert SPEC is not None
assert SPEC.loader is not None
hold = importlib.util.module_from_spec(SPEC)
sys.modules["review_hold"] = hold
SPEC.loader.exec_module(hold)

HEAVY = ("test.yml", "platform-runner.yml", "platform-web.yml", "platform-web-e2e.yml")
"""The heavy suites: only `workflow_dispatch` starts them, or a call of the release suites a person started."""
RELEASE_SUITES = "platform-release-suites.yml"
HEAVY_RESULTS = "heavy-results.yml"
"""The one caller of the heavy suites (ADR-1065 sections 9 and 11): started only by hand, and each call is skipped on
any branch other than staging."""
RELEASE_SUITES_CONDITION = "github.ref == 'refs/heads/staging'"
FAST = ("platform-static.yml",)
"""The second light check the gate dispatches after Review 1, required like platform-pr-check.yml (ADR-1921)."""
REQUIRED = "platform-pr-check.yml"
"""The required check of every pull request (.github/pr-guard.json)."""


def workflow(name: str) -> dict[Any, Any]:
    data: dict[Any, Any] = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    return data


def triggers(name: str) -> dict[str, Any]:
    on = workflow(name)[True]  # YAML 1.1 reads the key `on` as True
    return {on: None} if isinstance(on, str) else dict(on)


# --- the stub: every old gate copy is held ----------------------------------------------------------------------


def test_the_gate_with_output_holds_every_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    output = tmp_path / "output"
    output.write_text("before=1\n", encoding="utf-8")
    assert hold.main(["gate", "--output", str(output)]) == 0
    assert output.read_text(encoding="utf-8") == "before=1\nreleased=false\n"
    assert "heavy CI held" in capsys.readouterr().out


def test_the_gate_before_adr_823_holds_with_its_exit_code(capsys: pytest.CaptureFixture[str]) -> None:
    assert hold.main(["gate"]) == 1
    assert capsys.readouterr().out.startswith("::error title=review 1::")


def test_release_starts_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    assert hold.main(["release", "--dry-run"]) == 0
    assert capsys.readouterr().out.startswith("nothing to release")


def test_the_old_gate_copies_find_the_file_and_its_output_option() -> None:
    """The job `review 1` of an old copy runs the gate only when the file exists and names `--output`; without the file
    it would answer `released=true` and start the heavy jobs."""
    text = (ROOT / "scripts" / "review_hold.py").read_text(encoding="utf-8")
    assert "--output" in text


# --- the triggers of the workflows ----------------------------------------------------------------------------------


@pytest.mark.parametrize("name", HEAVY)
def test_a_heavy_suite_starts_only_by_hand(name: str) -> None:
    # by hand, or called by a workflow a person starts (test_no_other_workflow_starts_a_heavy_suite)
    assert set(triggers(name)) == {"workflow_dispatch", "workflow_call"}
    assert triggers(name)["workflow_dispatch"] is None
    jobs = workflow(name)["jobs"]
    assert not {"scope", "review-1", "docs"} & set(jobs)
    assert "review_hold" not in (WORKFLOWS / name).read_text(encoding="utf-8")


def test_the_guest_tests_start_only_through_a_manual_run() -> None:
    assert set(triggers("platform-guest-linux.yml")) == {"workflow_call", "workflow_dispatch"}
    assert triggers("platform-guest-linux.yml")["workflow_dispatch"] is None
    job = workflow("platform-runner.yml")["jobs"]["guest-linux"]
    assert job["uses"] == "./.github/workflows/platform-guest-linux.yml"
    assert job["with"] == {"commit": "${{ inputs.commit }}"}


def test_no_other_workflow_starts_a_heavy_suite() -> None:
    """Only platform-runner.yml calls the guest tests, and only the release suites - once each, on staging only - and
    `heavy-results.yml` (tests/platform/test_results_workflow.py) call a heavy suite, and both start only by hand
    (ADR-1065 section 11). No other workflow names a heavy suite in `uses`."""
    called = []
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        for job_name, job in (workflow(path.name).get("jobs") or {}).items():
            uses = job.get("uses", "")
            if path.name == "platform-runner.yml" and job_name == "guest-linux":
                continue
            if path.name == HEAVY_RESULTS:
                continue
            if path.name == RELEASE_SUITES and "uses" in job:
                assert job["if"] == RELEASE_SUITES_CONDITION, (path.name, job_name)
                assert "with" not in job, (path.name, job_name)
                assert "secrets" not in job, (path.name, job_name)
                called.append(uses)
                continue
            # by the called file name, without a ref (`owner/repo/.github/workflows/x.yml@v1`): the canceller's links
            # (ci-cancel-<suite>.yml) only hold a suite's group
            called_file = uses.split("@", 1)[0].rsplit("/", 1)[-1]
            assert called_file not in (*HEAVY, "platform-guest-linux.yml"), (path.name, job_name)
    assert sorted(called) == sorted(f"./.github/workflows/{name}" for name in HEAVY)
    assert triggers(RELEASE_SUITES) == {"workflow_dispatch": None}
    assert set(triggers(HEAVY_RESULTS)) == {"workflow_dispatch"}


@pytest.mark.parametrize("name", [*FAST, REQUIRED])
def test_a_light_check_has_no_pull_request_trigger_of_an_ordinary_pull_request(name: str) -> None:
    """ADR-902, ADR-957: no label and no event of a pull request starts it, a release pull request's included (it takes
    the result of its head's push run); only a push to develop, staging or main and the gate's dispatch with the head
    do, and for both required checks the merge queue of develop, which a pull request enters only at its merge, after
    both reviews (ADR-1458, ADR-1921)."""
    on = triggers(name)
    assert set(on) == {"push", "workflow_dispatch", "merge_group"}
    assert on["push"]["branches"] == ["develop", "staging", "main"]
    assert on["workflow_dispatch"]["inputs"]["head"]["required"] is True
    assert on["merge_group"] == {"types": ["checks_requested"], "branches": ["develop"]}
    # every job (in platform-pr-check its three parts and the job `check` after them): the first step runs for every
    # event of the job and compares event, branch and head in bash, with case
    for job in workflow(name)["jobs"].values():
        assert job["steps"][0]["if"] == (
            "github.event_name == 'workflow_dispatch' || github.event_name == 'push' "
            "|| github.event_name == 'merge_group'"
        )
        assert '[ "$HEAD_INPUT" != "$BRANCH_TIP" ]' in job["steps"][0]["run"]
        assert "labels" not in job["if"]
    assert workflow(name)["concurrency"]["group"] == f"{workflow(name)['name']}-${{{{ github.ref }}}}"


def test_the_required_check_runs_for_every_reviewed_pull_request_and_push() -> None:
    # a release pull request's `check` is the push run's of its head commit (ADR-957); the merge queue of develop
    # checks a reviewed pull request once more on its merge result (ADR-1458)
    assert set(triggers(REQUIRED)) == {"push", "workflow_dispatch", "merge_group"}
    assert triggers(REQUIRED)["push"] == {"branches": ["develop", "staging", "main"]}
    # its three parts run on runners of their own; the job `check` after them is the one required check (ADR-1998,
    # amendment of 2026-12-24)
    assert list(workflow(REQUIRED)["jobs"]) == ["platform", "web", "build", "check"]
    gate = (WORKFLOWS / "ci-after-review-1.yml").read_text(encoding="utf-8")
    for name in (REQUIRED, *FAST):  # dispatched for every pull request, whatever it changes (ADR-1921)
        assert f'"{name}": None' in gate
    config = json.loads((ROOT / ".github" / "pr-guard.json").read_text(encoding="utf-8"))
    lifecycle = config["lifecycle"]
    assert lifecycle["required_workflows"] == [f".github/workflows/{name}" for name in (REQUIRED, *FAST)]
    assert lifecycle["required_checks"] == {
        f".github/workflows/{REQUIRED}": ["check"],
        **{f".github/workflows/{name}": [name.removeprefix("platform-").removesuffix(".yml")] for name in FAST},
    }
    assert lifecycle.get("conditional_workflows", []) == []
    assert config["workflow_approval"]["workflows"] == [f".github/workflows/{name}" for name in (REQUIRED, *FAST)]
    # the canceller of the heavy suites (ci-cancel.yml, ignored by the lifecycle) names them; nothing else does
    ignored = lifecycle.pop("ignored_workflows")
    assert all(name.startswith((".github/workflows/a38-", ".github/workflows/ci-")) for name in ignored)
    named = json.dumps(config)
    assert not any(heavy in named for heavy in HEAVY)


def test_no_label_signal_or_release_workflow_is_left() -> None:
    assert not (WORKFLOWS / "platform-review-hold.yml").exists()
    assert not (WORKFLOWS / "platform-ci-signal.yml").exists()
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        on = triggers(path.name)
        pull = on.get("pull_request") or {}
        if "labeled" in (pull.get("types") or []):
            assert path.name in (*FAST, REQUIRED), path.name
