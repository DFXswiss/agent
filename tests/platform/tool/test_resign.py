"""The re-signer's rule (ADR-082 section 9.14, `agent_platform.resign`) on logs built with the reference builders
(`agent_runner.crypto.log.vectors`) and verified by the copied verifier: which agents a replacement chain superseded,
where their history ends, and which records the re-signer opens. The flows around it run against the real hub
(`realhub/test_replaced_agent_realhub.py`)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from agent_platform.resign import Resigner, replaced_agents
from agent_runner.crypto.encoding import parse_time
from agent_runner.crypto.log import vectors as v
from agent_runner.crypto.log.verify import VerifiedLog, verify_log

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


def resigner(*logs: VerifiedLog) -> Resigner:
    account: Any = SimpleNamespace(user_id=ALICE, user_logs=lambda: list(logs))
    return Resigner(account)


def test_a_replacement_chain_that_ends_at_the_active_agent() -> None:
    found = replaced_agents([verified(chain())], ALICE)
    assert set(found) == {v.pid("bot"), v.pid("bot2")}
    assert found[v.pid("bot")].key == v.identity("bot").sig_public()
    # each agent's history ends at the signed time of the entry that replaced it
    assert found[v.pid("bot")].ended == parse_time(v.ts(1))
    assert found[v.pid("bot2")].ended == parse_time(v.ts(2))


def test_the_earliest_removal_in_any_log_ends_the_history() -> None:
    other = v.LogBuilder(v.ORG_B)
    other.genesis(default_wg=v.WB)  # seq 0
    other.agent_add("alice", "bot", "alice", 1)  # seq 1
    other.agent_add("alice", "bot2", "alice", 2)  # seq 2: replaces bot later than in the first log (seq 1)
    assert replaced_agents([verify_log(other.entries, v.sig_pk("alice"))], ALICE)[v.pid("bot")].ended == parse_time(
        v.ts(2)
    )
    found = replaced_agents([verify_log(other.entries, v.sig_pk("alice")), verified(chain())], ALICE)
    assert found[v.pid("bot")].ended == parse_time(v.ts(1))


def test_a_chain_that_ends_at_a_revoked_agent_counts_for_nothing() -> None:
    log = chain()
    log.add("remove", "alice", subject=v.pid("bot3"))  # alice disconnects the newest agent
    assert replaced_agents([verified(log)], ALICE) == {}


def test_an_agent_removed_by_its_user_is_no_part_of_a_chain() -> None:
    log = v.LogBuilder()
    log.genesis(agent="bot")  # seq 0
    log.add("remove", "alice", subject=v.pid("bot"))  # seq 1: a revocation, not a replacement
    log.agent_add("alice", "bot2", "alice", 2)  # seq 2: a later pairing replaces nobody
    assert replaced_agents([verified(log)], ALICE) == {}
    # another user's agents never count
    assert replaced_agents([verified(chain())], v.pid("bob")) == {}


def test_the_resigner_opens_only_what_a_replaced_agent_signed_within_its_history() -> None:
    logs: list[int] = []
    log = verified(chain())

    def user_logs() -> list[VerifiedLog]:
        logs.append(1)
        return [log]

    account: Any = SimpleNamespace(user_id=ALICE, user_logs=user_logs)
    found = Resigner(account)
    key = v.identity("bot").sig_public()
    assert found.key(v.pid("bot"), v.ts(0)) == key
    assert found.key(v.pid("bot"), v.ts(1)) == key  # up to the replacement itself
    assert found.key(v.pid("bot"), v.ts(2)) is None  # signed after it was replaced
    assert found.key(v.pid("bot"), "yesterday") is None
    assert found.key(v.pid("bot"), None) is None
    assert found.key(v.pid("bot3"), v.ts(0)) is None  # the active agent: the reader's rule covers it
    assert found.key(v.pid("bob"), v.ts(0)) is None
    assert found.key(None, v.ts(0)) is None
    assert logs == [1]  # the logs are read once
    assert resigner().key(v.pid("bot"), v.ts(0)) is None  # no verified log: nobody
