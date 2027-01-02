"""The fast consistency tests run in the light check `platform-pr-check` (CONTRIBUTING.md "Heavy test suites").

A test file that checks repository files - alone, together with the code they describe or through a double on the
loopback interface - needs no PostgreSQL, browser, Docker or internet and passes in at most 20 s in one process runs in
the light checks of every pull request: every test of
`tests/platform/light-consistency.json` through `scripts/light_consistency.py`. These tests keep the list, the script
and the job in step: the list is exactly `LISTED` (a test leaves the light job only together with a change of this
file), every listed test exists, the job runs both suites after its fail-closed first step, and the script runs exactly
the listed tests. The parts of the check run on runners of their own (the static checks with the guards and the two
lists, the listed platform tests in two jobs, and the web checks with the release build checks), the three jobs of the
platform together run what `light_consistency.py platform` runs, and the job `check` after them is green only when every
part that had to run is green: `run_step` runs the steps of the parts and `run_verdict` the verdict of `check` with
stand-ins, so a part whose exit code a step lost, or a missing part that `check` took for green, fails here.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import runpy
import subprocess
import sys
import sysconfig
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "light_consistency.py"
WORKFLOW = ROOT / ".github" / "workflows" / "platform-pr-check.yml"


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("light_consistency", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["light_consistency"] = module
    spec.loader.exec_module(module)
    return module


TOOL = _script()

LISTED = {
    "platform": [
        "tests/platform/contracts/test_common.py",
        "tests/platform/contracts/test_ctr02.py",
        "tests/platform/contracts/test_ctr03.py",
        "tests/platform/contracts/test_enums.py",
        "tests/platform/contracts/test_index.py",
        "tests/platform/contracts/test_kor74.py",
        "tests/platform/contracts/test_outbox_audit_rows.py",
        "tests/platform/contracts/test_quota_windows.py",
        "tests/platform/contracts/test_session_transitions.py",
        "tests/platform/contracts/test_ticket_sizes.py",
        "tests/platform/contracts/test_vm_packages.py",
        "tests/platform/doubles/github/test_packaged.py",
        "tests/platform/doubles/login_cli/test_packaged.py",
        "tests/platform/doubles/mail/test_packaged.py",
        "tests/platform/doubles/model/test_packaged.py",
        "tests/platform/guest/mcp_tools/test_vmsize.py",
        "tests/platform/guest/test_rule_marks.py",
        "tests/platform/guest/test_schema.py",
        "tests/platform/hub/alerts/test_catalogue.py",
        "tests/platform/hub/automerge/rules/test_review2_gates_central.py",
        "tests/platform/hub/automerge/test_record_class.py",
        "tests/platform/hub/automerge/test_rules_documents.py",
        "tests/platform/hub/core/test_vm_size.py",
        "tests/platform/hub/events/test_hinted_kinds.py",
        "tests/platform/hub/mergepolicy/test_golden.py",
        "tests/platform/hub/outbox/test_cut_bodies.py",
        "tests/platform/hub/outbox/test_cut_transition_schema.py",
        "tests/platform/hub/pulls/test_a38_review_parity.py",
        "tests/platform/hub/pulls/test_coordinated_reads.py",
        "tests/platform/hub/pulls/test_core_repos_doc.py",
        "tests/platform/hub/records/test_automerge_class.py",
        "tests/platform/hub/records/test_record_paths.py",
        "tests/platform/hub/records/test_record_readers.py",
        "tests/platform/hub/records/test_review_plan.py",
        "tests/platform/hub/scheduler/test_sessionroom.py",
        "tests/platform/hub/telemetry/test_views.py",
        "tests/platform/images/test_files.py",
        "tests/platform/images/test_harness_names_no_foreign_source.py",
        "tests/platform/images/test_harness_reference.py",
        "tests/platform/images/test_harness_roles.py",
        "tests/platform/images/test_harness_rules.py",
        "tests/platform/images/test_harness_switch_states.py",
        "tests/platform/images/test_no_auto_updates.py",
        "tests/platform/images/test_provisioning.py",
        "tests/platform/images/test_workvm_attribution.py",
        "tests/platform/images/test_workvm_node.py",
        "tests/platform/images/test_workvm_postgresql.py",
        "tests/platform/images/test_workvm_toolchains.py",
        "tests/platform/launcher/test_closed_surface.py",
        "tests/platform/launcher/test_every_call_has_deadline.py",
        "tests/platform/launcher/test_no_directory_lookup.py",
        "tests/platform/launcher/test_no_local_database.py",
        "tests/platform/launcher/test_one_account.py",
        "tests/platform/launcher/test_order_vectors.py",
        "tests/platform/launcher/test_plist.py",
        "tests/platform/launcher/test_portable_shell.py",
        "tests/platform/launcher/test_script_scenarios.py",
        "tests/platform/migrations/test_export_rules.py",
        "tests/platform/migrations/test_positions.py",
        "tests/platform/migrations/test_released.py",
        "tests/platform/monitoring/test_assets.py",
        "tests/platform/monitoring/test_ci_queue.py",
        "tests/platform/probes/test_m0_document.py",
        "tests/platform/release/test_components.py",
        "tests/platform/runner/ci/test_placed_device_step.py",
        "tests/platform/runner/crypto/test_copy.py",
        "tests/platform/runner/github/test_local_ci_path.py",
        "tests/platform/runner/github/test_pull_text_lines.py",
        "tests/platform/runner/github/test_pull_text_rule.py",
        "tests/platform/runner/github/test_text_rules.py",
        "tests/platform/runner/model/test_catalog.py",
        "tests/platform/runner/operations/test_review_record_form.py",
        "tests/platform/runner/operations/test_rules.py",
        "tests/platform/runner/queries/test_wiring.py",
        "tests/platform/runner/requests/test_shape.py",
        "tests/platform/runner/test_model_credentials_never.py",
        "tests/platform/runner/test_vm_size.py",
        "tests/platform/test_a38_visual_copy.py",
        "tests/platform/test_agent_ci_check.py",
        "tests/platform/test_agent_parity.py",
        "tests/platform/test_agent_person_parity.py",
        "tests/platform/test_agent_route_parity_table.py",
        "tests/platform/test_ci_budget.py",
        "tests/platform/test_ci_pins.py",
        "tests/platform/test_ci_plan.py::test_the_committed_tables_name_every_test_file_of_the_plan",
        "tests/platform/test_ci_token_apart.py",
        "tests/platform/test_ci_workflows.py",
        "tests/platform/test_contracts_version.py",
        "tests/platform/test_coverage_config.py",
        "tests/platform/test_derived_files.py",
        "tests/platform/test_develop_merge_gate.py",
        "tests/platform/test_disk_expected.py",
        "tests/platform/test_dispatch_status.py",
        "tests/platform/test_docs.py",
        "tests/platform/test_due_tests.py",
        "tests/platform/test_environment_twin.py",
        "tests/platform/test_event_bounds.py",
        "tests/platform/test_fixed_limits.py",
        "tests/platform/test_fleet_form.py",
        "tests/platform/test_guide_source.py",
        "tests/platform/test_heavy_results_check.py",
        "tests/platform/test_hub_call_inventory.py",
        "tests/platform/test_hygiene.py",
        "tests/platform/test_import_boundaries.py",
        "tests/platform/test_key_model.py",
        "tests/platform/test_konzept.py",
        "tests/platform/test_konzept_part_d.py",
        "tests/platform/test_light_consistency.py",
        "tests/platform/test_list_checks.py",
        "tests/platform/test_list_entries.py",
        "tests/platform/test_menu_bar_app.py",
        "tests/platform/test_migration_files.py",
        "tests/platform/test_modes_no_default.py",
        "tests/platform/test_moved_target_rule.py",
        "tests/platform/test_no_code_copies.py",
        "tests/platform/test_page_times.py",
        "tests/platform/test_passkey_free_accounts.py",
        "tests/platform/test_prerequisites.py",
        "tests/platform/test_pytest_shard.py::test_the_committed_table",
        "tests/platform/test_release_ancestry.py",
        "tests/platform/test_repeated_run.py",
        "tests/platform/test_response_times.py",
        "tests/platform/test_response_times_check.py",
        "tests/platform/test_response_times_touched.py",
        "tests/platform/test_review_hold.py",
        "tests/platform/test_rules_documents.py",
        "tests/platform/test_runner_coordination.py",
        "tests/platform/test_runner_decides_nothing.py",
        "tests/platform/test_runner_features.py",
        "tests/platform/test_runner_only_hosts_vms.py",
        "tests/platform/test_runner_raises.py",
        "tests/platform/test_runner_raises_guard.py",
        "tests/platform/test_skeleton.py",
        "tests/platform/test_staging_ci_parity.py",
        "tests/platform/test_text_only.py",
        "tests/platform/test_volume_known_over.py",
        "tests/platform/test_without_person.py",
        "tests/platform/test_workflow_run_catalog.py",
        "tests/platform/tool/test_modes.py",
        "tests/platform/tool/test_refusal_sources.py",
        "tests/platform/tool/test_refusals.py",
        "tests/platform/tool/test_task_glance.py",
        "tests/platform/tool/test_telegram_body.py",
        "tests/platform/tool/test_vmsize.py",
    ],
    "web": [
        "tests/build/agents-guide.test.ts",
        "tests/build/eslint-i18n.test.ts",
        "tests/build/live-check.test.ts",
        "tests/build/pwa.test.ts",
        "tests/build/theme-tokens.test.ts",
        "tests/core/config.test.ts",
        "tests/core/costs/contract.test.ts",
        "tests/core/crypto/imports.test.ts",
        "tests/core/database-truth.test.ts",
        "tests/core/explanations.test.ts",
        "tests/core/hygiene.test.ts",
        "tests/core/i18n-catalogs.test.ts",
        "tests/core/log/imports.test.ts",
        "tests/core/monitoring/audit.test.ts",
        "tests/core/monitoring/longtasks-views.test.ts",
        "tests/core/names-class.test.ts",
        "tests/core/no-recording.test.ts",
        "tests/core/notifications/fixture.test.ts",
        "tests/core/registrations.test.ts",
        "tests/core/requests/bodies.test.ts",
        "tests/core/subscriptions/kinds.test.ts",
        "tests/core/tasks/handling-contract.test.ts",
        "tests/core/vmsize.test.ts",
        "tests/core/work/catalog.test.ts",
        "tests/core/work/codes.test.ts",
        "tests/core/work/features.test.ts",
        "tests/core/work/kinds.test.ts",
        "tests/core/work/reader.test.ts",
        "tests/core/work/types.test.ts",
        "tests/scripts/calm-allow.test.ts",
        "tests/scripts/calm-c2.test.ts",
        "tests/scripts/calm-c3.test.ts",
        "tests/scripts/calm-c9.test.ts",
        "tests/scripts/list-markup.test.ts",
        "tests/scripts/page-budget.test.ts",
        "tests/scripts/volume-completeness.test.ts",
    ],
}
"""Every test of the light job: removing one from `tests/platform/light-consistency.json` fails
`test_the_list_is_exactly_the_pinned_one` until it is removed here too, with its reason in the pull request."""

STAY = {
    "platform": (
        "tests/platform/test_without_person.py",
        "tests/platform/test_fixed_limits.py",
        "tests/platform/test_konzept.py",
        "tests/platform/test_hygiene.py",
        "tests/platform/tool/test_modes.py",
        "tests/platform/tool/test_refusal_sources.py",
        "tests/platform/tool/test_refusals.py",
        "tests/platform/test_agent_parity.py",
        "tests/platform/test_key_model.py",
        "tests/platform/test_skeleton.py",
        "tests/platform/test_ci_pins.py",
    ),
    "web": (
        "tests/scripts/list-markup.test.ts",
        "tests/core/monitoring/audit.test.ts",
        "tests/core/work/kinds.test.ts",
        "tests/core/config.test.ts",
    ),
}
"""The consistency tests that stay listed in any case, also in a shorter list."""

RUN = {
    "platform": "python3 -I scripts/light_consistency.py platform guards",
    "tests1": "python3 -I scripts/light_consistency.py platform 1/2",
    "tests2": "python3 -I scripts/light_consistency.py platform 2/2",
    "web": "python3 -I scripts/light_consistency.py web",
}
"""The command of each part that runs listed tests."""
PARTS = {
    "platform": "platform tests",
    "tests1": "platform consistency tests 1 of 2",
    "tests2": "platform consistency tests 2 of 2",
    "web": "web checks and release build",
}
"""The parts of platform-pr-check, each a job on a runner of its own (ADR-1998, amendment on runners of their own), by
ID and name; the job `check` after them is the required check."""
TESTS = ("tests1", "tests2")
"""The parts that share the fast consistency tests of the platform (ADR-1998, amendment of 2027-01-02)."""
STEPS = {
    "platform": "The guards of what this change touches",
    "tests1": "The fast consistency tests of the platform",
    "tests2": "The fast consistency tests of the platform",
    "web": "The web checks and the release build checks of the web client",
}
"""The step of each part that runs its checks. tests/platform/test_ci_start_rule.py pins the script of the web step."""
VERDICT = "Every part that had to run passed"
"""The step of the job `check` that reads the results of the parts and fails unless every part passed: every part runs
on every run and decides itself whether the run needs its work (`NEED`)."""
NEED = "Whether this run needs this part"
"""The second step of the part `web`, right after the head check: it writes `needed=yes` or `needed=no` to
`GITHUB_OUTPUT`, and every later step of the part runs only on `yes` (`NEED_CONDITION`), so the job ends `success`
where the run does not need its work and never stands skipped: the release gate judges every job of the run."""
NEED_CONDITION = "steps.need.outputs.needed == 'yes'"
TITLES = {
    "web": "The static checks of the web client and the E2E harness",
    "build": "The release build checks of the web client",
}
"""The group of the web step's output that holds the output of each of its two checks, in this order."""
STAND_IN = """#!/bin/sh
echo "{name} $*"
if [ -n "$FAIL" ]; then case "{name} $*" in *"$FAIL"*) exit 7 ;; esac; fi
"""
"""A command of a part as `run_step` replaces it: it prints its call, and ends with 7 when that holds `FAIL`."""
WAIT = 120
"""The seconds a test waits for a step before it gives up; far more than a slow machine with one core needs for a step
whose commands are stand-ins."""
NODE_PROJECT = re.compile(r"tests/(?:core|build|scripts)/[\w./-]+\.test\.ts")
"""The files of the Vitest project `node` (web/vitest.config.ts: `tests/{core,build,scripts}/**/*.test.ts`)."""
INVENTORY = ROOT / "tests" / "platform" / "light-consistency-inventory.md"
"""The heavy tests that check repository files as well, each with the point of the rule it misses."""
INVENTORY_ENTRY = re.compile(r"^- `([^`]+)` - ", re.M)


def pr_job(name: str) -> dict[str, Any]:
    """The job `name` of platform-pr-check."""
    job: dict[str, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"][name]
    return job


def step_index(steps: list[dict[str, Any]], **match: str) -> int:
    found = [index for index, step in enumerate(steps) if all(step.get(key) == value for key, value in match.items())]
    assert len(found) == 1, (match, found)
    return found[0]


def test_every_listed_test_exists() -> None:
    for suite, tests in TOOL.listed().items():
        assert TOOL.missing(suite, tests) == [], suite
        for test in tests:
            if "::" in test:
                path, name = test.split("::", 1)
                assert re.search(rf"^def {re.escape(name)}\(", (ROOT / path).read_text("utf-8"), re.M), test


def test_the_list_is_sorted_and_without_duplicates() -> None:
    for suite, tests in TOOL.listed().items():
        assert tests == sorted(set(tests)), suite


def test_the_list_is_exactly_the_pinned_one() -> None:
    assert TOOL.listed() == LISTED


def test_these_tests_stay_listed() -> None:
    for suite, tests in STAY.items():
        assert set(tests) - set(LISTED[suite]) == set(), suite


def inventory() -> list[str]:
    """The repository paths of the heavy consistency tests that `INVENTORY` names, one list entry each."""
    return INVENTORY_ENTRY.findall(INVENTORY.read_text(encoding="utf-8"))


def test_every_path_of_the_inventory_exists() -> None:
    paths = inventory()
    assert paths
    assert [path for path in paths if not (ROOT / path).is_file()] == []
    assert len(paths) == len(set(paths))


def test_no_test_is_both_in_the_inventory_and_on_the_list() -> None:
    listed = TOOL.listed()
    light = {TOOL.file_of(test) for test in listed["platform"]}
    light |= {"web/" + TOOL.file_of(test) for test in listed["web"]}
    assert set(inventory()) & light == set()


def test_this_test_is_listed_itself() -> None:
    assert "tests/platform/test_light_consistency.py" in TOOL.listed()["platform"]


def test_the_platform_tests_are_platform_tests_and_the_web_tests_node_tests() -> None:
    listed = TOOL.listed()
    assert all(TOOL.file_of(test).startswith("tests/platform/") for test in listed["platform"])
    assert all(NODE_PROJECT.fullmatch(test) for test in listed["web"]), listed["web"]


def test_the_light_jobs_run_every_listed_test() -> None:
    """Every feature gets the platform suite in the parts `platform`, `tests1` and `tests2`, whose pieces together are
    the list (`test_the_pieces_of_platform_run_every_listed_test_exactly_once`), and the web suite in the part `web`
    when it changes what the web checks read (ADR-2546). A push runs no web or UI command (ADR-1998): the heavy
    test runs of the web client hold these tests, and the release into main needs their fresh rows (ADR-2559)."""
    python_action = "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0"
    node_action = "actions/setup-node@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce"
    install_run = TOOL.INSTALL.replace(" install ", " install -q ", 1)
    for name in PARTS:
        steps = pr_job(name)["steps"]
        python = step_index(steps, uses=python_action)
        install = step_index(steps, run=install_run)
        own = step_index(steps, name=STEPS[name])
        assert 0 < python < install < own, name
        decided = {"if": NEED_CONDITION} if name == "web" else {}
        for index in (python, install):
            assert set(steps[index]) <= {"name", "run", "uses", "with", *decided}, steps[index]
            assert steps[index].get("if") == decided.get("if"), steps[index]
        nodes = [index for index, step in enumerate(steps) if step.get("uses") == node_action]
        if name != "web":
            # the parts of the platform run on every event, a push as well, and need no Node (ADR-1998)
            assert nodes == []
            assert "if" not in steps[own], name
        else:
            (node,) = nodes
            assert install < node < own, name
            assert steps[node] == {"uses": node_action, **decided, "with": {"node-version-file": "web/.nvmrc"}}
    platform = pr_job("platform")["steps"]
    # the platform tests never read the launcher's build: no light job builds the launcher, and the heavy test run
    # `web/static checks of the end-to-end tests` runs that guard right after its launcher check
    # (`scripts/light_consistency.py launcher`)
    for name in TESTS:
        steps = pr_job(name)["steps"]
        assert steps[step_index(steps, name=STEPS[name])] == {
            "name": STEPS[name],
            "env": {"LAUNCHER_CHECK": "skipped"},
            "run": RUN[name],
        }
    # the part `platform` runs the guards with the tests that read the history they fetch
    assert platform[step_index(platform, name=STEPS["platform"])] == {
        "name": STEPS["platform"],
        "run": RUN["platform"],
    }
    lines = [line.strip() for line in step_run("web").splitlines()]
    start = lines.index("npm ci --prefix web \\")
    ui = "python3 -I scripts/light_consistency.py ui"
    assert lines[start + 1 : start + 3] == [f"&& {RUN['web']} \\", f"&& {ui} \\"]
    # the release build checks after the web checks, on the node_modules the web checks installed
    assert lines.index("web_static() {") < lines.index("web_build() {")
    assert "cd web && npm run build:check" in lines
    assert "make platform-web-check" in lines
    # no job of the light check runs the launcher check or the guard of its build (ADR-1998, amendment on runners of
    # their own)
    found = [
        (name, step.get("name"))
        for name in ("begin", *PARTS, "check")
        for step in pr_job(name)["steps"]
        if "launcher-check" in str(step.get("run")) or "light_consistency.py launcher" in str(step.get("run"))
    ]
    assert found == []
    kinds = json.loads((ROOT / "tests" / "platform" / "heavy-suites.json").read_text("utf-8"))["kinds"]
    heavy = [" && ".join(kind["commands"]) for kind in kinds]
    guard = r"make launcher-check && python3 (?:-I )?scripts/light_consistency\.py launcher"
    assert [text for text in heavy if re.search(guard, text)] != []
    # platform-static runs no check since ADR-2775: the part `platform` runs its static checks before its guards
    static = yaml.safe_load(WORKFLOW.with_name("platform-static.yml").read_text("utf-8"))["jobs"]["static"]["steps"]
    assert "light_consistency" not in yaml.safe_dump(static)
    assert step_index(platform, name="Static checks for this branch") < step_index(platform, name=STEPS["platform"])
    assert [text for text in heavy if "npm run test:coverage" in text] != []


def pieces(tests: list[str]) -> dict[str, list[str]]:
    """What each piece of `platform` runs of `tests`."""
    return {piece: TOOL.dealt(tests, piece) for piece in (TOOL.GUARDS, *TOOL.PIECES)}


def test_the_pieces_of_platform_run_every_listed_test_exactly_once() -> None:
    """The split drops nothing and runs nothing twice: the pieces together are the list, a file goes whole to one
    piece, and every piece has its own part of the workflow."""
    listed = TOOL.listed()["platform"]
    dealt = pieces(listed)
    assert sorted(test for tests in dealt.values() for test in tests) == listed
    files = [{TOOL.file_of(test) for test in tests} for tests in dealt.values()]
    assert sum(len(names) for names in files) == len(set().union(*files))
    assert all(dealt.values())
    ran = [
        str(step["run"])
        for job in ("begin", *PARTS, "check")
        for step in pr_job(job)["steps"]
        if "light_consistency.py platform" in str(step.get("run"))
    ]
    assert ran == [f"python3 -I scripts/light_consistency.py platform {piece}" for piece in dealt]


def test_the_tests_of_develops_history_run_where_it_is_fetched() -> None:
    """Only the guards fetch develop's history, so the tests that read it run with them and in no other job."""
    dealt = pieces(TOOL.listed()["platform"])
    assert {TOOL.file_of(test) for test in dealt[TOOL.GUARDS]} == set(TOOL.HISTORY_TESTS)


def test_the_two_jobs_of_the_consistency_tests_take_about_the_same_time() -> None:
    """A job that held most of the measured seconds would near the time limit again that the split keeps it from."""
    seconds = TOOL._shard_seconds(ROOT / "tests/platform/shard_seconds")
    dealt = pieces(TOOL.listed()["platform"])
    loads = [
        sum(seconds[name.removeprefix("tests/platform/")] for name in {TOOL.file_of(test) for test in dealt[piece]})
        for piece in TOOL.PIECES
    ]
    assert max(loads) <= 1.1 * min(loads), loads


def step_run(name: str) -> str:
    """The script of the step of the part `name` that runs its checks (`STEPS`)."""
    steps = pr_job(name)["steps"]
    run: str = steps[step_index(steps, name=STEPS[name])]["run"]
    return run


def verdict_run() -> str:
    """The script of the step of the job `check` that judges the parts (`VERDICT`)."""
    steps = pr_job("check")["steps"]
    run: str = steps[step_index(steps, name=VERDICT)]["run"]
    return run


def run_step(
    tmp_path: Path,
    name: str,
    *,
    event: str,
    ref: str = "refs/heads/feature",
    fail: str = "",
    run: str | None = None,
    stand_ins: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Runs the step of the part `name` as GitHub runs a step without `shell:` (`bash -e` and the script's file) for
    `event` on `ref`, with stand-ins for `python3`, `npm` and `make` first in `PATH` (`STAND_IN`; a command whose call
    holds `fail` ends with 7) and a `git` that fails, so a dispatch compares nothing and runs every check. `run` is the
    script to run instead of the committed one, `stand_ins` adds or replaces commands."""
    work = tmp_path / "work"
    (work / "web").mkdir(parents=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    commands = {command: STAND_IN.format(name=command) for command in ("python3", "npm", "make")}
    commands["git"] = "#!/bin/sh\nexit 1\n"
    for command, text in {**commands, **(stand_ins or {})}.items():
        (bin_dir / command).write_text(text, encoding="utf-8")
        (bin_dir / command).chmod(0o755)
    script = tmp_path / "step.sh"
    script.write_text(step_run(name) if run is None else run, encoding="utf-8")
    env = {
        **os.environ,
        "EVENT": event,
        "REF": ref,
        "FAIL": fail,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
    }
    # what the step of the job that runs this test told the platform tests is not the tested step's to inherit
    for variable in ("LAUNCHER_CHECK", "LAUNCHER_CHECK_RESULT", "LAUNCHER_BINARY"):
        env.pop(variable, None)
    return subprocess.run(
        ["bash", "-e", str(script)], cwd=work, env=env, capture_output=True, text=True, timeout=WAIT, check=False
    )


def groups_of(out: str) -> dict[str, str]:
    """The groups of a step's output: the title of each with the text it holds."""
    found: dict[str, str] = {}
    for chunk in out.split("::group::")[1:]:
        title, _, body = chunk.partition("\n")
        found[title] = body.partition("::endgroup::")[0]
    return found


def errors_of(out: str) -> list[str]:
    """The error annotations of a step's output."""
    return [line for line in out.splitlines() if line.startswith("::error")]


WEB_OUTPUT = (
    "npm ci --prefix web\n"
    f"{RUN['web']}\n"
    "python3 -I scripts/light_consistency.py ui\n"
    "make -j4 --output-sync=target PYTHON=python3 platform-static-web\n"
)
"""What the stand-ins print for the web checks when every command passes. The part has its runner to itself, so nothing
steps back with `nice` any more."""
WEB_EQUAL = (
    "the branch changes nothing the web checks read: only the Python checks of the E2E harness run\n"
    "make --output-sync=target PYTHON=python3 platform-static-e2e-py\n"
)
"""What the web checks of a feature dispatch print when the branch changes nothing they read (ADR-2546)."""
BUILD_EQUAL = "the branch changes nothing the release build reads: no release build check needed\n"
"""What the release build checks of a feature dispatch print in the same case."""
GIT_EQUAL = '#!/bin/sh\nif [ "$1" = merge-base ]; then echo a1b2c3d; fi\nexit 0\n'
"""A `git` whose fetch succeeds, that names a merge base and whose `diff --quiet` finds no difference."""
BUILD_OUTPUT = "make platform-web-check\n"
"""What the stand-in prints for the release build checks where no web checks installed the web client's packages:
`git` fails, so the comparison with develop skips nothing."""
BUILD_REUSED = "npm run build:check\n"
"""What the stand-in prints for the release build checks where the web checks installed the packages: the build in
`web/` on those `node_modules`, with no second `npm ci`."""


@pytest.mark.parametrize("event", ["workflow_dispatch", "merge_group"])
def test_the_web_part_runs_the_web_checks_and_then_the_release_build(tmp_path: Path, event: str) -> None:
    done = run_step(tmp_path, "web", event=event)
    assert done.returncode == 0, done.stdout + done.stderr
    assert groups_of(done.stdout) == {TITLES["web"]: WEB_OUTPUT, TITLES["build"]: BUILD_OUTPUT}
    assert list(groups_of(done.stdout)) == [TITLES["web"], TITLES["build"]]
    assert errors_of(done.stdout) == []


def test_the_release_build_reuses_the_packages_the_web_checks_installed(tmp_path: Path) -> None:
    """With `web/node_modules` in place (the `npm ci` of the web checks), the release build checks run
    `npm run build:check` in `web/` and install nothing again; the stand-in prints its working directory."""
    npm = '#!/bin/sh\necho "npm $*"\nif [ "$1" = ci ]; then mkdir -p web/node_modules; fi\n'
    done = run_step(tmp_path, "web", event="workflow_dispatch", stand_ins={"npm": npm})
    assert done.returncode == 0, done.stdout + done.stderr
    assert groups_of(done.stdout) == {TITLES["web"]: WEB_OUTPUT, TITLES["build"]: BUILD_REUSED}


@pytest.mark.parametrize(
    ("fail", "part", "groups"),
    [
        ("npm ci", "web", {"web": "npm ci --prefix web\n", "build": BUILD_OUTPUT}),
        ("light_consistency.py web", "web", {"web": "".join(WEB_OUTPUT.splitlines(keepends=True)[:2])}),
        ("light_consistency.py ui", "web", {"web": "".join(WEB_OUTPUT.splitlines(keepends=True)[:3])}),
        ("platform-static-web", "web", {"web": WEB_OUTPUT}),
        ("platform-web-check", "build", {"web": WEB_OUTPUT, "build": BUILD_OUTPUT}),
    ],
)
def test_a_failing_check_of_the_web_part_fails_it_and_the_other_check_still_runs(
    tmp_path: Path, fail: str, part: str, groups: dict[str, str]
) -> None:
    """The commands of the web checks are joined with `&&`: the first that fails ends them with its code. No exit code
    is lost: the step fails and names the check that failed, and the other check still ran."""
    done = run_step(tmp_path, "web", event="workflow_dispatch", fail=fail)
    assert done.returncode == 1, done.stdout + done.stderr
    expected = {TITLES[name]: text for name, text in groups.items()}
    expected.setdefault(TITLES["build"], BUILD_OUTPUT)
    assert groups_of(done.stdout) == expected
    assert errors_of(done.stdout) == [f"::error title={TITLES[part]}::exit code 7; see the group of this name"]


@pytest.mark.parametrize(("old", "new"), [('exit "$failed"', "exit 0"), ("|| code=$?", "|| code=0")])
def test_the_web_tests_catch_a_swallowed_exit_code(tmp_path: Path, old: str, new: str) -> None:
    """Mutation: a step that drops a check's exit code, or its own, passes with a failing check, which the test above
    refuses."""
    run = step_run("web")
    assert run.count(old) == 1
    done = run_step(tmp_path, "web", event="workflow_dispatch", fail="platform-web-check", run=run.replace(old, new))
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize(
    ("event", "ref", "skipped"),
    [
        ("workflow_dispatch", "refs/heads/feature", True),
        # bash compares the ref with case, as the first step does: `Develop` is compared like any feature branch
        ("workflow_dispatch", "refs/heads/Develop", True),
        # on develop the comparison would compare the tip with itself, and a dispatch on main keeps every part
        ("workflow_dispatch", "refs/heads/develop", False),
        ("workflow_dispatch", "refs/heads/main", False),
        # the merge queue checks the merge result, always
        ("merge_group", "refs/heads/gh-readonly-queue/develop/pr-7-abc", False),
    ],
)
def test_only_a_feature_dispatch_that_changes_nothing_it_reads_skips_the_web_and_build_checks(
    tmp_path: Path, event: str, ref: str, skipped: bool
) -> None:
    """With a `git` that finds no change of the branch, only a dispatch on a feature branch skips the release build,
    says so in one line and passes - also with a release build that would fail - and its web checks run only the
    Python checks of the E2E harness. The merge queue and a dispatch on develop or main never compare and run
    everything. (The stand-in `git` of the other tests fails: a comparison that is impossible runs the checks.)"""
    done = run_step(tmp_path / "web", "web", event=event, ref=ref, stand_ins={"git": GIT_EQUAL})
    assert done.returncode == 0, done.stdout
    assert groups_of(done.stdout) == {
        TITLES["web"]: WEB_EQUAL if skipped else WEB_OUTPUT,
        TITLES["build"]: BUILD_EQUAL if skipped else BUILD_OUTPUT,
    }
    red = run_step(
        tmp_path / "red", "web", event=event, ref=ref, fail="platform-web-check", stand_ins={"git": GIT_EQUAL}
    )
    assert red.returncode == (0 if skipped else 1), red.stdout


def run_verdict(
    tmp_path: Path, results: tuple[str, ...], run: str | None = None
) -> tuple[subprocess.CompletedProcess[str], str]:
    """Runs the step `VERDICT` of the job `check` with the results of the parts `platform` and `web`, and of the job
    `begin`, `tests1` and `tests2` where they did not pass, as its env gives them; the result and what it wrote to
    `GITHUB_ENV`."""
    script = tmp_path / "verdict.sh"
    script.write_text(verdict_run() if run is None else run, encoding="utf-8")
    github_env = tmp_path / "github_env"
    github_env.write_text("", encoding="utf-8")
    names = ("PLATFORM", "WEB", "BEGIN", "TESTS1", "TESTS2")
    given = (*results, *("success",) * (len(names) - len(results)))
    env = {**os.environ, **dict(zip(names, given, strict=True)), "GITHUB_ENV": str(github_env)}
    done = subprocess.run(
        ["bash", "-e", str(script)], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=WAIT, check=False
    )
    return done, github_env.read_text(encoding="utf-8")


DISPATCH = "workflow_dispatch"
FEATURE = "refs/heads/feature"
QUEUE = "refs/heads/gh-readonly-queue/develop/pr-7-abc"
STAGING = "refs/heads/staging"
GREEN = ("success", "success")
SKIPPED = ("success", "skipped")
WEB = "web checks and release build"


@pytest.mark.parametrize(
    ("results", "failed"),
    [
        # every part passed: on a push and a dispatch on staging the part `web` ends green at once
        (GREEN, ""),
        # a skipped part is missing: no part stands skipped, since the release gate judges every job of the run
        (SKIPPED, WEB),
        (("skipped", "success"), "platform tests"),
        # a part that has no result, failed or was cancelled
        (("success", ""), WEB),
        (("failure", "success"), "platform tests"),
        (("success", "cancelled"), WEB),
        (("success", "failure"), WEB),
        (("cancelled", "skipped"), "platform tests"),
        # a result that is no word of GitHub's is missing; it is never run as a command
        (("success", "$(touch x)"), WEB),
        # the first job as well, named after the parts
        (("success", "success", "failure"), "earlier results"),
        (("success", "success", ""), "earlier results"),
        (("failure", "success", "failure"), "platform tests"),
        # and each of the two jobs of the consistency tests
        (("success", "success", "success", "failure"), PARTS["tests1"]),
        (("success", "success", "success", "cancelled"), PARTS["tests1"]),
        (("success", "success", "success", "skipped"), PARTS["tests1"]),
        (("success", "success", "success", "success", "failure"), PARTS["tests2"]),
        (("success", "success", "success", "success", "cancelled"), PARTS["tests2"]),
        (("success", "success", "success", "success", ""), PARTS["tests2"]),
        (("success", "failure", "success", "success", "failure"), PARTS["tests2"]),
    ],
)
def test_the_job_check_is_green_only_when_every_part_is_green(
    tmp_path: Path, results: tuple[str, ...], failed: str
) -> None:
    """The required check: a part that is missing, skipped, failed or cancelled makes it red, and the first such part
    goes to `GITHUB_ENV` for the description of the commit status (`failed: <part>`)."""
    done, written = run_verdict(tmp_path, results)
    assert done.returncode == (1 if failed else 0), done.stdout + done.stderr
    assert written == (f"FAILED_PART={failed}\n" if failed else "")
    assert not (tmp_path / "x").exists()
    errors = errors_of(done.stdout)
    assert bool(errors) is bool(failed)
    if failed:
        assert errors[0].startswith(f"::error title={failed}::")
    if results == SKIPPED:
        assert f"{WEB}: missing\n" in done.stdout


CANCELLED_ERROR = (
    "cancelled by a newer commit or its time limit; the run did not finish, so it is not green (its status reads "
    "cancelled)"
)
"""What the verdict says of a cancelled part: a step cannot end `cancelled`, so the job ends red, and the annotation
says what the commit status says (ADR-2111, amendment of 2026-12-24)."""


@pytest.mark.parametrize(
    ("results", "errors"),
    [
        (("success", "cancelled"), [f"::error title={WEB}::{CANCELLED_ERROR}"]),
        (
            ("cancelled", "failure"),
            [
                f"::error title=platform tests::{CANCELLED_ERROR}",
                f"::error title={WEB}::failure, but this run needs it green",
            ],
        ),
    ],
)
def test_a_cancelled_part_is_named_cancelled_and_keeps_the_check_red(
    tmp_path: Path, results: tuple[str, str], errors: list[str]
) -> None:
    """A cancelled part is no failed part: the verdict names it cancelled, the step still fails (the check run is never
    green without its parts), and the part goes to `FAILED_PART` like a failed one."""
    done, written = run_verdict(tmp_path, results)
    assert done.returncode == 1, done.stdout + done.stderr
    assert errors_of(done.stdout) == errors
    assert written == f"FAILED_PART={errors[0].split('::')[1].removeprefix('error title=')}\n"


@pytest.mark.parametrize(
    ("old", "new", "results"),
    [
        # a skipped (missing) part counts as passed
        (
            'if [ "$result" = success ]; then',
            'if [ "$result" != failure ] && [ "$result" != cancelled ]; then',
            SKIPPED,
        ),
        # a part is not judged
        (f'verdict "{WEB}" "$WEB"\n', "", ("success", "failure")),
        ('verdict "platform tests" "$PLATFORM"\n', "", ("cancelled", "success")),
        ('verdict "earlier results" "$BEGIN"\n', "", ("success", "success", "failure")),
        (f'verdict "{PARTS["tests1"]}" "$TESTS1"\n', "", ("success", "success", "success", "failure")),
        (f'verdict "{PARTS["tests2"]}" "$TESTS2"\n', "", ("success", "success", "success", "success", "cancelled")),
        # a failed part does not fail the step
        ("  exit 1\n", "  exit 0\n", SKIPPED),
    ],
)
def test_the_verdict_tests_catch_a_wider_rule(tmp_path: Path, old: str, new: str, results: tuple[str, ...]) -> None:
    """Mutation: each change makes a run pass that the test above refuses."""
    script = verdict_run()
    assert script.count(old) == 1
    done, _written = run_verdict(tmp_path, results, run=script.replace(old, new))
    assert done.returncode == 0, done.stdout + done.stderr


def need_step(name: str) -> dict[str, Any]:
    """The deciding step `NEED` of the part `name`: the second step, right after the head check."""
    step: dict[str, Any] = pr_job(name)["steps"][1]
    assert step["name"] == NEED, name
    return step


def run_need(tmp_path: Path, *, event: str, ref: str, run: str | None = None) -> tuple[str, str]:
    """Runs the step `NEED` for `event` on `ref`; what it printed and what it wrote to `GITHUB_OUTPUT`."""
    script = tmp_path / "need.sh"
    script.write_text(need_step("web")["run"] if run is None else run, encoding="utf-8")
    output = tmp_path / "github_output"
    output.write_text("", encoding="utf-8")
    env = {**os.environ, "EVENT": event, "REF": ref, "GITHUB_OUTPUT": str(output)}
    done = subprocess.run(
        ["bash", "-e", str(script)], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=WAIT, check=True
    )
    return done.stdout, output.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("event", "ref", "needed"),
    [
        # a push and a dispatch on exactly staging have the platform tests alone (ADR-1998, amendment of 2026-12-24)
        ("push", "refs/heads/develop", False),
        ("push", STAGING, False),
        ("push", "refs/heads/main", False),
        (DISPATCH, STAGING, False),
        # bash compares with case: a dispatch on `Staging` or on another branch needs every part
        (DISPATCH, "refs/heads/Staging", True),
        (DISPATCH, "refs/heads/staging-fix", True),
        (DISPATCH, FEATURE, True),
        (DISPATCH, "refs/heads/develop", True),
        (DISPATCH, "refs/heads/main", True),
        ("merge_group", QUEUE, True),
    ],
)
def test_a_part_decides_whether_the_run_needs_its_work(tmp_path: Path, event: str, ref: str, needed: bool) -> None:
    """Where the run does not need the part, it says so in one line and writes `needed=no`; every later step then
    stands skipped by its condition, and the job ends green within seconds."""
    printed, written = run_need(tmp_path, event=event, ref=ref)
    assert written == f"needed={'yes' if needed else 'no'}\n"
    alone = "This run has the platform tests alone; this part has nothing to do and ends green.\n"
    assert printed == ("" if needed else alone)


@pytest.mark.parametrize(
    ("old", "new", "event", "ref"),
    [
        ('[ "$REF" = refs/heads/staging ]', "true", DISPATCH, FEATURE),
        ('[ "$EVENT" = workflow_dispatch ] && ', "", "merge_group", STAGING),
        ('if [ "$EVENT" = push ]; then alone=yes; fi', "", "push", "refs/heads/develop"),
    ],
)
def test_the_decision_tests_catch_a_changed_rule(tmp_path: Path, old: str, new: str, event: str, ref: str) -> None:
    """Mutation: each change gives a run the other answer than the test above wants."""
    run = need_step("web")["run"]
    assert run.count(old) == 1
    (tmp_path / "mutated").mkdir()
    _printed, mutated = run_need(tmp_path / "mutated", event=event, ref=ref, run=run.replace(old, new))
    _printed, kept = run_need(tmp_path, event=event, ref=ref)
    assert mutated != kept


def test_the_web_part_decides_and_every_later_step_follows_the_decision() -> None:
    """The part `web` has the deciding step, with its values only through env, and every step after it runs only on
    `needed=yes`; nothing of the part runs before it but the head check."""
    step = need_step("web")
    assert step["id"] == "need"
    assert step["env"] == {"EVENT": "${{ github.event_name }}", "REF": "${{ github.ref }}"}
    assert set(step) == {"name", "id", "env", "run"}
    assert "${{" not in step["run"]
    later = pr_job("web")["steps"][2:]
    assert later
    assert [item.get("if") for item in later] == [NEED_CONDITION] * len(later)


def test_the_job_check_reads_each_part_through_env_and_runs_after_all_of_them() -> None:
    """The results reach the script only through env, the job starts after the job `begin` and every part in every run
    of the light checks (`always()`, so it never stands skipped), and its steps are the head check, the two that take an
    earlier result off a repeated run (tests/platform/test_repeated_run.py), the verdict, the posts for the part
    `platform` (tests/platform/test_list_checks.py, tests/platform/test_dispatch_status.py), the light result of a head
    of develop (the latter as well), the comparison of the whole event with the CI budget
    (tests/platform/test_ci_budget.py) and the status."""
    job = pr_job("check")
    assert job["needs"] == ["begin", *PARTS]
    assert job["if"].startswith("always() && (")
    steps = job["steps"]
    assert [step.get("name") for step in steps] == [
        "The event, branch and head are the ones this job may run for",
        "An earlier result counts no longer while this run goes",
        "An earlier light result of this head of develop counts no longer while this run goes",
        VERDICT,
        "Post the verdicts on the two lists of the release gate",
        "Report the result of the static checks as a commit status",
        "Report the light result of this head of develop",
        "The running time of this event against the CI budget",
        "Report the result of the dispatched run as a commit status",
    ]
    verdict = steps[3]
    assert verdict["env"] == {
        "BEGIN": "${{ needs.begin.result }}",
        "PLATFORM": "${{ needs.platform.result }}",
        "TESTS1": "${{ needs.tests1.result }}",
        "TESTS2": "${{ needs.tests2.result }}",
        "WEB": "${{ needs.web.result }}",
    }
    assert set(verdict) == {"name", "env", "run"}
    assert "${{" not in verdict["run"]
    for name, title in {"begin": "earlier results", **PARTS}.items():
        assert pr_job(name)["name"] == title
        assert f'verdict "{title}" "${name.upper()}"\n' in verdict["run"]


# What the web part of the job reads outside `web/` and `e2e/platform` (ADR-2546). The part leaves the web checks out
# when the branch changes none of its `web_paths`, so a read the list lacks would go unchecked. This guard is a light
# test: it runs for the pull request that adds the read.

TS_TEXT = r"""(?:'[^'\n]*'|"[^"\n]*"|`[^`\n]*`)"""
"""A string of a TypeScript or JavaScript file, on one line."""
TS_UP = re.compile(r"""['"`]((?:\./)?(?:\.\./)*\.\.(?:/[^'"`\n]*)?)['"`]""")
"""A string that is a path out of its own directory (`'../../../contracts/common.json'`, also after `./`)."""
TS_CWD = re.compile(
    r"\b(?:readFileSync|readFile|readdirSync|readdir|existsSync|statSync|createReadStream|resolve)"
    r"""\(\s*['"`]((?:\./)?\.\./[^'"`\n]*)"""
)
"""The first argument of a call that reads it from the working directory (`readFileSync('../docs/a.md')`): `web/` or
`e2e/platform`, where the checks run."""
TS_BASED = re.compile(r"""\$\{(REPO_DIR|WEB_DIR|WEB)\}([^'"`\n$]*)""")
"""A template that starts at a known directory (`${REPO_DIR}scripts/a.py`, `${WEB_DIR}/../docs/a.md`)."""
TS_OWN = r"dirname\(fileURLToPath\(import\.meta\.url\)\)|import\.meta\.dirname|__dirname"
"""The directory of the file itself."""
TS_JOINED = re.compile(rf"({TS_OWN}|[\w$.]+(?:\(\))?|[)\]])\s*,\s*({TS_TEXT}(?:\s*,\s*{TS_TEXT})*)")
"""A base and the strings after it, as in `join(HERE, '..', '..', 'contracts', 'common.json')`."""
TS_STEP_UP = re.compile(r""",\s*['"`]\.\.""")
"""What a file with a joined path out of its base holds; the search for `TS_JOINED` is slower."""
REPO_BASE = "REPO_DIR"
"""The base that is the root of the repository (`web/e2e/fixtures/env.ts`)."""
WEB_BASES = {"WEB", "WEB_DIR", "process.cwd()"}
"""The bases that are `web/`. Any other name is unknown: its path counts from `web/` and from the file's directory."""
WEB_NOT_READ = {
    ".venv/bin/python": {"web/e2e/fixtures/env.ts"},
    ".": {
        "web/e2e/fixtures/env.ts",
        "web/scripts/build-check.mjs",
        "web/tests/build/e2e-fixtures.test.ts",
        "web/tests/core/notifications/work-kinds.test.ts",
        "web/tests/ui/subscriptions-parity.test.tsx",
    },
    "docs/platform/adr/1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md": {
        "web/tests/core/pulls/address.test.ts"
    },
    "docs/platform/billing/price-list-2026-11-24.json": {
        "e2e/platform/specs/e2e-46-billing.spec.ts",
        "e2e/platform/specs/e2e-61-no-approval.spec.ts",
    },
    "docs/platform/measurements/page-times.csv": {"web/e2e/volume/maximum.ts"},
    "docs/platform/measurements/response-times.csv": {"web/e2e/volume/maximum.ts"},
    "docs/platform/runbooks/hub-operation.md": {"web/tests/ui/platform-ops-sources.test.tsx"},
    "docs/platform/spec/06-web.md": {"web/tests/ui/shell.test.tsx"},
    "scripts/hub_test_server.py": {"web/e2e/fixtures/global-setup.ts"},
    "scripts/list_entries.py": {"web/e2e/volume/maximum.ts"},
    "src/agent_hub/static": {"web/e2e/fixtures/env.ts", "web/scripts/build.mjs", "web/vite.config.ts"},
    "tests/vectors/passkey.json": {"web/tests/core/net/signing.test.ts"},
}
"""The paths outside `web_paths` that a file of `web/` or `e2e/platform` names, with these files (`.`: the root of the
repository). The web part reads none of them: they are read while a test runs that `check` does not run (the heavy
suites run it), `web/scripts/build-check.mjs` looks for the root's name in the build's output, and
`src/agent_hub/static` is where the build writes. A new entry belongs here only for such a file."""
OWN_PARENT = {"web/tests/scripts/volume-completeness.test.ts": "join(full, '..')"}
"""A listed test that names the parent of a file it writes into a temporary directory, no path of the repository."""


def ts_reads(name: str, text: str) -> set[str]:
    """The paths of the repository outside `web/` and `e2e/platform` that the file `name` with the content `text`
    names: as one string, as a template that starts at a known directory, or joined from separate strings to a
    base."""
    own = Path(name).parent.as_posix()
    cwd = "e2e/platform" if name.startswith("e2e/platform/") else "web"
    targets = [f"{own}/{up}" for up in TS_UP.findall(text)]
    targets += [f"{cwd}/{up}" for up in TS_CWD.findall(text)]
    targets += [f"{'.' if base == REPO_BASE else 'web'}/{rest}" for base, rest in TS_BASED.findall(text)]
    if REPO_BASE in text or TS_STEP_UP.search(text):
        for base, strings in TS_JOINED.findall(text):
            parts = [string[1:-1] for string in re.findall(TS_TEXT, strings)]
            if base == REPO_BASE:
                targets.append("/".join([".", *parts]))
            elif any(part == ".." or part.startswith("../") for part in parts):
                bases = ["web"] if base in WEB_BASES else [own] if re.fullmatch(TS_OWN, base) else ["web", own]
                targets += ["/".join([start, *parts]) for start in bases]
    found = set()
    for target in targets:
        # a template is a path up to its first value (`../contracts/fixtures/${name}.json`)
        path = os.path.normpath(target.split("${")[0])
        if path != ".." and not path.startswith("../") and not below(path, ("web", "e2e/platform")):
            found.add(path)
    return found


def below(path: str, entries: tuple[str, ...]) -> bool:
    """Whether `path` is one of `entries` or lies below one."""
    return any(path == entry or path.startswith(f"{entry}/") for entry in entries)


def web_reads() -> dict[str, set[str]]:
    """What `ts_reads` finds in the tracked files of `web/` and `e2e/platform`: each path with the files."""
    listed = subprocess.run(
        ["git", "ls-files", "-z", "web", "e2e/platform"], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout
    found: dict[str, set[str]] = {}
    for name in listed.split("\0"):
        if name.endswith((".ts", ".tsx", ".mjs", ".js", ".json")):
            text = (ROOT / name).read_text(encoding="utf-8")
            if name in OWN_PARENT:
                assert OWN_PARENT[name] in text, name
                text = text.replace(OWN_PARENT[name], "")
            for path in ts_reads(name, text):
                found.setdefault(path, set()).add(name)
    return found


def test_the_web_paths_cover_what_the_web_checks_read() -> None:
    """Every path outside `web/` and `e2e/platform` that one of their files names is one of the part's `web_paths` or
    lies below one, or is read only by a test the job does not run (`WEB_NOT_READ`): a test of the light list that
    starts to read another file, or an import tsc follows, fails this test."""
    paths = tuple(step_run("web").partition("web_paths=(")[2].partition(")")[0].split())
    assert {"web", "e2e/platform", "contracts"} <= set(paths)
    # Prettier reads `.editorconfig` from every parent directory of `web/` and `e2e/platform`; there is none today
    assert {".editorconfig", "e2e/.editorconfig"} <= set(paths)
    for entry in paths:
        assert (ROOT / entry).exists() or entry.endswith(".editorconfig"), entry
    reads = web_reads()

    def outside(entries: tuple[str, ...]) -> dict[str, set[str]]:
        return {path: files for path, files in reads.items() if not below(path, entries)}

    assert outside(paths) == WEB_NOT_READ
    for entry in ("contracts", "src/agent_platform/guide.md", "docs/platform/calm-pages-work-packages.md"):
        assert outside(tuple(other for other in paths if other != entry)) != WEB_NOT_READ, entry
    run = {f"web/{test}" for test in (*TOOL.listed()["web"], *TOOL.UI_TESTS)}
    for path, files in WEB_NOT_READ.items():
        assert files & run == set(), path
        # tsc follows an import whatever test runs, so an imported file is always a listed path
        for file in files:
            text = (ROOT / file).read_text(encoding="utf-8")
            assert not re.search(rf"""\b(?:from|import)\b\s*\(?\s*['"][./]*{re.escape(path)}['"]""", text), file


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("import a from '../../../docs/a.json';", {"docs/a.json"}),
        ("readFileSync(new URL(`../../../docs/${name}.md`, import.meta.url))", {"docs"}),
        ("join(WEB_DIR, '..', 'docs', 'a.md')", {"docs/a.md"}),
        ("resolve(process.cwd(), '../docs/a.md')", {"docs/a.md"}),
        # separate parts on any other base, also over several lines
        ("join(import.meta.dirname, '..', '..', '..', 'docs', 'a.md')", {"docs/a.md"}),
        ("join(dirname(fileURLToPath(import.meta.url)), '..', '..', '..', 'docs')", {"docs"}),
        ("join(\n  HERE,\n  '..',\n  '..',\n  '..',\n  'docs/a.md',\n)", {"docs/a.md"}),
        ('path.join(CLIENT, "..", "docs", "a.md")', {"docs/a.md"}),
        ("join(base(), 'x', '..', '..', 'docs')", {"docs"}),
        # from the root of the repository, from `web/` in a template, from the working directory, and after `./`
        ("join(REPO_DIR, 'docs', 'a.md')", {"docs/a.md"}),
        ("`${REPO_DIR}docs/a.md`", {"docs/a.md"}),
        ("`${REPO_DIR}/docs/${name}.md`", {"docs"}),
        ("`${WEB_DIR}/../docs/a.md`", {"docs/a.md"}),
        ("readFileSync('../docs/a.md', 'utf8')", {"docs/a.md"}),
        ("import a from './../../../docs/a.json';", {"docs/a.json"}),
        # the root alone, from which a file may name anything
        ("const ROOT = join(HERE, '..', '..', '..');", {"."}),
        # paths that stay inside `web/`, or name nothing of the repository
        ("import a from '../helpers';", set()),
        ("join(WEB_DIR, 'src', '..', 'tests')", set()),
        ("join(REPO_DIR, 'web', 'src')", set()),
        ("`${WEB_DIR}node_modules/.cache`", set()),
        ("import a from './../helpers';", set()),
        ("join(WEB_DIR, '..', 'e2e', 'platform')", set()),
        ("expect(names).toEqual(['a', 'b'])", set()),
    ],
)
def test_the_guard_of_the_web_paths_sees_each_form_of_a_path(text: str, found: set[str]) -> None:
    assert ts_reads("web/tests/core/a.test.ts", text) == found


ESLINT_PARTS = {
    "@eslint/js",
    "eslint-config-prettier",
    "eslint-plugin-react-hooks",
    "globals",
    "typescript-eslint",
    "./eslint/i18n.js",
}
"""What the configuration of ESLint for the web client loads. The rules of each judge a file by its own text."""
NEEDS_MORE = re.compile(
    r"parserOptions|projectService|TypeChecked|\bimport\(|\brequire\(|getBuiltinModule\(|getTypeChecker|readFile"
)
"""What a rule needs that reads types or another file."""
LOADS = re.compile(r"^import |^export [^\n]*\bfrom ['\"]|^\} from ['\"]|getBuiltinModule", re.M)
"""How a file of rules loads another module. The configuration names `getBuiltinModule` as a name it forbids."""
WHOLE_COMMENT = re.compile(r"^[ \t]*(?://[^\n]*|/\*.*?\*/)", re.M | re.S)
"""A comment that begins its line: one that names `import()` loads nothing."""


def test_no_rule_of_eslint_judges_a_file_by_another_one() -> None:
    """The light check lints the changed files of the web client alone (`scripts/web_lint.py`, ADR-2546). A rule that
    reads types, or a plugin that follows imports, could find something new in a file nobody changed: a configuration
    with one fails here until that script reads every file again or the plugin is known to judge each file alone."""
    config = (ROOT / "web/eslint.config.js").read_text(encoding="utf-8")
    assert set(re.findall(r"^import .* from '([^']+)';$", config, re.M)) == ESLINT_PARTS
    assert config.count("\nimport ") == len(ESLINT_PARTS)
    own = WHOLE_COMMENT.sub("", (ROOT / "web/eslint/i18n.js").read_text(encoding="utf-8"))
    assert LOADS.findall(own) == []
    assert len(LOADS.findall("import 'a';\nexport {\n  b,\n} from 'b';\nexport * from \"c\";\n")) == 3
    assert [NEEDS_MORE.findall(text) for text in (WHOLE_COMMENT.sub("", config), own)] == [[], []]
    assert NEEDS_MORE.findall(WHOLE_COMMENT.sub("", "/* import('a') */\n// import('b')\nawait import('c');\n"))
    assert [path.name for path in (ROOT / "web/eslint").iterdir()] == ["i18n.js"]


PLANNED_SECONDS = 320.0
"""The most the listed platform tests may hold in `tests/platform/shard_seconds`, in seconds of that table. A table sum
of about 300 s took 176 and 178 s in the push runs 51555144266 and 51555578349, where the tests run alone, and 320 and
321 s in the feature runs 51579094277 and 51580358544, beside the whole web part on a slow runner. In proportion 320 s
are about 190 s and 342 s, of the 420 s one job had with its setup. Two jobs share the tests since the amendment of
ADR-1998 of 2027-01-02; the bound stays, since their work still counts in full in the budget of the event."""


def test_the_planned_platform_tests_stay_below_the_limit_of_the_job() -> None:
    """The jobs must not grow into their limit unnoticed: a new test on the light list, or a renewed measurement, that
    takes the list over `PLANNED_SECONDS` fails here, in the pull request that brings it. Then make a listed test
    faster, or leave the new one to the heavy suites; the limit of the job has no minute to get (CONTRIBUTING.md,
    "Default CI budget"). A file listed by test counts whole."""
    seconds = TOOL._shard_seconds(ROOT / "tests/platform/shard_seconds")
    files = {TOOL.file_of(test).removeprefix("tests/platform/") for test in TOOL.listed()["platform"]}
    planned = {file: seconds[file] for file in files}
    slowest = sorted(planned.items(), key=lambda item: -item[1])[:5]
    assert sum(planned.values()) <= PLANNED_SECONDS, slowest


def test_the_light_job_stays_light() -> None:
    """Every job of the light check keeps its safety net of 10 minutes against a hung job on every event, which is no
    budget (CONTRIBUTING.md, "Default CI budget", tests/platform/test_ci_budget.py), and none calls another script of
    the repository."""
    jobs = [pr_job(name) for name in (*PARTS, "check")]
    assert all(job["timeout-minutes"] == 10 for job in jobs)
    scripts = {
        found
        for job in jobs
        for step in job["steps"]
        for found in re.findall(r"scripts/[\w./-]+", str(step.get("run") or ""))
    }
    # the last one stands among the paths of the web checks alone: `make platform-static-web` starts it
    assert scripts == {
        "scripts/check_markdown.py",
        "scripts/light_consistency.py",
        "scripts/list_checks.py",
        "scripts/web_lint.py",
    }


def test_the_script_runs_exactly_the_listed_tests() -> None:
    listed = TOOL.listed()
    platform = TOOL.command("platform", listed["platform"])
    assert platform[1:3] == ["-m", "pytest"]
    assert platform[platform.index("-c") + 1] == "tests/platform/pytest.ini"
    assert "--dist=loadfile" in platform
    # the collections that keep the pauses out of a hub's statements: no listed test times one
    assert platform[platform.index("no:heap") - 1] == "-p"
    assert "--no-loadscope-reorder" in platform
    ordered = platform[platform.index("--durations=10") + 1 :]
    assert sorted(ordered) == listed["platform"]
    seconds = TOOL._shard_seconds(ROOT / "tests/platform/shard_seconds")
    durations = [seconds[TOOL.file_of(test).removeprefix("tests/platform/")] for test in ordered]
    assert durations == sorted(durations, reverse=True)
    web = TOOL.command("web", listed["web"])
    assert web[: web.index("--project") + 2] == ["npx", "--no-install", "vitest", "run", "--project", "node"]
    assert web[-len(listed["web"]) :] == listed["web"]
    assert TOOL.base("platform") == ROOT
    assert TOOL.base("web") == ROOT / "web"


def test_main_refuses_a_missing_test_and_a_wrong_argument(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert TOOL.main([]) == 2
    assert TOOL.main(["legacy"]) == 2
    data = json.loads(TOOL.LIST.read_text("utf-8"))
    data["web"] = [*data["web"], "tests/core/gone.test.ts"]
    changed = tmp_path / "light-consistency.json"
    changed.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(TOOL, "LIST", changed)
    monkeypatch.setattr(TOOL, "ROOT", tmp_path)
    assert TOOL.main(["web"]) == 2
    assert "web: tests/core/gone.test.ts does not exist" in capsys.readouterr().err


def test_the_script_as_a_program_exits_with_the_code_of_main(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", [str(SCRIPT)])
    with pytest.raises(SystemExit) as exit_:
        runpy.run_path(str(SCRIPT), run_name="__main__")
    assert exit_.value.code == 2
    assert capsys.readouterr().err == (
        "usage: light_consistency.py platform|web|ui|launcher\n       light_consistency.py platform guards|1/2|2/2\n"
    )


@pytest.mark.parametrize(
    "argv",
    [
        ["platform", "1/3"],
        ["platform", "3/2"],
        ["platform", ""],
        ["web", "1/2"],
        ["platform", "1/2", "2/2"],
        ["ui", "1/2"],
    ],
)
def test_main_refuses_a_piece_that_does_not_exist(argv: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(TOOL.subprocess, "run", lambda *args, **kw: pytest.fail("nothing may run"))
    assert TOOL.main(argv) == 2


@pytest.mark.parametrize("piece", ["guards", "1/2", "2/2"])
def test_a_piece_runs_its_tests_alone_and_only_the_piece_guards_runs_the_guards(
    piece: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs: list[list[str]] = []

    def run(command: list[str], *, cwd: Path, check: bool) -> subprocess.CompletedProcess[str]:
        runs.append(command)
        # a guard that fails fails its piece, although the tests pass
        return subprocess.CompletedProcess(command, 0 if "pytest" in command else 1)

    monkeypatch.setattr(TOOL.subprocess, "run", run)
    monkeypatch.setattr(TOOL, "unfit", lambda root: [])
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/develop")
    monkeypatch.delenv("GITHUB_EVENT_NAME", raising=False)
    assert TOOL.main(["platform", piece]) == (1 if piece == TOOL.GUARDS else 0)
    *guards, tests = runs
    assert tests == TOOL.command("platform", TOOL.dealt(LISTED["platform"], piece))
    assert len(guards) == (1 + len(TOOL.TOUCHED_GUARDS) if piece == TOOL.GUARDS else 0)


@pytest.mark.parametrize("suite", ["platform", "web"])
def test_main_runs_the_listed_tests_and_returns_their_exit_code(
    suite: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runs: list[tuple[list[str], Path, bool]] = []

    def run(command: list[str], *, cwd: Path, check: bool) -> subprocess.CompletedProcess[str]:
        runs.append((command, cwd, check))
        return subprocess.CompletedProcess(command, 3)

    monkeypatch.setattr(TOOL.subprocess, "run", run)
    monkeypatch.setattr(TOOL, "unfit", lambda root: [])
    monkeypatch.setenv("GITHUB_ACTIONS", "")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/feature")
    assert TOOL.main([suite]) == 3
    expected = TOOL.command(suite, LISTED[suite])
    guard = (
        [
            ([sys.executable, "-I", *TOOL.RAISE_GUARD], ROOT, False),
            *(
                ([sys.executable, *check], ROOT, False)
                for what, check in TOOL.TOUCHED_GUARDS.items()
                if what != "heavy test runs"
            ),
        ]
        if suite == "platform"
        else []
    )
    assert runs == [*guard, (expected, ROOT if suite == "platform" else ROOT / "web", False)]
    apart = "touched heavy test runs: no light check; the check `heavy test rows` of the pull request judges their rows"
    said = [apart] if suite == "platform" else []
    assert capsys.readouterr().out.splitlines() == [*said, "+ " + " ".join(expected)]


@pytest.mark.parametrize(
    "case",
    [
        ("true", 1, 0, 1),  # a finding of the guard fails the run, also when the tests pass
        ("true", -9, 0, -9),  # so does a guard a signal ended
        ("", 1, 0, 1),
        ("true", 2, 0, 2),  # no history in the job is a failure
        ("", 2, 0, 0),  # no history on a laptop or in a work VM: said, and the tests decide
        ("true", 0, 4, 4),
        ("true", 1, 4, 4),
    ],
)
def test_the_platform_run_takes_the_raise_guard(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], case: tuple[str, int, int, int]
) -> None:
    actions, guard, tests, code = case
    guards: list[list[str]] = []

    def run(command: list[str], *, cwd: Path, check: bool) -> subprocess.CompletedProcess[str]:
        if TOOL.RAISE_GUARD[0] in command:
            guards.append(command)
            return subprocess.CompletedProcess(command, guard)
        return subprocess.CompletedProcess(command, tests if "pytest" in command else 0)

    monkeypatch.setenv("GITHUB_ACTIONS", actions)
    monkeypatch.setattr(TOOL.subprocess, "run", run)
    monkeypatch.setattr(TOOL, "unfit", lambda root: [])
    assert TOOL.main(["platform"]) == code
    assert ("runner raises not checked" in capsys.readouterr().err) == (not actions and guard == 2)
    # only the job fetches develop's history; a laptop's or a work VM's clone is checked as it is
    assert guards == [[sys.executable, "-I", *TOOL.RAISE_GUARD, *(["--fetch"] if actions else [])]]


@pytest.mark.parametrize(
    "case",
    [
        ("true", 1, 0, 1),  # what is touched and not renewed fails the run, also when the tests pass
        ("true", -9, 0, -9),  # so does a guard a signal ended
        ("", 1, 0, 1),
        ("true", 2, 0, 2),  # not judged in the job is a failure
        ("", 2, 0, 0),  # no history elsewhere: said, and the tests decide
        ("true", 0, 0, 0),
        ("true", 1, 4, 4),
    ],
)
@pytest.mark.parametrize("what", ["endpoints", "heavy test runs", "inventory entries", "page times"])
def test_the_platform_run_takes_the_guards_of_what_the_change_touches(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], what: str, case: tuple[str, int, int, int]
) -> None:
    actions, guard, tests, code = case

    def run(command: list[str], *, cwd: Path, check: bool) -> subprocess.CompletedProcess[str]:
        if "pytest" in command:
            return subprocess.CompletedProcess(command, tests)
        return subprocess.CompletedProcess(command, guard if TOOL.TOUCHED_GUARDS[what][0] in command else 0)

    monkeypatch.setenv("GITHUB_REF", "refs/heads/develop")
    monkeypatch.delenv("GITHUB_EVENT_NAME", raising=False)
    monkeypatch.setenv("GITHUB_ACTIONS", actions)
    monkeypatch.setattr(TOOL.subprocess, "run", run)
    monkeypatch.setattr(TOOL, "unfit", lambda root: [])
    assert TOOL.main(["platform"]) == code
    assert (f"touched {what} not checked" in capsys.readouterr().err) == (not actions and guard == 2)


def test_the_merge_queue_leaves_the_rows_of_the_branch_to_its_head(monkeypatch: pytest.MonkeyPatch) -> None:
    """A squashed commit does not show which rows the branch entered nor where it began; the endpoints are judged there
    as well."""
    monkeypatch.setenv("GITHUB_EVENT_NAME", "merge_group")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/gh-readonly-queue/develop/pr-1-a")
    monkeypatch.setattr(TOOL.subprocess, "run", lambda command, **_: subprocess.CompletedProcess(command, 1))
    assert [TOOL.touched_guard(what) for what in TOOL.TOUCHED_GUARDS] == [1, 0, 0, 1]


def test_the_page_times_are_a_guard_of_what_the_change_touches() -> None:
    """The list of the page times is judged by the light check whenever a change touches it (`page_times.py
    --touched`), as the response times of a touched endpoint are."""
    assert TOOL.TOUCHED_GUARDS["page times"] == ("scripts/page_times.py", "--touched")


@pytest.mark.parametrize(
    ("ref", "code"),
    [
        ("refs/heads/develop", 1),
        ("refs/heads/staging", 1),
        ("refs/heads/main", 1),
        ("refs/heads/Develop", 0),
        ("refs/heads/feature", 0),
        (None, 0),  # a laptop or a work VM
    ],
)
def test_no_light_check_of_a_pull_request_asks_for_the_row_of_a_heavy_run(
    monkeypatch: pytest.MonkeyPatch, ref: str | None, code: int
) -> None:
    """A heavy run starts only after fully green light checks (ADR-3478)."""
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.delenv("GITHUB_REF", raising=False)
    if ref:
        monkeypatch.setenv("GITHUB_REF", ref)
    monkeypatch.setattr(TOOL.subprocess, "run", lambda command, **_: subprocess.CompletedProcess(command, 1))
    assert TOOL.touched_guard("heavy test runs") == code


@pytest.mark.parametrize(
    "path",
    [
        "",
        "web/src/ui/screens/open-pulls/OpenPullsScreen.tsx",
        "web/src/ui/screens/pull-overview/PullOverview.tsx",
        "web/src/core/repos/openCounts.ts",
        "web/tests/ui/harness.tsx",
        "web/tests/ui/open-pulls.test.tsx",
        "web/src/ui/release/ApprovalKeys.tsx",
        "web/package-lock.json",
    ],
)
def test_ui_selection_on_a_feature(monkeypatch: pytest.MonkeyPatch, path: str) -> None:
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/feature")
    monkeypatch.setattr(subprocess, "run", lambda *args, **kw: None)

    def diff(args: list[str], **kw: Any) -> bytes:
        assert args[-4:] == ["FETCH_HEAD", "HEAD", "--", "web/"]
        return path.encode()

    monkeypatch.setattr(subprocess, "check_output", diff)
    assert TOOL.ui_tests() == (list(TOOL.UI_TESTS) if path else [])


def test_ui_diff_failure_and_combined_heads_run_both_files(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: Any, **kwargs: Any) -> None:
        raise subprocess.TimeoutExpired("git", 15)

    monkeypatch.setattr(subprocess, "run", fail)
    monkeypatch.setenv("GITHUB_REF", "refs/heads/feature")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    expected = ["tests/ui/open-pulls.test.tsx", "tests/ui/release-keys.test.tsx"]
    assert TOOL.ui_tests() == expected
    monkeypatch.setattr(subprocess, "run", lambda *args, **kw: pytest.fail("unexpected fetch"))
    for branch in ("develop", "staging", "main"):
        monkeypatch.setenv("GITHUB_REF", f"refs/heads/{branch}")
        for event in ("push", "workflow_dispatch"):
            monkeypatch.setenv("GITHUB_EVENT_NAME", event)
            assert TOOL.ui_tests() == expected


def test_ui_command_propagates_failures(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    calls: list[list[str]] = []

    def run(args: list[str], *, cwd: Path, check: bool) -> subprocess.CompletedProcess[str]:
        assert cwd == ROOT / "web"
        assert not check
        calls.append(args)
        return subprocess.CompletedProcess(args, 1)

    monkeypatch.setattr(subprocess, "run", run)
    assert TOOL.main(["ui"]) == 1
    assert calls == [["npx", "--no-install", "vitest", "run", "--project", "ui", *TOOL.UI_TESTS]]
    monkeypatch.setattr(TOOL, "WEB", tmp_path)
    assert TOOL.main(["ui"]) == 2
    monkeypatch.setattr(TOOL, "ui_tests", lambda: [])
    assert TOOL.main(["ui"]) == 0
    assert len(calls) == 1


@pytest.mark.parametrize("code", [0, 1, 4])
def test_the_launcher_mode_runs_the_guard_of_the_build_alone_and_unskipped(
    code: int, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`launcher` runs exactly the guard that reads the launcher's build, in the checkout the script lies in, with
    the configuration of the suite and without the variable by which the step tells its platform tests to skip
    that guard; its exit code is pytest's (4: no such test, a guard that was renamed or removed)."""
    runs: list[tuple[list[str], Path, dict[str, str], bool]] = []

    def run(command: list[str], *, cwd: Path, env: dict[str, str], check: bool) -> subprocess.CompletedProcess[str]:
        runs.append((command, cwd, env, check))
        return subprocess.CompletedProcess(command, code)

    monkeypatch.setattr(TOOL.subprocess, "run", run)
    monkeypatch.setenv("LAUNCHER_CHECK", "skipped")
    monkeypatch.setenv("LAUNCHER_KEPT", "kept")
    assert TOOL.main(["launcher"]) == code
    ((command, cwd, env, check),) = runs
    assert command[:3] == [sys.executable, "-m", "pytest"]
    assert command[command.index("-c") + 1] == "tests/platform/pytest.ini"
    assert command[-1] == TOOL.LAUNCHER_GUARD
    assert not any(part.startswith("tests/") for part in command[:-1] if part != "tests/platform/pytest.ini")
    assert "-n" not in command
    assert cwd == ROOT
    assert not check
    assert "LAUNCHER_CHECK" not in env
    assert env["LAUNCHER_KEPT"] == "kept"
    assert env["PATH"] == os.environ["PATH"]
    assert capsys.readouterr().out == "+ " + " ".join(command) + "\n"


def test_the_guard_of_the_launcher_mode_exists_and_is_the_one_the_step_skips() -> None:
    """The node ID `launcher` runs names a test that exists, and the variable it removes is the one
    `check_skipped` of tests/platform/launcher/source.py reads, with the value the step exports."""
    path, _, name = TOOL.LAUNCHER_GUARD.partition("::")
    assert f"\ndef {name}(" in (ROOT / path).read_text(encoding="utf-8")
    source = (ROOT / "tests/platform/launcher/source.py").read_text(encoding="utf-8")
    assert f'CHECK_SKIPPED = ("{TOOL.LAUNCHER_SKIP}", "skipped")' in source
    for name in TESTS:
        steps = pr_job(name)["steps"]
        assert steps[step_index(steps, name=STEPS[name])]["env"] == {TOOL.LAUNCHER_SKIP: "skipped"}
    # the piece `guards`, whose step sets no such variable, never runs that guard
    path = TOOL.file_of(TOOL.LAUNCHER_GUARD)
    assert path not in {TOOL.file_of(test) for test in TOOL.dealt(TOOL.listed()["platform"], TOOL.GUARDS)}


def _checkout(root: Path, packages: tuple[str, ...] = ("agent_x",), scripts: tuple[str, ...] = ("agent-x",)) -> Path:
    """A checkout for `unfit`: `src/<package>/__init__.py` and the console scripts of its `pyproject.toml`."""
    (root / ".git").mkdir(parents=True)
    for package in packages:
        (root / "src" / package).mkdir(parents=True)
        (root / "src" / package / "__init__.py").write_text("", encoding="utf-8")
    lines = [f'{name} = "{name.replace("-", "_")}:main"' for name in scripts]
    (root / "pyproject.toml").write_text("\n".join(["[project.scripts]", *lines, ""]), encoding="utf-8")
    return root


def _spec_at(origins: dict[str, Path]) -> Any:
    def find_spec(name: str) -> Any:
        if name not in origins:
            return None
        return importlib.util.spec_from_file_location(name, origins[name])

    return find_spec


def _interpreter_scripts(monkeypatch: pytest.MonkeyPatch, scripts: Path, names: tuple[str, ...]) -> None:
    """The scripts directory of this interpreter at `scripts`, holding executable `names`."""
    scripts.mkdir(parents=True, exist_ok=True)
    for name in names:
        (scripts / name).write_text("#!/bin/sh\n", encoding="utf-8")
        (scripts / name).chmod(0o755)
    monkeypatch.setattr(TOOL, "scripts_dir", lambda: scripts)


def test_the_scripts_directory_is_the_one_pip_installs_this_interpreters_scripts_into() -> None:
    assert TOOL.scripts_dir() == Path(sysconfig.get_path("scripts"))
    assert TOOL.scripts_dir().is_absolute()


def test_an_environment_like_the_job_is_fit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _checkout(tmp_path / "repo")
    monkeypatch.setattr(TOOL, "find_spec", _spec_at({"agent_x": root / "src/agent_x/__init__.py"}))
    _interpreter_scripts(monkeypatch, tmp_path / "venv/bin", ("agent-x",))
    monkeypatch.setenv("PATH", f"{tmp_path / 'venv/bin'}:/usr/bin:/bin")
    assert TOOL.unfit(root) == []
    # a package that is not importable at all is the tests' ImportError, a script the interpreter lacks theirs too
    monkeypatch.setattr(TOOL, "find_spec", _spec_at({}))
    (tmp_path / "venv/bin/agent-x").unlink()
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    assert TOOL.unfit(root) == []


def test_a_checkout_without_git_is_unfit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The workspace's checkout of an agent session holds no `.git`: `git ls-files` of the tests fails there."""
    root = _checkout(tmp_path / "repo")
    (root / ".git").rmdir()
    monkeypatch.setattr(TOOL, "find_spec", _spec_at({}))
    _interpreter_scripts(monkeypatch, tmp_path / "venv/bin", ())
    assert TOOL.unfit(root) == [
        f"{root} is no git checkout (the tests read `git ls-files`): run in a git clone of the head;"
        " in a test VM of `test.run` a `git clone` of the `github.bundle`, not the workspace's checkout without `.git`"
    ]


def test_a_package_of_another_checkout_is_unfit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An editable install of another checkout (release/test_components resolves the modules inside this `src`)."""
    root = _checkout(tmp_path / "repo", packages=("agent_x", "agent_y"))
    other = _checkout(tmp_path / "other", packages=("agent_x",))
    monkeypatch.setattr(
        TOOL,
        "find_spec",
        _spec_at({"agent_x": other / "src/agent_x/__init__.py", "agent_y": root / "src/agent_y/__init__.py"}),
    )
    _interpreter_scripts(monkeypatch, tmp_path / "venv/bin", ())
    assert TOOL.unfit(root) == [
        f"agent_x imports from {(other / 'src/agent_x/__init__.py').resolve()}, not from {(root / 'src').resolve()}:"
        f" {TOOL.INSTALL} in this checkout"
    ]


def test_a_console_script_path_does_not_find_first_is_unfit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The interpreter of a virtual environment called without its `bin` in `PATH` (test_skeleton runs the console
    scripts through `PATH`), or another environment's script first in `PATH`."""
    root = _checkout(tmp_path / "repo", scripts=("agent-x", "agent-y"))
    monkeypatch.setattr(TOOL, "find_spec", _spec_at({}))
    scripts = tmp_path / "venv/bin"
    _interpreter_scripts(monkeypatch, scripts, ("agent-x", "agent-y"))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    remedy = f"put {scripts} first in PATH (activate its virtual environment)"
    assert TOOL.unfit(root) == [
        f"PATH finds no agent-x, not {scripts / 'agent-x'} of this interpreter: {remedy}",
        f"PATH finds no agent-y, not {scripts / 'agent-y'} of this interpreter: {remedy}",
    ]
    elsewhere = tmp_path / "other/bin"
    elsewhere.mkdir(parents=True)
    (elsewhere / "agent-y").write_text("#!/bin/sh\n", encoding="utf-8")
    (elsewhere / "agent-y").chmod(0o755)
    monkeypatch.setenv("PATH", f"{elsewhere}:{scripts}")
    assert TOOL.unfit(root) == [
        f"PATH finds {elsewhere / 'agent-y'} agent-y, not {scripts / 'agent-y'} of this interpreter: {remedy}"
    ]


def test_an_unfit_environment_runs_no_test(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """`platform` ends with 2 before any test runs and names every difference; `web` does not check it."""
    runs: list[list[str]] = []

    def run(command: list[str], *, cwd: Path, check: bool) -> subprocess.CompletedProcess[str]:
        runs.append(command)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(TOOL.subprocess, "run", run)
    monkeypatch.setattr(TOOL, "unfit", lambda root: ["one", "two"])
    assert TOOL.main(["platform"]) == 2
    assert runs == []
    assert capsys.readouterr().err == (
        "the environment differs from the job `check` of platform-pr-check.yml:\n- one\n- two\n"
    )
    assert TOOL.main(["web"]) == 0
    assert len(runs) == 1


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda data: data.update({"schema": "other/v1"}), "schema"),
        (lambda data: data.update({"web": []}), "web is no non-empty list"),
        (lambda data: data.pop("platform"), "platform is no non-empty list"),
        (lambda data: data.update({"platform": [""]}), "platform is no non-empty list"),
    ],
)
def test_a_malformed_list_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: Any, message: str
) -> None:
    data = json.loads(TOOL.LIST.read_text("utf-8"))
    change(data)
    changed = tmp_path / "light-consistency.json"
    changed.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(TOOL, "LIST", changed)
    monkeypatch.setattr(TOOL, "ROOT", tmp_path)
    with pytest.raises(ValueError, match=message):
        TOOL.listed()


def test_worker_order_keeps_node_ids_and_ties(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(TOOL, "LIST", tmp_path / "light-consistency.json")
    seconds = {"a.py": 0, "b.py": 50, "c.py": 50, "d.py": 60}
    (tmp_path / "shard_seconds").mkdir()
    for name, value in seconds.items():  # one file per test file (`scripts/pytest_shard.py`)
        (tmp_path / "shard_seconds" / name.replace(".py", ".json")).write_text(f"{value}\n", encoding="utf-8")
    paths = ["tests/platform/" + path for path in ("a.py", "b.py::test_a", "b.py::test_b", "c.py", "d.py")]
    original = paths.copy()
    args = TOOL.command("platform", paths)
    assert args[-5:] == [original[4], *original[1:4], original[0]]
    assert paths == original
