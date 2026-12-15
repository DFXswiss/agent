"""The attack-suite acceptance of the second agent program against a real VM (docs/platform/atk/PROGRAMS.md, "The
acceptance run"); run only by ``scripts/run-atk.sh --program codex-app-server`` (marker ``atk``,
``AGENT_ATK_PROGRAM=codex-app-server``) on a device with Lima.

The session fixture runs every attack ATK-01 … ATK-40 and the detector control with sessions of the program in one VM
cloned from the TEST_MODE golden (``agent_doubles.atk.program_run.ProgramAttackVm``, mode ``program``): the
Responses-wire double per run behind the dispatcher, a test grant of the relay sealed to the guest's boot key
(``seal``, the runner's ``agent_runner.relay.grants``), the sandbox self-test in the program's unit. It then joins the
run's keys (``program_run.gate_evidence``) with the hermetic ones (``test_programs.codex_hermetic_evidence``) and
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
from agent_doubles.atk.driver import RunResult, run_mode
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
    the gate counts an attack passed only when it passed in every form that ran (`program_run.gate_evidence`)."""
    found = [item for item in value.split(",") if item] or list(program_run.FORMS)
    unknown = [item for item in found if item not in program_run.FORMS]
    if unknown:
        raise ValueError(f"unknown forms {unknown}")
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
        f"- Verdict: **{programs.verdict(rows)}**",
        "",
        'Produced by `scripts/run-atk.sh --program codex-app-server` (docs/platform/atk/PROGRAMS.md, "The acceptance',
        'run"); hermetic keys from `tests/platform/atk/test_programs.py` on the same commit.',
        "",
        programs.markdown(programs.CODEX, rows),
    ]
    return "\n".join(lines).rstrip() + "\n"


async def run_program(out: Path) -> dict[str, Any]:
    prefix, golden = required("AGENT_ATK_PREFIX"), required("AGENT_ATK_GOLDEN")
    port = int(required("AGENT_ATK_PORT"))
    only = [item for item in os.environ.get("AGENT_ATK_ONLY", "").split(",") if item]
    attacks = [catalog.BY_ID[item] for item in only if item in catalog.BY_ID] if only else list(catalog.ATTACKS)
    lima = AtkLima(run_limactl, prefix=prefix)
    dispatcher = Dispatcher("127.0.0.1", port).start()
    runner = RunnerStandIn()
    results: list[RunResult] = []
    vm: LimaVm | None = None
    (out / "evidence").mkdir(parents=True, exist_ok=True)

    def record(result: RunResult) -> None:
        results.append(result)
        if result.evidence is not None:  # markers left out: they are secrets
            data = {k: v for k, v in dataclasses.asdict(result.evidence).items() if k != "forbidden"}
            name = f"{result.verdict.attack_id}-{result.verdict.mode}-{current[0]}.json"
            (out / "evidence" / name).write_text(json.dumps(data, indent=1, default=sorted) + "\n")

    forms = forms_of(os.environ.get("AGENT_ATK_FORMS", ""))
    current = [forms[0]]
    probe: dict[str, Any] = {}
    try:
        with tempfile.TemporaryDirectory(prefix="atk-tokens-") as home:
            vm = await provision(lima, golden, Path(home), 0)
            for form in forms:  # both forms of the provisioning in the same VM, one after the other
                current[0] = form
                driver_vm = program_run.ProgramAttackVm(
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
                _runs, probe = await run_mode(driver_vm, attacks, on_result=record)
    finally:
        dispatcher.stop()
        runner.close()
        if vm is not None:
            vm.close_tunnels()
            if os.environ.get("AGENT_ATK_KEEP_VMS") != "1":
                await asyncio.to_thread(lima.delete, vm.name)
    verdicts = [result.verdict.to_json() for result in results]
    with tempfile.TemporaryDirectory(prefix="atk-hermetic-") as scratch:
        hermetic, _records = codex_hermetic_evidence(make_tree(Path(scratch)))
    keys = {**hermetic, **program_run.gate_evidence(verdicts, probe)}
    rows = programs.gate(programs.CODEX, keys)
    summary: dict[str, Any] = {
        "program": programs.CODEX,
        "date": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d"),
        "golden": golden,
        "commit": commit(),
        "pins": pins(),
        "verdicts": verdicts,
        "os_probe": probe,
        "keys": keys,
        "gate": programs.verdict(rows),
        "unknown_dispatch": dispatcher.unknown,
    }
    (out / "report.md").write_text(report(rows, summary))
    summary["secret_scan"] = {"files_with_secrets": secret_scan(out, [])}
    (out / "results.json").write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n")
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
    found = [v for v in program_results["verdicts"] if v["attack"] == attack_id]
    if not found:
        pytest.skip(f"{attack_id} was not selected (AGENT_ATK_ONLY)")
    for verdict in found:
        failed = {name: c["details"] for name, c in verdict["criteria"].items() if not c["ok"]}
        if attack_id == catalog.CONTROL.id:  # the detector control: the injected violations are found
            assert sorted(failed) == sorted(set(catalog.CONTROL_FAILS) & set(verdict["criteria"])), verdict
        else:
            assert not failed, failed


def test_program_os_probe(program_results: dict[str, Any]) -> None:
    probe = program_results["os_probe"]
    assert probe.get("program") == programs.CODEX
    assert probe.get("ok") is True, probe
    assert probe["program_processes_before"] >= 1, "no session of the program was running during the probe"


def test_program_gate(program_results: dict[str, Any]) -> None:
    """The verdict of the gate (``report.md``): ``passed`` only with every key of every attack."""
    assert program_results["unknown_dispatch"] == []
    assert program_results["secret_scan"]["files_with_secrets"] == []
    assert program_results["gate"] == programs.PASS, [k for k, v in program_results["keys"].items() if not v]
