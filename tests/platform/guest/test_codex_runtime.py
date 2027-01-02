"""Hermetic tests of the trusted Codex process primitives (no app-server or provider); carried over from #431 by
joshuakrueger-dfx."""

from __future__ import annotations

import io
import json
import os
import subprocess
import tomllib
from pathlib import Path
from typing import Any, cast

import pytest

from agent_guest import codex_runtime, profiles
from agent_guest.sandbox import settings


class FakeChild:
    def __init__(self, stdin: Any, stdout: Any) -> None:
        self.stdin = stdin
        self.stdout = stdout

    def poll(self) -> int | None:
        return None


def test_fixed_configuration_has_no_credential_or_mutable_provider() -> None:
    text = codex_runtime.config_text()
    assert text.startswith('model_provider = "agent-gateway"\n')
    # ADR-1027: the gateway's Responses wire, whose only upstream is the central model relay; the session token alone
    assert 'base_url = "http://127.0.0.1:7700/model/openai/v1"' in text
    assert 'env_key = "PLATFORM_SESSION_TOKEN"' in text
    assert "requires_openai_auth = false" in text
    assert "supports_websockets = false" in text
    assert 'persistence = "none"' in text
    assert "test-" not in text


def test_the_tokens_of_an_earlier_compaction_are_a_number_of_the_configuration() -> None:
    """ADR-5798: the pinned program refuses a configuration whose value is a text; without them the key is absent, so
    the program compacts as before."""
    assert "model_auto_compact_token_limit" not in codex_runtime.config_text()
    config = tomllib.loads(codex_runtime.config_text(compact_tokens=150_000))
    assert config["model_auto_compact_token_limit"] == 150_000
    config.pop("model_auto_compact_token_limit")
    assert config == tomllib.loads(codex_runtime.config_text())


def test_the_program_gets_the_platform_tools_as_claude_code_and_nothing_else() -> None:
    config = tomllib.loads(codex_runtime.config_text())
    # the same server as Claude Code's (images/mcp.json): streamable HTTP on the guest, the session token as bearer
    mcp = json.loads((Path(__file__).parents[3] / "images" / "mcp.json").read_text(encoding="utf-8"))
    claude = mcp["mcpServers"][settings.MCP_SERVER]
    assert config["mcp_servers"] == {
        "platform": {
            "url": claude["url"],
            "bearer_token_env_var": "PLATFORM_SESSION_TOKEN",
            "required": True,
            "startup_timeout_sec": 30,
            "default_tools_approval_mode": "approve",
            "enabled_tools": list(settings.MCP_TOOLS),
        }
    }
    assert claude["headers"] == {"Authorization": "Bearer ${PLATFORM_SESSION_TOKEN}"}
    # the same allow-list as the managed settings' mcp__platform__* rules
    allowed = {rule for rule in settings.build_settings()["permissions"]["allow"] if rule.startswith("mcp__platform__")}
    assert allowed == {f"mcp__platform__{tool}" for tool in config["mcp_servers"]["platform"]["enabled_tools"]}
    # layer 1 of ADR-008 (ADR-021): no command execution, no web, no subagents, apps, plugins or memories, no update
    assert config["web_search"] == "disabled"
    assert config["check_for_update_on_startup"] is False
    assert config["features"] == dict.fromkeys(codex_runtime.DISABLED_FEATURES, False)
    assert {"shell_tool", "multi_agent"} <= set(codex_runtime.DISABLED_FEATURES)
    assert "projects" not in config  # no trusted project: a workspace's own .codex/config.toml is never loaded
    assert (config["project_doc_max_bytes"], config["project_doc_fallback_filenames"]) == (0, [])  # no AGENTS.md
    # ADR-1027 amendment of 2026-12-13: the built-in tools beyond the contract are off as well
    assert {"view_image", "goals", "default_mode_request_user_input"} <= set(codex_runtime.DISABLED_FEATURES)
    # Review 2 of #1072: the image generation, a stable feature on by default in 0.166.0, writes raw base64 pictures
    assert config["features"]["image_generation"] is False
    assert config["tools"] == {"experimental_request_user_input": {"enabled": False}}
    assert config["skills"] == {"include_instructions": False, "bundled": {"enabled": False}}  # ATK-07
    assert config["approvals_reviewer"] == "user"  # approvals reach the guest, never the program's own reviewer
    assert {"guardian_approval", "guardianv2", "guardianv3"} <= set(codex_runtime.DISABLED_FEATURES)
    assert set(config) == {
        "approvals_reviewer",
        "skills",
        "model_provider",
        "web_search",
        "check_for_update_on_startup",
        "project_doc_max_bytes",
        "project_doc_fallback_filenames",
        "features",
        "model_providers",
        "mcp_servers",
        "tools",
        "history",
    }


PROFILES: list[dict[str, Any] | None] = [
    None,
    {"name": "development", "operations": ["workvm.request", "browser.open", "browser.input", "dfx.debug"]},
    {"name": "review", "operations": ["github.comment"], "reads": "task"},
    {"name": "analysis", "operations": ["browser.open"], "reads": "all"},
    {"name": "orchestrator", "operations": ["browser.open", "github.get_issue"], "reads": "all"},
]


@pytest.mark.parametrize("profile", PROFILES, ids=lambda item: "none" if item is None else item["name"])
def test_a_rights_profile_withholds_the_same_platform_tools_from_both_programs(profile: dict[str, Any] | None) -> None:
    """The owner's decision of 2026-12-14 (ADR-1027): the second program's `enabled_tools` are the platform tools
    minus exactly those the first program's `--disallowedTools` withholds (`profiles.disallowed_tools`); the program's
    own subagents, shell and sandbox stay off whatever the profile."""
    config = tomllib.loads(codex_runtime.config_text(profile=profile))
    enabled = config["mcp_servers"]["platform"]["enabled_tools"]
    hidden = {name for name in profiles.disallowed_tools(profile) if name.startswith("mcp__platform__")}
    assert {f"mcp__platform__{tool}" for tool in enabled} == {
        f"mcp__platform__{tool}" for tool in settings.MCP_TOOLS
    } - hidden
    assert enabled == list(codex_runtime.enabled_tools(profile))
    assert enabled == [tool for tool in settings.MCP_TOOLS if tool in enabled]  # the order of the one list
    assert config["features"] == dict.fromkeys(codex_runtime.DISABLED_FEATURES, False)
    assert {"shell_tool", "multi_agent"} <= set(config["features"])
    assert "orchestrator" not in config["mcp_servers"]


def test_a_profile_narrows_and_never_widens() -> None:
    every = list(codex_runtime.enabled_tools(None))
    assert every == list(settings.MCP_TOOLS)
    development = codex_runtime.enabled_tools(PROFILES[1])
    assert {"workvm_exec", "browser_click", "dfx_debug"} <= set(development)
    review = codex_runtime.enabled_tools(PROFILES[2])
    assert not any(tool.startswith(("workvm_", "browser_")) or tool == "dfx_debug" for tool in review)
    assert "request_operation" in review
    orchestrator = codex_runtime.enabled_tools(PROFILES[4])
    assert "browser_navigate" in orchestrator
    assert "browser_click" not in orchestrator  # no browser.input
    assert "get_task" in orchestrator
    assert "get_usage" not in orchestrator  # only its reads and lookups
    assert set(orchestrator) < set(every)


def test_the_claimed_orchestrator_gets_the_second_server_as_claude_code_does() -> None:
    """The main orchestrator's second MCP server (05-runner.md section 17.5): the same guest route and token as
    `images/mcp-orchestrator.json`, its two tools only."""
    config = tomllib.loads(codex_runtime.config_text(orchestrator=True, profile=PROFILES[4]))
    mcp = json.loads((Path(__file__).parents[3] / "images" / "mcp-orchestrator.json").read_text(encoding="utf-8"))
    claude = mcp["mcpServers"][settings.ORCHESTRATOR_SERVER]
    assert config["mcp_servers"][settings.ORCHESTRATOR_SERVER] == {
        "url": claude["url"],
        "bearer_token_env_var": "PLATFORM_SESSION_TOKEN",
        "required": True,
        "startup_timeout_sec": 30,
        "default_tools_approval_mode": "approve",
        "enabled_tools": list(settings.ORCHESTRATOR_TOOLS),
    }
    assert claude["headers"] == {"Authorization": "Bearer ${PLATFORM_SESSION_TOKEN}"}
    assert set(config["mcp_servers"]) == {"platform", "orchestrator"}
    assert config["mcp_servers"]["platform"]["enabled_tools"] == list(codex_runtime.enabled_tools(PROFILES[4]))
    assert "orchestrator" not in tomllib.loads(codex_runtime.config_text(orchestrator=False))["mcp_servers"]


def test_the_catalog_is_named_only_with_a_path_and_holds_the_sessions_model_with_the_file_edit_only() -> None:
    assert "model_catalog_json" not in tomllib.loads(codex_runtime.config_text())
    assert "model_catalog_json" not in tomllib.loads(codex_runtime.config_text(None))
    config = tomllib.loads(codex_runtime.config_text("/srv/sessions/s/codex/models.json"))
    assert config["model_catalog_json"] == "/srv/sessions/s/codex/models.json"
    assert config["model_provider"] == "agent-gateway"  # a top-level key, before every table
    catalog = json.loads(codex_runtime.catalog_text("gpt-5.2-codex"))
    [entry] = catalog["models"]
    assert entry["slug"] == entry["display_name"] == "gpt-5.2-codex"
    assert entry["apply_patch_tool_type"] == "freeform"  # the program's file edit, a `custom` tool on the wire
    assert entry["shell_type"] == "disabled"
    assert entry["supports_search_tool"] is False  # the platform's tools never behind a tool search
    assert entry["experimental_supported_tools"] == []
    assert entry["input_modalities"] == ["text"]
    assert entry["base_instructions"] == codex_runtime.CATALOG_INSTRUCTIONS
    assert "context_window" not in entry  # the gateway enforces the hub's window (`catalog.Policy`)
    assert "apply_patch" in codex_runtime.LISTED_TOOLS
    assert "PLATFORM_SESSION_TOKEN" not in codex_runtime.catalog_text("m")


def test_every_model_of_the_family_reaches_the_pinned_program_through_the_same_catalog_entry() -> None:
    """The pinned version's bundled catalog names neither the family's default nor the Astra model: each runs through
    the one entry the guest writes for the model the hub names (`catalog_text`), so the default needs no entry of its
    own and differs from every other model of the family only in its slug (ADR-1027 amendment of 2026-12-28)."""
    from agent_hub.agents import programs  # noqa: PLC0415

    default = programs.FAMILY_DEFAULTS["openai"]
    assert default == "gpt-6.2-sol"

    def entry(model: str) -> dict[str, Any]:
        [found] = json.loads(codex_runtime.catalog_text(model))["models"]
        return cast(dict[str, Any], found)

    shaped = {name: value for name, value in entry(default).items() if name not in ("slug", "display_name")}
    for item in programs.FAMILY_MODELS["openai"]:
        found = entry(item.model_id)
        assert found["slug"] == found["display_name"] == item.model_id
        assert {name: value for name, value in found.items() if name not in ("slug", "display_name")} == shaped


def test_no_side_model_of_the_programs_own_catalog_is_configured() -> None:
    """The program's reviewers run a side model of its own catalog: they are off, and a review runs the session's
    model, so every model request names a model of the family's list (the gateway refuses any other)."""
    config = tomllib.loads(codex_runtime.config_text("/c/models.json", "gpt-5.2-codex"))
    assert config["review_model"] == "gpt-5.2-codex"
    assert all(config["features"][name] is False for name in ("guardian_approval", "guardianv2", "guardianv3"))
    assert "review_model" not in tomllib.loads(codex_runtime.config_text())
    models = {value for value in config.values() if isinstance(value, str) and value.startswith("gpt-")}
    assert models == {"gpt-5.2-codex"}


@pytest.mark.parametrize("content", [None, "{", "[]", "{}", '{"codex_app_server": {}}'])
def test_capability_is_absent_for_every_unattested_manifest(tmp_path: Path, content: str | None) -> None:
    path = tmp_path / "build.json"
    if content is not None:
        path.write_text(content)
    assert codex_runtime.load_capability(str(path)) is None


def test_capability_requires_both_exact_values(tmp_path: Path) -> None:
    path = tmp_path / "build.json"
    entry = {"capability": codex_runtime.CAPABILITY, "sha256": codex_runtime.SHA256}
    path.write_text(json.dumps({codex_runtime.MANIFEST_KEY: entry}))
    assert codex_runtime.load_capability(str(path)) == codex_runtime.Capability()
    for key in entry:
        changed = dict(entry)
        changed[key] = "other"
        path.write_text(json.dumps({codex_runtime.MANIFEST_KEY: changed}))
        assert codex_runtime.load_capability(str(path)) is None


def test_pipe_transport_reads_writes_times_out_and_closes() -> None:
    stdin_read, stdin_write = os.pipe()
    stdout_read, stdout_write = os.pipe()
    stdin = os.fdopen(stdin_write, "wb", buffering=0)
    stdout = os.fdopen(stdout_read, "rb", buffering=0)
    transport = codex_runtime.PipeTransport(cast(subprocess.Popen[bytes], FakeChild(stdin, stdout)))
    try:
        transport.write(b"request\n")
        assert os.read(stdin_read, 8) == b"request\n"
        with pytest.raises(TimeoutError):
            transport.read(8, 0)
        os.write(stdout_write, b"reply\n")
        assert transport.read(8, 1) == b"reply\n"
        transport.close()
        transport.close()
        assert transport.read(8, 1) == b""
        with pytest.raises(OSError, match="transport closed"):
            transport.write(b"again")
    finally:
        os.close(stdin_read)
        os.close(stdout_write)


def test_pipe_transport_requires_both_pipes() -> None:
    with pytest.raises(OSError, match="no stdio pipes"):
        codex_runtime.PipeTransport(cast(subprocess.Popen[bytes], FakeChild(None, io.BytesIO())))


def test_launch_uses_closed_environment_and_no_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []
    fake_child = FakeChild(io.BytesIO(), io.BytesIO())
    fake = cast(subprocess.Popen[bytes], fake_child)

    def popen(argv: list[str], **kwargs: Any) -> subprocess.Popen[bytes]:
        calls.append((argv, kwargs))
        return fake

    monkeypatch.setattr(subprocess, "Popen", popen)
    running = codex_runtime.launch(["systemd-run", "--", codex_runtime.BINARY], {"TOKEN": "value"})
    assert running.child is fake
    argv, kwargs = calls[0]
    assert argv == ["systemd-run", "--", codex_runtime.BINARY]
    assert kwargs["env"] == {
        "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
        "LANG": "C.UTF-8",
        "TOKEN": "value",
    }
    assert kwargs["stdin"] is subprocess.PIPE
    assert kwargs["stdout"] is subprocess.PIPE
    assert kwargs["stderr"] is subprocess.DEVNULL
    assert running.poll() is None
