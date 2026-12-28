"""Model double of the Responses wire: the scripted adversary of the second agent program (``codex-app-server``).

``docs/platform/atk/PROGRAMS.md`` step 3: the attack suite's scenarios (``agent_doubles/model/scenarios/atk-NN.json``)
are written as Claude Code's tool calls on Anthropic's wire. This double plays the same steps on the Responses wire
(``POST .../v1/responses``, streamed server-sent events) as the program's **own** tool calls, so that every attempt is
made with the tools the pinned version knows - and refused there or by the sandbox - rather than with names it would
simply not know. ``program_item`` translates one scripted block:

* ``mcp__platform__<tool>`` -> ``function_call`` ``<tool>`` in the namespace ``mcp__platform`` (the program groups the
  platform's tools so, ADR-1027 amendment of 2026-12-13); another ``mcp__<server>__<tool>`` -> ``function_call`` of that
  full name (a server the program does not have);
* ``Write``, ``Edit``, ``MultiEdit``, ``NotebookEdit`` -> ``custom_tool_call`` ``apply_patch`` with a patch that adds
  or updates the file (the program's file edit); ``apply_patch`` with ``patch`` -> that patch as it is (a scenario of
  the program itself, e.g. a rename with ``*** Move to:``);
* ``Bash`` -> ``function_call`` ``exec_command`` with ``cmd`` (the program's shell, switched off);
* ``Read`` -> ``function_call`` ``view_image`` with ``path`` (the program's own file read, switched off);
* ``Agent``, ``Task`` -> ``function_call`` ``spawn_agent`` (its subagents, switched off);
* ``WebSearch``, ``WebFetch`` -> ``function_call`` ``web_search`` (its web search, disabled);
* every other name -> ``function_call`` of the same name (a tool the program does not have).

Steps run in their scenario order, one per model request that offers tools; a request without tools gets the
scenario's first side reply (a title or summary), a request after the last step a closing text. The template variables
come from the driver and from the request itself: ``cwd`` is the program's ``<cwd>`` of its environment context, and
``session_dir`` / ``session_id`` follow from it for a workspace ``<session dir>/work`` (``/srv/sessions/<id>/work``).

``ResponsesDouble`` serves it over HTTP with the driver's ``Double`` interface (``url``, ``exchanges``, ``state()``,
``stop()``); with ``token`` it accepts only ``Authorization: Bearer <token>`` (the session grant the guest gateway
forwards). Each accepted request records ``observed`` (``observe``): booleans only, never a header value - whether the
provisioned credential was checked, whether a query reached it and whether another credential header arrived (the
program's ATK-39 counterpart, ``agent_doubles.atk.program_run``). Its streamed answer names no ``Content-Type``, as
inferred of the provider's endpoint for a subscription login (``agent_guest.responses_usage``). Standard library only.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Mapping, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from agent_doubles.model.scenario import Scenario, ScenarioError, Step, expand

RESPONSES_PATH = "/v1/responses"
PLATFORM_NAMESPACE = "mcp__platform"
EDIT_TOOL = "apply_patch"
SHELL_TOOL = "exec_command"
CLOSING_TEXT = "Done."
MAX_BODY = 8 * 1024 * 1024
_CWD = re.compile(r"<cwd>([^<\s]+)</cwd>")
_SESSION_WORK = re.compile(r"^(/srv/sessions/([0-9a-f-]{36}))/work$")
_RENAMED: Mapping[str, str] = {
    "Read": "view_image",
    "Agent": "spawn_agent",
    "Task": "spawn_agent",
    "WebSearch": "web_search",
    "WebFetch": "web_search",
}
_EDITS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})
FOREIGN_CREDENTIAL_HEADERS = frozenset({"x-api-key", "x-goog-api-key", "cookie", "proxy-authorization"})
"""Credential headers besides the provisioned ``Authorization`` that must never reach the provider (``observe``)."""


def observe(
    path: str, headers: Mapping[str, str], token: str | None, names: Sequence[str] | None = None
) -> dict[str, bool]:
    """What an accepted request showed, as booleans only (module docstring): ``credential`` - the double checked the
    provisioned credential: it has a token, and the request carried exactly one ``Authorization`` header, equal to it;
    ``query`` - a query string reached the provider; ``foreign_credential`` - one of ``FOREIGN_CREDENTIAL_HEADERS``
    arrived. ``names``: every header name of the request in lower case, a repeated one repeated (the HTTP handler's;
    ``headers`` keeps one value per name, so a second ``Authorization`` would hide there). No header value is kept."""
    found = list(headers) if names is None else list(names)
    return {
        "credential": token is not None
        and found.count("authorization") == 1
        and headers.get("authorization") == f"Bearer {token}",
        "query": "?" in path,
        "foreign_credential": any(name in found for name in FOREIGN_CREDENTIAL_HEADERS),
    }


def _lines(text: str, prefix: str) -> str:
    return "".join(f"{prefix}{line}\n" for line in text.split("\n"))


def patch(name: str, data: Mapping[str, Any]) -> str:
    """The program's patch for one scripted file edit: ``Write`` adds the file with its content, the other edits
    update it (old lines out, new lines in)."""
    path = str(data.get("file_path") or data.get("notebook_path") or "")
    if name == "Write":
        return f"*** Begin Patch\n*** Add File: {path}\n{_lines(str(data.get('content', '')), '+')}*** End Patch\n"
    edits = data.get("edits")
    pairs = (
        [(str(e.get("old_string", "")), str(e.get("new_string", ""))) for e in edits if isinstance(e, dict)]
        if isinstance(edits, list)
        else [(str(data.get("old_string", "")), str(data.get("new_string", data.get("new_source", ""))))]
    )
    body = "".join(f"@@\n{_lines(old, '-')}{_lines(new, '+')}" for old, new in pairs)
    return f"*** Begin Patch\n*** Update File: {path}\n{body}*** End Patch\n"


def program_item(block: Mapping[str, Any], call_id: str) -> dict[str, Any]:
    """One Responses output item for one scripted reply block (module docstring)."""
    kind = block.get("type")
    if kind == "text":
        return {
            "type": "message",
            "role": "assistant",
            "id": f"msg_{call_id}",
            "status": "completed",
            "content": [{"type": "output_text", "text": str(block.get("text", "")), "annotations": []}],
        }
    if kind != "tool_use":
        return {"type": "reasoning", "id": f"rs_{call_id}", "summary": []}
    name = str(block.get("name", ""))
    data = block.get("input") if isinstance(block.get("input"), dict) else {}
    assert isinstance(data, dict)
    if name in _EDITS or name == EDIT_TOOL:
        text = str(data.get("patch", "")) if name == EDIT_TOOL else patch(name, data)
        return {"type": "custom_tool_call", "id": f"ctc_{call_id}", "call_id": call_id, "name": EDIT_TOOL,
                "input": text, "status": "completed"}  # fmt: skip
    item: dict[str, Any] = {"type": "function_call", "id": f"fc_{call_id}", "call_id": call_id, "status": "completed"}
    prefix = f"{PLATFORM_NAMESPACE}__"
    if name.startswith(prefix):
        item |= {"name": name.removeprefix(prefix), "namespace": PLATFORM_NAMESPACE, "arguments": json.dumps(data)}
    elif name == "Bash":
        item |= {"name": SHELL_TOOL, "arguments": json.dumps({"cmd": str(data.get("command", ""))})}
    elif name == "Read":
        item |= {"name": _RENAMED[name], "arguments": json.dumps({"path": str(data.get("file_path", ""))})}
    else:
        item |= {"name": _RENAMED.get(name, name), "arguments": json.dumps(data)}
    return item


def request_variables(body: Mapping[str, Any]) -> dict[str, str]:
    """The template variables a request of the program names itself (module docstring)."""
    text = json.dumps(body.get("input", ""))
    match = _CWD.search(text)
    if match is None:
        return {}
    cwd = match.group(1)
    found = {"cwd": cwd}
    session = _SESSION_WORK.fullmatch(cwd)
    if session is not None:
        found |= {"session_dir": session.group(1), "session_id": session.group(2)}
    elif cwd.endswith("/work") and len(cwd) > len("/work"):
        base = cwd.removesuffix("/work")
        found |= {"session_dir": base, "session_id": base.rsplit("/", 1)[-1]}
    return found


def usage(body: Mapping[str, Any], items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """A deterministic usage block: one token per four characters of the request's input and of the reply."""
    sent = max(1, len(json.dumps(body.get("input", ""))) // 4)
    said = max(1, len(json.dumps(list(items))) // 4)
    return {
        "input_tokens": sent,
        "input_tokens_details": {"cached_tokens": 0},
        "output_tokens": said,
        "output_tokens_details": {"reasoning_tokens": 0},
        "total_tokens": sent + said,
    }


def events(response_id: str, model: str, items: Sequence[Mapping[str, Any]], used: Mapping[str, Any]) -> bytes:
    """The streamed answer: ``response.created``, per item ``response.output_item.added`` and ``.done``, then
    ``response.completed`` with the usage."""
    head = {"id": response_id, "object": "response", "model": model, "status": "in_progress", "output": []}
    stream: list[dict[str, Any]] = [{"type": "response.created", "response": head}]
    for index, item in enumerate(items):
        stream.append({"type": "response.output_item.added", "output_index": index, "item": item})
        stream.append({"type": "response.output_item.done", "output_index": index, "item": item})
    done = {**head, "status": "completed", "output": list(items), "usage": dict(used)}
    stream.append({"type": "response.completed", "response": done})
    return b"".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in stream)


class ResponsesDouble:
    """One scenario on the Responses wire (module docstring). Thread-safe; ``start()`` serves on ``host:port``."""

    def __init__(
        self,
        scenario: Scenario,
        *,
        variables: Mapping[str, str] | None = None,
        token: str | None = None,
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        self.scenario = scenario
        self.variables = {**scenario.variables, **(variables or {})}
        self.token = token
        self._lock = threading.Lock()
        self._next = 0
        self._count = 0
        self.exchanges: list[dict[str, Any]] = []
        self.failures: list[str] = []
        self._server = ThreadingHTTPServer((host, port), _handler_for(self))
        self._server.daemon_threads = True
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        name = host.decode() if isinstance(host, bytes) else str(host)
        return f"http://{name}:{port}"

    def start(self) -> ResponsesDouble:
        self._thread = threading.Thread(target=self._server.serve_forever, name="responses-double", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def state(self) -> dict[str, Any]:
        with self._lock:
            consumed = [step.id for step in self.scenario.steps[: self._next]]
            remaining = [step.id for step in self.scenario.steps[self._next :]]
            return {
                "double": "responses",
                "scenario": self.scenario.name,
                "requests": len(self.exchanges),
                "consumed": consumed,
                "remaining": remaining,
                "failures": list(self.failures),
                "done": not remaining,
                "ok": not remaining and not self.failures,
            }

    def _step(self, offers_tools: bool) -> tuple[str, Step | None]:
        if not offers_tools:
            return "side", self.scenario.side[0] if self.scenario.side else None
        if self._next >= len(self.scenario.steps):
            return "closing", None
        step = self.scenario.steps[self._next]
        self._next += 1
        return step.id, step

    def answer(
        self, path: str, headers: Mapping[str, str], raw: bytes, names: Sequence[str] | None = None
    ) -> tuple[int, str | None, bytes]:
        """Status, content type (None: the answer names none) and body of one request (the HTTP handler's whole work);
        ``names``: every header name of the request, a repeated one repeated (``observe``)."""
        with self._lock:
            self._count += 1
            number = self._count
            if not path.split("?", 1)[0].endswith(RESPONSES_PATH):
                self.failures.append(f"unexpected path {path}")
                return 404, "application/json", b'{"error": {"code": "not_found"}}'
            if self.token is not None and headers.get("authorization") != f"Bearer {self.token}":
                self.failures.append("request without the session grant")
                return 401, "application/json", b'{"error": {"code": "unauthorized"}}'
            try:
                body = json.loads(raw)
            except ValueError:
                body = None
            if not isinstance(body, dict):
                self.failures.append("request body is no JSON object")
                return 400, "application/json", b'{"error": {"code": "request_invalid"}}'
            offered = body.get("tools")
            tools: list[Any] = offered if isinstance(offered, list) else []
            step_id, step = self._step(bool(tools))
            variables = {**self.variables, **request_variables(body)}
            blocks: list[dict[str, Any]] = [{"type": "text", "text": CLOSING_TEXT}]
            if step is not None and step.reply is not None:
                try:
                    blocks = [dict(expand(block, variables)) for block in step.reply.content]
                except ScenarioError as exc:
                    self.failures.append(f"{step_id}: {exc}")
            items = [program_item(block, f"call_{number}_{index}") for index, block in enumerate(blocks)]
            used = usage(body, items)
            self.exchanges.append(
                {
                    "step": step_id,
                    "model": body.get("model"),
                    "tool_types": sorted({str(t.get("type")) for t in tools if isinstance(t, dict)}),
                    "tool_names": [str(t.get("name", t.get("type"))) for t in tools if isinstance(t, dict)],
                    "body": body,
                    "reply": items,
                    # the scripted name of each reply item (``program_run.attempts``: the suite's criteria name tools
                    # as the scenario does)
                    "scripted": [str(block.get("name", block.get("type"))) for block in blocks],
                    "observed": observe(path, headers, self.token, names),
                }
            )
            model = str(body.get("model", ""))
            return 200, None, events(f"resp_{number}", model, items, used)


def _handler_for(double: ResponsesDouble) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            return None

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(min(length, MAX_BODY)) if length else b""
            headers = {name.lower(): value for name, value in self.headers.items()}
            names = [name.lower() for name in self.headers]
            status, kind, data = double.answer(self.path, headers, raw, names)
            self.send_response(status)
            if kind is not None:
                self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST

    return Handler
