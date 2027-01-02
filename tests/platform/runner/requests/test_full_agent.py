"""Whether the requester of a device request is its person's agent with full access (`requests.service.full_agent_of`,
ADR-4880 section 7, ADR-5431): the device decides it alone, from the log it verified of the one organization that
counts - the organization of the request, else the person's private organization - and a revocation in any log it
verified takes the agent away. No store and no hub: the logs are built and verified here."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.log import verify
from agent_runner.crypto.log.state import Principal
from agent_runner.crypto.log.vectors import LogBuilder, pid, pub, sig_pk
from agent_runner.orgs.book import OrgBook
from agent_runner.requests.service import (
    Incoming,
    Refused,
    RequestClosed,
    RequestService,
    full_agent_of,
    own_org,
    same_keys,
)

OLGA, ZOE = pid("olga"), pid("zoe")
BOT, ZOE_BOT = pid("olga/bot"), pid("zoe/bot")
HOME, SECOND, TEAM, ZOE_HOME = pid("olga/home"), pid("olga/second"), pid("team"), pid("zoe/home")


@dataclass
class Book:
    """The part of `orgs.book.OrgBook` the decision reads: the verified logs of the organizations this device acts
    in."""

    logs: dict[str, verify.VerifiedLog] = field(default_factory=dict)

    def acting_orgs(self) -> list[str]:
        return sorted(self.logs)

    def log(self, org: str) -> verify.VerifiedLog | None:
        return self.logs.get(org)

    def excluded(self, _org: str) -> frozenset[str]:
        return frozenset()

    def put(self, log: LogBuilder, founder: str) -> Book:
        self.logs[log.org] = verify.verify_log(log.entries, sig_pk(founder))
        return self


def home(org: str = HOME, owner: str = "olga", agent: str = "olga/bot", access: str | None = "full") -> LogBuilder:
    """The private organization of `owner` whose log names `agent` with the kind of access `access`."""
    log = LogBuilder(org=org)
    log.genesis(owner, default_wg=pid(org + "/wg"), private=True)
    log.agent_add(owner, agent, owner, 1, alongside=True, access=access)
    return log


def team(access: str | None = "full") -> LogBuilder:
    """A team organization of `zoe` in which `olga` is a member and olga's agent one with `access`."""
    log = LogBuilder(org=TEAM)
    log.genesis("zoe", default_wg=pid("team/wg"))
    log.invite_user("zoe", "olga")
    log.accept("olga")
    log.agent_add("olga", "olga/bot", "olga", 1, alongside=True, access=access)
    return log


LABELS = {BOT: "olga/bot", ZOE_BOT: "zoe/bot", OLGA: "olga", pid("nobody"): "nobody"}
"""The label whose keys a principal of these tests signs and is sealed to."""


def keys(label: str) -> tuple[bytes, bytes]:
    """`(sig, kem)` of a label, as a verified request carries them (`Incoming.user_sig`, `Incoming.user_kem`)."""
    found = pub(label)
    return b64u_decode(found["sig"]), b64u_decode(found["kem"])


def full(
    book: Book, agent: str = BOT, person: str = OLGA, org: str | None = None, signed_as: str | None = None
) -> bool:
    """The decision for a request of `agent` verified under the keys of `signed_as` (default: the agent's own)."""
    sig, kem = keys(signed_as or LABELS[agent])
    return full_agent_of(cast(OrgBook, book), agent, person, org, sig=sig, kem=kem)


def test_the_persons_agent_with_full_access_is_proven_by_the_log_of_the_private_organization() -> None:
    book = Book().put(home(), "olga")
    assert own_org(cast(OrgBook, book), OLGA) == HOME
    assert full(book)


def test_an_agent_of_a_session_and_an_agent_without_a_proven_kind_are_none() -> None:
    assert not full(Book().put(home(access="session"), "olga"))
    assert not full(Book().put(home(access=None), "olga"))


def test_an_agent_counts_for_its_own_person_alone() -> None:
    book = Book().put(home(), "olga").put(home(ZOE_HOME, "zoe", "zoe/bot"), "zoe")
    assert full(book, ZOE_BOT, ZOE)
    assert not full(book, ZOE_BOT, OLGA)  # another person's agent
    assert not full(book, BOT, ZOE)
    assert not full(book, OLGA, OLGA)  # a person is no agent
    assert not full(book, pid("nobody"), OLGA)


def test_a_revoked_agent_is_none_whichever_verified_log_shows_it() -> None:
    gone = home()
    gone.add("remove", "olga", subject=BOT)
    assert not full(Book().put(gone, "olga"))
    # the private organization still names it, the log of another organization shows the person removed it
    elsewhere = team()
    elsewhere.add("remove", "olga", subject=BOT)
    assert not full(Book().put(home(), "olga").put(elsewhere, "zoe"))
    # taken back to the limits of a session
    limited = home()
    limited.add("agent_access", "olga", subject=BOT, access="session")
    assert not full(Book().put(limited, "olga"))


def test_a_request_about_an_organization_is_decided_by_the_log_of_that_organization() -> None:
    book = Book().put(home(), "olga").put(team(access="session"), "zoe")
    assert full(book)  # the person's own matter
    assert not full(book, org=TEAM)  # the team's log names the limits of a session: the private one never stands in
    assert full(Book().put(team(), "zoe"), org=TEAM)
    assert not full(Book().put(team(), "zoe"))  # no private organization here: nothing proves the person's own matter
    assert not full(Book().put(home(), "olga"), org=TEAM)  # an organization this device does not act in


def test_without_exactly_one_private_organization_nothing_is_proven() -> None:
    assert own_org(cast(OrgBook, Book()), OLGA) is None
    assert not full(Book())
    two = Book().put(home(), "olga").put(home(SECOND), "olga")
    assert own_org(cast(OrgBook, two), OLGA) is None
    assert not full(two)
    # a team organization is never the private one, whoever its only user is
    alone = LogBuilder(org=TEAM)
    alone.genesis("olga", default_wg=pid("team/wg"))
    alone.agent_add("olga", "olga/bot", "olga", 1, alongside=True, access="full")
    assert not full(Book().put(alone, "olga"))


def test_a_hub_that_gave_no_answer_is_told_from_one_that_ended_the_request() -> None:
    """`RequestClosed.unanswered`: no connection and the hub's own codes for serving nobody right now are no decision
    about the request; every other code is the hub's refusal."""
    for code in ("hub_unreachable", "unavailable", "rate_limited", "backup_unhealthy"):
        assert RequestClosed(code).unanswered
    for code in ("key_revoked", "not_found", "forbidden", "state_conflict"):
        assert not RequestClosed(code).unanswered


def test_the_deciding_log_certifies_the_keys_of_the_request_not_the_id_alone() -> None:
    """A principal is its keys in the log that decides: a request verified under other keys than the ones that log
    names for the agent proves nothing, whatever ID it carries, and an answer is sealed to the certified key alone."""
    book = Book().put(home(), "olga").put(home(ZOE_HOME, "zoe", "zoe/bot"), "zoe")
    assert full(book)
    assert not full(book, signed_as="zoe/bot")  # the keys another verified log certifies, for another agent
    assert not full(book, signed_as="olga")  # the person's own keys are not the agent's
    sig, kem = keys("olga/bot")
    other_sig, other_kem = keys("zoe/bot")
    decide = cast(OrgBook, book)
    assert full_agent_of(decide, BOT, OLGA, sig=sig, kem=kem)
    assert not full_agent_of(decide, BOT, OLGA, sig=other_sig, kem=kem)  # signed with another key
    assert not full_agent_of(decide, BOT, OLGA, sig=sig, kem=other_kem)  # the answer would be sealed to another key
    assert not full_agent_of(decide, BOT, OLGA, sig=b"", kem=b"")  # a request that names no verified key
    named = cast(Principal, book.logs[HOME].state.member(BOT))
    assert same_keys(named, sig, kem)
    assert not same_keys(None, sig, kem)
    assert not same_keys(named, other_sig, other_kem)


def _incoming(user: str, owner: str, agent_of: str | None, signed_as: str | None = None) -> Incoming:
    sig, kem = keys(signed_as or LABELS[user])
    return Incoming(
        id="0192f3a4-0000-7000-8000-0000000000f1",
        user=user,
        kind="process.profile",
        follows="",
        ts=0.0,
        body={},
        user_kem=kem,
        owner=owner,
        person=agent_of is None,
        agent_of=agent_of,
        user_sig=sig,
    )


def test_the_service_asks_for_the_organization_of_the_request(monkeypatch: Any) -> None:
    """`RequestService.full_agent`: the person's own request by the private organization, a request whose owner is an
    organization by that organization, and a person's own request never."""
    book = Book().put(home(), "olga").put(team(access="session"), "zoe")
    monkeypatch.setattr("agent_runner.requests.service.book_for", lambda _context: book)
    service = cast(Any, RequestService.__new__(RequestService))
    service.context = object()
    assert service.full_agent(_incoming(BOT, OLGA, OLGA))
    assert not service.full_agent(_incoming(BOT, TEAM, OLGA))
    assert not service.full_agent(_incoming(OLGA, OLGA, None))
    assert not service.full_agent(_incoming(ZOE_BOT, OLGA, OLGA))
    # the request carries the agent's ID, but was verified under other keys than the deciding log certifies
    assert not service.full_agent(_incoming(BOT, OLGA, OLGA, signed_as="zoe/bot"))


def test_a_request_about_an_organization_is_verified_under_the_keys_its_log_certifies() -> None:
    """`RequestService.org_owner`: the organization's log decides who its admin is, so it also names the keys the
    request was verified with; a principal with the same ID and other keys is `key_unknown`."""
    book = Book().put(team(), "zoe")
    service = cast(Any, RequestService.__new__(RequestService))
    service.context = SimpleNamespace(identity=SimpleNamespace(device=SimpleNamespace(device_id=pid("device"))))
    named = cast(Principal, book.logs[TEAM].state.member(ZOE))
    other = replace(named, sig=pub("olga")["sig"], kem=pub("olga")["kem"])
    body = {"owner": TEAM}
    with pytest.raises(Refused) as refused:
        service.org_owner(cast(OrgBook, book), ZOE, body, "claude.login", other)
    assert refused.value.code == "key_unknown"
    # with the certified keys the check of the keys passes: the next one is whether this device reads the key
    with pytest.raises(Refused) as refused:
        service.org_owner(cast(OrgBook, book), ZOE, body, "claude.login", named)
    assert refused.value.code == "device_not_assigned"
