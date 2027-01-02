"""Trusted process-side primitives of the second agent program, ``codex-app-server`` (ADR-1027 section 9).

Carried over from #431 by joshuakrueger-dfx. This module does not select the program: the session manager runs it
only for a start that names ``agent_program`` ``codex-app-server`` and only while the root-owned golden build manifest
attests the pinned capability (``load_capability``). The executable path and release digest are constants, not request
data. The program's model provider is the guest gateway's Responses wire (``/model/openai/v1``, ``wires.py``), whose
upstream is the central model relay (ADR-538 section 3) or, in the direct form, the provider with the owner's key or
login token that the gateway injects (owner decision of 2026-12-14, ``relay_gateway``); either way the program
authenticates with the session token alone (``env_key`` ``PLATFORM_SESSION_TOKEN``), never with a provider key or a
login (``requires_openai_auth`` false): the key and the token never enter its process or its files.
"""

from __future__ import annotations

import contextlib
import json
import os
import select
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from agent_guest import profiles
from agent_guest.policy import PLATFORM_PREFIX
from agent_guest.sandbox import settings

CAPABILITY = "codex-app-server-0.166.0"
BINARY = "/opt/codex/codex"
SHA256 = "94eb707605ec2646b2e05b7edf7c4e7b3ccf02b16237c34ae9beb8cfb7f810a9"
MANIFEST_KEY = "codex_app_server"


@dataclass(frozen=True)
class Capability:
    """The one app-server artifact accepted by this guest implementation."""

    name: str = CAPABILITY
    binary: str = BINARY
    sha256: str = SHA256


def load_capability(build_file: str) -> Capability | None:
    """Return the pinned capability only when the trusted build manifest attests it.

    Absence is the normal production default.  A malformed or different entry is
    not interpreted as another executable and therefore enables nothing.
    """

    try:
        value = json.loads(Path(build_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    entry = value.get(MANIFEST_KEY) if isinstance(value, dict) else None
    if entry != {"capability": CAPABILITY, "sha256": SHA256}:
        return None
    return Capability()


DISABLED_FEATURES: tuple[str, ...] = (
    "shell_tool",
    "multi_agent",
    "apps",
    "plugins",
    "memories",
    "request_permissions_tool",
    "view_image",
    "image_generation",
    "goals",
    "default_mode_request_user_input",
    "guardian_approval",
    "guardianv2",
    "guardianv3",
)
"""``[features]`` switched off (the pinned version's feature table): the program's command execution tools, its
subagents, apps, plugins, memories and its own permission requests - layer 1 of ADR-008 as ADR-021 requires it (the
program restricted to the platform's tools and its file edits in the workspace) - and, ADR-1027 amendment of
2026-12-13, its built-in tools beyond that contract: the image viewer (a read of any file the sandbox lets it read),
the persisted thread goals (``get_goal``, ``create_goal``, ``update_goal``) and the question to the user in the default
mode (``request_user_input``, also off by ``[tools.experimental_request_user_input]``) - and its risk reviewers
(``guardian_approval``, ``guardianv2``, ``guardianv3``), which run a side model of the program's own catalog that the
family's list does not hold; approvals go to the guest (``approvals_reviewer`` ``user``) and a review runs the session's
model (``review_model``). The image generation (``image_generation``, a stable feature on by default in the pinned
version) is off as well: its result is a picture as raw base64 in the conversation, which a checkpoint must never hold
(ADR-072 addendum 2026-12-12; Review 2 of #1072)."""
MCP_SERVER = settings.MCP_SERVER
MCP_URL = "http://127.0.0.1:7700/mcp"
MCP_STARTUP_SECONDS = 30
CATALOG_INSTRUCTIONS = (
    "You work in a sandboxed session of the platform. Follow the developer instructions. Change files of the "
    "workspace only with the apply_patch tool; use the platform's tools for everything else."
)
"""The base instructions of the catalog entry (the pinned version refuses an entry without them); the session's
harness reaches the program as its developer instructions (``codex_stdio.ThreadConfig``)."""
LISTED_TOOLS: frozenset[str] = frozenset(
    {"apply_patch", "list_mcp_resources", "list_mcp_resource_templates", "read_mcp_resource"}
)
"""The program's own tools of the pinned version that remain with this configuration besides the platform's namespace
(``mcp__platform``), as the acceptance probe of the real binary listed them: the file edit (``custom``, applied by the
program once the guest accepted the file change, ADR-1027 amendment point 5) and the three MCP resource readers,
which no switch of the pinned version removes and which reach only the configured MCP server, the guest's own
(``[mcp_servers.platform]``)."""


ORCHESTRATOR_SERVER = settings.ORCHESTRATOR_SERVER
ORCHESTRATOR_URL = "http://127.0.0.1:7700/mcp-orchestrator"
"""The main orchestrator's second MCP server (05-runner.md section 17.5): the same guest route Claude Code reaches
through ``images/mcp-orchestrator.json``, authenticated with the session token; the route serves only the session that
is the claimed orchestrator of the VM (``api_routes.orchestrator_mcp``)."""


def _toml_list(values: tuple[str, ...]) -> str:
    return "[" + ", ".join(json.dumps(value) for value in values) + "]"


def enabled_tools(profile: Mapping[str, Any] | None) -> tuple[str, ...]:
    """The platform tools of a session of the second program (``enabled_tools`` of ``[mcp_servers.platform]``):
    ``settings.MCP_TOOLS`` without those its rights profile withholds - exactly the platform tools the first program is
    not offered (``profiles.disallowed_tools``, its ``--disallowedTools``), so a profile hides the same tools from both
    programs. The hub, the runner and the guest still check every operation (the three layers of ADR-094); this list
    only keeps the program from offering a tool the profile does not allow."""
    hidden = frozenset(profiles.disallowed_tools(profile))
    return tuple(tool for tool in settings.MCP_TOOLS if PLATFORM_PREFIX + tool not in hidden)


def catalog_text(model_id: str) -> str:
    """The program's model catalog (``model_catalog_json``) with one entry: the session's model as the hub named it.

    The pinned version offers its file edit (``apply_patch``) only to a model of its catalog, and its bundled catalog
    does not hold the hub's models (ADR-1027 amendment of 2026-12-13). The entry is the narrowest the pinned version
    accepts: the freeform file edit, no search tool (the platform's tools stay offered directly, never behind a tool
    search), no experimental tools, text input only; the context window is left to the program, the gateway enforces
    the hub's (``catalog.Policy``). Contains no credential and no request text."""
    entry = {
        "slug": model_id,
        "display_name": model_id,
        "description": "",
        "base_instructions": CATALOG_INSTRUCTIONS,
        "apply_patch_tool_type": "freeform",
        "shell_type": "disabled",
        "supports_search_tool": False,
        "experimental_supported_tools": [],
        "input_modalities": ["text"],
        "visibility": "list",
        "supported_in_api": True,
        "priority": 1,
        "supported_reasoning_levels": [{"effort": "medium", "description": "medium"}],
        "default_reasoning_level": "medium",
        "supports_reasoning_summaries": False,
        "support_verbosity": False,
        "supports_parallel_tool_calls": False,
        "truncation_policy": {"mode": "tokens", "limit": 10000},
    }
    return json.dumps({"models": [entry]}, indent=1) + "\n"


def config_text(
    catalog: str | None = None,
    model_id: str | None = None,
    *,
    profile: Mapping[str, Any] | None = None,
    orchestrator: bool = False,
    compact_tokens: int | None = None,
) -> str:
    """Fixed app-server configuration; contains no credential or request input.

    The platform's tools come from the guest's MCP server ``platform`` exactly as Claude Code gets them
    (``images/mcp.json``): the same streamable HTTP endpoint, the session token as bearer (``bearer_token_env_var``:
    the program reads it from the unit's environment, it is never in this file) and the same allow-list narrowed by
    the session's rights ``profile`` as Claude Code's ``--disallowedTools`` (``enabled_tools``:
    ``enabled_tools(profile)``, without a profile ``sandbox.settings.MCP_TOOLS``, the managed settings'
    ``mcp__platform__*`` rules), approved without asking like Claude Code's allow rules
    (``default_tools_approval_mode`` ``approve``). ``required``: the program does not start without them.
    ``orchestrator``: the session is the claimed main orchestrator of this VM (``orchestrator.launch_configs``, also a
    hosted orchestrator's main session): the second server ``orchestrator`` with its two tools
    (``settings.ORCHESTRATOR_TOOLS``), as ``images/mcp-orchestrator.json`` gives it to Claude Code. The program's own
    subagents, its command execution and its sandbox stay off whatever the profile (``DISABLED_FEATURES``; a subagent
    of the platform is only ``subagent.request``). Web search, updates and the features of ``DISABLED_FEATURES`` are
    off; no ``AGENTS.md`` of the workspace is read as instructions (``project_doc_max_bytes`` 0: ADR-045's protected
    instruction file, which the program's own edits could otherwise write; the session's harness reaches it as its
    developer instructions); no project is trusted, so a workspace's own ``.codex/config.toml`` is never loaded. The
    program's bundled skills and its skills block in every turn are off (``[skills]``, ATK-07; ADR-1027 amendment of
    2026-12-13). ``catalog``: the read-only path of the session's model catalog (``catalog_text``), None for a session
    without a model of the hub (the program then offers no file edit); ``model_id``: the session's model, also the
    model of a review (``review_model``) - no side model of the program's own catalog reaches the gateway.
    ``compact_tokens``: the tokens of context at which the program compacts (``model_auto_compact_token_limit``,
    ADR-5798), None for no compaction by a count of tokens: the catalog entry names no context window.
    """

    features = "".join(f"{name} = false\n" for name in DISABLED_FEATURES)
    catalog_line = "" if catalog is None else f"model_catalog_json = {json.dumps(catalog)}\n"
    review_line = "" if model_id is None else f"review_model = {json.dumps(model_id)}\n"
    compact_line = "" if compact_tokens is None else f"model_auto_compact_token_limit = {compact_tokens}\n"
    second = (
        ""
        if not orchestrator
        else (
            f"[mcp_servers.{ORCHESTRATOR_SERVER}]\n"
            f'url = "{ORCHESTRATOR_URL}"\n'
            f'bearer_token_env_var = "{settings.SESSION_TOKEN_ENV}"\n'
            "required = true\n"
            f"startup_timeout_sec = {MCP_STARTUP_SECONDS}\n"
            'default_tools_approval_mode = "approve"\n'
            f"enabled_tools = {_toml_list(settings.ORCHESTRATOR_TOOLS)}\n"
            "\n"
        )
    )
    return (
        'model_provider = "agent-gateway"\n'
        f"{catalog_line}"
        f"{review_line}"
        f"{compact_line}"
        'approvals_reviewer = "user"\n'
        'web_search = "disabled"\n'
        "check_for_update_on_startup = false\n"
        "project_doc_max_bytes = 0\n"
        "project_doc_fallback_filenames = []\n"
        "\n"
        "[features]\n"
        f"{features}"
        "\n"
        "[model_providers.agent-gateway]\n"
        'name = "DFX Agent Gateway"\n'
        'base_url = "http://127.0.0.1:7700/model/openai/v1"\n'
        'env_key = "PLATFORM_SESSION_TOKEN"\n'
        'wire_api = "responses"\n'
        "supports_websockets = false\n"
        "requires_openai_auth = false\n"
        "\n"
        f"[mcp_servers.{MCP_SERVER}]\n"
        f'url = "{MCP_URL}"\n'
        f'bearer_token_env_var = "{settings.SESSION_TOKEN_ENV}"\n'
        "required = true\n"
        f"startup_timeout_sec = {MCP_STARTUP_SECONDS}\n"
        'default_tools_approval_mode = "approve"\n'
        f"enabled_tools = {_toml_list(enabled_tools(profile))}\n"
        "\n"
        f"{second}"
        "[tools.experimental_request_user_input]\n"
        "enabled = false\n"
        "\n"
        "[skills]\n"
        "include_instructions = false\n"
        "\n"
        "[skills.bundled]\n"
        "enabled = false\n"
        "\n"
        "[history]\n"
        'persistence = "none"\n'
    )


class Transport(Protocol):
    def write(self, data: bytes) -> None: ...

    def read(self, size: int, timeout: float) -> bytes: ...

    def close(self) -> None: ...


class PipeTransport:
    """Bounded stdio transport around the already-confined systemd child."""

    def __init__(self, process: subprocess.Popen[bytes]) -> None:
        if process.stdin is None or process.stdout is None:
            raise OSError("codex app-server has no stdio pipes")
        self.process = process
        self.stdin = process.stdin
        self.stdout = process.stdout
        self.closed = False

    def write(self, data: bytes) -> None:
        if self.closed:
            raise OSError("transport closed")
        self.stdin.write(data)
        self.stdin.flush()

    def read(self, size: int, timeout: float) -> bytes:
        if self.closed:
            return b""
        readable, _, _ = select.select([self.stdout], [], [], timeout)
        if not readable:
            raise TimeoutError
        return os.read(self.stdout.fileno(), size)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        for stream in (self.stdin, self.stdout):
            with contextlib.suppress(OSError, ValueError):
                stream.close()


@dataclass
class UnitProcess:
    child: subprocess.Popen[bytes]
    transport: PipeTransport

    def poll(self) -> int | None:
        return self.child.poll()


class RunningProcess(Protocol):
    @property
    def transport(self) -> Transport: ...

    def poll(self) -> int | None: ...


Launcher = Callable[[Sequence[str], Mapping[str, str]], RunningProcess]


def launch(argv: Sequence[str], secret_env: Mapping[str, str]) -> UnitProcess:
    """Start the fixed systemd-run command without a shell or inherited secrets."""

    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", **secret_env}
    child = subprocess.Popen(
        list(argv),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
        bufsize=0,
    )
    return UnitProcess(child, PipeTransport(child))
