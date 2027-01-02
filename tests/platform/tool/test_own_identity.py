"""The agent tool's own identity (ADR-082) in the parts the real-hub suite cannot reach: which logs an agent trusts,
the checks of a conversion's anchor, the clean-up of revoked agents that are still active in a log, a record of a
foreign owner, the refusals and the retry of a delegation, and the upkeep report of the clean-up. The logs are built
with the reference builders (`agent_runner.crypto.log.vectors`) and verified by the copied verifier."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_platform import (
    convert,
    credentials,
    credkey,
    delegate,
    membership,
    revoke,
    selfadd,
    trust,
    upkeep,
)
from agent_platform.account import Account, LogUnverifiable
from agent_platform.batch import build_batch
from agent_platform.errors import PlatformError
from agent_platform.hub import AgentClient
from agent_platform.resign import REPAIR, Replaced, Resigner
from agent_platform.state import SELF_REVOKED_REASON
from agent_runner.crypto import agent as agent_crypto
from agent_runner.crypto.credential import new_header, open_credential, seal_credential
from agent_runner.crypto.encoding import b64u_encode, body_json, parse_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log import vectors as v
from agent_runner.crypto.log.verify import VerifiedLog, verify_log
from agent_runner.crypto.wrap import sign_wrap, unwrap_key, wrap_key

ALICE = v.pid("alice")
Json = dict[str, Any]


def verified(log: v.LogBuilder, founder: str = "alice") -> VerifiedLog:
    return verify_log(log.entries, v.sig_pk(founder))


def own_account(agent: str, logs: dict[str, VerifiedLog] | None = None) -> Account:
    """An own-identity account of alice's agent `agent` (no hub: only what `_trusts` reads)."""
    found = Account(
        home=None,  # type: ignore[arg-type]
        state={"user_id": ALICE, "agent_id": v.pid(agent)},
        agent=v.identity(agent),
        identity=None,
        client=None,  # type: ignore[arg-type]
        user_pub=v.pub("alice"),
    )
    found._logs = dict(logs or {})
    return found


# --- trust ---


def superseding() -> VerifiedLog:
    """A log of alice in which her agent `bot6` (generation 2) supersedes `bot` in every log."""
    other = v.LogBuilder(v.ORG_B)
    other.genesis(default_wg=v.WB)
    other.agent_add("alice", "bot6", "alice", 2)
    return verified(other)


def test_a_log_founded_through_a_revoked_agent_is_trusted_only_where_this_agent_was_added() -> None:
    founded = v.LogBuilder()
    founded.genesis(agent="bot")  # signed by bot, which bot6 supersedes
    account = own_account("bot6", {v.ORG_B: superseding()})
    assert account._trusts(verified(founded)) is False
    founded.agent_add("alice", "bot6", "alice", 2)
    assert account._trusts(verified(founded)) is True
    # without the superseding log the signing agent is not revoked: the genesis proves the user
    assert own_account("bot6")._trusts(verified(v.LogBuilder(entries=founded.entries[:1]))) is True


def test_a_log_whose_user_has_other_keys_is_never_trusted() -> None:
    founded = v.LogBuilder()
    founded.genesis()
    account = own_account("bot")
    account.user_pub = v.pub("bob")
    assert account._trusts(verified(founded)) is False


# --- conversion ---


def test_an_anchor_that_does_not_open_or_names_other_keys_is_refused() -> None:
    agent, secret = v.identity("bot"), bytes(range(32))
    state = {"agent_id": v.pid("bot"), "user_id": ALICE, "secret": "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"}
    account = SimpleNamespace(state=state, agent=agent, user_pub=v.pub("alice"))
    with pytest.raises(PlatformError) as refused:
        convert._adopt(account, "not-sealed", 1)  # type: ignore[arg-type]
    assert refused.value.fields["reason"] == "identity_mismatch"
    cert = agent_crypto.sign_cert(v.identity("bob").sig, v.pid("bot"), agent.public(), ALICE, 1)
    foreign = agent_crypto.seal_user(agent.kem_public(), secret, v.pid("bot"), ALICE, user_pub=v.pub("bob"), cert=cert)
    with pytest.raises(PlatformError) as refused:
        convert._adopt(account, foreign, 1)  # type: ignore[arg-type]
    assert refused.value.fields["reason"] == "identity_mismatch"


class Converting:
    """alice's agent `bot`, which still holds her identity, with a hub that answers its conversion."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *answers: str) -> None:
        log = v.LogBuilder()
        log.genesis()
        self.log, self.answers, self.sent = log, list(answers), cast(list[Json], [])
        self.state: Json = {"agent_id": v.pid("bot"), "user_id": ALICE, "secret": b64u_encode(bytes(range(32)))}
        self.account = SimpleNamespace(
            state=self.state,
            agent=v.identity("bot"),
            agent_id=v.pid("bot"),
            identity=v.identity("alice"),
            signer=v.identity("alice"),
            actor=ALICE,
            user_id=ALICE,
            user_pub=v.pub("alice"),
            home=SimpleNamespace(save=lambda state: None),
            me=lambda: {"orgs": [{"org_id": v.ORG}]},
            org_log=lambda org: verified(log),
            keys=lambda org: {},
            cred_keys=dict,
            forget=lambda org: None,
            call=self.call,
        )
        monkeypatch.setattr(convert, "_adopt", lambda account, user_ct, gen: ("own", user_ct, gen))

    def call(self, method: str, path: str, body: Any = None) -> Json:
        self.sent.append(body)
        if self.answers:
            raise PlatformError("hub_refused", hub_error=self.answers.pop(0))
        return {}

    def run(self) -> Any:
        return convert._convert(self.account, 1)  # type: ignore[arg-type]


def test_a_conversion_names_the_full_access_so_the_agent_goes_on_signing_acts(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-4749, group C. Red before: the certificate named no kind, and the converted agent needed its person's browser
    for every act on GitHub it had signed itself until then."""
    made = Converting(monkeypatch)
    # an anchor an earlier version of the tool prepared is not used again: its certificate names nothing
    made.state["converting"] = {"gen": 1, "user_ct": "from-before"}
    mode, user_ct, gen = made.run()
    [body] = made.sent
    assert (mode, gen, body["user_ct"]) == ("own", 1, user_ct)
    assert user_ct != "from-before"
    bot = v.identity("bot").public()
    signer = v.identity("alice").sig_public()
    kind = agent_crypto.cert_access(signer, body["cert"], agent_id=v.pid("bot"), pub=bot, user_id=ALICE, gen=1)
    assert kind == "full"
    log = verify_log([*made.log.entries, *body["batches"][0]["entries"]], v.sig_pk("alice"))
    added = log.state.member(v.pid("bot"))
    assert added is not None
    assert added.access == "full"
    # a repeat after a crash sends the same anchor
    assert made.run()[1] == user_ct


def test_an_agent_keeps_its_identity_while_a_device_does_not_read_the_certificate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It can do everything it could, and a later command converts it; any other refusal ends the command."""
    made = Converting(monkeypatch, "peer_outdated", "agent_unknown")
    assert made.run() is made.account
    assert made.account.identity is not None
    with pytest.raises(PlatformError):
        made.run()
    assert made.run()[0] == "own"


@pytest.mark.parametrize("hub_error", [None, "signature_invalid", "forbidden"])
def test_a_conversion_names_full_access_or_no_kind_where_the_hub_takes_none(
    monkeypatch: pytest.MonkeyPatch, hub_error: str | None
) -> None:
    """ADR-5003 section 6: the agent signs with the identity it holds that it has full access, so it connects others
    from then on without its user; where the hub gives it no full access, it is sent once more in the form without a
    kind."""
    agent, alice, sent = v.identity("bot"), v.identity("alice"), []
    saved: list[Json] = []

    def call(method: str, path: str, body: Json) -> Json:
        assert (method, path) == ("POST", "/v1/agent/identity")
        sent.append(body)
        if hub_error is not None and len(sent) == 1:
            raise PlatformError("hub_refused", hub_error=hub_error)
        return {}

    account = SimpleNamespace(
        state={"secret": "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"},
        home=SimpleNamespace(save=lambda state: saved.append(dict(state))),
        agent=agent,
        agent_id=v.pid("bot"),
        identity=alice,
        signer=alice,
        user_id=ALICE,
        user_pub=v.pub("alice"),
        me=lambda: {"orgs": []},
        cred_keys=dict,
        call=call,
    )
    monkeypatch.setattr(convert, "_adopt", lambda _account, user_ct, gen: (user_ct, gen))
    proven: Json = {"agent_id": v.pid("bot"), "pub": agent.public(), "user_id": ALICE, "gen": 3}

    def kind(body: Json) -> str | None:
        return agent_crypto.cert_access(alice.sig_public(), body["cert"], **proven)

    if hub_error == "forbidden":
        with pytest.raises(PlatformError):
            convert._convert(account, 3)  # type: ignore[arg-type]
        assert len(sent) == 1
        return
    assert convert._convert(account, 3) == (sent[-1]["user_ct"], 3)  # type: ignore[arg-type,comparison-overlap]
    assert [kind(body) for body in sent] == (["full"] if hub_error is None else ["full", None])
    # what a repeat after a crash has to send again was stored before each request
    assert [item["converting"]["user_ct"] for item in saved] == [body["user_ct"] for body in sent]


# --- clean-up of revoked agents ---


@dataclass
class Stub:
    """An account of alice's agent with verified logs and a scripted hub list of agents."""

    logs: dict[str, VerifiedLog]
    agent_id: str
    listed: list[Json] = field(default_factory=list)
    calls: list[tuple[str, str]] = field(default_factory=list)
    user_id: str = ALICE
    mode: str = "own"
    state: dict[str, Any] = field(default_factory=dict)
    home: Any = None

    def me(self) -> Json:
        return {"orgs": [{"org_id": org} for org in self.logs] + [{"no": "id"}]}

    def org_log(self, org: str) -> VerifiedLog:
        return self.logs[org]

    def call(self, method: str, path: str, body: object = None) -> Json:
        self.calls.append((method, path))
        return {"agents": self.listed} if method == "GET" else {"revoked": 2}


def removals(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[dict[str, object]] | None]]:
    """`membership.submit` replaced: the planned entries per org (None: nothing to do)."""
    seen: list[tuple[str, list[dict[str, object]] | None]] = []

    def submit(account: Any, org: str, planner: Callable[..., Any]) -> None:
        planned = planner(account.org_log(org), account.user_id)
        seen.append((org, planned))

    monkeypatch.setattr(membership, "submit", submit)
    return seen


def two_agents() -> VerifiedLog:
    """alice's org with her agent `bot` (generation 1) active."""
    log = v.LogBuilder()
    log.genesis()
    log.agent_add("alice", "bot", "alice", 1)
    return verified(log)


def test_cleanup_removes_revoked_agents_the_logs_or_the_hub_name_and_keeps_the_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = removals(monkeypatch)
    org = v.ORG
    # superseded in another verified log: removed without asking the hub
    stub = Stub({org: two_agents(), v.ORG_B: superseding()}, v.pid("bot6"))
    assert [item["agent_id"] for item in revoke.cleanup(stub)] == [v.pid("bot")]  # type: ignore[arg-type]
    assert seen == [(org, [{"type": "remove", "subject": v.pid("bot")}])]
    assert stub.calls == []
    # active at the hub: kept; revoked at the hub: removed
    seen.clear()
    stub = Stub({org: two_agents()}, v.pid("bot9"), listed=[{"agent_id": v.pid("bot"), "state": "active"}, {}])
    assert revoke.cleanup(stub) == []  # type: ignore[arg-type]
    assert stub.calls == [("GET", "/v1/me/agents")]
    stub.listed = [{"agent_id": v.pid("bot"), "state": "revoked"}]
    assert [item["changed"] for item in revoke.cleanup(stub)] == [False]  # type: ignore[arg-type]
    # an agent that is no longer active where the planner looks plans nothing
    gone = v.LogBuilder(entries=list(two_agents().entries))
    gone.add("remove", "alice", subject=v.pid("bot"))
    assert revoke.remove(Stub({org: verified(gone)}, v.pid("bot9")), org, v.pid("bot"))["changed"] is False  # type: ignore[arg-type]
    assert seen[-1] == (org, None)


def test_revoking_another_agent_removes_it_and_rotates_the_credential_key(monkeypatch: pytest.MonkeyPatch) -> None:
    removals(monkeypatch)
    monkeypatch.setattr(revoke, "remove", lambda account, org, agent: {"org_id": org, "changed": True})
    rotations: list[str] = []

    def rotated(account: Any) -> Json:
        rotations.append("x")
        return {"status": "rotated"}

    monkeypatch.setattr(credkey, "rotate_if_owed", rotated)
    stub = Stub({v.ORG: two_agents()}, v.pid("bot9"))
    result = revoke.agents_revoke(stub, v.pid("bot"), False)  # type: ignore[arg-type]
    assert (result["revoked"], result["this_agent_revoked"], result["credentials"]) == (1, False, {"status": "rotated"})
    assert stub.calls == [("DELETE", f"/v1/me/agents/{v.pid('bot')}")]
    # --all: the others first, then this agent leaves and the hub revokes every agent
    deleted: list[tuple[Any, ...]] = []
    home = SimpleNamespace(
        check_journal=lambda: deleted.append(("checked",)), revoked_state=lambda *a: deleted.append(a)
    )
    stub = Stub({v.ORG: two_agents()}, v.pid("bot9"), home=home)
    every = revoke.agents_revoke(stub, None, True)  # type: ignore[arg-type]
    assert (every["revoked"], every["this_agent_revoked"], every["left"]) == (2, True, [])
    # the journal is checked before the hub, and its state goes, journaled first (ADR-082 section 9.14)
    assert deleted == [("checked",), ({}, SELF_REVOKED_REASON)]
    assert stub.calls == [("DELETE", "/v1/me/agents")]
    assert rotations == ["x", "x"]


def test_a_failing_cleanup_is_reported_and_a_removal_is_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(account: Any) -> list[Json]:
        raise PlatformError("hub_refused", hub_error="unavailable")

    monkeypatch.setattr(revoke, "cleanup", refused)
    monkeypatch.setattr(selfadd, "add_everywhere", lambda account: ([], []))
    monkeypatch.setattr(upkeep, "_orgs", lambda account, report: [])
    monkeypatch.setattr(credkey, "rotate_if_owed", lambda account: {"status": "not_owed"})
    monkeypatch.setattr(credkey, "follow_replacements", lambda account: {})
    monkeypatch.setattr(trust, "pending", lambda account, orgs: [])
    report: Json = {}
    upkeep.prepare(None, report)  # type: ignore[arg-type]
    assert report["errors"][0]["step"] == "agents"
    monkeypatch.setattr(revoke, "cleanup", lambda account: [{"agent_id": "a"}])
    report = {}
    upkeep.prepare(None, report)  # type: ignore[arg-type]
    assert report == {"removed_agents": [{"agent_id": "a"}]}


# --- a record of another owner, a delegation that fails or races ---


def test_any_other_active_agent_of_the_user_is_a_writer(monkeypatch: pytest.MonkeyPatch) -> None:
    log = v.LogBuilder()
    log.genesis()
    for gen, agent in enumerate(("bot", "bot2", "bot3"), start=1):
        log.agent_add("alice", agent, "alice", gen, alongside=True)
    log.add("remove", "alice", subject=v.pid("bot3"))
    account = own_account("bot2")
    reads: list[int] = []

    def user_logs() -> list[VerifiedLog]:
        reads.append(1)
        return [verified(log)]

    monkeypatch.setattr(account, "user_logs", user_logs)
    assert account.sibling_key(v.pid("bot")) == v.identity("bot").sig_public()
    # the actor, a revoked agent, the user and no author are no siblings; the logs are read once
    assert [account.sibling_key(who) for who in (v.pid("bot2"), v.pid("bot3"), ALICE, None)] == [None] * 4
    assert reads == [1]


def test_a_record_of_another_owner_has_no_body(monkeypatch: pytest.MonkeyPatch) -> None:
    key = bytes(32)
    fields = new_header(id=uuid7(), owner=v.pid("bob"), kind="github", version=1, epoch=1, author=ALICE, ts=v.ts(0))
    record = seal_credential(key, fields, body_json({"token": "x"}), v.identity("alice").sig)
    served = {"record": record}
    account = SimpleNamespace(
        call=lambda method, path: served,
        key_of=lambda author: v.identity("alice").sig_public(),
        cred_keys=lambda: {1: key},
        user_id=ALICE,
        actor=v.pid("bot6"),
        sibling_key=lambda author: None,
    )
    assert credentials.read_record(account, "github") == (record, None)  # type: ignore[arg-type]
    # a record a former (revoked) agent of the user wrote has no body either (ADR-082 9.14)
    mine = {**fields, "owner": ALICE, "author": v.pid("bot")}
    served["record"] = former = seal_credential(key, mine, body_json({"token": "x"}), v.identity("bot").sig)
    assert credentials.read_record(account, "github") == (former, None)  # type: ignore[arg-type]
    # one another active agent of the user wrote opens: every agent of the user is a writer (ADR-432)
    account.sibling_key = lambda author: v.identity("bot").sig_public()
    assert credentials.read_record(account, "github") == (former, {"token": "x"})  # type: ignore[arg-type]


def test_a_batch_the_builder_refuses_and_a_moved_log_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    log = v.LogBuilder()
    log.genesis()
    account = SimpleNamespace(
        identity=v.identity("alice"),
        signer=v.identity("alice"),
        actor=ALICE,
        user_id=ALICE,
        org_log=lambda org: verified(log),
        keys=lambda org: {},
        me=lambda: {"orgs": [{"org_id": v.ORG}]},
    )
    add = {"type": "agent_add", "subject": v.pid("bot"), "user": ALICE, "pub": v.pub("bot"), "gen": 0, "cert": "x"}
    with pytest.raises(PlatformError) as refused:
        delegate._batch(account, v.ORG, add)  # type: ignore[arg-type]
    assert refused.value.code == "hub_refused"
    forgotten: list[str] = []
    account.forget = forgotten.append
    tries: list[int] = []

    def send() -> Json:
        tries.append(1)
        if len(tries) < 3:
            raise PlatformError("hub_refused", hub_error="seq_conflict")
        return {"ok": True}

    assert delegate.submit(account, send) == {"ok": True}  # type: ignore[arg-type]
    assert (len(tries), forgotten) == (3, [v.ORG, v.ORG])
    tries.clear()

    def always() -> Json:
        tries.append(1)
        raise PlatformError("hub_refused", hub_error="seq_conflict")

    with pytest.raises(PlatformError):
        delegate.submit(account, always)  # type: ignore[arg-type]
    assert len(tries) == 3


# --- the epochs a new agent gets in a batch ---


def test_a_newly_entitled_agent_gets_exactly_its_users_epochs() -> None:
    log = v.LogBuilder()
    log.genesis()
    log.add("wg_create", "alice", wg=v.W1, epoch=1)
    log.add("rotate", "alice", scope="wg", scope_id=v.W1, epoch=2)
    log.invite_user("alice", "bob", wgs={})
    log.accept("bob")
    log.agent_add("bob", "bot2", "bob", 1)
    held = {("wg", v.W1, epoch): bytes([epoch]) * 32 for epoch in (1, 2)}

    def wrapped(history: bool, agent_history: bool = False) -> set[tuple[str, int]]:
        built = build_batch(
            verified(log),
            org=v.ORG,
            author=ALICE,
            identity=v.identity("alice"),
            fields=[{"type": "grant", "subject": v.pid("bob"), "wg": v.W1, "access": "read"}],
            ts=v.ts(30),
            held=held,
            history=history,
            agent_history=agent_history,
        )
        return {(str(w["recipient_id"]), int(str(w["epoch"]))) for w in built.wraps}

    bob, bot = v.pid("bob"), v.pid("bot2")
    assert wrapped(False) == {(bob, 2), (bot, 2)}
    assert wrapped(True) == {(bob, 1), (bob, 2), (bot, 1), (bot, 2)}
    assert wrapped(False, agent_history=True) == {(bob, 2), (bot, 1), (bot, 2)}


# --- self-add, a closed client ---


def test_the_self_add_reports_refusals_and_skips_without_an_org_list(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(account: Any, org: str) -> Json:
        raise PlatformError("hub_refused", hub_error="log_agent")

    monkeypatch.setattr(selfadd, "add", refused)
    stub = Stub({v.ORG: two_agents()}, v.pid("bot9"))
    added, failed = selfadd.add_everywhere(stub)  # type: ignore[arg-type]
    assert (added, [org for org, _error in failed]) == ([], [v.ORG, "None"])

    def unlisted() -> Json:
        raise PlatformError("hub_unreachable")

    stub.me = unlisted  # type: ignore[method-assign]
    assert selfadd.add_everywhere(stub) == ([], [])  # type: ignore[arg-type]
    monkeypatch.setattr(revoke, "cleanup", lambda account: [])
    monkeypatch.setattr(selfadd, "add_everywhere", lambda account: ([], [(v.ORG, PlatformError("hub_unreachable"))]))
    monkeypatch.setattr(upkeep, "_orgs", lambda account, report: [])
    monkeypatch.setattr(credkey, "rotate_if_owed", lambda account: {"status": "not_owed"})
    monkeypatch.setattr(credkey, "follow_replacements", lambda account: {})
    monkeypatch.setattr(trust, "pending", lambda account, orgs: [])
    report: Json = {}
    upkeep.prepare(None, report)  # type: ignore[arg-type]
    assert [(item["step"], item["org_id"]) for item in report["errors"]] == [("agent_add", v.ORG)]


def test_an_agent_below_a_newer_sibling_leaves_the_log_to_its_user() -> None:
    """ADR-432: an agent adds itself only above every agent of its user in the log; below, the tool does nothing (no
    refusal) and the user's client adds it."""
    log = v.LogBuilder()
    log.genesis()
    log.agent_add("bot9", "bot9", "alice", 4, alongside=True)

    def account(agent: str, gen: int) -> SimpleNamespace:
        return SimpleNamespace(
            agent_id=v.pid(agent),
            user_id=ALICE,
            agent=v.identity(agent),
            state={"gen": gen},
            cert=v.certificate(agent, "alice", gen, version=agent_crypto.CERT_VERSION),
            stated_access=dict,
            org_log=lambda org: verified(log),
            keys=lambda org: {},
        )

    older = account("bot", 1)
    assert selfadd.missing(older, verified(log)) is False  # type: ignore[arg-type]
    assert selfadd.add(older, v.ORG) is None  # type: ignore[arg-type]
    assert selfadd.missing(account("bot11", 5), verified(log)) is True  # type: ignore[arg-type]
    assert selfadd.missing(account("bot9", 4), verified(log)) is False  # type: ignore[arg-type]
    log.agent_add("alice", "bot", "alice", 1, alongside=True)  # the user's client adds the older agent
    assert verified(log).state.member(v.pid("bot")) is not None


def test_closing_a_client_twice_does_nothing() -> None:
    client = AgentClient("http://127.0.0.1:9", v.pid("bot"), v.identity("bot"), bytes(32))
    client.close()
    client.close()


def test_a_self_add_the_verifier_refuses_is_a_hub_refusal() -> None:
    log = v.LogBuilder()
    log.genesis()
    account = SimpleNamespace(
        agent_id=v.pid("bot"),
        user_id=ALICE,
        agent=v.identity("bot"),
        state={"gen": 1},
        cert=v.certificate("bot", "bob", 1),  # not signed by the user
        stated_access=dict,
        org_log=lambda org: verified(log),
        keys=lambda org: {},
    )
    with pytest.raises(PlatformError) as refused:
        selfadd.add(account, v.ORG)  # type: ignore[arg-type]
    assert refused.value.code == "hub_refused"


def certified(agent: str, gen: int, access: str | None) -> Account:
    """alice's agent `agent` with a certificate that names the kind of access `access` (None: the form before)."""
    account = own_account(agent)
    account.state["gen"] = gen
    version = agent_crypto.CERT_VERSION if access is None else agent_crypto.CERT_VERSION_ACCESS
    account.cert = v.certificate(agent, "alice", gen, version=version, access=access)
    return account


@pytest.mark.parametrize("access", ["full", "session"])
def test_an_agent_states_the_kind_of_access_its_certificate_names(access: str) -> None:
    """ADR-4880: what the agent writes about itself is what its user signed, and a log takes nothing else."""
    account = certified("bot", 1, access)
    assert account.stated_access() == {"access": access}
    log = v.LogBuilder()
    log.genesis()
    assert selfadd.missing(account, verified(log)) is True
    log.agent_add("bot", "bot", "alice", 1, alongside=True, access=access)
    assert verified(log).state.principals[v.pid("bot")].access == access


def test_an_older_certificate_states_no_kind_of_access() -> None:
    assert certified("bot", 1, None).stated_access() == {}
    foreign = certified("bot", 1, "full")
    foreign.cert = v.certificate("bot", "bob", 1, version=agent_crypto.CERT_VERSION_ACCESS, access="full")
    assert foreign.stated_access() == {}


def test_an_agent_whose_user_stated_another_kind_leaves_the_log_to_its_user() -> None:
    """ADR-4880: the certificate says "full", the log says "session" since; the agent does not try to come back."""
    log = v.LogBuilder()
    log.genesis()
    log.agent_add("alice", "bot", "alice", 1, alongside=True, access="full")
    log.add("agent_access", "alice", subject=v.pid("bot"), access="session")
    log.add("remove", "alice", subject=v.pid("bot"))
    assert selfadd.missing(certified("bot", 1, "full"), verified(log)) is False


# --- `CK` wraps of a former agent ---


def cred_wrap(wrapper: str, epoch: int, recipient: str = "bot6") -> Json:
    return {**v.make_wrap(wrapper, "cred", ALICE, epoch, recipient), "wrapped_by": v.pid(wrapper)}


def superseded_log() -> VerifiedLog:
    """A log of alice in which her agent `bot6` (generation 2) superseded `bot`."""
    log = v.LogBuilder()
    log.genesis()
    log.agent_add("alice", "bot", "alice", 1)
    log.agent_add("alice", "bot6", "alice", 2)
    return verified(log)


def test_a_ck_wrap_of_a_former_agent_opens_only_up_to_the_newest_own_epoch() -> None:
    account = own_account("bot6", {v.ORG: superseded_log()})
    account.me = lambda: {"orgs": [{"org_id": v.ORG}]}  # type: ignore[method-assign]
    account._wraps = [
        cred_wrap("alice", 2),
        cred_wrap("bot", 1),  # the former agent's epoch below the user's newest: it opens, nothing is sealed under it
        cred_wrap("bot", 3),  # above every epoch the user or the actor wrapped: never taken
        cred_wrap("bob", 2),  # a stranger
        cred_wrap("bot", 4, recipient="bot7"),  # to another agent
    ]
    assert account.cred_keys() == {1: v.scope_key("cred", ALICE, 1), 2: v.scope_key("cred", ALICE, 2)}
    assert account.cred_epochs()[1][1] is False
    assert account.cred_key() == (2, v.scope_key("cred", ALICE, 2))
    assert account.cred_split().beyond == {3}
    with pytest.raises(CryptoError):
        account.author_key(v.pid("bob"))
    # the epoch the former agent wrapped owes no rotation by itself
    latest = credkey.own_keys(account)[0]
    assert latest.epoch == 2
    assert credkey._owed(account, latest, [], datetime.now(UTC)) is False
    # a later wrap of epoch 3 by the user makes it the user's
    account._wraps.append(cred_wrap("alice", 3))
    assert account.cred_epochs()[3][1] is True
    assert account.cred_split().beyond == set()
    # without an epoch of the user or the actor a former agent's wrap opens nothing
    account._wraps = [cred_wrap("bot", 1)]
    assert account.cred_keys() == {}
    assert account.cred_split().beyond == {1}


def test_a_ck_wrap_of_the_active_agent_raises_the_bound_in_user_mode() -> None:
    log = v.LogBuilder()
    log.genesis()
    log.agent_add("alice", "bot", "alice", 1)
    account = Account(
        home=None,  # type: ignore[arg-type]
        state={"user_id": ALICE, "agent_id": v.pid("bot")},
        agent=v.identity("bot"),
        identity=v.identity("alice"),
        client=None,  # type: ignore[arg-type]
        user_pub=v.pub("alice"),
    )
    account._logs = {v.ORG: verified(log)}
    account.me = lambda: {"orgs": [{"org_id": v.ORG}]}  # type: ignore[method-assign]
    # the user's active agent `bot` rotated: its epoch 2 is above the user's 1, opens and is no former agent's
    account._wraps = [cred_wrap("alice", 1, recipient="alice"), cred_wrap("bot", 2, recipient="alice")]
    assert account.mode == "user"
    assert account.cred_keys() == {1: v.scope_key("cred", ALICE, 1), 2: v.scope_key("cred", ALICE, 2)}
    assert account.cred_epochs()[2][1] is False
    assert account.cred_split().beyond == set()
    # nothing new is sealed under the active agent's newest epoch: the rotation is owed
    latest = credkey.own_keys(account)[0]
    assert (latest.epoch, latest.sealable) == (2, False)
    assert credkey._owed(account, latest, [], datetime.now(UTC)) is True

    # while the log of one of the user's orgs is missing, `bot` is not judged: its epoch 2 opens nothing, is not beyond
    def missing() -> Json:
        return {"orgs": [{"org_id": v.ORG}, {}]}

    account.me = missing  # type: ignore[method-assign]
    split = account.cred_split()
    assert (set(split.kept), split.beyond, split.unjudged) == ({1}, set(), {2})
    account.me = lambda: {"orgs": [{"org_id": v.ORG}]}  # type: ignore[method-assign]
    # once a newer agent superseded it, `bot` is a former agent and its epoch 2 opens nothing
    log.agent_add("alice", "bot6", "alice", 2)
    account._logs = {v.ORG: verified(log)}
    account._former = None
    assert account.cred_keys() == {1: v.scope_key("cred", ALICE, 1)}
    assert account.cred_split().beyond == {2}
    # while another log is missing, also a revoked agent's epoch is unjudged: that log may name an active agent whose
    # wrap of a newer epoch verifies only with it
    account.me = missing  # type: ignore[method-assign]
    split = account.cred_split()
    assert (set(split.kept), split.beyond, split.unjudged) == ({1}, set(), {2})


def former_record(kind: str, body: Json, epoch: int, version: int) -> Json:
    """A record of alice's former agent `bot` under `epoch`."""
    header = new_header(
        id=uuid7(),
        owner=ALICE,
        kind=kind,
        version=version,
        epoch=epoch,
        author=v.pid("bot"),
        ts="2026-12-04T09:00:00.000Z",
    )
    return seal_credential(v.scope_key("cred", ALICE, epoch), header, body_json(body), v.identity("bot").sig)


def rotating_account(
    records: dict[str, Json], posted: list[Json], deleted: list[str], former_epoch: int | None = 7
) -> Account:
    """alice's agent `bot6`, which superseded `bot`, with a hub that serves `records` and `bot`'s wrap of
    `former_epoch` (none without it)."""
    start = {"created_at": "2026-12-04T10:00:00.000Z"}
    wraps = [{**cred_wrap("alice", 1), **start}]
    if former_epoch is not None:
        wraps.append({**cred_wrap("bot", former_epoch), **start})
    me = {"user_id": ALICE, "identity": {"kem_pub": v.pub("alice")["kem"], "sig_pub": v.pub("alice")["sig"]}}

    def call(method: str, path: str, body: object | None = None) -> Json:
        kind = path.rsplit("/", 1)[-1]
        if (method, path) == ("GET", "/v1/me"):
            return {**me, "orgs": [{"org_id": v.ORG}]}
        if (method, path) == ("GET", "/v1/wraps"):
            return {"wraps": wraps}
        if (method, path) == ("GET", "/v1/me/credentials"):
            return {"credentials": [{"kind": found} for found in records]}
        if method == "GET" and kind in records:
            return {"record": records[kind]}
        if method == "DELETE" and kind in records:
            deleted.append(kind)
            del records[kind]
            return {}
        if (method, path) == ("POST", "/v1/me/credentials/rotate"):
            posted.append(cast(Json, body))
            return {}
        raise PlatformError("hub_refused", hub_error="not_found")

    account = Account(
        home=SimpleNamespace(save=lambda state: None),  # type: ignore[arg-type]
        state={"user_id": ALICE, "agent_id": v.pid("bot6")},
        agent=v.identity("bot6"),
        identity=None,
        client=None,  # type: ignore[arg-type]
        user_pub=v.pub("alice"),
    )
    account._logs = {v.ORG: superseded_log()}
    account.call = call  # type: ignore[method-assign]
    return account


def test_a_rotation_without_an_epoch_of_a_former_agent_follows_the_newest_own_epoch() -> None:
    records = {"anthropic_api_key": former_record("anthropic_api_key", {"key": "dummy-key"}, 1, 3)}
    posted: list[Json] = []
    deleted: list[str] = []
    account = rotating_account(records, posted, deleted, former_epoch=None)
    assert account.cred_split().beyond == set()
    result = credkey.rotate_credentials(account, force=True)
    assert {key: result[key] for key in ("status", "epoch", "records", "dropped")} == {
        "status": "rotated",
        "epoch": 2,
        "records": 1,
        "dropped": [],
    }
    assert posted[0]["epoch"] == 2
    assert deleted == []


def test_a_record_under_an_epoch_only_a_former_agent_wrapped_is_dropped_and_never_re_signed() -> None:
    records = {
        "anthropic_api_key": former_record("anthropic_api_key", {"key": "dummy-key"}, 1, 3),
        "personal_rules": former_record("personal_rules", {"text": "dummy rules"}, 7, 900),
    }
    posted: list[Json] = []
    deleted: list[str] = []
    account = rotating_account(records, posted, deleted)
    assert credentials.read_record(account, "personal_rules")[1] is None
    # the former agent's epoch 7 owes no rotation: the check rotates nothing
    assert credkey.rotate_if_owed(account)["status"] == "not_owed"
    assert posted == []
    assert deleted == []
    # a rotation drops the record under epoch 7 and re-signs the former agent's record under the user's epoch 1
    result = credkey.rotate_credentials(account, force=True)
    assert {key: result[key] for key in ("status", "epoch", "records", "dropped")} == {
        "status": "rotated",
        "epoch": 8,
        "records": 1,
        "dropped": ["personal_rules"],
    }
    assert deleted == ["personal_rules"]
    sent = posted[0]
    (record,) = sent["records"]
    header = record["header"]
    assert (header["kind"], header["author"], header["version"], header["epoch"]) == (
        "anthropic_api_key",
        v.pid("bot6"),
        4,
        8,
    )
    mine = next(wrap for wrap in sent["wraps"] if wrap["recipient_id"] == v.pid("bot6"))
    key = unwrap_key(
        v.identity("bot6").kem, scope="cred", scope_id=ALICE, epoch=8, recipient=v.pid("bot6"), wrap=mine["wrap"]
    )
    assert parse_json(open_credential(key, record, v.identity("bot6").sig_public())) == {"key": "dummy-key"}
    # the rotation's own epoch 8 raises the bound: epoch 7 opens again for what is still sealed under it, and the
    # pairing keeps nothing about it (ADR-082 section 9.15)
    account.call("GET", "/v1/wraps")["wraps"].append({**cred_wrap("bot6", 8), "created_at": "2026-12-04T10:00:00.000Z"})
    account.refresh_wraps()
    split = account.cred_split()
    assert (set(split.kept), split.beyond) == ({1, 7, 8}, set())
    assert "beyond_epochs" not in account.state
    # a record without a header, or with an epoch that is no number, is no record under that epoch: it blocks
    records["github"] = {"header": "not a header"}
    records["mailbox"] = {"header": {"epoch": [7]}}
    assert credkey.rotate_credentials(account, force=True) == {"status": "blocked", "kinds": ["github", "mailbox"]}
    assert deleted == ["personal_rules"]
    assert len(posted) == 1


def test_no_record_is_re_signed_under_an_epoch_only_a_former_agent_wrapped() -> None:
    """ADR-082 section 9.15: another client rotated first (the browser's epoch 8, wrapped by the user to this agent), so
    the bound is above the epoch 7 only the former agent `bot` wrapped and epoch 7 opens again. The re-signer still
    re-signs a record of `bot` only under an epoch the user, the actor or an active agent wrapped to the actor - on any
    computer, without a memory of this pairing."""
    account = rotating_account({}, [], [])
    account.call("GET", "/v1/wraps")["wraps"].append(
        {**cred_wrap("alice", 8), "created_at": "2026-12-04T11:00:00.000Z"}
    )
    account.refresh_wraps()
    assert set(account.cred_keys()) == {1, 7, 8}
    logs = list(account._logs.values())
    assert account.vouched_epochs(logs) == {1, 8}
    # an active agent's wrap vouches for its epoch, the actor's own as well
    account.call("GET", "/v1/wraps")["wraps"].append({**cred_wrap("bot6", 9), "created_at": "2026-12-04T12:00:00.000Z"})
    account.refresh_wraps()
    assert account.vouched_epochs(logs) == {1, 8, 9}
    # without any log, `bot` is revoked nowhere: its wrap would vouch - the re-signer never judges without every log
    assert account.vouched_epochs([]) == {1, 7, 8, 9}
    resigner = Resigner(account)
    ended = datetime(2026, 12, 5, tzinfo=UTC)
    resigner._found, resigner._logs = {v.pid("bot"): Replaced(v.identity("bot").sig_public(), ended)}, logs
    signed = "2026-12-04T09:00:00.000Z"
    assert resigner.key(v.pid("bot"), signed, 1) == v.identity("bot").sig_public()
    assert resigner.key(v.pid("bot"), signed, 8) == v.identity("bot").sig_public()
    assert resigner.key(v.pid("bot"), signed, 7) is None
    record = former_record("personal_rules", {"text": "dummy rules"}, 7, 900)
    assert resigner.hint(record) == {}
    assert resigner.hint(former_record("personal_rules", {"text": "dummy rules"}, 1, 900)) == {"next": REPAIR}


def test_the_rotation_waits_while_an_epoch_is_unjudged(monkeypatch: pytest.MonkeyPatch) -> None:
    records = {"personal_rules": former_record("personal_rules", {"text": "dummy rules"}, 7, 900)}
    posted: list[Json] = []
    deleted: list[str] = []
    account = rotating_account(records, posted, deleted)
    # no log at hand revokes `bot`, and the log of the user's second org does not verify
    held = v.LogBuilder()
    held.genesis()
    held.agent_add("alice", "bot", "alice", 1)

    def org_log(org: str) -> VerifiedLog:
        if org != v.ORG:
            raise LogUnverifiable("hub_refused", reason="log_chain")
        return verified(held)

    account.me = lambda: {"orgs": [{"org_id": v.ORG}, {"org_id": v.ORG_B}]}  # type: ignore[method-assign]
    account.org_log = org_log  # type: ignore[method-assign]
    split = account.cred_split()
    assert (set(split.kept), split.beyond, split.unjudged) == ({1}, set(), {7})
    # the rotation waits for every log: nothing is deleted, re-signed or sealed under a new epoch above 7
    with pytest.raises(PlatformError) as waiting:
        credkey.rotate_credentials(account, force=True)
    assert waiting.value.fields.get("reason") == "cred_epoch_unjudged"
    monkeypatch.setattr(credkey, "_owed", lambda *_args: True)
    waits = credkey.rotate_if_owed(account)
    assert (waits["status"], waits["reason"]) == ("not_owed", "cred_epoch_unjudged")
    # also without a record under it
    del records["personal_rules"]
    assert credkey.rotate_if_owed(account)["reason"] == "cred_epoch_unjudged"
    assert (posted, deleted) == ([], [])


def test_an_epoch_below_an_unjudged_one_is_unjudged_too() -> None:
    records = {"personal_rules": former_record("personal_rules", {"text": "dummy rules"}, 5, 900)}
    posted: list[Json] = []
    deleted: list[str] = []
    account = rotating_account(records, posted, deleted, former_epoch=5)
    # `bot5` superseded `bot` (which wrapped epoch 5); no log at hand revokes `bot5`, which wrapped epoch 7
    held = v.LogBuilder()
    held.genesis()
    held.agent_add("alice", "bot", "alice", 1)
    held.agent_add("alice", "bot5", "alice", 2)
    account.call("GET", "/v1/wraps")["wraps"].append({**cred_wrap("bot5", 7), "created_at": "2026-12-04T10:00:00.000Z"})

    def org_log(org: str) -> VerifiedLog:
        if org != v.ORG:
            raise LogUnverifiable("hub_refused", reason="log_chain")
        return verified(held)

    account.org_log = org_log  # type: ignore[method-assign]
    # with every log at hand `bot5` is active: the bound is 7 and epoch 5 opens
    account.me = lambda: {"orgs": [{"org_id": v.ORG}]}  # type: ignore[method-assign]
    split = account.cred_split()
    assert (set(split.kept), split.beyond, split.unjudged) == ({1, 5, 7}, set(), set())
    # while the second org's log is missing, epoch 5 below the unjudged 7 is unjudged as well, never beyond
    account.me = lambda: {"orgs": [{"org_id": v.ORG}, {"org_id": v.ORG_B}]}  # type: ignore[method-assign]
    account.refresh_wraps()
    split = account.cred_split()
    assert (set(split.kept), split.beyond, split.unjudged) == ({1}, set(), {5, 7})
    # the rotation waits: nothing is deleted or re-signed
    with pytest.raises(PlatformError) as waiting:
        credkey.rotate_credentials(account, force=True)
    assert waiting.value.fields.get("reason") == "cred_epoch_unjudged"
    assert (posted, deleted) == ([], [])


def other_key_wrap(wrapper: str, epoch: int, key: bytes, recipient: str) -> Json:
    """A wrap of alice's `CK` epoch made by `wrapper` with `key` instead of the epoch's fixed key."""
    to = v.pid(recipient)
    sealed = wrap_key(
        v.identity(recipient).kem_public(), scope="cred", scope_id=ALICE, epoch=epoch, recipient=to, key=key
    )
    signature = sign_wrap(v.identity(wrapper).sig, scope="cred", scope_id=ALICE, epoch=epoch, recipient=to, wrap=sealed)
    return {
        "scope": "cred",
        "scope_id": ALICE,
        "epoch": epoch,
        "recipient_id": v.pid(recipient),
        "wrap": sealed,
        "sig": signature,
        "wrapped_by": v.pid(wrapper),
    }


def test_the_key_of_an_epoch_comes_from_its_most_trusted_wrap() -> None:
    log = v.LogBuilder()
    log.genesis()
    log.agent_add("alice", "bot", "alice", 1)
    log.agent_add("alice", "bot5", "alice", 2)  # `bot5` superseded `bot`
    account = Account(
        home=None,  # type: ignore[arg-type]
        state={"user_id": ALICE, "agent_id": v.pid("bot5")},
        agent=v.identity("bot5"),
        identity=v.identity("alice"),
        client=None,  # type: ignore[arg-type]
        user_pub=v.pub("alice"),
    )
    account._logs = {v.ORG: verified(log)}
    account.me = lambda: {"orgs": [{"org_id": v.ORG}]}  # type: ignore[method-assign]
    other = bytes(range(32))
    account._wraps = [
        cred_wrap("alice", 2, recipient="alice"),
        other_key_wrap("bot", 2, other, "alice"),  # listed after the user's wrap of the same epoch
        other_key_wrap("bot", 1, other, "alice"),  # listed before the active agent's wrap of the same epoch
        cred_wrap("bot5", 1, recipient="alice"),
    ]
    assert account.mode == "user"
    assert account.cred_epochs() == {
        1: (v.scope_key("cred", ALICE, 1), False),
        2: (v.scope_key("cred", ALICE, 2), True),
    }
    assert account.cred_key() == (2, v.scope_key("cred", ALICE, 2))


def test_former_agents_are_read_once_from_the_verified_logs() -> None:
    founded = v.LogBuilder()
    founded.genesis()
    founded.agent_add("alice", "bot", "alice", 1)
    founded.agent_add("alice", "bot6", "alice", 2)
    account = own_account("bot6", {v.ORG: verified(founded)})
    listed: list[int] = []

    def me() -> Json:
        listed.append(1)
        return {"orgs": [{"org_id": v.ORG}, {}]}

    account.me = me  # type: ignore[method-assign]
    assert account.former_agents() == {v.pid("bot"): v.identity("bot").sig_public()}
    assert account.former_agents() == {v.pid("bot"): v.identity("bot").sig_public()}
    assert listed == [1]
    assert account.author_key(v.pid("bot")) == v.identity("bot").sig_public()

    def unreachable() -> Json:
        raise PlatformError("hub_unreachable")

    account._former = None
    account.me = unreachable  # type: ignore[method-assign]
    assert account.former_agents() == {}
