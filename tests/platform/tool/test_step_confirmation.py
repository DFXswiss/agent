"""The agent tool and the person's step confirmation (ADR-1750 gap G1): a `403 confirmation_required` names the next
step and the confirmation, the tool waits for the person's decision and repeats exactly the same request once, a
declined step names its reason, and the steps the hub takes of an agent with full access (ADR-5003) run in a session."""

from __future__ import annotations

import hashlib
from typing import Any
from uuid import UUID

import pytest

from agent_hub.stepconfirm.agent import ask_of
from agent_platform import hub, relay, revoke, security
from agent_platform.errors import PlatformError
from agent_runner.crypto import agent as agent_format
from agent_runner.crypto.encoding import b64u_encode

IDENT = "0193d5c4-8f00-7000-8000-000000000001"
EXPIRES = "2026-12-19T17:05:00.000Z"


def required() -> PlatformError:
    return hub.refused("confirmation_required", 403, None, {"confirmation_id": IDENT, "expires_at": EXPIRES})


def test_a_confirmation_required_names_the_confirmation_and_the_next_step() -> None:
    error = required()
    assert error.fields == {
        "hub_error": "confirmation_required",
        "status": 403,
        "reason": "confirmation_required",
        "confirmation_id": IDENT,
        "expires_at": EXPIRES,
    }
    assert "Confirmations" in str(error.to_json()["next"])
    odd = hub.refused("confirmation_required", 403, None, {"confirmation_id": "x", "expires_at": "soon"})
    assert "confirmation_id" not in odd.fields
    assert "expires_at" not in odd.fields
    declined = hub.refused("forbidden", 403, None, {"reason": "confirmation_declined"})
    assert declined.fields["reason"] == "confirmation_declined"
    assert "declined" in str(declined.to_json()["next"])


class Fake:
    """`AgentClient` with its sends replaced: the step, then the list of open confirmations."""

    def __init__(self, answers: list[Any]) -> None:
        self.client = hub.AgentClient.__new__(hub.AgentClient)
        self.client.wait_rate = True
        self.client.wait_confirmation = True
        self.sent: list[tuple[str, str, object]] = []
        self.answers = answers

        def send(method: str, path: str, body: object | None) -> dict[str, Any]:
            self.sent.append((method, path, body))
            answer = self.answers.pop(0)
            if isinstance(answer, PlatformError):
                raise answer
            return dict(answer)

        self.client._call_rate = send  # type: ignore[method-assign]


def test_the_tool_waits_for_the_decision_and_repeats_the_same_body(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("agent_platform.hub.time.sleep", lambda _seconds: None)
    open_one = {"confirmations": [{"confirmation_id": IDENT}], "cut": False}
    fake = Fake([required(), open_one, {"confirmations": [], "cut": False}, {"rotated": True}])
    body = {"epoch": 2, "wraps": ["random"]}
    assert fake.client.call("POST", "/v1/me/credentials/rotate", body) == {"rotated": True}
    assert fake.sent == [
        ("POST", "/v1/me/credentials/rotate", body),
        ("GET", hub.CONFIRMATIONS, None),
        ("GET", hub.CONFIRMATIONS, None),
        ("POST", "/v1/me/credentials/rotate", body),
    ]


def test_without_waiting_the_refusal_is_the_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("agent_platform.hub.time.sleep", lambda _seconds: None)
    fake = Fake([required()])
    fake.client.wait_confirmation = False
    with pytest.raises(PlatformError) as caught:
        fake.client.call("DELETE", "/v1/passkeys/AAAA")
    assert caught.value.fields["reason"] == "confirmation_required"
    assert len(fake.sent) == 1


def test_a_wait_that_runs_out_ends_in_the_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("agent_platform.hub.time.sleep", lambda _seconds: None)
    monkeypatch.setattr(hub, "CONFIRM_WAIT_MAX_S", 2 * hub.CONFIRM_POLL_S)
    open_one = {"confirmations": [{"confirmation_id": IDENT}], "cut": False}
    fake = Fake([required(), open_one, open_one])
    with pytest.raises(PlatformError):
        fake.client.call("DELETE", "/v1/passkeys/AAAA")
    assert len(fake.sent) == 3


def test_an_answer_without_a_list_ends_the_wait_in_the_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    """A list answer of another shape is no decision: the tool stops waiting and repeats nothing."""
    monkeypatch.setattr("agent_platform.hub.time.sleep", lambda _seconds: None)
    fake = Fake([required(), {"confirmations": "none"}])
    with pytest.raises(PlatformError) as caught:
        fake.client.call("DELETE", "/v1/passkeys/AAAA")
    assert caught.value.fields["reason"] == "confirmation_required"
    assert fake.sent == [("DELETE", "/v1/passkeys/AAAA", None), ("GET", hub.CONFIRMATIONS, None)]


class Account:
    """The signed account of the commands: each call answered from `answers` by `METHOD path`, and recorded."""

    def __init__(self, answers: dict[str, dict[str, Any]]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, str, object]] = []

    def call(self, method: str, path: str, body: object | None = None) -> dict[str, Any]:
        self.calls.append((method, path, body))
        return self.answers[f"{method} {path}"]


ROW = {
    "confirmation_id": IDENT,
    "agent_id": "0193d5c4-8f00-7000-8000-000000000002",
    "method": "DELETE",
    "route": "/v1/me/agents/{agent_id}",
    "target": "/v1/me/agents/0193d5c4-8f00-7000-8000-000000000003",
    "created_at": "2026-12-19T17:00:00.000Z",
    "expires_at": EXPIRES,
    "fields": {"allow": True},
    "request_sha256": "never shown",
}


def test_confirmations_list_names_the_open_confirmations_of_the_person() -> None:
    """`confirmations list` reads `GET /v1/me/step-confirmations`, keeps each row's own fields and leaves out a row
    without an ID; the person confirms in the web client, so the tool lists and declines only."""
    account = Account({"GET /v1/me/step-confirmations": {"confirmations": [ROW, {"confirmation_id": 7}], "cut": True}})
    listed = security.confirmations_list(account)  # type: ignore[arg-type]
    expected = {key: ROW[key] for key in security.CONFIRMATION_FIELDS}
    assert listed == {"confirmations": [expected], "cut": True}
    assert security._confirmations_list(account, None, None) == listed  # type: ignore[arg-type]
    assert account.calls == [("GET", "/v1/me/step-confirmations", None)] * 2


def test_confirmations_decline_declines_one_confirmation() -> None:
    path = f"/v1/me/step-confirmations/{IDENT}/decline"
    account = Account({f"POST {path}": {"outcome": "declined"}})
    assert security.confirmations_decline(account, IDENT) == {"declined": IDENT, "outcome": "declined"}  # type: ignore[arg-type]
    args = type("Args", (), {"id": IDENT})()
    assert security._confirmations_decline(account, args, None) == {"declined": IDENT, "outcome": "declined"}  # type: ignore[arg-type]
    assert account.calls == [("POST", path, {})] * 2


class Home:
    def __init__(self) -> None:
        self.revoked: list[object] = []

    def check_journal(self) -> None:
        return None

    def revoked_state(self, state: object, reason: str) -> None:
        self.revoked.append((state, reason))


class Revoker(Account):
    """An agent's account for `agents revoke`, with the hub's answer to the `DELETE`."""

    def __init__(self, delete: dict[str, Any] | PlatformError) -> None:
        super().__init__({})
        self.agent_id, self.mode, self.state, self.home = IDENT, "own", object(), Home()
        self.delete = delete

    def call(self, method: str, path: str, body: object | None = None) -> dict[str, Any]:
        if method == "DELETE":
            self.calls.append((method, path, body))
            if isinstance(self.delete, PlatformError):
                raise self.delete
            return self.delete
        return super().call(method, path, body)


def recorded_steps(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Records the steps of the revocation in the logs: the writes `cleanup` and `leave` (each with the credential
    rotation it owes), and the read `logs`."""
    steps: list[str] = []

    def recorder(name: str) -> Any:
        def record(*_args: object) -> list[Any]:
            steps.append(name)
            return []

        return record

    monkeypatch.setattr(revoke, "cleanup", recorder("cleanup"))
    monkeypatch.setattr(revoke, "_leave", recorder("leave"))
    monkeypatch.setattr(revoke, "_logs", recorder("logs"))
    return steps


@pytest.mark.parametrize("every", [True, False])
def test_in_a_session_the_hub_decides_the_revocation_of_itself_before_anything_is_written(
    monkeypatch: pytest.MonkeyPatch, every: bool
) -> None:
    """The `DELETE` goes first (ADR-5003): the refusal of an agent that acts as a session ends the command before any
    log write, and the hosted orchestrator is revoked without writing (its user's other clients clean up)."""
    steps = recorded_steps(monkeypatch)
    monkeypatch.setattr(relay, "relay_path", lambda: "/run/relay.sock")
    session = Revoker(hub.refused("forbidden", 403, None, {"reason": "human_only"}))
    with pytest.raises(PlatformError) as caught:
        revoke.agents_revoke(session, None if every else IDENT, every)  # type: ignore[arg-type]
    assert caught.value.fields["reason"] == "human_only"
    assert steps == ["logs"]  # read, to name what stays behind
    assert session.home.revoked == []
    hosted = Revoker({"revoked": 3})
    result = revoke.agents_revoke(hosted, None if every else IDENT, every)  # type: ignore[arg-type]
    assert steps == ["logs", "logs"]
    assert (result["this_agent_revoked"], result["cleanup"]) == (True, "other_clients")
    path = "/v1/me/agents" if every else f"/v1/me/agents/{IDENT}"
    assert hosted.calls == [("DELETE", path, None)]
    assert len(hosted.home.revoked) == 1


def test_on_a_computer_the_agent_leaves_the_organizations_before_it_is_revoked(monkeypatch: pytest.MonkeyPatch) -> None:
    steps = recorded_steps(monkeypatch)
    monkeypatch.setattr(relay, "relay_path", lambda: None)
    local = Revoker({"revoked": 1})
    assert revoke.agents_revoke(local, None, True)["this_agent_revoked"] is True  # type: ignore[arg-type]
    assert steps == ["logs", "cleanup", "leave"]
    assert local.calls == [("DELETE", "/v1/me/agents", None)]


def test_a_step_the_agent_may_prove_is_proven_and_repeated(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-5003 section 8: the client signs exactly its own request, asks nobody and sends it once more. The signature
    covers what the client computed, never what the hub's answer claims."""
    monkeypatch.setattr("agent_platform.hub.time.sleep", lambda _seconds: pytest.fail("nobody is waited for"))
    agent, user = agent_format.new_agent(), "0193d5c4-8f00-7000-8000-000000000009"
    offered = {"confirmation_id": IDENT, "expires_at": EXPIRES, "agent_proof": True}
    asked = {
        "proof_id": ROW["agent_id"],
        "act": "another_act",
        "agent": user,
        "challenge": b64u_encode(bytes(32)),
        "content": b64u_encode(bytes(32)),
        "expires": EXPIRES,
        "person": user,
        "target": "another",
    }
    fake = Fake([hub.refused("confirmation_required", 403, None, offered), asked, {"outcome": "confirmed"}, {}])
    fake.client._made = ("https://agent.test", IDENT, agent, b"")
    path = "/v1/me/approval-passkeys/AAAA"
    assert fake.client.call("DELETE", path) == {}
    assert [(method, where) for method, where, _body in fake.sent] == [
        ("DELETE", path),
        ("POST", f"/v1/agent/step-confirmations/{IDENT}/proof"),
        ("POST", f"/v1/me/step-confirmations/{IDENT}/confirm"),
        ("DELETE", path),
    ]
    sent: Any = fake.sent[2][2]
    ask = ask_of(UUID(IDENT), "DELETE", path, hashlib.sha256(b"").digest())
    text = agent_format.act_text(
        act=ask.act,
        agent_id=IDENT,
        challenge=bytes(32),
        content=ask.content,
        expires=EXPIRES,
        person=user,
        target=ask.target,
    )
    agent_format.verify_text(agent.sig_public(), sent["proof"]["signature"], text)
    assert sent["proof"]["proof_id"] == ROW["agent_id"]


def test_an_odd_challenge_signs_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    offered = {"confirmation_id": IDENT, "expires_at": EXPIRES, "agent_proof": True}
    fake = Fake([hub.refused("confirmation_required", 403, None, offered), {"challenge": "short"}])
    fake.client._made = ("https://agent.test", IDENT, agent_format.new_agent(), b"")
    with pytest.raises(PlatformError) as caught:
        fake.client.call("DELETE", "/v1/me/approval-passkeys/AAAA")
    assert caught.value.fields["reason"] == "response_invalid"
    assert len(fake.sent) == 2


@pytest.mark.parametrize(
    "argv",
    [
        ["passkey", "remove", "--id=AAAA"],
        ["passkey", "add-own"],
        ["recovery", "new"],
        ["agents", "revoke", "--id", IDENT],
        ["credentials", "rotate"],
        ["vault", "confirm", "--id", IDENT],
        ["mailbox", "write", "--id", IDENT],
        ["org", "catch-up", "--org", IDENT, "--trust"],
        ["confirmations", "list"],
        ["confirmations", "decline", "--id", IDENT],
    ],
)
def test_the_steps_the_hub_decides_run_in_a_session(argv: list[str]) -> None:
    assert relay.refused_in_session(argv) is False


@pytest.mark.parametrize("argv", [["passkey", "add"], ["vnc", "--task", IDENT]])
def test_the_rest_of_g1_stays_refused_in_a_session(argv: list[str]) -> None:
    assert relay.refused_in_session(argv) is True
