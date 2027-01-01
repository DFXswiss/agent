"""Copied from tests/platform/hub/log/test_agents.py.

U-HUB-rights (ADR-082): agents as sub-principals of their users in the membership log, their rights through
`acting`, their removal with the user, their return, and their place among the credential readers."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any, cast

import pytest

from agent_runner.crypto import agent as agent_format
from agent_runner.crypto.encoding import parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log import catchup, platform, rotation, verify, wraps
from agent_runner.crypto.log.batch import check_batch
from agent_runner.crypto.log.state import ORG, WG, OrgState
from agent_runner.crypto.log.vectors import (
    AGENTS_COUNT,
    ALICE_CERT_SEQ,
    DAVE_CERT_SEQ,
    EDGE_COUNT,
    W0,
    W1,
    W2,
    LogBuilder,
    access_builder,
    agent_member,
    agents_builder,
    alongside_builder,
    edge_builder,
    identity,
    make_wrap,
    other_org_builder,
    pid,
    pub,
    sig_pk,
    ts,
)
from agent_runner.crypto.log.vectors import ORG as ORG_ID

ALICE = sig_pk("alice")


def _verify(entries: list[dict[str, object]], plat: platform.PlatformState | None = None) -> verify.VerifiedLog:
    return verify.verify_log(entries, ALICE, platform=plat)


def _prefix(count: int) -> LogBuilder:
    return LogBuilder(entries=agents_builder().entries[:count])


def test_an_agent_has_exactly_the_rights_of_its_user() -> None:
    log = _verify(agents_builder().entries)
    alice, bob, bot, bot2, bot5 = (pid(x) for x in ("alice", "bob", "bot", "bot2", "bot5"))
    created = log.state_at(1)
    assert created.access == {(alice, W1): "write"}  # the agent created W1 for its user
    assert created.acting(bot) == alice
    assert created.acting(alice) == alice
    assert created.acting(pid("nobody")) == pid("nobody")
    assert created.is_admin(bot)
    assert created.admins() == [alice]
    assert created.explicit_access(bot, W1) == "write"
    assert created.can_write_wg(bot, W1)
    assert created.readers(WG, W1) == sorted([alice, bot])
    granted = log.state_at(7)
    assert granted.can_write_wg(bot2, W1)
    assert not granted.is_admin(bot2)
    assert not granted.inherited(bot2, W1)
    assert not granted.assigned(bot2, W1)
    assert granted.device_wgs(bot2) == []
    final = log.state
    assert final.agents_of(alice) == [final.principals[bot]]
    assert final.agents_of(pid("carol")) == []
    assert final.member(bot2) is None
    assert final.readable_scopes(bot5) == final.readable_scopes(bob) == sorted([(ORG, ORG_ID), (WG, W0)])


def test_the_agent_of_an_admin_reads_by_inheritance() -> None:
    log = edge_builder()
    log.agent_add("carol", "bot3", "carol", 1)
    state = _verify(log.entries).state
    bot3 = pid("bot3")
    assert state.explicit_access(bot3, W1) is None
    assert state.wg_access(bot3, W1) == "read"
    assert state.inherited(bot3, W1)
    assert bot3 in state.readers(WG, W1)
    assert state.admins() == sorted([pid("alice"), pid("carol")])


def test_an_agent_admits_with_the_anchor_of_its_user(plat_state: platform.PlatformState) -> None:
    log = LogBuilder()
    log.genesis(agent="bot")
    log.admit("bot", "dave", DAVE_CERT_SEQ, ALICE_CERT_SEQ)
    dave = _verify(log.entries, plat_state).state.principals[pid("dave")]
    assert (dave.active, dave.consented) == (True, False)
    prefix = verify.verify_log(log.entries[:1], ALICE, platform=plat_state)
    wraps_for_dave = [make_wrap("bot", "org", ORG_ID, 1, "dave"), make_wrap("bot", "wg", W0, 1, "dave")]
    result = check_batch(prefix, log.entries[1:], wraps_for_dave, wrapped_by=pid("bot"), platform=plat_state)
    assert result.log.state.member(pid("dave")) is not None
    other = LogBuilder()
    other.genesis(agent="bot")
    other.admit("bot", "dave", DAVE_CERT_SEQ, DAVE_CERT_SEQ)  # the anchor of another user
    with pytest.raises(CryptoError, match="log_admit"):
        _verify(other.entries, plat_state)


@pytest.mark.parametrize("by", ["bob", "bot5"])
def test_an_agent_removed_with_its_user_comes_back_by_agent_add(by: str) -> None:
    log = _prefix(16)
    log.accept("bob", code_label="bob-again")
    log.agent_add(by, "bot5", "bob", 2)
    state = _verify(log.entries).state
    assert state.agents_of(pid("bob")) == [state.principals[pid("bot5")]]
    assert state.principals[pid("bot5")].joined_seq == 17


def test_an_agent_is_removed_with_its_user_and_not_revoked() -> None:
    state = _verify(agents_builder().entries[:15]).state
    bot5 = state.principals[pid("bot5")]
    assert (bot5.removed_seq, bot5.removed_with_user) == (14, True)
    assert wraps.revoked_agents([state]) == {pid("bot2"), pid("bot3")}
    assert state.agents_of(pid("bob")) == []


def test_who_may_remove_an_agent_or_its_user() -> None:
    for by, subject, pending in (
        ("carol", "bot4", False),  # the user removes its agent
        ("bot4", "bot4", True),  # the agent leaves
        ("bot4", "carol", True),  # the user leaves through its agent
        ("bot", "carol", False),  # the agent of an admin removes a member
        ("alice", "bot4", False),  # an admin removes the agent of a member
    ):
        log = _prefix(17)
        log.add("remove", by, subject=pid(subject))
        before, after = _verify(log.entries[:17]).state, _verify(log.entries).state
        assert after.member(pid("bot4")) is None
        assert bool(after.pending - before.pending) is pending, (by, subject)
    refused = _prefix(17)
    refused.add("remove", "bot5", subject=pid("bot4"))
    with pytest.raises(CryptoError, match="log_rights"):
        _verify(refused.entries)


def test_an_admin_demoting_itself_through_its_agent_owes_nothing_in_the_batch() -> None:
    log = edge_builder()
    log.agent_add("carol", "bot3", "carol", 1)
    count = len(log.entries)
    log.add("role", "bot3", subject=pid("carol"), role="member")
    before = _verify(log.entries[:count])
    body = log.entries[count]["body"]
    assert isinstance(body, dict)
    assert rotation.self_owed(before.state, body)
    result = check_batch(before, log.entries[count:], [], wrapped_by=pid("bot3"))
    assert result.required == frozenset()
    assert result.log.state.pending == {(WG, W1), (WG, W2)}
    assert count == EDGE_COUNT + 1


def test_credential_readers_over_several_logs() -> None:
    first = _verify(agents_builder().entries).state
    second = _verify(other_org_builder().entries).state
    assert wraps.cred_readers([first, second], pid("bob")) == {pid("bob"), pid("bot5")}
    assert wraps.cred_readers([second], pid("bob")) == {pid("bob")}
    assert wraps.cred_readers([first, second], pid("alice")) == {pid("alice"), pid("bot6")}
    assert wraps.revoked_agents([second]) == frozenset()
    assert wraps.revoked_agents([]) == frozenset()


def test_genesis_and_accept_record_the_agent_that_signed_them() -> None:
    state = _verify(agents_builder().entries[:6]).state
    assert state.principals[pid("alice")].join_agent == pid("bot")
    assert state.principals[pid("bob")].join_agent == pid("bot2")
    assert state.principals[pid("carol")].join_agent is None
    assert set(agent_member("bot2", "bob", 1)) == {"id", "pub", "gen", "cert"}


def test_only_the_users_explicit_confirmation_anchors_a_membership_an_agent_joined() -> None:
    """ADR-082 section 9.1 as amended: an org that a since revoked agent joined for alice consents again only after
    alice (or her current agent acting for her) confirmed it with `trust`; an `agent_add` - the successor adding
    itself or the re-pair batch - never confirms, and a removal of the old agent by its owner blocks nothing."""
    alice, device = pid("alice"), pid("device")
    other = _verify(other_org_builder().entries).state
    plain = _verify(agents_builder().entries).state
    assert plain.principals[alice].anchors == ()
    confirmed = {}
    for adder in ("bot6", "alice"):  # the successor adds itself, or the re-pair batch adds it
        log = agents_builder()
        log.agent_add(adder, "bot6", "alice", 2)  # 20
        state = _verify(log.entries).state
        assert state.principals[alice].anchors == ()
        assert device not in wraps.cred_readers([state, other], alice)
        assert wraps.unconfirmed([state, other], alice) == [ORG_ID]
        log.add("trust", adder, subject=alice)  # 21, the person confirmed the org by name
        trusted = _verify(log.entries)
        assert trusted.state.principals[alice].anchors == (pid(adder),)
        assert wraps.cred_readers([trusted.state, other], alice) == {alice, pid("bot6"), device}
        assert wraps.unconfirmed([trusted.state, other], alice) == []
        projected = next(
            m
            for m in cast(list[dict[str, object]], trusted.state.projection()["members"])
            if m["principal_id"] == alice
        )
        assert projected["anchors"] == [pid(adder)]
        confirmed[adder] = trusted.state
    # an anchor of an agent that is superseded in turn confirms nothing any more; the user's own confirmation stays
    third = other_org_builder()
    third.agent_add("alice", "bot7", "alice", 3)
    superseding = _verify(third.entries).state
    assert device not in wraps.cred_readers([confirmed["bot6"], superseding], alice)
    assert device in wraps.cred_readers([confirmed["alice"], superseding], alice)
    # the clean-up removed `bot` by its owner: the explicit confirmation still makes the org consent again
    cleaned = agents_builder()
    cleaned.add("remove", "alice", subject=pid("bot"))  # 20
    cleaned.agent_add("alice", "bot6", "alice", 2)  # 21
    assert device not in wraps.cred_readers([_verify(cleaned.entries).state, other], alice)
    cleaned.add("trust", "alice", subject=alice)  # 22
    assert device in wraps.cred_readers([_verify(cleaned.entries).state, other], alice)
    # alice's own confirmation stays: `bot`, superseded elsewhere but still active here, cannot withdraw it with a
    # `trust` of its own (the entry is valid and changes nothing)
    kept = agents_builder()
    kept.add("trust", "alice", subject=alice)  # 20
    kept.add("trust", "bot", subject=alice)  # 21
    kept_log = _verify(kept.entries)
    assert kept_log.state.principals[alice].anchors == (alice,)
    assert kept_log.states[-1].principals == kept_log.states[-2].principals
    assert device in wraps.cred_readers([kept_log.state, other], alice)
    # nobody else confirms for alice: another member, an admin for another user, an agent of another user
    for by, subject in (("bob", "alice"), ("alice", "bob"), ("bot5", "alice"), ("alice", "device")):
        foreign = agents_builder()
        foreign.add("trust", by, subject=pid(subject))
        with pytest.raises(CryptoError) as refused:
            _verify(foreign.entries)
        assert refused.value.code == "log_rights", (by, subject)
    # a membership joined by the user's own key or an agent that is not revoked needs no confirmation
    assert wraps.unconfirmed([plain], alice) == []
    assert wraps.unconfirmed([plain, other], pid("bob")) == []


def test_with_several_agents_a_late_trust_of_a_superseded_agent_withdraws_nothing() -> None:
    """ADR-082 section 9.1 as amended with ADR-432: after `bot8` (added next to `bot`) confirmed alice's membership,
    a `trust` of `bot` - superseded in the other org but still active here - adds a revoked signer and withdraws
    nothing: each signer counts on its own, and the same signer again changes nothing."""
    alice, device = pid("alice"), pid("device")
    other = _verify(other_org_builder().entries).state
    late = agents_builder()
    late.agent_add("alice", "bot8", "alice", 4, alongside=True)  # 20, next to `bot`
    late.add("trust", "bot8", subject=alice)  # 21
    late.add("trust", "bot", subject=alice)  # 22, by `bot`, superseded in the other org but still active here
    late_log = _verify(late.entries)
    assert late_log.state.principals[alice].anchors == (pid("bot8"), pid("bot"))
    assert device in wraps.cred_readers([late_log.state, other], alice)
    assert wraps.unconfirmed([late_log.state, other], alice) == []
    late.add("trust", "bot8", subject=alice)  # 23, the same signer again: nothing changes
    again = _verify(late.entries)
    assert again.states[-1].principals == again.states[-2].principals


def test_with_several_agents_any_confirming_agent_that_is_not_revoked_anchors_the_membership() -> None:
    """ADR-082 section 9.1 as amended with ADR-432: the org `bot` joined for alice (`bot` superseded since) consents
    again while any agent of alice that confirmed it with `trust` is not revoked; an agent that did not confirm, even
    an active one, anchors nothing, and the org waits again once every confirming agent is revoked."""
    alice, device = pid("alice"), pid("device")
    other = _verify(other_org_builder().entries).state  # bot6 (generation 2) supersedes bot
    log = agents_builder()
    log.agent_add("alice", "bot8", "alice", 4, alongside=True)  # 20
    log.agent_add("bot9", "bot9", "alice", 5, alongside=True)  # 21 (adds itself above every agent of alice)
    waiting = _verify(log.entries).state
    # two active agents that are not revoked, but none confirmed the org: no consent
    assert wraps.cred_readers([waiting, other], alice) == {alice, pid("bot8"), pid("bot9"), pid("bot6")}
    assert wraps.unconfirmed([waiting, other], alice) == [ORG_ID]
    log.add("trust", "bot8", subject=alice)  # 22
    log.add("trust", "bot9", subject=alice)  # 23
    both = _verify(log.entries).state
    assert both.principals[alice].anchors == (pid("bot8"), pid("bot9"))
    assert device in wraps.cred_readers([both, other], alice)
    log.add("remove", "alice", subject=pid("bot9"))  # 24 (bot9 revoked in every log)
    one_left = _verify(log.entries).state
    assert wraps.revoked_agents([one_left, other]) >= {pid("bot"), pid("bot9")}
    assert wraps.cred_readers([one_left, other], alice) == {alice, pid("bot8"), pid("bot6"), device}
    assert wraps.unconfirmed([one_left, other], alice) == []
    # bot8 revoked in another log of alice: no confirming agent is left
    elsewhere = other_org_builder()
    elsewhere.agent_add("alice", "bot8", "alice", 4, alongside=True)  # 2
    elsewhere.add("remove", "alice", subject=pid("bot8"))  # 3
    gone = _verify(elsewhere.entries).state
    assert device not in wraps.cred_readers([one_left, gone], alice)
    assert wraps.unconfirmed([one_left, gone], alice) == [ORG_ID]
    # the person confirms the org herself: that stays whatever happens to her agents
    log.add("trust", "alice", subject=alice)  # 25
    own = _verify(log.entries).state
    assert own.principals[alice].anchors == (pid("bot8"), pid("bot9"), alice)
    assert device in wraps.cred_readers([own, gone], alice)
    assert wraps.unconfirmed([own, gone], alice) == []


def test_the_agents_log_is_appended_at_the_hub() -> None:
    entries = agents_builder().entries
    log = verify.append_entries(None, entries, founder=ALICE, now=parse_time(ts(60)))
    assert log.head.seq == AGENTS_COUNT - 1
    assert log.states == _verify(entries).states


def test_the_rotation_of_a_removed_or_replaced_agent_is_owed_by_its_user() -> None:
    log = _verify(agents_builder().entries)
    carol, bob = pid("carol"), pid("bob")
    assert log.state_at(10).agent_owed == {}
    assert log.state_at(11).agent_owed == {(ORG, ORG_ID): carol, (WG, W0): carol}  # carol removed bot3
    assert log.state_at(13).agent_owed == {(ORG, ORG_ID): bob, (WG, W0): bob, (WG, W1): bob}  # bot2 replaced
    assert log.state_at(17).agent_owed == log.state_at(16).agent_owed  # an agent that leaves owes nothing
    assert log.state.agent_owed == {(WG, W1): bob}  # alice's rotations cleared the others
    assert log.state.projection()["agent_owed"] == [{"scope": WG, "scope_id": W1, "user": bob}]
    assert "agent_owed" not in log.state_at(10).projection()


def test_agents_added_alongside_stay_next_to_each_other() -> None:
    """ADR-432: `bot`, `bot8` and `bot9` of alice are active at once; revoking `bot8` leaves the two others."""
    log = _verify(alongside_builder().entries)
    alice, bob = pid("alice"), pid("bob")
    both = log.state_at(4)
    assert [agent.id for agent in both.agents_of(alice)] == [pid("bot"), pid("bot8"), pid("bot9")]
    assert all(both.readable_scopes(agent.id) == both.readable_scopes(alice) for agent in both.agents_of(alice))
    assert both.agent_owed == {}
    assert wraps.revoked_agents([both]) == frozenset()
    assert wraps.cred_readers([both], alice) == {alice, pid("bot"), pid("bot8"), pid("bot9")}
    after = log.state_at(5)
    assert [agent.id for agent in after.agents_of(alice)] == [pid("bot"), pid("bot9")]
    assert after.principals[pid("bot8")].removed_by_owner
    assert after.agent_owed == {(ORG, ORG_ID): alice, (WG, W0): alice}
    final = log.state
    assert final.agent_owed == {(ORG, ORG_ID): bob, (WG, W0): bob}  # alice's were rotated; bot10 replaced bot2
    assert wraps.revoked_agents([final]) == {pid("bot8"), pid("bot2")}  # bot10 replaced bot2 in the old form
    assert wraps.cred_readers([final], alice) == {alice, pid("bot"), pid("bot9"), pid("bot11")}
    assert wraps.cred_readers([final], bob) == {bob, pid("bot10")}
    flags = {
        str(m["principal_id"]): m.get("alongside") for m in cast(list[dict[str, object]], final.projection()["members"])
    }
    assert (flags[pid("bot")], flags[pid("bot9")], flags[pid("bot10")]) == (None, True, None)


def test_the_current_certificate_is_valid_only_where_the_agent_is_added_alongside() -> None:
    """ADR-432: a `v: 2` certificate only in an entry with `alongside`; a `v: 1` certificate in both forms."""
    entries = alongside_builder().entries[:9]
    for alongside, version, valid in ((True, 2, True), (True, 1, True), (False, 1, True), (False, 2, False)):
        log = LogBuilder(ORG_ID, list(entries))
        log.agent_add("bob", "bot11", "bob", 4, alongside=alongside, cert={"version": version})
        if valid:
            assert _verify(log.entries).state.member(pid("bot11")) is not None
        else:
            with pytest.raises(CryptoError) as refused:
                _verify(log.entries)
            assert refused.value.code == "log_agent"


def test_an_agent_adds_itself_only_above_every_agent_of_its_user() -> None:
    """ADR-432: below a sibling (also one in this log that was removed) only the user adds the agent."""
    entries = alongside_builder().entries[:9]
    for by, gen, valid in (("bot11", 3, False), ("alice", 3, True), ("bot11", 5, True)):
        log = LogBuilder(ORG_ID, list(entries))
        log.agent_add(by, "bot11", "alice", gen, alongside=True)
        if valid:
            assert _verify(log.entries).state.member(pid("bot11")) is not None
        else:
            with pytest.raises(CryptoError) as refused:
                _verify(log.entries)
            assert refused.value.code == "log_agent"
    removed = LogBuilder(ORG_ID, list(alongside_builder().entries[:3]))
    removed.agent_add("alice", "bot9", "alice", 4, alongside=True)
    removed.add("remove", "alice", subject=pid("bot9"))
    removed.agent_add("bot11", "bot11", "alice", 3, alongside=True)
    with pytest.raises(CryptoError) as below_removed:
        _verify(removed.entries)
    assert below_removed.value.code == "log_agent"


def test_an_agent_added_alongside_supersedes_nobody_in_other_logs() -> None:
    first = _verify(alongside_builder().entries[:5]).state
    other = LogBuilder(pid("org/b"))
    other.genesis(default_wg=pid("wg/b"))
    other.agent_add("alice", "bot11", "alice", 5, alongside=True)
    second = _verify(other.entries).state
    assert wraps.revoked_agents([first, second]) == frozenset()
    readers = wraps.cred_readers([first, second], pid("alice"))
    assert readers == {pid("alice"), pid("bot"), pid("bot8"), pid("bot9"), pid("bot11")}
    replacing = LogBuilder(pid("org/b"))
    replacing.genesis(default_wg=pid("wg/b"))
    replacing.agent_add("alice", "bot11", "alice", 5)  # the form before ADR-432 supersedes every lower generation
    revoked = wraps.revoked_agents([first, _verify(replacing.entries).state])
    assert revoked == {pid("bot"), pid("bot8"), pid("bot9")}


def test_every_agent_of_a_user_gets_the_user_slots_and_is_removed_with_it() -> None:
    entries = alongside_builder().entries[:5]
    log = _verify(entries)
    slots = catchup.agent_slots(log, [wraps.WrapSlot("org", ORG_ID, 1, pid("alice"))])
    assert {slot.recipient for slot in slots} == {pid("bot"), pid("bot8"), pid("bot9")}
    removed = LogBuilder(ORG_ID, list(entries))
    removed.add("remove", "bob", subject=pid("bob"))
    state = _verify(removed.entries).state
    assert state.agents_of(pid("bob")) == []
    assert state.principals[pid("bot2")].removed_with_user
    assert [agent.id for agent in state.agents_of(pid("alice"))] == [pid("bot"), pid("bot8"), pid("bot9")]


def test_a_removal_records_whether_the_owner_revoked_the_agent() -> None:
    state = _verify(agents_builder().entries).state
    flags = {label: state.principals[pid(label)].removed_by_owner for label in ("bot", "bot2", "bot3", "bot4", "bot5")}
    assert flags == {"bot": False, "bot2": False, "bot3": True, "bot4": True, "bot5": False}
    log = _prefix(17)
    log.add("remove", "alice", subject=pid("bot4"))  # an admin: the agent only leaves this org
    removed = _verify(log.entries).state
    assert not removed.principals[pid("bot4")].removed_by_owner
    assert pid("bot4") not in wraps.revoked_agents([removed])


def test_a_full_agent_passes_by_the_log_alone_while_no_log_revokes_it() -> None:
    """ADR-4880: a verifier that reads the log itself takes the kind of access from it and asks for nothing else of the
    person; a revocation ends the agent as soon as a log shows it."""
    log, alice = _verify(access_builder().entries), pid("alice")

    def refusal(state: OrgState, name: str, others: tuple[OrgState, ...] = ()) -> str:
        with pytest.raises(CryptoError) as refused:
            wraps.require_full_agent(state, ORG_ID, alice, pid(name), others)
        return refused.value.code

    final, before = log.state, log.state_at(4)
    assert wraps.require_full_agent(final, ORG_ID, alice, pid("bot")).sig == pub("bot")["sig"]
    assert wraps.require_full_agent(before, ORG_ID, alice, pid("bot8")).id == pid("bot8")
    # no kind proven yet, the limits of a session, taken back to them, an agent of another person, an unknown one
    assert refusal(before, "bot") == "log_rights"
    for name in ("bot9", "bot8", "bot2", "bot11"):
        assert refusal(final, name) == "log_rights"
    # revoked: in this log or in another one of its user
    other = LogBuilder(pid("org/b"))
    other.genesis(default_wg=pid("wg/b"), agent="bot")
    other.add("remove", "alice", subject=pid("bot"))
    assert refusal(final, "bot", others=(_verify(other.entries).state,)) == "log_rights"
    removed = access_builder()
    removed.add("remove", "alice", subject=pid("bot"))
    assert refusal(_verify(removed.entries).state, "bot") == "log_rights"


def _elsewhere() -> OrgState:
    """Another organization of alice in which `bot` has full access as well."""
    other = LogBuilder(pid("org/b"))
    other.genesis(default_wg=pid("wg/b"), agent="bot")
    other.add("agent_access", "alice", subject=pid("bot"), access="full")
    return _verify(other.entries).state


def test_only_the_log_of_the_organization_a_verifier_decides_for_counts() -> None:
    """ADR-4880: the verifier names its one organization itself; the log of another one never stands in for it, also
    one in which the same agent of the same person has full access."""
    log, elsewhere, alice, bot = _verify(access_builder().entries), _elsewhere(), pid("alice"), pid("bot")
    state = log.state
    assert wraps.require_full_agent(elsewhere, pid("org/b"), alice, bot).id == bot
    for given, org in ((elsewhere, ORG_ID), (state, pid("org/b"))):
        with pytest.raises(CryptoError) as refused:
            wraps.require_full_agent(given, org, alice, bot)
        assert refused.value.code == "log_rights"
    # beside the log that counts, another one only ever takes the agent away: it proves no kind the first lacks
    assert wraps.require_full_agent(state, ORG_ID, alice, bot, (elsewhere,)).id == bot
    with pytest.raises(CryptoError) as refused:
        wraps.require_full_agent(log.state_at(4), ORG_ID, alice, bot, (elsewhere,))
    assert refused.value.code == "log_rights"


ACT_NOW = parse_time("2026-12-31T12:00:00.000Z")
ACT_NAME = "example/target:1"


def _signed(org: str = ORG_ID, signer: str = "bot", **changes: Any) -> wraps.SignedAct:
    """An act `bot` of alice signed for `org`, its end four minutes after `ACT_NOW`; `changes` replace fields of what
    is handed over after the signature was made."""
    act = wraps.SignedAct(
        act="example_act",
        name=ACT_NAME,
        content=b"\x01" * 32,
        person=pid("alice"),
        agent_id=pid("bot"),
        challenge=b"\x02" * 32,
        expires=str(changes.pop("expires", "2026-12-31T12:04:00.000Z")),
        signature="",
    )
    text = agent_format.act_text(
        act=act.act,
        agent_id=act.agent_id,
        challenge=act.challenge,
        content=act.content,
        expires=act.expires,
        person=act.person,
        target=agent_format.act_target(org, act.name),
    )
    return replace(act, signature=agent_format.sign_text(identity(signer).sig, text), **changes)


def _act_refusal(signed: wraps.SignedAct, state: OrgState | None = None, **given: object) -> str:
    used = wraps.UsedChallenges()
    facts: dict[str, object] = {"now": ACT_NOW, "first_use": used.first_use, **given}
    with pytest.raises(CryptoError) as refused:
        wraps.require_full_act(state or _verify(access_builder().entries).state, ORG_ID, signed, **cast(Any, facts))
    return refused.value.code


def test_a_verifier_takes_a_signed_act_of_its_organization_within_its_own_time_and_once() -> None:
    """ADR-4880: the organization, the time and the single use of a signed act are the verifier's own. The target the
    verifier builds names its organization, its clock and its maximum bound the signature whatever end the signer
    wrote, and it takes a challenge once."""
    state, used = _verify(access_builder().entries).state, wraps.UsedChallenges()
    signed = _signed()
    taken = wraps.require_full_act(state, ORG_ID, signed, now=ACT_NOW, first_use=used.first_use)
    assert taken.id == pid("bot")
    # once: the same statement again, also from a verifier that kept the challenge elsewhere
    with pytest.raises(CryptoError) as refused:
        wraps.require_full_act(state, ORG_ID, signed, now=ACT_NOW, first_use=used.first_use)
    assert refused.value.code == "signature_invalid"
    assert _act_refusal(signed, first_use=lambda _challenge, _end: False) == "signature_invalid"
    # the organization: signed for another one, and the log of that other one handed in
    assert _act_refusal(_signed(pid("org/b"))) == "signature_invalid"
    assert _act_refusal(_signed(pid("org/b")), _elsewhere()) == "log_rights"
    # the time: over, and an end the signer wrote further ahead than the verifier's maximum
    assert _act_refusal(signed, now=ACT_NOW + timedelta(minutes=4)) == "signature_invalid"
    assert _act_refusal(_signed(expires="2026-12-31T12:05:00.001Z")) == "signature_invalid"
    assert _act_refusal(_signed(expires="2027-12-31T12:00:00.000Z")) == "signature_invalid"
    assert _act_refusal(signed, window=timedelta(minutes=3)) == "signature_invalid"
    assert _act_refusal(signed, window=timedelta(minutes=6)) == "signature_invalid"
    assert _act_refusal(signed, window=timedelta(0)) == "signature_invalid"
    # exactly this act: another name, content or challenge, another signer, and an agent without full access
    assert _act_refusal(_signed(name="example/target:2")) == "signature_invalid"
    assert _act_refusal(_signed(content=b"\x03" * 32)) == "signature_invalid"
    assert _act_refusal(_signed(challenge=b"\x04" * 32)) == "signature_invalid"
    assert _act_refusal(_signed(signer="alice")) == "signature_invalid"
    assert _act_refusal(_signed(agent_id=pid("bot8"))) == "log_rights"
    assert _act_refusal(_signed(name="a b")) == "header_invalid"
    # a refused statement uses nothing up
    fresh = wraps.UsedChallenges()
    with pytest.raises(CryptoError):
        wraps.require_full_act(state, ORG_ID, _signed(name="example/target:2"), now=ACT_NOW, first_use=fresh.first_use)
    assert wraps.require_full_act(state, ORG_ID, signed, now=ACT_NOW, first_use=fresh.first_use).id == pid("bot")


def test_a_verifier_forgets_a_challenge_only_when_its_time_refuses_it() -> None:
    used, end = wraps.UsedChallenges(), ACT_NOW + timedelta(minutes=4)
    assert used.first_use(b"a" * 32, end)
    assert not used.first_use(b"a" * 32, end)
    assert used.first_use(b"b" * 32, end + wraps.ACT_WINDOW - timedelta(seconds=1))
    assert not used.first_use(b"a" * 32, end)
    assert used.first_use(b"c" * 32, end + wraps.ACT_WINDOW)  # `a` ended before any time that takes `c`
    assert used.first_use(b"a" * 32, end + wraps.ACT_WINDOW)
