"""U-TOOL-subscriptions (owner order of 2026-12-23, ADR-1892 section 6b): the agent tool names every subscription by
its e-mail address by the rule of the web (`agent_platform.subaddresses`): the newest `subscription.address` of a record
only from an author who may open it - an active admin for an organization's, the owner (or its agent) for a person's,
a holder of the platform role `operator` for one of the pool -, else the sentence with its ID and who stores it. Every
address is invented (example.com)."""

from __future__ import annotations

from typing import Any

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
    found.platform = None
    missing = subaddresses.named(found, REC, None)
    assert missing["address_missing"] == "operators"
    assert missing["title"] == (
        f"Address not stored yet (subscription {REC}) - the operator opens “My subscriptions”, which stores it for the"
        " members."
    )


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
    assert outside["title"].startswith(f"No address can be stored here (subscription {REC}) - it comes from the")
    # once the operator is a member, its step is named again
    members.principals[OPERATOR] = object()
    assert subaddresses.named(found, REC, None)["address_missing"] == "operators"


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


def test_a_member_of_another_organization_reads_nothing_of_it() -> None:
    # the reader opens only OTHER_ORG: an organization's subscription of ORG has no address for it
    found = book({OTHER_ORG: [(REC, "elsewhere@example.com", ADMIN)]})
    missing = subaddresses.named(found, REC, ORG)
    assert (missing["address_missing"], REC in missing["title"]) == ("person", True)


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
