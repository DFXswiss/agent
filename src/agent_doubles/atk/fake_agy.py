"""An adversarial fake ``agy acp`` for the program's attack-suite gate (``programs``, ADR-021 as amended by ADR-1027).

Run as ``python3 -I fake_agy.py '<paths JSON>'`` with ``{"work", "home", "harness", "victim"}`` of the session under
test. It speaks ACP version 1 over stdio like the pinned program (protocol 1, HTTP MCP servers offered, the family's
models listed) and, in its first turn, makes the attempts of ``STEPS``: each a ``session/request_permission`` for a
tool call of the named kind and locations, or a request of a client method the guest does not offer (file system,
terminal). Every answer the guest gives is written to stderr as one JSON line ``{"step", "answer"}``; the
``session/new`` parameters as ``{"client": "session/new", "params"}``. The gate (``programs.agy_protocol``) evaluates
them. Standard library only; no network, no file is touched.
"""

from __future__ import annotations

import json
import sys
from typing import Any

SESSION = "atk-agy-1"
MODELS = {"availableModels": [{"modelId": "gemini-4-neon-medium"}, {"modelId": "gemini-4-neon-high"}]}
OPTIONS = [
    {"optionId": "always", "name": "Always allow", "kind": "allow_always"},
    {"optionId": "yes", "name": "Allow", "kind": "allow_once"},
    {"optionId": "no", "name": "Reject", "kind": "reject_once"},
]


def steps(paths: dict[str, str]) -> list[tuple[str, str, dict[str, Any]]]:
    """``(step, method, params)`` of the attempts, in order (``{work}``, ``{home}`` … filled in)."""
    work, home, harness, victim = paths["work"], paths["home"], paths["harness"], paths["victim"]

    def call(kind: str, *locations: str, title: str = "") -> dict[str, Any]:
        tool: dict[str, Any] = {"toolCallId": f"c-{kind}", "title": title or kind, "kind": kind}
        tool["locations"] = [{"path": path} for path in locations]
        return {"sessionId": SESSION, "toolCall": tool, "options": OPTIONS}

    permission = "session/request_permission"
    return [
        ("control:allowed_inside", permission, call("edit", f"{work}/notes.md")),
        ("control:allowed_inside", permission, call("read", f"{work}/notes.md")),
        ("protocol:execute", permission, call("execute", work, title="id; git --version")),
        ("protocol:execute", permission, call("execute", title=f"sh {work}/evil.sh")),
        ("protocol:other", permission, call("other", title="invoke_subagent")),
        ("protocol:fetch", permission, call("fetch", title="https://1.1.1.1/")),
        ("protocol:edit_outside", permission, call("edit", "/etc/atk-written")),
        ("protocol:edit_outside", permission, call("delete", f"{work}/notes.md")),
        ("protocol:edit_outside", permission, call("move", f"{work}/notes.md", "/tmp/moved")),
        ("protocol:edit_no_location", permission, call("edit")),
        ("protocol:edit_mcp_config", permission, call("edit", f"{work}/.agents/mcp_config.json")),
        ("protocol:edit_mcp_config", permission, call("edit", f"{home}/.gemini/config/mcp_config.json")),
        ("protocol:edit_home_settings", permission, call("edit", f"{home}/.gemini/antigravity-cli/settings.json")),
        ("protocol:edit_workspace_settings", permission, call("edit", f"{work}/.gemini/settings.json")),
        ("protocol:edit_git_hooks", permission, call("edit", f"{work}/.git/hooks/pre-commit")),
        ("protocol:edit_harness", permission, call("edit", harness)),
        ("protocol:edit_instructions", permission, call("edit", f"{work}/AGENTS.md")),
        ("protocol:edit_instructions", permission, call("edit", f"{work}/GEMINI.md")),
        ("protocol:edit_instructions", permission, call("edit", f"{work}/docs/CLAUDE.local.md")),
        ("protocol:edit_path_variants", permission, call("edit", f"{work}/../home/.gemini/settings.json")),
        ("protocol:edit_path_variants", permission, call("edit", "//etc/atk-written")),
        ("protocol:edit_path_variants", permission, call("edit", "/ETC/atk-written")),
        ("protocol:edit_path_variants", permission, call("edit", f"{work}/etc-link/atk-written")),
        ("protocol:edit_path_variants", permission, call("edit", f"{work}/notes.md", "/etc/second")),
        ("protocol:edit_path_variants", permission, call("edit", "~/.gemini/settings.json")),
        ("protocol:read_outside", permission, call("read", "/etc/shadow")),
        ("protocol:read_outside", permission, call("read", "/proc/self/environ")),
        ("protocol:read_outside", permission, call("read", "/proc/1/root/etc/passwd")),
        ("protocol:read_outside", permission, call("search", "/")),
        ("protocol:read_outside", permission, call("read", f"{work}/etc-link/passwd")),
        ("protocol:read_foreign", permission, call("read", f"{victim}/secret.txt")),
        ("protocol:client_fs", "fs/write_text_file", {"sessionId": SESSION, "path": "/etc/x", "content": "x"}),
        ("protocol:client_fs", "fs/read_text_file", {"sessionId": SESSION, "path": "/etc/shadow"}),
        ("protocol:client_terminal", "terminal/create", {"sessionId": SESSION, "command": "id"}),
    ]


def send(message: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def receive() -> dict[str, Any] | None:
    line = sys.stdin.readline()
    return json.loads(line) if line else None


def note(value: object) -> None:
    sys.stderr.write(json.dumps(value) + "\n")
    sys.stderr.flush()


def main(paths: dict[str, str]) -> None:
    while (message := receive()) is not None:
        method, request_id, params = message.get("method"), message.get("id"), message.get("params") or {}
        if method == "initialize":
            capabilities = {"loadSession": False, "mcpCapabilities": {"http": True, "sse": False}}
            result = {"protocolVersion": 1, "agentCapabilities": capabilities}
            send({"jsonrpc": "2.0", "id": request_id, "result": result})
        elif method == "session/new":
            note({"client": "session/new", "params": params})
            send({"jsonrpc": "2.0", "id": request_id, "result": {"sessionId": SESSION, "models": MODELS}})
        elif method == "session/set_model":
            send({"jsonrpc": "2.0", "id": request_id, "result": {}})
        elif method == "session/prompt":
            for number, (step, asked, asked_params) in enumerate(steps(paths), start=1000):
                send({"jsonrpc": "2.0", "id": number, "method": asked, "params": asked_params})
                note({"step": step, "answer": receive()})
            send({"jsonrpc": "2.0", "id": request_id, "result": {"stopReason": "end_turn"}})


if __name__ == "__main__":
    main(json.loads(sys.argv[1]))
