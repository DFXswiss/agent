"""Copied from tests/platform/hub/crypto/test_central_credential.py.

U-HUB-model-credentials, the record form (ADR-1027; ADR-538 section 1): a model-access record is sealed to the
device key of every central executor and to nothing else; only such a key opens it, and nobody adds, drops or swaps
a recipient without breaking the author's signature."""

from __future__ import annotations

import json
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto import central_credential as sealed
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7

Json = dict[str, Any]
BODY = b'{"key":"secret-value"}'


def kem() -> X25519PrivateKey:
    return X25519PrivateKey.generate()


def pub(key: X25519PrivateKey) -> bytes:
    return key.public_key().public_bytes_raw()


def seal(recipients: dict[str, bytes], signer: Ed25519PrivateKey, *, kind: str = sealed.OPENAI_API_KEY) -> Json:
    return sealed.seal(
        id=uuid7(),
        owner=uuid7(),
        kind=kind,
        version=1,
        author=uuid7(),
        ts="2026-12-12T10:00:00.000Z",
        recipients=recipients,
        body=BODY,
        signer=signer,
    )


def code(work: Any) -> str:
    with pytest.raises(CryptoError) as caught:
        work()
    return caught.value.code


@pytest.mark.parametrize("kind", sorted(sealed.KINDS))
def test_every_recipient_opens_and_nobody_else(kind: str) -> None:
    signer = Ed25519PrivateKey.generate()
    first, second, stranger = kem(), kem(), kem()
    devices = sorted([uuid7(), uuid7()])
    record = seal({devices[1]: pub(second), devices[0]: pub(first)}, signer, kind=kind)
    author = signer.public_key().public_bytes_raw()
    header = sealed.verify(record, author)
    assert header["kind"] == kind
    assert sealed.recipients(header) == devices
    assert sealed.open_(record, author, device=devices[0], device_kem=first) == BODY
    assert sealed.open_(record, author, device=devices[1], device_kem=second) == BODY
    # a device that is no recipient, or the wrong key for a recipient, opens nothing
    assert code(lambda: sealed.open_(record, author, device=uuid7(), device_kem=stranger)) == "decrypt_failed"
    assert code(lambda: sealed.open_(record, author, device=devices[0], device_kem=second)) == "decrypt_failed"


def test_an_entry_is_bound_to_its_device() -> None:
    """Moving one recipient's entry to another device name fails the author's signature."""
    signer = Ed25519PrivateKey.generate()
    first = kem()
    devices = sorted([uuid7(), uuid7()])
    record = seal({devices[0]: pub(first)}, signer)
    author = signer.public_key().public_bytes_raw()
    moved = json.loads(json.dumps(record))
    moved["header"]["recipients"][0]["device"] = devices[1]
    assert code(lambda: sealed.verify(moved, author)) == "signature_invalid"


@pytest.mark.parametrize(
    "change",
    [
        {"recipients": []},
        {"recipients": "none"},
        {"recipients": [{"device": "not-a-uuid", "key": b64u_encode(bytes(80))}]},
        {"recipients": [{"device": uuid7(), "key": b64u_encode(bytes(79))}]},
        {"recipients": [{"device": uuid7()}]},
        {"kind": "anthropic_api_key"},
        {"kind": "github"},
        {"alg": "A256GCM-HKDF"},
        {"v": 2},
        {"version": 0},
        {"epoch": 1},
    ],
)
def test_a_header_out_of_form_is_refused(change: Json) -> None:
    signer = Ed25519PrivateKey.generate()
    record = seal({uuid7(): pub(kem())}, signer)
    header = {**record["header"], **change}
    assert code(lambda: sealed.check_header(header)) == "header_invalid"


def test_recipients_are_sorted_unique_and_bounded() -> None:
    key = b64u_encode(bytes(sealed.WRAPPED_KEY_BYTES))
    first, second = sorted([uuid7(), uuid7()])
    base = seal({first: pub(kem())}, Ed25519PrivateKey.generate())["header"]
    for recipients in (
        [{"device": second, "key": key}, {"device": first, "key": key}],
        [{"device": first, "key": key}, {"device": first, "key": key}],
        [{"device": uuid7(), "key": key} for _ in range(sealed.MAX_RECIPIENTS + 1)],
    ):
        assert code(lambda found=recipients: sealed.check_header({**base, "recipients": found})) == "header_invalid"
    most = sorted(uuid7() for _ in range(sealed.MAX_RECIPIENTS))
    sealed.check_header({**base, "recipients": [{"device": device, "key": key} for device in most]})


def test_the_content_key_needs_its_lengths() -> None:
    assert len(sealed.content_key(bytes(32), bytes(32))) == 32
    assert code(lambda: sealed.content_key(bytes(31), bytes(32))) == "header_invalid"
    assert code(lambda: sealed.content_key(bytes(32), bytes(31))) == "header_invalid"


def test_a_foreign_signature_or_a_changed_ct_is_refused() -> None:
    signer = Ed25519PrivateKey.generate()
    record = seal({uuid7(): pub(kem())}, signer)
    other = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    assert code(lambda: sealed.verify(record, other)) == "signature_invalid"
    assert sealed.key_info(device="d", id="i", kind="k", owner="o", version=1).endswith(
        b'{"device":"d","id":"i","kind":"k","owner":"o","version":1}'
    )
