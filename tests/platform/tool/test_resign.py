"""The re-signer's rule (ADR-082 section 9.14, `agent_platform.resign`) on logs built with the reference builders
(`agent_runner.crypto.log.vectors`) and verified by the copied verifier: which agents a replacement chain superseded,
where their history ends, and which records the re-signer opens. The flows around it run against the real hub
(`realhub/test_replaced_agent_realhub.py`)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform.errors import PlatformError
from agent_platform.pairing import guard_existing
from agent_platform.resign import REPAIR, SKEW, Resigner, left, named, replaced_agents
from agent_platform.state import PARALLEL_REASON, REVOKED_REASON, SELF_REVOKED_REASON, Home
from agent_runner.crypto.encoding import format_time, parse_time
from agent_runner.crypto.log import vectors as v
from agent_runner.crypto.log.verify import VerifiedLog, verify_log
from tests.platform.kind_cases import each_kind

ALICE = v.pid("alice")


def verified(log: v.LogBuilder) -> VerifiedLog:
    return verify_log(log.entries, v.sig_pk("alice"))


def chain() -> v.LogBuilder:
    """alice founds the org with her agent `bot` (generation 1); two pairings replace it: `bot2`, then `bot3`."""
    log = v.LogBuilder()
    log.genesis(agent="bot")  # seq 0
    log.agent_add("alice", "bot2", "alice", 2)  # seq 1: replaces bot
    log.agent_add("alice", "bot3", "alice", 3)  # seq 2: replaces bot2
    return log


def hub_rows(reasons: dict[str, str | None]) -> Any:
    """`GET /v1/me/agents` of a hub that lists these agents with these revocation reasons (None: active)."""

    def call(method: str, path: str) -> dict[str, Any]:
        assert (method, path) == ("GET", "/v1/me/agents")
        return {
            "agents": [
                {"agent_id": v.pid(label), "state": "active" if reason is None else "revoked", "revoked_reason": reason}
                for label, reason in reasons.items()
            ]
        }

    return call


REPLACED = {"bot": "replaced", "bot2": "replaced", "bot3": None}
VOUCHED = 1
"""The one epoch the user, the actor or an active agent wrapped to the actor in these tests (`vouched_epochs`)."""


def vouched(_logs: Sequence[VerifiedLog]) -> set[int]:
    return {VOUCHED}


def resigner(*logs: VerifiedLog, reasons: dict[str, str | None] = REPLACED) -> Resigner:
    account: Any = SimpleNamespace(
        user_id=ALICE, all_user_logs=lambda: list(logs), call=hub_rows(reasons), vouched_epochs=vouched
    )
    return Resigner(account)


def test_a_replacement_chain_that_ends_at_the_active_agent() -> None:
    found = replaced_agents([verified(chain())], ALICE)
    assert set(found) == {v.pid("bot"), v.pid("bot2")}
    assert found[v.pid("bot")].key == v.identity("bot").sig_public()
    # each agent's history ends at the signed time of the entry that replaced it
    assert found[v.pid("bot")].ended == parse_time(v.ts(1))
    assert found[v.pid("bot2")].ended == parse_time(v.ts(2))


def test_the_earliest_replacement_in_any_log_ends_the_history() -> None:
    other = v.LogBuilder(v.ORG_B)
    other.genesis(default_wg=v.WB)  # seq 0
    other.agent_add("alice", "bot", "alice", 1)  # seq 1
    other.agent_add("alice", "bot2", "alice", 2)  # seq 2: replaces bot later than in the first log (seq 1)
    assert replaced_agents([verify_log(other.entries, v.sig_pk("alice"))], ALICE)[v.pid("bot")].ended == parse_time(
        v.ts(2)
    )
    found = replaced_agents([verify_log(other.entries, v.sig_pk("alice")), verified(chain())], ALICE)
    assert found[v.pid("bot")].ended == parse_time(v.ts(1))


def test_a_removal_with_its_user_or_by_an_admin_does_not_end_the_history() -> None:
    """bob's agent leaves org C with bob (or an admin removes it there) before a new pairing replaces it in bob's own
    org D: it worked on in D until that replacement, so its history ends there, not at the removal."""
    bob = v.pid("bob")
    left = v.LogBuilder(v.ORG_C)
    left.genesis(default_wg=v.pid("wg/c"))  # seq 0
    left.invite_user("alice", "bob")  # seq 1
    left.accept("bob", agent=v.agent_member("bot2", "bob", 1))  # seq 2
    left.add("remove", "alice", subject=bob)  # seq 3: bob and bot2 with him leave org C
    by_admin = v.LogBuilder(v.ORG_C)
    by_admin.genesis(default_wg=v.pid("wg/c"))  # seq 0
    by_admin.invite_user("alice", "bob")  # seq 1
    by_admin.accept("bob", agent=v.agent_member("bot2", "bob", 1))  # seq 2
    by_admin.add("remove", "alice", subject=v.pid("bot2"))  # seq 3: the admin removes only the agent
    own = v.LogBuilder(v.ORG_D)
    own.genesis("bob", default_wg=v.pid("wg/d"), agent="bot2")  # seq 0
    for epoch in (2, 3, 4):  # seq 1-3
        own.add("rotate", "bob", scope="org", scope_id=v.ORG_D, epoch=epoch)
    own.agent_add("bob", "bot3", "bob", 2)  # seq 4: the new pairing replaces bot2
    for removed in (left, by_admin):
        logs = [verify_log(removed.entries, v.sig_pk("alice")), verify_log(own.entries, v.sig_pk("bob"))]
        assert replaced_agents(logs, bob)[v.pid("bot2")].ended == parse_time(v.ts(4))


def test_a_chain_that_ends_at_a_revoked_agent_counts_for_nothing() -> None:
    log = chain()
    log.add("remove", "alice", subject=v.pid("bot3"))  # alice disconnects the newest agent
    assert replaced_agents([verified(log)], ALICE) == {}


def test_a_chain_may_end_at_an_agent_whose_session_ended() -> None:
    """A session pairing (`pair --session`) replaces the laptop's agent, and the hub revokes the session's agent when
    its session ends (`session_ended`; the clean-up then removes it from the logs): no decision of the person about
    it, so the agents it replaced stay replaced and repairable - a "Disconnect" of the newest agent still ends them."""
    log = chain()
    log.add("remove", "alice", subject=v.pid("bot3"))  # the session's agent bot3 leaves the logs once its session ended
    asked: list[str] = []

    def ended() -> frozenset[str]:
        asked.append("ended")
        return frozenset({v.pid("bot3")})

    assert set(replaced_agents([verified(log)], ALICE, ended)) == {v.pid("bot"), v.pid("bot2")}
    assert asked  # asked because a chain ends at a revoked agent
    assert replaced_agents([verified(chain())], ALICE, lambda: pytest.fail("no chain ends at a revoked agent"))
    reasons: dict[str, str | None] = {"bot": "replaced", "bot2": "replaced", "bot3": "session_ended"}
    calls: list[str] = []
    answer = hub_rows(reasons)

    def counted(method: str, path: str) -> dict[str, Any]:
        calls.append(path)
        rows: dict[str, Any] = answer(method, path)
        return rows

    account: Any = SimpleNamespace(user_id=ALICE, all_user_logs=lambda: [verified(log)], call=counted)
    assert set(Resigner(account).replaced()) == {v.pid("bot"), v.pid("bot2")}
    assert calls == ["/v1/me/agents"]  # the hub is asked once
    assert resigner(verified(log), reasons={**reasons, "bot3": "revoked"}).replaced() == {}  # a "Disconnect"


def test_an_agent_removed_by_its_user_is_no_part_of_a_chain() -> None:
    log = v.LogBuilder()
    log.genesis(agent="bot")  # seq 0
    log.add("remove", "alice", subject=v.pid("bot"))  # seq 1: a revocation, not a replacement
    log.agent_add("alice", "bot2", "alice", 2)  # seq 2: a later pairing replaces nobody
    assert replaced_agents([verified(log)], ALICE) == {}
    # another user's agents never count
    assert replaced_agents([verified(chain())], v.pid("bob")) == {}


def test_a_revocation_before_the_replacement_wins_a_clean_up_after_it_does_not() -> None:
    """An agent its owner disconnected in one log but that a stale entry of another log still lists and a later pairing
    replaced there is a revoked agent; a clean-up removal after the replacement (the user's clients remove a revoked
    agent still active in a log, ADR-082 section 4) leaves it replaced."""
    revoked = v.LogBuilder()
    revoked.genesis(agent="bot")  # seq 0
    revoked.add("remove", "alice", subject=v.pid("bot"))  # seq 1: "Disconnect"
    stale = v.LogBuilder(v.ORG_B)
    stale.genesis(default_wg=v.WB)  # seq 0
    stale.agent_add("alice", "bot", "alice", 1)  # seq 1
    stale.agent_add("alice", "bot2", "alice", 2)  # seq 2: replaced there, later than the revocation
    logs = [verified(revoked), verify_log(stale.entries, v.sig_pk("alice"))]
    assert replaced_agents(logs, ALICE) == {}
    # the other order: replaced at seq 1 of the first log, removed by its owner later in a log that still listed it
    replaced = chain()
    cleanup = v.LogBuilder(v.ORG_B)
    cleanup.genesis(default_wg=v.WB)  # seq 0
    cleanup.agent_add("alice", "bot", "alice", 1)  # seq 1
    cleanup.add("remove", "alice", subject=v.pid("bot"))  # seq 2: the clean-up after the replacement
    found = replaced_agents([verified(replaced), verify_log(cleanup.entries, v.sig_pk("alice"))], ALICE)
    assert found[v.pid("bot")].ended == parse_time(v.ts(1))


def test_the_hint_names_the_repair_only_for_what_the_rule_re_signs() -> None:
    found = resigner(verified(chain()))
    record = {"header": {"author": v.pid("bot"), "ts": v.ts(0), "epoch": VOUCHED}}
    assert found.hint(record) == {"next": REPAIR}
    assert found.hint({"header": {"author": v.pid("bot"), "ts": v.ts(0), "epoch": VOUCHED + 1}}) == {}
    assert found.hint({"header": {"author": v.pid("bob"), "ts": v.ts(0), "epoch": VOUCHED}}) == {}
    assert found.hint({"header": "not a header"}) == {}
    assert found.hint(None) == {}


@each_kind()
def test_the_time_of_a_subscription_never_ends_its_repair(subscription_kind: str) -> None:
    """Review 1 of #4274: a subscription may carry the time of the version it replaced (`sublist.signed_at`), which a
    clock that ran ahead signed. Only its time is not compared: a record of another kind, another author, a revoked
    agent and an epoch nobody vouches for count for nothing, as before."""
    header = {"kind": subscription_kind, "author": v.pid("bot"), "ts": v.ts(7), "epoch": VOUCHED}
    log = verified(chain())
    found = resigner(log)
    assert found.hint({"header": header}) == {"next": REPAIR}
    others: list[dict[str, Any]] = [{"kind": "github"}, {"author": v.pid("bob")}, {"epoch": VOUCHED + 1}]
    for changed in others:
        assert found.hint({"header": {**header, **changed}}) == {}
    assert resigner(log, reasons={**REPLACED, "bot": "revoked"}).hint({"header": header}) == {}


def test_only_a_record_that_does_not_open_or_is_gone_is_left() -> None:
    assert left(PlatformError("not_found"))
    assert left(PlatformError("hub_refused", reason="author_not_writer"))
    assert not left(PlatformError("hub_refused", hub_error="forbidden"))  # the hub refused: the step runs again
    assert not left(PlatformError("hub_unreachable"))
    # of what is left only a record the rule covers misses its re-seal
    assert named(PlatformError("hub_refused", reason="record_unreadable"))
    assert not named(PlatformError("hub_refused", reason="author_not_writer"))
    assert not named(PlatformError("not_found"))


def test_the_resigner_opens_only_what_a_replaced_agent_signed_within_its_history() -> None:
    logs: list[int] = []
    log = verified(chain())

    def user_logs() -> list[VerifiedLog]:
        logs.append(1)
        return [log]

    judged: list[list[VerifiedLog]] = []

    def vouched_epochs(over: Sequence[VerifiedLog]) -> set[int]:
        judged.append(list(over))
        return {VOUCHED}

    account: Any = SimpleNamespace(
        user_id=ALICE, all_user_logs=user_logs, call=hub_rows(REPLACED), vouched_epochs=vouched_epochs
    )
    found = Resigner(account)
    key = v.identity("bot").sig_public()
    assert found.key(v.pid("bot"), v.ts(0), VOUCHED) == key
    assert found.key(v.pid("bot"), v.ts(1), VOUCHED) == key  # up to the replacement itself
    # the two signers' clocks may differ by `SKEW`: a record signed within it still belongs to the history
    assert found.key(v.pid("bot"), format_time(parse_time(v.ts(1)) + SKEW), VOUCHED) == key
    assert found.key(v.pid("bot"), v.ts(7), VOUCHED) is None  # signed after it was replaced
    assert found.key(v.pid("bot"), "yesterday", VOUCHED) is None
    assert found.key(v.pid("bot"), None, VOUCHED) is None
    assert found.key(v.pid("bot3"), v.ts(0), VOUCHED) is None  # the active agent: the reader's rule covers it
    assert found.key(v.pid("bob"), v.ts(0), VOUCHED) is None
    assert found.key(None, v.ts(0), VOUCHED) is None
    # only under an epoch the user, the actor or an active agent wrapped to the actor (ADR-082 section 9.15)
    assert found.key(v.pid("bot"), v.ts(0), VOUCHED + 1) is None
    assert found.key(v.pid("bot"), v.ts(0), None) is None
    assert found.key(v.pid("bot"), v.ts(0), True) is None  # `True == 1`, but no epoch
    assert found.key(v.pid("bot"), v.ts(0), str(VOUCHED)) is None
    assert logs == [1]  # the logs are read once
    assert judged == [[log]]  # the vouched epochs are judged once, over the same logs
    assert resigner().key(v.pid("bot"), v.ts(0), VOUCHED) is None  # no verified log: nobody


def test_the_hub_must_name_the_agent_revoked_for_being_replaced() -> None:
    """A "Disconnect" revokes at the hub first and in the logs afterwards: while the clean-up has not landed, a later
    pairing makes the disconnected agent look replaced in the logs - the hub's reason keeps it revoked."""
    log = verified(chain())
    found = resigner(log, reasons={"bot": "revoked", "bot2": "replaced", "bot3": None})
    assert set(found.replaced()) == {v.pid("bot2")}
    others: list[dict[str, str | None]] = [{"bot": None}, {}]
    for reasons in others:
        assert v.pid("bot") not in resigner(log, reasons=reasons).replaced(), reasons
    # an orchestrator agent whose session ended (no decision of the person) that a later pairing replaced in the logs:
    # the records it wrote are repaired like those of a replaced agent
    ended = resigner(log, reasons={"bot": "session_ended", "bot2": "replaced", "bot3": None})
    assert set(ended.replaced()) == {v.pid("bot"), v.pid("bot2")}

    def refused(method: str, path: str) -> dict[str, Any]:
        raise PlatformError("hub_unreachable")

    for call in (refused, lambda method, path: {"agents": "x"}):
        account: Any = SimpleNamespace(user_id=ALICE, all_user_logs=lambda: [log], call=call)
        assert Resigner(account).replaced() == {}  # no answer: nobody

    def never(method: str, path: str) -> dict[str, Any]:
        raise AssertionError("the hub is asked only when the logs name a replaced agent")

    account = SimpleNamespace(user_id=ALICE, all_user_logs=lambda: [], call=never)
    assert Resigner(account).replaced() == {}


def test_a_state_is_replaced_only_with_a_reason_and_journaled_before_its_keys_go(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`Home.replace_state` (ADR-082 section 9.14): right before a new state is stored, the replacement is journaled -
    with the reason, or, for a pairing without one that finds a pairing completed here meanwhile (the person confirmed
    it, the hub replaced the stored agent already), with `PARALLEL_REASON` - and only then do the old keys go."""
    home = Home(tmp_path / "state", "security", False)
    home.replace_state("a1", None)  # nothing paired: nothing to do, no line
    assert not home.replacements_file.exists()
    home.ensure_dir()
    home.state_file.write_text("{damaged")
    home.replace_state("a1", "over a damaged state")
    home.save({"agent_id": "a1", "key_store": "file"})
    home.replace_state("a2", None)  # one completed meanwhile: stored, never silently
    home.save({"agent_id": "a2", "key_store": "file"})
    order: list[str] = []
    real_note, real_delete = home.note_replacement, home.delete

    def note(*args: Any) -> None:
        order.append("journal")
        real_note(*args)

    def delete(*args: Any) -> None:
        order.append("delete")
        real_delete(*args)

    monkeypatch.setattr(home, "note_replacement", note)
    monkeypatch.setattr(home, "delete", delete)
    home.replace_state("a3", "on purpose")
    assert order == ["journal", "delete"]
    assert not home.state_file.exists()
    lines = [json.loads(line) for line in home.replacements_file.read_text().splitlines()]
    assert [(line["replaced"], line["agent_id"], line["reason"]) for line in lines] == [
        (None, "a1", "over a damaged state"),
        ("a1", "a2", PARALLEL_REASON),
        ("a2", "a3", "on purpose"),
    ]


def test_a_revoked_state_is_journaled_and_only_the_pairing_that_stores_its_state_names_itself(tmp_path: Path) -> None:
    """`Home.revoked_state` (ADR-082 section 9.14): the hub revokes the stored agent once the person confirms a new
    pairing - and on a Disconnect - and a command may meet `key_revoked` before a pairing stores its state. Every
    deletion of a revoked state is journaled before it goes, without a new agent: a pending pairing may never be
    confirmed. The pairing that then stores its state with a reason names itself and that reason, once - and only for
    the agent stored here when it started."""
    home = Home(tmp_path / "state", "security", False)
    home.save({"agent_id": "a1", "key_store": "file"})
    assert home.stored_agent() == "a1"
    home.save_pending({"pairing_id": "a2", "kind": "pair", "reason": "new key", "replacing": "a1"})
    home.revoked_state({"agent_id": "a1", "key_store": "file"})
    assert (home.stored_agent(), home.state_file.exists()) == (None, False)
    home.replace_state("a2", "new key", "a1")  # `pair --wait` stores it: it names itself and its reason
    home.replace_state("a2", "new key", "a1")  # once
    home.save({"agent_id": "a2", "key_store": "file"})
    home.save_pending({"pairing_id": "a3", "kind": "pair", "reason": "new laptop", "replacing": "a2"})
    home.revoked_state({"agent_id": "a2", "key_store": "file"})  # a Disconnect: a3, never confirmed, is named nowhere
    home.replace_state("a4", None, "a2")  # nothing paired and no reason: nothing to journal
    home.replace_state("a4", "new setup")  # started after a2 went (`--replace` on a computer not paired): nothing
    home.replace_state("a4", "new setup", "a9")  # started while another agent was stored: nothing
    home.replace_state("a4", "again", "a2")  # a loopback pairing started while a2 was stored journals its reason
    home.save({"agent_id": "a4", "key_store": "file"})
    home.revoked_state({"agent_id": "a4", "key_store": "file"})
    lines = [json.loads(line) for line in home.replacements_file.read_text().splitlines()]
    assert [(line["replaced"], line["agent_id"], line["reason"]) for line in lines] == [
        ("a1", None, REVOKED_REASON),
        ("a1", "a2", "new key"),
        ("a2", None, REVOKED_REASON),
        ("a2", "a4", "again"),
        ("a4", None, REVOKED_REASON),
    ]
    home.state_file.write_text("{damaged")
    assert home.stored_agent() is None


def test_a_revoked_state_is_deleted_and_journaled_once_and_never_a_later_one(tmp_path: Path) -> None:
    """`Home.revoked_state` acts only while the revoked state is the one stored here: the further `key_revoked` answers
    of the same command journal nothing more, and one that arrives after another pairing stored its state neither
    deletes that state nor journals it."""
    home = Home(tmp_path / "state", "security", False)
    home.save({"agent_id": "a1", "key_store": "file"})
    for _ in range(3):  # cleanup, selfadd, the rotation and the command itself all meet `key_revoked`
        home.revoked_state({"agent_id": "a1", "key_store": "file"})
    home.save({"agent_id": "a2", "key_store": "file"})
    home.revoked_state({"agent_id": "a1", "key_store": "file"})  # an older process that still holds a1
    assert home.stored_agent() == "a2"
    lines = [json.loads(line) for line in home.replacements_file.read_text().splitlines()]
    assert [(line["replaced"], line["agent_id"], line["reason"]) for line in lines] == [("a1", None, REVOKED_REASON)]


def test_an_unsound_journal_stops_a_pairing_before_the_hub(tmp_path: Path) -> None:
    """`Home.check_journal` and `pairing.guard_existing`: an unsound `replacements.jsonl` is `state_damaged` before
    anything reaches the hub, so no pairing goes through without the line it owes."""
    home = Home(tmp_path / "state", "security", False)
    home.check_journal()  # no journal: nothing to check
    assert guard_existing(home, False, None) is None
    home.note_replacement({"agent_id": "a1"}, "a2", "first")
    home.check_journal()
    home.replacements_file.chmod(0o644)
    with pytest.raises(PlatformError) as checked:
        home.check_journal()
    with pytest.raises(PlatformError) as guarded:
        guard_existing(home, True, "new key")
    assert (checked.value.code, guarded.value.code) == ("state_damaged", "state_damaged")


def test_the_journal_is_checked_like_every_file_of_the_state_directory(tmp_path: Path) -> None:
    """`replacements.jsonl` (11-agent-access.md section 8.1): another mode or a symlink is `state_damaged`, for the
    reads and before a line is appended; a symlink is never followed."""
    home = Home(tmp_path / "state", "security", False)
    home.replace_state("a2", "first", "a1")  # no directory yet: nothing to read, nothing to journal
    assert not home.replacements_file.exists()
    home.note_replacement({"agent_id": "a1"}, "a2", "first")

    def read() -> None:  # a pairing that finds nothing paired reads the newest line
        home.replace_state("a3", "second", "a2")

    home.replacements_file.chmod(0o644)
    for call in (read, lambda: home.note_replacement({"agent_id": "a2"}, "a3", "second")):
        with pytest.raises(PlatformError) as caught:
            call()
        assert caught.value.code == "state_damaged"
    home.replacements_file.unlink()
    target = tmp_path / "elsewhere"
    target.write_text("")
    home.replacements_file.symlink_to(target)
    for call in (read, lambda: home.note_replacement({"agent_id": "a2"}, "a3", "second")):
        with pytest.raises(PlatformError) as caught:
            call()
        assert caught.value.code == "state_damaged"
    assert target.read_text() == ""


@pytest.mark.parametrize(
    "journal",
    [
        None,  # a first pairing on this computer, also of a session (`pair --session`)
        "",
        "{damaged\n",
        '["a list"]\n',
        '{"replaced": "a1", "agent_id": "a2", "reason": "new key"}\n',  # its successor is journaled already
        '{"replaced": null, "agent_id": null, "reason": "revoked"}\n',  # a revoked damaged state names nobody
    ],
)
def test_a_pairing_without_a_revoked_state_before_it_journals_nothing(tmp_path: Path, journal: str | None) -> None:
    """`Home.replace_state` with a reason but nothing paired (ADR-082 section 9.14) journals only after a line of
    `revoked_state` that names no new agent: never a replacement that did not happen."""
    home = Home(tmp_path / "state", "security", False)
    if journal is not None:
        home.ensure_dir()
        home.replacements_file.write_text(journal)
        home.replacements_file.chmod(0o600)
    home.replace_state("s1", "a reason", "a1")
    after = home.replacements_file.read_text() if home.replacements_file.exists() else None
    assert after == journal


def test_a_pairing_in_a_state_directory_without_a_journal_journals_nothing(tmp_path: Path) -> None:
    """The state directory exists but holds neither a state nor `replacements.jsonl` (a state removed by hand): a
    pairing with a reason that finds nothing paired journals nothing."""
    home = Home(tmp_path / "state", "security", False)
    home.ensure_dir()
    home.replace_state("s1", "a reason", "a1")
    assert not home.replacements_file.exists()


def test_an_agent_that_revoked_itself_is_journaled_and_the_pairing_names_its_reason(tmp_path: Path) -> None:
    """`agents revoke` of the stored agent deletes its state through `Home.revoked_state` with `SELF_REVOKED_REASON`:
    a pairing started with `--replace --reason` while it was stored still journals itself and its reason."""
    home = Home(tmp_path / "state", "security", False)
    home.save({"agent_id": "a1", "key_store": "file"})
    home.revoked_state({"agent_id": "a1", "key_store": "file"}, SELF_REVOKED_REASON)
    assert not home.state_file.exists()
    home.replace_state("a2", "new key", "a1")
    lines = [json.loads(line) for line in home.replacements_file.read_text().splitlines()]
    assert [(line["replaced"], line["agent_id"], line["reason"]) for line in lines] == [
        ("a1", None, SELF_REVOKED_REASON),
        ("a1", "a2", "new key"),
    ]


def test_a_log_held_back_leaves_nobody_replaced() -> None:
    """A log the hub refuses could hold the revocation of the agent (ADR-082 section 9.14): no verdict then."""
    account: Any = SimpleNamespace(user_id=ALICE, all_user_logs=lambda: None, call=hub_rows(REPLACED))
    assert Resigner(account).replaced() == {}


def test_every_chain_of_successors_must_end_active_whatever_the_order_of_the_logs() -> None:
    """bot is replaced by bot2 in one org and by bot3 in another; bot2 was disconnected since. One chain ends at a
    revoked agent, so bot is not replaced - in either order of the logs."""
    first = v.LogBuilder()
    first.genesis(agent="bot")  # seq 0
    first.agent_add("alice", "bot2", "alice", 2)  # seq 1: replaces bot here
    first.add("remove", "alice", subject=v.pid("bot2"))  # seq 2: bot2 disconnected
    second = v.LogBuilder(v.ORG_B)
    second.genesis(default_wg=v.WB)  # seq 0
    second.agent_add("alice", "bot", "alice", 1)  # seq 1
    second.agent_add("alice", "bot3", "alice", 3)  # seq 2: replaces bot here
    logs = [verified(first), verify_log(second.entries, v.sig_pk("alice"))]
    assert v.pid("bot") not in replaced_agents(logs, ALICE)
    assert v.pid("bot") not in replaced_agents(list(reversed(logs)), ALICE)
    # both chains end at the active bot3 once bot2's removal is gone: replaced, in either order
    first = v.LogBuilder()
    first.genesis(agent="bot")
    first.agent_add("alice", "bot2", "alice", 2)
    first.agent_add("alice", "bot3", "alice", 3)
    logs = [verified(first), verify_log(second.entries, v.sig_pk("alice"))]
    assert v.pid("bot") in replaced_agents(logs, ALICE)
    assert v.pid("bot") in replaced_agents(list(reversed(logs)), ALICE)
