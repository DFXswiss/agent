"""The CI workflow table docs/ci-workflows.md matches the workflow files one to one.

tests/platform/ci_workflows.py names every rule, the live settings with their readings, the samples with their windows
and the measurement method. The first tests check the real repository; the others prove each rule with a table, a
workflow or a sample that breaks it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from agent_hub.coordinator import light
from tests.platform import ci_workflows as cw

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_DIR = ROOT / ".github" / "workflows"
TABLE = ROOT / "docs" / "ci-workflows.md"


def repo_files() -> dict[str, Any]:
    return {
        path.name: yaml.safe_load(path.read_text(encoding="utf-8"))
        for path in sorted(WORKFLOW_DIR.iterdir())
        if path.suffix in (".yml", ".yaml")
    }


def repo_ci() -> dict[str, Any]:
    ci: dict[str, Any] = json.loads((ROOT / ".agent" / "ci.json").read_text(encoding="utf-8"))
    return ci


def test_the_table_matches_every_workflow_file_of_the_repository() -> None:
    files = repo_files()
    assert files
    table = TABLE.read_text(encoding="utf-8")
    assert cw.check_table(table, files, ci=repo_ci()) == []
    # without .agent/ci.json the platform checks cannot be confirmed
    has(cw.check_table(table, files), ".agent/ci.json is needed to check PLATFORM_CHECKS")
    assert all(len(entry["digest"]) == 16 for entry in cw.WORKFLOWS.values())
    assert cw.BRANCHES == ("main", "staging", "develop")
    assert cw.DEFAULT_BRANCH == "develop"
    assert cw.DYNAMIC == {}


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
        assert all(file not in records for records in (files, cw.WORKFLOWS, cw.STATES, cw.PRIMARY, cw.FALLBACK)), file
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


def test_no_measured_runtime_is_recorded_and_the_table_shows_none() -> None:
    files = repo_files()
    assert set(cw.PRIMARY) == set(files)
    assert set(cw.FALLBACK) == {file for file, doc in files.items() if not cw.is_canceller(doc, files)}
    assert not any(cw.PRIMARY.values())
    assert not any(cw.FALLBACK.values())
    assert cw.OBSOLETE == {}
    assert cw.SAMPLE_COUNTS == {}
    rows, errors = cw.parse_table(TABLE.read_text(encoding="utf-8"))
    assert errors == []
    assert {row[-1] for _, row in rows} == {cw.NONE}


def test_the_real_windows_do_not_overlap() -> None:
    assert cw.FALLBACK_FROM < cw.FALLBACK_CUTOFF < cw.PRIMARY_FROM < cw.PRIMARY_CUTOFF
    assert cw.WINDOWS == {
        "PRIMARY": (cw.PRIMARY_FROM, cw.PRIMARY_CUTOFF),
        "FALLBACK": (cw.FALLBACK_FROM, cw.FALLBACK_CUTOFF),
    }


def test_the_platform_checks_keep_their_provenance_and_start_nowhere_by_themselves() -> None:
    assert cw.PLATFORM_CUTOFF == "2026-12-17T23:39:47Z"
    assert set(cw.PLATFORM_SAMPLES) == set(cw.PLATFORM_CHECKS)
    assert not any(cw.PLATFORM_SAMPLES.values())
    assert cw.PLATFORM_CI is False
    for key, entry in cw.PLATFORM_CHECKS.items():
        assert all(entry[branch] == cw.NONE for branch in cw.BRANCHES), key


# created_at inside the PRIMARY (NEW) and the FALLBACK (OLD) window
NEW = "2026-12-01T00:00:00Z"
OLD = "2026-11-01T00:00:00Z"
# A small repository: a push and release workflow the gate dispatches, one the hub dispatches, the gate, a manual one,
# two cancellers calling a skipped workflow, a disabled deploy, a suite with a called workflow, a merge queue workflow,
# one bound to another repository and a GitHub-managed workflow.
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
PRIMARY: dict[str, tuple[cw.Run, ...]] = {
    **dict.fromkeys(FILES, ()),
    "build.yml": ((2, "push", 60, NEW), (1, "push", 59, NEW)),
    "gate.yml": ((3, "schedule", 2, NEW),),
    "dynamic/q": ((7, "pull_request", 1, NEW),),
}
FALLBACK: dict[str, tuple[cw.Run, ...]] = {
    "notice.yml": (),
    "hand.yaml": ((4, "workflow_dispatch", 1, OLD),),
    "prd.yml": ((8, "push", 3600, OLD),),
    "suites.yml": (),
    "suite.yml": ((6, "workflow_dispatch", 30, OLD), (5, "pull_request", 999, OLD)),
    "queue.yml": (),
    "other.yml": (),
}
COUNTS = {"build.yml": 2, "gate.yml": 1, "hand.yaml": 1, "prd.yml": 1, "suite.yml": 1, "dynamic/q": 1}
DYNAMIC = {"dynamic/q": {"name": "Q (GitHub-managed)", "main": "—", "staging": "—", "develop": "PR"}}
WORKFLOWS = {file: {**cells, "digest": cw.digest_of(FILES[file])} for file, cells in CELLS.items()}
# Two checks of .agent/ci.json, a light one with a sample and a heavy one without.
CI = {"checks": [{"name": "lint", "kind": "light"}, {"name": "suite", "kind": "heavy"}]}
PLATFORM = {"agent/lint": {**NO, "kind": "light"}, "agent/suite": {**NO, "kind": "heavy"}}
PLATFORM_SAMPLES: dict[str, tuple[cw.PlatformRun, ...]] = {
    "agent/lint": ((NEW, "agent/lint", 30, 5, "develop", 11),),
    "agent/suite": (),
}
OPTS: dict[str, Any] = {
    "states": STATES,
    "primary": PRIMARY,
    "fallback": FALLBACK,
    "obsolete": {},
    "counts": COUNTS,
    "dynamic": DYNAMIC,
    "workflows": WORKFLOWS,
    "actions_enabled": True,
    "merge_queue": SETTINGS["merge_queue"],
    "dispatches": DISPATCHES,
    "hub": HUB,
    "ci": CI,
    "platform": PLATFORM,
    "platform_samples": PLATFORM_SAMPLES,
    "platform_ci": False,
}
L = "../.github/workflows/"
C = "../.agent/ci.json"
ROW = {
    "build": f"| [Build]({L}build.yml) | push + release PR | — | push + PR after Review 1 | 01:00 |",
    "notice": f"| [Notice]({L}notice.yml) | — | — | PR after Review 1 | — |",
    "gate": f"| [Gate]({L}gate.yml) | — | — | PR after Review 1 + schedule | 00:02 |",
    "hand": f"| [Hand]({L}hand.yaml) | — | — | — | 00:01 |",
    "cancel": f"| Cancel: [a]({L}cancel-a.yml), [b]({L}cancel-b.yml), [n]({L}nothing.yml) | — | — | — | — |",
    "prd": f"| [PRD]({L}prd.yml) | — | — | — | 60:00 |",
    "suites": f"| [Suites]({L}suites.yml) | — | push + CI dispatch | — | — |",
    "suite": f"| [Suite]({L}suite.yml) | — | push + CI dispatch | — | 00:30 |",
    "queue": f"| [Queue]({L}queue.yml) | — | — | merge queue | — |",
    "other": f"| [Other]({L}other.yml) | — | — | — | — |",
    "dyn": "| Q (GitHub-managed) | — | — | PR | 00:01 |",
    "lint": f"| [agent/lint]({C}) | — | — | — | 00:30 |",
    "check": f"| [agent/suite]({C}) | — | — | — | — |",
}
HEAD = ["| " + " | ".join(cw.HEADER) + " |", "| --- | --- | --- | --- | --- |"]


def md(rows: list[str] | None = None) -> str:
    return "\n".join([*HEAD, *(list(ROW.values()) if rows is None else rows), ""])


def others(name: str) -> list[str]:
    return [row for key, row in ROW.items() if key != name]


def replaced(name: str, old: str, new: str) -> str:
    assert old in ROW[name], (name, old)
    return md([ROW[name].replace(old, new), *others(name)])


def check(text: str, files: dict[str, Any] | None = None, **opts: Any) -> list[str]:
    return cw.check_table(text, FILES if files is None else files, **{**OPTS, **opts})


def has(errors: list[str], part: str) -> None:
    assert any(part in error for error in errors), (part, errors)


def lacks(errors: list[str], part: str) -> None:
    assert not any(part in error for error in errors), (part, errors)


def without(records: dict[str, Any], key: str) -> dict[str, Any]:
    return {name: value for name, value in records.items() if name != key}


def entry(file: str, cells: dict[str, str], doc: Any = None) -> list[str]:
    files = FILES if doc is None else {**FILES, file: doc}
    return cw.check_entry(file, files, {**cells, "digest": cw.digest_of(files[file])}, **SETTINGS)


def test_a_correct_table_passes_also_without_the_closing_pipe() -> None:
    assert check(md()) == []
    assert check(replaced("dyn", "00:01 |", "00:01")) == []


def test_a_workflow_file_in_no_row_fails_also_one_of_a_combined_row() -> None:
    has(check(md(others("build"))), "missing row for build.yml")
    has(check(replaced("cancel", f", [b]({L}cancel-b.yml)", "")), "missing row for cancel-b.yml")


def test_a_link_to_no_workflow_file_or_an_unknown_row_without_link_fails() -> None:
    has(check(md([*ROW.values(), ROW["build"].replace("build.yml", "gone.yml")])), "gone.yml is no file")
    has(check(replaced("build", f"{L}build.yml", "build.yml")), "link build.yml is not")
    has(check(replaced("build", f"{L}build.yml", f"{L}build.json")), "is not")
    has(check(replaced("dyn", "Q (GitHub-managed)", "Old")), '"Old" links no workflow file')
    has(check(md(others("dyn"))), "missing row for dynamic/q")


def test_a_file_in_two_rows_fails() -> None:
    has(check(md([*ROW.values(), ROW["build"]])), "build.yml is in two rows")
    has(check(md([*ROW.values(), ROW["dyn"]])), "dynamic/q is in two rows")


def test_a_swapped_missing_or_changed_branch_cell_fails() -> None:
    swapped = f"| [Build]({L}build.yml) | push + PR after Review 1 | — | push + release PR | 01:00 |"
    errors = check(md([swapped, *others("build")]))
    has(errors, "main of build.yml must be: push + release PR")
    has(errors, "develop of build.yml must be: push + PR after Review 1")
    has(check(replaced("build", "| push + release PR | — |", "| push + release PR | push |")), "staging of build.yml")
    has(check(replaced("build", "| push + PR after Review 1 |", "| — |")), "develop of build.yml must be")
    has(check(replaced("notice", "| PR after Review 1 |", "| — |")), "develop of notice.yml must be")
    has(check(replaced("dyn", "| PR |", "| — |")), "develop of dynamic/q must be: PR")
    has(check(replaced("suite", "| push + CI dispatch |", "| push |")), "staging of suite.yml must be")
    workflows = {**WORKFLOWS, "cancel-b.yml": {**WORKFLOWS["cancel-b.yml"], "main": "push"}}
    has(check(md(), workflows=workflows), "main of cancel-b.yml must be: push")


def test_a_file_without_an_entry_or_an_entry_without_a_file_fails() -> None:
    has(check(md(), workflows=without(WORKFLOWS, "hand.yaml")), "WORKFLOWS has no entry for hand.yaml")
    has(check(md(), workflows={**WORKFLOWS, "gone.yml": {**NO, "digest": ""}}), "WORKFLOWS entry gone.yml has no file")
    has(check(md(), states=without(STATES, "hand.yaml")), "STATES has no entry for hand.yaml")
    has(check(md(), states={**STATES, "gone.yml": cw.State("active", NEW)}), "STATES entry gone.yml has no file")


def test_a_state_needs_the_time_it_was_read() -> None:
    bad: list[tuple[str, str | None]] = [("active", None), ("active", ""), ("active", "yesterday"), ("", NEW)]
    for state, read_at in [*bad, ("disabled", None)]:
        errors = check(md(), states={**STATES, "hand.yaml": cw.State(state, read_at)})
        has(errors, "STATES entry hand.yaml needs a state and the time it was read")
    # nobody read the state: only a file without an automatic cell may say so, and it names no time
    assert check(md(), states={**STATES, "hand.yaml": cw.State(cw.UNREAD, None)}) == []
    has(check(md(), states={**STATES, "hand.yaml": cw.State(cw.UNREAD, NEW)}), "hand.yaml was not read, but names")
    has(check(md(), states={**STATES, "build.yml": cw.State(cw.UNREAD, None)}), "build.yml was not read, but its cells")


def test_a_workflow_whose_state_is_not_active_starts_nowhere() -> None:
    assert cw.disabled_of(STATES) == {"prd.yml"}
    has(check(md(), states={**STATES, "prd.yml": cw.State("active", NEW)}), 'prd.yml main: the YAML gives "push"')
    off = {**STATES, "build.yml": cw.State("disabled_inactivity", NEW)}
    has(check(md(), states=off), 'build.yml main: the YAML gives "—"')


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
    has(check(md(), {**FILES, "build.yml": change(FILES["build.yml"])}), "build.yml: triggers, job conditions, calls")


def test_a_canceller_that_starts_to_work_fails() -> None:
    working = {**FILES, "nothing.yml": {"on": {"workflow_call": None}, "jobs": {"n": {"if": True}}}}
    errors = check(md(), working)
    has(errors, "nothing.yml: triggers")
    has(errors, 'cancel-a.yml main: the YAML gives "push"')
    has(errors, "FALLBACK has no entry for cancel-a.yml")


def gate_with(script: str) -> dict[str, Any]:
    """The fixture's gate with another dispatch script beside the one for suites.yml."""
    gate = FILES["gate.yml"]
    job = gate["jobs"]["a"]
    return {**gate, "jobs": {"a": {**job, "steps": [{"run": script}, job["steps"][2]]}}}


def test_a_stale_dispatch_fails() -> None:
    # the gate no longer dispatches the file
    gate = gate_with(GATE_SCRIPT.replace('    "build.yml": None,\n', ""))
    workflows = {**WORKFLOWS, "gate.yml": {**CELLS["gate.yml"], "digest": cw.digest_of(gate)}}
    has(check(md(), {**FILES, "gate.yml": gate}, workflows=workflows), 'build.yml develop: the YAML gives "push"')
    # the hub no longer dispatches the file
    has(check(md(), hub=()), 'notice.yml develop: the YAML gives "—"')
    # the file no longer takes the input `head`
    notice = {"on": {"workflow_dispatch": None}, "jobs": {"n": {}}}
    errors = check(md(), {**FILES, "notice.yml": notice})
    has(errors, 'notice.yml develop: the YAML gives "—"')
    has(errors, "HUB_DISPATCHES names notice.yml, which declares no workflow_dispatch input head")
    has(check(md(), hub=("notice.yml", "gone.yml")), "HUB_DISPATCHES names gone.yml")


def test_the_recorded_dispatches_are_those_of_the_workflow_files() -> None:
    errors = check(md(), dispatches=())
    has(errors, "DISPATCHES lacks gate.yml -> suites.yml")
    has(errors, 'suites.yml staging: the YAML gives "push"')
    extra = (*DISPATCHES, ("gate.yml", "hand.yaml", "develop"), ("gone.yml", "suites.yml", "staging"))
    errors = check(md(), dispatches=extra)
    has(errors, "DISPATCHES names gate.yml -> hand.yaml, which gate.yml does not dispatch")
    has(errors, "DISPATCHES names gone.yml -> suites.yml, which gone.yml does not dispatch")
    has(errors, 'hand.yaml develop: the YAML gives "CI dispatch"')
    has(check(md(), dispatches=(("gate.yml", "suites.yml", "feature"),)), "DISPATCHES names the branch feature")
    has(check(md(), dispatches=(("gate.yml", "queue.yml", "develop"),)), "queue.yml, which has no workflow_dispatch")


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
        assert labels("x.yml", {"on": {"pull_request": {"types": types}}, "jobs": jobs}, "main") == set()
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


def no_start(row: str) -> str:
    """The row with `—` in every branch cell."""
    cells = row.split("|")
    return "|".join([*cells[:2], " — ", " — ", " — ", *cells[5:]])


DISABLED_ROWS = [row if key in ("lint", "check") else no_start(row) for key, row in ROW.items()]


def test_no_branch_cell_names_a_start_while_actions_is_disabled_and_the_runtimes_stay() -> None:
    assert cw.shown_cells(CELLS["build.yml"], True) == CELLS["build.yml"]
    assert cw.shown_cells(CELLS["build.yml"], False) == NO
    errors = check(md(), actions_enabled=False)
    has(errors, "main of build.yml must be: —")
    has(errors, "develop of gate.yml must be: —")
    has(errors, "develop of dynamic/q must be: —")
    assert check(md(DISABLED_ROWS), actions_enabled=False) == []
    has(check(md(DISABLED_ROWS)), "main of build.yml must be: push + release PR")
    no_time = [row.replace("01:00", "—") for row in DISABLED_ROWS]
    has(check(md(no_time), actions_enabled=False), "build.yml must show 01:00")


def test_the_canonical_cells_are_checked_against_the_yaml_while_actions_is_disabled() -> None:
    workflows = {**WORKFLOWS, "build.yml": {**WORKFLOWS["build.yml"], "main": "push"}}
    has(check(md(DISABLED_ROWS), actions_enabled=False, workflows=workflows), "build.yml main: the YAML gives")


def test_the_platform_rows_do_not_depend_on_the_actions_switch() -> None:
    served = {**PLATFORM, "agent/lint": {**SERVED, "kind": "light"}}
    rows = [SERVED_ROW if row == ROW["lint"] else row for row in DISABLED_ROWS]
    assert check(md(rows), actions_enabled=False, platform=served, platform_ci=True) == []


def test_the_runtime_is_the_mean_of_the_counted_runs_or_none() -> None:
    has(check(replaced("cancel", "| — | — | — | — |", "| — | — | — | 00:01 |")), "cancel-a.yml has only skipped jobs")
    has(check(replaced("build", "01:00", "—")), "build.yml must show 01:00 as measured, not —")
    has(check(replaced("build", "01:00", "00:59")), "must show 01:00 as measured")
    has(check(replaced("build", "01:00", "1:00")), "must show 01:00 as measured")
    has(check(replaced("build", "01:00", "01:00 (2)")), "must show 01:00 as measured")
    has(check(replaced("other", "| — | — | — | — |", "| — | — | — | 00:10 |")), "other.yml must show — as measured")
    has(check(replaced("suite", "00:30", "08:05")), "suite.yml must show 00:30 as measured")
    has(check(replaced("notice", "Review 1 | — |", "Review 1 | 00:00 |")), "notice.yml must show — as measured")


def test_the_fallback_sample_counts_only_without_a_counted_primary_run() -> None:
    using = cw.Records(**OPTS)
    assert cw.sample_of("hand.yaml", FILES["hand.yaml"], using) == FALLBACK["hand.yaml"]
    assert cw.sample_of("build.yml", FILES["build.yml"], using) == PRIMARY["build.yml"]
    assert cw.sample_of("notice.yml", FILES["notice.yml"], using) == ()
    assert cw.sample_of("cancel-a.yml", FILES["cancel-a.yml"], using) == ()
    assert cw.sample_of("gone.yml", None, using) is None
    both = {**FALLBACK, "build.yml": ((9, "push", 1, OLD),)}
    has(check(md(), fallback=both), "FALLBACK sample for build.yml, which has a counted PRIMARY run")
    # PRIMARY runs of an event that does not start the file count nothing, so the FALLBACK sample applies
    primary = {**PRIMARY, "hand.yaml": ((9, "schedule", 500, NEW),)}
    assert check(md(), primary=primary) == []


def test_a_run_counts_only_when_its_event_starts_the_file_and_it_is_not_obsolete() -> None:
    hand = FILES["hand.yaml"]
    runs: tuple[cw.Run, ...] = (
        (1, "push", 100, NEW),
        (2, "pull_request", 100, NEW),
        (3, "workflow_dispatch", 2, NEW),
        (4, "workflow_dispatch", 900, NEW),
    )
    assert cw.counted_runs("hand.yaml", runs, hand, {}) == runs[2:]
    assert cw.counted_runs("hand.yaml", runs, hand, {"hand.yaml": cw.Obsolete((4,), "r")}) == (runs[2],)
    assert cw.counted_runs("dynamic/q", runs, None, {}) == runs
    called: tuple[cw.Run, ...] = ((1, "workflow_call", 5, NEW),)
    assert cw.counted_runs("suite.yml", called, FILES["suite.yml"], {}) == ()
    # a push run of a workflow that starts only by hand shows no time
    pushed = {**FALLBACK, "hand.yaml": ((4, "push", 1, OLD),)}
    has(check(md(), fallback=pushed), "hand.yaml must show — as measured, not 00:01")
    # obsolete runs drop out, and only they
    both = {"build.yml": cw.Obsolete((1, 2), "these runs ran a suite the file does not run")}
    has(check(md(), obsolete=both), "build.yml must show — as measured, not 01:00")
    lacks(check(replaced("build", "01:00", "—"), obsolete=both), "build.yml must show")
    has(check(md(), obsolete={"build.yml": cw.Obsolete((2,), "r")}), "build.yml must show 00:59 as measured")


def test_an_obsolete_entry_needs_a_file_recorded_runs_and_a_reason() -> None:
    has(check(md(), obsolete={"gone.yml": cw.Obsolete((1,), "r")}), "OBSOLETE entry gone.yml has no file")
    unknown = check(md(), obsolete={"hand.yaml": cw.Obsolete((1,), "r")})
    has(unknown, "OBSOLETE entry hand.yaml names run 1, which is not recorded for it")
    lacks(check(md(), obsolete={"hand.yaml": cw.Obsolete((4,), "r")}), "OBSOLETE")
    has(check(md(), obsolete={"hand.yaml": cw.Obsolete((), "r")}), "hand.yaml needs runs and a reason")
    has(check(md(), obsolete={"hand.yaml": cw.Obsolete((4,), "")}), "hand.yaml needs runs and a reason")
    # a run recorded only in FALLBACK of a file without a PRIMARY entry is a recorded run
    errors = check(
        md(),
        primary=without(PRIMARY, "build.yml"),
        fallback={**FALLBACK, "build.yml": ((9, "push", 1, OLD),)},
        obsolete={"build.yml": cw.Obsolete((9,), "r")},
    )
    has(errors, "PRIMARY has no entry for build.yml")
    lacks(errors, "OBSOLETE entry build.yml")


def test_a_missing_or_extra_sample_entry_fails() -> None:
    errors = check(md(), primary=without(PRIMARY, "build.yml"), fallback={**FALLBACK, "build.yml": ()})
    has(errors, "PRIMARY has no entry for build.yml")
    lacks(errors, "FALLBACK sample for build.yml")
    lacks(errors, "build.yml must show")
    has(check(md(), primary=without(PRIMARY, "dynamic/q")), "PRIMARY has no entry for dynamic/q")
    has(check(md(), fallback=without(FALLBACK, "hand.yaml")), "FALLBACK has no entry for hand.yaml")
    has(check(md(), primary={**PRIMARY, "gone.yml": ()}), "PRIMARY sample for gone.yml, which is no workflow")
    has(check(md(), fallback={**FALLBACK, "gone.yml": ()}), "FALLBACK sample for gone.yml, which is no workflow")
    skipped = {**PRIMARY, "cancel-a.yml": ((9, "push", 1, NEW),)}
    has(check(md(), primary=skipped), "PRIMARY sample for cancel-a.yml, whose jobs only skip")
    has(check(md(), fallback={**FALLBACK, "cancel-a.yml": ()}), "FALLBACK sample for cancel-a.yml, whose jobs only")


def test_the_number_of_counted_runs_is_recorded() -> None:
    has(check(md(), counts={**COUNTS, "suite.yml": 2}), "sample count of suite.yml must be 1, not 2")
    has(check(md(), counts=without(COUNTS, "gate.yml")), "sample count of gate.yml must be 1, not 0")
    has(check(md(), counts={**COUNTS, "notice.yml": 1}), "sample count of notice.yml must be 0, not 1")
    has(check(md(), counts={**COUNTS, "gone.yml": 1}), "sample count for gone.yml, which is no workflow")


PRIMARY_WINDOW = cw.WINDOWS["PRIMARY"]


def sample_errors(*runs: Any, window: cw.Window = PRIMARY_WINDOW) -> list[str]:
    return cw.check_sample("x", runs, window)


def test_check_sample_refuses_too_many_runs_bad_ids_missing_events_and_bad_seconds() -> None:
    assert sample_errors((1, "push", 1, NEW)) == []
    assert sample_errors(*((n, "push", 1, NEW) for n in range(1, 21))) == []
    has(sample_errors(*((n, "push", 1, NEW) for n in range(1, 22))), "21 runs, at most 20")
    has(sample_errors((1, "push", 1, NEW), (1, "push", 1, NEW)), "invalid or repeated run 1")
    for run_id in (0, -1, 1.5, True, "1"):
        has(sample_errors((run_id, "push", 1, NEW)), f"invalid or repeated run {run_id}")
    for event in ("", None):
        has(sample_errors((1, event, 1, NEW)), "run 1 has no event")
    for seconds in (0, -1, 1.5, True, None):
        has(sample_errors((1, "push", seconds, NEW)), "run 1 has invalid seconds")


def test_check_sample_refuses_a_created_at_outside_the_window_malformed_or_out_of_order() -> None:
    assert sample_errors((1, "push", 1, cw.PRIMARY_FROM)) == []
    assert sample_errors((1, "push", 1, cw.PRIMARY_CUTOFF)) == []
    has(sample_errors((1, "push", 1, OLD)), f"run 1 created {OLD} is outside {cw.PRIMARY_FROM}..{cw.PRIMARY_CUTOFF}")
    has(sample_errors((1, "push", 1, NEW), window=cw.WINDOWS["FALLBACK"]), "is outside")
    assert sample_errors((1, "push", 1, OLD), window=cw.WINDOWS["FALLBACK"]) == []
    for created in ("2026-12-17T22:14:18Z", "2026-12-01", "2026-12-01T25:00:00Z", "2026-12-01T00:00:00", None, 5):
        has(sample_errors((1, "push", 1, created)), "is outside")
    newer = (2, "push", 1, "2026-12-02T00:00:00Z")
    assert sample_errors(newer, (1, "push", 1, NEW)) == []
    has(sample_errors((1, "push", 1, NEW), newer), "run 2 is not newest first")
    # each sample of the table check is held to its own window
    has(check(md(), fallback={**FALLBACK, "hand.yaml": ((4, "workflow_dispatch", 1, NEW),)}), "run 4 created")
    has(check(md(), primary={**PRIMARY, "gate.yml": ((3, "schedule", 2, OLD),)}), "run 3 created")


def test_prose_a_heading_a_wrong_header_or_a_row_of_another_width_fails() -> None:
    has(check(f"# CI workflows\n\n{md()}"), "the file holds only the table")
    has(check(f"{md()}\nSome prose.\n"), "the file holds only the table")
    has(check(md().replace("| main | staging |", "| staging | main |")), "table header")
    has(check(md().replace("| Ø mm:ss |", "| Ø mm:ss | n |")), "table header")
    has(check(""), "table header")
    has(check(replaced("build", "01:00 |", "01:00 | 2 |")), "6 cells, expected 5")


def test_format_mean_rounds_half_up_as_mm_ss_and_mean_cell_shows_none_without_a_run() -> None:
    assert cw.format_mean(3.6) == "00:04"
    assert cw.format_mean(45.5) == "00:46"
    assert cw.format_mean(6.5) == "00:07"
    assert cw.format_mean(59.5) == "01:00"
    assert cw.format_mean(6000) == "100:00"
    assert cw.mean_cell([]) == "—"
    assert cw.mean_cell([59, 60]) == "01:00"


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


def test_parse_table_returns_the_rows_of_the_table() -> None:
    rows, errors = cw.parse_table(md())
    assert errors == []
    assert len(rows) == len(ROW)
    assert rows[0][1][4] == "01:00"


def test_a_missing_extra_or_duplicate_platform_check_fails() -> None:
    has(check(md(others("check"))), "missing row for agent/suite")
    has(check(md([*ROW.values(), ROW["lint"]])), "agent/lint is in two rows")
    has(check(md([*ROW.values(), f"| [agent/gone]({C}) | — | — | — | — |"])), "agent/gone is no file under")
    has(check(md(), ci={"checks": CI["checks"][:1]}), "PLATFORM_CHECKS entry agent/suite has no check")
    extra = {"checks": [*CI["checks"], {"name": "more", "kind": "heavy"}]}
    has(check(md(), ci=extra), "PLATFORM_CHECKS has no entry for agent/more")
    has(check(md(), platform={"agent/lint": PLATFORM["agent/lint"]}), "agent/suite is no file under")
    has(check(md(), ci=None), ".agent/ci.json is needed to check PLATFORM_CHECKS")
    assert cw.check_platform(None, {}) == []


def test_a_changed_kind_or_an_automatic_cell_of_a_platform_check_fails() -> None:
    to_heavy = {"checks": [{"name": "lint", "kind": "heavy"}, CI["checks"][1]]}
    has(check(md(), ci=to_heavy), "agent/lint: kind heavy in .agent/ci.json, light in PLATFORM_CHECKS")
    no_kind = {"checks": [CI["checks"][0], {"name": "suite"}]}
    assert check(md(), ci=no_kind) == []
    to_light = {"checks": [CI["checks"][0], {"name": "suite", "kind": "light"}]}
    has(check(md(), ci=to_light), "agent/suite: kind light in .agent/ci.json")
    manual = {**PLATFORM, "agent/suite": {**PLATFORM["agent/suite"], "develop": "manual"}}
    has(check(md(), platform=manual), 'agent/suite develop: the controller gives "—", the cell "manual"')
    has(check(replaced("check", "| — | — | — | — |", "| — | — | manual | — |")), "develop of agent/suite must be: —")
    pushed = {**PLATFORM, "agent/lint": {**PLATFORM["agent/lint"], "staging": "push"}}
    has(check(md(), platform=pushed), 'agent/lint staging: the controller gives "—"')


# the cells of a light check while the controller serves the repository with its one release rule develop>staging
SERVED = {"main": "PR after Review 1", "staging": "release PR + PR after Review 1", "develop": "PR after Review 1"}
SERVED_ROW = f"| [agent/lint]({C}) | {' | '.join(SERVED.values())} | 00:30 |"


def test_a_served_repository_gives_its_light_checks_the_review_and_release_starts() -> None:
    served = {**PLATFORM, "agent/lint": {**SERVED, "kind": "light"}}
    table = md([SERVED_ROW, *others("lint")])
    assert check(table, platform=served, platform_ci=True) == []
    has(check(md(), platform_ci=True), 'agent/lint develop: the controller gives "PR after Review 1", the cell "—"')
    has(check(table, platform=served), 'agent/lint main: the controller gives "—", the cell "PR after Review 1"')
    # the controller filters no base, so the release pull request is not the only start on staging
    release = {**served, "agent/lint": {**served["agent/lint"], "staging": "release PR"}}
    has(check(table, platform=release, platform_ci=True), "agent/lint staging: the controller gives")
    assert cw.platform_labels("light", "develop", on=True) == {"PR after Review 1"}
    assert cw.platform_labels("light", "main", on=True) == {"PR after Review 1"}
    assert cw.platform_labels("light", "staging", on=True) == {"release PR", "PR after Review 1"}
    assert cw.platform_labels("heavy", "develop", on=True) == set()
    assert cw.platform_labels("light", "develop", on=False) == set()


def test_the_runtime_of_a_platform_check_is_the_mean_of_its_statuses_or_none() -> None:
    has(check(replaced("lint", "00:30", "—")), "agent/lint must show 00:30 as measured, not —")
    has(check(replaced("check", "| — | — | — | — |", "| — | — | — | 00:01 |")), "agent/suite must show — as measured")
    emptied = {**PLATFORM_SAMPLES, "agent/lint": ()}
    has(check(md(), platform_samples=emptied), "agent/lint must show — as measured, not 00:30")
    assert cw.platform_mean(()) == "—"
    # a status two pull requests share is one run
    shared: tuple[cw.PlatformRun, ...] = (
        (NEW, "agent/lint", 10, 1, "develop", 1),
        (NEW, "agent/lint", 10, 2, "develop", 1),
        (NEW, "agent/lint", 21, 3, "develop", 2),
    )
    assert cw.platform_mean(shared) == "00:16"
    assert cw.check_platform_samples({**PLATFORM_SAMPLES, "agent/lint": shared}, PLATFORM) == []


def test_a_missing_extra_or_invalid_platform_sample_fails() -> None:
    has(check(md(), platform_samples=without(PLATFORM_SAMPLES, "agent/suite")), "no entry for agent/suite")
    has(check(md(), platform_samples={**PLATFORM_SAMPLES, "agent/gone": ()}), "agent/gone is no check of PLATFORM")

    def errors(*runs: Any) -> list[str]:
        return cw.check_platform_samples({**PLATFORM_SAMPLES, "agent/lint": runs}, PLATFORM)

    def one(position: int, value: Any) -> list[str]:
        run = [NEW, "agent/lint", 30, 5, "develop", 11]
        run[position] = value
        return errors(tuple(run))

    has(errors(*((NEW, "agent/lint", 30, n, "develop", n) for n in range(1, 22))), "21 statuses, at most 20")
    has(one(1, "agent/suite"), "status 11 has context agent/suite")
    for seconds in (0, 1.5, True):
        has(one(2, seconds), "status 11 has invalid seconds")
    for position, value in ((3, 0), (4, ""), (4, None), (5, 0), (5, 1.5)):
        has(one(position, value), "has an invalid pull request, base or ID")
    # the controller filters no base, so a pull request into a feature branch is a sample like every other
    for base in (*cw.BRANCHES, "feature"):
        assert one(4, base) == [], base
    for created in ("2026-12-18T00:00:00Z", "2026-12-01", 1, None):
        has(one(0, created), f"created {created} is not before {cw.PLATFORM_CUTOFF}")
    newer = ("2026-12-02T00:00:00Z", "agent/lint", 30, 6, "develop", 12)
    older = PLATFORM_SAMPLES["agent/lint"][0]
    assert errors(newer, older) == []
    has(errors(older, newer), "status 12 is not newest first")
    has(errors(older, older), "status 11 repeats")
    has(errors(older, (NEW, "agent/lint", 31, 6, "develop", 11)), "status 11 repeats")


def test_a_shared_status_is_recorded_once_per_pull_request_and_counts_once() -> None:
    def shared(*pulls: int) -> tuple[cw.PlatformRun, ...]:
        return tuple((NEW, "agent/lint", 10, number, "develop", 1) for number in pulls)

    def errors(sample: tuple[cw.PlatformRun, ...]) -> list[str]:
        return cw.check_platform_samples({**PLATFORM_SAMPLES, "agent/lint": sample}, PLATFORM)

    other: cw.PlatformRun = (NEW, "agent/lint", 21, 4, "develop", 2)
    assert errors((*shared(1, 2, 3), other)) == []
    assert cw.platform_mean((*shared(1, 2, 3), other)) == "00:16"
    # a pair repeats also when it is not the first record of the status
    for pulls in ((1, 1), (1, 2, 1), (1, 2, 2), (1, 2, 3, 2)):
        assert errors(shared(*pulls)) == ["sample of agent/lint: status 1 repeats"], pulls


def test_a_platform_check_is_linked_by_its_status_name_to_the_ci_file() -> None:
    assert cw.files_of(f"[agent/lint]({C})", {}) == (["agent/lint"], None)
    assert cw.files_of(f"[Build]({L}build.yml), [agent/lint]({C})", {}) == (["build.yml", "agent/lint"], None)
    has([str(cw.files_of("[lint](../.agent/ci.json)", {})[1])], "is not")
    has([str(cw.files_of("[agent/lint](.agent/ci.json)", {})[1])], "link .agent/ci.json is not")
    has(check(replaced("lint", f"({C})", "(ci.json)")), "link ci.json is not")
