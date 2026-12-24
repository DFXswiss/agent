"""The CI workflow table docs/ci-workflows.md matches the workflow files one to one.

tests/platform/ci_workflows.py names every rule, the live settings, the measured runs and the measurement method. The
first tests check the real repository; the others prove each rule with a table or a workflow that breaks it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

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


def test_the_table_matches_every_workflow_file_of_the_repository() -> None:
    files = repo_files()
    assert files
    ci = json.loads((ROOT / ".agent" / "ci.json").read_text(encoding="utf-8"))
    assert cw.check_table(TABLE.read_text(encoding="utf-8"), files, ci=ci) == []
    has(cw.check_table(TABLE.read_text(encoding="utf-8"), files), "is no file under .github/workflows and no check")
    assert all(file in files for file in cw.DISABLED)
    assert all(len(entry["digest"]) == 16 for entry in cw.WORKFLOWS.values())
    assert cw.BRANCHES == ("main", "staging", "develop")
    assert cw.DEFAULT_BRANCH == "develop"
    for dispatcher, target, branch in cw.DISPATCHES:
        text = (WORKFLOW_DIR / dispatcher).read_text(encoding="utf-8")
        # the REST call, or the CLI's dispatch of exactly that target
        assert "/dispatches" in text or f"gh workflow run {target}" in text, dispatcher
        assert target in text, (dispatcher, target)
        assert branch in text, (dispatcher, branch)


def test_the_real_manual_disabled_foreign_and_skip_only_workflows_start_nowhere() -> None:
    files = repo_files()
    for file, doc in files.items():
        if not (
            cw.is_manual_only(doc) or file in cw.DISABLED or cw.is_canceller(doc, files) or cw.other_repository(doc)
        ):
            continue
        assert all(cw.WORKFLOWS[file][branch] == cw.NONE for branch in cw.BRANCHES), file


def test_the_recorded_samples_keep_their_provenance() -> None:
    assert cw.CUTOFF == "2026-12-17T22:14:17Z"
    for file, runs in cw.SAMPLES.items():
        assert 0 < len(runs) <= 20, file
        assert 0 <= cw.SAMPLE_COUNTS[file] <= len(runs), file
    assert set(cw.SAMPLE_COUNTS) == set(cw.SAMPLES)
    assert cw.SAMPLE_COUNTS["platform-runner.yml"] == 0
    assert cw.SAMPLE_COUNTS["platform-web.yml"] == 14


def test_the_platform_checks_keep_their_provenance_and_start_nowhere_by_themselves() -> None:
    assert cw.PLATFORM_CUTOFF == "2026-12-17T23:39:47Z"
    assert cw.PLATFORM_SAMPLES == {}
    assert cw.PLATFORM_CI is False
    for key, entry in cw.PLATFORM_CHECKS.items():
        assert all(entry[branch] == cw.NONE for branch in cw.BRANCHES), key


# A small repository: a push and release workflow, a gate, a manual one, two cancellers calling a skipped workflow, a
# disabled deploy, a suite with a called workflow, a merge queue workflow, one bound to another repository and a
# GitHub-managed workflow.
CANCELLER = {
    "on": {"push": {"branches": ["**", "!develop"]}, "pull_request": {"types": ["closed"]}},
    "jobs": {"a": {"uses": "./.github/workflows/nothing.yml"}},
}
FILES: dict[str, Any] = {
    "build.yml": {
        "on": {
            "push": {"branches": ["develop", "main"]},
            "pull_request": {"branches": ["main"]},
            "workflow_dispatch": {"inputs": {"head": {"type": "string"}}},
        },
        "jobs": {"a": {"if": "github.head_ref == 'staging' && github.base_ref == 'main'"}, "b": {}},
    },
    "gate.yml": {
        "on": {"issue_comment": {"types": ["created"]}, "schedule": [{"cron": "1 * * * *"}], "workflow_dispatch": None},
        "jobs": {"a": {"if": "contains(github.event.comment.body, 'First review with ')"}},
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
SETTINGS: dict[str, Any] = {
    "disabled": frozenset({"prd.yml"}),
    "merge_queue": frozenset({"develop"}),
    "dispatches": (("gate.yml", "suites.yml", "staging"),),
}
SAMPLES = {
    "build.yml": ((2, "push", 60), (1, "push", 59)),
    "gate.yml": ((3, "schedule", 2),),
    "hand.yaml": ((4, "workflow_dispatch", 1),),
    "suite.yml": ((6, "workflow_dispatch", 30), (5, "pull_request", 999)),
    "dynamic/q": ((7, "pull_request", 1),),
}
COUNTS = {"build.yml": 2, "gate.yml": 1, "hand.yaml": 1, "suite.yml": 1, "dynamic/q": 1}
DYNAMIC = {"dynamic/q": {"name": "Q (GitHub-managed)", "main": "—", "staging": "—", "develop": "PR"}}
WORKFLOWS = {file: {**cells, "digest": cw.digest_of(FILES[file])} for file, cells in CELLS.items()}
# Two checks of .agent/ci.json, a light one with a sample and a heavy one without.
CI = {"checks": [{"name": "lint", "kind": "light"}, {"name": "suite", "kind": "heavy"}]}
PLATFORM = {"agent/lint": {**NO, "kind": "light"}, "agent/suite": {**NO, "kind": "heavy"}}
PLATFORM_SAMPLES = {"agent/lint": (("2026-12-01T00:00:00Z", "agent/lint", 30, 5, "develop", 11),)}
OPTS: dict[str, Any] = {
    "samples": SAMPLES,
    "counts": COUNTS,
    "dynamic": DYNAMIC,
    "workflows": WORKFLOWS,
    "ci": CI,
    "platform": PLATFORM,
    "platform_samples": PLATFORM_SAMPLES,
    "platform_ci": False,
    **SETTINGS,
}
L = "../.github/workflows/"
C = "../.agent/ci.json"
ROW = {
    "build": f"| [Build]({L}build.yml) | push + release PR | — | push + PR after Review 1 | 01:00 |",
    "gate": f"| [Gate]({L}gate.yml) | — | — | PR after Review 1 + schedule | 00:02 |",
    "hand": f"| [Hand]({L}hand.yaml) | — | — | — | 00:01 |",
    "cancel": f"| Cancel: [a]({L}cancel-a.yml), [b]({L}cancel-b.yml), [n]({L}nothing.yml) | — | — | — | — |",
    "prd": f"| [PRD]({L}prd.yml) | — | — | — | — |",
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
    has(check(replaced("dyn", "| PR |", "| — |")), "develop of dynamic/q must be: PR")
    has(check(replaced("suite", "| push + CI dispatch |", "| push |")), "staging of suite.yml must be")
    workflows = {**WORKFLOWS, "cancel-b.yml": {**WORKFLOWS["cancel-b.yml"], "main": "push"}}
    has(check(md(), workflows=workflows), "main of cancel-b.yml must be: push")


def test_a_file_without_an_entry_or_an_entry_without_a_file_fails() -> None:
    rest = {file: cells for file, cells in WORKFLOWS.items() if file != "hand.yaml"}
    has(check(md(), workflows=rest), "WORKFLOWS has no entry for hand.yaml")
    extra = {**WORKFLOWS, "gone.yml": {**NO, "digest": ""}}
    has(check(md(), workflows=extra), "WORKFLOWS entry gone.yml has no file")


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
    ],
)
def test_changed_startup_logic_fails_by_its_digest(change: Any) -> None:
    has(check(md(), {**FILES, "build.yml": change(FILES["build.yml"])}), "build.yml: triggers, job conditions or calls")


def test_a_canceller_that_starts_to_work_fails() -> None:
    working = {**FILES, "nothing.yml": {"on": {"workflow_call": None}, "jobs": {"n": {"if": True}}}}
    errors = check(md(), working)
    has(errors, "nothing.yml: triggers")
    has(errors, 'cancel-a.yml develop: the YAML gives "PR"')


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

    def labels(file: str, d: Any, branch: str, **settings: Any) -> set[str]:
        return cw.expected_labels(file, {**FILES, file: d}, branch, **{**SETTINGS, **settings})

    assert labels("x.yml", doc, "main") == {"PR"}
    assert labels("x.yml", doc, "staging") == {"push", "PR"}
    assert labels("x.yml", doc, "develop") == {"push", "PR", "comment", "CI run"}
    assert labels("x.yml", {"on": "push"}, "main") == {"push"}
    assert labels("x.yml", {"on": ["workflow_dispatch"]}, "develop") == set()
    assert labels("x.yml", {}, "develop") == set()
    assert labels("queue.yml", FILES["queue.yml"], "develop", merge_queue=frozenset()) == set()
    assert labels("suites.yml", FILES["suites.yml"], "staging", dispatches=()) == {"push"}
    assert labels("suite.yml", FILES["suite.yml"], "staging", dispatches=()) == {"push"}
    no_dispatch = {"on": {"push": {"branches": ["staging"]}}, "jobs": {"a": {}}}
    assert labels("suites.yml", no_dispatch, "staging") == {"push"}
    mine = {"on": {"push": None}, "jobs": {"a": {"if": f"github.repository == '{cw.REPOSITORY}'"}}}
    assert labels("x.yml", mine, "main") == {"push"}
    assert labels("x.yml", {"on": {"push": {"branches": ["**", "!main"]}}, "jobs": {}}, "main") == set()
    assert labels("x.yml", {"on": {"push": {"branches": ["**", "!main"]}}, "jobs": {}}, "develop") == {"push"}


def test_parse_cell_reads_labels_or_none() -> None:
    assert cw.parse_cell("—") == (set(), None)
    assert cw.parse_cell("push + PR") == ({"push", "PR"}, None)
    assert 'unknown label "push, PR"' in str(cw.parse_cell("push, PR")[1])
    assert 'unknown label ""' in str(cw.parse_cell("")[1])


def test_the_runtime_is_the_mean_of_the_counted_runs_or_none() -> None:
    has(check(replaced("cancel", "| — | — | — | — |", "| — | — | — | 00:01 |")), "cancel-a.yml must show — as measured")
    has(check(replaced("build", "01:00", "—")), "build.yml must show 01:00 as measured, not —")
    has(check(replaced("build", "01:00", "00:59")), "must show 01:00 as measured")
    has(check(replaced("build", "01:00", "1:00")), "must show 01:00 as measured")
    has(check(replaced("build", "01:00", "01:00 (2)")), "must show 01:00 as measured")
    has(check(replaced("prd", "| — | — | — | — |", "| — | — | — | 00:10 |")), "prd.yml must show — as measured")
    has(check(replaced("suite", "00:30", "08:05")), "suite.yml must show 00:30 as measured")
    skipped = check(md(), samples={**SAMPLES, "cancel-a.yml": ((9, "push", 1),)}, counts={**COUNTS, "cancel-a.yml": 1})
    has(skipped, "samples for cancel-a.yml, whose jobs only skip")


def test_missing_unknown_invalid_or_miscounted_samples_fail() -> None:
    rest = {file: runs for file, runs in SAMPLES.items() if file != "build.yml"}
    has(check(md(), samples=rest), "build.yml must show — as measured, not 01:00")
    has(check(md(), samples=rest), "sample count for build.yml, which has no samples")
    has(check(md(), samples={**SAMPLES, "gone.yml": ((8, "push", 1),)}), "samples for gone.yml, which is no workflow")
    for bad in [(), ((0, "push", 1),), ((1, "push", 0),), ((1, "", 1),), ((1, "push", -1),)]:
        has(check(md(), samples={**SAMPLES, "hand.yaml": bad}), "invalid samples for hand.yaml")
    has(check(md(), samples={**SAMPLES, "build.yml": ((1, "push", 59), (1, "push", 60))}), "a run repeats")
    has(check(md(), counts={**COUNTS, "suite.yml": 2}), "sample count of suite.yml must be 1, not 2")
    has(check(md(), counts={file: n for file, n in COUNTS.items() if file != "gate.yml"}), "of gate.yml must be 1")


def test_prose_a_heading_a_wrong_header_or_a_row_of_another_width_fails() -> None:
    has(check(f"# CI workflows\n\n{md()}"), "the file holds only the table")
    has(check(f"{md()}\nSome prose.\n"), "the file holds only the table")
    has(check(md().replace("| main | staging |", "| staging | main |")), "table header")
    has(check(md().replace("| Ø mm:ss |", "| Ø mm:ss | n |")), "table header")
    has(check(""), "table header")
    has(check(replaced("build", "01:00 |", "01:00 | 2 |")), "6 cells, expected 5")


def test_format_mean_rounds_half_up_as_mm_ss() -> None:
    assert cw.format_mean(3.6) == "00:04"
    assert cw.format_mean(45.5) == "00:46"
    assert cw.format_mean(6.5) == "00:07"
    assert cw.format_mean(59.5) == "01:00"
    assert cw.format_mean(6000) == "100:00"


def test_digest_of_covers_on_and_every_job_condition_and_call_and_nothing_else() -> None:
    doc = {"name": "x", "on": {"push": {"branches": ["a"]}}, "jobs": {"j": {"if": "x", "steps": [1]}}}
    assert len(cw.digest_of(doc)) == 16
    assert cw.digest_of(doc) == cw.digest_of({**doc, "name": "y", "jobs": {"j": {"if": "x", "steps": [2]}}})
    assert cw.digest_of({"on": {"b": 1, "a": 2}}) == cw.digest_of({"on": {"a": 2, "b": 1}})
    assert cw.digest_of(doc) != cw.digest_of({**doc, "jobs": {"j": {}}})
    assert cw.digest_of(doc) != cw.digest_of({**doc, "jobs": {"j": {"if": "x", "uses": "./a.yml"}}})
    assert cw.digest_of({"on": "push"}) != cw.digest_of({"on": ["push"]})
    assert cw.digest_of({True: "push"}) == cw.digest_of({"on": "push"})
    assert cw.digest_of({}) == cw.digest_of({"on": None, "jobs": {}})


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


def test_a_served_repository_gives_its_light_checks_the_review_and_release_starts() -> None:
    on = {"main": "release PR", "staging": "release PR", "develop": "PR after Review 1"}
    served = {**PLATFORM, "agent/lint": {**on, "kind": "light"}}
    lint = f"| [agent/lint]({C}) | release PR | release PR | PR after Review 1 | 00:30 |"
    table = md([lint, *others("lint")])
    assert check(table, platform=served, platform_ci=True) == []
    has(check(md(), platform_ci=True), 'agent/lint develop: the controller gives "PR after Review 1", the cell "—"')
    has(check(table, platform=served), 'agent/lint main: the controller gives "—", the cell "release PR"')
    assert cw.platform_labels("light", "develop", on=True) == {"PR after Review 1"}
    assert cw.platform_labels("light", "main", on=True) == {"release PR"}
    assert cw.platform_labels("heavy", "develop", on=True) == set()
    assert cw.platform_labels("light", "develop", on=False) == set()


def test_the_runtime_of_a_platform_check_is_the_mean_of_its_samples_or_none() -> None:
    has(check(replaced("lint", "00:30", "—")), "agent/lint must show 00:30 as measured, not —")
    has(check(replaced("check", "| — | — | — | — |", "| — | — | — | 00:01 |")), "agent/suite must show — as measured")
    has(check(md(), platform_samples={}), "agent/lint must show — as measured, not 00:30")
    sample = PLATFORM_SAMPLES["agent/lint"][0]
    bad = [
        (),
        (("x", "agent/suite", 30, 5, "develop", 11),),
        ((sample[0], sample[1], 0, 5, "develop", 11),),
        ((sample[0], sample[1], 30, 0, "develop", 11),),
        ((sample[0], sample[1], 30, 5, "feature", 11),),
        ((sample[0], sample[1], 30, 5, "develop", 0),),
        ((1, sample[1], 30, 5, "develop", 11),),
        tuple((sample[0], sample[1], 30, 5, "develop", n) for n in range(1, 22)),
    ]
    for runs in bad:
        has(check(md(), platform_samples={"agent/lint": runs}), "invalid platform samples for agent/lint")
    has(check(md(), platform_samples={"agent/lint": (sample, sample)}), "a status repeats in the platform samples")
    unknown = {**PLATFORM_SAMPLES, "agent/gone": (("x", "agent/gone", 1, 1, "develop", 1),)}
    has(check(md(), platform_samples=unknown), "platform samples for agent/gone, which is no check")


def test_a_platform_check_is_linked_by_its_status_name_to_the_ci_file() -> None:
    assert cw.files_of(f"[agent/lint]({C})", {}) == (["agent/lint"], None)
    assert cw.files_of(f"[Build]({L}build.yml), [agent/lint]({C})", {}) == (["build.yml", "agent/lint"], None)
    has([str(cw.files_of("[lint](../.agent/ci.json)", {})[1])], "is not")
    has([str(cw.files_of("[agent/lint](.agent/ci.json)", {})[1])], "link .agent/ci.json is not")
    has(check(replaced("lint", f"({C})", "(ci.json)")), "link ci.json is not")


# #2117: every job that hands its tests a PostgreSQL for the statement guard (AGENT_HUB_TEST_POSTGRES, read by
# tests/platform/conftest.py) keeps that server's write-ahead log in a tmpfs of an explicit size - its data directory,
# which holds the WAL, or initdb's WAL directory (POSTGRES_INITDB_WALDIR) - and shows that mount after the tests, also
# after failed ones, with the container's state and log tail when it no longer runs.
GUARD_DATABASE = "AGENT_HUB_TEST_POSTGRES"
PG_DATA = "/var/lib/postgresql/data"
TEST_RUNS = ("pytest", "make platform-volume", "e2e/shards/run.ts")
"""What starts the tests of a guard lane in one of its steps."""
AFTER_TESTS = ("always()", "${{ always() }}", "${{ !cancelled() }}")


def guard_jobs(files: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    """Every job that sets GUARD_DATABASE for its tests: in its own env, its workflow's or one of its steps'."""
    found: list[tuple[str, str, dict[str, Any]]] = []
    for file, doc in files.items():
        for name, job in (doc.get("jobs") or {}).items():
            steps = [step.get("env") or {} for step in job.get("steps", [])]
            envs = [doc.get("env") or {}, job.get("env") or {}, *steps]
            if any(GUARD_DATABASE in env for env in envs):
                found.append((file, name, job))
    return found


def wal_tmpfs_errors(job: dict[str, Any]) -> list[str]:
    """Why the job's PostgreSQL does not keep its WAL in a sized tmpfs that a step after the tests shows, or nothing."""
    starts = [str(service.get("options", "")) for service in (job.get("services") or {}).values()]
    starts += [str(step.get("run", "")) for step in job.get("steps", []) if "docker run" in str(step.get("run", ""))]
    mounts: list[tuple[str, str]] = []
    for text in starts:
        waldir = re.search(r"POSTGRES_INITDB_WALDIR=(\S+)", text)
        for path, options in re.findall(r"--tmpfs\s+([^\s:]+):(\S+)", text):
            if path == PG_DATA or (waldir and waldir.group(1) == path):
                mounts.append((path, options))
    if not mounts:
        return [f"no tmpfs holds the WAL (neither {PG_DATA} nor the POSTGRES_INITDB_WALDIR of the server)"]
    errors = [f"the tmpfs {path} has no explicit size" for path, options in mounts if "size=" not in options]
    steps = job.get("steps", [])
    tests = [i for i, step in enumerate(steps) if any(run in str(step.get("run", "")) for run in TEST_RUNS)]
    if not tests:
        return [*errors, "no step runs the tests"]
    for path, _ in mounts:
        shown = [
            i
            for i, step in enumerate(steps)
            if i > max(tests)
            and str(step.get("if", "")) in AFTER_TESTS
            and f"df -h {path}" in str(step.get("run", ""))
            and "docker logs --tail 50" in str(step.get("run", ""))
            and "exit 1" in str(step.get("run", ""))
        ]
        if not shown:
            errors.append(f"no step after the tests, also after failed ones, shows the tmpfs {path}")
    return errors


def test_every_guard_lane_keeps_its_write_ahead_log_in_a_sized_tmpfs_and_shows_it_after_the_tests() -> None:
    jobs = guard_jobs(repo_files())
    assert {(file, name) for file, name, _ in jobs} >= {
        ("platform-guest-linux.yml", "linux-root"),
        ("platform-hub-volume.yml", "volume"),
        ("platform-runner.yml", "realhub"),
        ("platform-runner.yml", "runner"),
        ("platform-runner.yml", "timing"),
        ("platform-web-e2e.yml", "shard"),
    }
    assert {f"{file} {name}": wal_tmpfs_errors(job) for file, name, job in jobs} == {
        f"{file} {name}": [] for file, name, _ in jobs
    }


SHOWN = {"if": "always()", "run": f"docker exec pg df -h {PG_DATA} || {{ docker logs --tail 50 pg; exit 1; }}"}
TESTS = {"run": "pytest tests/platform"}


def test_a_guard_lane_on_disk_without_a_size_or_without_the_step_after_the_tests_fails() -> None:
    on_disk = {"env": {GUARD_DATABASE: "x"}, "steps": [{"run": "docker run postgres:16"}, TESTS, SHOWN]}
    assert guard_jobs({"a.yml": {"jobs": {"j": on_disk, "k": {"steps": [TESTS]}}}}) == [("a.yml", "j", on_disk)]
    has(wal_tmpfs_errors(on_disk), "no tmpfs holds the WAL")
    unsized = {"services": {"postgres": {"options": f"--tmpfs {PG_DATA}:rw,mode=0700"}}, "steps": [TESTS, SHOWN]}
    assert wal_tmpfs_errors(unsized) == [f"the tmpfs {PG_DATA} has no explicit size"]
    sized = {"services": {"postgres": {"options": f"--tmpfs {PG_DATA}:rw,size=6g"}}, "steps": [TESTS, SHOWN]}
    assert wal_tmpfs_errors(sized) == []
    before = {**sized, "steps": [SHOWN, TESTS]}
    has(wal_tmpfs_errors(before), f"no step after the tests, also after failed ones, shows the tmpfs {PG_DATA}")
    passed_only = {**sized, "steps": [TESTS, {**SHOWN, "if": "success()"}]}
    has(wal_tmpfs_errors(passed_only), "also after failed ones")
    other_mount = {"services": {"postgres": {"options": "--tmpfs /tmp:rw,size=1g"}}, "steps": [TESTS, SHOWN]}
    has(wal_tmpfs_errors(other_mount), "no tmpfs holds the WAL")
    wal = "/var/lib/postgresql/wal"
    wal_only = f"docker run --env POSTGRES_INITDB_WALDIR={wal} --tmpfs {wal}:rw,mode=0700,size=4g postgres:16"
    wal_shown = {**SHOWN, "run": f"docker exec pg df -h {wal} {PG_DATA} || {{ docker logs --tail 50 pg; exit 1; }}"}
    assert wal_tmpfs_errors({"steps": [{"run": wal_only}, TESTS, wal_shown]}) == []
    has(wal_tmpfs_errors({"steps": [{"run": wal_only}, TESTS, SHOWN]}), f"shows the tmpfs {wal}")
    no_tests = {**sized, "steps": [SHOWN]}
    has(wal_tmpfs_errors(no_tests), "no step runs the tests")
