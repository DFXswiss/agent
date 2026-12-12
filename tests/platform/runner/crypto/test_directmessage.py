"""Copied from tests/platform/hub/crypto/test_directmessage.py.

The direct message format (04-crypto.md section 4.19, ADR-1050 C2): seal, verify, open and every refusal."""

from __future__ import annotations

import json
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from agent_runner.crypto import directmessage as dm
from agent_runner.crypto import hpke, signed
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.errors import CryptoError

ORG = "01930001-0000-7000-8000-000000000001"
ALICE = "01930010-0000-7000-8000-000000000010"
BOB = "01930011-0000-7000-8000-000000000011"
AGENT = "01930012-0000-7000-8000-000000000012"
EVE = "01930013-0000-7000-8000-000000000013"
MSG = "01930020-0000-7000-8000-000000000020"
TS = "2026-12-12T15:30:00.123Z"


def public(key: X25519PrivateKey) -> bytes:
    return key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def sig_public(key: Ed25519PrivateKey) -> bytes:
    return key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


KEMS = {person: X25519PrivateKey.generate() for person in (ALICE, BOB, AGENT, EVE)}
AUTHOR = Ed25519PrivateKey.generate()


def sealed(text: str = "Hello Bob\n\tline two", **changes: Any) -> dict[str, Any]:
    readers = {person: public(KEMS[person]) for person in (ALICE, BOB, AGENT)}
    arguments: dict[str, Any] = {
        "id": MSG,
        "org": ORG,
        "author": AUTHOR,
        "author_id": ALICE,
        "to": BOB,
        "reply_to": "",
        "ts": TS,
        "readers": readers,
        "text": text,
    }
    arguments.update(changes)
    return dm.seal_message(**arguments)


def code(work: Any) -> str:
    with pytest.raises(CryptoError) as caught:
        work()
    return caught.value.code


def test_every_reader_opens_and_nobody_else() -> None:
    message = sealed()
    for reader in (ALICE, BOB, AGENT):
        body = dm.open_message(KEMS[reader], reader, message, sig_public(AUTHOR))
        assert body == {"text": "Hello Bob\n\tline two", "v": 1}
    # a member without a wrap, and a reader opening with another reader's key, open nothing
    assert code(lambda: dm.open_message(KEMS[EVE], EVE, message, sig_public(AUTHOR))) == "decrypt_failed"
    assert code(lambda: dm.open_message(KEMS[EVE], BOB, message, sig_public(AUTHOR))) == "decrypt_failed"


def test_the_header_names_the_readers_sorted_and_no_text() -> None:
    message = sealed()
    header = message["header"]
    assert list(header["keys"]) == sorted([ALICE, BOB, AGENT])
    assert "Hello" not in json.dumps(message)
    assert dm.verify_message(message, sig_public(AUTHOR)) == header


def test_a_changed_header_or_another_author_fails_the_signature() -> None:
    message = sealed()
    changed = json.loads(json.dumps(message))
    del changed["header"]["keys"][AGENT]
    assert code(lambda: dm.verify_message(changed, sig_public(AUTHOR))) == "signature_invalid"
    other = sig_public(Ed25519PrivateKey.generate())
    assert code(lambda: dm.verify_message(message, other)) == "signature_invalid"


def test_fixed_inputs_seal_the_same_bytes() -> None:
    ephemerals = {person: X25519PrivateKey.from_private_bytes(bytes([n + 1]) * 32) for n, person in enumerate(KEMS)}
    fixed = (bytes(32), bytes(range(32)), bytes(12), ephemerals)
    first, second = sealed(fixed=fixed), sealed(fixed=fixed)
    assert first["ct"] == second["ct"]
    assert first["header"]["salt"] == b64u_encode(bytes(range(32)))


def test_a_reply_names_its_message() -> None:
    message = sealed(reply_to=MSG, id="01930021-0000-7000-8000-000000000021")
    assert message["header"]["reply_to"] == MSG


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"keys": []}, "header_invalid"),
        ({"keys": {ALICE: "x"}}, "header_invalid"),
        ({"keys": {"not-a-uuid": b64u_encode(bytes(80)), BOB: b64u_encode(bytes(80))}}, "header_invalid"),
        ({"keys": {ALICE: b64u_encode(bytes(79)), BOB: b64u_encode(bytes(80))}}, "header_invalid"),
        ({"keys": {f"01930010-0000-7000-8000-{n:012d}": b64u_encode(bytes(80)) for n in range(65)}}, "header_invalid"),
        ({"reply_to": "x"}, "header_invalid"),
        ({"to": "x"}, "header_invalid"),
        ({"org": ""}, "header_invalid"),
        ({"v": 2}, "header_invalid"),
        ({"alg": "other"}, "header_invalid"),
        ({"ts": "yesterday"}, "header_invalid"),
        ({"extra": 1}, "header_invalid"),
    ],
)
def test_header_refusals(change: dict[str, Any], expected: str) -> None:
    header = {**sealed()["header"], **change}
    assert code(lambda: dm.check_header(header)) == expected


@pytest.mark.parametrize("text", ["", " padded", "x" * 2001, "a" + chr(0x202E) + "b", "a\x00b", 5])
def test_the_body_text_follows_the_shared_text_rule(text: Any) -> None:
    assert code(lambda: dm.check_body({"text": text, "v": 1})) == "header_invalid"


def test_body_refusals() -> None:
    assert code(lambda: dm.check_body([])) == "header_invalid"
    assert code(lambda: dm.check_body({"text": "x"})) == "header_invalid"
    assert code(lambda: dm.check_body({"text": "x", "v": 2})) == "header_invalid"
    assert dm.check_body({"text": "x" * 2000, "v": 1}) == {"text": "x" * 2000, "v": 1}
    assert code(lambda: sealed(text=" no")) == "header_invalid"


def _sealed_body(plaintext: bytes) -> dict[str, object]:
    """A message whose ciphertext holds `plaintext` as it is (not checked as a body)."""
    key = bytes(32)
    readers = {person: public(KEMS[person]) for person in (ALICE, BOB)}
    keys = {r: dm.wrap_message_key(p, id=MSG, org=ORG, recipient=r, key=key) for r, p in sorted(readers.items())}
    header = {"v": 1, "alg": dm.ALG, "id": MSG, "org": ORG, "author": ALICE, "to": BOB, "reply_to": "", "ts": TS}
    return signed.seal(dm.FORMAT, key, {**header, "keys": keys}, plaintext, AUTHOR)


def test_a_body_that_is_no_json_or_not_utf8_is_refused() -> None:
    for plaintext in (b"not json", b"\xff\xfe"):
        message = _sealed_body(plaintext)
        assert code(lambda m=message: dm.open_message(KEMS[BOB], BOB, m, sig_public(AUTHOR))) == "header_invalid"


def test_a_wrap_of_another_length_is_refused() -> None:
    info = dm.key_info(id=MSG, org=ORG, recipient=BOB)
    wrapped = b64u_encode(hpke.seal(public(KEMS[BOB]), info, bytes(16)))
    assert code(lambda: dm.unwrap_message_key(KEMS[BOB], id=MSG, org=ORG, recipient=BOB, wrapped=wrapped)) == (
        "decrypt_failed"
    )


def test_a_wrap_for_another_message_does_not_open() -> None:
    wrapped = dm.wrap_message_key(public(KEMS[BOB]), id=MSG, org=ORG, recipient=BOB, key=bytes(32))
    other = "01930021-0000-7000-8000-000000000021"
    assert code(lambda: dm.unwrap_message_key(KEMS[BOB], id=other, org=ORG, recipient=BOB, wrapped=wrapped)) == (
        "decrypt_failed"
    )


def test_a_ciphertext_above_the_bound_is_refused() -> None:
    message = sealed()
    large = {**message, "ct": b64u_encode(bytes(dm.MAX_CT_BYTES + 1))}
    assert code(lambda: dm.verify_message(large, sig_public(AUTHOR))) == "size_exceeded"


def test_key_info_checks_its_ids() -> None:
    assert code(lambda: dm.key_info(id="x", org=ORG, recipient=BOB)) == "header_invalid"
    assert dm.key_info(id=MSG, org=ORG, recipient=BOB).startswith(b"agent.dfx.swiss/v1/dm-key\x00")
