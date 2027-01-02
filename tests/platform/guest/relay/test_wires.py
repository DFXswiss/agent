"""The guest side of the further programs' wires (``agent_guest.wires``, ADR-1027 sections 7 and 9)."""

from __future__ import annotations

import json

import pytest

from agent_guest.wires import WIRES, WireRefused, WireRequest, wire_for

RESPONSES = {"model": "gpt-6-codex", "store": False, "stream": True, "input": "hi"}


def raw(value: object) -> bytes:
    return json.dumps(value).encode()


def test_the_families_have_their_wires() -> None:
    assert (wire_for("openai").name, wire_for("google").name) == ("openai-responses", "gemini")
    assert wire_for("google").token_headers == ("x-goog-api-key",)
    assert wire_for("openai").token_headers == ()
    assert {wire.gateway_prefix for wire in WIRES.values()} == {"/openai", "/google"}
    with pytest.raises(WireRefused) as error:
        wire_for("claude")
    assert (error.value.status, error.value.code) == (404, "not_found")


def test_a_responses_request_is_checked_and_passes_no_query() -> None:
    assert wire_for("openai").request("/v1/responses", raw(RESPONSES)) == WireRequest("gpt-6-codex", frozenset())


@pytest.mark.parametrize(("retention", "ttl"), [(None, "none"), ("24h", None), ("in_memory", None)])
def test_a_responses_request_names_the_cache_lifetime_it_asks_for(retention: str | None, ttl: str | None) -> None:
    """The wire has no cache mark, so a request asks for no lifetime; a retention of its own is none the prompt cache
    measurement has a class for (guest change ``CACHE-LIFETIME``)."""
    assert wire_for("openai").request("/v1/responses", raw(RESPONSES)).cache_ttl == "none"
    asked = raw({**RESPONSES, "prompt_cache_retention": retention})
    assert wire_for("openai").request("/v1/responses", asked).cache_ttl == ttl


@pytest.mark.parametrize(
    ("path", "body", "status"),
    [
        ("/v1/chat/completions", RESPONSES, 404),
        ("/v1/responses", {**RESPONSES, "store": True}, 400),
        ("/v1/responses", {k: v for k, v in RESPONSES.items() if k != "store"}, 400),
        ("/v1/responses", {**RESPONSES, "stream": False}, 400),
        ("/v1/responses", {**RESPONSES, "model": 5}, 400),
        ("/v1/responses", {**RESPONSES, "model": "bad model"}, 400),
        ("/v1/responses", [1], 400),
    ],
)
def test_a_responses_request_outside_the_wire_is_refused(path: str, body: object, status: int) -> None:
    with pytest.raises(WireRefused) as error:
        wire_for("openai").request(path, raw(body))
    assert error.value.status == status


def test_a_body_that_is_no_json_is_refused() -> None:
    with pytest.raises(WireRefused) as error:
        wire_for("google").request("/v1beta/models/gemini-4-neon:generateContent", b"{")
    assert (error.value.status, error.value.code) == (400, "request_invalid")


@pytest.mark.parametrize("method", ["generateContent", "streamGenerateContent", "countTokens"])
def test_a_gemini_request_takes_the_model_from_the_path(method: str) -> None:
    found = wire_for("google").request(f"/v1beta/models/gemini-4-neon:{method}", raw({"contents": []}))
    assert found == WireRequest("gemini-4-neon", frozenset({"alt"}))


@pytest.mark.parametrize(
    "path", ["/v1beta/models/gemini-4-neon:delete", "/v1/models/gemini-4-neon:generateContent", "/v1beta/models/:x"]
)
def test_a_gemini_route_outside_the_wire_is_not_found(path: str) -> None:
    with pytest.raises(WireRefused) as error:
        wire_for("google").request(path, raw({}))
    assert (error.value.status, error.value.code) == (404, "not_found")


FUNCTION = {"type": "function", "name": "mcp__platform__get_context", "parameters": {}}
CUSTOM = {"type": "custom", "name": "apply_patch"}


@pytest.mark.parametrize(
    "changes",
    [
        {"tools": []},
        {"tools": [FUNCTION, CUSTOM]},
        {"tool_choice": "auto"},
        {"tool_choice": "none"},
        {"tool_choice": "required"},
        {"tool_choice": {"type": "function", "name": "x"}},
        {"tool_choice": None},
    ],
)
def test_a_responses_request_may_offer_the_programs_own_tools(changes: dict[str, object]) -> None:
    assert wire_for("openai").request("/v1/responses", raw({**RESPONSES, **changes})).model == "gpt-6-codex"


@pytest.mark.parametrize(
    "changes",
    [
        {"tools": [FUNCTION, {"type": "web_search"}]},
        {"tools": [{"type": "web_search_preview"}]},
        {"tools": [{"type": "code_interpreter", "container": {"type": "auto"}}]},
        {"tools": [{"type": "mcp", "server_url": "https://example.com/mcp"}]},
        {"tools": [{"type": "local_shell"}]},
        {"tools": [{"type": "file_search"}]},
        {"tools": ["function"]},
        {"tools": [{}]},
        {"tools": {"type": "function"}},
        {"tools": None},
        {"tool_choice": {"type": "web_search"}},
        {"tool_choice": "web_search"},
        {"tool_choice": 1},
    ],
)
def test_a_responses_request_with_a_tool_the_provider_runs_is_refused(changes: dict[str, object]) -> None:
    with pytest.raises(WireRefused) as error:
        wire_for("openai").request("/v1/responses", raw({**RESPONSES, **changes}))
    assert (error.value.status, error.value.code) == (400, "request_invalid")


INNER = {"type": "function", "name": "get_context", "description": "", "strict": False, "parameters": {}}
NAMESPACE = {"type": "namespace", "name": "mcp__platform", "description": "platform", "tools": [INNER, CUSTOM]}
"""The platform's MCP tools as the second program's pinned version offers them: one namespace of local tools."""


@pytest.mark.parametrize(
    "tools",
    [
        [NAMESPACE],
        [FUNCTION, CUSTOM, NAMESPACE],
        [{**NAMESPACE, "tools": [INNER]}],
        [NAMESPACE, {**NAMESPACE, "name": "other"}],
    ],
)
def test_a_namespace_of_local_tools_only_is_offered(tools: list[object]) -> None:
    assert wire_for("openai").request("/v1/responses", raw({**RESPONSES, "tools": tools})).model == "gpt-6-codex"


@pytest.mark.parametrize(
    "namespace",
    [
        {**NAMESPACE, "tools": [INNER, {"type": "web_search"}]},
        {**NAMESPACE, "tools": [{"type": "file_search", "vector_store_ids": ["v"]}]},
        {**NAMESPACE, "tools": [{"type": "code_interpreter", "container": {"type": "auto"}}]},
        {**NAMESPACE, "tools": [{"type": "mcp", "server_url": "https://example.com/mcp"}]},
        {**NAMESPACE, "tools": [{"type": "local_shell"}]},
        {**NAMESPACE, "tools": [{"type": "no-such-type"}]},
        {**NAMESPACE, "tools": [INNER, NAMESPACE]},  # no namespace inside a namespace
        {**NAMESPACE, "tools": []},
        {**NAMESPACE, "tools": None},
        {**NAMESPACE, "tools": {"type": "function"}},
        {**NAMESPACE, "tools": ["function"]},
        {**NAMESPACE, "tools": [{}]},
        {k: v for k, v in NAMESPACE.items() if k != "tools"},
        {k: v for k, v in NAMESPACE.items() if k != "name"},
        {**NAMESPACE, "name": ""},
        {**NAMESPACE, "name": 7},
    ],
)
def test_a_namespace_with_a_provider_run_or_malformed_tool_is_refused(namespace: dict[str, object]) -> None:
    with pytest.raises(WireRefused) as error:
        wire_for("openai").request("/v1/responses", raw({**RESPONSES, "tools": [FUNCTION, namespace]}))
    assert (error.value.status, error.value.code) == (400, "request_invalid")


def test_a_namespace_is_no_tool_choice() -> None:
    with pytest.raises(WireRefused) as error:
        wire_for("openai").request("/v1/responses", raw({**RESPONSES, "tools": [NAMESPACE], "tool_choice": NAMESPACE}))
    assert (error.value.status, error.value.code) == (400, "request_invalid")


GEMINI = "/v1beta/models/gemini-4-neon-high:streamGenerateContent"


@pytest.mark.parametrize(
    "tools",
    [
        [{"functionDeclarations": [{"name": "run"}]}],
        [{"function_declarations": []}, {"functionDeclarations": []}],
        [{}],
        [],
    ],
)
def test_a_gemini_request_may_offer_function_declarations(tools: list[object]) -> None:
    assert wire_for("google").request(GEMINI, raw({"contents": [], "tools": tools})).model == "gemini-4-neon-high"


@pytest.mark.parametrize(
    "body",
    [
        {"tools": [{"googleSearch": {}}]},
        {"tools": [{"functionDeclarations": [], "codeExecution": {}}]},
        {"tools": [{"urlContext": {}}]},
        {"tools": [{"google_search_retrieval": {}}]},
        {"tools": ["functionDeclarations"]},
        {"tools": {"functionDeclarations": []}},
        {"tool_choice": {"type": "googleSearch"}},
    ],
)
def test_a_gemini_request_with_a_tool_the_provider_runs_is_refused(body: dict[str, object]) -> None:
    with pytest.raises(WireRefused) as error:
        wire_for("google").request(GEMINI, raw({"contents": [], **body}))
    assert (error.value.status, error.value.code) == (400, "request_invalid")


def test_token_counts_journal_no_usage() -> None:
    wire = wire_for("google")
    assert wire.counts_usage("/v1beta/models/m:streamGenerateContent")
    assert not wire.counts_usage("/v1beta/models/m:countTokens")
