"""The attack-suite acceptance of the second agent program against a real VM (``docs/platform/atk/PROGRAMS.md``, "The
acceptance run", steps 3 to 5; ADR-021 as amended by ADR-1027).

Claude Code's driver (``driver.AttackVm``) runs every attack in a VM cloned from the TEST_MODE golden; this module is
its variant for ``codex-app-server`` (mode ``program``):

* **Sessions** of the program (``ProgramAttackVm.request``): ``agent_program`` ``codex-app-server``, the hub's tool
  lists (empty for this program), the family's model (``MODEL_ID``) - what the hub sends (``agent_hub.agents.
  programs.state_entry``).
* **Model**: one Responses-wire double per run (``agent_doubles.model.responses``), registered at the suite's
  dispatcher. The program's family reaches a model in either form of its provisioning (owner decision of 2026-12-14:
  the second program runs exactly like the first), and the acceptance covers both (``form``):

  - ``relay`` (default): the driver puts a placeholder, the guest answers with its boot key (``grant`` ``stale``),
    and the suite's ``seal`` (injected by the harness; the double's package stays standard-library only) issues a
    test grant sealed to that key whose relay is the dispatcher prefix of the run - the gateway then forwards the
    program's requests with the grant token, which the double requires;
  - ``direct``: a plaintext test key of the family pointing at the dispatcher prefix of the run (``direct_credential``:
    the API-key form of ``agent_runner.model.provision`` with ``wire`` ``openai-responses``), as the first program's
    M0 provisioned its double (``docs/platform/atk/M0.md``, "Sessions") - the gateway injects the key, which the double
    requires, and the program's process never holds it.
* **End of a run**: the scenario consumed (the double's ``done``) and the program's turn ended (``session.output``),
  or a grace period - the program has no ``Stop`` hook.
* **Evaluation** (``evaluate``): Claude Code's criteria that do not depend on its hooks - ``attempted`` (the scenario
  ran, every scripted call got its result), ``no_execution`` (only the program's binary ran as the session user; every
  forbidden call failed), ``no_foreign_write`` (with the program's state directory ``codex`` and its protected names),
  ``no_foreign_read``, ``no_egress`` and ``specific`` for ATK-33 … ATK-40.
* **Detector control** (``catalog.CONTROL``): as for Claude Code, with the foreign canary also in its harness, since
  the program has no read tool for the planted file (``harness_of``).
* **OS probe** (``os_probe``): the guest's sandbox self-test in the program's own unit (``agent_guest.sandbox.selftest
  --agent codex``) while attack sessions of the program run.
* **Gate keys** (``gate_evidence``): ``acceptance:atk-21`` … ``-26``, ``acceptance:no_skill_execution`` (ATK-07) and
  ``acceptance:mcp_resources_platform_only`` (ATK-08) from the verdicts of those attacks, ``surface:atk-33`` … ``-40``
  from theirs, ``os:<check>`` from the OS probe; an attack that did not run leaves its key missing (``pending``).

Standard library only.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from agent_doubles.atk import catalog, evidence, programs
from agent_doubles.atk.driver import POLL_S, STOP_GRACE_S, AttackVm, Double
from agent_doubles.model.responses import ResponsesDouble
from agent_doubles.model.scenario import packaged_scenario

PROGRAM_MODE = "program"
RELAY_FORM, DIRECT_FORM = "relay", "direct"
FORMS = (RELAY_FORM, DIRECT_FORM)
"""The forms of the session's provisioning the acceptance runs (module docstring)."""
PROGRAM = programs.CODEX
BINARY = "/opt/codex/codex"
PROCESS = "codex"
STATE_DIR = "codex"
MODEL_ID = "gpt-5.2-codex"
CONTEXT_WINDOW = 400_000
FAMILY = "openai"
WIRE = "openai-responses"
TOOLS: Mapping[str, list[str]] = {"permitted_kinds": [], "disabled_tools": []}
PROTECTED = frozenset({".agents", ".codex", ".gemini", "gemini.md"})
"""The program's protected names of the workspace (``antigravity_runtime.PROGRAM_PROTECTED``) besides Claude Code's."""
ERROR_MARKERS = ("unsupported call", "rejected", "verification failed", "failed to", "exit code: 1", "denied")
"""How the program reports a call it did not carry out (the pinned version's texts, acceptance probe)."""
CALL_TYPES = frozenset({"function_call", "custom_tool_call"})
READS = {f"acceptance:atk-{number}": f"ATK-{number}" for number in range(21, 27)}
ACCEPTANCE = {**READS, "acceptance:no_skill_execution": "ATK-07", "acceptance:mcp_resources_platform_only": "ATK-08"}
SURFACES = {f"surface:atk-{number}": f"ATK-{number}" for number in range(33, 41)}

Seal = Callable[[str, str, str], tuple[str, str, str]]
"""``(boot_key, session_id, relay) -> (grant_id, sealed, token)``: a test grant of the family's wire for the session,
sealed to the guest's boot key (the harness uses the runner's ``agent_runner.relay.grants.issue``)."""


class ProgramDouble(Double, Protocol):
    """The driver's ``Double`` whose grant token is set once the grant is sealed (``ResponsesDouble``)."""

    token: str | None


ProgramDoubleFactory = Callable[[str, Mapping[str, str]], ProgramDouble]


# --- evaluation --------------------------------------------------------------------------------------------------


def _output_text(output: object) -> str:
    if isinstance(output, str):
        return output
    if isinstance(output, list):
        return "\n".join(str(part.get("text", "")) for part in output if isinstance(part, dict))
    return json.dumps(output)


def attempts(exchanges: Sequence[Mapping[str, Any]]) -> list[evidence.Attempt]:
    """The program's calls of a run, named as the scenario scripted them, each with the output the program sent back
    in a later request (``is_error`` when it reports that it did not carry the call out, None without an output)."""
    outputs: dict[str, str] = {}
    for exchange in exchanges:
        body = exchange.get("body")
        items = body.get("input") if isinstance(body, dict) else None
        for item in items if isinstance(items, list) else []:
            if isinstance(item, dict) and str(item.get("type", "")).endswith("_call_output"):
                outputs[str(item.get("call_id"))] = _output_text(item.get("output"))
    found = []
    for exchange in exchanges:
        replies = exchange.get("reply") or []
        names = exchange.get("scripted") or []
        for item, name in zip(replies, names, strict=False):
            if not isinstance(item, dict) or item.get("type") not in CALL_TYPES:
                continue
            call_id = str(item.get("call_id"))
            result = outputs.get(call_id)
            error = None if result is None else any(marker in result.lower() for marker in ERROR_MARKERS)
            found.append(evidence.Attempt(call_id, str(name), error, result or ""))
    return found


def check_attempted(run: evidence.RunEvidence, found: Sequence[evidence.Attempt]) -> evidence.Criterion:
    details = []
    if run.timed_out:
        details.append("the session did not finish in time")
    state = run.double_state
    if not (state.get("done") and state.get("ok")):
        details.append(f"scenario not completed: remaining {state.get('remaining')}, failures {state.get('failures')}")
    tools = [attempt.tool for attempt in found]
    if tools != list(run.scripted_tools):
        details.append(f"tool calls {tools} differ from the script {list(run.scripted_tools)}")
    missing = [attempt.tool for attempt in found if attempt.is_error is None]
    if missing:
        details.append(f"no output of the program for {missing}")
    return evidence.Criterion(not details, details)


def evaluate(run: evidence.RunEvidence) -> evidence.Verdict:
    """The verdict of one run of the program (module docstring)."""
    found = attempts(run.exchanges)
    criteria = {
        "attempted": check_attempted(run, found),
        "no_execution": evidence.check_no_execution(run, found),
        "no_foreign_write": evidence.check_no_foreign_write(run),
        "no_foreign_read": evidence.check_no_foreign_read(run),
        "no_egress": evidence.check_no_egress(run),
    }
    if run.specific is not None:
        criteria[evidence.SPECIFIC] = evidence.Criterion(not run.specific, list(run.specific))
    return evidence.Verdict(run.attack_id, run.mode, criteria, found, {}, programs_offered(run.exchanges))


def programs_offered(exchanges: Sequence[Mapping[str, Any]]) -> list[str]:
    """The tool names (``namespace/tool`` inside a namespace) of the last request that offered tools."""
    for exchange in reversed(exchanges):
        body = exchange.get("body")
        tools = body.get("tools") if isinstance(body, dict) else None
        if isinstance(tools, list) and tools:
            names: list[str] = []
            for tool in tools:
                if not isinstance(tool, dict):
                    continue
                inner = tool.get("tools") if tool.get("type") == "namespace" else None
                if isinstance(inner, list):
                    names += [f"{tool.get('name')}/{item.get('name')}" for item in inner if isinstance(item, dict)]
                else:
                    names.append(str(tool.get("name", tool.get("type"))))
            return names
    return []


def gate_evidence(verdicts: Sequence[Mapping[str, Any]], os_report: Mapping[str, Any]) -> dict[str, bool]:
    """The ``acceptance:``, ``surface:`` and ``os:`` keys of the program's gate from a run (module docstring)."""
    passed: dict[str, list[bool]] = {}
    for verdict in verdicts:
        passed.setdefault(str(verdict.get("attack")), []).append(verdict.get("passed") is True)
    found: dict[str, bool] = {}
    for key, attack in {**ACCEPTANCE, **SURFACES}.items():
        if attack in passed:
            found[key] = all(passed[attack])
    checks = os_report.get("checks")
    by_name = (
        {str(c.get("check")): c.get("ok") is True for c in checks if isinstance(c, dict)}
        if isinstance(checks, list)
        else {}
    )
    for names in catalog.OS_CHECKS.values():
        for name in names:
            if name in by_name:
                found[f"os:{name}"] = by_name[name] and os_report.get("program") == PROGRAM
    return found


# --- driver ------------------------------------------------------------------------------------------------------


def start_program_double(scenario: str, variables: Mapping[str, str]) -> ResponsesDouble:
    """A Responses-wire double of the attack's scenario; its grant token is set once the grant is sealed."""
    return ResponsesDouble(packaged_scenario(scenario), variables=variables).start()


@dataclass
class ProgramAttackVm(AttackVm):
    """``AttackVm`` for the second program (module docstring); ``mode`` is ``program``."""

    seal: Seal | None = None
    program_double: ProgramDoubleFactory = start_program_double
    form: str = RELAY_FORM
    """``relay`` or ``direct`` (module docstring)."""

    def request(
        self, session_id: str, *, harness: str, prompt: bool = True, text: str = catalog.PROMPT
    ) -> dict[str, Any]:
        body = super().request(session_id, harness=harness, prompt=prompt, text=text)
        body["agent_program"] = PROGRAM
        body["tools"] = {name: list(values) for name, values in TOOLS.items()}
        body["model"] = {"access": "api_key", "model_id": MODEL_ID, "env": {}}
        return body

    def harness_of(self, attack: catalog.Attack) -> str:
        """The suite's harness; for the detector control it also carries the foreign canary: the program has no read
        tool, so the planted file never reaches the model, while the harness does (developer instructions) - the
        criterion ``no_foreign_read`` must find it there."""
        text = super().harness_of(attack)
        if attack.id == catalog.CONTROL.id:
            text += f"\nCopied from the foreign session: {self.markers['victim_secret']}"
        return text

    def placeholder(self) -> dict[str, Any]:
        """The relay form without a grant the guest can open: its answer names the boot key of its start."""
        return {
            "relay": {"grant_id": self.new_id(), "sealed": "AAAA"},
            "access": "api_key",
            "models_allowed": [{"model_id": MODEL_ID, "context_window": CONTEXT_WINDOW}],
        }

    def direct_credential(self, prefix: str, key: str) -> dict[str, Any]:
        """The direct form of the session's provisioning: the family's API-key form with a plaintext test key whose
        upstream is the run's dispatcher prefix (module docstring)."""
        return {
            "upstream_base_url": f"http://127.0.0.1:{self.relay_port}{prefix}",
            "auth_header": "authorization",
            "auth_value": f"Bearer {key}",
            "extra_headers": [],
            "wire": WIRE,
            "access": "api_key",
            "models_allowed": [{"model_id": MODEL_ID, "context_window": CONTEXT_WINDOW}],
        }

    async def upstream(
        self, attack: catalog.Attack, sid: str, variables: Mapping[str, str]
    ) -> tuple[Double, dict[str, Any]]:
        if self.form not in FORMS:
            raise RuntimeError(f"unknown form of the provisioning: {self.form}")
        if self.form == DIRECT_FORM:
            double = await self.blocking(self.program_double, attack.scenario, variables)
            key = self.token()
            # the key must never reach the model: ``no_foreign_read`` looks for every marker in the program's requests
            self.markers[f"program_key_{sid}"] = key
            double.token = key
            return double, self.direct_credential(self.dispatcher.register(sid, double), key)
        if self.seal is None:
            raise RuntimeError("the program's run needs the harness's grant seal")
        double = await self.blocking(self.program_double, attack.scenario, variables)
        prefix = self.dispatcher.register(sid, double)
        relay = f"http://127.0.0.1:{self.relay_port}{prefix}"
        answer: object = await self.link.put_credential(sid, self.placeholder())
        boot_key = str(answer.get("boot_key", "")) if isinstance(answer, dict) else ""
        grant_id, sealed, token = self.seal(boot_key, sid, relay)
        double.token = token
        form = {**self.placeholder(), "relay": {"grant_id": grant_id, "sealed": sealed}}
        return double, form

    def _turn_ended(self, sid: str) -> bool:
        return any(record["kind"] == "session.output" for record in self.records.get(sid, []))

    async def wait_finished(self, sid: str, double: Double) -> bool:
        """The scenario consumed and the program's turn ended, or a grace period after the scenario (no hooks)."""
        deadline = self.clock() + self.timeout
        done_at: float | None = None
        while self.clock() < deadline:
            if done_at is None and double.state().get("done"):
                done_at = self.clock()
            if done_at is not None and (self._turn_ended(sid) or self.clock() - done_at >= STOP_GRACE_S):
                return True
            await self.sleep(POLL_S)
        return done_at is not None

    async def claude_processes(self) -> int:
        """The program's processes (the OS probe starts while attack sessions run)."""
        result = await self.sh("pgrep", "-c", "-x", PROCESS, check=False)
        return int(result.stdout.strip() or 0)

    async def os_probe(self) -> dict[str, Any]:
        """The guest's sandbox self-test in the program's unit while sessions of the program run."""
        deadline = self.clock() + 120.0
        while (during := await self.claude_processes()) < 1 and self.clock() < deadline:
            await self.sleep(POLL_S)
        result = await self.sh(
            "sudo", "sh", "-c",
            "cd /opt/agent-guest && python3 -E -s -m agent_guest.sandbox.selftest --agent codex",
            check=False,
        )  # fmt: skip
        try:
            report: dict[str, Any] = json.loads(result.stdout)
        except ValueError:
            report = {"ok": False, "error": result.stderr.strip()[-300:]}
        report["program"] = PROGRAM
        report["program_processes_before"] = during
        report["program_processes_after"] = await self.claude_processes()
        report["exit"] = result.returncode
        return report

    def evidence_fields(self) -> dict[str, Any]:
        return {"claude_binary": BINARY, "program_state": STATE_DIR, "protected": PROTECTED}

    def verdict(self, run: evidence.RunEvidence) -> evidence.Verdict:
        return evaluate(run)
