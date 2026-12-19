"""`agent-platform release keys` (ADR-1821, `agent_platform.security.release_keys`): the registered approval keys with
the same fingerprint and allowed-signers line as the web client and the hub's reference (`agent_hub.deploy.sshsig`),
how many distinct keys count towards the two, and a strict refusal of every malformed answer."""

from __future__ import annotations

from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from agent_hub.deploy import sshsig
from agent_platform import security
from agent_platform.errors import PlatformError
from agent_runner.crypto.encoding import b64u_encode

RP = "agent.dfx.swiss"


class Stub:
    """An account whose only hub answer is `body` to `GET /v1/me/approval-passkeys`."""

    def __init__(self, body: Any) -> None:
        self.body = body
        self.calls: list[tuple[str, str]] = []

    def call(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append((method, path))
        return self.body


def _point() -> bytes:
    key = ec.generate_private_key(ec.SECP256R1()).public_key()
    return key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)


def _key(point: bytes, credential: str = "a2V5") -> dict[str, str]:
    return {"credential_id": credential, "public_key": b64u_encode(point), "created_at": "2026-12-19T10:00:00.000Z"}


def test_lists_the_keys_with_the_reference_fingerprint_and_line() -> None:
    first, second = _point(), _point()
    account = Stub({"rp_id": RP, "approval_passkeys": [_key(first), _key(second, "a2V5Mg")]})
    answer = security.release_keys(account)  # type: ignore[arg-type]
    assert account.calls == [("GET", "/v1/me/approval-passkeys")]
    assert answer["registered"] == 2
    assert answer["required"] == 2
    for key, point in zip(answer["keys"], (first, second), strict=True):
        assert key["fingerprint"] == sshsig.fingerprint(sshsig.sk_key_blob(point, RP))
        assert key["line"] == sshsig.allowed_signers_line(point, RP)
    assert answer["keys"][0]["credential_id"] == "a2V5"


def test_counts_distinct_keys_up_to_two() -> None:
    point = _point()
    assert security.release_keys(Stub({"rp_id": RP, "approval_passkeys": []}))["registered"] == 0  # type: ignore[arg-type]
    same = Stub({"rp_id": RP, "approval_passkeys": [_key(point), _key(point, "b3RoZXI")]})
    assert security.release_keys(same)["registered"] == 1  # type: ignore[arg-type]
    three = Stub({"rp_id": RP, "approval_passkeys": [_key(_point(), f"a2V5{n}") for n in ("MQ", "Mg", "Mw")]})
    assert security.release_keys(three)["registered"] == 2  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "body",
    [
        None,
        [],
        {"rp_id": RP},
        {"rp_id": RP, "approval_passkeys": [], "extra": 1},
        {"rp_id": "", "approval_passkeys": []},
        {"rp_id": "agent dfx", "approval_passkeys": []},
        {"rp_id": 7, "approval_passkeys": []},
        {"rp_id": RP, "approval_passkeys": "none"},
        {"rp_id": RP, "approval_passkeys": [None]},
        {"rp_id": RP, "approval_passkeys": [{**_key(b"\x04" + bytes(64)), "name": "mine"}]},
        {"rp_id": RP, "approval_passkeys": [_key(b"\x04" + bytes(63))]},
        {"rp_id": RP, "approval_passkeys": [_key(b"\x02" + bytes(64))]},
        {"rp_id": RP, "approval_passkeys": [_key(b"\x04" + bytes(64), "")]},
        {"rp_id": RP, "approval_passkeys": [_key(b"\x04" + bytes(64), "not b64u!")]},
        {"rp_id": RP, "approval_passkeys": [{**_key(b"\x04" + bytes(64)), "created_at": 7}]},
        {"rp_id": RP, "approval_passkeys": [{**_key(b"\x04" + bytes(64)), "public_key": 7}]},
        {"rp_id": RP, "approval_passkeys": [_key(b"\x04" + bytes(64)), _key(b"\x04" + bytes(64))]},
        {"rp_id": RP, "approval_passkeys": [_key(b"\x04" + bytes(64), f"a2V5{n:02d}") for n in range(21)]},
    ],
)
def test_refuses_a_malformed_answer(body: Any) -> None:
    with pytest.raises(PlatformError):
        security.release_keys(Stub(body))  # type: ignore[arg-type]
