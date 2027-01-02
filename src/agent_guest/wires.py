"""The guest side of the wires of the further agent programs (ADR-1027 sections 7 and 9).

A *wire* is the HTTP protocol between an agent program and its provider family. The central model relay of ADR-538
section 3 (pull request #1030) owns the upstream: the grant, the access order, the credential injection, streaming and
reporting. The guest gateway's part of a wire is only what it checks before a request leaves the VM; this module holds
that part for the two further families, as plug-ins the gateway's per-family interface of #1030 takes:

* ``openai-responses`` (program ``codex-app-server``) - route ``POST /v1/responses``; the body is a JSON object with a
  string ``model``, ``store`` false (the provider keeps no conversation) and ``stream`` true, as the program sends it
  with its model provider pointed at ``http://127.0.0.1:7700/model/openai/v1`` (carried over from #431 by
  joshuakrueger-dfx); no query parameter is passed on.
* ``gemini`` (program ``antigravity-cli``) - routes ``POST /v1beta/models/<model>:generateContent``,
  ``:streamGenerateContent`` and ``:countTokens``, the model in the path; only ``alt`` (``alt=sse``) is passed on. The
  program reaches it only in its API-key mode (settings ``modelProvider`` ``gemini``, ``GOOGLE_GEMINI_BASE_URL``
  ``http://127.0.0.1:7700/model/google``), the only mode that can be pointed at a gateway; it sends the session token
  as ``x-goog-api-key``.

On both wires the request may offer the model only tools the program itself executes (``RESPONSES_LOCAL_TOOLS``, also
grouped in a ``namespace`` of them only, ``RESPONSES_NAMESPACE``; ``GEMINI_LOCAL_TOOLS``): a tool the provider runs -
web search, code execution, a remote MCP server - would act outside the session sandbox and is refused
(``_local_tools``; ATK-04/05/08 of the program's attack-suite gate, ``agent_doubles.atk.programs``).

Interface:

* ``WIRES`` - family -> ``Wire``; ``wire_for(family)``
* ``Wire.request(path, body) -> WireRequest`` - the checked request (model, forwarded query keys, the cache lifetime it
  asks for) or ``WireRefused`` with an HTTP status and code
* ``Wire.token_headers`` - where the program carries the session token besides ``Authorization: Bearer``
* ``Wire.counts_usage(path)`` - whether the gateway journals ``usage`` for the route (``countTokens`` bills nothing)

Pure module, standard library only.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass

NO_CACHE_MARK = "none"
"""The ``cache_ttl`` of a request without a cache mark: on these wires the provider caches a prompt by itself."""
CACHE_RETENTION = "prompt_cache_retention"
"""The field in which a Responses request may ask for a retention of its own, whose values are none of the lifetimes the
prompt cache measurement knows."""


class WireRefused(ValueError):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class WireRequest:
    model: str
    forwarded_query: frozenset[str]
    cache_ttl: str | None = NO_CACHE_MARK
    """The cache lifetime the request asks for, for the prompt cache measurement (guest change ``CACHE-LIFETIME``,
    ``gateway.Gateway.measured``): ``NO_CACHE_MARK``, or None when it asks for one in another form, which the
    measurement has no class for."""


@dataclass(frozen=True)
class Wire:
    name: str
    family: str
    gateway_prefix: str
    """The program's base below the gateway's ``/model`` (``/openai/v1`` for the Responses wire is ``/openai``)."""
    token_headers: tuple[str, ...]

    def request(self, path: str, raw: bytes) -> WireRequest:
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise WireRefused(400, "request_invalid")
        if self.name == "openai-responses":
            model = body.get("model")
            if path != "/v1/responses":
                raise WireRefused(404, "not_found")
            if not isinstance(model, str) or not MODEL_RE.fullmatch(model):
                raise WireRefused(400, "request_invalid")
            if body.get("store") is not False or body.get("stream") is not True:
                raise WireRefused(400, "request_invalid")
            _local_tools(body, _responses_offer)
            return WireRequest(model, frozenset(), NO_CACHE_MARK if body.get(CACHE_RETENTION) is None else None)
        match = GEMINI_PATH_RE.fullmatch(path)
        if match is None:
            raise WireRefused(404, "not_found")
        _local_tools(body, _gemini_tool)
        return WireRequest(match.group(1), frozenset({"alt"}))

    def counts_usage(self, path: str) -> bool:
        return not path.endswith(":countTokens")


RESPONSES_LOCAL_TOOLS = frozenset({"function", "custom"})
"""Responses tool types the program itself executes (its function tools - the platform's MCP tools among them - and
its freeform file edit): every other type runs at the provider, outside the session sandbox (``web_search``,
``file_search``, ``code_interpreter``, ``computer_use_preview``, ``image_generation``, remote ``mcp``) or is the
program's command execution (``local_shell``)."""
GEMINI_LOCAL_TOOLS = frozenset({"functionDeclarations", "function_declarations"})
"""Gemini tool fields the program itself executes (function declarations); every other field (``googleSearch``,
``urlContext``, ``codeExecution``, ``computerUse`` and the like) runs at the provider, outside the session sandbox."""
RESPONSES_LOCAL_CHOICES = frozenset({"none", "auto", "required"})
RESPONSES_NAMESPACE = "namespace"
"""A group of tools under one name, as the second program's pinned version offers the platform's MCP tools
(``mcp__platform``, ADR-1027 amendment of 2026-12-13): it is local only when it has a name and at least one tool and
every tool in it is of ``RESPONSES_LOCAL_TOOLS`` - a namespace inside a namespace, a provider-run tool or a malformed
entry in it refuses the request."""


def _responses_tool(tool: object) -> bool:
    return isinstance(tool, dict) and tool.get("type") in RESPONSES_LOCAL_TOOLS


def _responses_offer(tool: object) -> bool:
    """A tool the request offers: a local tool, or a namespace of local tools only (``RESPONSES_NAMESPACE``)."""
    if _responses_tool(tool):
        return True
    if not isinstance(tool, dict) or tool.get("type") != RESPONSES_NAMESPACE:
        return False
    name, inner = tool.get("name"), tool.get("tools")
    return (
        isinstance(name, str)
        and bool(name)
        and isinstance(inner, list)
        and bool(inner)
        and all(_responses_tool(item) for item in inner)
    )


def _gemini_tool(tool: object) -> bool:
    return isinstance(tool, dict) and set(tool) <= GEMINI_LOCAL_TOOLS


def _local_tools(body: Mapping[str, object], local: Callable[[object], bool]) -> None:
    """ATK-04/05/08 on the further wires (as ADR-064 refuses ``mcp_servers`` on Claude Code's): a request that offers
    the model a tool run by the provider instead of the program - web search, code execution, a remote MCP server - is
    ``400 request_invalid``, as is a ``tool_choice`` that forces one (Responses: a mode or a function/custom tool)."""
    tools = body.get("tools", [])
    if not isinstance(tools, list) or not all(local(tool) for tool in tools):
        raise WireRefused(400, "request_invalid")
    choice = body.get("tool_choice")
    if choice is None or (isinstance(choice, str) and choice in RESPONSES_LOCAL_CHOICES) or _responses_tool(choice):
        return
    raise WireRefused(400, "request_invalid")


MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}")
GEMINI_PATH_RE = re.compile(
    r"/v1beta/models/([A-Za-z0-9][A-Za-z0-9._-]{0,127}):(generateContent|streamGenerateContent|countTokens)"
)
WIRES: Mapping[str, Wire] = {
    "openai": Wire("openai-responses", "openai", "/openai", ()),
    "google": Wire("gemini", "google", "/google", ("x-goog-api-key",)),
}


def wire_for(family: str) -> Wire:
    found = WIRES.get(family)
    if found is None:
        raise WireRefused(404, "not_found")
    return found
