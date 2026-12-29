"""The families of ADR-1027 as plug-ins of the central relay (``agent_runner.relay.program_families``).

The relay's registry is used as it is (``families``, ``wires``), and also stood in for by doubles with its interface:
``wires.WIRES`` and ``families.register(Family(name, wire, {kind: Injection(credential_kind, upstream, headers)}))``,
which refuses a family whose wire is not in the wire table. The executor opens a ``google`` record only from the
records sealed to it (``central_models.records``) and the second program's (``openai``) records only as the owner's
records under ``CK``, exactly as the first program's (``credentials.cache``; ADR-538 section 3 as amended); the request
service of an installation with the relay's settings takes the central handlers.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner import registry as runner_registry
from agent_runner.central_models import handlers as central_handlers
from agent_runner.central_models import records
from agent_runner.credentials import cache as credentials_cache
from agent_runner.model import access, orders, provision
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
    paths: tuple[tuple[str, str], ...] = ()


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


def test_register_enters_both_families_with_their_injections() -> None:
    """`google` serves only its API key (its subscription is the owner's open point); the second program's family
    serves both own records, as the first program's family does (owner decision of 2026-12-14)."""
    families, wires = registry()
    rf.register(families, wires)
    assert set(wires.WIRES) == {"anthropic-messages", "openai-responses", "gemini"}
    openai, google = families.FAMILIES["openai"], families.FAMILIES["google"]
    assert (openai.wire.name, google.wire.name) == ("openai-responses", "gemini")
    assert set(google.kinds) == {"api_key"}  # subscription: the owner's open point
    assert set(openai.kinds) == {"api_key", "subscription"}
    assert (openai.kinds["api_key"].credential_kind, openai.kinds["api_key"].upstream) == (
        "openai_api_key",
        "MODEL_UPSTREAM_OPENAI",
    )
    assert (openai.kinds["subscription"].credential_kind, openai.kinds["subscription"].upstream) == (
        "openai_subscription",
        "MODEL_UPSTREAM_OPENAI_SUBSCRIPTION",
    )
    assert (google.kinds["api_key"].credential_kind, google.kinds["api_key"].upstream) == (
        "google_api_key",
        "MODEL_UPSTREAM_GOOGLE",
    )
    secret = SimpleNamespace(value="k-not-real", fields={"owner_id": "o", "account_id": "acct-1"})
    assert openai.kinds["api_key"].headers(secret) == [("authorization", "Bearer k-not-real")]
    assert openai.kinds["subscription"].headers(secret) == [
        ("authorization", "Bearer k-not-real"),
        ("chatgpt-account-id", "acct-1"),
    ]
    assert google.kinds["api_key"].headers(secret) == [("x-goog-api-key", "k-not-real")]
    # no injection without the login's account: nothing is sent in place of it
    with pytest.raises(ValueError, match="account"):
        openai.kinds["subscription"].headers(SimpleNamespace(value="k-not-real", fields={"owner_id": "o"}))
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
    families, the subscription injection of the second program's family only (`google`'s is the owner's open point),
    and a second call changes nothing."""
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
        assert found.upstream_path("/v1/responses") == "/v1/responses"  # an API key keeps the wire's path
        assert families.FAMILIES[family].wire is wires.WIRES[wire]
    assert families.injection("google", "subscription") is None
    subscription = families.injection("openai", "subscription")
    assert subscription is not None
    assert (subscription.credential_kind, subscription.upstream) == (
        "openai_subscription",
        "MODEL_UPSTREAM_OPENAI_SUBSCRIPTION",
    )
    assert subscription.upstream_path("/v1/responses") == "/responses"  # the direct path's backend path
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
    # the second program's upstreams are no setting of the executor: the resolver takes the direct path's base
    assert rf.upstream(context, "MODEL_UPSTREAM_OPENAI") is None
    assert rf.upstream(context, "MODEL_UPSTREAM_GOOGLE") == "https://google.example"
    assert rf.upstream(context, "MODEL_UPSTREAM_ANTHROPIC") is None
    resolver = ExecutorResolver(context, platform_key=lambda: None, sealed=lambda _owner, _use, _org: False)
    rf.ensure_registered(families, wires)
    injection = families.injection("openai", "api_key")
    assert injection is not None
    assert resolver.upstream(injection) == "https://api.openai.com"
    assert resolver.upstream(injection) == access.upstream_of(context, provision.OPENAI, "api_key")
    # the subscription login goes where its direct path goes: the fixed base, no setting of the executor
    subscription = families.injection("openai", "subscription")
    assert subscription is not None
    assert rf.upstream(context, "MODEL_UPSTREAM_OPENAI_SUBSCRIPTION") is None
    assert resolver.upstream(subscription) == "https://chatgpt.com/backend-api/codex"
    assert resolver.upstream(subscription) == access.upstream_of(context, provision.OPENAI, "subscription")


def test_the_upstreams_follow_the_direct_paths_table(relay_registry: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """One table for both paths: a change of the direct path's base (`model.access.UPSTREAMS`) moves the relay too."""
    rf.ensure_registered(families, wires)
    monkeypatch.setitem(access.UPSTREAMS, (provision.OPENAI, "api_key"), "http://127.0.0.1:9/key/")
    monkeypatch.setitem(access.UPSTREAMS, (provision.OPENAI, "subscription"), "http://127.0.0.1:9/login/")
    resolver = ExecutorResolver(SimpleNamespace(), platform_key=lambda: None, sealed=lambda _owner, _use, _org: False)
    for kind, expected in (("api_key", "http://127.0.0.1:9/key"), ("subscription", "http://127.0.0.1:9/login")):
        injection = families.injection("openai", kind)
        assert injection is not None
        assert resolver.upstream(injection) == expected


def test_the_subscription_path_is_the_direct_paths_own_table() -> None:
    """The relay sends the login to the backend path of the guest's direct form, read from that table (no copy)."""
    from agent_guest import relay_gateway  # noqa: PLC0415

    derived = tuple(
        sorted(
            (path, target)
            for (wire, kind, path), target in relay_gateway.UPSTREAM_PATHS.items()
            if (wire, kind) == ("openai-responses", "subscription")
        )
    )
    assert derived == rf.SUBSCRIPTION_PATHS
    assert rf.SUBSCRIPTION_PATHS == (("/v1/responses", "/responses"),)
    assert relay_gateway.UPSTREAM_PATHS[("openai-responses", "subscription", "/v1/responses")] == "/responses"


def test_the_central_and_the_own_kinds_do_not_overlap() -> None:
    """A kind is opened either from the records sealed only to the central executors or as the owner's record under
    `CK`, never both: the second program's kinds are never central, and every kind of its injections is an own kind."""
    assert rf.KINDS.isdisjoint(rf.OWN_KINDS)
    assert {"openai_api_key", "openai_subscription"} == rf.OWN_KINDS
    assert {injection.credential_kind for injection in families.FAMILIES["openai"].kinds.values()} == rf.OWN_KINDS


def _listed(source: str | None = "own", kind: str = "api_key") -> Any:
    access = {"seq": 1, "kind": kind, "source": source}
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
    """ADR-1027 in the relay: the owner's record of the relay-only family (`google`) comes from
    `central_models.records` (sealed only to the central executors), never from the runner's credential cache. (The
    second program's family left these records on 2026-12-14: its own records are under `CK`, next tests.)"""
    asked: list[tuple[str, str]] = []

    async def from_records(_context: Any, owner: str, kind: str) -> dict[str, Any]:
        asked.append((owner, kind))
        if isinstance(opened, Exception):
            raise opened
        return dict(opened)

    def never(*_args: Any) -> Any:
        raise AssertionError("the runner's credential cache was asked")

    monkeypatch.setattr(records, "opened", from_records)
    monkeypatch.setattr(credentials_cache, "opened_header", never)
    monkeypatch.setattr(credentials_cache, "opened_copy", never)
    rf.ensure_registered(families, wires)
    resolver = ExecutorResolver(SimpleNamespace(), platform_key=lambda: None, sealed=lambda _owner, _use, _org: False)
    injection = families.injection("google", "api_key")
    assert injection is not None
    found = asyncio.run(resolver.secret(_listed(), injection))
    assert asked == [("owner-1", "google_api_key")]
    if isinstance(found, families.Secret):
        assert (found.value, dict(found.fields)) == (expected, {"owner_id": "owner-1"})
    else:
        assert found == expected


@pytest.mark.parametrize("source", ["shared", "file", None])
@pytest.mark.parametrize(("family", "kind"), [("google", "api_key"), ("openai", "api_key"), ("openai", "subscription")])
def test_only_an_own_order_names_such_a_record(
    relay_registry: None, monkeypatch: pytest.MonkeyPatch, source: str | None, family: str, kind: str
) -> None:
    async def never(*_args: Any) -> Any:
        raise AssertionError("a record was opened")

    def never_cached(*_args: Any) -> Any:
        raise AssertionError("a record was opened")

    monkeypatch.setattr(records, "opened", never)
    monkeypatch.setattr(credentials_cache, "opened_header", never_cached)
    monkeypatch.setattr(credentials_cache, "opened_copy", never_cached)
    rf.ensure_registered(families, wires)
    resolver = ExecutorResolver(SimpleNamespace(), platform_key=lambda: None, sealed=lambda _owner, _use, _org: False)
    injection = families.injection(family, kind)
    assert injection is not None
    assert asyncio.run(resolver.secret(_listed(source, kind), injection)) == orders.ORDER_INVALID


def _ck_record(monkeypatch: pytest.MonkeyPatch, body: dict[str, Any] | Exception, asked: list[tuple[str, str]]) -> None:
    """The owner's record under `CK` as the executor's credential cache opens it (`credentials.cache.opened_copy`);
    the records sealed only to the central executors must never be asked for it."""

    @asynccontextmanager
    async def from_cache(_context: Any, owner: str, kind: str) -> AsyncIterator[tuple[dict[str, Any], dict[str, Any]]]:
        asked.append((owner, kind))
        if isinstance(body, Exception):
            raise body
        yield {"header": {"id": "record-1", "version": 1}, "sig": "signature-1"}, dict(body)

    async def never(*_args: Any) -> Any:
        raise AssertionError("a record sealed only to the central executors was asked")

    monkeypatch.setattr(credentials_cache, "opened_copy", from_cache)
    monkeypatch.setattr(records, "opened", never)


@pytest.mark.parametrize(
    ("kind", "body", "expected"),
    [
        ("api_key", {"key": "provider-key"}, ("provider-key", {"owner_id": "owner-1", "record_id": "record-1"})),
        (
            "subscription",
            {"token": "access-token", "account_id": "acct-1"},
            ("access-token", {"owner_id": "owner-1", "record_id": "record-1", "account_id": "acct-1"}),
        ),
        ("api_key", credentials_cache.CredentialUnavailable("missing"), orders.ABSENT),
        ("subscription", credentials_cache.CredentialUnavailable("missing"), orders.ABSENT),
        ("api_key", credentials_cache.CredentialUnavailable("key_missing"), orders.UNREADABLE),
        ("subscription", credentials_cache.CredentialUnavailable("invalid"), orders.UNREADABLE),
        ("api_key", {"key": ""}, orders.UNREADABLE),
        ("api_key", {"other": 1}, orders.UNREADABLE),
        ("subscription", {"token": "access-token"}, orders.UNREADABLE),  # a login without its account
        ("subscription", {"token": "access-token", "account_id": "bad account"}, orders.UNREADABLE),
        ("subscription", {"account_id": "acct-1"}, orders.UNREADABLE),
    ],
)
def test_the_second_programs_records_open_as_the_owners_records_under_ck(
    relay_registry: None, monkeypatch: pytest.MonkeyPatch, kind: str, body: Any, expected: Any
) -> None:
    """ADR-538 section 3 as amended 2026-12-14 ("the relay opens them as it opens the Claude records"): an `own`
    order of the family `openai` opens the owner's record under `CK` through the executor's credential cache - the
    path of the first program's own records, with its refusals - never a record sealed only to the central
    executors."""
    asked: list[tuple[str, str]] = []
    _ck_record(monkeypatch, body, asked)
    rf.ensure_registered(families, wires)
    resolver = ExecutorResolver(SimpleNamespace(), platform_key=lambda: None, sealed=lambda _owner, _use, _org: False)
    injection = families.injection("openai", kind)
    assert injection is not None
    found = asyncio.run(resolver.secret(_listed("own", kind), injection))
    assert asked == [("owner-1", f"openai_{kind}")]
    if isinstance(found, families.Secret):
        assert (found.value, dict(found.fields)) == expected
        assert found.value not in repr(found)
    else:
        assert found == expected


def test_the_first_and_the_second_programs_own_records_take_one_path(
    relay_registry: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same opening for both programs' own records: the same cache call, the same refusal for the same failure."""
    rf.ensure_registered(families, wires)
    resolver = ExecutorResolver(SimpleNamespace(), platform_key=lambda: None, sealed=lambda _owner, _use, _org: False)
    for failure, reason in (("missing", orders.ABSENT), ("key_missing", orders.UNREADABLE)):
        results = []
        for family, kind in (("claude", "api_key"), ("openai", "api_key"), ("claude", "subscription")):
            asked: list[tuple[str, str]] = []
            _ck_record(monkeypatch, credentials_cache.CredentialUnavailable(failure), asked)
            injection = families.injection(family, kind)
            assert injection is not None
            results.append(asyncio.run(resolver.secret(_listed("own", kind), injection)))
            assert asked == [("owner-1", injection.credential_kind)]
        assert results == [reason, reason, reason]


def test_the_relay_injects_the_second_programs_login_and_strips_the_sessions_own(relay_registry: None) -> None:
    """Only the relay's injection carries the login: the session's own `authorization` (the grant) and any
    `chatgpt-account-id` it sends are removed, the opened token and the record's account are added."""
    rf.ensure_registered(families, wires)
    injection = families.injection("openai", "subscription")
    assert injection is not None
    headers = families.upstream_headers(
        [
            ("authorization", "Bearer grant"),
            ("chatgpt-account-id", "session-chosen"),
            ("Content-Type", "application/json"),
        ],
        injection,
        families.Secret("access-token", {"owner_id": "owner-1", "account_id": "acct-1"}),
    )
    assert headers == [
        ("Content-Type", "application/json"),
        ("authorization", "Bearer access-token"),
        ("chatgpt-account-id", "acct-1"),
    ]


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
    for body in (b"{", b"[]", b'{"error": "x"}', b'{"error": {"message": 1}}', b'{"detail": 1}'):
        assert wire.refusal_of(400, body) is None


def test_the_relay_reads_every_refusal_the_guests_direct_path_reads() -> None:
    """The second program's refusals are the same on both paths (`agent_guest.responses_usage.REFUSAL_PARTS`), also the
    subscription endpoint's answer for a retired model, in its `detail` form as in the API's `error.message`."""
    from agent_guest import responses_usage  # noqa: PLC0415

    for part in responses_usage.REFUSAL_PARTS:
        for body in ({"error": {"message": f"x {part.upper()} y"}}, {"detail": f"x {part} y"}):
            assert rf.OPENAI_RESPONSES.refusal_of(400, json.dumps(body).encode()) == rf.MODEL_NOT_IN_PLAN
    retired = {"detail": "The 'gpt-5.2-codex' model is not supported when using Codex with a ChatGPT account."}
    assert rf.OPENAI_RESPONSES.refusal_of(400, json.dumps(retired).encode()) == rf.MODEL_NOT_IN_PLAN
    newer = {"detail": "The 'gpt-6.1-sol' model requires a newer version of Codex. Please upgrade to the latest app."}
    assert rf.OPENAI_RESPONSES.refusal_of(400, json.dumps(newer).encode()) == rf.MODEL_NOT_IN_PLAN
