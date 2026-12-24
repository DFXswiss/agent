"""`agent-platform release keys` (ADR-1821, `agent_platform.security.release_keys`) as its user runs it, through the
tool and its signed requests against the hub double: the registered approval keys with the same fingerprint and
allowed-signers line as the web client and the hub's reference (`agent_hub.deploy.sshsig`), how many distinct keys
count towards the one a release needs, a strict refusal of every malformed answer, and a refusal of the hub."""

from __future__ import annotations

from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from agent_hub.deploy import sshsig
from agent_runner.crypto.encoding import b64u_encode

from .conftest import Tool
from .hubfake import HubFake, User

RP = "agent.dfx.swiss"


def _point() -> bytes:
    key = ec.generate_private_key(ec.SECP256R1()).public_key()
    return key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)


def _key(point: bytes, credential: str = "a2V5") -> dict[str, str]:
    return {"credential_id": credential, "public_key": b64u_encode(point), "created_at": "2026-12-19T10:00:00.000Z"}


def _answer(hub: HubFake, status: int, body: Any) -> None:
    hub.override("r_approval_passkeys", lambda request, _body: (status, body))


def test_lists_the_keys_with_the_reference_fingerprint_and_line(tool: Tool, hub: HubFake, account: User) -> None:
    code, empty = tool.run("release", "keys")
    assert code == 0, empty
    assert (empty["keys"], empty["registered"], empty["required"]) == ([], 0, 1)
    first, second = _point(), _point()
    hub.approval_keys = {account.id: [_key(first), _key(second, "a2V5Mg")]}
    code, listed = tool.run("release", "keys")
    assert code == 0, listed
    assert listed["registered"] == 1  # one key is enough; every key is listed
    assert [key["credential_id"] for key in listed["keys"]] == ["a2V5", "a2V5Mg"]
    for key, point in zip(listed["keys"], (first, second), strict=True):
        assert key["fingerprint"] == sshsig.fingerprint(sshsig.sk_key_blob(point, RP))
        assert key["line"] == sshsig.allowed_signers_line(point, RP)


def test_counts_distinct_keys_up_to_the_one_a_release_needs(tool: Tool, hub: HubFake, account: User) -> None:
    point = _point()
    hub.approval_keys = {account.id: [_key(point), _key(point, "b3RoZXI")]}
    assert tool.run("release", "keys")[1]["registered"] == 1
    hub.approval_keys = {account.id: [_key(_point(), f"a2V5{n}") for n in ("MQ", "Mg", "Mw")]}
    assert tool.run("release", "keys")[1]["registered"] == 1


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
        {"rp_id": RP, "approval_passkeys": [{**_key(b"\x04" + bytes(64)), "created_at": "today"}]},
        {"rp_id": RP, "approval_passkeys": [{**_key(b"\x04" + bytes(64)), "created_at": "2026-12-19T10:00:00Z"}]},
        {"rp_id": RP, "approval_passkeys": [{**_key(b"\x04" + bytes(64)), "public_key": 7}]},
        {"rp_id": RP, "approval_passkeys": [_key(b"\x04" + bytes(64)), _key(b"\x04" + bytes(64))]},
        {"rp_id": RP, "approval_passkeys": [_key(b"\x04" + bytes(64), f"a2V5{n:02d}") for n in range(21)]},
    ],
)
def test_refuses_a_malformed_answer(tool: Tool, hub: HubFake, account: User, body: Any) -> None:
    _answer(hub, 200, body)
    code, refused = tool.run("release", "keys")
    assert code != 0
    assert refused["reason"] == "response_invalid"


def test_reports_a_refusal_of_the_hub(tool: Tool, hub: HubFake, account: User) -> None:
    _answer(hub, 503, {"error": "unavailable"})
    code, refused = tool.run("release", "keys")
    assert code != 0
    assert refused["hub_error"] == "unavailable"
