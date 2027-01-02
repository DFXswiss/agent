"""U-TOOL-standby (ADR-5003 section 8, row A6 of ADR-4749): the recovery code an agent draws for itself, without its
user, a browser or a passkey.

Real: the derivation of the standby agent from the code, its proof of possession, the certificate with its chain and the
claim. The hub is a double; `realhub/test_alone.py` takes the code to another computer against the real hub.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from agent_platform import security, standby
from agent_platform.errors import PlatformError
from agent_platform.pairing import Handover, Pairing
from agent_platform.refusals import running
from agent_platform.state import Home
from agent_runner.crypto import agent as agent_crypto
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7, uuid7
from agent_runner.crypto.recovery import parse_recovery_code, recovery_id
from tests.platform.tool.test_alone import HUB_KEY, ORIGIN, ROOT, FakeAccount

Json = dict[str, Any]


@dataclass
class Own(FakeAccount):
    """The account of an agent with its own identity; `sent` is every write, `refused` the paths the hub refuses."""

    sent: list[tuple[str, Json]] = field(default_factory=list)
    refused: dict[str, PlatformError] = field(default_factory=dict)

    def call(self, method: str, path: str, body: Json | None = None) -> Json:
        if method == "GET":
            return {"gen": 4}
        self.sent.append((path, body or {}))
        if path in self.refused:
            raise self.refused[path]
        return {"agent_id": (body or {}).get("pairing_id")}


@pytest.fixture
def home(tmp_path: Any) -> Home:
    return Home.from_env({"AGENT_PLATFORM_HOME": str(tmp_path / "home"), "AGENT_PLATFORM_SECURITY": "/nonexistent"})


def own(home: Home, *, access: str | None = "full", passkeys: int = 1) -> Own:
    made = Own(home, identity=None, passkeys=[{"credential_id": "x"}] * passkeys)
    version = agent_crypto.CERT_VERSION if access is None else agent_crypto.CERT_VERSION_ACCESS
    made.cert = agent_crypto.sign_cert(
        made.person.sig, made.agent_id, made.agent.public(), made.user_id, 1, version=version, access=access
    )
    made.state = {"gen": 1, "label": {"name": "Claude Code", "host": "mac"}}
    return made


def test_a_code_always_gives_the_same_agent_and_another_code_another_one() -> None:
    first, again, other = (standby.derive(code) for code in (bytes(16), bytes(16), bytes(15) + b"\x01"))
    assert (first.agent_id, first.agent.public(), first.secret) == (again.agent_id, again.agent.public(), again.secret)
    assert is_uuid7(first.agent_id)
    assert first.agent_id != other.agent_id
    assert first.agent.public() != other.agent.public()
    assert first.secret != other.secret
    # neither the ID the hub sees nor a key is the ID of a person's code
    assert recovery_id(bytes(16)) not in (first.agent_id, *first.agent.public().values(), b64u_encode(first.secret))
    with pytest.raises(CryptoError):
        standby.derive(bytes(15))


@pytest.mark.parametrize("passkeys", [0, 1])
def test_the_agent_draws_a_code_that_works_at_once(home: Home, passkeys: int) -> None:
    """With a passkey and without one. The hub gets what lets the standby agent in, signed with the agent's own key, and
    never the code or the secret behind it."""
    account = own(home, passkeys=passkeys)
    made = security.recovery_new(account)  # type: ignore[arg-type]
    assert (made["created"], made["secret_fields"], made["confirmed_by"]) == (True, ["recovery_code"], account.agent_id)
    found = standby.derive(parse_recovery_code(made["recovery_code"]))
    assert made["standby_agent_id"] == found.agent_id
    (path, opened), (confirm_path, confirmed), *ordered = account.sent
    assert (path, opened["pairing_id"], opened["pub"]) == (
        "/v1/agent-pairings",
        found.agent_id,
        found.agent.public(),
    )
    assert opened["pop"] == agent_crypto.sign_pop(found.agent, found.agent_id)
    assert (confirm_path, "handover_ct" in confirmed, "bundle_ct" in confirmed) == ("/v1/me/agents", False, False)
    claim = agent_crypto.claim(found.secret, found.agent_id, account.user_id)
    assert confirmed["claim"] == b64u_encode(claim)
    assert confirmed["claim_hash"] == b64u_encode(agent_crypto.claim_hash(claim))
    anchor = agent_crypto.open_user(
        found.agent.kem, found.secret, found.agent_id, account.user_id, confirmed["user_ct"]
    )
    chain = account.confirming_chain()  # type: ignore[misc]
    access = agent_crypto.chained_access(
        b64u_decode(anchor["sig"], 32),
        confirmed["cert"],
        chain,
        agent_id=found.agent_id,
        pub=found.agent.public(),
        user_id=account.user_id,
        gen=4,
    )
    assert access == "full"
    # the user's own code is another one: ordered where the user has a web client, and nothing waits for it
    assert ordered == ([("/v1/me/recovery/begin", {})] if passkeys else [])
    assert made.get("ordered") == (True if passkeys else None)
    for secret in (made["recovery_code"], b64u_encode(found.secret)):
        assert secret not in str(account.sent)


def test_a_refused_order_keeps_the_code_that_was_made(home: Home) -> None:
    account = own(home)
    account.refused["/v1/me/recovery/begin"] = PlatformError("hub_refused", hub_error="unavailable", status=503)
    with running() as ledger:
        made = security.recovery_new(account)  # type: ignore[arg-type]
    assert (made["ordered"], made["created"], bool(made["recovery_code"])) == (False, True, True)
    assert [item["step"] for item in ledger.refused] == ["order"]


def test_a_refused_standby_agent_shows_no_code(home: Home) -> None:
    account = own(home)
    account.refused["/v1/me/agents"] = PlatformError("hub_refused", hub_error="forbidden", status=403)
    with pytest.raises(PlatformError) as refused:
        security.recovery_new(account)  # type: ignore[arg-type]
    assert refused.value.fields["hub_error"] == "forbidden"


@pytest.mark.parametrize("access", [None, "session"])
def test_an_agent_that_proves_no_full_access_makes_no_agent(home: Home, access: str | None) -> None:
    """An agent of a session, or one of before certificates named a kind, can only order the user's own code."""
    account = own(home, access=access)
    made = security.recovery_new(account)  # type: ignore[arg-type]
    assert (made["created"], made["ordered"], "recovery_code" in made) == (False, True, False)
    assert [path for path, _body in account.sent] == ["/v1/me/recovery/begin"]


class Client:
    """The client of the standby agent: the hub's answer to its first signed request."""

    def __init__(self, answer: Json | PlatformError) -> None:
        self.answer, self.closed = answer, False

    def call(self, method: str, path: str, body: object = None) -> Json:
        assert (method, path) == ("GET", "/v1/agent/me")
        if isinstance(self.answer, PlatformError):
            raise self.answer
        return self.answer

    def close(self) -> None:
        self.closed = True


def take(home: Home, code: bytes) -> Json:
    return standby.take(home, ORIGIN, HUB_KEY, ROOT, code, "Bot", "box", None)


def test_the_code_makes_this_computer_the_standby_agent(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    user, client, seen = uuid7(), Client({}), []
    client.answer = {"user_id": user}

    def complete(self: Pairing, _client: object, handover: Handover) -> Json:
        seen.append((self.pairing_id, self.agent.public(), handover))
        return {"agent_id": self.pairing_id}

    monkeypatch.setattr(Pairing, "client", lambda self: client)
    monkeypatch.setattr(Pairing, "complete", complete)
    found = standby.derive(bytes(16))
    assert take(home, bytes(16)) == {"agent_id": found.agent_id}
    assert seen == [(found.agent_id, found.agent.public(), Handover(found.secret, ROOT, user))]
    assert client.closed


@pytest.mark.parametrize(
    ("answer", "code", "reason"),
    [
        (PlatformError("not_paired", hub_error="key_unknown"), "invalid_argument", "recovery_code_unknown"),
        (PlatformError("agent_revoked"), "invalid_argument", "recovery_code_unknown"),
        (
            PlatformError("hub_refused", reason="response_unsigned", claimed="key_unknown"),
            "invalid_argument",
            "recovery_code_unknown",
        ),
        (PlatformError("hub_refused", reason="response_unsigned"), "hub_refused", "response_unsigned"),
        (PlatformError("hub_unreachable"), "hub_unreachable", None),
        ({"user_id": "nobody"}, "hub_refused", "response_invalid"),
    ],
)
def test_an_unknown_or_ended_code_takes_nothing(
    home: Home, monkeypatch: pytest.MonkeyPatch, answer: Any, code: str, reason: str | None
) -> None:
    client = Client(answer)
    monkeypatch.setattr(Pairing, "client", lambda self: client)
    with pytest.raises(PlatformError) as refused:
        take(home, bytes(16))
    assert (refused.value.code, refused.value.fields.get("reason")) == (code, reason)
    assert client.closed
    assert not home.state_file.exists()
