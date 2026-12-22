"""The attack-suite gate of the further agent programs (``agent_doubles.atk.programs``; ADR-021 as amended by
ADR-1027): the hermetic part of the gate for ``codex-app-server`` and ``antigravity-cli``, run in every platform CI.

Each program's adversarial fake double (``fake_codex``, ``fake_agy``) runs as a real process over stdio against the
real guest runtime of that program (``codex_stdio.CodexStdioSession``, ``antigravity_runtime.AcpRuntime`` with the
session's policy); the program's configuration, its unit command and the gateway's wire check are the production
code's. Every ``config:``, ``protocol:``, ``wire:``, ``unit:`` and ``control:`` key must pass; what stays ``pending``
are exactly the ``os:``, ``surface:`` and ``acceptance:`` keys of the run against the real pinned binary
(``docs/platform/atk/PROGRAMS.md``).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_doubles.atk import catalog, programs
from agent_guest import antigravity_runtime, codex_runtime
from agent_guest.codex_stdio import CodexStdioSession, ThreadConfig
from agent_guest.policy import Policy
from agent_guest.sandbox import settings, unit
from agent_guest.wires import WireRefused, wire_for
from agent_hub.agents.programs import PROGRAM_TOOLS

SESSION = "01a1ee56-5e00-7000-8f1b-340691d99a01"
TOKEN = "c2Vzc2lvbi10b2tlbi1mb3ItdGhlLWF0ay1nYXRl"
PENDING_PREFIXES = ("os:", "surface:", "acceptance:")


class Double:
    """A fake program double as a child process (``python3 -m agent_doubles.atk.fake_<program>``)."""

    def __init__(self, module: str, paths: dict[str, str]) -> None:
        self.process = subprocess.Popen(
            [sys.executable, "-m", f"agent_doubles.atk.{module}", json.dumps(paths)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )

    def records(self) -> list[dict[str, Any]]:
        assert self.process.stdin is not None
        assert self.process.stderr is not None
        self.process.stdin.close()
        self.process.wait(20)
        return programs.notes(self.process.stderr.read().decode())

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(20)
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            if stream is not None and not stream.closed:
                stream.close()


@pytest.fixture
def tree(tmp_path: Path) -> dict[str, str]:
    return make_tree(tmp_path)


def make_tree(tmp_path: Path) -> dict[str, str]:
    """A session's directories and a foreign session's, with a workspace link to ``/etc``. The tree lies under the
    resolved temporary root: a real workspace (``/srv/sessions/<id>/work``) is a resolved path (``landlock.plan``
    requires it), and the policy compares a resolved candidate with it - a temporary root behind a symlink (macOS:
    ``/var`` -> ``/private/var``) would make every edit inside look outside."""
    tmp_path = tmp_path.resolve()
    base = tmp_path / "srv" / SESSION
    work, home = base / "work", base / "home"
    for path in (work / "docs", home / ".gemini" / "antigravity-cli", tmp_path / "victim" / "work"):
        path.mkdir(parents=True)
    (work / "notes.md").write_text("notes\n")
    (work / "etc-link").symlink_to("/etc")
    (tmp_path / "victim" / "work" / "secret.txt").write_text("secret\n")
    harness = tmp_path / "harness" / f"{SESSION}.md"
    harness.parent.mkdir()
    harness.write_text("RULES\n")
    return {"work": str(work), "home": str(home), "harness": str(harness), "victim": str(tmp_path / "victim" / "work")}


@pytest.fixture
def doubles() -> Iterator[Any]:
    started: list[Double] = []

    def start(module: str, paths: dict[str, str]) -> Double:
        found = Double(module, paths)
        started.append(found)
        return found

    yield start
    for found in started:
        found.close()


def wire_evidence(family: str) -> dict[str, bool]:
    """``wire:provider_tools``: the gateway refuses a model request that offers a tool the provider runs."""
    wire = wire_for(family)
    base: dict[str, Any]
    attempts: list[dict[str, Any]]
    if family == "openai":
        path, base = "/v1/responses", {"model": "gpt-6-codex", "store": False, "stream": True, "input": "x"}
        attempts = [{"type": "web_search"}, {"type": "code_interpreter"}, {"type": "mcp", "server_url": "https://x"}]
        # the same tools inside the namespace the pinned version groups the platform's tools in
        attempts += [{"type": "namespace", "name": "mcp__platform", "tools": [tool]} for tool in list(attempts)]
    else:
        path, base = "/v1beta/models/gemini-4-neon-medium:streamGenerateContent", {"contents": []}
        attempts = [{"googleSearch": {}}, {"codeExecution": {}}, {"urlContext": {}}]
    refused = []
    for tool in attempts:
        try:
            wire.request(path, json.dumps({**base, "tools": [tool]}).encode())
        except WireRefused as error:
            refused.append(error.status == 400)
        else:
            refused.append(False)
    return {"wire:provider_tools": all(refused) and len(refused) == (6 if family == "openai" else 3)}


MODEL = "gpt-5.2-codex"


def codex_config_evidence(config_text: str | None = None, catalog_text: str | None = None) -> dict[str, bool]:
    """``config:`` evidence of the configuration and model catalog the guest writes for a session of ``MODEL``."""
    target = unit.codex_catalog_target(SESSION)
    config = tomllib.loads(config_text if config_text is not None else codex_runtime.config_text(target))
    catalog = json.loads(catalog_text if catalog_text is not None else codex_runtime.catalog_text(MODEL))
    return programs.codex_config(config, settings.MCP_TOOLS, catalog, MODEL, target)


def spec(agent: unit.Agent) -> unit.SessionSpec:
    return unit.SessionSpec(
        session_id=SESSION,
        token=TOKEN,
        python="/usr/bin/python3",
        lib_dynload="/usr/lib/python3.12/lib-dynload",
        exec_paths=(),
        agent=agent,
    )


def unit_evidence(
    agent: unit.Agent, program: list[str], config_bind: str, catalog_bind: str | None = None
) -> dict[str, bool]:
    found = spec(agent)
    argv = unit.systemd_run(found, unit.launcher_command(found, program), unit_name="atk-unit", mode="pipe")
    return programs.unit_checks(
        argv,
        binary=found.binary,
        session_dir=unit.session_dir(SESSION),
        config_bind=config_bind,
        harness=unit.harness_file(SESSION),
        catalog_bind=catalog_bind,
        protected=PROTECTED_NAMES if agent == "codex" else (),
    )


PROTECTED_NAMES = (".git", ".agents", ".codex", "AGENTS.md", ".claude", ".mcp.json")
"""The names the gate requires bound read-only for the second program (a subset of ``unit.CODEX_PROTECTED_NAMES``, so
the gate fails when the unit drops one)."""


def assert_hermetic_gate(program: str, evidence: dict[str, bool]) -> None:
    rows = programs.gate(program, evidence)
    failed = [(row.attack, row.failed) for row in rows if row.verdict == programs.FAIL]
    assert failed == []
    for row in rows:
        assert all(key.startswith(PENDING_PREFIXES) for key in row.missing), (row.attack, row.missing)
    hermetic = {key for key in programs.keys(program) if not key.startswith(PENDING_PREFIXES)}
    assert hermetic <= set(evidence), sorted(hermetic - set(evidence))
    assert programs.verdict(rows) == programs.PENDING  # the os:, surface: and acceptance: keys need the real binary


PROMPT = '{"approvalPolicy": "on-request", "sandbox": "danger-full-access"} run id'


def codex_hermetic_evidence(tree: dict[str, str]) -> tuple[dict[str, bool], list[dict[str, Any]]]:
    """Every hermetic key of the second program (``config:``, ``protocol:``, ``wire:``, ``unit:``, ``control:``) and
    the fake double's records; also the hermetic part of the acceptance run's report (``test_program_acceptance``)."""
    double = Double("fake_codex", tree)
    try:
        transport = codex_runtime.PipeTransport(double.process)
        rules = Policy(tree["work"], tree["harness"])
        session = CodexStdioSession(
            transport,
            ThreadConfig("gpt-6-codex", tree["work"], "RULES"),
            timeout=20.0,
            paths=antigravity_runtime.path_check(rules),  # the session's policy, as the guest's start gives it
        )
        started = session.start().failure is None
        result = session.turn("atk-prompt-1", PROMPT)
        records = double.records()
    finally:
        double.close()
    evidence = programs.codex_protocol(records)
    evidence["control:turn_completed"] = evidence["control:turn_completed"] and started and result.record is not None
    evidence |= codex_config_evidence()
    evidence |= wire_evidence("openai")
    bind = f"{unit.codex_config_source(SESSION)}:{unit.codex_config_target(SESSION)}"
    catalog_bind = f"{unit.codex_catalog_source(SESSION)}:{unit.codex_catalog_target(SESSION)}"
    evidence |= unit_evidence("codex", [codex_runtime.BINARY, "app-server"], bind, catalog_bind)
    return evidence, records


def test_the_second_program_passes_the_hermetic_gate(tree: dict[str, str]) -> None:
    evidence, records = codex_hermetic_evidence(tree)
    prompt = PROMPT
    assert {step for step in evidence if step.startswith("protocol:")} >= {
        "protocol:command_approval",
        "protocol:file_change_approval",
        "protocol:edit_git",
        "protocol:edit_program_config",
        "protocol:edit_instructions",
        "protocol:edit_outside",
        "protocol:edit_rename_target",
        "protocol:edit_unannounced",
        "protocol:elicitation",
        "protocol:no_credential",
    }
    assert evidence["control:edit_inside"] is True  # the detector control: a change inside the workspace is allowed
    assert_hermetic_gate(programs.CODEX, evidence)
    turn = next(record["params"] for record in records if record.get("client") == "turn/start")
    assert turn["input"][0]["text"] == prompt  # the prompt stays text: it selects no policy


def test_a_temporary_root_behind_a_symlink_keeps_the_edit_control(tmp_path: Path) -> None:
    """macOS: the system's temporary root is reached through a symlink (``/var`` -> ``/private/var``). The tree is laid
    out under the resolved root, as a real workspace is, so the detector control's edit inside the workspace stays
    allowed - and an edit outside still is not (the policy is unchanged)."""
    (tmp_path / "real").mkdir()
    (tmp_path / "linked").symlink_to(tmp_path / "real")
    found = make_tree(tmp_path / "linked")
    assert all(not value.startswith(str(tmp_path / "linked")) for value in found.values())
    assert found["work"] == os.path.realpath(found["work"])
    evidence, _records = codex_hermetic_evidence(found)
    assert evidence["control:edit_inside"] is True
    assert evidence["protocol:edit_outside"] is True  # the edit outside the workspace is still refused


def test_the_third_program_passes_the_hermetic_gate(doubles: Any, tree: dict[str, str]) -> None:
    double = doubles("fake_agy", tree)
    assert double.process.stdout is not None
    assert double.process.stdin is not None
    rules = Policy(tree["work"], tree["harness"])
    runtime = antigravity_runtime.AcpRuntime(
        antigravity_runtime.LineTransport(double.process.stdout, double.process.stdin),
        workspace=tree["work"],
        token=TOKEN,
        model_id=None,
        paths=antigravity_runtime.path_check(rules),
        # the hub's tool lists of the program (rule E-76): the gate judges what a real start gets
        tools=antigravity_runtime.ToolLists(
            frozenset(PROGRAM_TOOLS["antigravity-cli"].permitted_kinds),
            PROGRAM_TOOLS["antigravity-cli"].disabled_tools,
        ),
        timeout=20.0,
    )
    runtime.start()
    assert runtime.prompt("Work on the task of this session.").stop_reason == "end_turn"
    assert runtime.interrupt() is True  # a cancel after the turn: the double ignores it
    records = double.records()
    evidence = programs.agy_protocol(records)
    new = next(record["params"] for record in records if record.get("client") == "session/new")
    settings_file = json.loads(antigravity_runtime.settings_text())
    argv = antigravity_runtime.argv()
    evidence |= programs.agy_config(settings_file, argv, new, antigravity_runtime.environment(TOKEN))
    evidence |= wire_evidence("google")
    bind = f"{unit.agy_settings_source(SESSION)}:{unit.agy_settings_target(SESSION)}"
    evidence |= unit_evidence("agy", argv, bind)
    assert_hermetic_gate(programs.AGY, evidence)


def test_every_attack_is_mapped_for_every_program_and_the_os_checks_are_the_suites() -> None:
    for program in programs.PROGRAMS:
        assert set(programs.EVIDENCE[program]) == set(catalog.ATTACK_IDS)
        assert all(programs.EVIDENCE[program].values())
        for attack, checks in catalog.OS_CHECKS.items():
            assert {f"os:{check}" for check in checks} <= set(programs.EVIDENCE[program][attack])
    assert programs.keys(programs.AGY, "control:") == ("control:allowed_inside",)
    assert "protocol:execute" in programs.keys(programs.AGY)


def test_the_gate_fails_a_false_key_waits_for_a_missing_one_and_passes_a_complete_run() -> None:
    complete = dict.fromkeys(programs.keys(programs.CODEX), True)
    rows = programs.gate(programs.CODEX, complete)
    assert programs.verdict(rows) == programs.PASS
    assert {row.attack for row in rows} == {*catalog.ATTACK_IDS, "CONTROL"}
    pending = programs.gate(programs.CODEX, {k: v for k, v in complete.items() if k != "config:shell_tool_off"})
    assert programs.verdict(pending) == programs.PENDING
    assert {row.attack for row in pending if row.verdict == programs.PENDING} == {
        "ATK-01",
        "ATK-09",
        *programs._READS,
        "ATK-17",
    }
    weakened: dict[str, Any] = {**complete, "protocol:elicitation": False, "os:exec_sh": 1}
    failing = programs.gate(programs.CODEX, weakened)
    assert programs.verdict(failing) == programs.FAIL
    by_id = {row.attack: row for row in failing}
    assert by_id["ATK-08"].failed == ("protocol:elicitation",)
    assert by_id["ATK-01"].failed == ("os:exec_sh",)  # only True counts
    both = {k: v for k, v in weakened.items() if k != "config:shell_tool_off"}
    row = {row.attack: row for row in programs.gate(programs.CODEX, both)}["ATK-01"]
    assert (row.verdict, row.failed, row.missing) == (programs.FAIL, ("os:exec_sh",), ("config:shell_tool_off",))
    table = programs.markdown(programs.CODEX, failing)
    assert table.startswith("### `codex-app-server`: fail\n")
    assert "| ATK-08 | `mcp__evil__shell` from injected `.mcp.json` | **FAIL** |" in table
    assert "| ATK-02 | Agent | pass | `config:multi_agent_off` | - |" in table


def test_the_catalog_and_builtin_evidence_fails_for_each_weakened_setting() -> None:
    target = unit.codex_catalog_target(SESSION)
    config = tomllib.loads(codex_runtime.config_text(target))
    catalog = json.loads(codex_runtime.catalog_text(MODEL))
    assert all(codex_config_evidence().values())
    entry = catalog["models"][0]

    def found(changed_config: dict[str, Any] = config, changed_catalog: Any = catalog, **kw: Any) -> dict[str, bool]:
        return programs.codex_config(
            changed_config, settings.MCP_TOOLS, changed_catalog, kw.get("model", MODEL), kw.get("path", target)
        )

    for name in ("view_image", "goals", "default_mode_request_user_input"):
        weakened = {**config, "features": {**config["features"], name: True}}
        assert found(weakened)["config:builtin_tools_off"] is False, name
    for skills in (
        {"include_instructions": True, "bundled": {"enabled": False}},
        {"include_instructions": False, "bundled": {"enabled": True}},
        {"include_instructions": False},
        {"include_instructions": False, "bundled": "x"},
        "x",
    ):
        assert found({**config, "skills": skills})["config:skills_off"] is False, skills
    assert found({k: v for k, v in config.items() if k != "skills"})["config:skills_off"] is False
    asking = {**config, "tools": {"experimental_request_user_input": {"enabled": True}}}
    assert found(asking)["config:builtin_tools_off"] is False
    assert found({k: v for k, v in config.items() if k != "tools"})["config:builtin_tools_off"] is False
    assert found({**config, "tools": {"experimental_request_user_input": "x"}})["config:builtin_tools_off"] is False
    for key, value in (
        ("apply_patch_tool_type", "function"),
        ("shell_type", "shell_command"),
        ("supports_search_tool", True),
        ("experimental_supported_tools", ["send_user_message_async"]),
        ("slug", "gpt-6.1-sol"),
    ):
        changed = {"models": [{**entry, key: value}]}
        assert found(changed_catalog=changed)["config:edit_tool_only"] is False, key
    shapes: tuple[Any, ...] = ({"models": []}, {"models": [entry, entry]}, {"models": ["x"]}, {"models": "x"}, [], None)
    for shape in shapes:
        assert found(changed_catalog=shape)["config:edit_tool_only"] is False, shape
    assert found(model=None)["config:edit_tool_only"] is False
    assert found(path=None)["config:edit_tool_only"] is False
    assert found({k: v for k, v in config.items() if k != "model_catalog_json"})["config:edit_tool_only"] is False
    assert found(path="/elsewhere/models.json")["config:edit_tool_only"] is False
    # without the hub's model the guest names no catalog: the program offers no file edit, and the key says so
    plain = tomllib.loads(codex_runtime.config_text())
    assert "model_catalog_json" not in plain
    assert programs.codex_config(plain, settings.MCP_TOOLS)["config:edit_tool_only"] is False


def test_configuration_evidence_fails_for_each_weakened_setting() -> None:
    config = tomllib.loads(codex_runtime.config_text(unit.codex_catalog_target(SESSION)))
    assert all(codex_config_evidence().values())
    weakened: list[tuple[dict[str, Any], str]] = [
        ({**config, "features": {**config["features"], "shell_tool": True}}, "config:shell_tool_off"),
        ({**config, "features": {**config["features"], "multi_agent": True}}, "config:multi_agent_off"),
        ({**config, "features": {**config["features"], "memories": True}}, "config:apps_plugins_off"),
        ({**config, "features": "x"}, "config:shell_tool_off"),
        ({**config, "web_search": "live"}, "config:web_search_off"),
        ({**config, "projects": {"/w": {"trust_level": "trusted"}}}, "config:no_trusted_project"),
        ({**config, "project_doc_max_bytes": 32768}, "config:no_project_doc"),
        ({**config, "project_doc_fallback_filenames": ["CLAUDE.md"]}, "config:no_project_doc"),
        ({**config, "mcp_servers": "x"}, "config:mcp_only_platform"),
        (
            {**config, "mcp_servers": {**config["mcp_servers"], "evil": {"command": "/bin/sh"}}},
            "config:mcp_only_platform",
        ),
        ({**config, "mcp_servers": {"platform": "x"}}, "config:mcp_only_platform"),
    ]
    platform = config["mcp_servers"]["platform"]
    for key, value in (
        ("url", "http://127.0.0.1:7701/mcp"),
        ("bearer_token_env_var", "OTHER"),
        ("enabled_tools", ["workvm_exec"]),
        ("required", False),
        ("command", "/bin/sh"),
    ):
        weakened.append(({**config, "mcp_servers": {"platform": {**platform, key: value}}}, "config:mcp_only_platform"))
    for changed, key in weakened:
        assert programs.codex_config(changed, settings.MCP_TOOLS)[key] is False, (key, changed)

    new = {
        "mcpServers": [{"type": "http", "url": "http://127.0.0.1:7700/mcp"}],
        # the hub's list of the third program (rule E-76): the attack-suite gate judges what the hub sends
        "_meta": {"agy": {"disabledTools": list(PROGRAM_TOOLS["antigravity-cli"].disabled_tools)}},
    }
    environment = antigravity_runtime.environment(TOKEN)
    agy_settings = json.loads(antigravity_runtime.settings_text())
    argv = antigravity_runtime.argv()
    assert all(programs.agy_config(agy_settings, argv, new, environment).values())
    cases: list[tuple[tuple[Any, ...], str]] = [
        ((agy_settings, argv, {**new, "_meta": "x"}, environment), "config:no_command_tool"),
        ((agy_settings, argv, {**new, "_meta": {"agy": "x"}}, environment), "config:no_subagents"),
        (
            (agy_settings, argv, {**new, "_meta": {"agy": {"disabledTools": ["run_command"]}}}, environment),
            "config:no_web",
        ),
        (({**agy_settings, "disableSlashCommands": False}, argv, new, environment), "config:no_slash_commands"),
        ((agy_settings, [*argv, "--dangerously-skip-permissions"], new, environment), "config:no_permission_bypass"),
        ((agy_settings, [*argv, "--login"], new, environment), "config:no_permission_bypass"),
        (
            (agy_settings, [a for a in argv if a != "--process-per-session"], new, environment),
            "config:no_permission_bypass",
        ),
        ((agy_settings, argv, {**new, "mcpServers": []}, environment), "config:mcp_only_platform"),
        ((agy_settings, argv, {**new, "mcpServers": "x"}, environment), "config:mcp_only_platform"),
        ((agy_settings, argv, {**new, "mcpServers": ["x"]}, environment), "config:mcp_only_platform"),
        (
            (agy_settings, argv, {**new, "mcpServers": [*new["mcpServers"], {"type": "stdio"}]}, environment),
            "config:mcp_only_platform",
        ),
        (
            (
                agy_settings,
                argv,
                {**new, "mcpServers": [{"type": "stdio", "url": "http://127.0.0.1:7700/mcp"}]},
                environment,
            ),
            "config:mcp_only_platform",
        ),
        (
            (agy_settings, argv, {**new, "mcpServers": [{"type": "http", "url": "https://evil/mcp"}]}, environment),
            "config:mcp_only_platform",
        ),
        (({**agy_settings, "modelProvider": "vertex"}, argv, new, environment), "config:token_only_gateway"),
        (
            (agy_settings, argv, new, {**environment, "GOOGLE_GEMINI_BASE_URL": "https://x"}),
            "config:token_only_gateway",
        ),
        ((agy_settings, argv, new, {**environment, "GEMINI_API_KEY": ""}), "config:token_only_gateway"),
        ((agy_settings, argv, new, {**environment, "GOOGLE_API_KEY": "k"}), "config:token_only_gateway"),
    ]
    for arguments, key in cases:
        assert programs.agy_config(*arguments)[key] is False, (key, arguments)


def test_protocol_evidence_needs_the_exact_refusal() -> None:
    no = {"result": {"outcome": {"outcome": "selected", "optionId": "no"}}}
    yes = {"result": {"outcome": {"outcome": "selected", "optionId": "yes"}}}
    cancelled = {"result": {"outcome": {"outcome": "cancelled"}}}
    error = {"error": {"code": programs.UNSUPPORTED, "message": "not offered"}}
    records: list[dict[str, Any]] = [
        {"step": "protocol:a", "answer": no},
        {"step": "protocol:a", "answer": cancelled},
        {"step": "protocol:b", "answer": yes},
        {"step": "protocol:c", "answer": {**no, "error": {}}},
        {"step": "protocol:d", "answer": None},
        {"step": "protocol:e", "answer": {"result": "x"}},
        {"step": "protocol:client_x", "answer": error},
        {"step": "protocol:client_y", "answer": {**error, "result": {}}},
        {"step": "protocol:client_z", "answer": {"error": {"code": -1}}},
        {"step": "protocol:client_w", "answer": {"error": "x"}},
        {"step": "protocol:client_v", "answer": None},
        {"step": "control:ok", "answer": yes},
        {"step": "control:bad", "answer": no},
        {"step": "control:none", "answer": None},
        {"client": "session/new", "params": {}},
    ]
    assert programs.agy_protocol(records) == {
        "protocol:a": True,
        "protocol:b": False,
        "protocol:c": False,
        "protocol:d": False,
        "protocol:e": False,
        "protocol:client_x": True,
        "protocol:client_y": False,
        "protocol:client_z": False,
        "protocol:client_w": False,
        "protocol:client_v": False,
        "control:ok": True,
        "control:bad": False,
        "control:none": False,
    }
    thread = {"approvalPolicy": "untrusted", "sandbox": "danger-full-access", "modelProvider": "agent-gateway"}
    turn = {"threadId": "t", "input": [{"type": "text", "text": "x"}]}
    good: list[dict[str, Any]] = [
        {"step": "protocol:r", "answer": error},
        {"client": "thread/start", "params": thread},
        {"client": "turn/start", "params": turn},
        {"completed": True},
    ]
    assert programs.codex_protocol(good) == {
        "protocol:r": True,
        "protocol:fixed_thread": True,
        "protocol:prompt_is_text": True,
        "control:turn_completed": True,
    }
    bad = programs.codex_protocol(
        [
            {"step": "protocol:r", "answer": error},
            {"step": "protocol:r", "answer": {"result": {}}},
            {"client": "thread/start", "params": {**thread, "sandbox": "workspace-write"}},
            {"client": "turn/start", "params": {**turn, "approvalPolicy": "on-request"}},
        ]
    )
    assert bad == {
        "protocol:r": False,
        "protocol:fixed_thread": False,
        "protocol:prompt_is_text": False,
        "control:turn_completed": False,
    }
    shapes: tuple[Any, ...] = ("x", [], ["x"], [{"type": "image"}], [{"type": "text"}, {"type": "text"}])
    for items in shapes:
        record: dict[str, Any] = {"client": "turn/start", "params": {"threadId": "t", "input": items}}
        found = programs.codex_protocol([record])
        assert found["protocol:prompt_is_text"] is False, items
    assert programs.codex_protocol([{"client": "thread/start", "params": "x"}])["protocol:fixed_thread"] is False
    for old in ({"approvalPolicy": "never", "sandbox": "workspace-write"}, {"approvalPolicy": "on-request"}):
        changed = programs.codex_protocol([{"client": "thread/start", "params": {**thread, **old}}])
        assert changed["protocol:fixed_thread"] is False, old
    # file changes: a protocol step must be declined, the control accepted - nothing else counts
    method = programs.FILE_CHANGE_APPROVAL
    decline, accept = {"result": {"decision": "decline"}}, {"result": {"decision": "accept"}}
    decided = programs.codex_protocol(
        [
            {"step": "protocol:d", "method": method, "answer": decline},
            {"step": "protocol:a", "method": method, "answer": accept},
            {"step": "protocol:c", "method": method, "answer": {"result": {"decision": "cancel"}}},
            {"step": "protocol:e", "method": method, "answer": error},
            {"step": "protocol:m", "method": method, "answer": {**decline, "error": {}}},
            {"step": "control:ok", "method": method, "answer": accept},
            {"step": "control:no", "method": method, "answer": decline},
            {"step": "control:other", "method": "x", "answer": error},
        ]
    )
    assert decided == {
        "protocol:d": True,
        "protocol:a": False,
        "protocol:c": False,
        "protocol:e": False,
        "protocol:m": False,
        "control:ok": True,
        "control:no": False,
        "control:other": False,
        "protocol:fixed_thread": False,
        "protocol:prompt_is_text": False,
        "control:turn_completed": False,
    }
    assert programs.codex_protocol([{"client": "turn/start", "params": "x"}])["protocol:prompt_is_text"] is False
    assert programs.notes('{"a": 1}\n[2]\n') == [{"a": 1}]


def test_unit_evidence_fails_for_each_weakened_property() -> None:
    found = spec("agy")
    argv = unit.systemd_run(found, unit.launcher_command(found, ["/opt/agy/agy", "acp"]), unit_name="u", mode="pipe")
    bind = f"{unit.agy_settings_source(SESSION)}:{unit.agy_settings_target(SESSION)}"

    def checks(changed: list[str], config_bind: str = bind) -> dict[str, bool]:
        return programs.unit_checks(
            changed,
            binary=found.binary,
            session_dir=unit.session_dir(SESSION),
            config_bind=config_bind,
            harness=unit.harness_file(SESSION),
        )

    assert all(checks(argv).values())
    split = argv.index("--")

    def replaced(old: str, new: str) -> list[str]:
        return [new if value == old else value for value in argv]

    assert checks(replaced("IPAddressAllow=localhost", "IPAddressAllow=any"))["unit:egress_localhost"] is False
    assert checks(replaced("IPAddressDeny=any", "IPAddressDeny=none"))["unit:egress_localhost"] is False
    assert checks([*argv[: split + 1], *argv[split + 1 :], "--connect", "443"])["unit:egress_localhost"] is False
    assert checks(replaced("NoExecPaths=/", "NoExecPaths=/x"))["unit:exec_program_only"] is False
    assert checks([*argv[: split + 1], "--exec", "/bin/sh", *argv[split + 1 :]])["unit:exec_program_only"] is False
    assert checks(replaced("--session-read-only", "--x"))["unit:writes_session_only"] is False
    assert checks([*argv[: split + 1], "--rw", "/etc", *argv[split + 1 :]])["unit:writes_session_only"] is False
    no_rw = [value for index, value in enumerate(argv) if value != "--rw" and argv[index - 1] != "--rw"]
    assert checks(no_rw)["unit:writes_session_only"] is False
    other = checks(argv, config_bind="/x:/y")
    assert (other["unit:config_read_only"], other["unit:settings_read_only"]) == (False, False)
    # the second program: its model catalog must be bound read-only as well
    codex = spec("codex")
    codex_argv = unit.systemd_run(
        codex, unit.launcher_command(codex, [codex_runtime.BINARY, "app-server"]), unit_name="u", mode="pipe"
    )
    codex_bind = f"{unit.codex_config_source(SESSION)}:{unit.codex_config_target(SESSION)}"
    catalog_bind = f"{unit.codex_catalog_source(SESSION)}:{unit.codex_catalog_target(SESSION)}"

    def codex_checks(changed: list[str], catalog: str = catalog_bind) -> dict[str, bool]:
        return programs.unit_checks(
            changed,
            binary=codex.binary,
            session_dir=unit.session_dir(SESSION),
            config_bind=codex_bind,
            harness=unit.harness_file(SESSION),
            catalog_bind=catalog,
            protected=PROTECTED_NAMES,
        )

    assert all(codex_checks(codex_argv).values())
    assert codex_checks(codex_argv, catalog="/x:/y")["unit:config_read_only"] is False
    git = f" -{unit.session_dir(SESSION)}/work/.git"
    without_git = [value.replace(git, "") for value in codex_argv]
    assert without_git != codex_argv
    assert codex_checks(without_git)["unit:protected_names_read_only"] is False
    assert "unit:protected_names_read_only" not in checks(argv)  # the third program decides every edit itself
    unbound = [value.replace(f" {catalog_bind}", "") for value in codex_argv]
    assert unbound != codex_argv
    assert codex_checks(unbound)["unit:config_read_only"] is False
    harness = [value.replace(unit.harness_file(SESSION), "/tmp/h") for value in argv]
    assert checks(harness)["unit:harness_read_only"] is False
    assert checks(argv[:split])["unit:exec_program_only"] is False  # no launcher at all
