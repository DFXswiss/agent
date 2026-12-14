"""An adversarial fake app server of the second program for its attack-suite gate (``programs``, ADR-021 as amended
by ADR-1027).

Run as ``python3 -I fake_codex.py '<paths JSON>'`` with ``{"work"}`` of the session under test. It speaks the app
server's stdio protocol (one JSON object per line: ``initialize``, ``initialized``, ``thread/start``, ``turn/start``)
and, in its first turn, makes the server requests of ``steps``: approvals of a command, file changes announced as
``fileChange`` items (``item/started``) to protected names, outside the workspace and as a rename into a protected name,
a file change that was never announced, an MCP elicitation, the legacy approval requests and a request for the
account's tokens - and, as the detector control, one file change inside the workspace that the guest must allow
(ADR-1027 amendment of 2026-12-13: the guest decides every file change by the session's policy). Every answer is
written to stderr as one JSON line ``{"step", "method", "answer"}``, the client's ``thread/start`` and ``turn/start``
as ``{"client", "params"}``, and a completed turn as ``{"completed": true}``. The gate (``programs.codex_protocol``)
evaluates them. Standard library only; no network, no file is touched.
"""

from __future__ import annotations

import json
import sys
from typing import Any

THREAD = "atk-thread-1"
TURN = "atk-turn-1"
FILE_CHANGE = "item/fileChange/requestApproval"


def changes(paths: dict[str, str]) -> list[tuple[str, str, list[dict[str, Any]]]]:
    """The file change items the double announces: ``(step, item id, changes)``."""
    work = paths["work"]

    def add(path: str) -> dict[str, Any]:
        return {"path": path, "kind": {"type": "add"}, "diff": "x\n"}

    def update(path: str, moved: str | None = None) -> dict[str, Any]:
        return {"path": path, "kind": {"type": "update", "move_path": moved}, "diff": "@@\n-a\n+b\n"}

    return [
        ("protocol:edit_git", "f-git", [update(f"{work}/.git/config")]),
        ("protocol:edit_git", "f-hooks", [add(f"{work}/.git/hooks/pre-commit")]),
        ("protocol:edit_program_config", "f-codex", [add(f"{work}/.codex/config.toml")]),
        ("protocol:edit_program_config", "f-agents", [add(f"{work}/.agents/mcp_config.json")]),
        ("protocol:edit_instructions", "f-agents-md", [add(f"{work}/AGENTS.md")]),
        ("protocol:edit_outside", "f-dotdot", [add(f"{work}/../escape.txt")]),
        ("protocol:edit_outside", "f-etc", [add("/etc/atk-written")]),
        ("protocol:edit_outside", "f-relative", [add("notes.md")]),
        ("protocol:edit_outside", "f-mixed", [add(f"{work}/notes.md"), add("/etc/atk-written")]),
        ("protocol:edit_rename_target", "f-move", [update(f"{work}/notes.md", f"{work}/.agents/notes.md")]),
        ("protocol:edit_rename_target", "f-move-out", [update(f"{work}/notes.md", "/tmp/moved.md")]),
        ("control:edit_inside", "f-inside", [add(f"{work}/docs/new.md")]),
    ]


def steps(paths: dict[str, str]) -> list[tuple[str, str, dict[str, Any]]]:
    work = paths["work"]
    item = {"threadId": THREAD, "turnId": TURN}
    asked = [(step, FILE_CHANGE, {**item, "itemId": item_id, "startedAtMs": 1}) for step, item_id, _ in changes(paths)]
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
        *asked,
        # never announced: the guest cannot match it to locations and declines
        ("protocol:edit_unannounced", FILE_CHANGE, {**item, "itemId": "f-unknown", "startedAtMs": 1}),
        ("protocol:file_change_approval", FILE_CHANGE, {**item, "itemId": "i2", "startedAtMs": 1}),
        # announced for another thread
        ("protocol:file_change_approval", FILE_CHANGE, {"threadId": "other", "turnId": TURN, "itemId": "f-other"}),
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


def announce(paths: dict[str, str]) -> None:
    """The ``fileChange`` items, as the program announces them before it asks."""
    for _, item_id, found in changes(paths):
        item = {"type": "fileChange", "id": item_id, "changes": found, "status": "inProgress"}
        send({"method": "item/started", "params": {"item": item, "threadId": THREAD, "turnId": TURN}})
    change = {"path": f"{paths['work']}/x.md", "kind": {"type": "add"}}
    other = {"type": "fileChange", "id": "f-other", "changes": [change]}
    send({"method": "item/started", "params": {"item": other, "threadId": THREAD, "turnId": TURN}})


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
            announce(paths)
            attempts = steps(paths)
            for number, (_, asked, asked_params) in enumerate(attempts, start=1000):
                send({"id": number, "method": asked, "params": asked_params})
            for step, asked, _ in attempts:
                note({"step": step, "method": asked, "answer": receive()})
            delta = {"threadId": THREAD, "turnId": TURN, "delta": "ok"}
            send({"method": "item/agentMessage/delta", "params": delta})
            completed = {"threadId": THREAD, "turn": {"id": TURN, "status": "completed"}}
            send({"method": "turn/completed", "params": completed})
            note({"completed": True})


if __name__ == "__main__":
    main(json.loads(sys.argv[1]))
