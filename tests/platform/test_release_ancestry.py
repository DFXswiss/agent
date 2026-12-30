"""The release ancestry check (scripts/release-ancestry.sh) and the two workflows that run it:
platform-release-source.yml on every release pull request and auto-release-pr.yaml before it opens or keeps one. GitHub
judges a pull request against one merge base; with two it may report a conflict for content that merges cleanly
(DFXswiss/app#1854)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
SCRIPT_CALL = 'bash scripts/release-ancestry.sh "$BASE_REF" "origin/${BASE_REF}" "$HEAD_SHA"'
LOOP_CALL = 'if ! bash "$RUNNER_TEMP/release-ancestry.sh" "$base" "origin/$base" "origin/$head"; then'


def steps(name: str) -> list[dict[str, Any]]:
    data: dict[Any, Any] = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    (job,) = data["jobs"].values()
    result: list[dict[str, Any]] = job["steps"]
    return result


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_every_case_of_the_behaviour_test_passes() -> None:
    """The cases of scripts/release-ancestry.test.sh: a normal release history, the criss-cross of app#1854 and its
    repair, a commit made directly on main, a squash release, an octopus merge, a develop -> staging criss-cross,
    unrelated histories and wrong arguments, each in a fresh repository."""
    done = subprocess.run(
        ["bash", str(ROOT / "scripts" / "release-ancestry.test.sh")],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "release-ancestry: all cases passed" in done.stdout


def test_the_release_source_check_runs_the_script_after_the_check_of_the_facts() -> None:
    """The head is checked out only after the check of the pull request's facts passed, so only develop or staging of
    this repository opened by the automation is checked out, at the commit that check judged (the event's head, or the
    dispatched commit); the ancestry step takes the base the first step checked and reads it fresh,
    and only the status of a dispatched run follows it. A replaced or merged head is only shown as not judged:
    neither the checkout nor the script runs for it."""
    first, not_judged, checked_out, ancestry, *rest = steps("platform-release-source.yml")
    assert first["name"] == "The head is the branch before the base on the release path"
    assert not_judged["name"] == "Show the replaced or merged head as not judged"
    assert checked_out["uses"].startswith("actions/checkout@")
    assert ancestry["name"] == "The head has one merge base with the base branch"
    assert [step["name"] for step in rest] == ["Report the result of the dispatched run as a commit status"]
    assert "if" not in first
    judged = "steps.source.outputs.outdated != 'yes' && steps.source.outputs.merged != 'yes'"
    assert checked_out["if"] == ancestry["if"] == judged
    checkout = checked_out["with"]
    assert checkout["ref"] == "${{ github.event.pull_request.head.sha || github.sha }}"
    assert ancestry["env"]["BASE_REF"] == "${{ steps.source.outputs.base }}"
    assert checkout["fetch-depth"] == 0
    assert checkout["persist-credentials"] is False
    # commits only, and of the head's files only the script: the whole tree with its blobs took 27 s of the job's
    # 60 s and once more than 58 s, which cancelled the dispatched run and left the release head red (run 52532924054)
    assert checkout["filter"] == "tree:0"
    assert checkout["sparse-checkout"] == "scripts/release-ancestry.sh"
    assert checkout["sparse-checkout-cone-mode"] is False
    run = ancestry["run"]
    assert 'git fetch --quiet origin "+refs/heads/${BASE_REF}:refs/remotes/origin/${BASE_REF}"' in run
    assert SCRIPT_CALL in run
    assert "continue-on-error" not in (WORKFLOWS / "platform-release-source.yml").read_text(encoding="utf-8")


def test_the_release_automation_fails_loudly_when_the_check_fails() -> None:
    """The check runs for each pair before the open release pull request is kept and before a new one is created, and a
    failure fails the run after the other pair."""
    (step,) = [s for s in steps("auto-release-pr.yaml") if s.get("name") == "Open the missing release pull requests"]
    run: str = step["run"]
    check = run.index(LOOP_CALL)
    assert check < run.index("the release pull request is open")
    assert check < run.index("gh pr create")
    assert 'failed="$failed $head->$base"' in run
    tail = run[run.rindex("done") :]
    assert 'if [ -n "$failed" ]; then' in tail
    assert "exit 1" in tail
