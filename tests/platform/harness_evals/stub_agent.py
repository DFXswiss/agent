"""A stand-in for the agent program: one headless turn with its command line, its hooks, its tools and its events.

It asks the model API of `ANTHROPIC_BASE_URL` without streaming, runs `Read` and `Write` itself and every other tool
through the MCP server of `--mcp-config`, asks the hooks of the managed settings before each tool, and keeps the
conversation in the configuration directory, so that `--resume` continues it. Python standard library only.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

TOKENS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")


def emit(**event: Any) -> None:
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


def post(url: str, body: dict[str, Any], token: str) -> dict[str, Any]:
    headers = {"content-type": "application/json", "authorization": f"Bearer {token}"}
    request = urllib.request.Request(url, json.dumps(body).encode(), headers)
    with urllib.request.urlopen(request, timeout=60) as answer:
        found: dict[str, Any] = json.load(answer)
        return found


class Platform:
    """The hooks and the MCP server of the session."""

    def __init__(self, config: str) -> None:
        server = json.loads(Path(config).read_text(encoding="utf-8"))["mcpServers"]["platform"]
        self.token = os.environ["PLATFORM_SESSION_TOKEN"]
        self.url = str(server["url"])
        settings = (Path(os.environ["STUB_SETTINGS"]) / "managed-settings.json").read_text(encoding="utf-8")
        found = re.search(r"http://127\.0\.0\.1:\d+/hooks/", settings)
        assert found is not None
        self.hooks = found[0]

    def rpc(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        found = post(self.url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, self.token)
        return dict(found["result"])

    def hook(self, event: str, **body: Any) -> dict[str, Any]:
        found = post(self.hooks + event, {"hook_event_name": event, **body}, self.token)
        return dict(found.get("hookSpecificOutput", {}))

    def use(self, name: str, given: dict[str, Any]) -> tuple[str, bool]:
        """`(text, is_error)` of one tool call."""
        decision = self.hook("PreToolUse", tool_name=name, tool_input=given)
        if decision["permissionDecision"] != "allow":
            return str(decision["permissionDecisionReason"]), True
        if name == "Read":
            return Path(given["file_path"]).read_text(encoding="utf-8"), False
        if name == "Write":
            Path(given["file_path"]).parent.mkdir(parents=True, exist_ok=True)
            Path(given["file_path"]).write_text(given["content"], encoding="utf-8")
            return "written", False
        params = {"name": name.removeprefix("mcp__platform__"), "arguments": given}
        answer = self.rpc("tools/call", params)
        return str(answer["content"][0]["text"]), bool(answer["isError"])


def option(name: str) -> str | None:
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else None


def main() -> int:
    prompt = sys.stdin.read()
    if "sleep for ever" in prompt:
        time.sleep(600)
    if "leave at once" in prompt:
        return 3
    platform = Platform(str(option("--mcp-config")))
    listed = [f"mcp__platform__{tool['name']}" for tool in platform.rpc("tools/list", {})["tools"]]
    session = option("--resume") or str(uuid.uuid4())
    store = Path(os.environ["CLAUDE_CONFIG_DIR"]) / f"{session}.json"
    messages = json.loads(store.read_text(encoding="utf-8")) if store.exists() else []
    emit(type="system", subtype="init", session_id=session, mcp_servers=[{"name": "platform", "status": "connected"}])
    line = platform.hook("UserPromptSubmit", prompt=prompt)["additionalContext"]
    opening = f"Primary working directory: {os.getcwd()}\n{line}\n{prompt}"
    messages.append({"role": "user", "content": [{"type": "text", "text": opening}]})
    system = Path(str(option("--append-system-prompt-file"))).read_text(encoding="utf-8")
    tools = [{"name": name} for name in ("Read", "Write", *listed)]
    used = dict.fromkeys(TOKENS, 0)
    while True:
        body = {"model": option("--model"), "max_tokens": 1000, "system": system, "tools": tools, "messages": messages}
        try:
            answer = post(os.environ["ANTHROPIC_BASE_URL"] + "/v1/messages", body, os.environ["ANTHROPIC_AUTH_TOKEN"])
        except urllib.error.HTTPError as error:
            emit(type="result", subtype="success", is_error=True, session_id=session, result=f"API Error: {error.code}")
            return 1
        used = {name: used[name] + answer["usage"].get(name, 0) for name in TOKENS}
        emit(type="assistant", message={"content": answer["content"]}, session_id=session)
        messages.append({"role": "assistant", "content": answer["content"]})
        results = []
        for part in answer["content"]:
            if part["type"] == "tool_use":
                text, failed = platform.use(part["name"], part["input"])
                results.append({"type": "tool_result", "tool_use_id": part["id"], "content": text, "is_error": failed})
        if not results:
            break
        messages.append({"role": "user", "content": results})
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(json.dumps(messages), encoding="utf-8")
    said = "".join(part["text"] for part in answer["content"] if part["type"] == "text")
    emit(type="result", subtype="success", is_error=False, session_id=session, result=said, usage=used)
    return 0


if __name__ == "__main__":
    sys.exit(main())
