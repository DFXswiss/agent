"""The develop merge gate requires the job set the release gate judges (ADR-1921).

#1892 and #1913 reached develop with no check at all, and develop turned red in `static`, a job the release gate of
`staging` -> `main` (`.github/workflows/platform-release-gate.yml`) requires but the merge gate of develop did not. This
test fails as soon as the two gates diverge again:

- the release gate's table `LIGHT` names the workflows the develop merge gate must require;
- the trusted `.github/pr-guard.json` requires exactly those workflows (`lifecycle.required_workflows`) and exactly
  their jobs (`lifecycle.required_checks`), as auto-merge and every merge of the platform read them;
- the gate `ci-after-review-1.yml` dispatches every one of them for every pull request after Review 1 (`LIGHT`, no
  path prefix), so a required job never waits for a run that nothing starts;
- no rule file of `docs/platform/runbooks/ci-rules/` that targets develop requires a status check or a merge queue:
  by the owner's order of 2026-12-21 (the correction of ADR-1921) GitHub never blocks a person's merge by hand into
  develop on a check, so `develop.json` and `develop-merge-queue.json` are gone and must not come back;
- both light workflows still name the merge queue's `merge_group`, which stays dormant while no queue is applied;
- the jobs of a feature pull request's dispatch run every command a push to develop, staging or main runs in them.

By the owner's decision of 2026-12-21 (ADR-1921) only the light checks are mandatory before the platform's merges into
develop: the heavy suites run by hand and are judged on staging by the release gate, so no heavy suite is part of the
develop requirement.
"""

from __future__ import annotations

import ast
import fnmatch
import json
import subprocess
import textwrap
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.platform import dispatch_status

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
RELEASE_GATE = "platform-release-gate.yml"
REVIEW_GATE = "ci-after-review-1.yml"
CI_RULES = ROOT / "docs" / "platform" / "runbooks" / "ci-rules"
"""The rule files a person may apply as rulesets; none of them may hold develop (the correction of ADR-1921)."""
WITHDRAWN_RULES = ("develop.json", "develop-merge-queue.json")
"""The develop rule files withdrawn on the owner's order of 2026-12-21."""
DEVELOP_REF = "refs/heads/develop"
BLOCKING_RULES = {"required_status_checks", "merge_queue"}
"""The rule types that would block a person's merge by hand into develop on a check."""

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


def _targets_develop(rule: dict[str, Any]) -> bool:
    """Whether a ruleset file reaches `develop`, the default branch: by its name, `~DEFAULT_BRANCH`, `~ALL` or a
    pattern of its includes that an exclude does not take back."""
    ref_name = (rule.get("conditions") or {}).get("ref_name") or {}

    def hits(patterns: list[str]) -> bool:
        return any(
            ref in ("~DEFAULT_BRANCH", "~ALL")
            or fnmatch.fnmatchcase(DEVELOP_REF, ref if "/" in ref else f"refs/heads/{ref}")
            for ref in patterns
        )

    return hits(ref_name.get("include", [])) and not hits(ref_name.get("exclude", []))


def blocking_develop_rules(directory: Path = CI_RULES) -> list[str]:
    """Every rule file under `directory` that reaches `develop` and holds a rule that blocks a merge on a check."""
    found = []
    for path in sorted(directory.rglob("*.json")):
        rule = json.loads(path.read_text(encoding="utf-8"))
        types = {str(item.get("type")) for item in rule.get("rules", [])}
        if _targets_develop(rule) and types & BLOCKING_RULES:
            found.append(f"{path.name}: {sorted(types & BLOCKING_RULES)}")
    return found


def test_no_rule_file_requires_a_check_or_a_queue_on_develop() -> None:
    """The owner's order of 2026-12-21 (the correction of ADR-1921): no ruleset or branch rule of develop requires a
    status check or a merge queue, so a person's merge by hand into develop is never blocked on a check."""
    for name in WITHDRAWN_RULES:
        assert not (CI_RULES / name).exists(), f"{name} was withdrawn on the owner's order of 2026-12-21"
    assert blocking_develop_rules() == []
    assert (CI_RULES / "staging.json").is_file()
    assert (CI_RULES / "main.json").is_file()


def test_the_develop_rule_check_sees_a_rule_that_would_block(tmp_path: Path) -> None:
    """The check is no tautology: a develop file with a required check, or with a queue, is found; staging is not."""

    def write(name: str, ref: str, types: list[str]) -> None:
        rule = {
            "conditions": {"ref_name": {"include": [ref], "exclude": []}},
            "rules": [{"type": kind} for kind in types],
        }
        (tmp_path / name).write_text(json.dumps(rule), encoding="utf-8")

    write("a.json", "refs/heads/develop", ["required_status_checks"])
    write("b.json", "~DEFAULT_BRANCH", ["merge_queue"])
    write("c.json", "refs/heads/staging", ["required_status_checks"])
    write("d.json", "refs/heads/develop", ["deletion", "non_fast_forward", "pull_request"])
    write("e.json", "refs/heads/dev*", ["required_status_checks", "merge_queue"])
    assert blocking_develop_rules(tmp_path) == [
        "a.json: ['required_status_checks']",
        "b.json: ['merge_queue']",
        "e.json: ['merge_queue', 'required_status_checks']",
    ]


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
nice() { shift 2; "$@"; }
"""
"""Each command a light step runs only writes its line; `git` fails, so a dispatch takes every conditional check, and
`nice -n <level>` runs the stub of the command it is given."""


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
    """The checks the `run` steps run for `event` on `ref`, in bash with the commands stubbed (`STUBS`), in `work`.
    The parts step of `check` copies the checkout (`GITHUB_WORKSPACE`) into the runner's temporary directory
    (`RUNNER_TEMP`) and runs its parts at the same time; the stubs are shell functions, so every part logs as well."""
    (work / ".github").mkdir(parents=True)
    (work / ".github" / "config.json").write_text("{}", encoding="utf-8")
    log = work / "log"
    log.write_text("", encoding="utf-8")
    temp = work.with_name(f"{work.name}-temp")
    temp.mkdir()
    runner = {"PATH": "/usr/bin:/bin", "LOG": str(log), "GITHUB_WORKSPACE": str(work), "RUNNER_TEMP": str(temp)}
    for step in steps:
        # the commit status of a dispatched run (ADR-2111) checks nothing; its script has tests of its own
        # (tests/platform/test_dispatch_status.py)
        if "run" not in step or step["run"] in (dispatch_status.STATUS_RUN, dispatch_status.LIGHT_RUN):
            continue
        env = {**runner, **_env(step, event, ref)}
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
    assert {"platform-lint", "platform-types", "scripts/light_consistency.py platform"} <= pushed
    # Only light checks run automatically (ADR-1998): the web and E2E static checks, the web consistency and UI tests
    # and the release build check of the web client left the push run, and so did the check of the launcher (amendment
    # of 2026-12-24); the release suites run them on the release head (tests/platform/test_release_gate.py).
    moved = {
        "platform-static-web",
        "scripts/light_consistency.py web",
        "scripts/light_consistency.py ui",
        "platform-web-check",
        "launcher-check",
    }
    assert pushed & moved == set()
    dispatched = _checks_of(event, ref, tmp_path)
    assert pushed - dispatched == set()
    # a feature pull request keeps them in the job `check`
    assert moved <= dispatched


@pytest.mark.parametrize(("branch", "every_part"), [("develop", True), ("staging", False), ("main", True)])
def test_a_dispatch_on_staging_runs_what_its_push_runs_and_one_on_develop_or_main_every_check(
    tmp_path: Path, branch: str, every_part: bool
) -> None:
    """ADR-1998, amendment of 2026-12-24: a person's dispatch on staging runs exactly the checks the push run of
    staging runs, since the release gate requires the jobs of platform-web.yml at that head
    (tests/platform/test_release_gate.py). No gate requires them at a head of develop or main, so a dispatch there
    still runs the web checks, the release build check and the launcher check."""
    ref = f"refs/heads/{branch}"
    pushed = _checks_of("push", ref, tmp_path)
    dispatched = _checks_of("workflow_dispatch", ref, tmp_path)
    assert pushed <= dispatched
    more = {"platform-static-web", "platform-web-check", "launcher-check"}
    assert dispatched - pushed >= more if every_part else dispatched == pushed


def test_the_model_sees_a_check_that_only_a_push_runs(tmp_path: Path) -> None:
    """The comparison is no tautology: a step that runs a check only on a push shows as missing from the dispatch."""
    steps = [{"run": 'make platform-lint\nif [ "$GITHUB_EVENT_NAME" = push ]; then make platform-only-on-push; fi'}]
    pushed = _run_steps(steps, "push", "refs/heads/develop", tmp_path / "push")
    dispatched = _run_steps(steps, "workflow_dispatch", "refs/heads/feature", tmp_path / "dispatch")
    assert pushed - dispatched == {"platform-only-on-push"}
