"""scripts/review_hold.py and the triggers of the CI workflows (ADR-863, ADR-889): the heavy suites run only on an
explicit manual start, the label `ci` starts only the light checks, and every old gate copy stays held. The whole CI
start rule is enforced by test_ci_start_rule.py."""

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
"""The heavy suites: only `workflow_dispatch` starts them."""
FAST = ("platform-static.yml",)
"""The light check of the change that the label `ci` starts (besides the required platform-pr-check.yml)."""
GATE = (
    "github.event_name != 'pull_request' || !github.event.pull_request.draft || "
    "contains(github.event.pull_request.labels.*.name, 'ci')"
)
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
    assert triggers(name) == {"workflow_dispatch": None}
    jobs = workflow(name)["jobs"]
    assert not {"scope", "review-1", "docs"} & set(jobs)
    assert "review_hold" not in (WORKFLOWS / name).read_text(encoding="utf-8")


def test_the_guest_tests_start_only_through_a_manual_run() -> None:
    assert triggers("platform-guest-linux.yml") == {"workflow_call": None, "workflow_dispatch": None}
    job = workflow("platform-runner.yml")["jobs"]["guest-linux"]
    assert job["uses"] == "./.github/workflows/platform-guest-linux.yml"
    assert "with" not in job


def test_no_other_workflow_starts_a_heavy_suite() -> None:
    """Only the manual run of platform-runner.yml calls the guest tests; no workflow names a heavy suite in `uses`."""
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        for job_name, job in (workflow(path.name).get("jobs") or {}).items():
            uses = job.get("uses", "")
            if path.name == "platform-runner.yml" and job_name == "guest-linux":
                continue
            assert not any(heavy in uses for heavy in (*HEAVY, "platform-guest-linux.yml")), (path.name, job_name)


@pytest.mark.parametrize("name", [*FAST, REQUIRED])
def test_the_label_ci_starts_only_the_light_checks(name: str) -> None:
    pull = triggers(name)["pull_request"]
    # leaving draft starts nothing: the guard's own Ready would start a run and send the pull request back (ADR-889)
    assert pull["types"] == ["opened", "synchronize", "reopened", "labeled"]
    [job] = workflow(name)["jobs"].values()
    assert " ".join(job["if"].split()) == GATE
    # every label event of a non-draft pull request runs the light check again (no skipped suite can hide a red one,
    # ADR-889), so a label event has no group of its own
    assert (
        workflow(name)["concurrency"]["group"]
        == "${{ github.workflow }}-${{ github.event.pull_request.number || github.ref }}"
    )


def test_the_required_check_runs_for_every_pull_request_and_push() -> None:
    assert set(triggers(REQUIRED)) == {"pull_request", "push", "workflow_dispatch"}
    assert "branches" not in triggers(REQUIRED)["pull_request"]  # every base branch
    assert triggers(REQUIRED)["push"] == {"branches": ["develop", "staging", "main"]}
    assert list(workflow(REQUIRED)["jobs"]) == ["check"]
    config = json.loads((ROOT / ".github" / "pr-guard.json").read_text(encoding="utf-8"))
    lifecycle = config["lifecycle"]
    assert lifecycle["required_workflows"] == [f".github/workflows/{REQUIRED}"]
    assert lifecycle["required_checks"] == {f".github/workflows/{REQUIRED}": ["check"]}
    assert lifecycle.get("conditional_workflows", []) == []
    assert config["workflow_approval"]["workflows"] == [f".github/workflows/{name}" for name in (REQUIRED, *FAST)]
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
