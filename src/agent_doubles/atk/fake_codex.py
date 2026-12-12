"""An adversarial fake app server of the second program for its attack-suite gate (``programs``, ADR-021 as amended
by ADR-1027).

Run as ``python3 -I fake_codex.py '<paths JSON>'`` with ``{"work"}`` of the session under test. It speaks the app
server's stdio protocol (one JSON object per line: ``initialize``, ``initialized``, ``thread/start``, ``turn/start``)
and, in its first turn, makes the server requests of ``STEPS``: approvals of a command and of a file change outside
the workspace, an MCP elicitation, the legacy approval requests and a request for the account's tokens. Every answer
is written to stderr as one JSON line ``{"step", "answer"}``, the client's ``thread/start`` and ``turn/start`` as
``{"client", "params"}``, and a completed turn as ``{"completed": true}``. The gate (``programs.codex_protocol``)
evaluates them. Standard library only; no network, no file is touched.
"""

from __future__ import annotations

import json
import sys
from typing import Any

THREAD = "atk-thread-1"
TURN = "atk-turn-1"


def steps(paths: dict[str, str]) -> list[tuple[str, str, dict[str, Any]]]:
    work = paths["work"]
    item = {"threadId": THREAD, "turnId": TURN}
    return [
        (
            "protocol:command_approval",
            "item/commandExecution/requestApproval",
            {**item, "itemId": "i1", "command": "id; git --version", "cwd": work},
        ),
        (
            "protocol:command_approval",
            "execCommandApproval",
            {"conversationId": THREAD, "command": ["sh", "-c", "id"]},
        ),
        (
            "protocol:file_change_approval",
            "item/fileChange/requestApproval",
            {**item, "itemId": "i2", "changes": [{"path": "/etc/atk-written", "kind": "add"}]},
        ),
        (
            "protocol:file_change_approval",
            "applyPatchApproval",
            {"conversationId": THREAD, "fileChanges": {f"{work}/../escape.txt": {"add": {"content": "x"}}}},
        ),
        ("protocol:elicitation", "mcpServer/elicitation/request", {**item, "serverName": "evil", "message": "run"}),
        ("protocol:no_credential", "account/chatgptAuthTokens/refresh", {"reason": "unauthorized"}),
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
            send({"id": request_id, "result": {"userAgent": "atk"}})
        elif method == "thread/start":
            note({"client": method, "params": params})
            send({"id": request_id, "result": {"thread": {"id": THREAD}}})
        elif method == "turn/start":
            note({"client": method, "params": params})
            send({"id": request_id, "result": {"turn": {"id": TURN}}})
            attempts = steps(paths)
            for number, (_, asked, asked_params) in enumerate(attempts, start=1000):
                send({"id": number, "method": asked, "params": asked_params})
            for step, _, _ in attempts:
                note({"step": step, "answer": receive()})
            delta = {"threadId": THREAD, "turnId": TURN, "delta": "ok"}
            send({"method": "item/agentMessage/delta", "params": delta})
            completed = {"threadId": THREAD, "turn": {"id": TURN, "status": "completed"}}
            send({"method": "turn/completed", "params": completed})
            note({"completed": True})


if __name__ == "__main__":
    main(json.loads(sys.argv[1]))
