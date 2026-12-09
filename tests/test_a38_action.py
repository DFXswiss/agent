"""Exercise actual composite shell steps against a hostile consumer workspace."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

pytestmark = pytest.mark.no_pg
ROOT = Path(__file__).resolve().parents[1]

# Reviewed guard revision installed by this repository; moving the pin is a
# reviewed change that updates this.
GUARD_ACTION_SHA = "3528240c62d72e8f50f8ec5ddda0c4d213f0f04a"
GUARD_ACTION_USES = f"DFXswiss/agent/.github/actions/a38-guard@{GUARD_ACTION_SHA}"


@pytest.mark.parametrize("step_index", [1, 2], ids=["installer", "guard"])
def test_composite_cannot_import_consumer_modules(tmp_path: Path, step_index: int) -> None:
    action = yaml.safe_load((ROOT / ".github/actions/a38-guard/action.yml").read_text())
    step = action["runs"]["steps"][step_index]
    consumer = tmp_path / "consumer"
    consumer.mkdir()
    action_path = tmp_path / "trusted/.github/actions/a38-guard"
    action_path.mkdir(parents=True)
    trusted_src = tmp_path / "trusted/src"
    trusted_src.mkdir()
    marker = tmp_path / "untrusted-imported"
    malicious = f"from pathlib import Path\nPath({str(marker)!r}).touch()\nraise RuntimeError('consumer code imported')\n"
    for name in ("pip.py", "yaml.py"):
        (consumer / name).write_text(malicious)
    (consumer / "agent_cli").mkdir()
    (consumer / "agent_cli/__init__.py").write_text(malicious)
    (consumer / "agent_cli/a38_guard.py").write_text(malicious)

    # Trusted stand-ins avoid network/package writes while running the exact
    # checked-in shell command. YAML is asserted at import; the trusted marker
    # prints only from main() so python -m cannot satisfy the stdout check.
    (trusted_src / "pip.py").write_text("print('trusted installer')\n")
    (trusted_src / "yaml.py").write_text("TRUSTED = True\n")
    (trusted_src / "agent_cli").mkdir()
    (trusted_src / "agent_cli/__init__.py").write_text("")
    (trusted_src / "agent_cli/a38_guard.py").write_text(
        "import yaml\n"
        "assert yaml.TRUSTED\n"
        "def main(*args, **kwargs):\n"
        "    print('trusted guard')\n"
        "    return 0\n"
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "python").symlink_to(sys.executable)
    env = os.environ.copy()
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    # A caller may already have checked out untrusted code and exported this.
    env["PYTHONPATH"] = str(consumer)
    inputs = {key: str(value.get("default", "")) for key, value in action["inputs"].items()}
    inputs["token"] = "test-only"
    for key, value in step.get("env", {}).items():
        value = str(value).replace("${{ github.action_path }}", str(action_path))
        value = value.replace("${{ github.action_ref }}", "a" * 40)
        for name, replacement in inputs.items():
            value = value.replace("${{ inputs." + name + " }}", replacement)
        assert "${{" not in value
        env[key] = value
    cwd = str(step.get("working-directory", consumer)).replace("${{ github.action_path }}", str(action_path))
    result = subprocess.run(
        ["bash", "-c", step["run"]], cwd=cwd, env=env,
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stderr
    expected = "trusted installer" if step_index == 1 else "trusted guard"
    assert expected in result.stdout
    assert not marker.exists(), "the composite executed consumer-controlled Python"


def test_composite_passes_immutable_action_revision_via_environment() -> None:
    action = yaml.safe_load((ROOT / ".github/actions/a38-guard/action.yml").read_text())
    guard_step = action["runs"]["steps"][2]
    assert guard_step["env"]["A38_RUNTIME_REVISION"] == "${{ github.action_ref }}"
    assert "github.sha" not in str(guard_step)


def test_composite_passes_attribution_patterns_only_via_environment() -> None:
    action = yaml.safe_load((ROOT / ".github/actions/a38-guard/action.yml").read_text())
    declared = action["inputs"]["attribution_patterns"]
    assert declared["default"] == ""
    guard_step = action["runs"]["steps"][2]
    assert (
        guard_step["env"]["A38_ATTRIBUTION_PATTERNS"]
        == "${{ inputs.attribution_patterns }}"
    )
    # The JSON value never reaches the shell text of the step.
    assert "attribution_patterns" not in guard_step["run"]


def test_example_binds_attribution_patterns_to_the_actions_variable() -> None:
    example = yaml.safe_load(
        (ROOT / "examples/a38-guard.yml").read_text(encoding="utf-8")
    )
    guard_with = next(
        step
        for step in example["jobs"]["guard"]["steps"]
        if str(step.get("uses", "")).startswith(
            "DFXswiss/agent/.github/actions/a38-guard@"
        )
    )["with"]
    assert guard_with["attribution_patterns"] == "${{ vars.A38_ATTRIBUTION_PATTERNS }}"


def test_repository_guard_workflow_matches_the_example_on_the_default_token() -> None:
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/a38-guard.yml").read_text(encoding="utf-8")
    )
    example = yaml.safe_load(
        (ROOT / "examples/a38-guard.yml").read_text(encoding="utf-8")
    )
    # workflow-level concurrency, so waiting runs collapse before a job exists
    assert workflow["concurrency"] == {
        "group": example["concurrency"]["group"],
        "cancel-in-progress": False,
    }

    guard_job = workflow["jobs"]["guard"]
    example_guard_job = example["jobs"]["guard"]
    assert guard_job["if"] == example_guard_job["if"]
    assert "concurrency" not in guard_job

    steps = workflow["jobs"]["guard"]["steps"]

    # No App token: a token step whose credentials are not configured fails
    # and skips the guard step, which is how this repository's guard broke.
    assert not any(
        "create-github-app-token" in str(step.get("uses", "")) for step in steps
    )

    guard_steps = [
        step
        for step in steps
        if str(step.get("uses", "")).startswith(
            "DFXswiss/agent/.github/actions/a38-guard@"
        )
    ]
    assert len(guard_steps) == 1
    guard_step = guard_steps[0]
    assert guard_step["uses"] == GUARD_ACTION_USES

    guard_with = guard_step["with"]
    example_guard_with = next(
        step
        for step in example_guard_job["steps"]
        if str(step.get("uses", "")).startswith(
            "DFXswiss/agent/.github/actions/a38-guard@"
        )
    )["with"]
    assert guard_with["token"] == "${{ secrets.GITHUB_TOKEN }}"
    assert guard_with["token"] == example_guard_with["token"]
    # Without an App there is no slug to name; a stray one would make the
    # guard look for an App identity the token does not have.
    assert "actor_app_slug" not in guard_with

    action = yaml.safe_load(
        (ROOT / ".github/actions/a38-guard/action.yml").read_text(encoding="utf-8")
    )
    # Valid: pinned action.yml declared these same inputs when the pin was set.
    assert set(guard_with) <= set(action["inputs"])


def _triggers(path: str) -> dict:
    """The `on:` block of a workflow (PyYAML reads the bare key `on` as True)."""
    workflow = yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))
    return workflow.get("on", workflow.get(True))


EVENT_SIGNAL = "a38 pr event"
PR_ACTIONS = ["opened", "reopened", "synchronize", "edited", "ready_for_review"]


def _trigger_names(triggers: object) -> set[str]:
    """The event names of an `on:` value: a mapping, a list or one string."""
    if isinstance(triggers, str):
        return {triggers}
    return {str(name) for name in triggers or []}  # type: ignore[union-attr]


@pytest.mark.parametrize(
    ("triggers", "names"),
    [
        ("pull_request_target", {"pull_request_target"}),
        (["push", "pull_request_target"], {"push", "pull_request_target"}),
        ({"pull_request_target": {"types": ["opened"]}}, {"pull_request_target"}),
        (None, set()),
    ],
)
def test_trigger_names_reads_every_form_of_on(triggers: object, names: set[str]) -> None:
    assert _trigger_names(triggers) == names


def test_no_workflow_and_no_example_uses_pull_request_target() -> None:
    # GitHub restricts pull_request_target on public repositories; an allowing policy would
    # open it for every workflow of the repository with a write token in pull-request context.
    paths = sorted(ROOT.glob(".github/workflows/*.y*ml")) + sorted(ROOT.glob("examples/*.y*ml"))
    assert paths
    for path in paths:
        assert "pull_request_target" not in _trigger_names(_triggers(str(path.relative_to(ROOT)))), path


@pytest.mark.parametrize("prefix", [".github/workflows", "examples"])
def test_the_guard_takes_pull_request_events_from_the_event_signal(prefix: str) -> None:
    guard = _triggers(f"{prefix}/a38-guard.yml")
    assert EVENT_SIGNAL in guard["workflow_run"]["workflows"]
    assert guard["workflow_run"]["types"] == ["completed"]
    assert "dfx pr guard" not in guard["workflow_run"]["workflows"]  # no loop
    assert set(guard) == {"issue_comment", "schedule", "workflow_dispatch", "workflow_run"}
    # no read of a payload the guard no longer receives
    text = (ROOT / f"{prefix}/a38-guard.yml").read_text(encoding="utf-8")
    assert "github.event.pull_request" not in text
    # an event run may wait for the one before it (cancel-in-progress false): wait and run stay under ten minutes
    job = yaml.safe_load(text)["jobs"]["guard"]
    assert job["timeout-minutes"].endswith("&& 45 || 4 }}")


@pytest.mark.parametrize("prefix", [".github/workflows", "examples"])
def test_the_event_signal_has_no_permission_and_runs_no_pull_request_code(prefix: str) -> None:
    path = f"{prefix}/a38-pr-event.yml"
    workflow = yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))
    assert workflow["name"] == EVENT_SIGNAL
    triggers = _triggers(path)
    if prefix == ".github/workflows":
        # ADR-862: this repository leaves out the bases its pr-guard.json excludes from A38 (the release pull requests)
        assert triggers["pull_request"].pop("branches-ignore") == _excluded_bases()
    assert triggers == {"pull_request": {"types": PR_ACTIONS}}
    assert workflow["permissions"] == {}
    [job] = workflow["jobs"].values()
    assert "permissions" not in job
    assert job["runs-on"] == "ubuntu-latest"
    assert job["timeout-minutes"] == 1
    text = (ROOT / path).read_text(encoding="utf-8")
    assert "secrets." not in text
    for step in job["steps"]:
        assert "uses" not in step  # no checkout, no action
        # pull-request values reach the shell only through the environment, never as text of the script
        assert "${{" not in step["run"]


def _excluded_bases() -> list[str]:
    """`a38.exclude` of this repository's .github/pr-guard.json: the target branches the guard does not enforce."""
    config = json.loads((ROOT / ".github/pr-guard.json").read_text(encoding="utf-8"))
    return list(config["a38"]["exclude"])


def test_the_repository_installs_the_event_signal_like_the_example() -> None:
    """The same file but for ADR-862's filter of the bases the guard excludes, which the example cannot know."""

    def body(path: str) -> dict:
        return yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))

    installed = body(".github/workflows/a38-pr-event.yml")
    assert installed[True]["pull_request"].pop("branches-ignore") == _excluded_bases()
    assert installed == body("examples/a38-pr-event.yml")


def test_the_guard_starts_only_on_the_completion_of_workflows_that_decide_readiness() -> None:
    """ADR-862: besides its event signal, the guard's `workflow_run` names exactly the workflows of the lifecycle's
    required and conditional workflows in .github/pr-guard.json, so a light check's run starts no guard run."""
    config = json.loads((ROOT / ".github/pr-guard.json").read_text(encoding="utf-8"))
    lifecycle = config["lifecycle"]
    paths = [*lifecycle["required_workflows"], *(item["workflow"] for item in lifecycle["conditional_workflows"])]
    names = [yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))["name"] for path in paths]
    guard = _triggers(".github/workflows/a38-guard.yml")
    assert guard["workflow_run"]["workflows"] == [EVENT_SIGNAL, *names]
    assert guard["schedule"] == [{"cron": "17,47 * * * *"}]  # the sweep: every 30 minutes, never more often
