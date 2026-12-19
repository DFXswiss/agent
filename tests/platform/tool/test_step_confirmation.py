"""The agent tool and the person's step confirmation (ADR-1750 gap G1): a `403 confirmation_required` names the next
step and the confirmation, the tool waits for the person's decision and repeats exactly the same request once, a
declined step names its reason, and the commands of G1 whose hub route now decides run in a session."""

from __future__ import annotations

from typing import Any

import pytest

from agent_platform import hub, relay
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


@pytest.mark.parametrize("argv", [["recovery", "new"], ["passkey", "add"], ["vnc", "--task", IDENT]])
def test_the_rest_of_g1_stays_refused_in_a_session(argv: list[str]) -> None:
    assert relay.refused_in_session(argv) is True
