"""The develop merge gate requires the job set the release gate judges (ADR-1921).

#1892 and #1913 reached develop with no check at all, and develop turned red in `static`, a job the release gate of
`staging` -> `main` (`.github/workflows/platform-release-gate.yml`) requires but the merge gate of develop did not. This
test fails as soon as the two gates diverge again:

- the release gate's table `LIGHT` names the workflows the develop merge gate must require;
- the trusted `.github/pr-guard.json` requires exactly those workflows (`lifecycle.required_workflows`) and exactly
  their jobs (`lifecycle.required_checks`), as auto-merge and every merge of the platform read them;
- the gate `ci-after-review-1.yml` dispatches every one of them for every pull request after Review 1 (`LIGHT`, no
  path prefix), so a required job never waits for a run that nothing starts;
- the branch rule of develop that a person applies (`docs/platform/runbooks/ci-rules/develop.json`, not strict) and the
  merge queue rule for later (`develop-merge-queue.json`) require the same jobs, and both light workflows run on the
  merge queue's `merge_group`, so the merge result is checked there once the queue is on;
- the jobs of a feature pull request's dispatch run every command a push to develop, staging or main runs in them.

By the owner's decision of 2026-12-21 (ADR-1921) only the light checks are mandatory before develop: the heavy suites
run by hand and are judged on staging by the release gate, so no heavy suite is part of the develop requirement.
"""

from __future__ import annotations

import ast
import json
import subprocess
import textwrap
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
RELEASE_GATE = "platform-release-gate.yml"
REVIEW_GATE = "ci-after-review-1.yml"
DEVELOP_RULE = ROOT / "docs" / "platform" / "runbooks" / "ci-rules" / "develop.json"
QUEUE_RULE = DEVELOP_RULE.with_name("develop-merge-queue.json")
GITHUB_ACTIONS = 15368
"""The app ID of GitHub Actions, the source a required status check of the branch rule accepts."""

GATE_TABLES = ("LIGHT",)
"""The table of the release gate's script whose workflows the develop merge gate requires and the gate
`ci after review 1` dispatches: the light checks only (the owner's decision, ADR-1921)."""
DISPATCHED_TABLES = GATE_TABLES


def _workflow(name: str) -> dict[Any, Any]:
    path = WORKFLOWS / name
    assert path.is_file(), f"the release gate names {name}, which is no workflow of .github/workflows"
    data: dict[Any, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data


def _script_tables(workflow: str, *names: str) -> dict[str, Any]:
    """The literal top-level assignments `names` of the one Python step of `workflow` that assigns `LIGHT`."""
    steps = [step for job in _workflow(workflow)["jobs"].values() for step in job.get("steps", [])]
    scripts = [str(step["run"]) for step in steps if "\nLIGHT = {" in "\n" + str(step.get("run", ""))]
    assert len(scripts) == 1, f"{workflow}: {len(scripts)} steps assign LIGHT"
    tables: dict[str, Any] = {}
    for node in ast.parse(textwrap.dedent(scripts[0])).body:
        target = node.targets[0] if isinstance(node, ast.Assign) and len(node.targets) == 1 else None
        if isinstance(node, ast.Assign) and isinstance(target, ast.Name) and target.id in names:
            tables[target.id] = ast.literal_eval(node.value)
    assert set(tables) == set(names), f"{workflow}: missing {sorted(set(names) - set(tables))}"
    return tables


def release_gate_workflows(tables: tuple[str, ...] = GATE_TABLES) -> dict[str, str]:
    """The workflows (file -> workflow name) of the release gate's `tables`."""
    found: dict[str, str] = {}
    for table in _script_tables(RELEASE_GATE, *tables).values():
        found.update(table)
    return found


def job_names(workflow: str) -> list[str]:
    """The check-run names of the jobs of `workflow`: a job's `name`, else its key."""
    return sorted(str(job.get("name") or key) for key, job in _workflow(workflow)["jobs"].items())


def _paths(files: Any) -> list[str]:
    return sorted(f".github/workflows/{name}" for name in files)


def expected_checks() -> dict[str, list[str]]:
    """The job names the develop merge gate must require, by workflow path."""
    return {f".github/workflows/{name}": job_names(name) for name in sorted(release_gate_workflows())}


def _lifecycle() -> dict[str, Any]:
    config: dict[str, Any] = json.loads((ROOT / ".github" / "pr-guard.json").read_text(encoding="utf-8"))
    lifecycle: dict[str, Any] = config["lifecycle"]
    return lifecycle


def test_the_release_gate_names_real_workflows_by_their_names() -> None:
    workflows = release_gate_workflows()
    assert workflows
    for name, title in workflows.items():
        assert _workflow(name)["name"] == title, name


def test_the_trusted_lifecycle_requires_the_release_gate_s_workflows() -> None:
    lifecycle = _lifecycle()
    assert sorted(lifecycle["required_workflows"]) == _paths(release_gate_workflows())
    assert lifecycle.get("conditional_workflows", []) == []  # nothing that a base or a label could switch off


def test_the_trusted_lifecycle_requires_every_job_of_those_workflows() -> None:
    required = {path: sorted(names) for path, names in _lifecycle().get("required_checks", {}).items()}
    assert required == expected_checks()


def test_the_review_gate_dispatches_every_required_light_workflow_for_every_change() -> None:
    (light,) = _script_tables(REVIEW_GATE, "LIGHT").values()
    assert sorted(light) == sorted(release_gate_workflows(DISPATCHED_TABLES))
    assert {name: prefixes for name, prefixes in light.items() if prefixes is not None} == {}


def _required_contexts(rule: dict[str, Any]) -> list[str]:
    """The required status checks of a ruleset file: not strict (the merge result is the queue's, ADR-1471), from
    GitHub Actions only."""
    assert rule["conditions"] == {"ref_name": {"include": ["refs/heads/develop"], "exclude": []}}
    assert not rule.get("bypass_actors")
    (checks,) = [item for item in rule["rules"] if item["type"] == "required_status_checks"]
    params = checks["parameters"]
    assert params["strict_required_status_checks_policy"] is False
    assert params["do_not_enforce_on_create"] is False
    contexts = params["required_status_checks"]
    assert all(check["integration_id"] == GITHUB_ACTIONS for check in contexts)
    return sorted(check["context"] for check in contexts)


def _expected_contexts() -> list[str]:
    return sorted(name for names in expected_checks().values() for name in names)


def test_the_branch_rule_of_develop_requires_the_same_jobs() -> None:
    rule = json.loads(DEVELOP_RULE.read_text(encoding="utf-8"))
    assert [item["type"] for item in rule["rules"]] == ["required_status_checks"]
    assert _required_contexts(rule) == _expected_contexts()


def test_the_merge_queue_rule_of_develop_requires_the_same_jobs_on_the_merge_result() -> None:
    """The ruleset a person applies once the hub enqueues (ADR-1471 section 5, ADR-1921): one entry at a time, and the
    same required jobs, which run on `merge_group`."""
    rule = json.loads(QUEUE_RULE.read_text(encoding="utf-8"))
    assert [item["type"] for item in rule["rules"]] == ["merge_queue", "required_status_checks"]
    assert rule["rules"][0]["parameters"] == {
        "merge_method": "SQUASH",
        "grouping_strategy": "ALLGREEN",
        "max_entries_to_build": 1,
        "min_entries_to_merge": 1,
        "max_entries_to_merge": 1,
        "min_entries_to_merge_wait_minutes": 0,
        "check_response_timeout_minutes": 15,
    }
    assert _required_contexts(rule) == _expected_contexts()


def test_every_required_light_workflow_runs_on_the_merge_queue_of_develop() -> None:
    for name in release_gate_workflows(DISPATCHED_TABLES):
        on = _workflow(name)[True]
        assert on.get("merge_group") == {"types": ["checks_requested"], "branches": ["develop"]}, name


# --- what a dispatch of a feature pull request runs, against what a push runs -----------------------------------------

STUBS = """
python3() { echo "python3 $*" >> "$LOG"; }
make() { echo "make $*" >> "$LOG"; }
npm() { echo "npm $*" >> "$LOG"; }
git() { return 1; }
"""
"""Each command a light step runs only writes its line; `git` fails, so a dispatch takes every conditional check."""


def _units(line: str) -> set[str]:
    """The checks one logged command stands for: each `make` target, each script or module of `python3`."""
    words = line.split()
    if words[0] == "make":
        return {word for word in words[1:] if not word.startswith("-") and "=" not in word}
    if words[0] == "python3":
        rest = [word for word in words[1:] if word != "-I"]
        if rest[0] == "-m":
            return {" ".join(rest[1:3])} if rest[1] == "pip" else {rest[1]}
        return {" ".join(rest)}
    return {" ".join(words)}


def _env(step: dict[str, Any], event: str, ref: str) -> dict[str, str]:
    found = {"GITHUB_EVENT_NAME": event, "GITHUB_REF": ref}
    for key, value in (step.get("env") or {}).items():
        found[key] = ref if "github.ref" in str(value) else event if "github.event_name" in str(value) else ""
    return found


def _run_steps(steps: list[dict[str, Any]], event: str, ref: str, work: Path) -> set[str]:
    """The checks the `run` steps run for `event` on `ref`, in bash with the commands stubbed (`STUBS`), in `work`."""
    (work / ".github").mkdir(parents=True)
    (work / ".github" / "config.json").write_text("{}", encoding="utf-8")
    log = work / "log"
    log.write_text("", encoding="utf-8")
    for step in steps:
        if "run" not in step:
            continue
        env = {"PATH": "/usr/bin:/bin", "LOG": str(log), **_env(step, event, ref)}
        script = STUBS + str(step["run"])
        subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=work, env=env, check=True)
    return {unit for line in log.read_text(encoding="utf-8").splitlines() if line for unit in _units(line)}


def ran(workflow: str, event: str, ref: str, tmp_path: Path) -> set[str]:
    """The checks the job of `workflow` runs for `event` on `ref`: every `run` step after the first, which only
    compares the event, the branch and the head."""
    ((_job, job),) = _workflow(workflow)["jobs"].items()
    return _run_steps(job["steps"][1:], event, ref, tmp_path / f"{workflow}-{event}-{ref.rsplit('/', 1)[-1]}")


def _checks_of(event: str, ref: str, tmp_path: Path) -> set[str]:
    found: set[str] = set()
    for name in release_gate_workflows(DISPATCHED_TABLES):
        found |= ran(name, event, ref, tmp_path)
    return found


@pytest.mark.parametrize("branch", ["develop", "staging", "main"])
@pytest.mark.parametrize(
    ("event", "ref"),
    [("workflow_dispatch", "refs/heads/feature"), ("merge_group", "refs/heads/gh-readonly-queue/develop/pr-1-abc")],
)
def test_a_feature_dispatch_and_a_queue_run_cover_every_check_a_push_runs(
    tmp_path: Path, branch: str, event: str, ref: str
) -> None:
    pushed = _checks_of("push", f"refs/heads/{branch}", tmp_path)
    assert {"platform-lint", "platform-types", "platform-static-web", "platform-web-check"} <= pushed
    assert {"scripts/light_consistency.py web", "scripts/light_consistency.py ui"} <= pushed
    assert pushed - _checks_of(event, ref, tmp_path) == set()


def test_the_model_sees_a_check_that_only_a_push_runs(tmp_path: Path) -> None:
    """The comparison is no tautology: a step that runs a check only on a push shows as missing from the dispatch."""
    steps = [{"run": 'make platform-lint\nif [ "$GITHUB_EVENT_NAME" = push ]; then make platform-only-on-push; fi'}]
    pushed = _run_steps(steps, "push", "refs/heads/develop", tmp_path / "push")
    dispatched = _run_steps(steps, "workflow_dispatch", "refs/heads/feature", tmp_path / "dispatch")
    assert pushed - dispatched == {"platform-only-on-push"}
