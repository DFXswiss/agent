"""U-HUB-subscriptions, ADR-1892 section 6b (Review 1 of pull request 2260): the hub's rule of who writes a
`subscription.address` (`agent_hub.events.addresses.check_writer`) for the authors the scene of the route tests does
not hold - an agent of the owner, an agent of an admin -, against a stored record read through a stand-in connection."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.errors import HubError
from agent_hub.events.addresses import check_writer

ORG = "0193002d-0000-7000-8000-0000000000d1"
OWNER = "0193002d-0000-7000-8000-0000000000a1"
OWNERS_AGENT = "0193002d-0000-7000-8000-0000000000a2"
ADMIN = "0193002d-0000-7000-8000-0000000000a3"
ADMINS_AGENT = "0193002d-0000-7000-8000-0000000000a4"
MEMBER = "0193002d-0000-7000-8000-0000000000a5"
REC = "0193002d-0000-7000-8000-0000000000c1"


class State:
    """The two facts of the verified log the rule reads (an agent acts for its user, `OrgState`)."""

    def acting(self, principal: str) -> str:
        return {OWNERS_AGENT: OWNER, ADMINS_AGENT: ADMIN}.get(principal, principal)

    def is_admin(self, principal: str) -> bool:
        return self.acting(principal) == ADMIN


class Connection:
    def __init__(self, row: tuple[str, str] | None) -> None:
        self.row = row

    def execute(self, _query: str, _params: Any) -> Any:
        row = self.row

        class Cursor:
            def fetchone(self) -> tuple[str, str] | None:
                return row

        return Cursor()


def _check(row: tuple[str, str] | None, author: str) -> bool:
    header = {"ref": REC, "author": author, "org": ORG}
    try:
        check_writer(Connection(row), header, State())  # type: ignore[arg-type]
    except HubError as error:
        return error.code != "forbidden"
    return True


@pytest.mark.parametrize(
    ("author", "allowed"), [(OWNER, True), (OWNERS_AGENT, True), (ADMIN, False), (ADMINS_AGENT, False), (MEMBER, False)]
)
def test_a_persons_record_takes_its_owner_and_the_owners_agent(author: str, allowed: bool) -> None:
    assert _check((OWNER, "user"), author) is allowed


@pytest.mark.parametrize(
    ("author", "allowed"), [(ADMIN, True), (ADMINS_AGENT, True), (OWNER, False), (OWNERS_AGENT, False), (MEMBER, False)]
)
def test_an_organizations_record_takes_its_admins_and_their_agents(author: str, allowed: bool) -> None:
    assert _check((ORG, "org"), author) is allowed


def test_a_record_of_another_organization_or_none_is_refused() -> None:
    assert _check(("0193002d-0000-7000-8000-0000000000d2", "org"), ADMIN) is False
    assert _check(None, ADMIN) is False
