"""Trusted process-side primitives of the second agent program, ``codex-app-server`` (ADR-1027 section 9).

Carried over from #431 by joshuakrueger-dfx. This module does not select the program: the session manager runs it
only for a start that names ``agent_program`` ``codex-app-server`` and only while the root-owned golden build manifest
attests the pinned capability (``load_capability``). The executable path and release digest are constants, not request
data. The program's model provider is the guest gateway's Responses wire (``/model/openai/v1``, ``wires.py``), whose
only upstream is the central model relay (ADR-538 section 3); it authenticates with the session token alone
(``env_key`` ``PLATFORM_SESSION_TOKEN``), never with a provider key or a login (``requires_openai_auth`` false).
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
from typing import Protocol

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
)
"""``[features]`` switched off (developers.openai.com/codex/config-reference): the program's command execution tools,
its subagents, apps, plugins, memories and its own permission requests - layer 1 of ADR-008 as ADR-021 requires it
(the program restricted to the platform's tools and its file edits in the workspace)."""
MCP_SERVER = settings.MCP_SERVER
MCP_URL = "http://127.0.0.1:7700/mcp"
MCP_STARTUP_SECONDS = 30


def _toml_list(values: tuple[str, ...]) -> str:
    return "[" + ", ".join(json.dumps(value) for value in values) + "]"


def config_text() -> str:
    """Fixed app-server configuration; contains no credential or request input.

    The platform's tools come from the guest's MCP server ``platform`` exactly as Claude Code gets them
    (``images/mcp.json``): the same streamable HTTP endpoint, the session token as bearer (``bearer_token_env_var``:
    the program reads it from the unit's environment, it is never in this file) and the same allow-list
    (``enabled_tools`` = ``sandbox.settings.MCP_TOOLS``, the managed settings' ``mcp__platform__*`` rules), approved
    without asking like Claude Code's allow rules (``default_tools_approval_mode`` ``approve``). ``required``: the
    program does not start without them. Web search, updates and the features of ``DISABLED_FEATURES`` are off; no
    ``AGENTS.md`` of the workspace is read as instructions (``project_doc_max_bytes`` 0: ADR-045's protected
    instruction file, which the program's own edits could otherwise write; the session's harness reaches it as its
    developer instructions); no project is trusted, so a workspace's own ``.codex/config.toml`` is never loaded.
    """

    features = "".join(f"{name} = false\n" for name in DISABLED_FEATURES)
    return (
        'model_provider = "agent-gateway"\n'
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
        f"enabled_tools = {_toml_list(settings.MCP_TOOLS)}\n"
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
