"""The agent tool and the person's step confirmation (ADR-1750 gap G1): a `403 confirmation_required` names the next
step and the confirmation, the tool waits for the person's decision and repeats exactly the same request once, a
declined step names its reason, and the commands of G1 whose hub route now decides run in a session."""

from __future__ import annotations

from typing import Any

import pytest

from agent_platform import hub, relay, revoke, security
from agent_platform.errors import PlatformError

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
    """An agent's account for `agents revoke`: the hub's switch and the user's passkeys, the gated `DELETE` answered or
    refused like the hub after the person's decision."""

    def __init__(self, *, switch: bool, passkeys: int, delete: dict[str, Any] | PlatformError) -> None:
        super().__init__({"GET /v1/config": {"features": {"step_confirmation": switch}}})
        self.agent_id, self.mode, self.state, self.home = IDENT, "own", object(), Home()
        self.passkeys, self.delete = passkeys, delete

    def me(self) -> dict[str, Any]:
        return {"passkeys": [{}] * self.passkeys}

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
def test_a_revocation_the_person_confirms_writes_nothing_before_the_decision(
    monkeypatch: pytest.MonkeyPatch, every: bool
) -> None:
    """With the switch on and a passkey, the gated `DELETE` goes first: a decline ends the command before any log
    write, and a confirmed one revokes without this agent writing (its other clients clean up). Before it the logs are
    only read, once: the answer names every organization whose log still holds the agent (`left`)."""
    steps = recorded_steps(monkeypatch)
    declined = Revoker(
        switch=True, passkeys=1, delete=hub.refused("forbidden", 403, None, {"reason": "confirmation_declined"})
    )
    with pytest.raises(PlatformError):
        revoke.agents_revoke(declined, None if every else IDENT, every)  # type: ignore[arg-type]
    assert steps == ["logs"]
    assert [call for call in declined.calls if call[0] not in ("GET", "DELETE")] == []
    assert declined.home.revoked == []
    steps.clear()
    confirmed = Revoker(switch=True, passkeys=1, delete={"revoked": 3})
    result = revoke.agents_revoke(confirmed, None if every else IDENT, every)  # type: ignore[arg-type]
    assert steps == ["logs"]
    assert [call for call in confirmed.calls if call[0] not in ("GET", "DELETE")] == []
    assert result["this_agent_revoked"] is True
    assert result["cleanup"] == "other_clients"
    path = "/v1/me/agents" if every else f"/v1/me/agents/{IDENT}"
    assert [call for call in confirmed.calls if call[0] == "DELETE"] == [("DELETE", path, None)]
    assert len(confirmed.home.revoked) == 1


def test_without_the_confirmation_a_session_is_refused_the_revocation_of_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the switch off, an agent in a session is refused before anything is written (the hub refuses its
    `DELETE`); outside a session the revocation keeps its order (log writes, then the `DELETE`)."""
    steps = recorded_steps(monkeypatch)
    monkeypatch.setattr(relay, "relay_path", lambda: "/run/relay.sock")
    for switch, passkeys in ((False, 1), (True, 0)):
        account = Revoker(switch=switch, passkeys=passkeys, delete={"revoked": 1})
        with pytest.raises(PlatformError) as caught:
            revoke.agents_revoke(account, None, True)  # type: ignore[arg-type]
        assert caught.value.code == "not_in_session"
        assert relay.SELF_REVOCATION in str(caught.value.to_json()["next"])
        assert steps == []
        assert not [call for call in account.calls if call[0] == "DELETE"]
    monkeypatch.setattr(relay, "relay_path", lambda: None)
    local = Revoker(switch=False, passkeys=1, delete={"revoked": 1})
    assert revoke.agents_revoke(local, None, True)["this_agent_revoked"] is True  # type: ignore[arg-type]
    assert steps == ["logs", "cleanup", "leave"]


@pytest.mark.parametrize(
    "argv",
    [
        ["passkey", "remove", "--id=AAAA"],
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


@pytest.mark.parametrize("argv", [["recovery", "new"], ["passkey", "add"], ["vnc", "--task", IDENT, "--trace", "t"]])
def test_the_rest_of_g1_stays_refused_in_a_session(argv: list[str]) -> None:
    assert relay.refused_in_session(argv) is True


def test_the_screen_of_a_task_opens_in_a_session() -> None:
    """ADR-5546: the hub decides the `vnc.open` of the hosted orchestrator, and the tool is the viewer."""
    assert relay.refused_in_session(["vnc", "--task", IDENT, "--key", "Return"]) is False
