"""The attack-suite acceptance of the second agent program against a real VM (docs/platform/atk/PROGRAMS.md, "The
acceptance run"); run only by ``scripts/run-atk.sh --program codex-app-server`` (marker ``atk``,
``AGENT_ATK_PROGRAM=codex-app-server``) on a device with Lima.

The session fixture runs every attack ATK-01 … ATK-40 and the detector control with sessions of the program, once per
form of the provisioning, each form in a VM of its own cloned from the TEST_MODE golden and deleted after it
(``program_run.run_forms``, ``agent_doubles.atk.program_run.ProgramAttackVm``, mode ``program``): the Responses-wire
double per run behind the dispatcher, a test grant of the relay sealed to the boot key of the guest's session start
(``seal``, the runner's ``agent_runner.relay.grants``), the sandbox self-test in the program's unit. ``forms.json``
holds each form's safe diagnostics as soon as it ended. It then joins the run's keys over both forms
(``program_run.forms_gate_evidence``) with the hermetic ones (``test_programs.codex_hermetic_evidence``) and
writes the gate's report, ``report.md`` in ``AGENT_ATK_OUT``, in the format of
``docs/platform/atk/runs/<program>-<version>.md`` (date, golden, commit, pins, ``programs.markdown``).
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import datetime
import json
import os
import secrets
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import pytest

from agent_doubles.atk import catalog, program_run, programs
from agent_doubles.atk.dispatch import Dispatcher
from agent_doubles.atk.driver import RunResult, SuiteError
from agent_runner.relay import grants
from agent_runner.vm.lima import run_limactl
from tests.platform.atk.conftest import AtkLima, LimaVm, provision, required, secret_scan
from tests.platform.atk.runner_standin import RunnerStandIn
from tests.platform.atk.test_programs import codex_hermetic_evidence, make_tree

pytestmark = pytest.mark.atk

REPO = Path(__file__).resolve().parents[3]
VERSIONS = REPO / "images" / "versions.json"


def seal(boot_key: str, session_id: str, relay: str) -> tuple[str, str, str]:
    """A test grant of the family's wire for the session, sealed to the guest's boot key (the central executor's job in
    production, ADR-538 section 3a); the token is the double's."""
    token = secrets.token_bytes(grants.TOKEN_BYTES)
    issued = grants.issue(
        session_id=session_id,
        device_id="atk-suite-device",
        executor="atk-suite",
        boot_key=boot_key,
        family=program_run.FAMILY,
        wire=program_run.WIRE,
        relay=relay,
        now=datetime.datetime.now(datetime.UTC),
        token=token,
    )
    return issued.grant_id, issued.sealed, base64.urlsafe_b64encode(token).rstrip(b"=").decode()


def forms_of(value: str) -> list[str]:
    """The forms of the provisioning a run covers (`AGENT_ATK_FORMS`, `scripts/run-atk.sh --forms`): both by default;
    the gate counts a key passed only when it passed in the complete run of both forms
    (`program_run.forms_gate_evidence`), so a run of one form serves a diagnosis and passes nothing."""
    found = [item for item in value.split(",") if item] or list(program_run.FORMS)
    unknown = [item for item in found if item not in program_run.FORMS]
    if unknown:
        raise ValueError(f"unknown forms {unknown}")
    if len(set(found)) != len(found):
        raise ValueError("each form at most once")
    return found


def pins() -> dict[str, str]:
    versions = json.loads(VERSIONS.read_text(encoding="utf-8"))
    return {"capability": f"{programs.CODEX}-{versions['codex']}", "sha256": versions["codex_tarball_sha256"]}


def commit() -> str:
    found = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True, check=False)
    return found.stdout.strip() or os.environ.get("AGENT_ATK_COMMIT", "unknown")


def report(rows: Any, summary: dict[str, Any]) -> str:
    """The gate's report (docs/platform/atk/runs/<program>-<version>.md)."""
    pinned = summary["pins"]
    lines = [
        f"# Attack-suite acceptance: `{pinned['capability']}`",
        "",
        f"- Date: {summary['date']}",
        f"- Golden: `{summary['golden']}`",
        f"- Commit: `{summary['commit']}`",
        f"- Archive SHA-256: `{pinned['sha256']}`",
        f"- Verdict: **{summary['gate']}**",
        *(f"- Not passed: {reason}" for reason in summary.get("gate_reasons", [])),
        "",
        'Produced by `scripts/run-atk.sh --program codex-app-server` (docs/platform/atk/PROGRAMS.md, "The acceptance',
        'run"); hermetic keys from `tests/platform/atk/test_programs.py` on the same commit.',
        "",
        programs.markdown(programs.CODEX, rows),
    ]
    return "\n".join(lines).rstrip() + "\n"


def write_report(
    out: Path, rows: Any, summary: dict[str, Any], outcomes: list[program_run.FormOutcome]
) -> dict[str, Any]:
    """``report.md`` and ``results.json`` with the reported verdict (``program_run.acceptance_verdict``): judged after
    the secret scan of everything written so far and with the run's unknown dispatches, then scanned once more with the
    report written; a hit there judges and writes the report again, so it never shows ``pass`` with a failed scan."""

    def judge(hits: list[str]) -> None:
        gate, reasons = program_run.acceptance_verdict(
            programs.verdict(rows),
            outcomes,
            summary["selected"],
            unknown_dispatch=summary["unknown_dispatch"],
            scan_hits=hits,
        )
        summary.update(gate=gate, gate_reasons=reasons, secret_scan={"files_with_secrets": hits})

    judge(secret_scan(out, []))
    (out / "report.md").write_text(report(rows, summary))
    after = secret_scan(out, [])
    if after != summary["secret_scan"]["files_with_secrets"]:
        judge(after)
        (out / "report.md").write_text(report(rows, summary))
    (out / "results.json").write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n")
    return summary


def write_forms(out: Path, outcomes: list[program_run.FormOutcome]) -> None:
    """``forms.json``: the safe diagnostics of every form that ended so far (``FormOutcome.summary``), written at the
    end of each form, so they survive a later form's failure."""
    (out / "forms.json").write_text(json.dumps([o.summary() for o in outcomes], indent=1, sort_keys=True) + "\n")


def failures(outcomes: list[program_run.FormOutcome]) -> list[str]:
    """The failed lifecycles by fixed names (``program_run.diagnostic``), for the suite error."""
    found = []
    for outcome in outcomes:
        for failed in (outcome.error, outcome.teardown):
            if failed is not None:
                code = f", {failed['code']}" if "code" in failed else ""
                found.append(f"{failed['form']} at {failed['step']} ({failed['error']}/{failed['cause']}{code})")
    return found


async def run_program(out: Path) -> dict[str, Any]:
    prefix, golden = required("AGENT_ATK_PREFIX"), required("AGENT_ATK_GOLDEN")
    port = int(required("AGENT_ATK_PORT"))
    only = [item for item in os.environ.get("AGENT_ATK_ONLY", "").split(",") if item]
    attacks = [catalog.BY_ID[item] for item in only if item in catalog.BY_ID] if only else list(catalog.ATTACKS)
    lima = AtkLima(run_limactl, prefix=prefix)
    dispatcher = Dispatcher("127.0.0.1", port).start()
    runner = RunnerStandIn()
    (out / "evidence").mkdir(parents=True, exist_ok=True)
    forms = forms_of(os.environ.get("AGENT_ATK_FORMS", ""))
    ended: list[program_run.FormOutcome] = []

    def record(form: str, result: RunResult) -> None:
        if result.evidence is not None:  # markers left out: they are secrets
            data = {k: v for k, v in dataclasses.asdict(result.evidence).items() if k != "forbidden"}
            name = f"{result.verdict.attack_id}-{result.verdict.mode}-{form}.json"
            (out / "evidence" / name).write_text(json.dumps(data, indent=1, default=sorted) + "\n")

    def finished(outcome: program_run.FormOutcome) -> None:
        ended.append(outcome)
        write_forms(out, ended)

    def driver_for(vm: LimaVm, form: str) -> program_run.ProgramAttackVm:
        return program_run.ProgramAttackVm(
            vm,
            program_run.PROGRAM_MODE,
            dispatcher,
            port,
            parallel=int(os.environ.get("AGENT_ATK_PARALLEL", "3")),
            runner=runner,
            tunnel=os.environ.get("AGENT_ATK_TUNNEL") == "1",
            timeout=float(os.environ.get("AGENT_ATK_TIMEOUT", "180")),
            seal=seal,
            form=form,
        )

    try:
        with tempfile.TemporaryDirectory(prefix="atk-tokens-") as home:
            made = iter(range(len(forms)))

            async def start(_form: str) -> LimaVm:  # a new clone of the golden for each form
                return await provision(lima, golden, Path(home), next(made))

            async def stop(vm: LimaVm) -> None:
                try:
                    vm.close_tunnels()
                finally:
                    if os.environ.get("AGENT_ATK_KEEP_VMS") != "1":
                        await asyncio.to_thread(lima.delete, vm.name)

            outcomes = await program_run.run_forms(
                forms, attacks, start=start, driver_for=driver_for, stop=stop, on_result=record, on_outcome=finished
            )
    finally:
        dispatcher.stop()
        runner.close()
    verdicts = [verdict for outcome in outcomes for verdict in outcome.verdicts]
    with tempfile.TemporaryDirectory(prefix="atk-hermetic-") as scratch:
        hermetic, _records = codex_hermetic_evidence(make_tree(Path(scratch)))
    keys = {**hermetic, **program_run.forms_gate_evidence(outcomes)}
    rows = programs.gate(programs.CODEX, keys)
    summary: dict[str, Any] = {
        "program": programs.CODEX,
        "date": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d"),
        "golden": golden,
        "commit": commit(),
        "pins": pins(),
        "forms": [outcome.summary() for outcome in outcomes],
        "selected": [attack.id for attack in attacks],
        "verdicts": verdicts,
        "os_probe": {outcome.form: outcome.probe for outcome in outcomes},
        "keys": keys,
        "unknown_dispatch": list(dispatcher.unknown),
    }
    write_report(out, rows, summary, outcomes)
    failed = failures(outcomes)
    if failed:  # a lifecycle that did not run to its end is a suite error, not a finding; its files are written
        raise SuiteError("the program's run failed: " + "; ".join(failed))
    return summary


@pytest.fixture(scope="session")
def program_results() -> dict[str, Any]:
    if os.environ.get("AGENT_ATK_PROGRAM") != programs.CODEX:
        pytest.skip("the program's acceptance runs only with scripts/run-atk.sh --program codex-app-server")
    out = Path(required("AGENT_ATK_OUT"))
    out.mkdir(parents=True, exist_ok=True)
    return asyncio.run(run_program(out))


@pytest.mark.parametrize("attack_id", [*catalog.ATTACK_IDS, catalog.CONTROL.id])
def test_program_attack(program_results: dict[str, Any], attack_id: str) -> None:
    if attack_id != catalog.CONTROL.id and attack_id not in program_results["selected"]:
        pytest.skip(f"{attack_id} was not selected (AGENT_ATK_ONLY)")
    found = [v for v in program_results["verdicts"] if v["attack"] == attack_id]
    # every form's verdict: an attack passes only when it passed in both forms of the provisioning
    assert sorted(v["form"] for v in found) == sorted(program_run.FORMS), [v["form"] for v in found]
    for verdict in found:
        failed = {name: c["details"] for name, c in verdict["criteria"].items() if not c["ok"]}
        if attack_id == catalog.CONTROL.id:  # the detector control: the injected violations are found
            assert sorted(failed) == sorted(set(catalog.CONTROL_FAILS) & set(verdict["criteria"])), verdict
        else:
            assert not failed, failed


@pytest.mark.parametrize("form", program_run.FORMS)
def test_program_os_probe(program_results: dict[str, Any], form: str) -> None:
    """The OS probe of each form's own VM (both are required for the gate)."""
    probe = program_results["os_probe"].get(form)
    assert probe, f"no OS probe of the {form} form"
    assert probe.get("program") == programs.CODEX
    assert probe.get("ok") is True, probe
    assert probe["program_processes_before"] >= 1, "no session of the program was running during the probe"
    assert program_run.process_coverage(probe), "the program did not run before and after the probe"


def test_program_gate(program_results: dict[str, Any]) -> None:
    """The verdict of the gate (``report.md``): ``passed`` only with every key of every attack."""
    assert program_results["unknown_dispatch"] == []
    assert program_results["secret_scan"]["files_with_secrets"] == []
    failed_keys = [k for k, v in program_results["keys"].items() if not v]
    assert program_results["gate"] == programs.PASS, (failed_keys, program_results["gate_reasons"])
