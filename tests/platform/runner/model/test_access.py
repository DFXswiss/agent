"""U-RUN-model: the model access of a session start over real credential records (05-runner.md sections 6.1 step 3,
10.1-10.3, 2.6; 03-api.md sections 6.1 and 7.1; ADR-010, ADR-026; KONZEPT E-73, ADR-818 section 5).

The hub decides the access; the session start of RUN-04 (`Starter`) provisions exactly what the session's order
names, against the fake guest. The owner's records come from the credential hub of RUN-09 and are verified and
decrypted by the real cache. Every provisioning body is checked against
`contracts/guest/session-credential.request.json`. An ordered access this device cannot provide is refused and
reported; nothing else is taken in its place, whatever credentials the owner has.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest.schema import SchemaSet
from agent_runner.credentials import cache
from agent_runner.model import access, ordered, orders
from agent_runner.model.access import AccessRefused, Stamp, provisions
from agent_runner.model.catalog import PACKAGED, parse_catalog
from agent_runner.model.orders import Order
from agent_runner.model.selection import BUILTIN
from agent_runner.sessions.start import Starter

from ..credentials.kit import make_record
from ..sessions.kit import PLATFORM, deciding, desired, session_id
from .kit import (
    ANTHROPIC,
    API_KEY,
    FLASH,
    KEY,
    OPUS,
    TOKEN,
    Env,
    Kit,
    api_key_body,
    credentials,
    model_env,
    model_kit,
    store_record,
    subscription_body,
)

REPO = Path(__file__).resolve().parents[4]
SCHEMAS = SchemaSet(REPO / "contracts")
CREDENTIAL = "guest/session-credential.request.json"
Body = Callable[[Env], Awaitable[None]]
OWN = Order(1, "subscription", "own")
API = Order(1, "api_key", "own")


def run(dsn: str, body: Body, **kwargs: Any) -> None:
    async def main() -> None:
        async with model_env(dsn, **kwargs) as env:
            await body(env)

    asyncio.run(main())


async def start(found: Kit, n: int = 1, **overrides: Any) -> Any:
    return await Starter(found.session_env).start(desired(n, **overrides))


def transition_access(found: Kit, transitions: list[dict[str, Any]]) -> list[tuple[str | None, str | None]]:
    return [(t.get("model_access"), t.get("model_id")) for t in transitions]


@pytest.mark.parametrize(
    ("records", "device", "order", "want", "header", "value"),
    [
        # the order names the kind; what else the owner has does not matter
        (("subscription", "api_key"), "platform", OWN, "subscription", "authorization", f"Bearer {TOKEN}"),
        (("subscription", "api_key"), "platform", API, "api_key", "x-api-key", API_KEY),
        (("subscription", "api_key"), "platform", PLATFORM, "platform", "authorization", f"Bearer {KEY}"),
        ((), "platform", PLATFORM, "platform", "authorization", f"Bearer {KEY}"),
        # own hardware (org device) with the owner's API key or subscription (E2E-36)
        (("api_key",), "org", API, "api_key", "x-api-key", API_KEY),
        (("subscription",), "org", OWN, "subscription", "authorization", f"Bearer {TOKEN}"),
    ],
)
def test_the_start_provisions_the_ordered_kind(
    store_dsn: str,
    *,
    records: tuple[str, ...],
    device: str,
    order: Order,
    want: str,
    header: str,
    value: str,
) -> None:
    async def body(env: Env) -> None:
        if "subscription" in records:
            store_record(env, "claude_subscription", subscription_body())
        if "api_key" in records:
            store_record(env, "anthropic_api_key", api_key_body())
        found = await model_kit(env, device_kind=device)
        report = await start(found, access=order)
        assert report.started, found.lines
        [(sid, credential)] = credentials(found)
        assert sid == session_id()
        assert SCHEMAS.errors(CREDENTIAL, credential) == []
        assert (credential["access"], credential["auth_header"], credential["auth_value"]) == (want, header, value)
        create = next(v for name, v in found.guest.calls if name == "create_session")
        if want == "platform":
            assert credential["upstream_base_url"] == "https://openrouter.ai/api"
            assert create["model"]["model_id"] == FLASH
        else:
            assert credential["upstream_base_url"] == ANTHROPIC
            assert OPUS in [m["model_id"] for m in credential["models_allowed"]]
            # Claude Code's default model and no model environment for the owner's own access
            assert create["model"] == {"access": want, "model_id": None, "env": {}}
        transitions = [b for k, b in await found.outbox() if k == "session_transition"]
        assert (want, create["model"]["model_id"]) in transition_access(found, transitions)
        stored = await found.stored(session_id())
        assert (stored.model_access, stored.state) == (want, "agent_starting")
        stamp = provisions(env.context).stamps[session_id()]
        assert stamp.access == want
        assert (stamp.version is None) == (want == "platform")
        assert orders.memory(env.context).held == {session_id(): 1}
        assert await found.of_kind("access_refused") == []

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("records", "device", "order", "reason", "refused"),
    [
        # the ordered access is not on this device: refused and reported, no other access in its place
        (("api_key",), "platform", OWN, "model_access_unavailable", "missing"),
        (("subscription",), "platform", API, "model_access_unavailable", "missing"),
        (("api_key",), "org", PLATFORM, "model_access_unavailable", "missing"),  # no platform key on an org device
        # without an order no access at all, also with every credential at hand (ADR-818 section 7)
        (("subscription", "api_key"), "platform", None, "access_order_missing", None),
    ],
)
def test_an_access_this_device_cannot_provide_fails_the_start_and_nothing_takes_its_place(
    store_dsn: str, *, records: tuple[str, ...], device: str, order: Order | None, reason: str, refused: str | None
) -> None:
    async def body(env: Env) -> None:
        if "subscription" in records:
            store_record(env, "claude_subscription", subscription_body())
        if "api_key" in records:
            store_record(env, "anthropic_api_key", api_key_body())
        found = await model_kit(env, device_kind=device)
        report = await start(found, access=order)
        assert (report.started, report.reason) == (False, reason)
        assert credentials(found) == []
        assert (await found.transitions())[-1] == ("failed", reason)
        expected = [] if refused is None else [{"session_id": session_id(), "seq": 1, "reason": refused}]
        assert await found.of_kind("access_refused") == expected

    run(store_dsn, body)


def test_the_owner_model_is_used_when_the_catalog_allows_it(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        store_record(env, "claude_subscription", subscription_body())
        found = await model_kit(env)
        assert (await start(found, 1, access=OWN, model_id_pref=OPUS)).started
        assert (await start(found, 2, access=OWN, model_id_pref=FLASH)).started  # not allowed for a subscription
        creates = [v["model"] for name, v in found.guest.calls if name == "create_session"]
        assert [(m["access"], m["model_id"]) for m in creates] == [("subscription", OPUS), ("subscription", None)]
        # a required model is never replaced: the ordered access does not serve it, so the order is refused
        report = await start(found, 3, access=OWN, model_id_pref=FLASH, model_required=True)
        assert (report.started, report.reason) == (False, "model_access_unavailable")
        assert await found.of_kind("access_refused") == [
            {"session_id": session_id(3), "seq": 1, "reason": "model_not_served"}
        ]

    run(store_dsn, body)


CODEX = "codex-app-server"
GPT = "gpt-codex-test"
OPENAI_KEY = "test-openai-key-OPENAIMARKER-0123456789abcdef"


def codex_catalog(*, allowed: tuple[str, ...] = (GPT,)) -> Any:
    """The packaged catalog with an enabled OpenAI route (`access.openai_api_key`) of `allowed`."""
    data = json.loads(PACKAGED.read_text(encoding="utf-8"))
    data["models"][GPT] = {"context_window": 30000, "max_output": 6000}
    data["access"]["openai_api_key"] = {"default": allowed[0] if allowed else None, "allowed": list(allowed)}
    return parse_catalog(data)


def routed(monkeypatch: pytest.MonkeyPatch, selected: str) -> None:
    """The task's origin names `selected` (`access.task_agent`; its own reading of the store is
    `test_profile_scopes.py`, its call here `test_the_route_of_a_task_without_an_origin_is_missing`)."""

    async def task_agent(*_args: object) -> str:
        return selected

    monkeypatch.setattr(access, "task_agent", task_agent)


def test_a_codex_session_runs_on_the_owners_openai_key_and_the_model_the_hub_sent(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-431: the hub orders the own API key; the runner opens the owner's `openai_api_key` (never the Anthropic
    key the owner also has) and provisions the Responses wire on the model the hub sent."""
    routed(monkeypatch, CODEX)

    async def body(env: Env) -> None:
        store_record(env, "anthropic_api_key", api_key_body())
        store_record(env, "openai_api_key", api_key_body(OPENAI_KEY))
        found = await model_kit(env)
        found.session_env = replace(found.session_env, catalog=codex_catalog())
        report = await start(found, access=API, agent_kind=CODEX, model_access_pref="api_key", model_id_pref=GPT)
        assert report.started, found.lines
        [(_sid, credential)] = credentials(found)
        assert SCHEMAS.errors(CREDENTIAL, credential) == []
        assert credential == {
            "wire_api": "openai_responses",
            "upstream_base_url": "https://api.openai.com",
            "auth_header": "authorization",
            "auth_value": f"Bearer {OPENAI_KEY}",
            "extra_headers": [],
            "access": "api_key",
            "models_allowed": [{"model_id": GPT, "context_window": 30000}],
        }
        assert await found.of_kind("access_refused") == []

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("selected", "order", "model", "records", "refused"),
    [
        (CODEX, PLATFORM, GPT, ("openai_api_key",), "order_invalid"),  # only the own API key
        (CODEX, OWN, GPT, ("openai_api_key",), "order_invalid"),
        (CODEX, API, "claude-opus-5-5", ("openai_api_key",), "model_not_served"),  # not on the OpenAI route
        (CODEX, API, None, ("openai_api_key",), "model_not_served"),  # the hub sent no model
        (CODEX, API, GPT, ("anthropic_api_key",), "missing"),  # no OpenAI key, never the Anthropic one instead
        ("claude-code", API, GPT, ("openai_api_key",), "order_invalid"),  # the origin names no Codex
    ],
)
def test_a_codex_order_the_runner_cannot_carry_out_is_refused(
    store_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
    *,
    selected: str,
    order: Order,
    model: str | None,
    records: tuple[str, ...],
    refused: str,
) -> None:
    routed(monkeypatch, selected)

    async def body(env: Env) -> None:
        for kind in records:
            store_record(env, kind, api_key_body(OPENAI_KEY if kind == "openai_api_key" else API_KEY))
        found = await model_kit(env)
        found.session_env = replace(found.session_env, catalog=codex_catalog())
        report = await start(found, access=order, agent_kind=CODEX, model_access_pref="api_key", model_id_pref=model)
        assert (report.started, report.reason) == (False, "model_access_unavailable")
        assert credentials(found) == []
        assert await found.of_kind("access_refused") == [{"session_id": session_id(), "seq": 1, "reason": refused}]

    run(store_dsn, body)


@pytest.mark.parametrize("selected", ["missing", "invalid"])
def test_a_claude_code_task_never_fails_on_its_route(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, selected: str
) -> None:
    """A missing or unreadable origin selects nothing: a Claude Code session starts on its order as always."""
    routed(monkeypatch, selected)

    async def body(env: Env) -> None:
        store_record(env, "anthropic_api_key", api_key_body())
        found = await model_kit(env)
        report = await start(found, access=API)
        assert report.started, found.lines
        [(_sid, credential)] = credentials(found)
        assert (credential["access"], credential["auth_value"]) == ("api_key", API_KEY)

    run(store_dsn, body)


def test_the_route_of_a_task_without_an_origin_is_missing(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        found = await model_kit(env)
        assert await access.task_agent(found.session_env, desired(agent_kind=CODEX)) == "missing"
        assert await access.task_agent(SimpleNamespace(context=None), desired()) == "missing"

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("selected", "hub", "want"),
    [
        (CODEX, CODEX, True),
        ("claude-code", "claude-code", False),
        ("missing", "claude-code", False),
        ("invalid", "claude-code", False),
        ("missing", CODEX, None),
        ("claude-code", CODEX, None),
        (CODEX, "claude-code", None),
    ],
)
def test_route_of_runs_codex_only_where_hub_and_origin_agree(selected: str, hub: str, want: bool | None) -> None:
    assert access.route_of(selected, hub) is want


def test_a_record_this_device_cannot_use_refuses_the_order(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        # a body without a usable secret; then a record of a CK epoch the device does not hold
        store_record(env, "claude_subscription", {"token": "two words", "email": None, "kind": "setup_token"})
        found = await model_kit(env)
        report = await start(found, 1, access=OWN)
        assert report.reason == "model_access_unavailable"
        assert "credential_unusable owner=" in "\n".join(found.lines)
        assert "kind=claude_subscription reason=body" in "\n".join(found.lines)
        env.hub.records[(desired().owner_id, "anthropic_api_key")] = make_record(
            api_key_body(), kind="anthropic_api_key", epoch=2
        )
        report = await start(found, 2, access=API)
        assert report.reason == "model_access_unavailable"
        assert "kind=anthropic_api_key reason=key_missing" in "\n".join(found.lines)
        assert [item["reason"] for item in await found.of_kind("access_refused")] == ["unreadable", "unreadable"]
        # a further subscription's body under the owner's own kind is no own subscription at all: missing
        # (and nothing is logged as unusable for it)
        store_record(env, "claude_subscription", {**subscription_body(), "use": {"pool": False, "orgs": []}}, version=2)
        await cache.refresh_owner(env.context, desired().owner_id)
        unusable = "\n".join(found.lines).count("credential_unusable")
        assert await access.owner_status(found.session_env, desired().owner_id, "claude_subscription") == access.MISSING
        assert "\n".join(found.lines).count("credential_unusable") == unusable

    run(store_dsn, body)


def test_a_hub_failure_while_fetching_refuses_the_order_and_never_falls_back_silently(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        env.hub.get_refusals.append((503, {"error": "unavailable"}))
        found = await model_kit(env)
        report = await start(found, access=OWN)  # the fetch of the ordered record fails; the platform key is there
        assert (report.started, report.reason) == (False, "model_access_unavailable")
        assert "credential_fetch_failed" in "\n".join(found.lines)
        assert "error=HubRefusal" in "\n".join(found.lines)
        assert credentials(found) == []
        assert await found.of_kind("access_refused") == [{"session_id": session_id(), "seq": 1, "reason": "unreadable"}]
        assert await access.owner_secret(found.session_env, desired().owner_id, "claude_subscription") is None

    run(store_dsn, body)


def test_a_spent_platform_budget_refuses_new_platform_sessions(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        org = desired().org_id
        state = {"platform_budget": {"usd_per_org_day": 2, "spent_today_by_org": {org: 2.0}}}
        found = await model_kit(env, desired_state=state)
        report = await start(found)
        assert (report.started, report.reason) == (False, "budget_exceeded")
        assert (await found.transitions())[-1] == ("failed", "budget_exceeded")
        assert credentials(found) == []
        # the owner's own access is not limited by the platform budget
        store_record(env, "anthropic_api_key", api_key_body())
        assert (await start(found, 2, access=API)).started
        # below the budget the platform session starts and its gateway gets the budget
        found.session_env.desired = deciding(
            {"platform_budget": {"usd_per_org_day": 2, "spent_today_by_org": {org: 0.5}}}
        )
        assert (await start(found, 3)).started
        assert credentials(found)[-1][1]["budget"] == {"usd_per_day": 2.0, "spent_usd": 0.5}

    run(store_dsn, body)


def test_an_order_without_daemon_context_or_strategy(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        store_record(env, "anthropic_api_key", api_key_body())
        found = await model_kit(env)
        senv = found.session_env
        senv.context = None  # no daemon context: the owner's credentials cannot be opened
        resolved = await ordered.resolve(senv, desired())
        assert resolved.choice.access == "platform"
        assert "credential=<redacted>" in repr(resolved)
        assert KEY not in repr(resolved)
        with pytest.raises(ordered.Refused, match=orders.ABSENT):
            await ordered.provide(senv, desired(access=API), API)
        senv.context = env.context
        senv.strategies = {}  # no strategy of the ordered kind: the order is refused, no other kind is tried
        with pytest.raises(AccessRefused) as refused:
            await ordered.resolve(senv, desired(access=API))
        assert refused.value.reason == "model_access_unavailable"
        senv.strategies = BUILTIN
        assert (await ordered.resolve(senv, desired(access=Order(2, "api_key", "own")))).choice.access == "api_key"

    run(store_dsn, body)


def test_small_helpers() -> None:
    assert access.upstream_anthropic(object()) == access.DEFAULT_UPSTREAM_ANTHROPIC
    assert access.budget_stamp(None) is None
    assert access.budget_stamp({"usd_per_day": 1.0, "spent_usd": 0.5}) == (1.0, 0.5)
    holder = type("Holder", (), {})()
    assert provisions(holder) is provisions(holder)
    assert Stamp(access="platform", owner_id="o") == Stamp(access="platform", owner_id="o")
