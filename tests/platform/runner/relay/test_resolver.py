"""U-RUN-relay (ADR-538 section 3a "Access kinds and credentials"; ADR-818 section 5): how the central executor opens
the credential of an order - the owner's record, the further subscription with its sealed use and its token's time,
an operator subscription of the executor's pool, the platform key - and the reason of every refusal. It takes no
other access."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.credentials import cache, subscriptions
from agent_runner.model import operator, orders
from agent_runner.relay import book as books
from agent_runner.relay import families, resolver
from agent_runner.sync.http import HubTransportError

from ..credentials.subscription_kit import without_program_records

OWNER = "01a269d0-0000-7000-8000-000000000006"
ORG = "01a269d0-0000-7000-8000-000000000007"
RECORD = "01a269d0-0000-7000-8000-00000000000a"
NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
CLAUDE = families.FAMILIES["claude"]
SUBSCRIPTION, API_KEY = CLAUDE.kinds["subscription"], CLAUDE.kinds["api_key"]
PLATFORM = families.FAMILIES["openrouter"].kinds["platform"]
PROGRAM_SUBSCRIPTION = families.FAMILIES["openai"].kinds["subscription"]
"""The injection of the second program's subscription (`openai_subscription`)."""
SEALED = {"header": {"id": RECORD, "version": 1}, "sig": "s", "ct": "c"}
"""The sealed record a secret is opened from: a reading names it (`quota.reading.copy_of`)."""
ACCOUNT = {"account_id": "test-account-1"}
"""What a login of the second program carries beside its token."""
both_programs = pytest.mark.parametrize(
    ("injection", "account"), [(SUBSCRIPTION, {}), (PROGRAM_SUBSCRIPTION, ACCOUNT)], ids=["first", "second"]
)


def listed(access: dict[str, Any] | None) -> books.Listed:
    return books.Listed("s", "d", ORG, OWNER, "A" * 43, "claude", access, None)


@pytest.fixture
def context(monkeypatch: pytest.MonkeyPatch) -> Any:
    @asynccontextmanager
    async def nothing(_pool: Any) -> AsyncIterator[Any]:
        yield None

    monkeypatch.setattr(resolver, "store_session", nothing)
    return SimpleNamespace(
        pool=None, config=SimpleNamespace(model_upstream_anthropic="https://a", model_upstream_openrouter="https://o")
    )


def make(context: Any, **over: Any) -> resolver.ExecutorResolver:
    options: dict[str, Any] = {
        "platform_key": lambda: "PLATFORMKEY",
        "sealed": lambda owner, use, org: False,
        "now": lambda: NOW,
    }
    options.update(over)
    return resolver.ExecutorResolver(context, **options)


def sealing(monkeypatch: pytest.MonkeyPatch, context: Any, *, granted: bool, operator_owner: bool = True) -> Any:
    """The executor's rule (`operator.sealed_use_allows`) over a verified platform state that grants `ORG` the
    operator's subscriptions or not, and gives the record's owner the role `operator` or not."""
    state = SimpleNamespace(
        operator_subscriptions={ORG: granted},
        operator_subscribed=lambda org: granted and org == ORG,
        has_role=lambda user, role: operator_owner and role == operator.OPERATOR_ROLE,
    )
    monkeypatch.setattr(operator, "platform_of", lambda _context: lambda: state)
    return lambda owner, use, org: operator.sealed_use_allows(context, owner, use, org)


def opened(monkeypatch: pytest.MonkeyPatch, body: dict[str, Any] | Exception) -> None:
    @asynccontextmanager
    async def fake(_context: Any, _owner: str, _kind: str) -> AsyncIterator[tuple[dict[str, Any], dict[str, Any]]]:
        if isinstance(body, Exception):
            raise body
        yield SEALED, body

    monkeypatch.setattr(cache, "opened_copy", fake)


def run(found: resolver.ExecutorResolver, item: books.Listed, injection: families.Injection) -> Any:
    return asyncio.run(found.secret(item, injection))


def test_the_upstreams(context: Any) -> None:
    found = make(context)
    assert found.upstream(SUBSCRIPTION) == "https://a"
    assert found.upstream(PLATFORM) == "https://o"
    assert found.upstream(families.Injection("x", "MODEL_UPSTREAM_OTHER", families.bearer)) is None
    context.config = SimpleNamespace()
    assert found.upstream(PLATFORM) == resolver.DEFAULT_UPSTREAM_OPENROUTER


def test_the_platform_key(context: Any) -> None:
    found = run(make(context), listed({"seq": 1, "kind": "platform"}), PLATFORM)
    assert found.value == "PLATFORMKEY"
    assert (
        run(make(context, platform_key=lambda: None), listed({"seq": 1, "kind": "platform"}), PLATFORM)
        == orders.UNREADABLE
    )


def test_the_owners_own_record(context: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    own = listed({"seq": 1, "kind": "subscription", "source": "own"})
    opened(monkeypatch, {"token": "OWNTOKEN"})
    found = run(make(context), own, SUBSCRIPTION)
    assert (found.value, found.fields) == ("OWNTOKEN", {"owner_id": OWNER, "record_id": RECORD})
    assert found.record == SEALED
    opened(monkeypatch, {"key": "OWNKEY"})
    assert run(make(context), listed({"seq": 1, "kind": "api_key", "source": "own"}), API_KEY).value == "OWNKEY"
    # a mailbox beside the login changes nothing; a body without its secret does not open
    opened(monkeypatch, {"token": "T", "mailbox": {}})
    assert run(make(context), own, SUBSCRIPTION).value == "T"
    opened(monkeypatch, {"other": 1})
    assert run(make(context), own, SUBSCRIPTION) == orders.UNREADABLE
    opened(monkeypatch, cache.CredentialUnavailable("missing"))
    assert run(make(context), own, SUBSCRIPTION) == orders.ABSENT
    opened(monkeypatch, cache.CredentialUnavailable("key_missing"))
    assert run(make(context), own, SUBSCRIPTION) == orders.UNREADABLE


@both_programs
def test_the_owners_own_record_with_a_sealed_use_for_others_gives_no_token(
    context: Any, monkeypatch: pytest.MonkeyPatch, injection: families.Injection, account: dict[str, str]
) -> None:
    """The hub orders the record as the owner's own; its sealed use decides, for either program."""
    own = listed({"seq": 1, "kind": "subscription", "source": "own"})
    others: tuple[Any, ...] = ({"pool": False, "orgs": []}, {"pool": False, "orgs": [ORG]}, {"pool": True, "orgs": []})
    malformed: tuple[Any, ...] = ("all", None, {"pool": False, "orgs": [OWNER, OWNER]}, {"orgs": [OWNER]})
    for use in (*others, *malformed):
        opened(monkeypatch, {"token": "T", "use": use, **account})
        assert run(make(context), own, injection) == orders.SEALED_USE
    opened(monkeypatch, {"token": "T", "use": {"pool": False, "orgs": [ORG, OWNER]}, **account})
    assert run(make(context), own, injection).value == "T"


@both_programs
def test_the_owners_own_record_with_a_name_or_a_note(
    context: Any, monkeypatch: pytest.MonkeyPatch, injection: families.Injection, account: dict[str, str]
) -> None:
    """The owner's sealed permission lets a named record serve the own sessions, for either program. Without a use one
    of the first program is a further one its owner only measures; one of the second program serves as before."""
    own = listed({"seq": 1, "kind": "subscription", "source": "own"})
    for words in ({"name": "Mine"}, {"note": "n"}):
        opened(monkeypatch, {"token": "T", **words, "use": {"pool": False, "orgs": [OWNER]}, **account})
        assert run(make(context), own, injection).value == "T"
        opened(monkeypatch, {"token": "T", **words, **account})
        found = run(make(context), own, injection)
        assert (found == orders.SEALED_USE) if injection is SUBSCRIPTION else (found.value == "T")


def shared_record(
    monkeypatch: pytest.MonkeyPatch,
    body: dict[str, Any] | Exception,
    *,
    cached: bool = True,
    primary: bool = False,
    fetch: Any = None,
) -> None:
    found = subscriptions.Subscription(
        id=RECORD, owner="01a269d0-0000-7000-8000-00000000000b", primary=primary, version=1, record=SEALED
    )

    async def cached_of(_conn: Any, _record: str, _kind: str) -> Any:
        return found if cached else None

    async def fetched(_context: Any, _record: str, _kind: str) -> Any:
        if isinstance(fetch, Exception):
            raise fetch
        return fetch

    @asynccontextmanager
    async def opened_record(_context: Any, _found: Any, *, serving: bool) -> AsyncIterator[dict[str, Any]]:
        assert serving  # the relay hands the login out
        if isinstance(body, Exception):
            raise body
        yield body

    @asynccontextmanager
    async def store(_pool: Any) -> AsyncIterator[Any]:
        yield None

    async def superseded(_conn: Any, _record: Any) -> bool:
        return False

    monkeypatch.setattr(subscriptions, "session", store)
    monkeypatch.setattr(cache, "superseded", superseded)
    monkeypatch.setattr(subscriptions, "cached", cached_of)
    monkeypatch.setattr(subscriptions, "fetch", fetched)
    monkeypatch.setattr(subscriptions, "opened", opened_record)


SHARED = {"seq": 2, "kind": "subscription", "source": "shared", "subscription_id": RECORD}


@both_programs
def test_a_further_subscription_with_its_sealed_use(
    context: Any, monkeypatch: pytest.MonkeyPatch, injection: families.Injection, account: dict[str, str]
) -> None:
    use = {"pool": False, "orgs": [ORG]}
    body = {"token": "SHAREDTOKEN", "use": use, "expires_at": "2026-12-13T00:00:00.000Z", **account}
    shared_record(monkeypatch, body)
    found = run(make(context, sealed=sealing(monkeypatch, context, granted=False)), listed(SHARED), injection)
    assert found.value == "SHAREDTOKEN"
    assert found.fields == {"owner_id": "01a269d0-0000-7000-8000-00000000000b", **account}
    assert found.record == SEALED
    assert not found.own


@both_programs
def test_a_further_subscription_of_the_own_sessions(
    context: Any, monkeypatch: pytest.MonkeyPatch, injection: families.Injection, account: dict[str, str]
) -> None:
    """ADR-1882, "Built: the own sessions as a use": the sealed use names the record's owner, who owns the session; the
    session of another person is refused. The use of the session's organization beside it changes nothing for the owner,
    and another person's session on it is the organization's use."""
    owner = "01a269d0-0000-7000-8000-00000000000b"
    shared_record(monkeypatch, {"token": "OWNTOKEN", "use": {"pool": False, "orgs": [owner]}, **account})
    found = make(context, sealed=sealing(monkeypatch, context, granted=True))
    secret = run(found, replace(listed(SHARED), owner_id=owner), injection)
    assert (secret.value, secret.own) == ("OWNTOKEN", True)
    assert run(found, listed(SHARED), injection) == orders.SEALED_USE
    shared_record(monkeypatch, {"token": "BOTH", "use": {"pool": False, "orgs": [ORG, owner]}, **account})
    assert run(found, replace(listed(SHARED), owner_id=owner), injection).own
    assert not run(found, listed(SHARED), injection).own


@pytest.mark.parametrize(
    ("body", "pool", "reason"),
    [
        ({"token": "T", "use": {"pool": False, "orgs": ["other"]}}, False, orders.SEALED_USE),
        ({"token": "T", "use": {"pool": True, "orgs": []}}, False, orders.SEALED_USE),
        ({"token": "T", "use": "x"}, True, orders.SEALED_USE),
        ({"token": "T"}, True, orders.SEALED_USE),
        ({"token": "", "use": {"pool": True, "orgs": []}}, True, orders.RECORD_INVALID),
        (
            {"token": "T", "use": {"pool": True, "orgs": []}, "expires_at": "2026-12-12T11:00:00.000Z"},
            True,
            orders.TOKEN_EXPIRED,
        ),
        ({"token": "T", "use": {"pool": True, "orgs": []}, "expires_at": "soon"}, True, orders.TOKEN_EXPIRED),
    ],
)
@both_programs
def test_a_further_subscription_that_does_not_serve(  # noqa: PLR0917 - the parts of one case
    context: Any,
    monkeypatch: pytest.MonkeyPatch,
    injection: families.Injection,
    account: dict[str, str],
    body: dict[str, Any],
    pool: bool,
    reason: str,
) -> None:
    shared_record(monkeypatch, {**body, **account})
    sealed = sealing(monkeypatch, context, granted=pool)
    assert run(make(context, sealed=sealed), listed(SHARED), injection) == reason


@both_programs
def test_the_pool_use_while_the_organization_may_use_the_operators_subscriptions(
    context: Any, monkeypatch: pytest.MonkeyPatch, injection: families.Injection, account: dict[str, str]
) -> None:
    shared_record(monkeypatch, {"token": "POOLTOKEN", "use": {"pool": True, "orgs": []}, "expires_at": 5, **account})
    sealed = sealing(monkeypatch, context, granted=True)
    assert run(make(context, sealed=sealed), listed(SHARED), injection).value == "POOLTOKEN"


@both_programs
def test_a_pool_use_of_an_owner_without_the_operator_role_is_refused(
    context: Any, monkeypatch: pytest.MonkeyPatch, injection: families.Injection, account: dict[str, str]
) -> None:
    """Review 2, defect 2: `use.pool` counts only for a record whose owner holds the role `operator` in the verified
    platform log (the rule of `Pool.seals`); any other owner's pool record is refused `sealed_use`, also for an
    organization granted the operator's subscriptions."""
    shared_record(monkeypatch, {"token": "POOLTOKEN", "use": {"pool": True, "orgs": []}, **account})
    sealed = sealing(monkeypatch, context, granted=True, operator_owner=False)
    assert run(make(context, sealed=sealed), listed(SHARED), injection) == orders.SEALED_USE
    seen: list[str] = []

    def recording(owner: str, use: object, org: str) -> bool:
        seen.append(owner)
        return False

    run(make(context, sealed=recording), listed(SHARED), injection)
    # the record's owner, not the session's: for the organization and for the own sessions
    assert seen == ["01a269d0-0000-7000-8000-00000000000b"] * 2


def test_a_further_subscription_that_cannot_be_had(context: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    shared_record(monkeypatch, {}, cached=False, fetch=None)
    assert run(make(context), listed(SHARED), SUBSCRIPTION) == orders.ABSENT
    shared_record(monkeypatch, {}, cached=False, fetch=RuntimeError("hub"))
    assert run(make(context), listed(SHARED), SUBSCRIPTION) == orders.UNREADABLE
    shared_record(monkeypatch, {}, primary=True)
    assert run(make(context), listed(SHARED), SUBSCRIPTION) == orders.ABSENT
    shared_record(monkeypatch, cache.CredentialUnavailable("invalid"))
    assert run(make(context), listed(SHARED), SUBSCRIPTION) == orders.RECORD_INVALID
    fetched = subscriptions.Subscription(id=RECORD, owner="o", primary=False, version=1, record={})
    shared_record(monkeypatch, {"token": "T", "use": {"pool": False, "orgs": [ORG]}}, cached=False, fetch=fetched)
    sealed = sealing(monkeypatch, context, granted=False)
    assert run(make(context, sealed=sealed), listed(SHARED), SUBSCRIPTION).value == "T"


def test_no_token_file_is_served(context: Any) -> None:
    # ADR-538 section 2: the pool comes as further subscriptions with `use: pool` (`source: shared`), never a file
    on_file = {"seq": 3, "kind": "subscription", "source": "file", "file": "a"}
    assert run(make(context), listed(on_file), SUBSCRIPTION) == orders.ABSENT


@pytest.mark.parametrize(
    ("access", "injection"),
    [
        ({"seq": 1, "kind": "subscription", "source": "shared"}, SUBSCRIPTION),
        ({"seq": 1, "kind": "api_key", "source": "shared", "subscription_id": RECORD}, API_KEY),
        ({"seq": 1, "kind": "api_key", "source": "file", "file": "a"}, API_KEY),
        ({"seq": 1, "kind": "subscription"}, SUBSCRIPTION),
        (None, SUBSCRIPTION),
    ],
)
def test_an_order_out_of_form_is_invalid(context: Any, access: Any, injection: families.Injection) -> None:
    assert run(make(context), listed(access), injection) == orders.ORDER_INVALID


def org_header(monkeypatch: pytest.MonkeyPatch, outcome: tuple[str, dict[str, Any]] | Exception) -> list[Any]:
    """The executor's cache of the organization's record: its header ID and body, or the refusal of opening it (the
    organization's key not held, no record)."""
    asked: list[Any] = []

    @asynccontextmanager
    async def fake(_context: Any, owner: str, kind: str) -> AsyncIterator[tuple[dict[str, Any], dict[str, Any]]]:
        asked.append((owner, kind))
        if isinstance(outcome, Exception):
            raise outcome
        record_id, body = outcome
        yield {"header": {"id": record_id}}, body

    monkeypatch.setattr(cache, "opened_copy", fake)
    without_program_records(monkeypatch)
    return asked


def test_the_organizations_subscription_of_the_second_program(context: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1882 as amended on 2026-12-21, like the organization's first-program subscriptions: an order `shared` of
    the second program's subscription opens the organization's `openai_subscription` record with the organization's
    key and exactly the ordered ID - its token and account; another record, a key this executor does not hold, no
    record or a login without a token is `unreadable`, never another record and never the owner's own. Its sealed use
    must allow the organization; a record without one does (amendment of 2026-12-27)."""
    sealed = sealing(monkeypatch, context, granted=False)
    order = {"seq": 2, "kind": "subscription", "source": "shared", "subscription_id": RECORD}
    token, account = "test-not-a-real-access-token", "test-account-1"
    login = {"token": token, "refresh_token": "r", "account_id": account, "kind": "oauth_login"}
    asked = org_header(monkeypatch, (RECORD, login))
    found = run(make(context, sealed=sealed), listed(order), PROGRAM_SUBSCRIPTION)
    assert isinstance(found, families.Secret)
    assert found.value == token
    assert found.fields == {"owner_id": ORG, "account_id": account}
    assert asked == [(ORG, "openai_subscription")]  # the session's organization, never its owner
    without_account = {key: value for key, value in login.items() if key != "account_id"}
    for outcome in (
        ("01a269d0-0000-7000-8000-00000000000c", login),  # another record of the organization
        cache.CredentialUnavailable("key_missing"),  # the executor does not hold the organization's key
        cache.CredentialUnavailable("missing"),
        HubTransportError("hub_unreachable"),  # the record is not cached and the hub cannot be reached
        (RECORD, {"kind": "oauth_login"}),  # a login without a token
        (RECORD, without_account),  # a login without its account cannot be sent
    ):
        org_header(monkeypatch, outcome)
        assert run(make(context, sealed=sealed), listed(order), PROGRAM_SUBSCRIPTION) == orders.UNREADABLE, outcome
    for use, reason in (({"pool": False, "orgs": [ORG]}, None), ({"pool": False, "orgs": []}, orders.SEALED_USE)):
        org_header(monkeypatch, (RECORD, {**login, "use": use}))
        given = run(make(context, sealed=sealed), listed(order), PROGRAM_SUBSCRIPTION)
        assert (given if isinstance(given, str) else None) == reason
    # an order without the record's ID is no order of it
    no_id = {"seq": 2, "kind": "subscription", "source": "shared"}
    assert run(make(context), listed(no_id), PROGRAM_SUBSCRIPTION) == orders.ORDER_INVALID


def test_the_sealed_use(context: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    owner = "01a269d0-0000-7000-8000-00000000000b"
    sealed = sealing(monkeypatch, context, granted=False)
    assert sealed(owner, {"pool": False, "orgs": [ORG]}, ORG)
    assert not sealed(owner, {"pool": True, "orgs": []}, ORG)
    assert sealing(monkeypatch, context, granted=True)(owner, {"pool": True, "orgs": []}, ORG)
    for broken in (None, "x", {"pool": True}, {"pool": "yes", "orgs": []}):
        assert not sealing(monkeypatch, context, granted=True)(owner, broken, ORG)
