"""The families of ADR-1027 as plug-ins of the central relay's registry (``agent_runner.model.relay_families``).

The relay's registry (#1030) is stood in for by doubles with its interface: ``wires.WIRES`` and
``families.register(Family(name, wire, {kind: Injection(credential_kind, upstream, headers)}))``, which refuses a
family whose wire is not in the wire table.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.model import relay_families as rf

NOW = datetime(2026, 12, 12, tzinfo=UTC)


@dataclass(frozen=True)
class Injection:
    credential_kind: str
    upstream: str
    headers: Any
    betas: tuple[str, ...] = ()


@dataclass(frozen=True)
class Family:
    name: str
    wire: Any
    kinds: dict[str, Injection] = field(default_factory=dict)


def registry() -> tuple[Any, Any]:
    wires = SimpleNamespace(WIRES={"anthropic-messages": object()})
    found: dict[str, Family] = {}

    def register(family: Family) -> None:
        if family.name in found:
            raise ValueError("exists")
        if family.wire.name not in wires.WIRES:
            raise ValueError("unknown wire")
        found[family.name] = family

    families = SimpleNamespace(Family=Family, Injection=Injection, register=register, FAMILIES=found)
    return families, wires


def test_register_enters_both_families_with_only_the_api_key_injections() -> None:
    families, wires = registry()
    rf.register(families, wires)
    assert set(wires.WIRES) == {"anthropic-messages", "openai-responses", "gemini"}
    openai, google = families.FAMILIES["openai"], families.FAMILIES["google"]
    assert (openai.wire.name, google.wire.name) == ("openai-responses", "gemini")
    assert set(openai.kinds) == set(google.kinds) == {"api_key"}  # subscription: the owner's open point
    assert (openai.kinds["api_key"].credential_kind, openai.kinds["api_key"].upstream) == (
        "openai_api_key",
        "MODEL_UPSTREAM_OPENAI",
    )
    assert (google.kinds["api_key"].credential_kind, google.kinds["api_key"].upstream) == (
        "google_api_key",
        "MODEL_UPSTREAM_GOOGLE",
    )
    secret = SimpleNamespace(value="k-not-real")
    assert openai.kinds["api_key"].headers(secret) == [("authorization", "Bearer k-not-real")]
    assert google.kinds["api_key"].headers(secret) == [("x-goog-api-key", "k-not-real")]
    with pytest.raises(ValueError, match="exists"):
        rf.register(families, wires)


def test_the_responses_wire() -> None:
    wire = rf.OPENAI_RESPONSES
    assert wire.route("POST", "/v1/responses")
    assert not wire.route("GET", "/v1/responses")
    assert not wire.route("POST", "/v1/chat/completions")
    assert wire.model_of("/v1/responses", b'{"model": "gpt-6"}') == "gpt-6"
    for body in (b'{"model": "bad model"}', b'{"model": 5}', b"[]", b"{", b"\xff"):
        assert wire.model_of("/v1/responses", body) is None
    assert wire.windows({"x": "y"}, NOW) == []
    assert json.loads(wire.error(503, "combination_unavailable", "m")) == {
        "error": {"message": "m", "type": "combination_unavailable", "code": "combination_unavailable"}
    }


def test_the_gemini_wire() -> None:
    wire = rf.GEMINI
    for method in ("generateContent", "streamGenerateContent", "countTokens"):
        assert wire.route("POST", f"/v1beta/models/gemini-4-neon-high:{method}")
        assert wire.model_of(f"/v1beta/models/gemini-4-neon-high:{method}", b"") == "gemini-4-neon-high"
    assert not wire.route("POST", "/v1beta/models/gemini-4-neon-high:delete")
    assert not wire.route("GET", "/v1beta/models/gemini-4-neon-high:generateContent")
    assert wire.model_of("/v1/models/x:generateContent", b"") is None
    assert wire.windows({}, NOW) == []
    assert json.loads(wire.error(429, "RESOURCE_EXHAUSTED", "m")) == {
        "error": {"code": 429, "message": "m", "status": "RESOURCE_EXHAUSTED"}
    }


@pytest.mark.parametrize("wire", [rf.OPENAI_RESPONSES, rf.GEMINI])
def test_a_refusal_of_the_plan_is_read_from_an_error_answer_only(wire: Any) -> None:
    refused = json.dumps({"error": {"message": "The caller Does Not Have Access To Model x."}}).encode()
    assert wire.refusal_of(403, refused) == rf.MODEL_NOT_IN_PLAN
    assert wire.refusal_of(200, refused) is None
    assert wire.refusal_of(429, json.dumps({"error": {"message": "quota"}}).encode()) is None
    for body in (b"{", b"[]", b'{"error": "x"}', b'{"error": {"message": 1}}'):
        assert wire.refusal_of(400, body) is None
