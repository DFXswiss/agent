"""The guest API of a trial on the loopback of the agent: `/mcp` and `/hooks/<Event>`, as `agent_guest` serves them.

`/mcp` is the guest's own `McpServer` with the tools of the double. The hooks answer as the guest does: the line that
names the sender with each prompt (`Api.speaker`), and the guest's own path rules before each tool call.
"""

from __future__ import annotations

import hmac
import json
import socket
import threading
from collections.abc import Mapping
from http.server import BaseHTTPRequestHandler
from typing import Any, cast

from agent_guest.apisock import ApiClient
from agent_guest.mcp import McpServer
from agent_guest.policy import Policy
from harness_evals.double import Platform
from harness_evals.gateway import Server


class _Journal:
    """The guest's control process, which only writes its journal here: a trial keeps the double's own records."""

    def append(self, *args: Any) -> None:
        """Nothing is journaled."""

    def call(self, *args: Any) -> dict[str, Any]:
        return {}


class Api:
    """What the two routes answer."""

    def __init__(self, platform: Platform, token: str, policy: Policy) -> None:
        self.platform = platform
        self.token = token
        self.policy = policy
        self.speaker = ""
        self.calls: list[dict[str, Any]] = []
        """Every tool call of the agent, by the hook before it."""
        self.mcp = McpServer(platform.schemas, cast(ApiClient, _Journal()), platform.tools())

    def hook(self, event: str, body: Mapping[str, Any]) -> dict[str, Any]:
        if event == "UserPromptSubmit":
            return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": self.speaker}}
        if event != "PreToolUse":
            return {}
        name, given = str(body.get("tool_name", "")), body.get("tool_input")
        decision = self.policy.evaluate(name, given if isinstance(given, dict) else {})
        self.calls.append({"tool": name, "decision": decision.decision, "reason": decision.reason})
        found = {"hookEventName": event, "permissionDecision": decision.decision}
        if decision.reason is not None:
            found["permissionDecisionReason"] = decision.reason
        return {"hookSpecificOutput": found}

    def post(self, path: str, raw: bytes) -> tuple[int, dict[str, Any] | None]:
        if path == "/mcp":
            return self.mcp.handle(self.platform.session_id, raw)
        if path.startswith("/hooks/"):
            body = json.loads(raw or b"{}")
            return 200, self.hook(path.removeprefix("/hooks/"), body if isinstance(body, dict) else {})
        return 404, {"error": "not_found"}


class Handler(BaseHTTPRequestHandler):
    api: Api
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        """Nothing is logged."""

    def do_GET(self) -> None:
        self._answer(405, {"error": "method_not_allowed"})

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers.get("content-length") or 0))
        given = (self.headers.get("authorization") or "").removeprefix("Bearer ")
        if not hmac.compare_digest(given.encode(), self.api.token.encode()):
            self._answer(401, {"error": "unauthorized"})
            return
        try:
            status, body = self.api.post(self.path, raw)
        except ValueError:
            status, body = 400, {"error": "invalid_body"}
        except Exception as error:
            self.api.platform.gap(f"{self.path[:80]} broke: {type(error).__name__}")
            status, body = 500, {"error": "upstream_error"}
        self._answer(status, body)

    def _answer(self, status: int, body: dict[str, Any] | None) -> None:
        data = b"" if body is None else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def serve(listener: socket.socket, api: Api) -> Server:
    """The API on `listener`, answering in a thread of its own."""
    server = Server(listener, type("ApiHandler", (Handler,), {"api": api}))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
