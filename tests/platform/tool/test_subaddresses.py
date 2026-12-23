"""U-TOOL-subscriptions (owner order of 2026-12-23, ADR-1892 section 6b): the agent tool names every subscription by
its e-mail address by the rule of the web (`agent_platform.subaddresses`): the newest `subscription.address` of a record
only from an author who may open it - an active admin for an organization's, the owner (or its agent) for a person's,
a holder of the platform role `operator` for one of the pool -, else the sentence with its ID and who stores it. Every
address is invented (example.com)."""

from __future__ import annotations

from typing import Any

import pytest

from agent_platform import account as account_module
from agent_platform import subaddresses
from agent_platform.errors import PlatformError
from agent_platform.subaddresses import Book

ORG = "0193002d-0000-7000-8000-0000000000d1"
OTHER_ORG = "0193002d-0000-7000-8000-0000000000d2"
ADMIN = "0193002d-0000-7000-8000-0000000000a1"
MEMBER = "0193002d-0000-7000-8000-0000000000a2"
AGENT = "0193002d-0000-7000-8000-0000000000a3"
OPERATOR = "0193002d-0000-7000-8000-0000000000a4"
REC = "0193002d-0000-7000-8000-0000000000c1"


class Log:
    """The few facts of a verified organization log the rule reads."""

    def is_admin(self, principal: str) -> bool:
        return principal == ADMIN

    def acting(self, principal: str) -> str:
        return MEMBER if principal == AGENT else principal


class Platform:
    def has_role(self, user: str, role: str) -> bool:
        return user == OPERATOR and role == "operator"


def book(events: dict[str, list[tuple[str, str, str]]]) -> Book:
    found = Book(orgs=sorted(events), events=events, logs={org: Log() for org in events})  # type: ignore[misc]
    found.platform = Platform()  # type: ignore[assignment]
    return found


def test_an_organizations_subscription_takes_only_an_admins_address_the_newest_first() -> None:
    found = book(
        {
            ORG: [
                (REC, "first@example.com", ADMIN),
                (REC, "second@example.com", ADMIN),
                # a member who is no admin cannot rename it; an address out of form is none
                (REC, "member@example.com", MEMBER),
                (REC, "no address", ADMIN),
            ]
        }
    )
    assert subaddresses.named(found, REC, ORG) == {"title": "second@example.com", "email": "second@example.com"}


def test_a_persons_share_takes_only_its_owners_address_also_through_its_agent() -> None:
    found = book({ORG: [(REC, "by-admin@example.com", ADMIN), (REC, "by-agent@example.com", AGENT)]})
    assert subaddresses.named(found, REC, MEMBER)["title"] == "by-agent@example.com"
    assert subaddresses.named(found, REC, "someone-else")["address_missing"] == "person"


def test_a_pool_subscription_takes_only_an_operators_address() -> None:
    found = book({ORG: [(REC, "pool@example.com", OPERATOR)]})
    assert subaddresses.named(found, REC, None)["title"] == "pool@example.com"
    # without the verified platform log nobody is known as the operator: the address is not loaded (D8), never "not
    # stored"
    found.platform = None
    missing = subaddresses.named(found, REC, None)
    assert missing == {
        "title": f"Address not loaded (subscription {REC}) - run the command again.",
        "address_missing": "unloaded",
    }


def test_a_pool_subscription_where_the_operator_is_no_member_says_who_can_make_it_stored() -> None:
    # Review 1 of pull request 2260 (D3): an organization's scope has no key a non-member could seal to, so the operator
    # cannot store the address where it is no member; the row names the step that works
    class Members:
        def __init__(self) -> None:
            self.principals: dict[str, object] = {ADMIN: object(), MEMBER: object()}

        def member(self, principal: str) -> object | None:
            return self.principals.get(principal)

    members = Members()
    found = Book(orgs=[ORG], events={ORG: []}, logs={ORG: members})  # type: ignore[dict-item]
    found.platform = Platform()  # type: ignore[assignment]
    outside = subaddresses.named(found, REC, None)
    assert outside["address_missing"] == "outside"
    assert outside["title"] == (
        f"Address not stored (pool subscription {REC}) - its address reaches only organizations with a platform"
        " operator as a member; an admin of this organization adds a platform operator as a member, then the operator's"
        " next visit to “My subscriptions” stores it."
    )
    assert "the operator opens" not in outside["title"]
    # once the operator is a member, its step is named again
    members.principals[OPERATOR] = object()
    stored = subaddresses.named(found, REC, None)
    assert stored == {
        "title": (
            f"Address not stored yet (subscription {REC}) - the operator opens “My subscriptions”, which stores it for"
            " the members."
        ),
        "address_missing": "operators",
    }


def test_an_organization_that_could_not_be_read_says_not_loaded_never_not_stored() -> None:
    found = book({OTHER_ORG: []})
    found.failed = [ORG]
    # an organization's subscription of the unread organization (an owner the reader knows: an organization, D9)
    unread = subaddresses.named(found, REC, ORG)
    assert unread == {
        "title": f"Address not loaded (subscription {REC}) - run the command again.",
        "address_missing": "unloaded",
    }
    # a person's share could stand in the unread organization as well
    assert subaddresses.named(found, REC, MEMBER)["address_missing"] == "unloaded"


def test_an_address_in_another_organizations_scope_never_names_an_organizations_subscription() -> None:
    # the reader is a member of both: ORG's subscription is looked up in ORG's scope only, never in OTHER_ORG's (where
    # another organization's admin wrote one); ORG is an organization of the reader, so its admins store it (D9)
    found = book({ORG: [], OTHER_ORG: [(REC, "elsewhere@example.com", ADMIN)]})
    missing = subaddresses.named(found, REC, ORG)
    assert missing["address_missing"] == "admins"
    assert missing["title"].startswith(f"Address not stored yet (subscription {REC}) - an admin of the organization")
    assert "elsewhere@example.com" not in str(missing)


def test_an_own_record_by_its_address_or_why_it_shows_none() -> None:
    assert subaddresses.own_title({"id": REC, "email": "own@example.com"}) == {"title": "own@example.com"}
    none = subaddresses.own_title({"id": REC, "email": None})
    assert (none["address_missing"], none["title"].startswith(f"No address stored (subscription {REC})")) == (
        "none",
        True,
    )
    assert subaddresses.own_title({"id": REC, "status": "unverifiable"})["address_missing"] == "unverifiable"
    assert subaddresses.missing("gone", REC)["title"].startswith(f"Subscription {REC} is no longer in your list")


def test_the_own_keys_are_the_records_a_user_sealed_itself() -> None:
    found = book({ORG: [(REC, "mine@example.com", AGENT), ("other", "x@example.com", ADMIN)]})
    assert found.own_keys(MEMBER) == [REC]


def test_the_read_takes_the_newest_pages_only_and_a_flood_hides_no_trusted_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Review 1 of pull request 2260 (D2): the tool reads the newest `ADDRESS_PAGES` pages, as the web does; the hub's
    # receipt check lets only the record's writers write, so a member's flood (an older hub's events) stays untrusted
    total = account_module.ADDRESS_PAGES * account_module.PAGE + 500
    stored: list[dict[str, Any]] = [
        {"scope_seq": seq, "event": {"ref": REC, "author": MEMBER, "email": f"flood-{seq}@example.com"}}
        for seq in range(1, total)
    ]
    stored.append({"scope_seq": total, "event": {"ref": REC, "author": ADMIN, "email": "admin@example.com"}})
    asked: list[str] = []

    class Author:
        def __init__(self, principal: str) -> None:
            self.id, self.sig = principal, "AA"

    class At:
        def __init__(self) -> None:
            self.org = ORG
            self.principals = {MEMBER: Author(MEMBER), ADMIN: Author(ADMIN)}

    class Verified:
        def __init__(self) -> None:
            self.state = At()

        def state_at(self, _lh: int) -> At:
            return self.state

    class Reader:
        def org_log(self, _org: str) -> Verified:
            return Verified()

        def keys(self, _org: str) -> dict[tuple[str, str, int], bytes]:
            return {("org", ORG, 1): b"k"}

        def call(self, _method: str, target: str) -> dict[str, Any]:
            asked.append(target)
            before = int(target.rsplit("before=", 1)[1])
            older = [item for item in reversed(stored) if item["scope_seq"] < before]
            page = older[: account_module.PAGE]
            more = len(older) > len(page)
            return {"events": page, "next_before": page[-1]["scope_seq"] if more else None}

    def checked(event: dict[str, Any], _log: Any) -> tuple[dict[str, Any], None]:
        return {"ref": event["ref"], "author": event["author"], "lh": 1, "epoch": 1}, None

    monkeypatch.setattr(account_module, "check_event", checked)
    monkeypatch.setattr(
        account_module, "open_event", lambda _key, event, _sig: f'{{"email":"{event["email"]}"}}'.encode()
    )
    found = account_module.Account.subscription_addresses(Reader(), ORG)  # type: ignore[arg-type]
    # five requests of the newest pages, oldest first as the book reads them; the oldest 500 events are never read
    assert len(asked) == account_module.ADDRESS_PAGES
    assert len(found) == account_module.ADDRESS_PAGES * account_module.PAGE
    assert found[-1] == (REC, "admin@example.com", ADMIN)
    assert found[0][1] == "flood-501@example.com"
    # the member's flood names nothing: the organization's subscription takes its admin's address
    assert subaddresses.named(book({ORG: found}), REC, ORG)["title"] == "admin@example.com"


def test_reading_the_book_leaves_out_an_organization_that_cannot_be_read() -> None:
    class Account:
        def platform(self) -> Any:
            return Platform()

        def me(self) -> dict[str, Any]:
            return {"orgs": [{"org_id": ORG}, {"org_id": OTHER_ORG}]}

        def subscription_addresses(self, org: str) -> list[tuple[str, str, str]]:
            if org == OTHER_ORG:
                raise PlatformError("hub_refused", reason="unavailable")
            return [(REC, "org@example.com", ADMIN)]

        def org_log(self, _org: str) -> Any:
            class Verified:
                state = Log()

            return Verified()

    found = subaddresses.read_book(Account())
    assert (found.orgs, found.address(REC, ORG)) == ([ORG], "org@example.com")
