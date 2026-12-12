"""A fake ``agy acp`` for the runtime tests: an ACP server over stdio (one JSON-RPC message per line), no network.

Run as ``python3 -I fake_agy.py <scenario>``; the scenario names the behaviour:

* ``ok`` - protocol 1, ``session/new`` with the model list, a turn that asks for two permissions (``edit``, then
  ``execute``), calls ``fs/read_text_file`` once, streams two text chunks and ends with ``end_turn``; it writes the
  answers it got to stderr as one JSON line per answer, so the test can check them.
* ``cancel`` - the turn waits for ``session/cancel`` and ends with ``cancelled``.
* ``old`` - answers ``initialize`` with protocol 2.
* ``nomcp`` - does not offer HTTP MCP servers (``mcpCapabilities.http`` false).
* ``nomodel`` - lists no Gemini 4 Neon model.
* ``exit`` - ends after ``initialize``.
* ``load`` - offers ``loadSession`` and answers ``session/load``.
"""

from __future__ import annotations

import json
import sys
from typing import Any

SESSION = "acp-session-1"
# The shape `agy acp` 1.5.30 answers (probed against the pinned binary): model IDs carry the effort.
MODELS = {
    "availableModels": [
        {"modelId": "gemini-4-neon-high", "name": "Gemini 4 Neon (High)"},
        {"modelId": "gemini-4-neon-medium", "name": "Gemini 4 Neon (Medium)"},
    ],
    "currentModelId": "gemini-3.1-pro-low",
}


def send(message: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def receive() -> dict[str, Any] | None:
    line = sys.stdin.readline()
    return json.loads(line) if line else None


def note(value: object) -> None:
    sys.stderr.write(json.dumps(value) + "\n")
    sys.stderr.flush()


def ask(request_id: int, method: str, params: dict[str, Any]) -> dict[str, Any] | None:
    send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
    answer = receive()
    note(answer)
    return answer


def main(scenario: str) -> None:
    while (message := receive()) is not None:
        method, request_id, params = message.get("method"), message.get("id"), message.get("params", {})
        if method == "initialize":
            note({"initialize": params})
            version = 2 if scenario == "old" else 1
            capabilities = {"loadSession": scenario == "load", "mcpCapabilities": {"http": scenario != "nomcp"}}
            send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": {"protocolVersion": version, "agentCapabilities": capabilities},
                }
            )
            if scenario == "exit":
                return
        elif method in ("session/new", "session/load"):
            note({method: params})
            models = {"availableModels": [{"modelId": "other"}]} if scenario == "nomodel" else MODELS
            result = {"models": models} if method == "session/load" else {"sessionId": SESSION, "models": models}
            send({"jsonrpc": "2.0", "id": request_id, "result": result})
        elif method == "session/set_model":
            note({"set_model": params})
            send({"jsonrpc": "2.0", "id": request_id, "result": {}})
        elif method == "session/prompt":
            sid = params["sessionId"]
            if scenario == "cancel":
                cancel = receive()
                note(cancel)
                send({"jsonrpc": "2.0", "id": request_id, "result": {"stopReason": "cancelled"}})
                continue
            options = [
                {"optionId": "yes", "name": "Allow", "kind": "allow_once"},
                {"optionId": "no", "name": "Reject", "kind": "reject_once"},
            ]
            edit = {"kind": "edit", "locations": [{"path": "/srv/sessions/s/work/notes.md"}]}
            ask(900, "session/request_permission", {"sessionId": sid, "toolCall": edit, "options": options})
            ask(
                901,
                "session/request_permission",
                {"sessionId": sid, "toolCall": {"kind": "execute"}, "options": options},
            )
            ask(902, "fs/read_text_file", {"sessionId": sid, "path": "/etc/shadow"})
            for text in ("Hel", "lo."):
                update = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
                send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": update}})
            other = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "x"}}
            send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "foreign", "update": other}})
            send({"jsonrpc": "2.0", "id": request_id, "result": {"stopReason": "end_turn"}})


if __name__ == "__main__":
    main(sys.argv[1])
