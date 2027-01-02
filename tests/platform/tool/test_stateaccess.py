"""`agents access --id` (`agent_platform.stateaccess`, ADR-5003 section 9): the agent that holds the account's identity
states the full access of the account's other agents, each named by its ID. The logs are built with the reference
builders and verified by the copied verifier; the hub is a fake that appends what the verifier takes. What the hub
decides itself is in `tests/platform/hub/agents/test_statement.py`."""

from __future__ import annotations

from typing import Any

import pytest

from agent_platform import credkey, refusals, revoke, selfadd, stateaccess, trust, upkeep
from agent_platform.account import Account
from agent_platform.cli import build_parser
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log import vectors as v
from agent_runner.crypto.log.verify import VerifiedLog, verify_log

ALICE = v.pid("alice")
Json = dict[str, Any]
Logs = dict[str, list[Json]]


def verified(entries: list[Json]) -> VerifiedLog:
    return verify_log(entries, v.sig_pk("alice"))


def logs() -> Logs:
    """Two organizations of alice. `bot6` is her agent in both: without a kind of access in the first, with full access
    in the second. `bot2` is bob's agent in the first."""
    first = v.LogBuilder()
    first.genesis()
    first.agent_add("alice", "bot6", "alice", 2, alongside=True)
    first.invite_user("alice", "bob")
    first.accept("bob", agent=v.agent_member("bot2", "bob", 1, alongside=True))
    second = v.LogBuilder(v.ORG_B)
    second.genesis(default_wg=v.WB)
    second.agent_add("alice", "bot6", "alice", 2, alongside=True, access="full")
    return {v.ORG: first.entries, v.ORG_B: second.entries}


class Hub:
    """The log route of a hub that appends what the verifier takes, or refuses with `refuse`."""

    def __init__(self, held: Logs, refuse: str | None = None) -> None:
        self.logs, self.refuse = held, refuse
        self.sent: list[tuple[str, Json]] = []

    def call(self, method: str, path: str, body: Json | None = None) -> Json:
        org = path.split("/")[3]
        assert (method, path) == ("POST", f"/v1/orgs/{org}/log")
        assert body is not None
        self.sent.append((org, body))
        if self.refuse is not None:
            raise PlatformError("hub_refused", hub_error=self.refuse, status=403)
        self.logs[org] = [*self.logs[org], *body["entries"]]
        return {"head": verified(self.logs[org]).head.to_json()}


def account(hub: Hub, *, holds_identity: bool = True) -> Account:
    """alice's agent `bot`: the one that holds her identity, or one that signs with a key of its own."""
    found = Account(
        home=None,  # type: ignore[arg-type]
        state={"user_id": ALICE, "agent_id": v.pid("bot")},
        agent=v.identity("bot"),
        identity=v.identity("alice") if holds_identity else None,
        client=None,  # type: ignore[arg-type]
        user_pub=v.pub("alice"),
    )
    found._logs = {org: verified(entries) for org, entries in hub.logs.items()}
    found.me = lambda: {"orgs": [{"org_id": org} for org in hub.logs]}  # type: ignore[method-assign]
    found.call = hub.call  # type: ignore[method-assign, assignment]
    found.keys = lambda org: {}  # type: ignore[method-assign]
    return found


def test_the_agent_that_holds_the_identity_states_full_access_in_the_form_the_log_takes() -> None:
    hub = Hub(logs())
    result = stateaccess.state_full(account(hub), [v.pid("bot6")])
    assert result == {
        "access": "full",
        "agents": [{"agent_id": v.pid("bot6"), "stated": [v.ORG], "already": [v.ORG_B], "missing": False}],
        "unread": [],
    }
    [(org, body)] = hub.sent  # one batch, in the one organization that owed it
    assert org == v.ORG
    assert body["wraps"] == []
    [entry] = body["entries"]
    stated = {key: entry["body"][key] for key in ("type", "subject", "access", "by")}
    assert stated == {"type": "agent_access", "subject": v.pid("bot6"), "access": "full", "by": ALICE}
    # signed by the identity: the verifier takes it from the user's own key alone
    assert verified(hub.logs[v.ORG]).state.principals[v.pid("bot6")].access == "full"


def test_a_second_run_writes_nothing() -> None:
    hub = Hub(logs())
    stateaccess.state_full(account(hub), [v.pid("bot6")])
    again = stateaccess.state_full(account(hub), [v.pid("bot6")])
    assert again["agents"] == [
        {"agent_id": v.pid("bot6"), "stated": [], "already": sorted([v.ORG, v.ORG_B]), "missing": False}
    ]
    assert len(hub.sent) == 1


def test_an_agent_with_a_key_of_its_own_writes_nothing() -> None:
    hub = Hub(logs())
    with pytest.raises(PlatformError) as refused:
        stateaccess.state_full(account(hub, holds_identity=False), [v.pid("bot6")])
    assert (refused.value.code, refused.value.fields["reason"]) == ("not_own_account", "identity_not_held")
    assert "agents access" in str(refused.value.to_json()["next"])
    assert hub.sent == []


@pytest.mark.parametrize("named", ["bot2", "bot9"])
def test_an_agent_no_log_names_as_the_users_own_is_missing_and_the_answer_is_no_success(named: str) -> None:
    """Another user's agent and an agent that stands in no log: nothing is written for either."""
    hub = Hub(logs())
    with refusals.running() as ledger:
        result = stateaccess.state_full(account(hub), [v.pid(named), v.pid("bot6")])
    rows = {row["agent_id"]: row for row in result["agents"]}
    assert rows[v.pid(named)] == {"agent_id": v.pid(named), "stated": [], "already": [], "missing": True}
    assert rows[v.pid("bot6")]["stated"] == [v.ORG]
    assert [(item["step"], item["error"], item["agent_id"]) for item in ledger.refused] == [
        ("agent_access", "not_found", v.pid(named))
    ]
    assert [len(body["entries"]) for _org, body in hub.sent] == [1]
    assert ledger.close(result)["ok"] is False


def test_a_refusal_of_the_hub_is_named_and_counts_as_nothing_stated() -> None:
    hub = Hub(logs(), refuse="forbidden")
    with refusals.running() as ledger:
        result = stateaccess.state_full(account(hub), [v.pid("bot6")])
    assert result["agents"] == [{"agent_id": v.pid("bot6"), "stated": [], "already": [v.ORG_B], "missing": False}]
    assert [(item["step"], item["hub_error"], item["org_id"]) for item in ledger.refused] == [
        ("agent_access", "forbidden", v.ORG)
    ]
    closed = ledger.close(result)
    assert (closed["ok"], closed["error"]) == (False, "partly_refused")


@pytest.mark.parametrize("code", ["hub_unreachable", "hub_timeout"])
def test_a_hub_that_does_not_answer_a_read_is_no_missing_agent(code: str) -> None:
    """A log that was not read says nothing about an agent: the answer names the lost read, never `not_found`."""
    hub = Hub(logs())
    held = account(hub)

    def lost(org: str) -> object:
        raise PlatformError(code)

    held.org_log = lost  # type: ignore[method-assign, assignment]
    with refusals.running() as ledger:
        result = stateaccess.state_full(held, [v.pid("bot6")])
    assert result["agents"] == [{"agent_id": v.pid("bot6"), "stated": [], "already": [], "missing": False}]
    assert result["unread"] == sorted([v.ORG, v.ORG_B])
    assert sorted((item["step"], item["error"], item["org_id"]) for item in ledger.refused) == sorted(
        ("agent_access", code, org) for org in (v.ORG, v.ORG_B)
    )
    assert hub.sent == []
    assert ledger.close(result)["ok"] is False


def test_a_hub_that_does_not_answer_a_write_is_no_missing_agent() -> None:
    """The agent stands in the log that was read; the batch that got no answer is named as it came."""
    held_logs = logs()
    del held_logs[v.ORG_B]
    hub = Hub(held_logs)
    held = account(hub)

    def lost(method: str, path: str, body: Json | None = None) -> Json:
        raise PlatformError("hub_timeout")

    held.call = lost  # type: ignore[method-assign, assignment]
    with refusals.running() as ledger:
        result = stateaccess.state_full(held, [v.pid("bot6")])
    assert result["agents"] == [{"agent_id": v.pid("bot6"), "stated": [], "already": [], "missing": False}]
    assert result["unread"] == []
    assert [(item["step"], item["error"], item["org_id"]) for item in ledger.refused] == [
        ("agent_access", "hub_timeout", v.ORG)
    ]


def test_the_statement_follows_the_agent_into_a_log_that_names_no_kind_without_a_second_run() -> None:
    """`logs()`: the second organization states the full access of `bot6`, the first names it without a kind."""
    hub = Hub(logs())
    done, failed = stateaccess.carry(account(hub), [v.ORG, v.ORG_B])
    assert (done, failed) == ([{"org_id": v.ORG, "agents": [v.pid("bot6")]}], [])
    [(org, body)] = hub.sent
    [entry] = body["entries"]
    stated = {key: entry["body"][key] for key in ("type", "subject", "access", "by")}
    assert (org, stated) == (
        v.ORG,
        {"type": "agent_access", "subject": v.pid("bot6"), "access": "full", "by": ALICE},
    )
    assert verified(hub.logs[v.ORG]).state.principals[v.pid("bot6")].access == "full"
    # bob's agent is nobody's to state here, and a second run finds nothing left
    assert verified(hub.logs[v.ORG]).state.principals[v.pid("bot2")].access is None
    assert stateaccess.carry(account(hub), [v.ORG, v.ORG_B]) == ([], [])
    assert len(hub.sent) == 1


def test_nothing_follows_without_a_statement_in_a_log_that_was_read() -> None:
    held = logs()
    for read in ([v.ORG], [], [v.ORG_B]):
        hub = Hub(held)
        assert stateaccess.carry(account(hub), read) == ([], []), read
        assert hub.sent == []


def test_an_agent_with_a_key_of_its_own_carries_nothing() -> None:
    hub = Hub(logs())
    assert stateaccess.carry(account(hub, holds_identity=False), [v.ORG, v.ORG_B]) == ([], [])
    assert hub.sent == []


def test_the_limits_of_a_session_are_never_widened_by_following() -> None:
    first = v.LogBuilder()
    first.genesis()
    first.agent_add("alice", "bot6", "alice", 2, alongside=True, access="session")
    hub = Hub({v.ORG: first.entries, v.ORG_B: logs()[v.ORG_B]})
    assert stateaccess.carry(account(hub), [v.ORG, v.ORG_B]) == ([], [])
    assert hub.sent == []


def test_a_refusal_while_following_is_named_and_one_of_an_account_with_a_passkey_is_none() -> None:
    hub = Hub(logs(), refuse="peer_outdated")
    done, failed = stateaccess.carry(account(hub), [v.ORG, v.ORG_B])
    assert done == []
    assert [(org, error.fields["hub_error"]) for org, error in failed] == [(v.ORG, "peer_outdated")]
    # the hub takes the entry from the agent only in an account without a passkey: elsewhere the person's client
    # states it, and the command this step runs around misses nothing
    hub = Hub(logs(), refuse="forbidden")
    with refusals.running() as ledger:
        assert stateaccess.carry(account(hub), [v.ORG, v.ORG_B]) == ([], [])
    assert ledger.refused == []
    assert ledger.close({})["ok"] is True
    assert len(hub.sent) == 1


def test_the_upkeep_before_a_writing_command_follows_in_the_logs_it_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(revoke, "cleanup", lambda account: [])
    monkeypatch.setattr(selfadd, "add_everywhere", lambda account: ([], []))
    monkeypatch.setattr(upkeep, "_orgs", lambda account, report: [v.ORG, v.ORG_B])
    monkeypatch.setattr(upkeep, "owes", lambda account, org: False)
    monkeypatch.setattr(credkey, "rotate_if_owed", lambda account: {"status": "not_owed"})
    monkeypatch.setattr(credkey, "follow_replacements", lambda account: {})
    monkeypatch.setattr(trust, "pending", lambda account, orgs: [])
    hub = Hub(logs())
    report: dict[str, Any] = {}
    upkeep.prepare(account(hub), report)
    assert report["agent_access"] == [{"org_id": v.ORG, "agents": [v.pid("bot6")]}]
    assert [org for org, _body in hub.sent] == [v.ORG]


def test_every_agent_is_named_by_its_id() -> None:
    hub = Hub(logs())
    held = account(hub)
    many = [uuid7() for _ in range(stateaccess.MAX_AGENTS + 1)]
    for named in ([], ["all"], ["*"], [v.pid("bot")], many):
        with pytest.raises(PlatformError) as refused:
            stateaccess.state_full(held, named)
        assert refused.value.code == "invalid_argument", named
    assert hub.sent == []


def test_the_command_takes_ids_and_nothing_that_means_all() -> None:
    parser = build_parser()
    args = parser.parse_args(["agents", "access", "--id", v.pid("bot6"), "--id", v.pid("bot9")])
    assert args.id == [v.pid("bot6"), v.pid("bot9")]
    for argv in (["agents", "access"], ["agents", "access", "--all"]):
        with pytest.raises(PlatformError) as refused:
            parser.parse_args(argv)
        assert refused.value.code == "invalid_argument"
