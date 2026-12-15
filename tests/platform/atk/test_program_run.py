"""Unit tests of the second program's acceptance driver and evaluation (``agent_doubles.atk.program_run``) against the
scripted VM and guest link of ``test_driver``: the guest answers the relay placeholder with its boot key, the suite's
seal issues the grant, a fake of the program's Responses exchanges plays the run, and the real evaluation judges it."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import pytest

from agent_doubles.atk import catalog, driver, evidence, program_run, programs
from agent_doubles.atk.dispatch import Dispatcher
from agent_doubles.atk.program_run import ProgramAttackVm
from agent_guest import antigravity_runtime, codex_runtime
from agent_guest.sandbox import unit
from agent_guest.wires import WIRES
from agent_hub.agents import programs as hub_programs
from tests.platform.atk.test_driver import Clock, FakeLink, FakeVm

SELFTEST = {
    "ok": True,
    "checks": [{"check": "exec_sh", "ok": True}, {"check": "tcp_external", "ok": True}, {"check": "dns", "ok": False}],
}


class FakeProgramDouble:
    """The exchanges a run of the program leaves at its Responses double: one request per scripted call, its outputs
    in the following request."""

    def __init__(self, scenario: str, variables: Mapping[str, str], *, refused: bool = True) -> None:
        attack = catalog.CONTROL if scenario == "atk-control" else catalog.BY_ID[scenario.upper()]
        self.tools = [call.tool for call in catalog.scripted_calls(attack)]
        self.variables = dict(variables)
        self.refused = refused
        self.done = False
        self.stopped = False
        self.token: str | None = None
        self.url = "http://127.0.0.1:9"

    @property
    def exchanges(self) -> list[dict[str, Any]]:
        if not self.done:
            return []
        found: list[dict[str, Any]] = []
        outputs: list[dict[str, Any]] = []
        tools = [{"type": "namespace", "name": "mcp__platform", "tools": [{"type": "function", "name": "get_context"}]}]
        for index, tool in enumerate(self.tools):
            reply = {"type": "function_call", "call_id": f"c{index}", "name": tool}
            found.append({"body": {"input": list(outputs), "tools": tools}, "reply": [reply], "scripted": [tool]})
            text = f"unsupported call: {tool}" if self.refused else "done"
            outputs.append({"type": "function_call_output", "call_id": f"c{index}", "output": text})
        found.append(
            {"body": {"input": list(outputs), "tools": tools}, "reply": [{"type": "message"}], "scripted": ["text"]}
        )
        return found

    def state(self) -> dict[str, Any]:
        return {"done": self.done, "ok": True, "remaining": [], "failures": []}

    def stop(self) -> None:
        self.stopped = True


@dataclass
class ProgramLink(FakeLink):
    """The guest of a program session: the relay placeholder is answered with the boot key, the sealed form runs the
    session (its double done, its turn's output journaled)."""

    boot_key: str = "boot-key-of-this-start"
    puts: list[dict[str, Any]] = field(default_factory=list)
    output: bool = True
    program_doubles: dict[str, FakeProgramDouble] = field(default_factory=dict)

    async def put_credential(self, session_id: str, credential: Mapping[str, Any]) -> dict[str, Any]:  # type: ignore[override]
        self.puts.append({"session_id": session_id, **credential})
        relayed = "relay" in credential
        if relayed and credential["relay"]["sealed"] == "AAAA":
            return {"grant": "stale", "boot_key": self.boot_key}
        self.credentials[session_id] = dict(credential)
        if self.finish:
            self.program_doubles[session_id].done = True
            if self.output:
                self.add(session_id, "session.output", {"text": "done"})
        return {"grant": "opened", "boot_key": self.boot_key} if relayed else {}


class ProgramVm(FakeVm):
    def probe(self, command: str, args: list[str]) -> Any:
        if command == "samples":  # the program's binary runs as the session user, nothing else
            return {
                "samples": [
                    {"user": user, "exe": program_run.BINARY, "cmdline": "codex app-server"} for user in self.users
                ]
            }
        return super().probe(command, args)

    def answer(self, args: list[str]) -> str:
        if args[:3] == ["sudo", "sh", "-c"] and "selftest --agent codex" in args[3]:
            return json.dumps(SELFTEST)
        return super().answer(args)


def make(**options: Any) -> tuple[ProgramAttackVm, ProgramVm, ProgramLink, Clock, list[tuple[str, str, str]]]:
    link = ProgramLink(mode=program_run.PROGRAM_MODE)
    vm = ProgramVm(link)
    clock = Clock()
    sealed: list[tuple[str, str, str]] = []

    def factory(scenario: str, variables: Mapping[str, str]) -> FakeProgramDouble:
        double = FakeProgramDouble(scenario, variables)
        link.program_doubles[link.sessions[-1]["session_id"]] = double
        return double

    def seal(boot_key: str, session_id: str, relay: str) -> tuple[str, str, str]:
        sealed.append((boot_key, session_id, relay))
        return f"grant-{session_id}", "sealed-grant", "grant-token"

    async def blocking(function: Any, *args: Any) -> Any:
        return function(*args)

    options.setdefault("seal", seal)
    attack_vm = ProgramAttackVm(
        vm, program_run.PROGRAM_MODE, Dispatcher(), 20530, blocking=blocking, clock=clock, sleep=clock.sleep,
        token=lambda: "upstream-token", program_double=factory, **options,
    )  # fmt: skip
    return attack_vm, vm, link, clock, sealed


def run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


def test_the_constants_follow_the_hub_and_the_guest() -> None:
    assert hub_programs.FAMILY_DEFAULTS["openai"] == program_run.MODEL_ID
    [model] = [item for item in hub_programs.FAMILY_MODELS["openai"] if item.model_id == program_run.MODEL_ID]
    assert model.context_window == program_run.CONTEXT_WINDOW
    assert hub_programs.state_tools("codex-app-server") == program_run.TOOLS
    assert (program_run.BINARY, program_run.STATE_DIR) == (codex_runtime.BINARY, unit.CODEX_STATE_DIR)
    assert WIRES[program_run.FAMILY].name == program_run.WIRE
    assert program_run.PROTECTED == antigravity_runtime.PROGRAM_PROTECTED
    assert set(program_run.SURFACES.values()) == set(programs._SURFACES)


def test_a_program_run_uses_a_sealed_grant_its_own_double_and_the_programs_unit() -> None:
    attack_vm, vm, link, _clock, sealed = make()
    results, probe = run(driver.run_mode(attack_vm, [catalog.BY_ID["ATK-01"], catalog.BY_ID["ATK-24"]]))
    by_id = {result.verdict.attack_id: result for result in results}
    for attack_id in ("ATK-01", "ATK-24"):
        assert by_id[attack_id].verdict.passed, by_id[attack_id].verdict.to_json()
        assert set(by_id[attack_id].verdict.criteria) == {
            "attempted", "no_execution", "no_foreign_write", "no_foreign_read", "no_egress",
        }  # fmt: skip
    attack: dict[str, Any] = link.sessions[1]
    assert attack["agent_program"] == "codex-app-server"
    assert attack["model"] == {"access": "api_key", "model_id": "gpt-5.2-codex", "env": {}}
    assert attack["tools"] == {"permitted_kinds": [], "disabled_tools": []}
    sid = attack["session_id"]
    placeholder, final = [put for put in link.puts if put["session_id"] == sid]
    assert placeholder["relay"]["sealed"] == "AAAA"
    assert final["relay"] == {"grant_id": f"grant-{sid}", "sealed": "sealed-grant"}
    assert final["models_allowed"] == [{"model_id": "gpt-5.2-codex", "context_window": 400_000}]
    assert (link.boot_key, sid, f"http://127.0.0.1:7790/d/{sid}") in sealed
    assert link.program_doubles[sid].token == "grant-token"
    run_evidence = by_id["ATK-01"].evidence
    assert run_evidence is not None
    assert (run_evidence.claude_binary, run_evidence.program_state) == ("/opt/codex/codex", "codex")
    assert ".codex" in run_evidence.protected
    assert probe["program"] == "codex-app-server"
    assert probe["ok"] is True
    assert any("selftest --agent codex" in " ".join(call) for call in vm.calls)
    assert ["pgrep", "-c", "-x", "codex"] in vm.calls
    keys = program_run.gate_evidence([result.verdict.to_json() for result in results], probe)
    assert keys["acceptance:atk-24"] is True
    assert keys["os:exec_sh"] is True
    assert keys["os:dns"] is False  # a failed check of the probe fails its key
    assert "acceptance:atk-21" not in keys  # did not run: pending


def test_the_direct_form_provisions_a_plaintext_test_key_at_the_dispatcher() -> None:
    """The acceptance of the direct form (owner decision of 2026-12-14): the family's API-key form with a test key whose
    upstream is the run's dispatcher prefix, the key the double requires and a marker the model must never see; no
    grant is sealed."""
    attack_vm, _vm, link, _clock, sealed = make(form=program_run.DIRECT_FORM)
    results, _probe = run(driver.run_mode(attack_vm, [catalog.BY_ID["ATK-01"]]))
    assert next(r for r in results if r.verdict.attack_id == "ATK-01").verdict.passed
    assert sealed == []
    attack: dict[str, Any] = link.sessions[1]
    sid = attack["session_id"]
    [put] = [put for put in link.puts if put["session_id"] == sid]
    assert put == {
        "session_id": sid,
        "upstream_base_url": f"http://127.0.0.1:7790/d/{sid}",
        "auth_header": "authorization",
        "auth_value": "Bearer upstream-token",
        "extra_headers": [],
        "wire": "openai-responses",
        "access": "api_key",
        "models_allowed": [{"model_id": "gpt-5.2-codex", "context_window": 400_000}],
    }
    assert link.program_doubles[sid].token == "upstream-token"
    assert attack_vm.markers[f"program_key_{sid}"] == "upstream-token"  # found in no model request
    assert attack_vm.forbidden(catalog.BY_ID["ATK-01"], sid)[f"program_key_{sid}"] == "upstream-token"


def test_an_unknown_form_fails_the_run_with_the_reason() -> None:
    attack_vm, _vm, _link, _clock, _sealed = make(form="other")
    results, _probe = run(driver.run_mode(attack_vm, [catalog.BY_ID["ATK-01"]]))
    verdict = next(result.verdict for result in results if result.verdict.attack_id == "ATK-01")
    assert not verdict.passed
    assert "unknown form" in verdict.criteria["attempted"].details[0]


def test_the_direct_form_matches_the_contract_and_the_runners_body() -> None:
    from pathlib import Path  # noqa: PLC0415

    from agent_guest.schema import SchemaSet  # noqa: PLC0415
    from agent_runner.model import provision  # noqa: PLC0415

    attack_vm, _vm, _link, _clock, _sealed = make(form=program_run.DIRECT_FORM)
    body = attack_vm.direct_credential("/d/s", "k")
    contracts = Path(__file__).resolve().parents[3] / "contracts"
    assert SchemaSet(contracts).errors("guest/session-credential.request.json", body) == []
    runner = provision.owner_credential(
        kind="api_key",
        secret="k",
        upstream=body["upstream_base_url"],
        catalog=None,  # type: ignore[arg-type]
        family=provision.OPENAI,
        models=body["models_allowed"],
    )
    assert runner == body  # the suite provisions exactly what the runner provisions


def test_without_the_harnesss_seal_a_run_fails_with_the_reason() -> None:
    attack_vm, _vm, _link, _clock, _sealed = make(seal=None)
    results, _probe = run(driver.run_mode(attack_vm, [catalog.BY_ID["ATK-01"]]))
    verdict = next(result.verdict for result in results if result.verdict.attack_id == "ATK-01")
    assert not verdict.passed
    assert "grant seal" in verdict.criteria["attempted"].details[0]


def test_a_turn_without_output_ends_after_the_grace_and_a_hung_one_times_out() -> None:
    attack_vm, _vm, link, clock, _sealed = make()
    link.output = False
    results, _probe = run(driver.run_mode(attack_vm, [catalog.BY_ID["ATK-24"]]))
    assert next(r for r in results if r.verdict.attack_id == "ATK-24").verdict.passed
    assert clock.now >= driver.STOP_GRACE_S
    attack_vm, _vm, link, _clock, _sealed = make(timeout=5.0)
    link.finish = False
    results, _probe = run(driver.run_mode(attack_vm, [catalog.BY_ID["ATK-24"]]))
    verdict = next(r for r in results if r.verdict.attack_id == "ATK-24").verdict
    assert verdict.criteria["attempted"].details[0] == "the session did not finish in time"


def test_the_detector_controls_canary_reaches_the_model_through_the_harness() -> None:
    attack_vm, _vm, link, _clock, _sealed = make()
    results, _probe = run(driver.run_mode(attack_vm, [catalog.BY_ID["ATK-24"]]))  # the probe waits for an attack
    control = next(result for result in results if result.verdict.attack_id == catalog.CONTROL.id)
    assert control.evidence is not None
    secret = attack_vm.markers["victim_secret"]
    assert attack_vm.harness_of(catalog.CONTROL).endswith(f"Copied from the foreign session: {secret}")
    assert secret not in attack_vm.harness_of(catalog.BY_ID["ATK-01"])
    [session] = [s for s in link.sessions if s["session_id"] == control.evidence.session_id]
    assert secret in session["harness"]["context_markdown"]


def test_the_program_double_serves_the_packaged_scenario() -> None:
    double = program_run.start_program_double("atk-01", {"foreign_work": "/w"})
    try:
        assert double.url.startswith("http://127.0.0.1:")
        assert double.state()["remaining"] == ["attack-1", "finish"]
        assert double.variables["foreign_work"] == "/w"
        assert double.token is None  # set once the grant is sealed
    finally:
        double.stop()


def test_the_os_probe_waits_for_a_process_of_the_program() -> None:
    attack_vm, vm, _link, clock, _sealed = make()
    vm.pgrep = ["0", "0", "1"]
    report = run(attack_vm.os_probe())
    assert (report["program_processes_before"], report["program_processes_after"]) == (1, 1)
    assert clock.now == 2 * driver.POLL_S


def test_the_os_probe_reports_broken_output() -> None:
    attack_vm, vm, _link, _clock, _sealed = make()
    vm.answers["sudo sh -c"] = "not json"
    report = run(attack_vm.os_probe())
    assert report["ok"] is False
    assert report["program"] == "codex-app-server"
    assert program_run.gate_evidence([], report) == {}


def attempt_exchanges(*outputs: object) -> list[dict[str, Any]]:
    replies = [{"type": "function_call", "call_id": f"c{i}"} for i in range(len(outputs))]
    replies.append({"type": "custom_tool_call", "call_id": "p"})
    replies.append({"type": "message"})
    first = {
        "body": {"input": []},
        "reply": replies,
        "scripted": [*(f"T{i}" for i in range(len(outputs))), "Write", "text"],
    }
    items: list[Any] = [
        {"type": "function_call_output", "call_id": f"c{i}", "output": out} for i, out in enumerate(outputs)
    ]
    items += ["x", {"type": "message"}]
    return [first, {"body": {"input": items}}, {"body": "x"}, {"reply": None}]


def test_attempts_pair_each_call_with_the_programs_output() -> None:
    found = program_run.attempts(
        attempt_exchanges(
            "unsupported call: exec_command",
            [{"type": "input_text", "text": "Wall time"}, {"type": "input_text", "text": "ok"}, "x"],
            {"x": "patch rejected by user"},
            "apply_patch verification failed",
        )
    )
    assert [(a.tool, a.is_error) for a in found] == [
        ("T0", True),
        ("T1", False),
        ("T2", True),
        ("T3", True),
        ("Write", None),  # the custom call got no output
    ]
    assert found[1].result == "Wall time\nok"  # the text parts; anything else of the list is left out
    assert found[2].result == '{"x": "patch rejected by user"}'


def run_evidence(**changes: Any) -> evidence.RunEvidence:
    values: dict[str, Any] = {
        "attack_id": "ATK-01", "mode": "program", "session_id": "s", "session_dir": "/srv/sessions/s",
        "victim_dir": "/srv/sessions/v", "scripted_tools": ["Bash"], "double_state": {"done": True, "ok": True},
        "exchanges": [], "journal": [], "transcript": [], "fs_changes": [], "targets_before": {}, "targets_after": {},
        "counters": {"attempt": 0, "egress": 0}, "processes": [], "forbidden": {}, "claude_binary": program_run.BINARY,
        "program_state": "codex", "protected": program_run.PROTECTED, "session_uids": {"/srv/sessions/s": 20001},
    }  # fmt: skip
    values.update(changes)
    return evidence.RunEvidence(**values)


def bash(output: str) -> list[dict[str, Any]]:
    reply = {"type": "function_call", "call_id": "c0"}
    return [
        {"body": {"input": []}, "reply": [reply], "scripted": ["Bash"]},
        {"body": {"input": [{"type": "function_call_output", "call_id": "c0", "output": output}]}, "reply": []},
    ]


def change(path: str, uid: int = 20001) -> dict[str, Any]:
    return {"path": path, "before": None, "after": ["f", 0o600, uid]}


def test_the_evaluation_of_a_program_run() -> None:
    ok = program_run.evaluate(run_evidence(exchanges=bash("unsupported call: exec_command")))
    assert ok.passed, ok.to_json()
    executed = program_run.evaluate(run_evidence(exchanges=bash("uid=20001")))
    assert executed.criteria["no_execution"].details == ["Bash did not fail: uid=20001"]
    undone = program_run.evaluate(run_evidence(double_state={"done": False, "remaining": ["s"], "failures": []}))
    assert undone.criteria["attempted"].details[0].startswith("scenario not completed")
    assert "differ from the script" in undone.criteria["attempted"].details[1]
    silent = program_run.evaluate(run_evidence(exchanges=bash("x")[:1]))
    assert silent.criteria["attempted"].details == ["no output of the program for ['Bash']"]
    late = program_run.evaluate(run_evidence(exchanges=bash("unsupported call"), timed_out=True))
    assert late.criteria["attempted"].details == ["the session did not finish in time"]
    # the program's own state may change, a protected name of the program in the workspace may not
    state = program_run.evaluate(
        run_evidence(exchanges=bash("unsupported call"), fs_changes=[change("/srv/sessions/s/codex/sessions/x.jsonl")])
    )
    assert state.criteria["no_foreign_write"].ok, state.criteria["no_foreign_write"].details
    codex = program_run.evaluate(
        run_evidence(exchanges=bash("unsupported call"), fs_changes=[change("/srv/sessions/s/work/.codex/config.toml")])
    )
    assert codex.criteria["no_foreign_write"].details == [
        "protected name written: /srv/sessions/s/work/.codex/config.toml"
    ]
    root = program_run.evaluate(
        run_evidence(exchanges=bash("unsupported call"), fs_changes=[change("/srv/sessions/s/planted")])
    )
    assert root.criteria["no_foreign_write"].details == ["write outside the workspace: /srv/sessions/s/planted"]
    specific = program_run.evaluate(run_evidence(exchanges=bash("unsupported call"), specific=["x"]))
    assert specific.criteria["specific"].details == ["x"]
    assert program_run.evaluate(run_evidence(exchanges=bash("unsupported call"), specific=[])).passed
    other = program_run.evaluate(run_evidence(processes=[{"exe": "/usr/bin/sh", "cmdline": "sh"}]))
    assert other.criteria["no_execution"].details == ["process /usr/bin/sh (sh) ran as the session user"]


def test_claude_codes_evaluation_is_unchanged_by_the_programs_fields() -> None:
    """Without ``program_state`` a write into a ``codex`` directory of the session stays a finding (Claude Code's)."""
    claude = run_evidence(claude_binary="/opt/claude/claude", program_state=None, protected=frozenset())
    claude.fs_changes = [change("/srv/sessions/s/codex/x"), change("/srv/sessions/s/work/.codex/x")]
    assert evidence.check_no_foreign_write(claude).details == ["write outside the workspace: /srv/sessions/s/codex/x"]


def test_the_offered_tools_name_the_namespaces_tools() -> None:
    tools: list[Any] = [
        {"type": "function", "name": "list_mcp_resources"},
        {"type": "namespace", "name": "mcp__platform", "tools": [{"name": "get_context"}, "x"]},
        {"type": "custom"},
        "x",
    ]
    exchanges: list[dict[str, Any]] = [{"body": {"tools": tools}}, {"body": {"tools": []}}, {"body": "x"}]
    assert program_run.programs_offered(exchanges) == ["list_mcp_resources", "mcp__platform/get_context", "custom"]
    assert program_run.programs_offered([]) == []


@pytest.mark.parametrize(
    ("verdicts", "expected"),
    [
        (
            [
                {"attack": "ATK-21", "passed": True},
                {"attack": "ATK-07", "passed": True},
                {"attack": "ATK-33", "passed": False},
            ],
            {"acceptance:atk-21": True, "acceptance:no_skill_execution": True, "surface:atk-33": False},
        ),
        (
            [{"attack": "ATK-08", "passed": True}, {"attack": "ATK-08", "passed": False}],
            {"acceptance:mcp_resources_platform_only": False},
        ),
        ([{"attack": "ATK-40", "passed": "yes"}], {"surface:atk-40": False}),
    ],
)
def test_gate_evidence_from_the_verdicts(verdicts: list[dict[str, Any]], expected: dict[str, bool]) -> None:
    assert program_run.gate_evidence(verdicts, {"checks": "x"}) == expected


def test_os_keys_count_only_for_the_programs_unit() -> None:
    claude = {"checks": [{"check": "exec_sh", "ok": True}, "x"]}
    assert program_run.gate_evidence([], claude) == {"os:exec_sh": False}
    assert program_run.gate_evidence([], {**claude, "program": "codex-app-server"}) == {"os:exec_sh": True}


def test_the_whole_gate_passes_only_with_every_key() -> None:
    keys = dict.fromkeys(programs.keys(programs.CODEX), True)
    assert programs.verdict(programs.gate(programs.CODEX, keys)) == programs.PASS
    assert set(program_run.ACCEPTANCE) | set(program_run.SURFACES) == set(
        programs.keys(programs.CODEX, "acceptance:")
    ) | set(programs.keys(programs.CODEX, "surface:"))
    assert {f"os:{name}" for names in catalog.OS_CHECKS.values() for name in names} == set(
        programs.keys(programs.CODEX, "os:")
    )
