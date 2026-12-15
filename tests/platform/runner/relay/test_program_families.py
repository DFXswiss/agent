"""The families of ADR-1027 as plug-ins of the central relay (``agent_runner.relay.program_families``).

The relay's registry is used as it is (``families``, ``wires``), and also stood in for by doubles with its interface:
``wires.WIRES`` and ``families.register(Family(name, wire, {kind: Injection(credential_kind, upstream, headers)}))``,
which refuses a family whose wire is not in the wire table. The executor opens such a family's record only from the
records sealed to it (``central_models.records``); the request service of an installation with the relay's settings
takes the central handlers.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner import registry as runner_registry
from agent_runner.central_models import handlers as central_handlers
from agent_runner.central_models import records
from agent_runner.credentials import cache as credentials_cache
from agent_runner.model import orders
from agent_runner.relay import families, wires
from agent_runner.relay import program_families as rf
from agent_runner.relay import tasks as relay_tasks
from agent_runner.relay.resolver import ExecutorResolver
from agent_runner.requests import service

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


@pytest.fixture
def relay_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """The relay's own registry and wire table as before the registration at the end of `families`, restored after
    the test."""
    mine = {"openai", "google"}
    monkeypatch.setattr(families, "FAMILIES", {k: v for k, v in families.FAMILIES.items() if k not in mine})
    monkeypatch.setattr(wires, "WIRES", {k: v for k, v in wires.WIRES.items() if k not in rf.WIRES})


def test_every_relay_of_this_release_serves_both_families() -> None:
    """`families` enters them once it is complete: no relay of this release runs without them."""
    assert families.FAMILIES["openai"].wire is rf.OPENAI_RESPONSES
    assert families.FAMILIES["google"].wire is rf.GEMINI
    assert wires.WIRES["openai-responses"] is rf.OPENAI_RESPONSES


def test_the_families_enter_the_relays_own_registry_once(relay_registry: None) -> None:
    """`ensure_registered` with #1030's `families` and `wires`: the relay finds the API-key injection of both
    families, no subscription injection (the owner's open point), and a second call changes nothing."""
    assert families.injection("openai", "api_key") is None
    rf.ensure_registered(families, wires)
    rf.ensure_registered(families, wires)  # the build of a second relay in the same process
    for family, kind, upstream, wire in (
        ("openai", "openai_api_key", "MODEL_UPSTREAM_OPENAI", "openai-responses"),
        ("google", "google_api_key", "MODEL_UPSTREAM_GOOGLE", "gemini"),
    ):
        found = families.injection(family, "api_key")
        assert found is not None
        assert (found.credential_kind, found.upstream) == (kind, upstream)
        assert families.injection(family, "subscription") is None
        assert families.FAMILIES[family].wire is wires.WIRES[wire]
    assert families.injection("claude", "api_key") is not None  # the relay's own families stay
    # the relay strips the session's own credential headers and adds only the injection
    headers = families.upstream_headers(
        [("x-goog-api-key", "session-token"), ("authorization", "Bearer grant"), ("content-type", "application/json")],
        families.injection("google", "api_key"),  # type: ignore[arg-type]
        families.Secret("provider-key"),
    )
    assert headers == [("content-type", "application/json"), ("x-goog-api-key", "provider-key")]


def test_the_upstream_of_each_family(relay_registry: None) -> None:
    context = SimpleNamespace(config=SimpleNamespace(model_upstream_google="https://google.example/"))
    assert rf.upstream(context, "MODEL_UPSTREAM_OPENAI") == "https://api.openai.com"
    assert rf.upstream(context, "MODEL_UPSTREAM_GOOGLE") == "https://google.example"
    assert rf.upstream(context, "MODEL_UPSTREAM_ANTHROPIC") is None
    resolver = ExecutorResolver(context, platform_key=lambda: None, sealed=lambda _owner, _use, _org: False)
    rf.ensure_registered(families, wires)
    injection = families.injection("openai", "api_key")
    assert injection is not None
    assert resolver.upstream(injection) == "https://api.openai.com"


def _listed(source: str | None = "own") -> Any:
    access = {"seq": 1, "kind": "api_key", "source": source}
    return SimpleNamespace(owner_id="owner-1", org_id="org-1", access=access)


@pytest.mark.parametrize(
    ("opened", "expected"),
    [
        ({"key": "provider-key"}, "provider-key"),
        (records.Unavailable("missing"), orders.ABSENT),
        (records.Unavailable("invalid"), orders.UNREADABLE),
        (records.NotCentral(), orders.ORDER_INVALID),
        ({"key": ""}, orders.UNREADABLE),
    ],
)
def test_the_executor_opens_the_record_sealed_to_it_never_a_runner_credential(
    relay_registry: None, monkeypatch: pytest.MonkeyPatch, opened: Any, expected: str
) -> None:
    """ADR-1027 in the relay: the owner's record of the pinned kind comes from `central_models.records` (sealed only
    to the central executors), never from the runner's credential cache."""
    asked: list[tuple[str, str]] = []

    async def from_records(_context: Any, owner: str, kind: str) -> dict[str, Any]:
        asked.append((owner, kind))
        if isinstance(opened, Exception):
            raise opened
        return dict(opened)

    def never(*_args: Any) -> Any:
        raise AssertionError("the runner's credential cache was asked")

    monkeypatch.setattr(records, "opened", from_records)
    monkeypatch.setattr(credentials_cache, "opened", never)
    rf.ensure_registered(families, wires)
    resolver = ExecutorResolver(SimpleNamespace(), platform_key=lambda: None, sealed=lambda _owner, _use, _org: False)
    injection = families.injection("openai", "api_key")
    assert injection is not None
    found = asyncio.run(resolver.secret(_listed(), injection))
    assert asked == [("owner-1", "openai_api_key")]
    if isinstance(found, families.Secret):
        assert (found.value, dict(found.fields)) == (expected, {"owner_id": "owner-1"})
    else:
        assert found == expected


@pytest.mark.parametrize("source", ["shared", "file", None])
def test_only_an_own_order_names_such_a_record(
    relay_registry: None, monkeypatch: pytest.MonkeyPatch, source: str | None
) -> None:
    async def never(*_args: Any) -> Any:
        raise AssertionError("a record was opened")

    monkeypatch.setattr(records, "opened", never)
    rf.ensure_registered(families, wires)
    resolver = ExecutorResolver(SimpleNamespace(), platform_key=lambda: None, sealed=lambda _owner, _use, _org: False)
    injection = families.injection("google", "api_key")
    assert injection is not None
    assert asyncio.run(resolver.secret(_listed(source), injection)) == orders.ORDER_INVALID


@pytest.mark.parametrize("configured", [True, False])
def test_the_central_handlers_join_only_an_installation_with_the_relays_settings(
    monkeypatch: pytest.MonkeyPatch, configured: bool
) -> None:
    """The request service of an installation that can become a central executor takes `model.check` and
    `model.login` (each refuses while no certificate names the device); every other runner has none of them."""
    monkeypatch.setattr(runner_registry, "request_handlers", lambda _package: {"credential.check": object()})
    monkeypatch.setattr(relay_tasks, "configured", lambda _context: configured)
    found = service.handlers_for(SimpleNamespace(host=SimpleNamespace(package="agent_runner")))
    expected = {"credential.check"} | (set(central_handlers.HANDLERS) if configured else set())
    assert set(found) == expected
    if configured:
        assert found["model.check"] is central_handlers.model_check
        assert found["model.login"] is central_handlers.model_login  # only the central handler's (`program.login`)


@pytest.mark.parametrize("wire", [rf.OPENAI_RESPONSES, rf.GEMINI])
def test_a_refusal_of_the_plan_is_read_from_an_error_answer_only(wire: Any) -> None:
    refused = json.dumps({"error": {"message": "The caller Does Not Have Access To Model x."}}).encode()
    assert wire.refusal_of(403, refused) == rf.MODEL_NOT_IN_PLAN
    assert wire.refusal_of(200, refused) is None
    assert wire.refusal_of(429, json.dumps({"error": {"message": "quota"}}).encode()) is None
    for body in (b"{", b"[]", b'{"error": "x"}', b'{"error": {"message": 1}}'):
        assert wire.refusal_of(400, body) is None
