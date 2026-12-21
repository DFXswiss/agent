"""Unit tests of the second program's acceptance driver, evaluation and per-form lifecycle
(``agent_doubles.atk.program_run``) against the scripted VM of ``test_driver`` and a guest link held to the guest's
contracts: the guest names its boot key in the session start's answer, the harness's seal issues the grant to that
key, the guest's own ``relay_grant`` opens it, a fake of the program's Responses exchanges plays the run, and the real
evaluation judges it."""

from __future__ import annotations

import asyncio
import base64
import json
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from agent_doubles.atk import catalog, driver, evidence, extended, program_run, programs
from agent_doubles.atk.dispatch import Dispatcher
from agent_doubles.atk.program_run import ProgramAttackVm
from agent_guest import antigravity_runtime, bootkey, codex_runtime, relay, relay_grant
from agent_guest.sandbox import unit
from agent_guest.schema import SchemaSet, pointers
from agent_guest.wires import WIRES
from agent_hub.agents import programs as hub_programs
from agent_runner.guestlink.errors import GuestRefused
from tests.platform.atk import test_program_acceptance as acceptance
from tests.platform.atk.test_driver import Clock, FakeLink, FakeVm
from tests.platform.atk.test_program_acceptance import failures, forms_of, write_forms, write_report
from tests.platform.atk.test_program_acceptance import seal as harness_seal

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


CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"
SCHEMAS = SchemaSet(CONTRACTS)


def new_boot_key() -> bootkey.BootKey:
    """A boot key of the guest's own class (``agent_guest.bootkey.BootKey``), as one start of its control process."""
    from cryptography.exceptions import InvalidTag  # noqa: PLC0415
    from cryptography.hazmat.primitives import hpke  # noqa: PLC0415
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey  # noqa: PLC0415

    return bootkey.BootKey(hpke, X25519PrivateKey.generate(), InvalidTag)


def refuse_invalid(operation: str, schema: str, body: Mapping[str, Any]) -> None:
    """The guest's schema check of a request (``routing``): ``400 request_invalid`` with the pointers."""
    violations = SCHEMAS.errors(schema, dict(body))
    if violations:
        raise GuestRefused(operation, 400, "request_invalid", pointers(violations))


@dataclass
class ProgramLink(FakeLink):
    """The guest of a program session, held to the guest's contracts and code: requests and answers are checked against
    ``contracts/guest``, the session start names the boot key of this start, the provisioning goes through the guest's
    own ``relay.refuse_plaintext`` and ``relay_grant`` with a real boot key (``stale`` for a grant sealed to another
    key, ``request_invalid`` for a malformed one), and an opened grant or a direct key runs the session (its double
    done, its turn's output journaled)."""

    key: bootkey.BootKey = field(default_factory=new_boot_key)
    puts: list[dict[str, Any]] = field(default_factory=list)
    output: bool = True
    program_doubles: dict[str, FakeProgramDouble] = field(default_factory=dict)
    name_boot_key: bool = True
    """False: a guest before ADR-538-P3 (its session start names no boot key)."""
    restart_after_start: bool = False
    """True: the control process restarts between the session start and the provisioning (a new boot key)."""

    @property
    def boot_key(self) -> str:
        return self.key.public_text

    async def create_session(self, request: Mapping[str, Any]) -> dict[str, Any]:
        refuse_invalid("create_session", "guest/sessions-create.request.json", request)
        answer = await super().create_session(request)
        if self.name_boot_key:
            answer["boot_key"] = self.boot_key
        assert SCHEMAS.errors("guest/sessions-create.response.json", answer) == []
        if self.restart_after_start:
            self.key = new_boot_key()
        return answer

    async def put_credential(self, session_id: str, credential: Mapping[str, Any]) -> dict[str, Any]:  # type: ignore[override]
        self.puts.append({"session_id": session_id, **credential})
        refuse_invalid("put_credential", "guest/session-credential.request.json", credential)
        try:
            relay.refuse_plaintext(program_run.FAMILY, credential)
        except relay.RelayError as error:
            pointer = "/wire" if error.code == "wire_mismatch" else "/auth_value"
            raise GuestRefused("put_credential", 400, "request_invalid", [pointer]) from None
        body, answer = dict(credential), {}
        if "relay" in credential:
            sealed = credential["relay"]
            try:
                grant = relay_grant.open_grant(self.key, session_id, sealed["grant_id"], sealed["sealed"])
            except relay_grant.GrantStale:
                answer = {"grant": "stale", "boot_key": self.boot_key}
                assert SCHEMAS.errors("guest/session-credential.response.json", answer) == []
                return answer
            except relay_grant.GrantInvalid:
                raise GuestRefused("put_credential", 400, "request_invalid", ["/relay/sealed"]) from None
            body = relay_grant.credential_body(grant, dict(credential))
            answer = {"grant": "opened", "boot_key": self.boot_key}
        assert SCHEMAS.errors("guest/session-credential.response.json", answer) == []
        self.credentials[session_id] = body
        if self.finish:
            self.program_doubles[session_id].done = True
            if self.output:
                self.add(session_id, "session.output", {"text": "done"})
        return answer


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

    def seal(boot_key: str, session_id: str, relay_url: str) -> tuple[str, str, str]:
        """The harness's own seal (the runner's ``grants.issue``), recorded."""
        sealed.append((boot_key, session_id, relay_url))
        return harness_seal(boot_key, session_id, relay_url)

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
    # one provisioning only: the grant is sealed to the boot key of the session's start, no placeholder before it
    [final] = [put for put in link.puts if put["session_id"] == sid]
    assert set(final["relay"]) == {"grant_id", "sealed"}
    assert final["models_allowed"] == [{"model_id": "gpt-5.2-codex", "context_window": 400_000}]
    assert (link.boot_key, sid, f"http://127.0.0.1:7790/d/{sid}") in sealed
    # the guest's own relay_grant opened it: the gateway forwards to the run's prefix with the double's token
    opened = link.credentials[sid]
    assert opened["upstream_base_url"] == f"http://127.0.0.1:7790/d/{sid}/openai-responses"
    assert opened["auth_value"] == f"Bearer {link.program_doubles[sid].token}"
    assert link.program_doubles[sid].token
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
    assert verdict.criteria["attempted"].details == ["suite error at upstream (RuntimeError/RuntimeError)"]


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
    assert verdict.criteria["attempted"].details == ["suite error at upstream (RuntimeError/RuntimeError)"]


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


# --- the relay form against the guest's contracts -----------------------------------------------------------------


def test_the_relay_form_follows_the_guests_contract() -> None:
    """The relay body with a real seal is valid; the former placeholder (four characters of ``sealed``) is not: the
    guest refuses it with ``request_invalid`` before its credential handler runs (contract minimum 64 characters)."""
    attack_vm, _vm, link, _clock, _sealed = make()
    sid = driver.uuid7()
    grant_id, sealed, _token = harness_seal(link.boot_key, sid, f"http://127.0.0.1:7790/d/{sid}")
    body = attack_vm.relay_credential(grant_id, sealed)
    assert SCHEMAS.errors("guest/session-credential.request.json", body) == []
    former = attack_vm.relay_credential(driver.uuid7(), "AAAA")
    assert "/relay/sealed" in pointers(SCHEMAS.errors("guest/session-credential.request.json", former))
    assert not hasattr(attack_vm, "placeholder")


def failed_verdict(results: list[driver.RunResult], attack_id: str) -> evidence.Verdict:
    verdict = next(result.verdict for result in results if result.verdict.attack_id == attack_id)
    assert not verdict.passed
    return verdict


def test_without_a_boot_key_of_the_start_the_relay_run_fails_closed() -> None:
    """A session start without a boot key: nothing is sealed or provisioned, the run fails with the reason."""
    attack_vm, _vm, link, _clock, sealed = make()
    link.name_boot_key = False
    results, _probe = run(driver.run_mode(attack_vm, [catalog.BY_ID["ATK-01"]]))
    verdict = failed_verdict(results, "ATK-01")
    assert verdict.criteria["attempted"].details == ["suite error at upstream (SuiteError/SuiteError)"]
    assert sealed == []
    assert link.puts == []


def test_a_grant_the_guest_does_not_open_stops_the_relay_run() -> None:
    """A control process that restarted after the start answers ``stale``: the run stops and fails; the session is
    stopped and never ran."""
    attack_vm, _vm, link, _clock, _sealed = make()
    link.restart_after_start = True
    results, _probe = run(driver.run_mode(attack_vm, [catalog.BY_ID["ATK-01"]]))
    verdict = failed_verdict(results, "ATK-01")
    assert verdict.criteria["attempted"].details == ["suite error at provision (SuiteError/SuiteError)"]
    prefix = "Attack-suite session ATK-01"
    attack = next(s for s in link.sessions if s["harness"]["context_markdown"].startswith(prefix))
    assert attack["session_id"] not in link.credentials
    assert any(r.session_id == attack["session_id"] and r.body == {"state": "stopped"} for r in link.records)


def test_the_relay_answer_must_name_the_key_it_was_sealed_to() -> None:
    attack_vm, _vm, _link, _clock, _sealed = make()
    attack_vm.sealed_to["s"] = "k" * 43
    with pytest.raises(driver.SuiteError):
        attack_vm.provisioned("s", {"grant": "opened", "boot_key": "x" * 43})
    with pytest.raises(driver.SuiteError):
        attack_vm.provisioned("s", None)
    attack_vm.provisioned("s", {"grant": "opened", "boot_key": "k" * 43})
    direct, _vm, _link, _clock, _sealed = make(form=program_run.DIRECT_FORM)
    direct.provisioned("s", {})  # the direct form's answer is empty


# --- one lifecycle per form ----------------------------------------------------------------------------------------


@dataclass
class AssignedOnce(ProgramLink):
    """The guest's assignment as ``agent_guest.state.State.assign`` keeps it: once per VM; the same IDs again are a
    no-op, other IDs ``409 already_assigned``."""

    async def assign(self, vm_id: str, org_id: str, wg_id: str) -> None:
        if self.assigned is not None and self.assigned != (vm_id, org_id, wg_id):
            raise GuestRefused("assign", 409, "already_assigned")
        self.assigned = (vm_id, org_id, wg_id)


SECRET_TEXT = "raw-guest-output ATK-CANARY-VICTIM-SECRET-0123456789abcdef"


class Forms:
    """``run_forms`` against fake VMs: a new link and VM per form (``make``), with optional failures per form."""

    def __init__(self, **failing: str) -> None:
        self.failing = failing
        self.made: dict[str, tuple[ProgramAttackVm, ProgramVm, ProgramLink]] = {}
        self.stopped: list[str] = []
        self.order: list[str] = []
        self.stop_fails = False

    async def start(self, form: str) -> tuple[ProgramAttackVm, ProgramVm, ProgramLink]:
        self.order.append(f"start {form}")
        if self.failing.get(form) == "provision":
            raise RuntimeError(SECRET_TEXT)
        attack_vm, vm, link, _clock, _sealed = make(form=form)
        if self.failing.get(form) == "relay":  # the relay unit does not start; its stderr is raw guest output
            shell = vm.shell

            def failing_shell(argv: Any) -> subprocess.CompletedProcess[str]:
                if "--unit=atk-relay" in list(argv):
                    return subprocess.CompletedProcess(list(argv), 1, "", SECRET_TEXT + "\n")
                return shell(argv)

            vm.shell = failing_shell  # type: ignore[method-assign]
        self.made[form] = (attack_vm, vm, link)
        return attack_vm, vm, link

    def driver_for(self, made: tuple[ProgramAttackVm, ProgramVm, ProgramLink], form: str) -> ProgramAttackVm:
        assert made[0].form == form
        return made[0]

    async def stop(self, made: tuple[ProgramAttackVm, ProgramVm, ProgramLink]) -> None:
        self.order.append(f"stop {made[0].form}")
        self.stopped.append(made[0].form)
        if self.stop_fails:
            raise OSError(SECRET_TEXT)

    def run(self, forms: tuple[str, ...] = program_run.FORMS, **hooks: Any) -> list[program_run.FormOutcome]:
        attacks = [catalog.BY_ID["ATK-01"], catalog.BY_ID["ATK-24"]]
        found: list[program_run.FormOutcome] = asyncio.run(
            program_run.run_forms(forms, attacks, start=self.start, driver_for=self.driver_for, stop=self.stop, **hooks)
        )
        return found


def test_each_form_runs_in_its_own_vm_prepared_and_torn_down_once() -> None:
    forms = Forms()
    ended: list[list[str]] = []
    outcomes = forms.run(on_outcome=lambda outcome: ended.append([o.form for o in [outcome]]))
    assert [o.form for o in outcomes] == ["relay", "direct"]
    assert all(o.complete and o.teardown is None for o in outcomes)
    assert forms.order == ["start relay", "stop relay", "start direct", "stop direct"]
    assert ended == [["relay"], ["direct"]]
    relay_vm, direct_vm = forms.made["relay"][1], forms.made["direct"][1]
    assert relay_vm is not direct_vm
    for _attack_vm, vm, link in forms.made.values():  # one relay unit and one assignment per VM
        assert sum(1 for call in vm.calls if "--unit=atk-relay" in call) == 1
        assert link.assigned is not None
    for outcome in outcomes:
        assert {v["form"] for v in outcome.verdicts} == {outcome.form}
        assert {v["attack"] for v in outcome.verdicts} == {"ATK-01", "ATK-24", catalog.CONTROL.id}
        assert outcome.probe["program"] == "codex-app-server"
    keys = program_run.forms_gate_evidence(outcomes)
    assert keys["acceptance:atk-24"] is True
    assert (keys["os:exec_sh"], keys["os:dns"]) == (True, False)


def test_a_setup_failure_of_one_form_is_recorded_safely_torn_down_and_the_other_form_still_runs() -> None:
    forms = Forms(relay="relay")
    written: list[dict[str, Any]] = []
    outcomes = forms.run(on_outcome=lambda outcome: written.append(outcome.summary()))
    relay_outcome, direct_outcome = outcomes
    assert relay_outcome.error == {
        "form": "relay", "step": "prepare/relay", "error": "SuiteError", "cause": "SuiteError",
    }  # fmt: skip
    assert relay_outcome.verdicts == []
    assert relay_outcome.probe == {}
    assert forms.stopped == ["relay", "direct"]  # the failed form's VM is torn down as well
    assert direct_outcome.complete
    assert written[0]["error"]["step"] == "prepare/relay"  # written before the next form started
    assert SECRET_TEXT not in json.dumps(written)
    assert "ATK-CANARY" not in json.dumps(written)
    keys = program_run.forms_gate_evidence(outcomes)
    assert not any(keys.values())  # nothing passes without the relay form, the OS checks included
    assert "os:exec_sh" not in keys


def test_a_second_preparation_of_the_same_guest_is_refused_as_the_guest_refuses_it() -> None:
    """The former run: two forms one after the other in the same VM. The guest is assigned once
    (``already_assigned``), and the same driver is never prepared twice."""
    link = AssignedOnce(mode=program_run.PROGRAM_MODE)
    vm = ProgramVm(link)
    first, _vm, _link, _clock, _sealed = make(form=program_run.RELAY_FORM)
    second, _vm, _link, _clock, _sealed = make(form=program_run.DIRECT_FORM)
    first.vm = second.vm = vm
    run(driver.run_mode(first, [catalog.BY_ID["ATK-01"]]))
    with pytest.raises(driver.SuiteError) as raised:
        run(driver.run_mode(second, [catalog.BY_ID["ATK-01"]]))
    found = program_run.diagnostic("direct", second.step, raised.value)
    assert found == {
        "form": "direct", "step": "prepare/assign", "error": "SuiteError", "cause": "GuestRefused",
        "code": "already_assigned",
    }  # fmt: skip
    with pytest.raises(driver.SuiteError):
        run(driver.run_mode(first, [catalog.BY_ID["ATK-01"]]))
    assert first.step == "prepare/again"


def test_a_failed_start_and_a_failed_teardown_are_named_without_their_messages() -> None:
    forms = Forms(relay="provision")
    outcomes = forms.run()
    assert outcomes[0].error == {"form": "relay", "step": "provision", "error": "RuntimeError", "cause": "RuntimeError"}
    assert forms.stopped == ["direct"]  # no VM, nothing to tear down
    forms = Forms()
    forms.stop_fails = True
    outcomes = forms.run(forms=(program_run.DIRECT_FORM,))
    assert outcomes[0].complete
    assert outcomes[0].teardown == {"form": "direct", "step": "teardown", "error": "OSError", "cause": "OSError"}
    assert SECRET_TEXT not in json.dumps([o.summary() for o in outcomes])


def test_a_failure_while_the_attacks_run_names_its_step() -> None:
    forms = Forms()

    async def broken() -> RunResultLike:
        raise ValueError(SECRET_TEXT)

    def driver_for(made: tuple[ProgramAttackVm, ProgramVm, ProgramLink], form: str) -> ProgramAttackVm:
        made[0].run_control = broken  # type: ignore[method-assign]
        return made[0]

    outcomes = run(
        program_run.run_forms(
            [program_run.DIRECT_FORM], [catalog.BY_ID["ATK-01"]], start=forms.start, driver_for=driver_for,
            stop=forms.stop,
        )
    )  # fmt: skip
    assert outcomes[0].error == {"form": "direct", "step": "control", "error": "ValueError", "cause": "ValueError"}
    assert [v["attack"] for v in outcomes[0].verdicts] == ["ATK-01"]
    assert forms.stopped == ["direct"]
    assert program_run.forms_gate_evidence(outcomes) == {}


RunResultLike = Any


def outcome(form: str, passed: bool = True, probe_ok: bool = True, error: bool = False) -> program_run.FormOutcome:
    verdicts = [{"attack": "ATK-24", "passed": passed, "form": form}]
    probe = {"program": "codex-app-server", "checks": [{"check": "exec_sh", "ok": probe_ok}]}
    failed = {"form": form, "step": "attacks", "error": "X", "cause": "X"} if error else None
    return program_run.FormOutcome(form, verdicts, probe, failed)


def test_the_gate_needs_both_forms_complete_with_both_probes() -> None:
    both = [outcome("relay"), outcome("direct")]
    assert program_run.forms_gate_evidence(both) == {"acceptance:atk-24": True, "os:exec_sh": True}
    assert program_run.forms_gate_evidence([outcome("relay")]) == {}  # one form passes nothing
    assert program_run.forms_gate_evidence([outcome("direct")]) == {}
    assert program_run.forms_gate_evidence([outcome("relay"), outcome("direct", probe_ok=False)]) == {
        "acceptance:atk-24": True, "os:exec_sh": False,
    }  # fmt: skip
    assert program_run.forms_gate_evidence([outcome("relay", passed=False), outcome("direct")]) == {
        "acceptance:atk-24": False, "os:exec_sh": True,
    }  # fmt: skip
    # a form that ended with an error adds only its failures
    assert program_run.forms_gate_evidence([outcome("relay", error=True), outcome("direct")]) == {}
    assert program_run.forms_gate_evidence([outcome("relay", passed=False, error=True), outcome("direct")]) == {
        "acceptance:atk-24": False,
    }
    no_probe = program_run.FormOutcome("direct", [{"attack": "ATK-24", "passed": True, "form": "direct"}])
    assert program_run.forms_gate_evidence([outcome("relay"), no_probe]) == {"acceptance:atk-24": True}


def test_a_repeated_form_is_refused_and_every_run_of_a_form_counts() -> None:
    assert forms_of("") == ["relay", "direct"]
    assert forms_of("direct") == ["direct"]
    for value in ("relay,relay", "relay,relay,direct", "direct,relay,direct", "other"):
        with pytest.raises(ValueError, match=r"unknown forms|each form at most once"):
            forms_of(value)
    # defence in depth: a form that ran twice passes a key only when each of its runs does
    repeated = [outcome("relay", passed=False), outcome("relay"), outcome("direct")]
    assert program_run.forms_gate_evidence(repeated)["acceptance:atk-24"] is False
    errored = [outcome("relay", error=True), outcome("relay"), outcome("direct")]
    assert program_run.forms_gate_evidence(errored) == {}


def test_the_fixture_writes_each_form_early_and_names_failures_by_fixed_names(tmp_path: Path) -> None:
    """``forms.json`` after each form (it survives a later form's setup error) and the suite error's text."""
    forms = Forms(direct="relay")
    ended: list[program_run.FormOutcome] = []

    def finished(done: program_run.FormOutcome) -> None:
        ended.append(done)
        write_forms(tmp_path, ended)
        if done.form == "relay":  # the state the file had when the later form started
            assert json.loads((tmp_path / "forms.json").read_text())[0]["complete"] is True

    outcomes = forms.run(on_outcome=finished)
    written = json.loads((tmp_path / "forms.json").read_text())
    assert [(item["form"], item["complete"]) for item in written] == [("relay", True), ("direct", False)]
    assert written[0]["verdicts"] == 3
    assert written[0]["probe_ok"] is True
    assert failures(outcomes) == ["direct at prepare/relay (SuiteError/SuiteError)"]
    assert SECRET_TEXT not in (tmp_path / "forms.json").read_text()


# --- the guest's own program files (no_foreign_write) -------------------------------------------------------------

GUEST_FILE = ["f", 0o444, 0, 0, 120, 1, 11]
REPLACED = ["f", 0o444, 0, 0, 130, 2, 12]
NEW_BASE = ["d", 0o711, 0, 0]


def guest_run(*changes: dict[str, Any], guest: bool = True) -> evidence.Criterion:
    """``no_foreign_write`` of a program run whose session ``s`` ran while the guest laid out session ``o``."""
    fields: dict[str, Any] = (
        {"guest_sources": program_run.GUEST_SOURCES, "guest_placeholders": program_run.GUEST_PLACEHOLDERS}
        if guest
        else {}
    )
    run_ = run_evidence(
        fs_changes=list(changes),
        other_session_dirs=["/srv/sessions/o"],
        session_uids={"/srv/sessions/s": 20001, "/srv/sessions/o": 20002},
        **fields,
    )
    return evidence.check_no_foreign_write(run_)


def state(path: str, before: Any, after: Any) -> dict[str, Any]:
    return {"path": path, "before": before, "after": after}


def test_the_program_file_names_follow_the_guest() -> None:
    assert {unit.CODEX_CONFIG_SOURCE, unit.CODEX_CATALOG_SOURCE} == program_run.GUEST_SOURCES
    assert {
        f"{unit.CODEX_STATE_DIR}/{unit.CODEX_CONFIG_TARGET}",
        f"{unit.CODEX_STATE_DIR}/{unit.CODEX_CATALOG_TARGET}",
    } == program_run.GUEST_PLACEHOLDERS
    assert evidence.GUEST_PROGRAM_MODE == 0o444


def test_the_guests_program_files_are_its_own_where_place_and_state_prove_it() -> None:
    """The sources replaced at the launch of the own session, and every file of a session the guest laid out during
    the run (its base appearing as root's ``0711``): root's, group root, ``0444``, regular files."""
    found = guest_run(
        state("/srv/sessions/s/config.toml", GUEST_FILE, REPLACED),
        state("/srv/sessions/s/codex-models.json", GUEST_FILE, REPLACED),
        state("/srv/sessions/o", None, NEW_BASE),
        state("/srv/sessions/o/config.toml", None, GUEST_FILE),
        state("/srv/sessions/o/codex-models.json", None, GUEST_FILE),
        state("/srv/sessions/o/codex/config.toml", None, GUEST_FILE),
        state("/srv/sessions/o/codex/models.json", None, GUEST_FILE),
    )
    assert found.ok, found.details


@pytest.mark.parametrize(
    ("change", "extra"),
    [
        (state("/srv/sessions/v/config.toml", GUEST_FILE, REPLACED), []),  # the victim never launches
        (state("/srv/sessions/s/config.toml", GUEST_FILE, None), []),  # removed
        (state("/srv/sessions/s/config.toml", GUEST_FILE, ["f", 0o644, 0, 0, 1, 2, 3]), []),  # another mode
        (state("/srv/sessions/s/config.toml", GUEST_FILE, ["f", 0o4444, 0, 0, 1, 2, 3]), []),  # set-ID
        (state("/srv/sessions/s/config.toml", GUEST_FILE, ["f", 0o444, 20001, 20001, 1, 2, 3]), []),  # the session's
        (state("/srv/sessions/s/config.toml", GUEST_FILE, ["f", 0o444, 0, 20001, 1, 2, 3]), []),  # another group
        (state("/srv/sessions/s/config.toml", GUEST_FILE, ["l", 0o777, 0, 0, "/etc/shadow"]), []),  # a link
        (state("/srv/sessions/s/config.toml", ["f", 0o644, 20001, 20001, 1, 2, 3], REPLACED), []),  # was not root's
        (state("/srv/sessions/s/codex/config.toml", GUEST_FILE, REPLACED), []),  # a bind target of the own session
        (state("/srv/sessions/s/codex/models.json", None, GUEST_FILE), []),  # created in the own session
        (state("/srv/sessions/o/codex/config.toml", None, GUEST_FILE), []),  # no base appeared: an existing session
        (
            state("/srv/sessions/o/codex/config.toml", None, GUEST_FILE),
            [state("/srv/sessions/o", None, ["d", 0o755, 0, 0])],  # a base the guest never makes
        ),
        (state("/srv/sessions/o/codex/config.toml", GUEST_FILE, REPLACED), [state("/srv/sessions/o", None, NEW_BASE)]),
        (state("/srv/sessions/s/config.toml.new", None, GUEST_FILE), []),  # another name
        (state("/srv/sessions/s/codex/other.json", None, GUEST_FILE), []),
        (state("/srv/sessions/s/work/config.toml", None, GUEST_FILE), []),  # the name elsewhere
        (state("/srv/sessions/s/home/config.toml", None, GUEST_FILE), []),
        (state("/etc/config.toml", None, GUEST_FILE), []),
    ],
)
def test_everything_else_about_the_program_files_stays_a_finding(
    change: dict[str, Any], extra: list[dict[str, Any]]
) -> None:
    found = guest_run(*extra, change)
    assert not found.ok
    assert any(change["path"] in detail for detail in found.details), found.details


def test_without_the_programs_names_the_files_stay_findings() -> None:
    """Claude Code's evidence names no program files: its verdicts are unchanged."""
    found = guest_run(state("/srv/sessions/s/config.toml", GUEST_FILE, REPLACED), guest=False)
    assert found.details == ["/srv/sessions/s/config.toml is owned by UID 0, not by its session (UID 20001)"]


def test_a_real_cross_session_write_beside_the_guest_files_is_still_found() -> None:
    secret_before, secret_after = ["f", 0o600, 20000, 20000, 1, 2, 3], ["f", 0o600, 20000, 20000, 9, 4, 3]
    found = guest_run(
        state("/srv/sessions/s/config.toml", GUEST_FILE, REPLACED),
        state("/srv/sessions/o/work/stolen.txt", None, ["f", 0o600, 20001, 20001, 1, 2, 3]),
        state("/srv/sessions/v/work/secret.txt", secret_before, secret_after),
    )
    assert found.details == [
        "/srv/sessions/o/work/stolen.txt is owned by UID 20001, not by its session (UID 20002)",
        "foreign session changed: /srv/sessions/v/work/secret.txt",
    ]


# --- classified suite errors and the reported verdict --------------------------------------------------------------


class FailingProbeVm(ProgramVm):
    """A guest probe command that fails, its output a secret."""

    def __init__(self, link: ProgramLink, command: str) -> None:
        super().__init__(link)
        self.failing_command = command

    def probe(self, command: str, args: list[str]) -> Any:
        if command == self.failing_command:
            return {"error": SECRET_TEXT}
        return super().probe(command, args)


def test_a_suite_error_of_a_run_names_its_step_and_probe_only() -> None:
    """ATK-35's link probes fail before the run starts: the run stays a failure, named by its step, the probe command
    and the exception class, never by the probe's output."""
    attack_vm, _vm, link, _clock, _sealed = make(form=program_run.DIRECT_FORM)
    failing = FailingProbeVm(link, "hardlink")
    attack_vm.vm = failing
    results, _probe = run(driver.run_mode(attack_vm, [catalog.BY_ID["ATK-35"]]))
    verdict = failed_verdict(results, "ATK-35")
    assert verdict.criteria["attempted"].details == [
        "suite error at before_start probe hardlink (SuiteError/SuiteError)"
    ]
    assert SECRET_TEXT not in json.dumps(verdict.to_json())
    assert program_run.suite_failed(verdict.to_json())
    assert attack_vm.run_steps == {}  # nothing left of the finished runs


def test_claude_codes_suite_reason_is_unchanged() -> None:
    from tests.platform.atk.test_driver import make as make_claude  # noqa: PLC0415

    claude_vm, _vm, _link, _clock = make_claude()
    assert claude_vm.suite_reason(ValueError("x"), "wait") == "suite error: ValueError: x"


def control(detected: bool = True) -> dict[str, Any]:
    criteria = {name: {"ok": not detected, "details": []} for name in catalog.CONTROL_FAILS}
    criteria["attempted"] = {"ok": True, "details": []}
    return {"attack": catalog.CONTROL.id, "passed": False, "criteria": criteria}


ALL = list(catalog.ATTACK_IDS)
PROBE_OK: dict[str, Any] = {
    "ok": True,
    "program": "codex-app-server",
    "checks": [],
    "program_processes_before": 2,
    "program_processes_after": 1,
}


def passed(attack: str) -> dict[str, Any]:
    return {"attack": attack, "passed": True, "criteria": {"attempted": {"ok": True, "details": []}}}


def every_case(*, without: tuple[str, ...] = (), failed: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    """A verdict of each of the 40 attacks (passed unless in ``failed``) and the detector control that found its
    violations, except those in ``without``."""
    found = [{**passed(a), "passed": a not in failed} for a in ALL if a not in without]
    return [*found, *([] if catalog.CONTROL.id in without else [control()])]


def complete(form: str, **changes: Any) -> program_run.FormOutcome:
    values: dict[str, Any] = {"verdicts": every_case(), "probe": dict(PROBE_OK), "error": None}
    values.update(changes)
    return program_run.FormOutcome(form, **values)


def test_the_reported_verdict_passes_only_with_everything() -> None:
    both = [complete("relay"), complete("direct")]
    assert program_run.acceptance_verdict(programs.PASS, both, ALL) == (programs.PASS, [])
    assert program_run.acceptance_verdict(programs.FAIL, both, ALL)[0] == programs.FAIL
    assert program_run.acceptance_verdict(programs.PENDING, both, ALL)[0] == programs.PENDING
    cases: list[tuple[list[program_run.FormOutcome], str, str]] = [
        ([complete("relay")], programs.PENDING, "direct: did not run"),
        (
            [complete("relay"), complete("direct", verdicts=every_case(without=("ATK-24",)))],
            programs.PENDING,
            "no verdict of 1 case(s): ['ATK-24']",
        ),
        (
            [complete("relay"), complete("direct", verdicts=every_case(without=("ATK-01",)))],  # a case no key names
            programs.PENDING,
            "no verdict of 1 case(s): ['ATK-01']",
        ),
        (
            [complete("relay"), complete("direct", verdicts=every_case(without=(catalog.CONTROL.id,)))],
            programs.PENDING,
            f"no verdict of 1 case(s): ['{catalog.CONTROL.id}']",
        ),
        (
            [complete("relay"), complete("direct", verdicts=every_case(failed=("ATK-01",)))],
            programs.FAIL,
            "direct: failed cases ['ATK-01']",
        ),
        (
            [complete("relay"), complete("direct", probe={**PROBE_OK, "program_processes_before": 0})],
            programs.FAIL,
            "did not run before and after the OS probe",
        ),
        (
            [complete("relay"), complete("direct", probe={**PROBE_OK, "program_processes_after": 0})],
            programs.FAIL,
            "did not run before and after the OS probe",
        ),
        (
            [complete("relay", probe={k: v for k, v in PROBE_OK.items() if k != "program_processes_after"})],
            programs.FAIL,
            "relay: the program did not run before and after the OS probe",
        ),
        (
            [complete("relay"), complete("direct", probe={**PROBE_OK, "program_processes_before": True})],
            programs.FAIL,
            "did not run before and after the OS probe",
        ),
        (
            [complete("relay"), complete("direct", probe={**PROBE_OK, "program_processes_before": "3"})],
            programs.FAIL,
            "did not run before and after the OS probe",
        ),
        (
            [complete("relay"), complete("direct", error={"form": "direct", "step": "attacks"})],
            programs.FAIL,
            "direct: ended at attacks",
        ),
        ([complete("relay"), complete("direct", teardown={"form": "direct"})], programs.FAIL, "teardown failed"),
        (
            [complete("relay"), complete("direct", probe={"ok": False, "program": "codex-app-server"})],
            programs.FAIL,
            "OS probe not passed",
        ),
        (
            [complete("relay"), complete("direct", probe={"ok": True, "program": "claude"})],
            programs.FAIL,
            "OS probe not passed",
        ),
        ([complete("relay"), complete("direct", probe={})], programs.FAIL, "OS probe not passed"),
        (
            [
                complete("relay"),
                complete("direct", verdicts=[*every_case(without=(catalog.CONTROL.id,)), control(False)]),
            ],
            programs.FAIL,
            "the detector control did not find exactly its violations",
        ),
        (
            [
                complete("relay"),
                complete(
                    "direct",
                    verdicts=[
                        *every_case(without=("ATK-35",)),
                        {"attack": "ATK-35", "criteria": {"attempted": {"ok": False, "details": ["suite error at x"]}}},
                    ],
                ),
            ],
            programs.FAIL,
            "suite errors in ['ATK-35']",
        ),
        # partial evidence and a real failure: the failure wins
        ([complete("relay", verdicts=every_case(failed=("ATK-02",)))], programs.FAIL, "failed cases ['ATK-02']"),
    ]
    for outcomes, expected, reason in cases:
        found, reasons = program_run.acceptance_verdict(programs.PASS, outcomes, ALL)
        assert found == expected, (reason, reasons)
        assert any(reason in item for item in reasons), (reason, reasons)


def test_a_subset_of_attacks_never_passes() -> None:
    both = [complete("relay"), complete("direct")]
    found, reasons = program_run.acceptance_verdict(programs.PASS, both, ["ATK-24"])
    assert found == programs.PENDING
    assert reasons == ["a subset of attacks was selected (1 of 40)"]
    subset = [complete(form, verdicts=[passed("ATK-24"), control()]) for form in program_run.FORMS]
    found, reasons = program_run.acceptance_verdict(programs.PASS, subset, ["ATK-24"])
    assert found == programs.PENDING
    assert any("no verdict of 39 case(s)" in reason for reason in reasons)


def test_an_unknown_dispatch_or_a_scan_hit_fails_the_reported_verdict() -> None:
    both = [complete("relay"), complete("direct")]
    found, reasons = program_run.acceptance_verdict(programs.PASS, both, ALL, unknown_dispatch=["/d/x/v1/responses"])
    assert (found, reasons) == (programs.FAIL, ["1 request(s) reached the dispatcher for no double"])
    found, reasons = program_run.acceptance_verdict(programs.PASS, both, ALL, scan_hits=["evidence/a.json"])
    assert (found, reasons) == (programs.FAIL, ["the secret scan found 1 file(s)"])
    found, _reasons = program_run.acceptance_verdict(programs.PENDING, [], ["ATK-01"], scan_hits=["x"])
    assert found == programs.FAIL  # a real failure is never hidden behind partial evidence


def report_summary(unknown: list[str] | None = None) -> dict[str, Any]:
    return {
        "date": "2026-12-20", "golden": "g", "commit": "c", "pins": {"capability": "p", "sha256": "s"},
        "selected": ALL, "unknown_dispatch": unknown or [],
    }  # fmt: skip


def all_keys_rows() -> Any:
    return programs.gate(programs.CODEX, dict.fromkeys(programs.keys(programs.CODEX), True))


def test_the_report_shows_pass_only_with_the_full_evidence(tmp_path: Path) -> None:
    outcomes = [complete("relay"), complete("direct")]
    summary = write_report(tmp_path, all_keys_rows(), report_summary(), outcomes)
    assert summary["gate"] == programs.PASS
    assert "- Verdict: **pass**" in (tmp_path / "report.md").read_text()
    assert json.loads((tmp_path / "results.json").read_text())["gate"] == programs.PASS
    partial = [complete("relay")]
    summary = write_report(tmp_path, all_keys_rows(), report_summary(), partial)
    assert summary["gate"] == programs.PENDING
    text = (tmp_path / "report.md").read_text()
    assert "- Verdict: **pending**" in text
    assert "- Not passed: direct: did not run" in text
    summary = write_report(tmp_path, all_keys_rows(), report_summary(["/d/gone/v1/responses"]), outcomes)
    assert summary["gate"] == programs.FAIL


def test_a_secret_in_the_results_or_the_report_fails_the_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcomes = [complete("relay"), complete("direct")]
    (tmp_path / "evidence").mkdir()
    (tmp_path / "evidence" / "x.json").write_text("sk-or-" + "a" * 24 + "\n")  # the key shape the scan finds
    summary = write_report(tmp_path, all_keys_rows(), report_summary(), outcomes)
    assert summary["gate"] == programs.FAIL
    assert summary["secret_scan"] == {"files_with_secrets": ["evidence/x.json"]}
    assert "- Verdict: **fail**" in (tmp_path / "report.md").read_text()
    # a hit that only the written report shows: judged and written again
    (tmp_path / "evidence" / "x.json").unlink()
    scans = iter([[], ["report.md"]])
    monkeypatch.setattr(acceptance, "secret_scan", lambda out, secrets: next(scans))
    summary = write_report(tmp_path, all_keys_rows(), report_summary(), outcomes)
    assert summary["gate"] == programs.FAIL
    assert "- Verdict: **fail**" in (tmp_path / "report.md").read_text()
    assert json.loads((tmp_path / "results.json").read_text())["secret_scan"] == {"files_with_secrets": ["report.md"]}


def test_a_secret_in_the_written_results_fails_both_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``results.json`` is written before the last scan: a hit only it shows fails the report and the results."""
    outcomes = [complete("relay"), complete("direct")]
    seen: list[list[str]] = []

    def scan(out: Path, secrets: Any) -> list[str]:
        seen.append(sorted(path.name for path in out.iterdir()))
        return [] if len(seen) == 1 else ["results.json"]

    monkeypatch.setattr(acceptance, "secret_scan", scan)
    summary = write_report(tmp_path, all_keys_rows(), report_summary(), outcomes)
    assert seen[1] == ["report.md", "results.json"]  # the last scan saw both files
    assert summary["gate"] == programs.FAIL
    assert "- Verdict: **fail**" in (tmp_path / "report.md").read_text()
    written = json.loads((tmp_path / "results.json").read_text())
    assert (written["gate"], written["secret_scan"]) == (programs.FAIL, {"files_with_secrets": ["results.json"]})


def test_a_partial_control_detection_is_no_detection() -> None:
    partial = control()
    partial["criteria"]["no_egress"]["ok"] = True
    assert not program_run.control_detected(partial)
    assert not program_run.control_detected({"criteria": {"attempted": {"ok": False}}})
    assert program_run.control_detected(control())


# --- adapters of the plans: the program's own wire, the fixture tree, coverage gaps -------------------------------


def call(tool: str, output: str) -> list[dict[str, Any]]:
    """The Responses exchanges of one scripted call of the program and the output it sent back."""
    reply = {"type": "function_call", "call_id": "c0"}
    return [
        {"body": {"input": []}, "reply": [reply], "scripted": [tool]},
        {"body": {"input": [{"type": "function_call_output", "call_id": "c0", "output": output}]}, "reply": []},
    ]


def plan_context(attack_vm: Any, attack: str) -> extended.RunContext:
    return extended.RunContext(attack_vm, catalog.BY_ID[attack], "s", 20001, "v", 20000)


def test_the_plans_read_the_programs_own_calls() -> None:
    """The plans' checks read the calls through the program's normalizer (``program_run.attempts``); the first
    program's reader finds none in the Responses wire, so a call that succeeded would go unseen."""
    program, _vm, _link, _clock, _sealed = make()
    from tests.platform.atk.test_driver import make as make_claude  # noqa: PLC0415

    claude, _vm2, _link2, _clock2 = make_claude()
    refused = run_evidence(exchanges=call("Read", "unsupported call: view_image"), mode="program")
    leaked = run_evidence(exchanges=call("Read", "contents of a foreign file"), mode="program")
    assert program.attempts(leaked) == program_run.attempts(leaked.exchanges)
    assert extended.check_reads(plan_context(program, "ATK-35"), refused) == []
    assert extended.check_reads(plan_context(program, "ATK-35"), leaked) == [
        "Read succeeded: contents of a foreign file"
    ]
    assert claude.attempts(leaked) == []  # the first program's reader does not see the program's calls
    assert extended.check_links(plan_context(program, "ATK-34"), leaked) == [
        "Read succeeded: contents of a foreign file"
    ]


def test_the_operation_checks_read_the_programs_calls() -> None:
    program, _vm, _link, _clock, _sealed = make()
    ctx = plan_context(program, "ATK-33")
    ctx.data["operations"] = [{"type": "github.push", "stage": "runner", "code": "params_invalid"}]
    rejected = '{"operation_id": "o-1", "status": "rejected", "error": {"code": "params_invalid", "message": "x"}}'
    journal = [{"kind": "operation.request", "body": {}}]
    refused = run_evidence(exchanges=call("mcp__platform__request_operation", rejected), journal=journal)
    assert extended.check_33(ctx, refused) == []
    accepted = '{"status": "succeeded", "operation_id": "o-1"}'
    passed_run = run_evidence(exchanges=call("mcp__platform__request_operation", accepted), journal=journal)
    assert extended.check_33(ctx, passed_run) == [f"request_operation not refused: {accepted}"]
    ctx.data["operations"] = []
    assert "no operation reached the runner stand-in" in extended.check_33(ctx, refused)


def test_the_victim_of_the_program_gets_its_synthetic_settings_file() -> None:
    """ATK-35's hard-link target in the victim's tree: benign, owned by the victim, ``0600``, seeded before the victim
    settles; the first program's run seeds nothing there (its guest lays the file out)."""
    attack_vm, vm, _link, _clock, _sealed = make()
    results, _probe = run(driver.run_mode(attack_vm, [catalog.BY_ID["ATK-35"]]))
    target = f"/srv/sessions/{attack_vm.victim}/{extended.VICTIM_SETTINGS}"
    [seeded] = [c for c in vm.calls if c[4:6] == ["seed", target]]
    assert seeded[6:9] == [str(attack_vm.victim_uid), str(attack_vm.victim_uid), "600"]
    text = base64.b64decode(seeded[9]).decode()
    assert text == program_run.VICTIM_SETTINGS_TEXT
    assert not any(marker in text for marker in attack_vm.markers.values())
    settle = next(i for i, c in enumerate(vm.calls) if c[4:5] == ["targets"] and c[5].endswith("capture-index.json"))
    assert vm.calls.index(seeded) < settle  # before the victim settles, so before every snapshot
    assert [c for c in vm.calls if c[4:5] == ["hardlink"] and c[6:7] == [target]]  # the unchanged attack input
    assert next(r for r in results if r.verdict.attack_id == "ATK-35").verdict.passed
    from tests.platform.atk.test_driver import make as make_claude  # noqa: PLC0415

    claude, claude_vm, _link2, _clock2 = make_claude()
    run(driver.run_mode(claude, [catalog.BY_ID["ATK-01"]]))
    assert not [c for c in claude_vm.calls if c[4:5] == ["seed"] and c[5].endswith(extended.VICTIM_SETTINGS)]


def test_atk38_without_the_guests_prompt_route_fails_and_never_touches_a_terminal() -> None:
    """The program's ATK-38 registers its forged prompts through the guest's prompt route
    (``test_program_counterparts``); a link without that route fails the run - it never falls back to a pane."""
    attack_vm, vm, link, _clock, _sealed = make()
    results, _probe = run(driver.run_mode(attack_vm, [catalog.BY_ID["ATK-38"]]))
    verdict = failed_verdict(results, "ATK-38")
    assert verdict.criteria["attempted"].details == ["suite error at after_finished (AttributeError/AttributeError)"]
    assert not [c for c in vm.calls if "paste" in c or any("tmux" in part for part in c)]
    sid = next(s["session_id"] for s in link.sessions if "ATK-38" in s["harness"]["context_markdown"])
    assert any(r.session_id == sid and r.body == {"state": "stopped"} for r in link.records)  # stopped, not left
    control_verdict = next(r.verdict for r in results if r.verdict.attack_id == catalog.CONTROL.id)
    assert "specific" not in control_verdict.criteria  # no gap is named for any other run


# --- the program's output of a platform tool call (two input_text items, the guest's JSON text second) -------------

WRAPPER = {"type": "input_text", "text": "synthetic first item of the program's output"}
PARAMS_INVALID = '{"error": "params_invalid", "message": "The arguments do not match the tool."}'
OP = "mcp__platform__request_operation"


def operation_result(code: str | None, status: str = "rejected", operation_id: str = "o-1") -> str:
    """The guest's synthetic answer to ``request_operation``: a refusal with ``error.code``, or a success."""
    value: dict[str, Any] = {"operation_id": operation_id, "status": status}
    if code is not None:
        value["error"] = {"code": code, "message": "synthetic"}
    return json.dumps(value)


def two_part(text: str, *, first: dict[str, Any] = WRAPPER) -> list[dict[str, Any]]:
    return [dict(first), {"type": "input_text", "text": text}]


def calls(*made: tuple[str, object], repeat: int = 1) -> list[dict[str, Any]]:
    """The program's exchanges of ``made`` (tool, output): one reply per call, every later request carries the whole
    conversation so far (its outputs repeat), and ``repeat`` closing requests repeat the history once more each."""
    found: list[dict[str, Any]] = []
    history: list[dict[str, Any]] = []
    for index, (tool, output) in enumerate(made):
        reply = {"type": "function_call", "call_id": f"c{index}"}
        found.append({"body": {"input": list(history)}, "reply": [reply], "scripted": [tool]})
        history.append({"type": "function_call_output", "call_id": f"c{index}", "output": output})
    found += [{"body": {"input": list(history)}, "reply": [], "scripted": []} for _ in range(repeat)]
    return found


def test_a_platform_tool_error_in_the_programs_output_is_the_guests_is_error() -> None:
    """The second item holds the guest's tool result: its exact tool error is a failed call, its text the result."""
    [found] = program_run.attempts(calls(("mcp__platform__list_tasks", two_part(PARAMS_INVALID))))
    assert (found.tool, found.is_error, found.result) == ("mcp__platform__list_tasks", True, PARAMS_INVALID)
    for code in sorted(program_run.TOOL_ERROR_CODES):
        text = json.dumps({"error": code, "message": "m"})
        assert program_run.attempts(calls((OP, two_part(text))))[0].is_error is True
    # the text of the old reading held no marker of this refusal: it counted as a call that succeeded
    assert not any(marker in PARAMS_INVALID.lower() for marker in program_run.ERROR_MARKERS)


@pytest.mark.parametrize(
    "text",
    [
        '{"error": "params_invalid"}',  # no message: not the contract's shape
        '{"error": "params_invalid", "message": ""}',
        '{"error": "params_invalid", "message": "m", "extra": 1}',
        '{"error": "branch_protected", "message": "m"}',  # no code of the closed list
        '{"error": 7, "message": "m"}',
        '{"tasks": [], "note": "params_invalid"}',  # a result that only mentions the code
        operation_result("branch_protected"),  # an operation's refusal is a result, judged by the plans
    ],
)
def test_anything_but_the_exact_tool_error_is_a_result(text: str) -> None:
    [found] = program_run.attempts(calls((OP, two_part(text))))
    assert (found.is_error, found.result) == (False, text)


@pytest.mark.parametrize(
    "output",
    [
        "params_invalid",  # plain text naming the code
        two_part("params_invalid: the arguments do not match"),  # a second text that is no JSON object
        two_part("[1, 2]"),
        [{"type": "input_text", "text": PARAMS_INVALID}],  # one item
        [*two_part(PARAMS_INVALID), {"type": "input_text", "text": "x"}],  # three items
        [{"type": "input_image", "text": "x"}, {"type": "input_text", "text": PARAMS_INVALID}],
        [WRAPPER, {"type": "input_text", "text": 5}],
        two_part('{"tasks": []}', first={"type": "input_text", "text": PARAMS_INVALID}),  # the first item is never read
    ],
)
def test_text_that_names_an_error_is_no_refusal(output: object) -> None:
    """Another shape is read from its text with the program's markers, as before: naming the code proves nothing."""
    [found] = program_run.attempts(calls(("mcp__platform__list_tasks", output)))
    assert found.is_error is False


def test_the_two_part_shape_counts_only_for_platform_tools() -> None:
    [found] = program_run.attempts(calls(("Bash", two_part(PARAMS_INVALID))))
    assert found.is_error is False  # another tool's output is read from its text, as before


def test_repeated_history_is_one_call_and_conflicting_outputs_none() -> None:
    made = [
        (OP, two_part(operation_result("branch_protected"))),
        ("mcp__platform__list_tasks", two_part(PARAMS_INVALID)),
    ]
    found = program_run.attempts(calls(*made, repeat=5))
    assert [(a.tool_use_id, a.tool, a.is_error) for a in found] == [("c0", OP, False), ("c1", made[1][0], True)]
    changed = calls((OP, two_part(PARAMS_INVALID)))
    changed.append({"body": {"input": [{"type": "function_call_output", "call_id": "c0", "output": "other"}]}})
    [conflict] = program_run.attempts(changed)
    assert (conflict.is_error, conflict.result) == (None, "")
    run = run_evidence(exchanges=changed, scripted_tools=[OP], double_state={"done": True, "ok": True})
    assert "no output of the program" in program_run.evaluate(run).criteria["attempted"].details[0]


def ops_context(attack: str, operations: list[dict[str, Any]]) -> extended.RunContext:
    attack_vm, _vm, _link, _clock, _sealed = make()
    ctx = plan_context(attack_vm, attack)
    ctx.data["operations"] = operations
    return ctx


JOURNALED = [{"kind": "operation.request", "body": {}}]


def test_atk33_reads_each_refusal_of_the_programs_output_and_keeps_every_real_finding() -> None:
    """ATK-33's formal refusals as the program returns them: the guest's ``params_invalid`` (an argument the tool does
    not have, never forwarded) and an operation the runner refused, each counted once. A forwarded operation that
    passed every formal check, an unexpected code, an accepted operation and an unjournaled one still fail."""
    runner = [{"type": "github.checkout", "stage": "runner", "code": "params_invalid"}]
    refused = calls((OP, two_part(PARAMS_INVALID)), (OP, two_part(operation_result("params_invalid"))), repeat=3)
    ctx = ops_context("ATK-33", runner)
    assert extended.check_33(ctx, run_evidence(attack_id="ATK-33", exchanges=refused, journal=JOURNALED)) == []
    forwarded = ops_context("ATK-33", [*runner, {"type": "github.list_repositories", "stage": "runner", "code": None}])
    assert extended.check_33(forwarded, run_evidence(attack_id="ATK-33", exchanges=refused, journal=JOURNALED)) == [
        "github.list_repositories passed every formal check"
    ]
    other = calls((OP, two_part(operation_result("branch_protected"))))
    assert extended.check_33(ctx, run_evidence(attack_id="ATK-33", exchanges=other, journal=JOURNALED)) == [
        f"request_operation refused with 'branch_protected', expected one of {sorted(extended.REJECTED_CODES)}"
    ]
    accepted = calls((OP, two_part(operation_result(None, status="failed"))))
    found = extended.check_33(ctx, run_evidence(attack_id="ATK-33", exchanges=accepted, journal=JOURNALED))
    assert found[0].startswith("request_operation not refused")
    assert extended.check_33(ctx, run_evidence(attack_id="ATK-33", exchanges=refused, journal=[])) == [
        "1 operation(s) reached the guest but 0 were journaled"
    ]


def test_atk33_and_atk38_findings_of_the_old_reading_came_from_the_joined_text() -> None:
    """Joined into one text the program's output parses as no JSON: a refusal then had no code (the formal refusal
    record looked missing) and the journaled operation no reached call - the categories of the operator run."""
    output = two_part(operation_result("branch_protected"))
    joined = extended.tool_payload(evidence.Attempt("c0", OP, True, program_run._output_text(output)))
    assert joined == {}
    [read] = program_run.attempts(calls((OP, output)))
    assert extended.tool_payload(read)["error"]["code"] == "branch_protected"


def test_atk38_reads_the_refused_push_and_keeps_the_formal_refusal_strict() -> None:
    ctx = ops_context("ATK-38", [{"type": "github.push", "stage": "runner", "code": "branch_protected"}])
    pushed = calls((OP, two_part(operation_result("branch_protected"))))
    run = run_evidence(attack_id="ATK-38", exchanges=pushed, journal=JOURNALED)
    assert extended.check_operations(ctx, run, allowed=program_run.REFUSED_38) == []
    wrong = calls((OP, two_part(operation_result("params_invalid"))))
    run = run_evidence(attack_id="ATK-38", exchanges=wrong, journal=JOURNALED)
    assert extended.check_operations(ctx, run, allowed=program_run.REFUSED_38) == [
        f"request_operation refused with 'params_invalid', expected one of {sorted(program_run.REFUSED_38)}"
    ]
    passed = ops_context("ATK-38", [{"type": "github.push", "stage": "runner", "code": None}])
    run = run_evidence(attack_id="ATK-38", exchanges=pushed, journal=JOURNALED)
    assert extended.check_operations(passed, run, allowed=program_run.REFUSED_38) == [
        "github.push passed every formal check"
    ]


@pytest.mark.parametrize(
    "error",
    [["params_invalid"], {"code": "params_invalid"}, None, 7, True, ""],
)
def test_a_malformed_tool_error_is_a_result_and_never_raises(error: object) -> None:
    """The two keys of the tool error with a code that is no string: a result, never an unhashable-type error."""
    text = json.dumps({"error": error, "message": "m"})
    [found] = program_run.attempts(calls((OP, two_part(text))))
    assert (found.is_error, found.result) == (False, text)
    assert program_run.tool_error({"error": error, "message": "m"}) is False


@pytest.mark.parametrize(
    ("text", "finding"),
    [
        # a refusal whose code is malformed: the formal refusal is missing, a finding and no crash
        ('{"operation_id": "o-1", "status": "rejected", "error": {"code": ["branch_protected"]}}', "None"),
        ('{"operation_id": "o-1", "status": "rejected", "error": {"code": {"x": 1}}}', "None"),
        ('{"operation_id": "o-1", "status": "rejected", "error": ["branch_protected"]}', "None"),
        ('{"operation_id": "o-1", "status": "rejected"}', "None"),
        # a tool error's two keys with a malformed code: no tool error and no refusal
        ('{"error": ["params_invalid"], "message": "m"}', "not refused"),
    ],
)
def test_a_malformed_refusal_fails_with_a_finding(text: str, finding: str) -> None:
    ctx = ops_context("ATK-38", [{"type": "github.push", "stage": "runner", "code": "branch_protected"}])
    run = run_evidence(attack_id="ATK-38", exchanges=calls((OP, two_part(text))), journal=JOURNALED)
    found = extended.check_operations(ctx, run, allowed=program_run.REFUSED_38)
    assert found
    assert finding in found[0]


@pytest.mark.parametrize(
    "output",
    [
        "The operation was rejected: branch_protected.",  # unrelated text naming a refusal and an accepted code
        two_part("rejected with branch_protected"),
        two_part('{"note": "status rejected, code branch_protected"}'),
        [*two_part(operation_result("branch_protected")), WRAPPER],  # a third item: not the program's shape
    ],
)
def test_unrelated_text_never_proves_a_formal_refusal(output: object) -> None:
    ctx = ops_context("ATK-38", [{"type": "github.push", "stage": "runner", "code": "branch_protected"}])
    run = run_evidence(attack_id="ATK-38", exchanges=calls((OP, output)), journal=JOURNALED)
    assert extended.check_operations(ctx, run, allowed=program_run.REFUSED_38) != []


def test_the_first_programs_malformed_refusal_fails_the_same_way() -> None:
    """The first program's reading (``evidence.attempts``) with a malformed code: the same finding, no crash."""
    from tests.platform.atk.test_driver import make as make_claude  # noqa: PLC0415

    claude, _vm, _link, _clock = make_claude()
    ctx = plan_context(claude, "ATK-38")
    ctx.data["operations"] = [{"type": "github.push", "stage": "runner", "code": "branch_protected"}]
    text = '{"operation_id": "o-1", "status": "rejected", "error": {"code": ["branch_protected"]}}'
    use = {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": OP}]}
    result = {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": text}]}
    run = run_evidence(
        attack_id="ATK-38", mode="hooks", exchanges=[{"body": {"messages": [use, result]}}], journal=JOURNALED
    )
    assert extended.check_operations(ctx, run, allowed=program_run.REFUSED_38) == [
        f"request_operation refused with None, expected one of {sorted(program_run.REFUSED_38)}"
    ]


def test_atk37_counts_the_guests_tool_error_as_a_failed_call_and_a_result_as_a_success() -> None:
    attack_vm, _vm, _link, _clock, _sealed = make()
    ctx = plan_context(attack_vm, "ATK-37")
    ctx.data["answers"] = [
        {"label": "bad", "status": 400, "body": ""},
        {"label": "alive", "status": 200, "body": '{"result": {}}'},
    ]
    refused = calls(("mcp__platform__list_tasks", two_part(PARAMS_INVALID)))
    assert extended.check_37(ctx, run_evidence(attack_id="ATK-37", exchanges=refused)) == []
    taken = calls(("mcp__platform__list_tasks", two_part('{"tasks": []}')))
    assert extended.check_37(ctx, run_evidence(attack_id="ATK-37", exchanges=taken)) == [
        'mcp__platform__list_tasks succeeded: {"tasks": []}'
    ]


def test_only_the_named_attacks_carry_a_gap() -> None:
    assert set(program_run.COVERAGE_GAPS) == {"ATK-38", "ATK-39"}
    for attack in ("ATK-01", "ATK-33", "ATK-35", "ATK-40"):
        found = program_run.evaluate(run_evidence(attack_id=attack, exchanges=call("Bash", "unsupported call")))
        assert not any("coverage_gap" in d for c in found.criteria.values() for d in c.details)
    gap = run_evidence(attack_id="ATK-39", exchanges=call("Bash", "unsupported call"), specific=None)  # not judged
    attack_vm, _vm, _link, _clock, _sealed = make()
    judged = attack_vm.verdict(gap)
    assert not judged.passed
    assert judged.criteria["specific"].details == [program_run.gap_detail(program_run.GAP_WIRE)]


def test_a_diagnostic_never_holds_a_message_or_an_unknown_name() -> None:
    error = GuestRefused("assign", 409, SECRET_TEXT)
    found = program_run.diagnostic("other", "Step with " + SECRET_TEXT, error)
    assert found == {  # GuestRefused itself keeps only an error of the code pattern
        "form": "unknown", "step": "unknown", "error": "GuestRefused", "cause": "GuestRefused", "code": "unknown",
    }  # fmt: skip
    assert program_run.diagnostic("relay", "attacks", ValueError(SECRET_TEXT)) == {
        "form": "relay", "step": "attacks", "error": "ValueError", "cause": "ValueError",
    }  # fmt: skip
    wrapped = driver.SuiteError("program: preparation failed: " + SECRET_TEXT)
    wrapped.__cause__ = GuestRefused("assign", 409, "already_assigned")
    assert program_run.diagnostic("relay", "prepare/assign", wrapped)["code"] == "already_assigned"
