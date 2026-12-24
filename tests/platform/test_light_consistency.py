"""The fast consistency tests run in the light check `platform-pr-check` (CONTRIBUTING.md "Heavy test suites").

A test file that checks repository files - alone, together with the code they describe or through a double on the
loopback interface - needs no PostgreSQL, browser, Docker or internet and passes in at most 20 s in one process runs in
the light checks of every pull request: every test of
`tests/platform/light-consistency.json` through `scripts/light_consistency.py`. These tests keep the list, the script
and the job in step: the list is exactly `LISTED` (a test leaves the light job only together with a change of this
file), every listed test exists, the job runs both suites after its fail-closed first step, and the script runs exactly
the listed tests. The job runs the platform tests, the launcher check, the web checks and the release build checks
side by side in one step: `run_parts` runs that step with stand-ins, so a part whose exit code the step lost, or
whose output had no group of its own, fails here.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import re
import runpy
import signal
import subprocess
import sys
import sysconfig
import time
from collections.abc import Iterator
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
        "tests/platform/contracts/test_session_transitions.py",
        "tests/platform/contracts/test_ticket_sizes.py",
        "tests/platform/contracts/test_vm_packages.py",
        "tests/platform/doubles/github/test_packaged.py",
        "tests/platform/doubles/login_cli/test_packaged.py",
        "tests/platform/doubles/mail/test_packaged.py",
        "tests/platform/doubles/model/test_packaged.py",
        "tests/platform/guest/mcp_tools/test_vmsize.py",
        "tests/platform/guest/test_schema.py",
        "tests/platform/hub/automerge/rules/test_review2_gates_central.py",
        "tests/platform/hub/automerge/test_record_class.py",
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
        "tests/platform/hub/telemetry/test_views.py",
        "tests/platform/images/test_files.py",
        "tests/platform/images/test_harness_rules.py",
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
        "tests/platform/test_ci_budget.py",
        "tests/platform/test_ci_plan.py::test_the_committed_tables_name_every_test_file_of_the_plan",
        "tests/platform/test_ci_plan.py::test_the_timing_table_names_only_files_with_a_test_marked_timing",
        "tests/platform/test_ci_workflows.py",
        "tests/platform/test_contracts_version.py",
        "tests/platform/test_coverage_config.py",
        "tests/platform/test_derived_files.py",
        "tests/platform/test_develop_merge_gate.py",
        "tests/platform/test_dispatch_status.py",
        "tests/platform/test_docs.py",
        "tests/platform/test_due_tests.py",
        "tests/platform/test_environment_twin.py",
        "tests/platform/test_event_bounds.py",
        "tests/platform/test_fixed_limits.py",
        "tests/platform/test_guide_source.py",
        "tests/platform/test_heavy_results_check.py",
        "tests/platform/test_hub_call_inventory.py",
        "tests/platform/test_hygiene.py",
        "tests/platform/test_import_boundaries.py",
        "tests/platform/test_key_model.py",
        "tests/platform/test_konzept.py",
        "tests/platform/test_konzept_part_d.py",
        "tests/platform/test_light_consistency.py",
        "tests/platform/test_migration_files.py",
        "tests/platform/test_modes_no_default.py",
        "tests/platform/test_moved_target_rule.py",
        "tests/platform/test_no_code_copies.py",
        "tests/platform/test_passkey_free_accounts.py",
        "tests/platform/test_prerequisites.py",
        "tests/platform/test_pytest_shard.py::test_the_committed_table",
        "tests/platform/test_release_ancestry.py",
        "tests/platform/test_response_times.py",
        "tests/platform/test_response_times_check.py",
        "tests/platform/test_response_times_touched.py",
        "tests/platform/test_results_workflow.py",
        "tests/platform/test_review_hold.py",
        "tests/platform/test_runner_coordination.py",
        "tests/platform/test_runner_decides_nothing.py",
        "tests/platform/test_runner_only_hosts_vms.py",
        "tests/platform/test_runner_raises.py",
        "tests/platform/test_runner_raises_guard.py",
        "tests/platform/test_skeleton.py",
        "tests/platform/test_staging_ci_parity.py",
        "tests/platform/test_text_only.py",
        "tests/platform/test_volume_known_over.py",
        "tests/platform/test_without_person.py",
        "tests/platform/tool/test_modes.py",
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
        "tests/platform/test_agent_parity.py",
        "tests/platform/test_key_model.py",
        "tests/platform/test_skeleton.py",
    ),
    "web": (
        "tests/scripts/list-markup.test.ts",
        "tests/core/monitoring/audit.test.ts",
        "tests/core/work/kinds.test.ts",
        "tests/core/config.test.ts",
    ),
}
"""The consistency tests that stay listed in any case, also in a shorter list."""

RUN = {suite: f"python3 -I scripts/light_consistency.py {suite}" for suite in TOOL.SUITES}
"""The step of the job `check` that runs the consistency tests of each suite."""
PARTS = "The consistency tests, the web checks and the release build checks, at the same time"
"""The step of the job `check` that runs the platform tests and, beside them in a copy of the checkout, the web
checks, then the launcher check (`make launcher-check` and the guard of its build) and then the checks of a release
build (`make platform-web-check`, web/scripts/build-check.mjs); a push runs the platform tests alone.
tests/platform/test_ci_start_rule.py pins the scripts of its parts."""
LANE = '  ( cd "$tree" && { base=$(merge_base) || base=""; part web_static; part launcher; part web_build; } ) &\n'
"""The line of the step that starts the lane beside the platform tests: the merge base its parts compare with
(ADR-2546), then the three parts one after the other, the launcher check after the web part.
Beside the web part, in a lane of its own, the launcher check took the processor
from the web and UI tests, and a hook of theirs ran into its limit of 10 s (run 51547383463)."""
WEB_LANE = '  ( cd "$tree" && { part web_static; part web_build; } ) &\n'
"""That line without the launcher check and the merge base, for the mutations of the tests below."""
TITLES = {
    "platform": "The fast consistency tests of the platform",
    "launcher": "The check of the launcher (ADR-2020)",
    "web": "The static checks of the web client and the E2E harness",
    "build": "The release build checks of the web client",
}
"""The group of the step's output that holds the output of each part."""
STAND_IN = """#!/bin/sh
echo "{name} $*"
if [ -n "$FAIL" ]; then case "{name} $*" in *"$FAIL"*) exit 7 ;; esac; fi
if [ -n "$BLOCK" ]; then case "{name} $*" in *"$BLOCK"*) : > "$BLOCKED"; exec sleep 600 ;; esac; fi
"""
"""A command of the parts as `start_parts` replaces it: it prints its call, and ends with 7 when that holds `FAIL`.
When the call holds `BLOCK` it writes the file `BLOCKED` and then blocks, as one process, until it is ended."""
NICE = """#!/bin/sh
echo "nice $1 $2"
shift 2
exec "$@"
"""
"""`nice -n <level>` as `start_parts` replaces it: it prints the level and runs the command it is given, a stand-in
too, so the output of a part shows which of its commands step back and how far."""
WAIT = 120
"""The seconds a test waits for the step, or for a part of it, before it gives up; far more than a slow machine with
one core needs for a step whose commands are stand-ins."""
NODE_PROJECT = re.compile(r"tests/(?:core|build|scripts)/[\w./-]+\.test\.ts")
"""The files of the Vitest project `node` (web/vitest.config.ts: `tests/{core,build,scripts}/**/*.test.ts`)."""
INVENTORY = ROOT / "tests" / "platform" / "light-consistency-inventory.md"
"""The heavy tests that check repository files as well, each with the point of the rule it misses."""
INVENTORY_ENTRY = re.compile(r"^- `([^`]+)` - ", re.M)


def check_job() -> dict[str, Any]:
    job: dict[str, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["check"]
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


def test_the_light_job_runs_every_listed_test() -> None:
    """Every feature gets the platform suite in check, and the web suite when it changes what the web checks read
    (ADR-2546). A push runs no web or UI command (ADR-1998): the job `vitest` of platform-web.yml runs them, and the
    release into main needs its fresh result (ADR-2559)."""
    steps = check_job()["steps"]
    python = step_index(steps, uses="actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0")
    install = step_index(steps, run=TOOL.INSTALL.replace(" install ", " install -q ", 1))
    node = step_index(steps, uses="actions/setup-node@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce")
    parts = step_index(steps, name=PARTS)
    # one step runs the platform tests, the web checks and the release build checks side by side, after both setups
    assert 0 < python < install < node < parts
    for index in (python, install):
        assert set(steps[index]) <= {"name", "run", "uses", "with"}, steps[index]
    # a push runs neither web part, so it sets up no Node (ADR-1998)
    assert set(steps[node]) == {"uses", "if", "with"}
    assert steps[node]["if"] == "github.event_name != 'push'"
    assert steps[node]["with"]["node-version-file"] == "web/.nvmrc"
    step = steps[parts]
    assert set(step) == {"name", "env", "run"}
    lines = [line.strip() for line in step["run"].splitlines()]
    assert lines[lines.index("platform_tests() {") + 1] == f'"${{platform_nice[@]}}" {RUN["platform"]}'
    # the launcher check and then the guard that reads its build, as the last command of the part
    guard = lines.index("make launcher-check && python3 -I scripts/light_consistency.py launcher")
    assert lines[guard + 1] == "}"
    assert lines.index("launcher() {") < guard
    assert "}" not in lines[lines.index("launcher() {") : guard]
    start = lines.index("npm ci --prefix web \\")
    ui = "python3 -I scripts/light_consistency.py ui"
    assert lines[start + 1 : start + 3] == [f"&& {RUN['web']} \\", f"&& {ui} \\"]
    assert "nice -n 19 make platform-web-check" in lines
    # the platform tests start in every run, the web parts and the launcher check in every run that does not take
    # the platform tests alone (a push, and a dispatch on staging)
    assert "part platform_tests &" in lines
    # one lane beside the platform tests: the launcher check after the web part, never beside the web and UI tests
    web = lines.index(LANE.strip())
    assert lines[web - 1] == 'if [ "$alone" = no ]; then'
    assert lines[web + 1] == "fi"
    # no step runs the launcher check before the parts any more (a push would run it): the part is the one place
    assert [index for index, other in enumerate(steps) if "launcher-check" in str(other.get("run"))] == [parts]
    assert not any("launcher" in str(other.get("name", "")).lower() for other in steps)
    static = yaml.safe_load(WORKFLOW.with_name("platform-static.yml").read_text("utf-8"))["jobs"]["static"]["steps"]
    assert "light_consistency" not in yaml.safe_dump(static)
    vitest = yaml.safe_load(WORKFLOW.with_name("platform-web.yml").read_text("utf-8"))["jobs"]["vitest"]["steps"]
    assert {"run": "npm run test:coverage"} in vitest


def parts_run() -> str:
    """The script of the parts step of the job `check`."""
    steps = check_job()["steps"]
    run: str = steps[step_index(steps, name=PARTS)]["run"]
    return run


@contextlib.contextmanager
def default_signals() -> Iterator[None]:
    """INT and TERM at their default while a process is started. A signal that is ignored when bash starts cannot be
    trapped by the step, and a test run started in the background of a shell ignores INT."""
    previous = {number: signal.signal(number, signal.SIG_DFL) for number in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for number, handler in previous.items():
            if handler is not None:
                signal.signal(number, handler)


def start_parts(
    tmp_path: Path,
    *,
    event: str,
    ref: str = "refs/heads/feature",
    run: str | None = None,
    env: dict[str, str] | None = None,
    stand_ins: dict[str, str] | None = None,
) -> tuple[subprocess.Popen[bytes], Path]:
    """Starts the parts step as GitHub runs a step without `shell:` (`bash -e` and the script's file) for `event`
    on `ref`, with stand-ins for `python3`, `npm` and `make` first in `PATH` (`STAND_IN`) and a `git` that fails,
    so a dispatch takes the release build checks. `run` is the script to run instead of the committed one, `env`
    sets `FAIL`, `BLOCK` and `BLOCKED`, `stand_ins` adds commands. Returns the process, the leader of a process
    group of its own (`end_parts` ends the group), and the file that takes its output and that of its parts' last
    lines."""
    work = tmp_path / "work"
    (work / "web").mkdir(parents=True)
    (tmp_path / "temp").mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    commands = {name: STAND_IN.format(name=name) for name in ("python3", "npm", "make")}
    commands["git"] = "#!/bin/sh\nexit 1\n"
    commands["nice"] = NICE
    for name, text in {**commands, **(stand_ins or {})}.items():
        (bin_dir / name).write_text(text, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    script = tmp_path / "step.sh"
    script.write_text(parts_run() if run is None else run, encoding="utf-8")
    output = tmp_path / "output"
    full = {
        **os.environ,
        "EVENT": event,
        "REF": ref,
        "GITHUB_EVENT_NAME": event,
        "GITHUB_REF": ref,
        "GITHUB_WORKSPACE": str(work),
        "RUNNER_TEMP": str(tmp_path / "temp"),
        "FAIL": "",
        "BLOCK": "",
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        **(env or {}),
    }
    # what the step of the job that runs this test told the platform tests about its launcher check is not the
    # tested step's to inherit
    for name in ("LAUNCHER_CHECK", "LAUNCHER_CHECK_RESULT", "LAUNCHER_BINARY"):
        full.pop(name, None)
    with output.open("wb") as out, default_signals():
        proc = subprocess.Popen(
            ["bash", "-e", str(script)],
            cwd=work,
            env=full,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    return proc, output


def end_parts(proc: subprocess.Popen[bytes], output: Path) -> subprocess.CompletedProcess[str]:
    """Waits for the step, then ends whatever is left of its process group (a part a cancelled step left running), so
    no test leaves a process behind; the result holds the step's exit code and, as `stdout`, all its output."""
    try:
        code = proc.wait(timeout=WAIT)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
    return subprocess.CompletedProcess(proc.args, code, output.read_text(encoding="utf-8"), "")


def run_parts(
    tmp_path: Path, *, event: str, ref: str = "refs/heads/feature", fail: str = "", run: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Runs the parts step to its end (`start_parts`, `end_parts`); a command whose call holds `fail` ends with 7."""
    proc, output = start_parts(tmp_path, event=event, ref=ref, run=run, env={"FAIL": fail})
    return end_parts(proc, output)


def cancel_parts(
    tmp_path: Path,
    number: signal.Signals,
    *,
    ended: tuple[str, ...],
    block: str = "",
    run: str | None = None,
    stand_ins: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Runs the parts step of a dispatch with a command that blocks (the one whose call holds `block`, or one of
    `stand_ins` that writes the file `BLOCKED` itself) and sends the step's bash the signal `number`, as a cancelled
    run does. It signals once that command blocks and the step's output holds the whole line `<title>: ended with
    exit code ...` of every part of `ended` (keys of `TITLES`), the last thing each of the other lanes does: nothing
    is written after them that could land inside a group, and the step waits for its parts by then. A step that does
    not get there in time is killed instead."""
    blocked = tmp_path / "blocked"
    proc, output = start_parts(
        tmp_path,
        event="workflow_dispatch",
        run=run,
        env={"BLOCK": block, "BLOCKED": str(blocked)},
        stand_ins=stand_ins,
    )
    end = r": ended with exit code \d+ after \d+ s\n"
    last = [re.compile("^" + re.escape(TITLES[part]) + end, re.M) for part in ended]
    deadline = time.monotonic() + WAIT
    ready = False
    while not ready and proc.poll() is None and time.monotonic() < deadline:
        written = output.read_text(encoding="utf-8")
        ready = blocked.exists() and all(line.search(written) is not None for line in last)
        if not ready:
            time.sleep(0.05)
    proc.send_signal(number if ready else signal.SIGKILL)
    return end_parts(proc, output)


def groups_of(out: str) -> dict[str, tuple[str, str]]:
    """The groups of the step's output: the title of each with the exit code it names and the text it holds."""
    found: dict[str, tuple[str, str]] = {}
    for chunk in out.split("::group::")[1:]:
        head, _, body = chunk.partition("\n")
        title, _, rest = head.partition(" (exit code ")
        found[title] = (rest.partition(",")[0], body.partition("::endgroup::")[0])
    return found


WEB_OUTPUT = (
    "npm ci --prefix web\n"
    f"{RUN['web']}\n"
    "python3 -I scripts/light_consistency.py ui\n"
    "nice -n 19\n"
    "make -j4 --output-sync=target PYTHON=python3 platform-static-web\n"
)
"""What the stand-ins print for the web part when every command passes: `npm ci` and both test runs at the normal
priority, lint, format and types behind everything else."""
PLATFORM_OUTPUT = f"nice -n 10\n{RUN['platform']}\n"
"""What the stand-ins print for the platform part of a dispatch: the tests step back behind the web tests and the
launcher check. A push runs them alone and without `nice`."""
LAUNCHER_MAKE = "make launcher-check\n"
"""What the stand-in prints for the launcher check itself: the command of the step it replaces, at the normal
priority."""
LAUNCHER_OUTPUT = LAUNCHER_MAKE + "python3 -I scripts/light_consistency.py launcher\n"
"""What the stand-ins print for the launcher part of a dispatch: the check, then the guard that reads its build.
`git` fails, so the comparison with develop skips nothing. A push does not run the part (ADR-1998)."""
LAUNCHER_EQUAL = "the branch changes nothing the launcher check reads: no launcher check needed\n"
"""What the launcher part of a feature dispatch prints when the branch changes nothing its check reads."""
WEB_EQUAL = (
    "the branch changes nothing the web checks read: only the Python checks of the E2E harness run\n"
    "nice -n 19\n"
    "make --output-sync=target PYTHON=python3 platform-static-e2e-py\n"
)
"""What the web part of a feature dispatch prints when the branch changes nothing its checks read (ADR-2546)."""
BUILD_EQUAL = "the branch changes nothing the release build reads: no release build check needed\n"
"""What the release build part of a feature dispatch prints in the same case."""
GIT_EQUAL = '#!/bin/sh\nif [ "$1" = merge-base ]; then echo a1b2c3d; fi\nexit 0\n'
"""A `git` whose fetch succeeds, that names a merge base and whose `diff --quiet` finds no difference."""
BUILD_OUTPUT = "nice -n 19\nmake platform-web-check\n"
"""What the stand-in prints for the release build part: `git` fails, so the comparison with develop skips nothing."""


def test_the_parts_run_side_by_side_and_each_output_has_a_group_of_its_own(tmp_path: Path) -> None:
    """A dispatch runs all four parts; the web parts and the launcher check run in the copy of the checkout, and no
    output is interleaved."""
    done = run_parts(tmp_path, event="workflow_dispatch")
    assert done.returncode == 0, done.stdout + done.stderr
    assert groups_of(done.stdout) == {
        TITLES["platform"]: ("0", PLATFORM_OUTPUT),
        TITLES["web"]: ("0", WEB_OUTPUT),
        TITLES["build"]: ("0", BUILD_OUTPUT),
        TITLES["launcher"]: ("0", LAUNCHER_OUTPUT),
    }
    assert "::error" not in done.stdout
    assert (tmp_path / "temp" / "check-web" / "web").is_dir()


WHERE = """#!/bin/sh
echo "make $* in $PWD"
"""
"""A `make` that prints its call and the directory it runs in."""


@pytest.mark.parametrize("event", ["workflow_dispatch", "merge_group"])
def test_a_feature_run_and_the_merge_queue_run_the_launcher_check_in_the_copy(tmp_path: Path, event: str) -> None:
    """The launcher check writes its build below the directory it runs in. That is the copy of the checkout, so
    nothing appears in the checkout while the platform tests run there."""
    proc, output = start_parts(tmp_path, event=event, stand_ins={"make": WHERE})
    done = end_parts(proc, output)
    assert done.returncode == 0, done.stdout
    copy = tmp_path / "temp" / "check-web"
    assert groups_of(done.stdout)[TITLES["launcher"]] == (
        "0",
        f"make launcher-check in {copy}\npython3 -I scripts/light_consistency.py launcher\n",
    )


MAKE_AFTER_WEB = """#!/bin/sh
echo "make $*"
if [ "$*" = launcher-check ] && [ ! -f "$RUNNER_TEMP/check-parts/web_static.result" ]; then
  echo "the web part has not ended"
  exit 9
fi
"""
"""A `make` that prints its call and, called for the launcher check, fails unless the web part left its result
already."""
NPM_WAITS = """#!/bin/sh
echo "npm $*"
while [ ! -f "$RUNNER_TEMP/check-parts/launcher.result" ]; do sleep 0.05; done
"""
"""An `npm` that prints its call and ends only once the launcher part left its result."""


@pytest.mark.parametrize("event", ["workflow_dispatch", "merge_group"])
def test_the_launcher_check_starts_after_the_web_part_ended(tmp_path: Path, event: str) -> None:
    """The launcher check never runs beside the web and UI tests, whose hooks have limits of seconds (run
    51547383463): it starts only after the web part left its result."""
    proc, output = start_parts(tmp_path, event=event, stand_ins={"make": MAKE_AFTER_WEB})
    done = end_parts(proc, output)
    assert done.returncode == 0, done.stdout
    groups = groups_of(done.stdout)
    assert groups[TITLES["launcher"]] == ("0", LAUNCHER_OUTPUT)
    assert groups[TITLES["web"]] == ("0", WEB_OUTPUT)
    assert groups[TITLES["build"]] == ("0", BUILD_OUTPUT)


@pytest.mark.parametrize(
    "early",
    [
        # the launcher check first in the lane
        '  ( cd "$tree" && { part launcher; part web_static; part web_build; } ) &\n',
        # the launcher check in a lane of its own beside the web part (the design of run 51547383463)
        WEB_LANE + '  ( cd "$tree" && part launcher ) &\n',
    ],
)
def test_the_order_test_sees_a_launcher_check_beside_the_web_part(tmp_path: Path, early: str) -> None:
    """Mutation: a step that starts the launcher check before the web part ended is refused by the test above. The
    web part of the stand-ins takes long enough for that: its `npm ci` waits until the launcher check ran."""
    run = parts_run()
    assert run.count(LANE) == 1
    mutated = run.replace(LANE, early)
    stand_ins = {"make": MAKE_AFTER_WEB, "npm": NPM_WAITS}
    proc, output = start_parts(tmp_path, event="workflow_dispatch", run=mutated, stand_ins=stand_ins)
    done = end_parts(proc, output)
    assert done.returncode == 1, done.stdout
    assert groups_of(done.stdout)[TITLES["launcher"]] == ("9", LAUNCHER_MAKE + "the web part has not ended\n")


@pytest.mark.parametrize(
    ("event", "ref", "skipped"),
    [
        ("workflow_dispatch", "refs/heads/feature", True),
        # bash compares the ref with case, as the first step does: `Develop` is compared like any feature branch
        ("workflow_dispatch", "refs/heads/Develop", True),
        # on develop the comparison would compare the tip with itself, and no gate requires the suites on main
        ("workflow_dispatch", "refs/heads/develop", False),
        ("workflow_dispatch", "refs/heads/main", False),
        # the merge queue checks the merge result, always
        ("merge_group", "refs/heads/gh-readonly-queue/develop/pr-7-abc", False),
    ],
)
def test_only_a_feature_dispatch_that_changes_nothing_it_reads_skips_the_launcher_check(
    tmp_path: Path, event: str, ref: str, skipped: bool
) -> None:
    """The launcher part decides as the release build part does: with a `git` that finds no change of the
    branch, only a dispatch on a feature branch skips the launcher check, says so in one line and passes - also
    with a launcher check that would fail. The merge queue and a dispatch on develop or main never compare and run
    it. The web part of such a dispatch runs only the Python checks of the E2E harness. (The stand-in `git` of the
    other tests fails: a comparison that is impossible runs the check.)"""
    proc, output = start_parts(tmp_path, event=event, ref=ref, stand_ins={"git": GIT_EQUAL})
    done = end_parts(proc, output)
    assert done.returncode == 0, done.stdout
    groups = groups_of(done.stdout)
    assert groups[TITLES["launcher"]] == ("0", LAUNCHER_EQUAL if skipped else LAUNCHER_OUTPUT)
    assert groups[TITLES["build"]] == ("0", BUILD_EQUAL if skipped else BUILD_OUTPUT)
    assert groups[TITLES["web"]] == ("0", WEB_EQUAL if skipped else WEB_OUTPUT)
    proc, output = start_parts(
        tmp_path / "red", event=event, ref=ref, env={"FAIL": "launcher-check"}, stand_ins={"git": GIT_EQUAL}
    )
    red = end_parts(proc, output)
    assert red.returncode == (0 if skipped else 1), red.stdout


@pytest.mark.parametrize(
    ("fail", "part"),
    [
        ("light_consistency.py platform", "platform"),
        ("npm ci", "web"),
        ("light_consistency.py web", "web"),
        ("light_consistency.py ui", "web"),
        ("platform-static-web", "web"),
        ("platform-web-check", "build"),
        ("launcher-check", "launcher"),
        # the guard of the launcher's build, which the launcher part runs after the check
        ("light_consistency.py launcher", "launcher"),
    ],
)
def test_a_failing_part_fails_the_step_and_the_other_parts_still_end(tmp_path: Path, fail: str, part: str) -> None:
    """No exit code of a part running in the background is lost: the step fails, names the part and shows all four."""
    done = run_parts(tmp_path, event="workflow_dispatch", fail=fail)
    assert done.returncode == 1, done.stdout + done.stderr
    codes = {name: groups_of(done.stdout)[title][0] for name, title in TITLES.items()}
    assert codes == {name: "7" if name == part else "0" for name in TITLES}
    errors = [line for line in done.stdout.splitlines() if line.startswith("::error")]
    assert errors == [f"::error title={TITLES[part]}::exit code 7; see the group of this name"]


def errors_of(out: str) -> list[str]:
    """The error annotations of the step's output."""
    return [line for line in out.splitlines() if line.startswith("::error")]


def no_result(part: str) -> str:
    """The error annotation of a part that had to run and left no result."""
    return f"::error title={TITLES[part]}::exit code none; see the group of this name"


def test_a_push_runs_the_platform_tests_alone_and_copies_nothing(tmp_path: Path) -> None:
    """A push runs no web part and no launcher check (ADR-1998): the one group is the platform tests', without
    `nice`, no copy of the checkout is made and no `make` is called at all."""
    done = run_parts(tmp_path, event="push")
    assert done.returncode == 0, done.stdout + done.stderr
    assert groups_of(done.stdout) == {TITLES["platform"]: ("0", f"{RUN['platform']}\n")}
    assert "make" not in done.stdout
    assert sorted(path.name for path in (tmp_path / "temp" / "check-parts").iterdir()) == [
        "platform_tests.log",
        "platform_tests.result",
    ]
    assert not (tmp_path / "temp" / "check-web").exists()
    failed = run_parts(tmp_path / "failed", event="push", fail="light_consistency.py platform")
    assert failed.returncode == 1, failed.stdout + failed.stderr
    # a launcher check that would fail is not run by a push, so it cannot fail one
    passed = run_parts(tmp_path / "passed", event="push", fail="launcher-check")
    assert passed.returncode == 0, passed.stdout + passed.stderr
    assert "::error" not in passed.stdout


def test_the_push_test_sees_a_push_that_runs_the_launcher_check(tmp_path: Path) -> None:
    """Mutation: a step that starts the launcher check on every event runs it on a push, which the test above
    refuses."""
    old = LANE + "fi\n"
    run = parts_run()
    assert run.count(old) == 1
    mutated = run.replace(old, WEB_LANE + "fi\npart launcher &\n")
    done = run_parts(tmp_path, event="push", fail="launcher-check", run=mutated)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (tmp_path / "temp" / "check-parts" / "launcher.log").read_text(encoding="utf-8") == LAUNCHER_MAKE
    assert (tmp_path / "temp" / "check-parts" / "launcher.result").read_text(encoding="utf-8").split()[0] == "7"


ALONE = {TITLES["platform"]: ("0", f"{RUN['platform']}\n")}
"""The groups of a run that takes the platform tests alone: their one group, without `nice`."""
STAGING = "refs/heads/staging"
"""The release head: the release gate requires the jobs of platform-web.yml at exactly its commit before main."""


def test_a_dispatch_on_staging_runs_what_the_push_run_of_staging_runs(tmp_path: Path) -> None:
    """ADR-1998, amendment of 2026-12-24: a person's dispatch on staging stands in for the push run of that head.
    The release gate requires the jobs of platform-web.yml at the same head, and they run the commands of the web
    part, the release build part and the launcher check. So the dispatch runs the platform tests alone, as the
    push run does: one group, no `nice`, no copy of the checkout, no `make`, and no part it does not run can
    fail it."""
    done = run_parts(tmp_path, event="workflow_dispatch", ref=STAGING)
    assert done.returncode == 0, done.stdout + done.stderr
    assert groups_of(done.stdout) == ALONE
    assert "make" not in done.stdout
    assert sorted(path.name for path in (tmp_path / "temp" / "check-parts").iterdir()) == [
        "platform_tests.log",
        "platform_tests.result",
    ]
    assert not (tmp_path / "temp" / "check-web").exists()
    pushed = run_parts(tmp_path / "push", event="push", ref=STAGING)
    assert groups_of(pushed.stdout) == ALONE
    red = "light_consistency.py platform"
    failed = run_parts(tmp_path / "failed", event="workflow_dispatch", ref=STAGING, fail=red)
    assert failed.returncode == 1, failed.stdout + failed.stderr
    for number, fail in enumerate(("launcher-check", "npm ci", "platform-static-web", "platform-web-check")):
        passed = run_parts(tmp_path / f"passed-{number}", event="workflow_dispatch", ref=STAGING, fail=fail)
        assert passed.returncode == 0, passed.stdout + passed.stderr
        assert "::error" not in passed.stdout
    # the guard of the launcher's build is told that this run has no launcher check, as on a push
    proc, output = start_parts(
        tmp_path / "names", event="workflow_dispatch", ref=STAGING, stand_ins={"python3": LAUNCHER_NAMES}
    )
    told = end_parts(proc, output)
    assert told.returncode == 0, told.stdout
    assert groups_of(told.stdout) == {TITLES["platform"]: ("0", "result unset binary unset check skipped\n")}


@pytest.mark.parametrize(
    ("event", "ref"),
    [
        # a dispatch on develop or main keeps every part
        ("workflow_dispatch", "refs/heads/develop"),
        ("workflow_dispatch", "refs/heads/main"),
        ("workflow_dispatch", "refs/heads/feature"),
        # bash compares the ref with case, as the job's first step does: `Staging` is no release head
        ("workflow_dispatch", "refs/heads/Staging"),
        ("workflow_dispatch", "refs/heads/staging-fix"),
        ("merge_group", "refs/heads/gh-readonly-queue/develop/pr-7-abc"),
        # the event decides, not the ref alone (the job's first step refuses a queue of any branch but develop)
        ("merge_group", STAGING),
    ],
)
def test_any_other_dispatch_and_the_merge_queue_run_every_part(tmp_path: Path, event: str, ref: str) -> None:
    """Only a dispatch on exactly `refs/heads/staging` takes the platform tests alone: a dispatch on develop, on
    main or on a feature branch and the merge queue run all four parts, and the launcher check still fails the
    step."""
    done = run_parts(tmp_path, event=event, ref=ref)
    assert done.returncode == 0, done.stdout + done.stderr
    assert groups_of(done.stdout) == {
        TITLES["platform"]: ("0", PLATFORM_OUTPUT),
        TITLES["web"]: ("0", WEB_OUTPUT),
        TITLES["build"]: ("0", BUILD_OUTPUT),
        TITLES["launcher"]: ("0", LAUNCHER_OUTPUT),
    }
    failed = run_parts(tmp_path / "failed", event=event, ref=ref, fail="launcher-check")
    assert failed.returncode == 1, failed.stdout + failed.stderr
    error = f"::error title={TITLES['launcher']}::exit code 7; see the group of this name"
    assert errors_of(failed.stdout) == [error]


@pytest.mark.parametrize(
    ("old", "new", "on", "alone"),
    [
        # the staging rule gone: a dispatch on staging runs every part again
        ('[ "$GITHUB_REF" = refs/heads/staging ]', "false", ("workflow_dispatch", STAGING), False),
        # the rule for every ref: the dispatch of a feature pull request loses every part but the tests
        ('[ "$GITHUB_REF" = refs/heads/staging ]', "true", ("workflow_dispatch", "refs/heads/feature"), True),
        # the rule for every event: a run of the merge queue on a ref named so loses them as well
        ('[ "$GITHUB_EVENT_NAME" = workflow_dispatch ] && ', "", ("merge_group", STAGING), True),
    ],
)
def test_the_staging_tests_see_a_rule_that_is_gone_or_wider(
    tmp_path: Path, old: str, new: str, on: tuple[str, str], alone: bool
) -> None:
    """Mutation: each change of the one line that names the dispatch on staging makes a run (`on`: its event and
    its ref) take the other way, which the two tests above refuse."""
    event, ref = on
    run = parts_run()
    assert run.count(old) == 1
    done = run_parts(tmp_path, event=event, ref=ref, run=run.replace(old, new))
    assert done.returncode == 0, done.stdout + done.stderr
    assert (groups_of(done.stdout) == ALONE) is alone


def test_a_part_without_a_result_counts_as_failed(tmp_path: Path) -> None:
    """The step passes only on a recorded exit code 0 of every part that had to run, so a part that ended without
    leaving its result fails it."""
    old = 'echo "$code $((SECONDS - began))" > "$logs/$name.result"'
    run = parts_run()
    assert run.count(old) == 1
    done = run_parts(tmp_path, event="push", run=run.replace(old, "true"))
    assert done.returncode == 1, done.stdout + done.stderr
    assert groups_of(done.stdout) == {TITLES["platform"]: ("none", f"{RUN['platform']}\n")}
    assert errors_of(done.stdout) == [no_result("platform")]


@pytest.mark.parametrize("event", ["workflow_dispatch", "merge_group"])
def test_a_launcher_check_that_never_started_fails_the_step(tmp_path: Path, event: str) -> None:
    """The launcher check has to run in a feature run and in the merge queue: a step that names the part and does
    not start it finds no result of it, shows its empty group and fails."""
    run = parts_run()
    assert run.count(LANE) == 1
    done = run_parts(tmp_path, event=event, run=run.replace(LANE, WEB_LANE))
    assert done.returncode == 1, done.stdout + done.stderr
    assert groups_of(done.stdout)[TITLES["launcher"]] == ("none", "")
    assert errors_of(done.stdout) == [no_result("launcher")]


def test_the_part_tests_catch_a_launcher_check_that_does_not_have_to_run(tmp_path: Path) -> None:
    """Mutation: a step that does not name the launcher check among the parts that have to run passes although the
    check fails, which the tests above refuse."""
    old = "names+=(web_static web_build launcher)\n"
    run = parts_run()
    assert run.count(old) == 1
    mutated = run.replace(old, "names+=(web_static web_build)\n")
    done = run_parts(tmp_path, event="workflow_dispatch", fail="launcher-check", run=mutated)
    assert done.returncode == 0, done.stdout + done.stderr
    assert TITLES["launcher"] not in groups_of(done.stdout)


LAUNCHER_NAMES = """#!/bin/sh
echo "result ${LAUNCHER_CHECK_RESULT-unset} binary ${LAUNCHER_BINARY-unset} check ${LAUNCHER_CHECK-unset}"
"""
"""A `python3` that prints what the step tells its commands about the launcher check."""


@pytest.mark.parametrize("event", ["workflow_dispatch", "merge_group"])
def test_the_platform_tests_never_read_the_build_of_the_launcher_check(tmp_path: Path, event: str) -> None:
    """The platform tests run in the checkout and end before the launcher check, which starts after the web part in
    the copy. So the step tells them in every run that the guard of tests/platform/launcher that reads the
    launcher's build is skipped (`check_skipped` of tests/platform/launcher/source.py) and names no build and no
    result to wait for. The launcher part runs that guard itself, on the build it just wrote, through
    `scripts/light_consistency.py launcher`, which takes the variable out again (`run_launcher`)."""
    proc, output = start_parts(tmp_path, event=event, stand_ins={"python3": LAUNCHER_NAMES})
    done = end_parts(proc, output)
    assert done.returncode == 0, done.stdout
    told = "result unset binary unset check skipped\n"
    groups = groups_of(done.stdout)
    assert groups[TITLES["platform"]] == ("0", f"nice -n 10\n{told}")
    assert groups[TITLES["launcher"]] == ("0", LAUNCHER_MAKE + told)
    proc, output = start_parts(tmp_path / "push", event="push", stand_ins={"python3": LAUNCHER_NAMES})
    done = end_parts(proc, output)
    assert done.returncode == 0, done.stdout
    assert groups_of(done.stdout) == {TITLES["platform"]: ("0", "result unset binary unset check skipped\n")}


@pytest.mark.parametrize(
    ("number", "block", "ended", "groups"),
    [
        # the platform tests block; the launcher check and both web parts ended before the signal
        (
            signal.SIGTERM,
            "light_consistency.py platform",
            ("launcher", "build"),
            {
                "platform": ("none", PLATFORM_OUTPUT),
                "launcher": ("0", LAUNCHER_OUTPUT),
                "web": ("0", WEB_OUTPUT),
                "build": ("0", BUILD_OUTPUT),
            },
        ),
        # the launcher check blocks, as when the job's limit ends it: the web part ended before it started, its own
        # group holds what it wrote, without a result, and the release build part, which waits for it, never
        # started and has no output
        (
            signal.SIGTERM,
            "launcher-check",
            ("platform", "web"),
            {
                "platform": ("0", PLATFORM_OUTPUT),
                "web": ("0", WEB_OUTPUT),
                "build": ("none", ""),
                "launcher": ("none", LAUNCHER_MAKE),
            },
        ),
        # `npm ci` blocks, so the web part has no result, and the launcher check and the release build part, which
        # wait for it, never started and have no output
        (
            signal.SIGINT,
            "npm ci",
            ("platform",),
            {
                "platform": ("0", PLATFORM_OUTPUT),
                "web": ("none", "npm ci --prefix web\n"),
                "build": ("none", ""),
                "launcher": ("none", ""),
            },
        ),
    ],
)
def test_a_cancelled_step_shows_what_the_parts_wrote_so_far(
    tmp_path: Path, number: signal.Signals, block: str, ended: tuple[str, ...], groups: dict[str, tuple[str, str]]
) -> None:
    """A run that is cancelled, also by the job's limit, signals the step's bash while it waits for its parts.
    The trap prints one group per part that had to run, with what the part wrote so far, names every part
    without a result and ends the step with 1."""
    done = cancel_parts(tmp_path, number, block=block, ended=ended)
    assert done.returncode == 1, done.stdout
    assert groups_of(done.stdout) == {TITLES[part]: group for part, group in groups.items()}
    assert errors_of(done.stdout) == [no_result(part) for part, group in groups.items() if group[0] == "none"]


def test_without_the_trap_a_cancelled_step_shows_nothing(tmp_path: Path) -> None:
    """Mutation: the step without its trap ends by the signal and prints no group, which the test above refuses."""
    old = "trap 'show; exit 1' INT TERM\n"
    run = parts_run()
    assert run.count(old) == 1
    done = cancel_parts(
        tmp_path,
        signal.SIGTERM,
        block="light_consistency.py platform",
        ended=("launcher", "build"),
        run=run.replace(old, ""),
    )
    assert done.returncode == -signal.SIGTERM, done.stdout
    assert "::group::" not in done.stdout


EMPTY_RESULT = """#!/bin/sh
echo "python3 $*"
case "$*" in
  *"light_consistency.py platform")
    : > "$RUNNER_TEMP/check-parts/platform_tests.result"
    : > "$BLOCKED"
    exec sleep 600
    ;;
esac
"""
"""A `python3` that, called for the platform tests, leaves the part's result file empty, as a part cancelled while
it writes its result does, writes the file `BLOCKED` and blocks; every other call only prints itself."""
READ_OR_TRUE = '< "$logs/$name.result" || true; fi'
"""The end of the line of `show` that reads a result and goes on when the file holds no line."""


def test_a_cancelled_step_takes_an_empty_result_as_none(tmp_path: Path) -> None:
    """A result file without its line is a part without a result: the step shows the part's output so far, names it
    and fails, and the other parts keep their groups."""
    done = cancel_parts(tmp_path, signal.SIGTERM, ended=("launcher", "build"), stand_ins={"python3": EMPTY_RESULT})
    assert done.returncode == 1, done.stdout
    assert groups_of(done.stdout) == {
        TITLES["platform"]: ("none", PLATFORM_OUTPUT),
        TITLES["launcher"]: ("0", LAUNCHER_OUTPUT),
        TITLES["web"]: ("0", WEB_OUTPUT),
        TITLES["build"]: ("0", BUILD_OUTPUT),
    }
    assert errors_of(done.stdout) == [no_result("platform")]


def test_without_the_fallback_an_empty_result_ends_the_step_before_any_group(tmp_path: Path) -> None:
    """Mutation: without `|| true` the failed read ends the step under `bash -e` before it prints the first group,
    which the test above refuses."""
    run = parts_run()
    assert run.count(READ_OR_TRUE) == 1
    mutated = run.replace(READ_OR_TRUE, '< "$logs/$name.result"; fi')
    done = cancel_parts(
        tmp_path, signal.SIGTERM, ended=("launcher", "build"), run=mutated, stand_ins={"python3": EMPTY_RESULT}
    )
    assert "::group::" not in done.stdout


def test_a_copy_that_fails_ends_the_step_before_any_part(tmp_path: Path) -> None:
    """A step that cannot copy the checkout ends with the code of `cp` and starts no part, not even the platform
    tests, whose checkout the web parts would otherwise have to share."""
    proc, output = start_parts(tmp_path, event="workflow_dispatch", stand_ins={"cp": "#!/bin/sh\nexit 3\n"})
    done = end_parts(proc, output)
    assert done.returncode == 3, done.stdout
    assert "::group::" not in done.stdout
    assert list((tmp_path / "temp" / "check-parts").iterdir()) == []


def test_web_parts_that_cannot_enter_the_copy_fail_the_step(tmp_path: Path) -> None:
    """The copy of the checkout is gone when the web parts and the launcher check start (a `cp` that removes it):
    `cd` fails, none of the three runs or leaves a result or an output, and the step shows an empty group for each
    and fails; the launcher check never runs in the checkout instead."""
    gone = '#!/bin/sh\nrmdir "$RUNNER_TEMP/check-web"\n'
    proc, output = start_parts(tmp_path, event="workflow_dispatch", stand_ins={"cp": gone})
    done = end_parts(proc, output)
    assert done.returncode == 1, done.stdout
    assert groups_of(done.stdout) == {
        TITLES["platform"]: ("0", PLATFORM_OUTPUT),
        TITLES["web"]: ("none", ""),
        TITLES["build"]: ("none", ""),
        TITLES["launcher"]: ("none", ""),
    }
    assert errors_of(done.stdout) == [no_result("web"), no_result("build"), no_result("launcher")]
    assert not (tmp_path / "temp" / "check-web").exists()


@pytest.mark.parametrize(("old", "new"), [('exit "$failed"', "exit 0"), ("|| code=$?", "|| code=0")])
def test_the_part_tests_catch_a_swallowed_exit_code(tmp_path: Path, old: str, new: str) -> None:
    """Mutation: a step that drops a part's exit code, or its own, passes with a failing part, which the tests above
    refuse."""
    run = parts_run()
    assert run.count(old) == 1
    done = run_parts(tmp_path, event="workflow_dispatch", fail="platform-web-check", run=run.replace(old, new))
    assert done.returncode == 0, done.stdout + done.stderr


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
    ".github/workflows/platform-web-e2e.yml": {"web/tests/scripts/e2e-shards.test.ts"},
    "docs/platform/adr/1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md": {
        "web/tests/core/pulls/address.test.ts"
    },
    "docs/platform/billing/price-list-2026-11-24.json": {
        "e2e/platform/specs/e2e-46-billing.spec.ts",
        "e2e/platform/specs/e2e-61-no-approval.spec.ts",
    },
    "docs/platform/spec/06-web.md": {"web/tests/ui/shell.test.tsx"},
    "scripts/hub_test_server.py": {"web/e2e/fixtures/global-setup.ts"},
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
    paths = tuple(parts_run().partition("web_paths=(")[2].partition(")")[0].split())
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


PLANNED_SECONDS = 320.0
"""The most the listed platform tests may hold in `tests/platform/shard_seconds`, in seconds of that table. A table sum
of about 300 s took 176 and 178 s in the push runs 51555144266 and 51555578349, where the tests run alone, and 320 and
321 s in the feature runs 51579094277 and 51580358544, beside the whole web part on a slow runner. In proportion 320 s
are about 190 s and 342 s, of the 420 s the job has with its setup."""


def test_the_planned_platform_tests_stay_below_the_limit_of_the_job() -> None:
    """The job must not grow into its limit unnoticed: a new test on the light list, or a renewed measurement, that
    takes the list over `PLANNED_SECONDS` fails here, in the pull request that brings it. Then make a listed test
    faster, or leave the new one to the heavy suites; the limit of the job has no minute to get (CONTRIBUTING.md,
    "Default CI budget"). A file listed by test counts whole."""
    seconds = TOOL._shard_seconds(ROOT / "tests/platform/shard_seconds")
    files = {TOOL.file_of(test).removeprefix("tests/platform/") for test in TOOL.listed()["platform"]}
    planned = {file: seconds[file] for file in files}
    slowest = sorted(planned.items(), key=lambda item: -item[1])[:5]
    assert sum(planned.values()) <= PLANNED_SECONDS, slowest


def test_the_light_job_stays_light() -> None:
    """The job keeps the limit of a light check (CONTRIBUTING.md: under about five minutes on the runner, borderline is
    heavy): its limit is at most eight minutes, and it calls no other script of the repository."""
    job = check_job()
    assert job["timeout-minutes"] == (
        "${{ github.event_name == 'workflow_dispatch' && inputs.extended && 8 || github.event_name == 'push' && "
        "github.ref == 'refs/heads/staging' && 5 || github.event_name == 'push' && 6 || 7 }}"
    )
    scripts = {found for step in job["steps"] for found in re.findall(r"scripts/[\w./-]+", str(step.get("run") or ""))}
    # `scripts/launcher` is no call: the launcher part names it among the paths it compares with develop
    assert scripts == {"scripts/check_markdown.py", "scripts/light_consistency.py", "scripts/launcher"}


def test_the_script_runs_exactly_the_listed_tests() -> None:
    listed = TOOL.listed()
    platform = TOOL.command("platform", listed["platform"])
    assert platform[1:3] == ["-m", "pytest"]
    assert platform[platform.index("-c") + 1] == "tests/platform/pytest.ini"
    assert "--dist=loadfile" in platform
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
    assert "usage: light_consistency.py platform|web" in capsys.readouterr().err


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
    assert TOOL.main([suite]) == 3
    expected = TOOL.command(suite, LISTED[suite])
    guard = (
        [
            ([sys.executable, "-I", *TOOL.RAISE_GUARD], ROOT, False),
            *(([sys.executable, *check], ROOT, False) for check in TOOL.TOUCHED_GUARDS.values()),
        ]
        if suite == "platform"
        else []
    )
    assert runs == [*guard, (expected, ROOT if suite == "platform" else ROOT / "web", False)]
    assert capsys.readouterr().out == "+ " + " ".join(expected) + "\n"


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
@pytest.mark.parametrize("what", ["endpoints", "heavy test runs"])
def test_the_platform_run_takes_the_guards_of_what_the_change_touches(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], what: str, case: tuple[str, int, int, int]
) -> None:
    actions, guard, tests, code = case

    def run(command: list[str], *, cwd: Path, check: bool) -> subprocess.CompletedProcess[str]:
        if "pytest" in command:
            return subprocess.CompletedProcess(command, tests)
        return subprocess.CompletedProcess(command, guard if TOOL.TOUCHED_GUARDS[what][0] in command else 0)

    monkeypatch.setenv("GITHUB_ACTIONS", actions)
    monkeypatch.setattr(TOOL.subprocess, "run", run)
    monkeypatch.setattr(TOOL, "unfit", lambda root: [])
    assert TOOL.main(["platform"]) == code
    assert (f"touched {what} not checked" in capsys.readouterr().err) == (not actions and guard == 2)


def test_the_merge_queue_leaves_the_rows_of_the_branch_to_its_head(monkeypatch: pytest.MonkeyPatch) -> None:
    """A squashed commit does not show which rows the branch entered; the endpoints are judged there as well."""
    monkeypatch.setenv("GITHUB_EVENT_NAME", "merge_group")
    monkeypatch.setattr(TOOL.subprocess, "run", lambda command, **_: subprocess.CompletedProcess(command, 1))
    assert [TOOL.touched_guard(what) for what in TOOL.TOUCHED_GUARDS] == [1, 0]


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
    assert f"export {TOOL.LAUNCHER_SKIP}=skipped\n" in parts_run()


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
