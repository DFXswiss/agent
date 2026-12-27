"""`agent-platform org catch-up --org <org_id> --trust "<org name>"` (ADR-082 section 9.1 as amended,
`agent_platform.trust`): the organizations an agent of the user joined for it and that wait for the person's
confirmation since that agent was superseded, with the question the agent must ask; the `trust` entry the command plans
only for such an organization and only with its exact verified name, before its catch-up; and the reminder the upkeep
gives before every writing command. The logs are built with the reference builders (`agent_runner.crypto.log.vectors`)
and verified by the copied verifier."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform import credkey, keywraps, membership, revoke, selfadd, trust, upkeep
from agent_platform.account import LogUnverifiable
from agent_platform.errors import PlatformError
from agent_runner.crypto.log import vectors as v
from agent_runner.crypto.log.verify import VerifiedLog, verify_log

ALICE = v.pid("alice")
Json = dict[str, Any]


def founded_by_agent() -> VerifiedLog:
    """alice's org, founded through her agent `bot` (the agent signed her `genesis`)."""
    log = v.LogBuilder()
    log.genesis(agent="bot")
    return verify_log(log.entries, v.sig_pk("alice"))


def superseding() -> VerifiedLog:
    """alice's second org, in which her agent `bot6` (generation 2) supersedes `bot`."""
    log = v.LogBuilder(v.ORG_B)
    log.genesis(default_wg=v.WB)
    log.agent_add("alice", "bot6", "alice", 2)
    return verify_log(log.entries, v.sig_pk("alice"))


@dataclass
class Stub:
    """An account of alice with verified logs and the org names; an org without a log is not readable now."""

    logs: dict[str, VerifiedLog]
    named: dict[str, str] = field(default_factory=dict)
    listed: list[str] | None = None
    user_id: str = ALICE

    def me(self) -> Json:
        return {"orgs": [{"org_id": org} for org in (self.listed or self.logs)] + ["no record"]}

    def org_log(self, org: str) -> VerifiedLog:
        if org not in self.logs:
            raise PlatformError("hub_refused", hub_error="not_member")
        return self.logs[org]

    def names(self, org: str) -> SimpleNamespace:
        if org not in self.named:
            raise PlatformError("hub_unreachable")
        return SimpleNamespace(org=self.named[org])


def planned(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[dict[str, object]] | None]]:
    """`membership.submit` replaced: the planned entries per org (nothing is built or sent)."""
    seen: list[tuple[str, list[dict[str, object]] | None]] = []

    def submit(account: Any, org: str, planner: Callable[..., Any]) -> None:
        seen.append((org, planner(account.org_log(org), account.user_id)))

    monkeypatch.setattr(membership, "submit", submit)
    return seen


def test_an_org_a_superseded_agent_joined_waits_for_the_persons_confirmation() -> None:
    stub = Stub({v.ORG: founded_by_agent(), v.ORG_B: superseding()}, {v.ORG: "Acme Labs"})
    (waiting,) = trust.pending(stub)  # type: ignore[arg-type]
    assert waiting["org_id"] == v.ORG
    assert waiting["name"] == "Acme Labs"
    assert waiting["command"] == f"agent-platform org catch-up --org {v.ORG} --trust 'Acme Labs'"
    assert waiting["ask"].startswith("Ask the person whether they belong to the organization 'Acme Labs' on purpose")
    assert "never on your own" in waiting["ask"]
    # without the superseding log nothing is revoked: nothing waits
    assert trust.pending(Stub({v.ORG: founded_by_agent()})) == []  # type: ignore[arg-type]
    # an org whose log cannot be read now is left out; its name may be unknown, then the command names no org name
    unread = Stub({v.ORG: founded_by_agent(), v.ORG_B: superseding()}, listed=[v.ORG, v.ORG_B, v.W1])
    (nameless,) = trust.pending(unread)  # type: ignore[arg-type]
    assert (nameless["org_id"], nameless["name"]) == (v.ORG, None)
    assert nameless["command"] == f'agent-platform org catch-up --org {v.ORG} --trust "<org name>"'


def test_an_organization_counts_as_agreed_until_the_agent_that_joined_it_is_replaced() -> None:
    stub = Stub({v.ORG: founded_by_agent(), v.ORG_B: superseding()})
    assert trust.agreed(stub, [v.ORG, v.ORG_B]) == {v.ORG_B}  # type: ignore[arg-type]
    # no log revokes the agent
    assert trust.agreed(stub, [v.ORG]) == {v.ORG}  # type: ignore[arg-type]
    # an organization whose log cannot be read is no answer
    with pytest.raises(PlatformError):
        trust.agreed(stub, [v.ORG_B, v.W1])  # type: ignore[arg-type]
    # the person confirmed it since
    confirmed = v.LogBuilder(v.ORG, founded_by_agent().entries)
    confirmed.add("trust", "alice", subject=ALICE)
    stub.logs[v.ORG] = verify_log(confirmed.entries, v.sig_pk("alice"))
    assert trust.agreed(stub, [v.ORG, v.ORG_B]) == {v.ORG, v.ORG_B}  # type: ignore[arg-type]


def test_with_an_untrusted_log_only_what_the_person_signed_counts_as_agreed() -> None:
    """The untrusted log may be the one that revokes the agent, so an agent's entry counts for nothing then."""

    class Untrusting(Stub):
        def org_log(self, org: str) -> VerifiedLog:
            if org == v.W1:
                raise LogUnverifiable("hub_refused", reason="founder_untrusted")
            return super().org_log(org)

    by_agent = founded_by_agent()
    stub = Untrusting({v.ORG: by_agent, v.ORG_B: superseding()})
    # joined by the person's own key: agreed, whatever the untrusted log says
    assert trust.agreed(stub, [v.ORG_B, v.W1]) == {v.ORG_B}  # type: ignore[arg-type]
    # joined by an agent no readable log revokes: agreed only while every log can be read
    assert trust.agreed(stub, [v.ORG]) == {v.ORG}  # type: ignore[arg-type]
    assert trust.agreed(stub, [v.ORG, v.W1]) == frozenset()  # type: ignore[arg-type]
    # the confirmation of that agent does not change it, the person's own does
    for signer, expected in (("bot", frozenset()), ("alice", {v.ORG})):
        confirmed = v.LogBuilder(v.ORG, by_agent.entries)
        confirmed.add("trust", signer, subject=ALICE)
        stub.logs[v.ORG] = verify_log(confirmed.entries, v.sig_pk("alice"))
        assert trust.agreed(stub, [v.ORG, v.W1]) == expected  # type: ignore[arg-type]


def test_org_trust_plans_the_trust_entry_only_where_it_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = planned(monkeypatch)
    stub = Stub({v.ORG: founded_by_agent(), v.ORG_B: superseding()}, {v.ORG: "Acme", v.ORG_B: "Beta"})
    # only with the org's exact verified name, the name the person confirmed
    for wrong in ("Acme Corp", "acme", ""):
        with pytest.raises(PlatformError) as mismatch:
            trust.org_trust(stub, v.ORG, wrong)  # type: ignore[arg-type]
        assert (mismatch.value.code, mismatch.value.fields) == ("invalid_argument", {"reason": "org_name_mismatch"})
    assert seen == []
    done = trust.org_trust(stub, v.ORG, " Acme ")  # type: ignore[arg-type]
    assert seen == [(v.ORG, [{"type": "trust", "subject": ALICE}])]
    assert done == {"org_id": v.ORG, "changed": False, "name": "Acme"}
    # an org that does not wait (alice joined it by her own key): nothing is planned
    assert trust.org_trust(stub, v.ORG_B, "Beta")["changed"] is False  # type: ignore[arg-type]
    assert seen[-1] == (v.ORG_B, None)
    # an org whose name is not known cannot be confirmed
    with pytest.raises(PlatformError) as unnamed:
        trust.org_trust(Stub(stub.logs), v.ORG, "Acme")  # type: ignore[arg-type]
    assert unnamed.value.fields == {"reason": "org_name_mismatch"}
    with pytest.raises(PlatformError) as malformed:
        trust.org_trust(stub, "not-an-id", "Acme")  # type: ignore[arg-type]
    assert malformed.value.code == "invalid_argument"


def test_the_upkeep_names_the_orgs_that_wait_and_reports_a_failing_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(revoke, "cleanup", lambda account: [])
    monkeypatch.setattr(selfadd, "add_everywhere", lambda account: ([], []))
    monkeypatch.setattr(upkeep, "_orgs", lambda account, report: [])
    monkeypatch.setattr(credkey, "rotate_if_owed", lambda account: {"status": "not_owed"})
    monkeypatch.setattr(credkey, "follow_replacements", lambda account: {})
    waiting = [{"org_id": v.ORG, "name": "Acme", "ask": "Ask the person", "command": "agent-platform org catch-up"}]
    monkeypatch.setattr(trust, "pending", lambda account, orgs: waiting)
    report: Json = {}
    upkeep.prepare(None, report)  # type: ignore[arg-type]
    assert report == {"unconfirmed_orgs": waiting}
    monkeypatch.setattr(trust, "pending", lambda account, orgs: [])
    report = {}
    upkeep.prepare(None, report)  # type: ignore[arg-type]
    assert report == {}

    def refused(account: Any, orgs: list[str]) -> list[Json]:
        raise PlatformError("hub_unreachable")

    monkeypatch.setattr(trust, "pending", refused)
    report = {}
    upkeep.prepare(None, report)  # type: ignore[arg-type]
    assert report == {"errors": [{"step": "trust", "error": "hub_unreachable"}]}


def test_catch_up_with_trust_confirms_first_and_without_it_never(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def confirmed(account: Any, org: str, name: str) -> Json:
        calls.append(f"trust {org} {name}")
        return {"org_id": org, "changed": True, "seq": 3, "rotated": [], "name": "Acme"}

    def caught_up(account: Any, org: str) -> Json:
        calls.append(f"catch-up {org}")
        return {"org_id": org, "offered": 1, "wrapped": 1}

    monkeypatch.setattr(trust, "org_trust", confirmed)
    monkeypatch.setattr(keywraps, "org_catch_up", caught_up)
    trusting = SimpleNamespace(org=v.ORG, trust="Acme")
    done = keywraps._catch_up(None, trusting, None)  # type: ignore[arg-type]
    assert done == {"org_id": v.ORG, "offered": 1, "wrapped": 1, "trusted": True, "name": "Acme"}
    assert calls == [f"trust {v.ORG} Acme", f"catch-up {v.ORG}"]
    calls.clear()
    plain = keywraps._catch_up(None, SimpleNamespace(org=v.ORG, trust=None), None)  # type: ignore[arg-type]
    assert plain == {"org_id": v.ORG, "offered": 1, "wrapped": 1}
    assert calls == [f"catch-up {v.ORG}"]
