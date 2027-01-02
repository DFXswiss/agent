"""U-TOOL-session-orchestrator (ADR-5003, row A3 of ADR-4749): `session orchestrator`, the agent's twin of the page that
makes a running session one of the user's orchestrators.

Real: the keys, the device's signature, the certificate with its chain, the sealed handover. The hub and the verified
logs are doubles. Nothing is signed when the organization is not the user's private one, or when the keys are not those
the session's certified device signed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform import delegate, sessionorchestrator
from agent_platform.errors import PlatformError
from agent_platform.state import Home
from agent_runner.crypto import agent as agent_crypto
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.ids import uuid7
from tests.platform.tool.test_alone import FakeAccount

Json = dict[str, Any]


@dataclass
class Session(FakeAccount):
    """The account of an agent with its own identity, and one session of its user's private organization."""

    session: str = field(default_factory=uuid7)
    org: str = field(default_factory=uuid7)
    wg: str = field(default_factory=uuid7)
    device: str = field(default_factory=uuid7)
    device_keys: Any = field(default_factory=agent_crypto.new_agent)
    vm: Any = field(default_factory=agent_crypto.new_agent)
    pairing_id: str = field(default_factory=uuid7)
    private: bool = True
    decertified: int | None = None
    hosted: str | None = None
    state_of: str = "open"
    sent: list[tuple[str, str, Json | None]] = field(default_factory=list)

    def view(self) -> Json:
        fp = agent_crypto.fingerprint(self.vm.kem_public(), self.vm.sig_public())
        signed = agent_crypto.orchestrator_key_text(fp, self.pairing_id, self.session)
        pairing = {
            "pairing_id": self.pairing_id,
            "pub": self.vm.public(),
            "fp": fp,
            "device_sig": agent_crypto.sign_text(self.device_keys.sig, signed),
            "state": self.state_of,
        }
        return {"session_id": self.session, "device_id": self.device, "available": True, "pairing": pairing}

    def call(self, method: str, path: str, body: Json | None = None) -> Json:
        self.sent.append((method, path, body))
        if path == f"/v1/sessions/{self.session}/orchestrator":
            return self.view()
        if path == f"/v1/sessions/{self.session}":
            return {"session": {"session_id": self.session, "wg_id": self.wg}}
        if path == "/v1/me/orchestrator":
            named = None if self.hosted is None else {"session": {"session_id": self.hosted}}
            return {"orchestrator": named}
        if method == "GET":
            return {"gen": 4}
        return {"agent_id": self.pairing_id}

    def me(self) -> Json:
        return {"orgs": [{"org_id": self.org}], "passkeys": [{}]}

    def org_log(self, org: str) -> Any:
        own = self.person.public()["sig"]
        person = SimpleNamespace(id=self.user_id, kind="user", sig=own, active=True)
        state = SimpleNamespace(
            private=self.private, founder=own, principals={self.user_id: person}, workgroups={self.wg: None}
        )
        return SimpleNamespace(state=state)

    def platform(self) -> Any:
        found = SimpleNamespace(sig=self.device_keys.public()["sig"], decertified_seq=self.decertified)
        return SimpleNamespace(devices={self.device: 3}, certification=lambda _seq: found)

    def posts(self) -> list[tuple[str, Json]]:
        return [(path, body or {}) for method, path, body in self.sent if method == "POST"]


@pytest.fixture
def account(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Session:
    monkeypatch.setattr(delegate, "_batch", lambda _account, org, add: {"org": org, "add": add})
    home = Home.from_env({"AGENT_PLATFORM_HOME": str(tmp_path / "home"), "AGENT_PLATFORM_SECURITY": "/nonexistent"})
    made = Session(home, identity=None)
    version = agent_crypto.CERT_VERSION_ACCESS
    made.cert = agent_crypto.sign_cert(
        made.person.sig, made.agent_id, made.agent.public(), made.user_id, 1, version=version, access="full"
    )
    made.state = {"gen": 1}
    return made


def make(account: Session) -> Json:
    return sessionorchestrator.make(account, account.session)  # type: ignore[arg-type]


@pytest.mark.parametrize("hosted", [False, True])
def test_the_agent_confirms_and_hands_over_with_its_own_key(account: Session, hosted: bool) -> None:
    """The certificate names the limits of a session, and full access for the user's hosted orchestrator alone; the
    handover opens with the session's key and carries this agent's signature."""
    account.hosted = account.session if hosted else uuid7()
    done = make(account)
    access = "full" if hosted else "session"
    assert (done["agent_id"], done["confirmed_by"], done["access"]) == (account.pairing_id, account.agent_id, access)
    asked, (_path, confirmed), (handover_path, handed) = account.posts()
    assert asked == (f"/v1/sessions/{account.session}/orchestrator", {})
    [batch] = confirmed["batches"]
    chain = batch["add"]["chain"]
    assert [link["id"] for link in chain] == [account.agent_id]
    proven = {"agent_id": account.pairing_id, "pub": account.vm.public(), "user_id": account.user_id, "gen": 4}
    person = account.person.sig_public()
    assert agent_crypto.chained_access(person, confirmed["cert"], chain, **proven) == access
    assert batch["add"]["access"] == access
    assert handover_path == f"/v1/agent-pairings/{account.pairing_id}/orchestrator-handover"
    text = agent_crypto.orchestrator_handover_text(handed["ct"], account.pairing_id, account.session)
    agent_crypto.verify_text(account.agent.sig_public(), handed["sig"], text)
    secret, _root = agent_crypto.open_handover(account.vm.kem, account.pairing_id, account.user_id, handed["ct"])
    claim = agent_crypto.claim(secret, account.pairing_id, account.user_id)
    assert confirmed["claim_hash"] == b64u_encode(agent_crypto.claim_hash(claim))


def test_the_agent_of_an_account_without_a_passkey_signs_with_the_identity_it_holds(account: Session) -> None:
    """As the page does; the session's agent gets an identity of its own and never the account's."""
    account.identity = account.person
    done = make(account)
    assert (done["agent_id"], done["access"]) == (account.pairing_id, "session")
    _asked, (_path, confirmed), (_handover, handed) = account.posts()
    assert "bundle_ct" not in confirmed
    [batch] = confirmed["batches"]
    assert (batch["add"]["access"], "chain" in batch["add"]) == ("session", False)
    person, user = account.person.sig_public(), account.user_id
    proven = {"agent_id": account.pairing_id, "pub": account.vm.public(), "user_id": user, "gen": 4}
    assert agent_crypto.cert_access(person, confirmed["cert"], **proven) == "session"
    text = agent_crypto.orchestrator_handover_text(handed["ct"], account.pairing_id, account.session)
    agent_crypto.verify_text(person, handed["sig"], text)


def test_a_session_that_is_one_already_changes_nothing(account: Session) -> None:
    account.state_of = "active"
    assert make(account)["changed"] is False
    assert len(account.posts()) == 1


def refused(account: Session) -> tuple[str, Any]:
    with pytest.raises(PlatformError) as caught:
        make(account)
    return caught.value.code, caught.value.fields.get("reason")


@pytest.mark.parametrize("attack", ["other_keys", "other_device", "decertified", "other_session", "not_private"])
def test_nothing_is_signed_for_keys_the_sessions_device_did_not_sign(
    account: Session, attack: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub shows keys of its own, or a session that is not the user's alone."""
    view = account.view()
    if attack == "other_keys":
        view["pairing"]["pub"] = agent_crypto.new_agent().public()
    elif attack == "other_device":
        account.device_keys = agent_crypto.new_agent()
    elif attack == "decertified":
        account.decertified = 7
    elif attack == "other_session":
        text = agent_crypto.orchestrator_key_text(view["pairing"]["fp"], account.pairing_id, uuid7())
        view["pairing"]["device_sig"] = agent_crypto.sign_text(account.device_keys.sig, text)
    else:
        account.private = False
    monkeypatch.setattr(account, "view", lambda: view)
    expected = ("hub_refused", "not_private") if attack == "not_private" else ("pairing_failed", "pairing_mismatch")
    assert refused(account) == expected
    assert len(account.posts()) == 1  # the request for keys alone


def test_an_agent_that_proves_no_full_access_asks_for_nothing(account: Session) -> None:
    account.cert = agent_crypto.sign_cert(
        account.person.sig, account.agent_id, account.agent.public(), account.user_id, 1
    )
    assert refused(account) == ("not_own_account", "access_unproven")
    assert account.sent == []
