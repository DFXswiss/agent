"""`agent-platform release keys` (ADR-1821, `agent_platform.security.release_keys`) as its user runs it, through the
tool and its signed requests against the hub double: the sign-in passkeys and the dedicated approval keys, each with its
kind and with the same fingerprint and allowed-signers line as the web client and the hub's reference
(`agent_hub.deploy.sshsig`), how many distinct keys count towards the one a release needs, how many sign-in passkeys
cannot approve, every page of the list, the answer of an older hub without sign-in passkeys, a strict refusal of every
malformed answer, and a refusal of the hub."""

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
POINT = b"\x04" + bytes(64)


def _point() -> bytes:
    key = ec.generate_private_key(ec.SECP256R1()).public_key()
    return key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)


def _key(point: bytes, credential: str = "a2V5") -> dict[str, str]:
    return {"credential_id": credential, "public_key": b64u_encode(point), "created_at": "2026-12-19T10:00:00.000Z"}


def _body(**changed: Any) -> dict[str, Any]:
    """A well-formed answer of the hub with `changed` in it."""
    empty: dict[str, Any] = {"approval_passkeys": [], "sign_in_passkeys": [], "sign_in_unusable": 0}
    return {"rp_id": RP, **empty, "next_after": None, **changed}


def _answer(hub: HubFake, status: int, body: Any) -> None:
    hub.override("r_approval_passkeys", lambda request, _body: (status, body))


def test_lists_the_keys_with_the_reference_fingerprint_and_line(tool: Tool, hub: HubFake, account: User) -> None:
    code, empty = tool.run("release", "keys")
    assert code == 0, empty
    assert (empty["keys"], empty["registered"], empty["required"], empty["sign_in_unusable"]) == ([], 0, 1, 0)
    first, second = _point(), _point()
    hub.approval_keys = {account.id: [_key(first), _key(second, "a2V5Mg")]}
    code, listed = tool.run("release", "keys")
    assert code == 0, listed
    assert listed["registered"] == 1  # one key is enough; every key is listed
    assert [(key["kind"], key["credential_id"]) for key in listed["keys"]] == [
        ("dedicated", "a2V5"),
        ("dedicated", "a2V5Mg"),
    ]
    for key, point in zip(listed["keys"], (first, second), strict=True):
        assert key["fingerprint"] == sshsig.fingerprint(sshsig.sk_key_blob(point, RP))
        assert key["line"] == sshsig.allowed_signers_line(point, RP)


def test_lists_the_sign_in_passkeys_first_with_their_kind(tool: Tool, hub: HubFake, account: User) -> None:
    dedicated, newest, older = _point(), _point(), _point()
    hub.approval_keys = {account.id: [_key(dedicated)]}
    hub.sign_in_keys = {account.id: [_key(newest, "c2lnbg"), _key(older, "aW4")]}
    hub.sign_in_unusable = 2
    code, listed = tool.run("release", "keys")
    assert code == 0, listed
    assert (listed["registered"], listed["required"], listed["sign_in_unusable"]) == (1, 1, 2)
    # the hub's order within each kind: the most recently used sign-in passkey first
    assert [(key["kind"], key["credential_id"]) for key in listed["keys"]] == [
        ("sign_in", "c2lnbg"),
        ("sign_in", "aW4"),
        ("dedicated", "a2V5"),
    ]
    for key, point in zip(listed["keys"], (newest, older, dedicated), strict=True):
        assert key["fingerprint"] == sshsig.fingerprint(sshsig.sk_key_blob(point, RP))
        assert key["line"] == sshsig.allowed_signers_line(point, RP)


def test_a_sign_in_passkey_alone_is_enough(tool: Tool, hub: HubFake, account: User) -> None:
    hub.sign_in_keys = {account.id: [_key(_point())]}
    listed = tool.run("release", "keys")[1]
    assert (listed["registered"], [key["kind"] for key in listed["keys"]]) == (1, ["sign_in"])


def test_counts_distinct_keys_up_to_the_one_a_release_needs(tool: Tool, hub: HubFake, account: User) -> None:
    point = _point()
    hub.approval_keys = {account.id: [_key(point), _key(point, "b3RoZXI")]}
    assert tool.run("release", "keys")[1]["registered"] == 1
    hub.approval_keys = {account.id: [_key(_point(), f"a2V5{n}") for n in ("MQ", "Mg", "Mw")]}
    assert tool.run("release", "keys")[1]["registered"] == 1


def test_reads_every_page(tool: Tool, hub: HubFake, account: User) -> None:
    signs_in = [_key(_point(), b64u_encode(bytes([1, n]))) for n in range(130)]
    dedicated = [_key(_point(), b64u_encode(bytes([2, n]))) for n in range(5)]
    served = {
        None: _body(sign_in_passkeys=signs_in[:100], sign_in_unusable=1, next_after="cGFnZTI"),
        "cGFnZTI": _body(sign_in_passkeys=signs_in[100:], approval_passkeys=dedicated, sign_in_unusable=2),
    }
    asked: list[str | None] = []

    def answer(request: Any, _body: Any) -> tuple[int, Any]:
        asked.append(request.query.get("after"))
        return 200, served[asked[-1]]

    hub.override("r_approval_passkeys", answer)
    code, listed = tool.run("release", "keys")
    assert code == 0, listed
    assert asked == [None, "cGFnZTI"]
    # an old key, which may be the allowlisted one, is listed like the newest
    assert [key["credential_id"] for key in listed["keys"]] == [key["credential_id"] for key in signs_in + dedicated]
    # each page counts the passkeys it left out itself
    assert listed["sign_in_unusable"] == 3
    # a list that never ends and a key named on two pages are refused
    served["cGFnZTI"] = _body(next_after="cGFnZTI")
    assert tool.run("release", "keys")[1]["reason"] == "response_invalid"
    served["cGFnZTI"] = _body(sign_in_passkeys=signs_in[:1])
    assert tool.run("release", "keys")[1]["reason"] == "response_invalid"


def test_an_older_hub_without_sign_in_passkeys_is_read(tool: Tool, hub: HubFake, account: User) -> None:
    _answer(hub, 200, {"rp_id": RP, "approval_passkeys": [_key(_point())]})
    code, listed = tool.run("release", "keys")
    assert code == 0, listed
    assert [key["kind"] for key in listed["keys"]] == ["dedicated"]
    assert (listed["registered"], listed["sign_in_unusable"]) == (1, 0)


def test_a_hub_that_still_sends_a_total_is_read(tool: Tool, hub: HubFake, account: User) -> None:
    _answer(hub, 200, _body(sign_in_passkeys=[_key(_point())], sign_in_unusable=1, total=1))
    code, listed = tool.run("release", "keys")
    assert code == 0, listed
    assert (len(listed["keys"]), listed["sign_in_unusable"]) == (1, 1)
    assert "total" not in listed


@pytest.mark.parametrize(
    "body",
    [
        None,
        [],
        {"rp_id": RP},
        _body(extra=1),
        {"rp_id": RP, "approval_passkeys": [], "sign_in_passkeys": []},
        {"rp_id": RP, "approval_passkeys": [], "sign_in_unusable": 0},
        {"rp_id": RP, "sign_in_passkeys": [], "sign_in_unusable": 0},
        {name: value for name, value in _body().items() if name != "next_after"},
        _body(next_after=""),
        _body(next_after=7),
        _body(next_after="not b64u!"),
        _body(rp_id=""),
        _body(rp_id="agent dfx"),
        _body(rp_id=7),
        _body(sign_in_unusable=-1),
        _body(sign_in_unusable=True),
        _body(sign_in_unusable="0"),
        _body(sign_in_unusable=None),
        # one credential is never a sign-in passkey and a dedicated one
        _body(approval_passkeys=[_key(POINT)], sign_in_passkeys=[_key(POINT)]),
    ],
)
def test_refuses_a_malformed_answer(tool: Tool, hub: HubFake, account: User, body: Any) -> None:
    _refused(tool, hub, body)


@pytest.mark.parametrize("field", ["approval_passkeys", "sign_in_passkeys"])
@pytest.mark.parametrize(
    "keys",
    [
        "none",
        None,
        [None],
        [{**_key(POINT), "name": "mine"}],
        [_key(b"\x04" + bytes(63))],
        [_key(b"\x02" + bytes(64))],
        [_key(POINT, "")],
        [_key(POINT, "not b64u!")],
        [{**_key(POINT), "created_at": 7}],
        [{**_key(POINT), "created_at": "today"}],
        [{**_key(POINT), "created_at": "2026-12-19T10:00:00Z"}],
        [{**_key(POINT), "public_key": 7}],
        [_key(POINT), _key(POINT)],
        [_key(POINT, b64u_encode(bytes([n]))) for n in range(101)],
    ],
)
def test_refuses_a_malformed_key_of_each_kind(tool: Tool, hub: HubFake, account: User, field: str, keys: Any) -> None:
    _refused(tool, hub, _body(**{field: keys}))


def _refused(tool: Tool, hub: HubFake, body: Any) -> None:
    _answer(hub, 200, body)
    code, refused = tool.run("release", "keys")
    assert code != 0
    assert refused["reason"] == "response_invalid"


def test_reports_a_refusal_of_the_hub(tool: Tool, hub: HubFake, account: User) -> None:
    _answer(hub, 503, {"error": "unavailable"})
    code, refused = tool.run("release", "keys")
    assert code != 0
    assert refused["hub_error"] == "unavailable"
