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
from typing import Any

import pytest

from agent_runner.credentials import subscriptions
from agent_runner.crypto.log.state import USER
from agent_runner.model import hosted, orders
from agent_runner.orgs.book import ATTRIBUTE as BOOK
from agent_runner.relay import book as relay_books
from agent_runner.relay import families, resolver

OWNER = "01a269d0-0000-7000-8000-000000000006"
OTHER = "01a269d0-0000-7000-8000-000000000016"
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
    assert asyncio.run(served(ON, 1)) == {PRIVATE, ADMINED}
    assert asyncio.run(served({"subscriptions": {"api": 8}}, 1)) == {PRIVATE}


# --- the central relay ---


def _listed(org: str) -> relay_books.Listed:
    access = {"seq": 2, "kind": "subscription", "source": "shared", "subscription_id": RECORD}
    return relay_books.Listed("s", "d", org, OWNER, "A" * 43, "claude", access, None)


@pytest.fixture
def record(monkeypatch: pytest.MonkeyPatch) -> None:
    """A further subscription whose sealed use names `ADMINED` only."""
    found = subscriptions.Subscription(id=RECORD, owner=RECORD_OWNER, primary=False, version=1, record={})

    async def cached(_conn: Any, _record: str) -> Any:
        return found

    @asynccontextmanager
    async def opened(_context: Any, _found: Any) -> AsyncIterator[dict[str, Any]]:
        yield {"token": "ADMINTOKEN", "use": {"pool": False, "orgs": [ADMINED]}}

    @asynccontextmanager
    async def nothing(_pool: Any) -> AsyncIterator[Any]:
        yield None

    monkeypatch.setattr(subscriptions, "cached", cached)
    monkeypatch.setattr(subscriptions, "opened", opened)
    monkeypatch.setattr(resolver, "store_session", nothing)


def _named(_owner: str, use: object, org: str) -> bool:
    """The sealed use names the organization (the pool plays no part here)."""
    return isinstance(use, dict) and org in use.get("orgs", [])


def _secret(served: Any) -> Any:
    found = resolver.ExecutorResolver(
        SimpleNamespace(pool=None, config=SimpleNamespace()),
        platform_key=lambda: None,
        sealed=_named,
        served=served,
    )
    return asyncio.run(found.secret(_listed(PRIVATE), families.FAMILIES["claude"].kinds["subscription"]))


def test_the_relay_admits_the_admins_private_organization_by_the_same_rule(record: None) -> None:
    assert _secret(lambda org, owner: {ADMINED} if (org, owner) == (PRIVATE, OWNER) else frozenset()).value == (
        "ADMINTOKEN"
    )
    # off (the default), or an organization the sealed use does not name: refused as before
    assert _secret(lambda _org, _owner: frozenset()) == orders.SEALED_USE
    assert _secret(lambda _org, _owner: {MEMBER_ONLY}) == orders.SEALED_USE
    assert (
        asyncio.run(
            resolver.ExecutorResolver(
                SimpleNamespace(pool=None, config=SimpleNamespace()),
                platform_key=lambda: None,
                sealed=_named,
            ).secret(_listed(PRIVATE), families.FAMILIES["claude"].kinds["subscription"])
        )
        == orders.SEALED_USE
    )
