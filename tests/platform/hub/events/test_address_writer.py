"""U-HUB-subscriptions, ADR-1892 section 6b (Review 1 of pull request 2260): the hub's rule of who writes a
`subscription.address` (`agent_hub.events.addresses.check_writer`) for the authors the scene of the route tests does
not hold - an agent of the owner, an agent of an admin -, against the owners of the call's records as `owners` reads
them in one statement."""

from __future__ import annotations

import pytest

from agent_hub.errors import HubError
from agent_hub.events.addresses import ADDRESS, Records, canonical, check_writer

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


def _check(row: tuple[str, str] | None, author: str) -> bool:
    header = {"ref": REC, "author": author, "org": ORG}
    try:
        check_writer({} if row is None else {REC: row}, header, State())  # type: ignore[arg-type]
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


def test_only_the_canonical_form_of_a_record_id_is_checked_and_counted() -> None:
    # Review 1 of pull request 2260: another spelling of a record's ID would pass the writer's check and escape the
    # count of its events (`c.id::text` is the canonical form): the address check refuses it before it counts
    assert canonical(REC) is True
    for other in (REC.upper(), REC.replace("-", ""), f"uuid:{REC}", f"urn:uuid:{REC}", f"{{{REC}}}", "", 7):
        assert canonical(other) is False, other

    class Unused:
        def execute(self, _query: str, _params: object) -> object:
            raise AssertionError("no record is read for a spelling that names none")

    for other in (REC.upper(), f"urn:uuid:{REC}"):
        header = {"kind": ADDRESS, "ref": other, "author": OWNER, "org": ORG, "scope_id": ORG}
        records = Records(Unused(), [header])  # type: ignore[arg-type]
        with pytest.raises(HubError) as refused:
            records.check(header, State())  # type: ignore[arg-type]
        assert refused.value.code == "forbidden"
        assert records.counts == {}


def test_a_record_of_another_organization_or_none_is_refused() -> None:
    assert _check(("0193002d-0000-7000-8000-0000000000d2", "org"), ADMIN) is False
    assert _check(None, ADMIN) is False
