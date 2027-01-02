"""The CI workflow table docs/ci-workflows.md and the recorded starts match the workflow files one to one.

tests/platform/ci_workflows.py names every rule of the starts and the live settings with their readings;
scripts/ci_workflow_table.py makes the table (test_ci_workflow_table.py). The first tests check the real repository; the
others prove each rule with a record or a workflow that breaks it.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from agent_hub.coordinator import light
from tests.platform import ci_workflows as cw
from tests.platform.test_ci_workflow_table import m as ci_workflow_table

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_DIR = ROOT / ".github" / "workflows"


def repo_files() -> dict[str, Any]:
    return {
        path.name: yaml.safe_load(path.read_text(encoding="utf-8"))
        for path in sorted(WORKFLOW_DIR.iterdir())
        if path.suffix in (".yml", ".yaml")
    }


def repo_ci() -> dict[str, Any]:
    ci: dict[str, Any] = json.loads((ROOT / ".agent" / "ci.json").read_text(encoding="utf-8"))
    return ci


HELD = (
    ".github/workflows/",
    ".agent/ci.json",
    "docs/ci-workflow",
    "scripts/ci_workflow_table.py",
    "tests/platform/ci_workflows.py",
    "tests/platform/test_ci_workflows.py",
)
"""The files that are compared here, by the start of their path, and those that compare them."""


def changed_paths(root: Path = ROOT) -> set[str]:
    """The files the checkout changes against develop, a renamed one with both of its paths; empty on develop itself
    and without its history."""
    fork = (ci_workflow_table.git(root, "merge-base", "origin/develop", "HEAD") or "").strip()
    names = ci_workflow_table.git(root, "diff", "--name-only", "--no-renames", "-z", fork) if fork else None
    return {name for name in (names or "").split("\0") if name}


def own(errors: list[str], paths: set[str]) -> list[str]:
    """The errors a change answers for: none when it changes files and none of those held, because develop has them
    already (ADR-3816, point 10). On develop itself, where nothing is changed, every error counts."""
    return [] if paths and not any(path.startswith(HELD) for path in paths) else errors


def test_an_error_develop_already_has_holds_no_unrelated_change() -> None:
    assert own(["wrong"], {"src/x.py"}) == []
    assert own(["wrong"], set()) == ["wrong"]
    for path in (".github/workflows/x.yml", "docs/ci-workflows.md", "docs/ci-workflow-runs.json", ".agent/ci.json"):
        assert own(["wrong"], {"src/x.py", path}) == ["wrong"]


def test_a_workflow_file_moved_away_counts_as_changed(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        who = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", "-C", str(tmp_path), *who, *args], check=True)

    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / "archive").mkdir()
    (tmp_path / ".github" / "workflows" / "x.yml").write_text("on: push\njobs: {}\n")
    git("init", "-q", "-b", "develop")
    git("config", "diff.renames", "true")
    git("add", ".")
    git("commit", "-q", "-m", "Base.")
    git("update-ref", "refs/remotes/origin/develop", "HEAD")
    assert changed_paths(tmp_path) == set()
    git("mv", ".github/workflows/x.yml", "archive/x.yml")
    git("commit", "-q", "-m", "Move.")
    assert changed_paths(tmp_path) == {".github/workflows/x.yml", "archive/x.yml"}
    assert own(["wrong"], changed_paths(tmp_path)) == ["wrong"]


def test_the_records_match_every_workflow_file_of_the_repository() -> None:
    files = repo_files()
    assert files
    assert own(cw.check_records(files, ci=repo_ci()), changed_paths()) == []
    # without .agent/ci.json the platform checks cannot be confirmed
    has(cw.check_records(files), ".agent/ci.json is needed to check PLATFORM_CHECKS")
    assert all(len(entry["digest"]) == 16 for entry in cw.WORKFLOWS.values())
    assert cw.BRANCHES == ("main", "staging", "develop")
    assert cw.DEFAULT_BRANCH == "develop"


def test_the_table_has_a_time_exactly_where_a_workflow_starts_by_itself() -> None:
    errors, record = ci_workflow_table.problems(ROOT)
    if record:
        errors += start_differences(record)
    assert own(errors, changed_paths()) == []


def start_differences(record: dict[str, Any]) -> list[str]:
    """Where the filled cells of the table differ from the recorded starts."""
    starts = {**cw.WORKFLOWS, **cw.PLATFORM_CHECKS}
    wanted = {file: cw.columns_of(cells) for file, cells in starts.items()}
    shown = {file: set(row["cells"]) for row in record["rows"] for file in row["files"]}
    shown |= {file: set() for file in record["others"]}
    errors = [f"{file}: other cells than its starts" for file in wanted | shown if wanted.get(file) != shown.get(file)]
    if record["release"] != {head: base for base, head in cw.RELEASE_HEADS.items()}:
        errors.append("another release path")
    return errors


def test_a_cell_without_a_start_and_a_start_without_a_cell_differ() -> None:
    starts = {file: cw.columns_of(cells) for file, cells in {**cw.WORKFLOWS, **cw.PLATFORM_CHECKS}.items()}
    record: dict[str, Any] = {
        "release": {head: base for base, head in cw.RELEASE_HEADS.items()},
        "rows": [{"files": [file], "cells": dict.fromkeys(found)} for file, found in starts.items() if found],
        "others": [file for file, found in starts.items() if not found],
    }
    assert start_differences(record) == []
    assert start_differences({**record, "release": {}}) == ["another release path"]
    gate = next(row for row in record["rows"] if row["files"] == ["platform-release-gate.yml"])
    wrong = {**gate, "cells": {"develop": {}}}
    rows = [wrong if row is gate else row for row in record["rows"]]
    assert start_differences({**record, "rows": rows}) == ["platform-release-gate.yml: other cells than its starts"]
    fewer = {**record, "others": [file for file in record["others"] if file != "ci-cancel.yml"]}
    assert start_differences(fewer) == ["ci-cancel.yml: other cells than its starts"]


def test_the_columns_of_a_workflow_follow_from_its_starts() -> None:
    def of(main: str, staging: str, develop: str) -> set[str]:
        return cw.columns_of({"main": main, "staging": staging, "develop": develop})

    assert of("—", "—", "—") == set()
    assert of("push", "push", "push + PR after Review 1") == {"PR", "develop", "staging", "main"}
    assert of("—", "—", "PR") == {"PR"}
    assert of("—", "—", "schedule") == {"develop"}
    # a run on a release pull request, or dispatched on its head, belongs to the branch the release goes into
    assert of("release PR", "—", "—") == {"main"}
    assert of("PR", "—", "—") == {"main"}
    assert of("—", "CI dispatch", "—") == {"main"}
    assert of("—", "—", "CI dispatch") == {"staging"}


RELEASE_CALL = re.compile(
    r'if (?:\[ "\$base" = ([\w-]+) \] && )?! gh workflow run ([\w.-]+) --ref "\$head" -f pr="\$number"; then'
)
"""The whole line of a dispatch of the release automation on the head branch of a pair. The one guard it may have limits
it to the pair into one base; a line with any other guard does not match."""


def release_dispatches(doc: Any) -> set[tuple[str, str]]:
    """The (target, branch) of every dispatch call of the release automation: its `--ref` is the head of each pair
    `head:base` of PAIRS, or of the one pair whose base the guard of the call names. A call with another guard, or in a
    block of the loop, is refused: which pairs it runs for is not read."""
    found: set[tuple[str, str]] = set()
    for job in cw.jobs_of(doc).values():
        pairs = [pair.split(":") for pair in job["env"]["PAIRS"].split()]
        for step in job["steps"]:
            lines = [line for line in step["run"].splitlines() if not line.lstrip().startswith("#")]
            for line in lines:
                if "gh workflow run " not in line:
                    continue
                for part in ("for pair in $PAIRS; do", '  head="${pair%%:*}"', '  base="${pair##*:}"'):
                    assert part in lines, part
                call = RELEASE_CALL.fullmatch(line.removeprefix("  "))
                assert call, line
                only, target = call.groups()
                found |= {(target, head) for head, base in pairs if only in (None, base)}
    return found


def test_the_real_dispatches_name_the_branch_they_run_on() -> None:
    files = repo_files()
    dispatchers = {dispatcher for dispatcher, _, _ in cw.DISPATCHES}
    assert dispatchers == {"auto-release-pr.yaml"}
    found = {(name, target, branch) for name in dispatchers for target, branch in release_dispatches(files[name])}
    assert found == set(cw.DISPATCHES)


def test_a_dispatch_on_another_branch_is_seen_at_its_call() -> None:
    """Mutation: the text of the file still names every branch, but the call or the pair it reads differs."""
    text = (WORKFLOW_DIR / "auto-release-pr.yaml").read_text(encoding="utf-8")
    recorded = {(target, branch) for _, target, branch in cw.DISPATCHES}

    def changed(old: str, new: str) -> Any:
        assert old in text, old
        return yaml.safe_load(text.replace(old, new))

    assert release_dispatches(yaml.safe_load(text)) == recorded
    assert release_dispatches(changed("staging:main'", "hotfix:main'")) != recorded
    assert release_dispatches(changed('[ "$base" = main ] && ! gh', '[ "$base" = staging ] && ! gh')) != recorded
    with pytest.raises(AssertionError):
        release_dispatches(changed('release-gate.yml --ref "$head"', 'release-gate.yml --ref "$base"'))


@pytest.mark.parametrize(
    "guarded",
    [
        'if [ "$base" != main ] && ! gh',
        'if [ "$head" = develop ] && ! gh',
        'if [ -n "$url" ] && [ "$base" = main ] && ! gh',
        'if [ "$base" = main ] || ! gh',
        '[ "$base" != main ] && if ! gh',
        # a block around the call
        "  if ! gh",
    ],
)
def test_a_dispatch_with_a_guard_that_is_not_read_is_refused(guarded: str) -> None:
    """Mutation: the release source check starts only for some pairs, so the call must not count for each of them."""
    text = (WORKFLOW_DIR / "auto-release-pr.yaml").read_text(encoding="utf-8")
    call = "if ! gh workflow run platform-release-source.yml "
    assert text.count(call) == 1
    doc = yaml.safe_load(text.replace(call, f"{guarded} workflow run platform-release-source.yml "))
    with pytest.raises(AssertionError, match="platform-release-source"):
        release_dispatches(doc)


def test_the_hub_dispatches_the_light_workflows_with_the_required_input_head() -> None:
    files = repo_files()
    assert light.workflows_of(cw.REPOSITORY) == cw.HUB_DISPATCHES
    assert cw.dispatched_files(files) == set(cw.HUB_DISPATCHES)
    # the gate of a Review 1 comment dispatches the same files, and no other file takes the input
    assert cw.dispatches_of(files["ci-after-review-1.yml"]) == sorted(cw.HUB_DISPATCHES)
    assert {file for file, doc in files.items() if cw.takes_head(doc)} == set(cw.HUB_DISPATCHES)
    for file in cw.HUB_DISPATCHES:
        head = cw.events_of(files[file])["workflow_dispatch"]["inputs"]["head"]
        assert head["required"] is True, file


def test_the_retired_workflows_are_gone_and_no_workflow_follows_another() -> None:
    files = repo_files()
    for file in ("a38-guard.yml", "a38-pr-event.yml", "platform-release-suites.yml", "platform-review-hold.yml"):
        assert all(file not in records for records in (files, cw.WORKFLOWS, cw.STATES)), file
    assert [file for file, doc in files.items() if "workflow_run" in cw.events_of(doc)] == []


def test_the_real_manual_disabled_foreign_and_skip_only_workflows_start_nowhere() -> None:
    files = repo_files()
    dispatched = cw.dispatched_files(files) | {target for _, target, _ in cw.DISPATCHES}
    for file, doc in files.items():
        manual = cw.is_manual_only(doc) and file not in dispatched
        if not (manual or file in cw.DISABLED or cw.is_canceller(doc, files) or cw.other_repository(doc)):
            continue
        assert all(cw.WORKFLOWS[file][branch] == cw.NONE for branch in cw.BRANCHES), file


def test_every_real_job_condition_can_be_read() -> None:
    for file, doc in repo_files().items():
        for name, job in cw.jobs_of(doc).items():
            condition = job.get("if")
            if isinstance(condition, str):
                text = condition.strip().removeprefix("${{").removesuffix("}}")
                assert cw._Condition(text, {}).read() in (True, False, None), (file, name)


def test_the_live_settings_hold_what_was_read_and_when() -> None:
    assert cw.REPOSITORY_ACTIONS.enabled is True
    assert cw.REPOSITORY_ACTIONS.read_at == "2026-12-28T16:12:28Z"
    assert "github.get_job_logs" in cw.REPOSITORY_ACTIONS.call
    assert {"agent-core-dev.yaml", "agent-core-prd.yaml"} == cw.DISABLED
    assert frozenset() == cw.MERGE_QUEUE
    # a file with an automatic start of its own rests on a reading
    for file, entry in cw.WORKFLOWS.items():
        if any(entry[branch] != cw.NONE for branch in cw.BRANCHES):
            assert cw.STATES[file].state == cw.ACTIVE, file


def test_the_platform_checks_start_nowhere_by_themselves() -> None:
    assert cw.PLATFORM_CI is False
    for key, entry in cw.PLATFORM_CHECKS.items():
        assert all(entry[branch] == cw.NONE for branch in cw.BRANCHES), key


NEW = "2026-12-01T00:00:00Z"
# A small repository: a push and release workflow the gate dispatches, one the hub dispatches, the gate, a manual one,
# two cancellers calling a skipped workflow, a disabled deploy, a suite with a called workflow, a merge queue workflow
# and one bound to another repository.
RELEASE_IF = (
    "(github.event_name == 'push' && contains(fromJSON('[\"refs/heads/develop\", \"refs/heads/main\"]'), github.ref))"
    " || github.event_name == 'workflow_dispatch'"
    " || (github.event_name == 'pull_request' && github.head_ref == 'staging' && github.base_ref == 'main')"
)
HEAD_INPUT = {"inputs": {"head": {"type": "string"}}}
GATE_SCRIPT = """
# gh workflow run hand.yaml
LIGHT = {
    "build.yml": None,
}
for workflow in LIGHT:
    gh("workflow", "run", workflow)
"""
CANCELLER = {
    "on": {"push": {"branches": ["**", "!develop"]}, "pull_request": {"types": ["closed"]}},
    "jobs": {"a": {"uses": "./.github/workflows/nothing.yml"}},
}
FILES: dict[str, Any] = {
    "build.yml": {
        "on": {
            "push": {"branches": ["develop", "main"]},
            "pull_request": {"branches": ["main"]},
            "workflow_dispatch": HEAD_INPUT,
        },
        "jobs": {"a": {"if": RELEASE_IF}, "b": {"if": RELEASE_IF}},
    },
    "notice.yml": {"on": {"workflow_dispatch": HEAD_INPUT}, "jobs": {"n": {}}},
    "gate.yml": {
        "on": {"issue_comment": {"types": ["created"]}, "schedule": [{"cron": "1 * * * *"}], "workflow_dispatch": None},
        "jobs": {
            "a": {
                "if": "contains(github.event.comment.body, 'First review with ')",
                "steps": [{"uses": "x"}, {"run": GATE_SCRIPT}, {"run": 'gh workflow run suites.yml --ref "$head"'}],
            }
        },
    },
    "hand.yaml": {"on": {"workflow_dispatch": {"inputs": {"x": {"type": "string"}}}}, "jobs": {"a": {}}},
    "cancel-a.yml": CANCELLER,
    "cancel-b.yml": CANCELLER,
    "nothing.yml": {"on": {"workflow_call": None}, "jobs": {"n": {"if": False}}},
    "prd.yml": {"on": {"push": {"branches": ["main"]}}, "jobs": {"d": {}}},
    "suites.yml": {
        "on": {"push": {"branches": ["staging"]}, "workflow_dispatch": None},
        "jobs": {"s": {"if": "github.ref == 'refs/heads/staging'", "uses": "./.github/workflows/suite.yml"}},
    },
    "suite.yml": {"on": {"workflow_call": None, "workflow_dispatch": None}, "jobs": {"a": {}}},
    "queue.yml": {"on": {"merge_group": {"branches": ["develop"]}}, "jobs": {"a": {}}},
    "other.yml": {"on": {"push": None}, "jobs": {"a": {"if": "github.repository == 'Example/other'"}}},
}
NO = {"main": "—", "staging": "—", "develop": "—"}
CELLS = {
    "build.yml": {"main": "push + release PR", "staging": "—", "develop": "push + PR after Review 1"},
    "notice.yml": {**NO, "develop": "PR after Review 1"},
    "gate.yml": {"main": "—", "staging": "—", "develop": "PR after Review 1 + schedule"},
    "hand.yaml": NO,
    "cancel-a.yml": NO,
    "cancel-b.yml": NO,
    "nothing.yml": NO,
    "prd.yml": NO,
    "suites.yml": {"main": "—", "staging": "push + CI dispatch", "develop": "—"},
    "suite.yml": {"main": "—", "staging": "push + CI dispatch", "develop": "—"},
    "queue.yml": {"main": "—", "staging": "—", "develop": "merge queue"},
    "other.yml": NO,
}
DISPATCHES = (("gate.yml", "suites.yml", "staging"),)
HUB = ("notice.yml",)
SETTINGS: dict[str, Any] = {
    "disabled": frozenset({"prd.yml"}),
    "merge_queue": frozenset({"develop"}),
    "dispatches": DISPATCHES,
    "hub": HUB,
}
STATES = {file: cw.State(cw.ACTIVE, NEW) for file in FILES} | {"prd.yml": cw.State("disabled_manually", "2026-12-01")}
WORKFLOWS = {file: {**cells, "digest": cw.digest_of(FILES[file])} for file, cells in CELLS.items()}
# Two checks of .agent/ci.json, a light one and a heavy one.
CI = {"checks": [{"name": "lint", "kind": "light"}, {"name": "suite", "kind": "heavy"}]}
PLATFORM = {"agent/lint": {**NO, "kind": "light"}, "agent/suite": {**NO, "kind": "heavy"}}
OPTS: dict[str, Any] = {
    "states": STATES,
    "workflows": WORKFLOWS,
    "merge_queue": SETTINGS["merge_queue"],
    "dispatches": DISPATCHES,
    "hub": HUB,
    "ci": CI,
    "platform": PLATFORM,
    "platform_ci": False,
}


def check(files: dict[str, Any] | None = None, **opts: Any) -> list[str]:
    return cw.check_records(FILES if files is None else files, **{**OPTS, **opts})


def has(errors: list[str], part: str) -> None:
    assert any(part in error for error in errors), (part, errors)


def without(records: dict[str, Any], key: str) -> dict[str, Any]:
    return {name: value for name, value in records.items() if name != key}


def entry(file: str, cells: dict[str, str], doc: Any = None) -> list[str]:
    files = FILES if doc is None else {**FILES, file: doc}
    return cw.check_entry(file, files, {**cells, "digest": cw.digest_of(files[file])}, **SETTINGS)


def test_correct_records_pass() -> None:
    assert check() == []


def test_a_file_without_an_entry_or_an_entry_without_a_file_fails() -> None:
    has(check(workflows=without(WORKFLOWS, "hand.yaml")), "WORKFLOWS has no entry for hand.yaml")
    has(check(workflows={**WORKFLOWS, "gone.yml": {**NO, "digest": ""}}), "WORKFLOWS entry gone.yml has no file")
    has(check(states=without(STATES, "hand.yaml")), "STATES has no entry for hand.yaml")
    has(check(states={**STATES, "gone.yml": cw.State("active", NEW)}), "STATES entry gone.yml has no file")


def test_a_state_needs_the_time_it_was_read() -> None:
    bad: list[tuple[str, str | None]] = [("active", None), ("active", ""), ("active", "yesterday"), ("", NEW)]
    for state, read_at in [*bad, ("disabled", None)]:
        errors = check(states={**STATES, "hand.yaml": cw.State(state, read_at)})
        has(errors, "STATES entry hand.yaml needs a state and the time it was read")
    # nobody read the state: only a file without an automatic cell may say so, and it names no time
    assert check(states={**STATES, "hand.yaml": cw.State(cw.UNREAD, None)}) == []
    has(check(states={**STATES, "hand.yaml": cw.State(cw.UNREAD, NEW)}), "hand.yaml was not read, but names")
    has(check(states={**STATES, "build.yml": cw.State(cw.UNREAD, None)}), "build.yml was not read, but its cells")


def test_a_workflow_whose_state_is_not_active_starts_nowhere() -> None:
    assert cw.disabled_of(STATES) == {"prd.yml"}
    has(check(states={**STATES, "prd.yml": cw.State("active", NEW)}), 'prd.yml main: the YAML gives "push"')
    off = {**STATES, "build.yml": cw.State("disabled_inactivity", NEW)}
    has(check(states=off), 'build.yml main: the YAML gives "—"')


@pytest.mark.parametrize(
    "change",
    [
        lambda d: {**d, "on": {**d["on"], "push": {"branches": ["develop"]}}},
        lambda d: {**d, "on": {**d["on"], "push": {"branches": ["develop", "main"], "paths": ["a"]}}},
        lambda d: {**d, "on": {**d["on"], "schedule": [{"cron": "1 * * * *"}]}},
        lambda d: {**d, "on": {**d["on"], "workflow_dispatch": None}},
        lambda d: {**d, "jobs": {**d["jobs"], "b": {"if": "github.ref == 'refs/heads/main'"}}},
        lambda d: {**d, "jobs": {"a": d["jobs"]["a"]}},
        lambda d: {**d, "jobs": {**d["jobs"], "b": {"uses": "./.github/workflows/suite.yml"}}},
        lambda d: {**d, "jobs": {**d["jobs"], "a": {"if": RELEASE_IF, "steps": [{"run": "gh workflow run x.yml"}]}}},
    ],
)
def test_changed_startup_logic_fails_by_its_digest(change: Any) -> None:
    has(check({**FILES, "build.yml": change(FILES["build.yml"])}), "build.yml: triggers, job conditions, calls")


def test_a_canceller_that_starts_to_work_fails() -> None:
    working = {**FILES, "nothing.yml": {"on": {"workflow_call": None}, "jobs": {"n": {"if": True}}}}
    errors = check(working)
    has(errors, "nothing.yml: triggers")
    has(errors, 'cancel-a.yml main: the YAML gives "PR + push"')  # closing a pull request starts it too
    has(errors, 'cancel-b.yml develop: the YAML gives "PR"')


def gate_with(script: str) -> dict[str, Any]:
    """The fixture's gate with another dispatch script beside the one for suites.yml."""
    gate = FILES["gate.yml"]
    job = gate["jobs"]["a"]
    return {**gate, "jobs": {"a": {**job, "steps": [{"run": script}, job["steps"][2]]}}}


def test_a_stale_dispatch_fails() -> None:
    # the gate no longer dispatches the file
    gate = gate_with(GATE_SCRIPT.replace('    "build.yml": None,\n', ""))
    workflows = {**WORKFLOWS, "gate.yml": {**CELLS["gate.yml"], "digest": cw.digest_of(gate)}}
    has(check({**FILES, "gate.yml": gate}, workflows=workflows), 'build.yml develop: the YAML gives "push"')
    # the hub no longer dispatches the file
    has(check(hub=()), 'notice.yml develop: the YAML gives "—"')
    # the file no longer takes the input `head`
    notice = {"on": {"workflow_dispatch": None}, "jobs": {"n": {}}}
    errors = check({**FILES, "notice.yml": notice})
    has(errors, 'notice.yml develop: the YAML gives "—"')
    has(errors, "HUB_DISPATCHES names notice.yml, which declares no workflow_dispatch input head")
    has(check(hub=("notice.yml", "gone.yml")), "HUB_DISPATCHES names gone.yml")


def test_the_recorded_dispatches_are_those_of_the_workflow_files() -> None:
    errors = check(dispatches=())
    has(errors, "DISPATCHES lacks gate.yml -> suites.yml")
    has(errors, 'suites.yml staging: the YAML gives "push"')
    extra = (*DISPATCHES, ("gate.yml", "hand.yaml", "develop"), ("gone.yml", "suites.yml", "staging"))
    errors = check(dispatches=extra)
    has(errors, "DISPATCHES names gate.yml -> hand.yaml, which gate.yml does not dispatch")
    has(errors, "DISPATCHES names gone.yml -> suites.yml, which gone.yml does not dispatch")
    has(errors, 'hand.yaml develop: the YAML gives "CI dispatch"')
    has(check(dispatches=(("gate.yml", "suites.yml", "feature"),)), "DISPATCHES names the branch feature")
    has(check(dispatches=(("gate.yml", "queue.yml", "develop"),)), "queue.yml, which has no workflow_dispatch")


def test_manual_disabled_foreign_and_skip_only_workflows_marked_as_automatic_fail() -> None:
    has(entry("hand.yaml", {**NO, "develop": "push"}), 'hand.yaml develop: the YAML gives "—"')
    has(entry("prd.yml", {**NO, "main": "push"}), 'prd.yml main: the YAML gives "—"')
    has(entry("cancel-a.yml", {**NO, "staging": "push + PR"}), 'cancel-a.yml staging: the YAML gives "—"')
    has(entry("other.yml", {**NO, "develop": "push"}), 'other.yml develop: the YAML gives "—"')
    has(entry("hand.yaml", {**NO, "main": "manual"}), 'unknown label "manual"')
    has(entry("prd.yml", {**NO, "main": "disabled"}), 'unknown label "disabled"')


def test_branch_cells_that_contradict_the_yaml_fail() -> None:
    for file, cells in CELLS.items():
        assert entry(file, cells) == [], file
    has(entry("build.yml", {**CELLS["build.yml"], "main": "push + PR"}), "build.yml main: the YAML gives")
    has(entry("build.yml", {**CELLS["build.yml"], "develop": "push"}), "build.yml develop")
    has(entry("build.yml", {**CELLS["build.yml"], "staging": "push"}), 'build.yml staging: the YAML gives "—"')
    has(entry("gate.yml", {**CELLS["gate.yml"], "develop": "comment + schedule"}), "gate.yml develop")
    has(entry("gate.yml", {**CELLS["gate.yml"], "main": "schedule"}), "gate.yml main")
    has(entry("suites.yml", {**CELLS["suites.yml"], "staging": "push"}), "suites.yml staging")
    has(entry("suite.yml", {**CELLS["suite.yml"], "main": "push"}), "suite.yml main")
    has(entry("build.yml", {**CELLS["build.yml"], "main": "push + push"}), "a label repeats")
    stale = {**FILES["build.yml"], "on": {**FILES["build.yml"]["on"], "push": {"branches": ["develop"]}}}
    has(entry("build.yml", CELLS["build.yml"], stale), 'build.yml main: the YAML gives "release PR"')
    has(cw.check_entry("hand.yaml", FILES, {**NO, "digest": "x"}, **SETTINGS), "digest")


def labels(file: str, doc: Any, branch: str, **settings: Any) -> set[str]:
    return cw.expected_labels(file, {**FILES, file: doc}, branch, **{**SETTINGS, **settings})


def test_expected_labels_reads_triggers_conditions_calls_dispatches_and_settings() -> None:
    doc = {
        "on": {
            "push": {"branches-ignore": ["main"]},
            "pull_request": None,
            "issue_comment": None,
            "workflow_run": {"workflows": ["x"]},
        },
        "jobs": {"a": {}},
    }
    jobs = {"a": None}
    assert labels("x.yml", doc, "main") == {"PR"}
    assert labels("x.yml", doc, "staging") == {"push", "PR"}
    assert labels("x.yml", doc, "develop") == {"push", "PR", "comment", "CI run"}
    assert labels("x.yml", {"on": "push", "jobs": jobs}, "main") == {"push"}
    assert labels("x.yml", {"on": ["workflow_dispatch"], "jobs": jobs}, "develop") == set()
    assert labels("x.yml", {}, "develop") == set()
    assert labels("queue.yml", FILES["queue.yml"], "develop", merge_queue=frozenset()) == set()
    assert labels("suites.yml", FILES["suites.yml"], "staging", dispatches=()) == {"push"}
    assert labels("suite.yml", FILES["suite.yml"], "staging", dispatches=()) == {"push"}
    no_dispatch = {"on": {"push": {"branches": ["staging"]}}, "jobs": jobs}
    assert labels("suites.yml", no_dispatch, "staging") == {"push"}
    mine = {"on": {"push": None}, "jobs": {"a": {"if": f"github.repository == '{cw.REPOSITORY}'"}}}
    assert labels("x.yml", mine, "main") == {"push"}
    assert labels("x.yml", {"on": {"push": {"branches": ["**", "!main"]}}, "jobs": jobs}, "main") == set()
    assert labels("x.yml", {"on": {"push": {"branches": ["**", "!main"]}}, "jobs": jobs}, "develop") == {"push"}
    assert labels("notice.yml", FILES["notice.yml"], "main") == set()
    assert labels("notice.yml", FILES["notice.yml"], "develop") == {"PR after Review 1"}


def test_a_pull_request_trigger_that_starts_no_work_gives_no_label() -> None:
    jobs: dict[str, Any] = {"a": {}}
    assert labels("x.yml", {"on": {"pull_request_target": None}, "jobs": jobs}, "main") == {"PR"}
    for types in (["closed"], "closed"):
        closed = {"pull_request": {"types": types}}
        assert labels("x.yml", {"on": closed, "jobs": jobs}, "main") == {"PR"}
        assert labels("x.yml", {"on": closed, "jobs": {"a": {"if": False}}}, "main") == set()
    opened = {"on": {"pull_request": {"types": ["opened", "closed"]}}, "jobs": jobs}
    assert labels("x.yml", opened, "main") == {"PR"}
    push_only = {"on": {"pull_request": None, "push": None}, "jobs": {"a": {"if": "github.event_name == 'push'"}}}
    assert labels("x.yml", push_only, "main") == {"push"}


def test_a_job_condition_that_excludes_the_event_gives_no_label() -> None:
    def only(event: str) -> dict[str, Any]:
        on = dict.fromkeys(("push", "schedule", "issue_comment", "workflow_run", "merge_group"))
        return {"on": on, "jobs": {"a": {"if": f"github.event_name == '{event}'"}}}

    assert labels("x.yml", only("push"), "develop") == {"push"}
    assert labels("x.yml", only("schedule"), "develop") == {"schedule"}
    assert labels("x.yml", only("issue_comment"), "develop") == {"comment"}
    assert labels("x.yml", only("workflow_run"), "develop") == {"CI run"}
    assert labels("x.yml", only("merge_group"), "develop") == {"merge queue"}
    assert labels("x.yml", only("workflow_dispatch"), "develop") == set()
    # a dispatch counts only on a branch the job accepts
    main_only = {**FILES["suites.yml"], "jobs": {"s": {"if": "github.ref == 'refs/heads/main'"}}}
    assert labels("suites.yml", main_only, "staging") == set()


def test_a_release_pull_request_is_the_label_only_when_every_job_requires_it() -> None:
    def of(*conditions: Any) -> dict[str, Any]:
        return {"on": {"pull_request": None}, "jobs": {str(n): {"if": c} for n, c in enumerate(conditions)}}

    release = "github.head_ref == 'staging' && github.base_ref == 'main'"
    event = "github.event.pull_request.base.ref == 'staging' && github.event.pull_request.head.ref == 'develop'"
    assert labels("x.yml", of(release), "main") == {"release PR"}
    assert labels("x.yml", of(release), "staging") == set()
    assert labels("x.yml", of(event), "staging") == {"release PR"}
    assert labels("x.yml", of(release, release), "main") == {"release PR"}
    assert labels("x.yml", of(release, None), "main") == {"PR"}
    # a negated release condition runs for every other pull request
    assert labels("x.yml", of(f"!({release})"), "main") == {"PR"}
    # another head than that of the release is no release pull request
    assert labels("x.yml", of("github.head_ref == 'hotfix'"), "main") == {"PR"}


@pytest.mark.parametrize(
    ("condition", "label"),
    [
        ("github.head_ref == 'staging'", "release PR"),
        ("'staging' == github.head_ref && github.run_number > 5", "release PR"),
        ("!(github.head_ref != 'staging')", "release PR"),
        # another head beside that of the release
        ("github.head_ref == 'staging' || github.head_ref == 'hotfix'", "PR"),
        ("github.base_ref == 'main' && (github.head_ref == 'hotfix' || github.head_ref == 'staging')", "PR"),
        ('contains(fromJSON(\'["staging", "hotfix"]\'), github.head_ref)', "PR"),
        # a condition that excludes some heads, or decides by a part of the name or by what is not known, proves nothing
        ("github.head_ref != 'another-branch'", "PR"),
        ("startsWith(github.head_ref, 'staging')", "PR"),
        ("contains(github.head_ref, 'stag')", "PR"),
        ("github.head_ref == 'staging' || github.actor == 'x'", "PR"),
        # the pull request of a number may have any head
        ("github.head_ref == 'staging' || github.ref == 'refs/pull/42/merge'", "PR"),
        ("github.head_ref == 'staging' || github.ref == 'refs/pull/1/merge'", "PR"),
        ("github.head_ref == 'staging' || github.ref != 'refs/pull/42/merge'", "PR"),
        ("github.head_ref == 'staging' || startsWith(github.ref, 'refs/pull/42/')", "PR"),
        ("github.head_ref == 'staging' || contains(github.ref, '/42/')", "PR"),
        ("github.head_ref == 'staging' || contains(fromJSON('[\"refs/pull/42/merge\"]'), github.ref)", "PR"),
        ("github.head_ref == 'staging' && github.ref == 'refs/pull/42/merge'", "release PR"),
        # no pull request has the ref of a branch
        ("github.head_ref == 'staging' || github.ref == 'refs/heads/main'", "release PR"),
        ("github.head_ref == 'staging' && (", "PR"),
    ],
)
def test_only_a_condition_that_refuses_every_other_head_gives_the_release_label(condition: str, label: str) -> None:
    doc = {"on": {"pull_request": None}, "jobs": {"a": {"if": condition}}}
    assert labels("x.yml", doc, "main") == {label}


def test_a_called_workflow_takes_the_labels_of_the_jobs_that_call_it() -> None:
    call = {"uses": "./.github/workflows/suite.yml"}
    caller = {
        "on": {"push": None, "schedule": []},
        "jobs": {"s": {**call, "if": "github.event_name == 'schedule'"}, "other": {}},
    }
    files = {**without(FILES, "suites.yml"), "caller.yml": caller}
    settings = {**SETTINGS, "dispatches": ()}
    assert cw.expected_labels("caller.yml", files, "develop", **settings) == {"push", "schedule"}
    assert cw.expected_labels("suite.yml", files, "develop", **settings) == {"schedule"}


@pytest.mark.parametrize(
    ("condition", "event", "branch", "allowed"),
    [
        (None, "push", "main", True),
        (True, "push", "main", True),
        (False, "push", "main", False),
        ("false", "push", "main", False),
        ("${{ false }}", "push", "main", False),
        (RELEASE_IF, "push", "develop", True),
        (RELEASE_IF, "push", "staging", False),
        (RELEASE_IF, "schedule", "develop", False),
        ("github.event_name != 'issue_comment' || x", "schedule", "develop", True),
        ("github.event_name != 'issue_comment' || x", "issue_comment", "develop", True),
        ("github.event_name != 'issue_comment'", "issue_comment", "develop", False),
        ("github.event_name != 'issue_comment'", "schedule", "develop", True),
        ("github.ref == 'refs/heads/main'", "push", "develop", False),
        ("github.ref == 'refs/heads/main'", "push", "main", True),
        ("github.ref == 'refs/heads/main'", "pull_request", "main", False),
        # the number of a pull request is not known, the rest of its ref is
        ("github.ref == 'refs/pull/42/merge'", "pull_request", "main", True),
        ("github.ref != 'refs/pull/42/merge'", "pull_request", "main", True),
        ("'REFS/pull/42/merge' == github.ref", "pull_request", "main", True),
        ("github.ref == 'refs/pull/42/head'", "pull_request", "main", False),
        ("github.ref != 'refs/heads/main'", "pull_request", "main", True),
        ("startsWith(github.ref, 'refs/pull/')", "pull_request", "main", True),
        ("!startsWith(github.ref, 'refs/pull/')", "pull_request", "main", False),
        ("!startsWith(github.ref, 'refs/pull/4')", "pull_request", "main", True),
        ("startsWith(github.ref, 'refs/heads/v4')", "pull_request", "main", False),
        ("contains(github.ref, 'main')", "pull_request", "main", False),
        ("contains(github.ref, '/42/')", "pull_request", "main", True),
        ("contains(fromJSON('[\"refs/heads/main\"]'), github.ref)", "pull_request", "main", False),
        ("contains(fromJSON('[\"refs/pull/42/merge\"]'), github.ref)", "pull_request", "main", True),
        ("github.ref != 'refs/heads/main'", "push", "main", False),
        ("github.ref != 'refs/heads/main'", "push", "develop", True),
        ("github.ref == 'refs/heads/a' || github.ref == 'refs/heads/main'", "push", "main", True),
        ("always() && github.event_name == 'push'", "schedule", "develop", False),
        ("${{ !cancelled() && needs.a.result == 'success' }}", "push", "main", True),
        ("startsWith(github.ref, 'refs/heads/gh-readonly-queue/develop/')", "merge_group", "develop", True),
        ("startsWith(github.ref, 'refs/heads/gh-readonly-queue/develop/')", "push", "develop", False),
        ("contains(github.ref, 'main')", "push", "develop", False),
        ("contains(github.event_name, 'PUSH')", "push", "develop", True),
        ("contains(fromJSON('{}'), 'a')", "push", "main", True),
        ("github.event_name == 'it''s'", "push", "main", False),
        ("github.run_number > 5", "push", "main", True),
        ("github.event_name && !(github.event_name == 'push')", "push", "main", False),
        # what cannot be read is shown rather than hidden
        ("github.event_name == 'push' && (", "schedule", "develop", True),
        ("(github.event_name == 'push'", "schedule", "develop", True),
        ("github.event_name == 'push' 'x'", "schedule", "develop", True),
        ("== 'push'", "schedule", "develop", True),
        ("inputs['a'] == \"b\"", "push", "main", True),
    ],
)
def test_condition_allows_reads_event_names_refs_and_functions(
    condition: Any, event: str, branch: str, allowed: bool
) -> None:
    assert cw.condition_allows(condition, event, branch) is allowed


def test_parse_cell_reads_labels_or_none() -> None:
    assert cw.parse_cell("—") == (set(), None)
    assert cw.parse_cell("push + PR") == ({"push", "PR"}, None)
    assert 'unknown label "push, PR"' in str(cw.parse_cell("push, PR")[1])
    assert 'unknown label ""' in str(cw.parse_cell("")[1])


def test_digest_of_covers_on_every_job_condition_call_and_dispatch_and_nothing_else() -> None:
    doc = {"name": "x", "on": {"push": {"branches": ["a"]}}, "jobs": {"j": {"if": "x", "steps": [{"run": "y"}]}}}
    assert len(cw.digest_of(doc)) == 16
    assert cw.digest_of(doc) == cw.digest_of({**doc, "name": "y", "jobs": {"j": {"if": "x", "steps": [{"run": "z"}]}}})
    assert cw.digest_of({"on": {"b": 1, "a": 2}}) == cw.digest_of({"on": {"a": 2, "b": 1}})
    assert cw.digest_of(doc) != cw.digest_of({**doc, "jobs": {"j": {}}})
    assert cw.digest_of(doc) != cw.digest_of({**doc, "jobs": {"j": {"if": "x", "uses": "./a.yml"}}})
    dispatching = {"if": "x", "steps": [{"run": "gh workflow run a.yml"}]}
    assert cw.digest_of(doc) != cw.digest_of({**doc, "jobs": {"j": dispatching}})
    assert cw.digest_of({"on": "push"}) != cw.digest_of({"on": ["push"]})
    assert cw.digest_of({True: "push"}) == cw.digest_of({"on": "push"})
    assert cw.digest_of({}) == cw.digest_of({"on": None, "jobs": {}})


def test_dispatches_of_reads_the_calls_and_lists_of_a_script_that_dispatches() -> None:
    def of(**step: Any) -> list[str]:
        return cw.dispatches_of({"jobs": {"a": {"steps": [{}, step]}, "b": None}})

    assert cw.dispatches_of(FILES["gate.yml"]) == ["build.yml", "suites.yml"]
    assert of(run="gh workflow run b.yml\ngh workflow run a.yaml -f x=1\ngh workflow run b.yml") == ["a.yaml", "b.yml"]
    assert of(run="  # gh workflow run a.yml") == []
    assert of(run='gh api "repos/x/y/actions/workflows/a.yml/dispatches"') == ["a.yml"]
    assert of(run='LIGHT = {\n  "a.yml": None,\n}') == []
    script = "const WORKFLOWS = ['a.yml', 'b.yaml'];"
    assert of(**{"with": {"script": script}}) == []
    assert of(**{"with": {"script": f"{script}\nawait github.rest.actions.createWorkflowDispatch(x);"}}) == [
        "a.yml",
        "b.yaml",
    ]


def test_dispatched_files_are_those_that_take_the_input_head() -> None:
    assert cw.dispatched_files(FILES, HUB) == {"build.yml", "notice.yml"}
    assert cw.dispatched_files(FILES, ("hand.yaml", "gone.yml")) == {"build.yml"}
    assert cw.takes_head(FILES["notice.yml"])
    assert not cw.takes_head(FILES["hand.yaml"])
    assert not cw.takes_head({})


def test_is_manual_only_is_canceller_and_other_repository_read_the_yaml() -> None:
    assert cw.is_manual_only(FILES["hand.yaml"])
    assert cw.is_manual_only({"on": "workflow_dispatch"})
    assert not cw.is_manual_only({"on": ["workflow_dispatch", "push"]})
    assert not cw.is_manual_only({})
    assert cw.is_canceller(CANCELLER, FILES)
    assert cw.is_canceller({"jobs": {"a": {"if": "false"}}}, FILES)
    assert not cw.is_canceller(CANCELLER, {})
    assert not cw.is_canceller({"jobs": {"a": {"uses": "./.github/workflows/x.yml"}}}, {"x.yml": {"jobs": {"a": {}}}})
    loop = {"jobs": {"a": {"uses": "./.github/workflows/loop.yml"}}}
    assert not cw.is_canceller(loop, {"loop.yml": loop})
    assert not cw.is_canceller({"jobs": {}}, FILES)
    assert not cw.is_canceller(FILES["build.yml"], FILES)
    assert cw.other_repository(FILES["other.yml"])
    assert not cw.other_repository({"jobs": {"a": {"if": f"github.repository == '{cw.REPOSITORY}'"}}})
    assert not cw.other_repository({"jobs": {}})
    assert not cw.other_repository(FILES["build.yml"])


def test_a_missing_or_extra_platform_check_fails() -> None:
    has(check(ci={"checks": CI["checks"][:1]}), "PLATFORM_CHECKS entry agent/suite has no check")
    extra = {"checks": [*CI["checks"], {"name": "more", "kind": "heavy"}]}
    has(check(ci=extra), "PLATFORM_CHECKS has no entry for agent/more")
    has(check(ci=None), ".agent/ci.json is needed to check PLATFORM_CHECKS")
    assert cw.check_platform(None, {}) == []


def test_a_changed_kind_or_an_automatic_cell_of_a_platform_check_fails() -> None:
    to_heavy = {"checks": [{"name": "lint", "kind": "heavy"}, CI["checks"][1]]}
    has(check(ci=to_heavy), "agent/lint: kind heavy in .agent/ci.json, light in PLATFORM_CHECKS")
    no_kind = {"checks": [CI["checks"][0], {"name": "suite"}]}
    assert check(ci=no_kind) == []
    to_light = {"checks": [CI["checks"][0], {"name": "suite", "kind": "light"}]}
    has(check(ci=to_light), "agent/suite: kind light in .agent/ci.json")
    manual = {**PLATFORM, "agent/suite": {**PLATFORM["agent/suite"], "develop": "manual"}}
    has(check(platform=manual), 'agent/suite develop: the controller gives "—", the cell "manual"')
    pushed = {**PLATFORM, "agent/lint": {**PLATFORM["agent/lint"], "staging": "push"}}
    has(check(platform=pushed), 'agent/lint staging: the controller gives "—"')


# the cells of a light check while the controller serves the repository with its one release rule develop>staging
SERVED = {"main": "PR after Review 1", "staging": "release PR + PR after Review 1", "develop": "PR after Review 1"}


def test_a_served_repository_gives_its_light_checks_the_review_and_release_starts() -> None:
    served = {**PLATFORM, "agent/lint": {**SERVED, "kind": "light"}}
    assert check(platform=served, platform_ci=True) == []
    has(check(platform_ci=True), 'agent/lint develop: the controller gives "PR after Review 1", the cell "—"')
    has(check(platform=served), 'agent/lint main: the controller gives "—", the cell "PR after Review 1"')
    # the controller filters no base, so the release pull request is not the only start on staging
    release = {**served, "agent/lint": {**served["agent/lint"], "staging": "release PR"}}
    has(check(platform=release, platform_ci=True), "agent/lint staging: the controller gives")
    assert cw.platform_labels("light", "develop", on=True) == {"PR after Review 1"}
    assert cw.platform_labels("light", "main", on=True) == {"PR after Review 1"}
    assert cw.platform_labels("light", "staging", on=True) == {"release PR", "PR after Review 1"}
    assert cw.platform_labels("heavy", "develop", on=True) == set()
    assert cw.platform_labels("light", "develop", on=False) == set()
