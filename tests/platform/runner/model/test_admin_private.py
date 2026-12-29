"""U-RUN-model (ADR-1907): the runner's own check of an order of a session of an admin's private organization
(`model.hosted.admin_orgs`, `private_served`, `served_for`) and the same check at the central relay
(`relay.resolver.ExecutorResolver`). From the device's verified logs only: the session's organization is private with
its owner as the only active user member, and the owner is an active admin of another organization this device acts
in; the sealed use must still allow that organization. While the hub's desired state does not name the switch
`admin_private_accesses` on (`subscriptions.admin_private`), nothing is added - the check is exactly the former one."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.credentials import cache, subscriptions
from agent_runner.crypto.log.state import USER
from agent_runner.model import access as runner_access
from agent_runner.model import gateways, hosted, operator, ordered, orders
from agent_runner.orgs.book import ATTRIBUTE as BOOK
from agent_runner.relay import book as relay_books
from agent_runner.relay import families, resolver, tasks

from ..credentials.subscription_kit import without_program_records

OWNER = "01a269d0-0000-7000-8000-000000000006"
OTHER = "01a269d0-0000-7000-8000-000000000016"
OWN = operator.own(OWNER)
"""The own sessions of the owner, which every session of that person is served for (ADR-1882)."""
PRIVATE = "01a269d0-0000-7000-8000-000000000007"
ADMINED = "01a269d0-0000-7000-8000-000000000008"
MEMBER_ONLY = "01a269d0-0000-7000-8000-000000000009"
RECORD = "01a269d0-0000-7000-8000-00000000000a"
RECORD_OWNER = "01a269d0-0000-7000-8000-00000000000b"
ON: dict[str, Any] = {"subscriptions": {"api": 8, "admin_private": True}}


def log_of(*, private: bool, users: dict[str, str]) -> Any:
    """A verified log's state: `users` maps an active user to its role (`admin`, `member`)."""
    principals = {user: SimpleNamespace(id=user, kind=USER, active=True, role=role) for user, role in users.items()}
    return SimpleNamespace(
        state=SimpleNamespace(
            private=private,
            principals=principals,
            member=principals.get,
            is_admin=lambda user: user in principals and principals[user].role == "admin",
        )
    )


class Book:
    """The verified logs this device acts in: the owner's private organization, one the owner is an admin of and one
    the owner is a member of only."""

    def __init__(self) -> None:
        self.logs: dict[str, Any] = {
            PRIVATE: log_of(private=True, users={OWNER: "admin"}),
            ADMINED: log_of(private=False, users={OWNER: "admin", OTHER: "member"}),
            MEMBER_ONLY: log_of(private=False, users={OWNER: "member"}),
        }

    def log(self, org: str) -> Any:
        return self.logs.get(org)

    def acting_orgs(self) -> list[str]:
        return sorted(self.logs)


def test_the_rule_from_the_verified_logs() -> None:
    book: Any = Book()
    assert hosted.admin_orgs(book, PRIVATE, OWNER) == {ADMINED}
    assert hosted.admin_orgs(book, PRIVATE, None) == frozenset()
    assert hosted.admin_orgs(book, PRIVATE, OTHER) == frozenset()  # not the private organization's user
    assert hosted.admin_orgs(book, ADMINED, OWNER) == frozenset()  # not private
    book.logs[PRIVATE] = log_of(private=True, users={OWNER: "admin", OTHER: "member"})
    assert hosted.admin_orgs(book, PRIVATE, OWNER) == frozenset()  # not its only user member
    book.logs[PRIVATE] = log_of(private=True, users={OWNER: "admin"})
    book.logs[ADMINED] = log_of(private=False, users={OWNER: "member"})
    assert hosted.admin_orgs(book, PRIVATE, OWNER) == frozenset()  # the admin role is gone
    del book.logs[PRIVATE]
    assert hosted.admin_orgs(book, PRIVATE, OWNER) == frozenset()  # the device does not act in it


def test_only_with_the_hubs_switch() -> None:
    context = SimpleNamespace()
    setattr(context, BOOK, Book())
    assert hosted.private_served(context, PRIVATE, OWNER, ON) == {ADMINED}
    for desired in (None, {}, {"subscriptions": {"api": 8}}, {"subscriptions": {"admin_private": "yes"}}):
        assert hosted.private_served(context, PRIVATE, OWNER, desired) == frozenset()
    assert hosted.private_served(None, PRIVATE, OWNER, ON) == frozenset()
    assert hosted.admin_private_on(ON)
    assert not hosted.admin_private_on({"subscriptions": {"admin_private": False}})

    async def served(desired: Any, depth: int) -> frozenset[str]:
        return await hosted.served_for(
            context, session_id="s", parent_id=None, depth=depth, org_id=PRIVATE, owner_id=OWNER, desired=desired
        )

    # every session of the private organization, a subagent as well - not only the hosted orchestrator's main session
    assert asyncio.run(served(ON, 1)) == {OWN, PRIVATE, ADMINED}
    assert asyncio.run(served({"subscriptions": {"api": 8}}, 1)) == {OWN, PRIVATE}


# --- the central relay ---


def _listed(org: str) -> relay_books.Listed:
    access = {"seq": 2, "kind": "subscription", "source": "shared", "subscription_id": RECORD}
    return relay_books.Listed("s", "d", org, OWNER, "A" * 43, "claude", access, None)


@pytest.fixture
def record(monkeypatch: pytest.MonkeyPatch) -> None:
    """A further subscription whose sealed use names `ADMINED` only."""
    found = subscriptions.Subscription(id=RECORD, owner=RECORD_OWNER, primary=False, version=1, record={})

    async def cached(_conn: Any, _record: str, _kind: str) -> Any:
        return found

    @asynccontextmanager
    async def opened(_context: Any, _found: Any, **_how: Any) -> AsyncIterator[dict[str, Any]]:
        yield {"token": "ADMINTOKEN", "use": {"pool": False, "orgs": [ADMINED]}}

    @asynccontextmanager
    async def nothing(_pool: Any) -> AsyncIterator[Any]:
        yield None

    async def superseded(_conn: Any, _record: Any) -> bool:
        return False

    monkeypatch.setattr(cache, "superseded", superseded)
    monkeypatch.setattr(subscriptions, "session", nothing)
    monkeypatch.setattr(subscriptions, "cached", cached)
    monkeypatch.setattr(subscriptions, "opened", opened)
    monkeypatch.setattr(resolver, "store_session", nothing)


def _daemon(monkeypatch: pytest.MonkeyPatch, desired: Any) -> Any:
    """A daemon context of a central executor: its book of verified logs (`orgs.book.ATTRIBUTE`), no identity (so
    `operator.platform_of` gives no platform state and the pool plays no part) and the session service whose desired
    state `hosted._desired` reads (`gateways.running_service`)."""
    context = SimpleNamespace(pool=None, config=SimpleNamespace(relay_url="https://relay.example", identity=None))
    setattr(context, BOOK, Book())
    service = SimpleNamespace(env=SimpleNamespace(desired=desired))
    monkeypatch.setattr(gateways, "running_service", lambda found: service if found is context else None)
    return context


def _built(monkeypatch: pytest.MonkeyPatch, desired: Any) -> resolver.ExecutorResolver:
    """The relay as `relay.tasks.build` makes it for the daemon (`_daemon`), with its real `sealed` and `served`."""
    context = _daemon(monkeypatch, desired)
    context.identity = SimpleNamespace(device=SimpleNamespace(device_id="executor"))
    monkeypatch.setattr(tasks, "central_secrets", lambda _context: SimpleNamespace(platform_key=lambda: None))
    env = SimpleNamespace(outbox=SimpleNamespace(enqueue=lambda *_args: None), clock=lambda: 0.0)
    built = tasks.build(context, env, hub=None)
    found = built.resolver
    assert isinstance(found, resolver.ExecutorResolver)
    # `operator.platform_of` asks the identity: none here, so no verified platform state (the pool plays no part)
    context.identity = None
    return found


def _secret(found: resolver.ExecutorResolver, org: str) -> Any:
    return asyncio.run(found.secret(_listed(org), families.FAMILIES["claude"].kinds["subscription"]))


def test_the_relay_admits_the_admins_private_organization_by_the_same_rule(
    record: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`relay.tasks.build` -> `ExecutorResolver.served` (its keyword, `tasks.py`) -> `hosted.private_served` ->
    `_desired(context)` and `admin_orgs` over the executor's verified logs -> the sealed use
    (`operator.sealed_use_allows`) of the record, which names `ADMINED` only."""
    found = _built(monkeypatch, ON)
    assert found.served(PRIVATE, OWNER) == {ADMINED}
    assert found.served(ADMINED, OWNER) == frozenset()  # an organization that is not private
    assert found.served(PRIVATE, OTHER) == frozenset()  # not the private organization's only user
    assert _secret(found, PRIVATE).value == "ADMINTOKEN"
    assert _secret(found, MEMBER_ONLY) == orders.SEALED_USE  # its own organization: the sealed use does not name it
    # the hub's switch off (the desired state does not name it): refused as before
    off = _built(monkeypatch, {"subscriptions": {"api": 8}})
    assert off.served(PRIVATE, OWNER) == frozenset()
    assert _secret(off, PRIVATE) == orders.SEALED_USE
    # the admin role gone from the executor's verified log: refused
    demoted = _built(monkeypatch, ON)
    book = getattr(demoted.context, BOOK)
    book.logs[ADMINED] = log_of(private=False, users={OWNER: "member"})
    assert _secret(demoted, PRIVATE) == orders.SEALED_USE
    # without a running service there is no desired state: nothing is added
    monkeypatch.setattr(gateways, "running_service", lambda _context: None)
    assert hosted.private_served(demoted.context, PRIVATE, OWNER) == frozenset()


PROGRAM_SUBSCRIPTION = families.FAMILIES["openai"].kinds["subscription"]
"""The injection of the second program's subscription (`openai_subscription`)."""
LOGIN = {
    "token": "test-not-a-real-access-token",
    "refresh_token": "r",
    "account_id": "test-account-1",
    "kind": "oauth_login",
}
"""The login of the organization `ADMINED`'s subscription of the second program."""


def _org_records(monkeypatch: pytest.MonkeyPatch, held: dict[str, str]) -> list[str]:
    """The executor's cache of the organizations' subscriptions of the second program: `held` maps an organization
    whose credential key the executor holds to the ID of its cached record; any other organization's opening is
    refused (`key_missing`). The organizations asked are returned in their order."""
    asked: list[str] = []

    @asynccontextmanager
    async def opened_copy(_context: Any, owner: str, kind: str) -> AsyncIterator[tuple[dict[str, Any], Any]]:
        assert kind == resolver.ORG_KIND
        asked.append(owner)
        if owner not in held:
            raise cache.CredentialUnavailable("key_missing")
        yield {"header": {"id": held[owner]}}, LOGIN

    @asynccontextmanager
    async def no_store(_pool: Any) -> AsyncIterator[Any]:
        yield None

    monkeypatch.setattr(cache, "opened_copy", opened_copy)
    monkeypatch.setattr(resolver, "store_session", no_store)
    without_program_records(monkeypatch)
    return asked


def _program_secret(found: resolver.ExecutorResolver, org: str, owner: str = OWNER) -> Any:
    listed = relay_books.Listed("s", "d", org, owner, "A" * 43, "openai", _listed(org).access, None)
    return asyncio.run(found.secret(listed, PROGRAM_SUBSCRIPTION))


def test_the_relay_opens_the_admins_organizations_subscription_of_the_second_program(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADR-1907 with ADR-1882 as amended: an order `shared` of the second program's subscription for a session of the
    admin's private organization opens the record of the organization `ADMINED` the owner is an active admin of by the
    executor's verified logs (`served`), with `ADMINED`'s credential key and only when its cached record is exactly the
    ordered one; the session's own organization is asked first, as before. A member who is no admin, another person's
    private organization (not the owner's), a lost admin role, the hub's switch off and a key the executor does not
    hold get `unreadable`, as before."""
    found = _built(monkeypatch, ON)
    asked = _org_records(monkeypatch, {ADMINED: RECORD})
    secret = _program_secret(found, PRIVATE)
    assert isinstance(secret, families.Secret)
    assert secret.value == LOGIN["token"]
    assert secret.fields == {"owner_id": ADMINED, "account_id": LOGIN["account_id"]}
    assert asked == [PRIVATE, ADMINED]  # the session's own organization first, then the one it is served for
    # the private organization's own record serves first: nothing else is asked
    asked = _org_records(monkeypatch, {PRIVATE: RECORD, ADMINED: RECORD})
    assert _program_secret(found, PRIVATE).fields["owner_id"] == PRIVATE
    assert asked == [PRIVATE]
    # another record of `ADMINED` than the ordered one: unreadable
    _org_records(monkeypatch, {ADMINED: "01a269d0-0000-7000-8000-00000000000c"})
    assert _program_secret(found, PRIVATE) == orders.UNREADABLE
    # the executor does not hold `ADMINED`'s key
    _org_records(monkeypatch, {})
    assert _program_secret(found, PRIVATE) == orders.UNREADABLE
    # a session of an organization of which the owner is a member only, and a session of the private organization of
    # another person (`OTHER` is not its only user member): only their own organization is asked
    asked = _org_records(monkeypatch, {ADMINED: RECORD})
    assert _program_secret(found, MEMBER_ONLY) == orders.UNREADABLE
    assert _program_secret(found, PRIVATE, OTHER) == orders.UNREADABLE
    assert asked == [MEMBER_ONLY, PRIVATE]
    # the hub's switch off: as before, only the session's organization
    off = _built(monkeypatch, {"subscriptions": {"api": 8}})
    asked = _org_records(monkeypatch, {ADMINED: RECORD})
    assert _program_secret(off, PRIVATE) == orders.UNREADABLE
    assert asked == [PRIVATE]
    # the admin role gone from the executor's verified log
    demoted = _built(monkeypatch, ON)
    getattr(demoted.context, BOOK).logs[ADMINED] = log_of(private=False, users={OWNER: "member"})
    asked = _org_records(monkeypatch, {ADMINED: RECORD})
    assert _program_secret(demoted, PRIVATE) == orders.UNREADABLE
    assert asked == [PRIVATE]


def _direct(monkeypatch: pytest.MonkeyPatch, desired_state: Any, org: str, owner: str = OWNER) -> Any:
    """`ordered._program_org`, the device's direct path of the organization's subscription of the second program
    (ADR-1882 amendment of 2026-12-23), for a session of `org` and `owner` on a daemon with the executor-less book of
    verified logs (`_daemon`); the provisioning of the opened login is replaced by its inputs."""
    context = _daemon(monkeypatch, desired_state)
    monkeypatch.setattr(runner_access, "own_body", lambda _env, _desired, kind, found, family: {"secret": found.secret})
    env = SimpleNamespace(context=context, desired=desired_state)
    desired = SimpleNamespace(org_id=org, owner_id=owner, session_id="s", parent_session_id="p", depth=1)
    order = orders.Order(seq=2, kind="subscription", source=orders.SHARED, subscription_id=RECORD)
    return asyncio.run(ordered._program_org(env, cast(Any, desired), order, cast(Any, None), "openai"))


def test_the_device_opens_the_admins_organizations_subscription_of_the_second_program(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADR-1907 on the device's direct path (`ordered._program_org`): an order of the second program's subscription
    for a session of the admin's private organization opens the record of the organization `ADMINED` the owner is an
    active admin of by this device's verified logs, with `ADMINED`'s credential key and only when its cached record is
    the ordered one; the session's own organization first, as before. A member who is no admin, another person's
    private organization, a lost admin role, the hub's switch off and a key not held: refused as before."""
    asked = _org_records(monkeypatch, {ADMINED: RECORD})
    found = _direct(monkeypatch, ON, PRIVATE)
    assert found.credential == {"secret": LOGIN["token"]}
    assert found.stamp.owner_id == ADMINED
    assert asked == [PRIVATE, ADMINED]
    asked = _org_records(monkeypatch, {PRIVATE: RECORD, ADMINED: RECORD})
    assert _direct(monkeypatch, ON, PRIVATE).stamp.owner_id == PRIVATE
    assert asked == [PRIVATE]
    for held, desired_state, org, owner in (
        ({ADMINED: "01a269d0-0000-7000-8000-00000000000c"}, ON, PRIVATE, OWNER),  # another record
        ({}, ON, PRIVATE, OWNER),  # the key not held
        ({ADMINED: RECORD}, ON, MEMBER_ONLY, OWNER),  # not private
        ({ADMINED: RECORD}, ON, PRIVATE, OTHER),  # not the private organization's only user
        ({ADMINED: RECORD}, {"subscriptions": {"api": 8}}, PRIVATE, OWNER),  # the switch off
    ):
        _org_records(monkeypatch, held)
        with pytest.raises(ordered.Refused) as refused:
            _direct(monkeypatch, desired_state, org, owner)
        assert refused.value.reason == orders.UNREADABLE
    # the admin role gone from this device's verified log
    _org_records(monkeypatch, {ADMINED: RECORD})
    context = _daemon(monkeypatch, ON)
    getattr(context, BOOK).logs[ADMINED] = log_of(private=False, users={OWNER: "member"})
    monkeypatch.setattr(runner_access, "own_body", lambda _env, _desired, kind, found, family: {"secret": found.secret})
    env = SimpleNamespace(context=context, desired=ON)
    desired = SimpleNamespace(org_id=PRIVATE, owner_id=OWNER, session_id="s", parent_session_id="p", depth=1)
    order = orders.Order(seq=2, kind="subscription", source=orders.SHARED, subscription_id=RECORD)
    with pytest.raises(ordered.Refused):
        asyncio.run(ordered._program_org(env, cast(Any, desired), order, cast(Any, None), "openai"))


def test_the_daemons_desired_state_is_read_when_none_is_given(monkeypatch: pytest.MonkeyPatch) -> None:
    """`private_served` without `desired` (the relay, the renewal of a bound session through `of_session`) reads the
    daemon's newest desired state (`_desired`); `of_desired` passes the desired state of its environment."""
    context = _daemon(monkeypatch, ON)
    assert hosted.private_served(context, PRIVATE, OWNER) == {ADMINED}
    session = SimpleNamespace(id="s", parent_id="p", depth=1, org_id=PRIVATE, owner_id=OWNER)
    assert asyncio.run(hosted.of_session(context, session)) == {OWN, PRIVATE, ADMINED}
    item = SimpleNamespace(session_id="s", parent_session_id="p", depth=1, org_id=PRIVATE, owner_id=OWNER)
    # the environment's desired state wins over the daemon's: off there, nothing is added
    env = SimpleNamespace(context=context, desired={"subscriptions": {"api": 8}})
    assert asyncio.run(hosted.of_desired(env, item)) == {OWN, PRIVATE}
    assert asyncio.run(hosted.of_desired(SimpleNamespace(context=context, desired=ON), item)) == {OWN, PRIVATE, ADMINED}


def test_without_a_verified_log_nothing_is_added() -> None:
    """A daemon that holds no book of verified logs (no identity, no book: it has verified nothing) proves no admin
    role: with the hub's switch on, `private_served` adds no organization, and the session is served for its own."""
    context = SimpleNamespace()
    assert hosted.private_served(context, PRIVATE, OWNER, ON) == frozenset()


# --- the runner's check of an order (`model.ordered.entry`) ---


def _ordered(monkeypatch: pytest.MonkeyPatch, released: frozenset[str], desired: Any = ON) -> Any:
    """`ordered.entry` of an order on the shared record for a session of `PRIVATE` whose device lists the record for
    `released` and whose sealed use names `ADMINED`."""
    context = _daemon(monkeypatch, desired)
    name = operator.SHARED_PREFIX + RECORD
    pool = operator.Pool()
    pool.released = {name: released}
    pool.shared[name] = operator.Entry((0, 0, 1, 0), "TOKEN")
    pool.uses[name] = operator.Use(owner=RECORD_OWNER, pool=False, orgs=frozenset({ADMINED}), version=1)

    async def refreshed(_context: Any) -> Any:
        return pool

    monkeypatch.setattr(operator, "refreshed", refreshed)
    env = SimpleNamespace(context=context, desired=desired)
    item: Any = SimpleNamespace(session_id="s", parent_session_id=None, depth=1, org_id=PRIVATE, owner_id=OWNER)
    order = orders.Order(2, "subscription", orders.SHARED, RECORD)
    return asyncio.run(ordered.entry(env, item, order))


def test_the_runners_check_admits_a_row_of_the_admins_organization(monkeypatch: pytest.MonkeyPatch) -> None:
    name, token, _identity = _ordered(monkeypatch, frozenset({ADMINED}))
    assert (name, token) == (operator.SHARED_PREFIX + RECORD, "TOKEN")
    for released, desired in (
        (frozenset({MEMBER_ONLY}), ON),  # the row names neither the session's organization nor an admin one
        (frozenset({ADMINED}), {"subscriptions": {"api": 8}}),  # the switch off
    ):
        with pytest.raises(ordered.Refused) as refused:
            _ordered(monkeypatch, released, desired)
        assert refused.value.reason == orders.NOT_RELEASED
    # the row names the session's own organization, the sealed use only the admin's: refused by the sealed use
    with pytest.raises(ordered.Refused) as refused:
        _ordered(monkeypatch, frozenset({PRIVATE}), {"subscriptions": {"api": 8}})
    assert refused.value.reason == orders.SEALED_USE
