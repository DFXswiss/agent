"""The develop merge gate requires the job set the release gate judges (ADR-1921).

#1892 and #1913 reached develop with no check at all, and develop turned red in `static`, a job the release gate of
`staging` -> `main` (`.github/workflows/platform-release-gate.yml`) requires but the merge gate of develop did not. This
test fails as soon as the two gates diverge again:

- the release gate's table `LIGHT` names the workflows the develop merge gate must require;
- the trusted `.github/pr-guard.json` requires exactly those workflows (`lifecycle.required_workflows`) and exactly
  their jobs (`lifecycle.required_checks`), as auto-merge and every merge of the platform read them;
- the gate `ci-after-review-1.yml` dispatches every one of them for every pull request after Review 1 (`LIGHT`, no
  path prefix), so a required job never waits for a run that nothing starts;
- the rule file `docs/platform/runbooks/ci-rules/develop.json` requires the commit statuses the dispatched runs of
  exactly those jobs post, never the jobs' check runs, which GitHub does not count for a dispatched run (ADR-2111): a
  rule that names `check` or `static` would block every pull request forever (owner order of 2026-12-27, the amendment
  of ADR-1921). No other rule file reaches develop with a check, and none requires a merge queue;
- both light workflows still name the merge queue's `merge_group`, which stays dormant while no queue is applied;
- the jobs of a feature pull request's dispatch run every command a push to develop, staging or main runs in them.

By the owner's decision of 2026-12-21 (ADR-1921) only the light checks are mandatory before the platform's merges into
develop: the heavy suites run on a person's order and their results hold the releases (ADR-2559), so no heavy suite is
part of the develop requirement.
"""

from __future__ import annotations

import ast
import copy
import fnmatch
import json
import re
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
"""The rule files a person applies as rulesets."""
DEVELOP_RULES = "develop.json"
"""The one rule file that holds develop on checks (the amendment of ADR-1921 of 2026-12-27)."""
GITHUB_ACTIONS = 15368
"""The App whose workflow token posts the statuses of the dispatched runs."""
DEVELOP_REF = "refs/heads/develop"
BLOCKING_RULES = {"required_status_checks", "merge_queue"}
"""The rule types that block a merge into develop on a check."""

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
    """The check-run names of the jobs of `workflow` that no other job of it needs: a job's `name`, else its key. A
    needed job is a part of the job that needs it, which fails when the part did not pass (in platform-pr-check the
    parts `platform tests` and `web checks and release build` of the job `check`, ADR-1998, amendment on runners of
    their own)."""
    jobs = _workflow(workflow)["jobs"]
    needed: set[str] = set()
    for job in jobs.values():
        needs = job.get("needs") or []
        needed |= {needs} if isinstance(needs, str) else set(needs)
    return sorted(str(job.get("name") or key) for key, job in jobs.items() if key not in needed)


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


def dispatched_contexts() -> set[str]:
    """The commit status of each required light workflow on a dispatched head (`dispatch_status.GATE_CONTEXTS`)."""
    return {dispatch_status.GATE_CONTEXTS[name] for name in release_gate_workflows()}


def test_the_develop_rule_file_requires_the_statuses_of_exactly_the_light_jobs() -> None:
    """The owner's order of 2026-12-27: nobody merges into develop without green light checks on exactly that head. The
    contexts are the statuses of the dispatched runs, no job name (module docstring), and no queue is required."""
    assert blocking_develop_rules() == [f"{DEVELOP_RULES}: ['required_status_checks']"]
    rule = json.loads((CI_RULES / DEVELOP_RULES).read_text(encoding="utf-8"))
    (checks,) = rule["rules"]
    required = checks["parameters"]["required_status_checks"]
    assert {check["context"] for check in required} == dispatched_contexts()
    assert {check["integration_id"] for check in required} == {GITHUB_ACTIONS}
    assert not dispatched_contexts() & {job for jobs in expected_checks().values() for job in jobs}
    assert (CI_RULES / "staging.json").is_file()
    assert (CI_RULES / "main.json").is_file()


def test_the_check_of_the_heavy_rows_is_in_no_list_of_the_light_checks() -> None:
    """A heavy run starts only after fully green light checks, so nothing that says "light" may wait for its row. No
    rule file names it either: GitHub holds nobody's merge by hand on it (ADR-3478)."""
    lists = [ROOT / ".github" / "pr-guard.json", WORKFLOWS / REVIEW_GATE, WORKFLOWS / RELEASE_GATE]
    lists += sorted(CI_RULES.glob("*.json"))
    assert [path.name for path in lists if dispatch_status.ROWS_CONTEXT in path.read_text(encoding="utf-8")] == []
    assert dispatch_status.ROWS_CONTEXT not in {*dispatched_contexts(), *dispatch_status.all_contexts()}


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
    The stubs are shell functions, so a command inside a shell function or a subshell of a part logs as well; the
    start of a part writes into the runner's `GITHUB_ENV`."""
    (work / ".github").mkdir(parents=True)
    (work / ".github" / "config.json").write_text("{}", encoding="utf-8")
    log = work / "log"
    log.write_text("", encoding="utf-8")
    temp = work.with_name(f"{work.name}-temp")
    temp.mkdir()
    runner = {
        "PATH": "/usr/bin:/bin",
        "LOG": str(log),
        "HOME": str(temp),
        "GITHUB_WORKSPACE": str(work),
        "RUNNER_TEMP": str(temp),
        "GITHUB_ENV": str(work.with_name(f"{work.name}-env")),
        # the step that uses the cached Python environment adds it to the runner's PATH (ADR-2775)
        "GITHUB_PATH": str(work.with_name(f"{work.name}-path")),
    }
    outputs: dict[str, dict[str, str]] = {}
    for step in steps:
        # the commit status of a dispatched run (ADR-2111) checks nothing; its script has tests of its own
        # (tests/platform/test_dispatch_status.py)
        if "run" not in step or step["run"] in (dispatch_status.STATUS_RUN, dispatch_status.LIGHT_RUN):
            continue
        # the step of the two lists reads the verdict its script writes, which a stub leaves out: it runs on a feature
        # branch and on develop alone, with tests of its own (tests/platform/test_list_checks.py)
        if step.get("name") == dispatch_status.LISTS_STEP:
            continue
        if "if" in step and not step_runs(step["if"], outputs):
            continue
        output = work.with_name(f"{work.name}-output")
        output.write_text("", encoding="utf-8")
        env = {**runner, **_env(step, event, ref), "GITHUB_OUTPUT": str(output)}
        script = STUBS + str(step["run"])
        subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=work, env=env, check=True)
        if "id" in step:
            pairs = (line.partition("=") for line in output.read_text(encoding="utf-8").splitlines() if "=" in line)
            outputs[str(step["id"])] = {key: value for key, _sign, value in pairs}
    return {unit for line in log.read_text(encoding="utf-8").splitlines() if line for unit in _units(line)}


STEP_OUTPUT = re.compile(r"steps\.(\w+)\.outputs\.(\w+) == '(\w+)'")
"""The one form of step condition the model reads: an output an earlier step of the job wrote (the deciding step `need`
of the part `web`)."""


def step_runs(condition: Any, outputs: dict[str, dict[str, str]]) -> bool:
    """Whether a step with `condition` runs, after the steps that wrote `outputs` (by step ID); a condition of another
    form fails the test, so the model never runs a step GitHub would skip."""
    match = STEP_OUTPUT.fullmatch(str(condition))
    assert match, f"a step condition outside the model's grammar: {condition!r}"
    step, key, value = match.groups()
    return outputs.get(step, {}).get(key) == value


def job_runs(condition: Any, event: str, ref: str) -> bool:
    """Whether a job condition holds for `event` on `ref`, read as GitHub reads it: `==` and `!=` compare without case,
    `startsWith` as well, and `always()` is true. A condition outside this grammar fails the test."""
    if condition is None:
        return True
    text = " ".join(str(condition).split()).lower()
    text = text.replace("github.event_name", repr(event.lower())).replace("github.ref", repr(ref.lower()))
    text = text.replace("&&", " and ").replace("||", " or ").replace("always()", "True")

    def value(node: ast.AST) -> Any:
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, bool)):
            return node.value
        if isinstance(node, ast.BoolOp):
            parts = [value(item) for item in node.values]
            return all(parts) if isinstance(node.op, ast.And) else any(parts)
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], (ast.Eq, ast.NotEq)):
            same = value(node.left) == value(node.comparators[0])
            return same if isinstance(node.ops[0], ast.Eq) else not same
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "startswith":
            subject, prefix = (value(item) for item in node.args)
            return str(subject).startswith(str(prefix))
        raise AssertionError(f"a job condition outside the model's grammar: {condition!r}")

    result = value(ast.parse(text, mode="eval").body)
    assert isinstance(result, bool), condition
    return result


def ran(workflow: str, event: str, ref: str, tmp_path: Path) -> set[str]:
    """The checks the jobs of `workflow` run for `event` on `ref`: every `run` step after the first, which only
    compares the event, the branch and the head, of each job whose condition holds. A job that needs others (the job
    `check` of platform-pr-check) only judges their results and runs no check; tests/platform/test_light_consistency.py
    runs its verdict."""
    found: set[str] = set()
    for key, job in _workflow(workflow)["jobs"].items():
        if "needs" in job or not job_runs(job.get("if"), event, ref):
            continue
        work = tmp_path / f"{workflow}-{key}-{event}-{ref.rsplit('/', 1)[-1]}"
        found |= _run_steps(job["steps"][1:], event, ref, work)
    return found


@pytest.mark.parametrize(
    ("event", "ref", "runs"),
    [
        ("push", "refs/heads/develop", {"platform", "web"}),
        ("push", "refs/heads/staging", {"platform", "web"}),
        ("workflow_dispatch", "refs/heads/staging", {"platform", "web"}),
        ("workflow_dispatch", "refs/heads/main", {"platform", "web"}),
        ("workflow_dispatch", "refs/heads/feature", {"platform", "web"}),
        ("merge_group", "refs/heads/gh-readonly-queue/develop/pr-1-abc", {"platform", "web"}),
        ("merge_group", "refs/heads/gh-readonly-queue/main/pr-1-abc", set()),
        ("push", "refs/heads/feature", set()),
    ],
)
def test_the_model_reads_the_conditions_of_the_parts(event: str, ref: str, runs: set[str]) -> None:
    """The conditions as the model reads them: every part runs on every run the light gate admits; whether `web` does
    its work it decides in a step (a push and a dispatch on staging end it green within seconds)."""
    jobs = _workflow("platform-pr-check.yml")["jobs"]
    assert {key for key, job in jobs.items() if "needs" not in job and job_runs(job.get("if"), event, ref)} == runs


GATE_COUNTED = [
    ("push", "refs/heads/develop"),
    ("push", "refs/heads/staging"),
    ("push", "refs/heads/main"),
    ("workflow_dispatch", "refs/heads/staging"),
]
"""The runs of a light workflow the release gate reads (a push on a branch it judges, and the dispatch of the light
checks on the release head, ADR-1065): it judges every job of the run's latest attempt, so a skipped job fails it."""


def skipped_jobs(jobs: dict[str, Any], event: str, ref: str) -> set[str]:
    """The jobs of a light workflow that stand skipped on `event` at `ref`: a job without `needs` whose condition
    fails, or a job with `needs` whose condition holds no status function (GitHub skips it once a need is not green;
    every light job after others runs with `always()`)."""
    found: set[str] = set()
    for key, job in jobs.items():
        condition = job.get("if")
        if "needs" in job:
            if "always()" not in str(condition or ""):
                found.add(key)
            continue
        if not job_runs(condition, event, ref):
            found.add(key)
    return found


@pytest.mark.parametrize("name", sorted(dispatch_status.LIGHT_START_JOBS))
@pytest.mark.parametrize(("event", "ref"), GATE_COUNTED)
def test_no_job_of_a_light_workflow_stands_skipped_on_a_run_the_gate_counts(name: str, event: str, ref: str) -> None:
    """The release gate judges every job of a light run (`suite_item` of platform-release-gate.yml): a job a condition
    skips on a push or a dispatch it counts fails the release head, so no job of a light workflow may stand skipped
    there (a part that has no work decides so in a step and ends green)."""
    assert skipped_jobs(_workflow(name)["jobs"], event, ref) == set()


def test_the_skip_test_catches_a_part_skipped_by_its_job_condition() -> None:
    """The old job condition of the parts (skip a push and a dispatch on staging) is caught on both runs the gate
    counts on staging, and a job after others without `always()` is caught too."""
    jobs = copy.deepcopy(_workflow("platform-pr-check.yml")["jobs"])
    jobs["web"]["if"] = (
        "(github.event_name == 'workflow_dispatch' && github.ref != 'refs/heads/staging') || "
        "(github.event_name == 'merge_group' && startsWith(github.ref, 'refs/heads/gh-readonly-queue/develop/'))"
    )
    assert skipped_jobs(jobs, "push", "refs/heads/staging") == {"web"}
    assert skipped_jobs(jobs, "workflow_dispatch", "refs/heads/staging") == {"web"}
    jobs = copy.deepcopy(_workflow("platform-pr-check.yml")["jobs"])
    jobs["check"]["if"] = "success()"
    assert skipped_jobs(jobs, "push", "refs/heads/develop") == {"check"}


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
    # and the release build check of the web client left the push run; a heavy suite started by hand runs them
    # (ADR-2559).
    moved = {
        "platform-static-web",
        "scripts/light_consistency.py web",
        "scripts/light_consistency.py ui",
        "platform-web-check",
    }
    assert pushed & moved == set()
    dispatched = _checks_of(event, ref, tmp_path)
    assert pushed - dispatched == set()
    # a feature pull request keeps them in its part `web`
    assert moved <= dispatched
    # the check of the launcher and the guard of its build left every automatic run (ADR-1998, amendment on runners of
    # their own): the job `e2e static` of platform-web.yml, started by hand, runs them
    launcher = {"launcher-check", "scripts/light_consistency.py launcher"}
    assert (pushed | dispatched) & launcher == set()


@pytest.mark.parametrize(("branch", "every_part"), [("develop", True), ("staging", False), ("main", True)])
def test_a_dispatch_on_staging_runs_what_its_push_runs_and_one_on_develop_or_main_every_check(
    tmp_path: Path, branch: str, every_part: bool
) -> None:
    """ADR-1998, amendment of 2026-12-24: a person's dispatch on staging runs exactly the checks the push run of
    staging runs, since the release gate requires the jobs of platform-web.yml at that head
    (tests/platform/test_release_gate.py). No gate requires them at a head of develop or main, so a dispatch there
    still runs the web checks and the release build check."""
    ref = f"refs/heads/{branch}"
    pushed = _checks_of("push", ref, tmp_path)
    dispatched = _checks_of("workflow_dispatch", ref, tmp_path)
    assert pushed <= dispatched
    more = {"platform-static-web", "platform-web-check"}
    assert dispatched - pushed >= more if every_part else dispatched == pushed


def test_the_model_sees_a_check_that_only_a_push_runs(tmp_path: Path) -> None:
    """The comparison is no tautology: a step that runs a check only on a push shows as missing from the dispatch."""
    steps = [{"run": 'make platform-lint\nif [ "$GITHUB_EVENT_NAME" = push ]; then make platform-only-on-push; fi'}]
    pushed = _run_steps(steps, "push", "refs/heads/develop", tmp_path / "push")
    dispatched = _run_steps(steps, "workflow_dispatch", "refs/heads/feature", tmp_path / "dispatch")
    assert pushed - dispatched == {"platform-only-on-push"}
