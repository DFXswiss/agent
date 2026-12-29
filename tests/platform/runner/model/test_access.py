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
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from agent_guest.schema import SchemaSet
from agent_runner.model import access, ordered, orders
from agent_runner.model.access import AccessRefused, Stamp, provisions
from agent_runner.model.orders import Order
from agent_runner.model.selection import BUILTIN
from agent_runner.sessions.start import Starter
from tests.platform.kind_cases import body_of, each_kind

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
OWNER = desired().owner_id
ANOTHER = "01a269d0-0000-7000-8000-0000000000ff"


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

    run(store_dsn, body)


@each_kind()
@pytest.mark.parametrize("use", [None, {"pool": False, "orgs": [OWNER]}], ids=["no-use", "owner"])
@pytest.mark.parametrize("words", [{}, {"name": "Mine"}, {"note": "for reviews"}], ids=["unnamed", "name", "note"])
def test_a_primary_record_with_the_owners_words_is_the_owners_own_login(
    store_dsn: str, subscription_kind: str, words: dict[str, str], use: dict[str, Any] | None
) -> None:
    """With the owner's sealed permission the words change nothing, for either kind. Without a use a named record of
    the first program is a further one its owner only measures, whatever the hub says of it; one of the second program
    serves, because such primary records are in use."""

    async def body(env: Env) -> None:
        login = body_of(subscription_kind)
        for name in ("name", "note", "use"):
            login.pop(name, None)
        login |= {**words, "mailbox": {}, **({} if use is None else {"use": use})}
        store_record(env, subscription_kind, login)
        found = await model_kit(env)
        opened = await access.owner_opened(found.session_env, desired().owner_id, subscription_kind)
        if use is None and words and subscription_kind == "claude_subscription":
            assert opened == access.SEALED_USE
            assert f"kind={subscription_kind} reason=sealed_use" in "\n".join(found.lines)
            return
        assert isinstance(opened, access.Opened)
        assert opened.secret == login["token"]
        assert "credential_unusable" not in "\n".join(found.lines)

    run(store_dsn, body)


@each_kind()
@pytest.mark.parametrize(
    ("use", "served"),
    [
        ({"pool": False, "orgs": []}, False),
        ({"pool": False, "orgs": [ANOTHER]}, False),
        ({"pool": True, "orgs": []}, False),
        ({"pool": False, "orgs": "everybody"}, False),
        (None, False),
        # the owner named in a use out of the form of its contract is no permission
        ({"pool": False, "orgs": [OWNER, OWNER]}, False),
        ({"pool": False, "orgs": [OWNER], "wgs": []}, False),
        ({"orgs": [OWNER]}, False),
        ({"pool": 0, "orgs": [OWNER]}, False),
        ({"pool": False, "orgs": [OWNER, "01930001-0000-4000-8000-000000000001"]}, False),
        ({"pool": False, "orgs": [OWNER, *(f"01930001-0000-7000-8000-{n:012x}" for n in range(50))]}, False),
        ({"pool": False, "orgs": [ANOTHER, OWNER]}, True),
        ({"pool": False, "orgs": [OWNER, *(f"01930001-0000-7000-8000-{n:012x}" for n in range(49))]}, True),
    ],
)
def test_the_sealed_use_of_a_primary_record_holds_for_the_own_sessions(
    store_dsn: str, subscription_kind: str, use: dict[str, Any] | None, served: bool
) -> None:
    """The hub names the primary record, so a record its owner only measures or released to others would give the own
    sessions its token: the runner refuses it for either kind unless the sealed use names the owner."""

    async def body(env: Env) -> None:
        login = {**body_of(subscription_kind), "use": use}
        store_record(env, subscription_kind, login)
        found = await model_kit(env)
        opened = await access.owner_opened(found.session_env, desired().owner_id, subscription_kind)
        if served:
            assert isinstance(opened, access.Opened)
            assert opened.secret == login["token"]
            return
        assert opened == access.SEALED_USE
        assert f"kind={subscription_kind} reason=sealed_use" in "\n".join(found.lines)

    run(store_dsn, body)


def test_a_start_on_a_record_sealed_for_others_is_refused_with_its_reason(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        login = {**body_of("claude_subscription"), "use": {"pool": False, "orgs": []}}
        store_record(env, "claude_subscription", login)
        found = await model_kit(env)
        report = await start(found, access=OWN)
        assert (report.started, report.reason) == (False, "model_access_unavailable")
        assert credentials(found) == []
        assert await found.of_kind("access_refused") == [{"session_id": session_id(), "seq": 1, "reason": "sealed_use"}]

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
        # the hub answers again and has no such record: still no secret
        again = await access.owner_opened(found.session_env, desired().owner_id, "claude_subscription")
        assert again == access.MISSING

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
