"""Copied from tests/platform/hub/crypto/test_subaddress.py.

The address of a subscription sealed for the members of one organization (04-crypto.md section 4.4d,
`agent_hub.crypto.subaddress`): it opens only with the organization's key and exactly the organization, epoch and record
it was sealed for, every sealed text has one length whatever the address, and every malformed input is refused with the
codes of the module."""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.crypto import aead, subaddress
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError

KEY = bytes(range(32))
OTHER_KEY = bytes(range(1, 33))
ORG = "01930001-0000-7000-8000-000000000001"
OTHER_ORG = "01930001-0000-7000-8000-000000000002"
RECORD = "01930071-0000-7000-8000-000000000071"
OTHER_RECORD = "01930071-0000-7000-8000-000000000072"
NONCE = bytes(12)
VECTOR = (
    "AAAAAAAAAAAAAAAAgBhWPkTVe-MmYWjl6jJNpDF99iDGhZRim-n5ZSVHlceGdJKxyTeQOlP-gf4iLE0I_vb-F_rZ2r5kYLgRhmxA"
    "B-nv3wR28WFTxwWuJHZa2OKRGaIYC2YoKIyhif7y1_0AZ5TpBBXaEzpC9ML39cHhDwz2-Oya2vwX4Xkh5qqt3XBO2F_UhNKOEYeU"
    "IGxhM0o8yvUKf8csbnIhD9hKTY79bMWJt6zh4B7gwvOthn8VL7857MXY3uQ7kdJC3C7vgOrFfUUKy4vLmRK94KQzXSiSvQoLJFp-"
    "Rd1TBsGl_8o6FHjmDzgxctwaT-yXy0JJrlJ4zjB-6Rolu5Vd5yNz2vgvGlJDmgbgU4ntu17nyJCH-VjMGHvYfWr_rGQTbbU53OrB"
    "Pfy9RbrEavn6p9LmkzH1ho2GEWYqApB0MVw5XXK24ZVEVcntRIJxERhjmFCIg8DQ0WUnAazdXvmuEBw5khddn12Fx-oEklUO"
)
"""The fixed sealed address of 04-crypto.md section 4.4d: `team@example.com` sealed with `KEY` for `ORG`, epoch 2 and
`RECORD` under the zero nonce - the same text as in `web/tests/core/crypto/subaddress.test.ts`."""


def _seal(email: str = "team@example.com", **fields: object) -> str:
    given: dict[str, object] = {"org_id": ORG, "epoch": 2, "record_id": RECORD, "email": email, **fields}
    return subaddress.seal_address(KEY, **given)  # type: ignore[arg-type]


def _code(call: object) -> str:
    with pytest.raises(CryptoError) as raised:
        call()  # type: ignore[operator]
    return raised.value.code


def test_the_fixed_vector_is_reproduced_byte_for_byte() -> None:
    assert _seal(nonce=NONCE) == VECTOR
    assert subaddress.open_address(KEY, org_id=ORG, epoch=2, record_id=RECORD, sealed=VECTOR) == "team@example.com"


def test_an_address_opens_with_its_organization_epoch_and_record() -> None:
    sealed = _seal()
    assert subaddress.open_address(KEY, org_id=ORG, epoch=2, record_id=RECORD, sealed=sealed) == "team@example.com"


@pytest.mark.parametrize(
    "email",
    ["a@example.com", "person.name+tag@sub.example.com", f"{'x' * 64}@{'d' * 63}.example.com", '"\\@example.com'],
)
def test_every_sealed_address_has_one_length(email: str) -> None:
    sealed = _seal(email)
    assert len(sealed) == subaddress.SEALED_CHARS
    assert len(b64u_decode(sealed, subaddress.SEALED_BYTES)) == subaddress.SEALED_BYTES
    assert subaddress.open_address(KEY, org_id=ORG, epoch=2, record_id=RECORD, sealed=sealed) == email


def test_the_longest_escaped_address_fits_the_padding() -> None:
    local = '"' * 64
    domain = ".".join(["d" * 20] * 9)[: subaddress.EMAIL_MAX - 65]
    email = f"{local}@{domain.strip('.')}"
    assert subaddress.is_address(email)
    assert len(subaddress.address_text(email)) <= subaddress.PLAIN_BYTES
    assert subaddress.open_address(KEY, org_id=ORG, epoch=2, record_id=RECORD, sealed=_seal(email)) == email


@pytest.mark.parametrize(
    ("key", "org", "epoch", "record"),
    [
        (OTHER_KEY, ORG, 2, RECORD),
        (KEY, OTHER_ORG, 2, RECORD),
        (KEY, ORG, 3, RECORD),
        (KEY, ORG, 2, OTHER_RECORD),
    ],
)
def test_an_address_opens_nowhere_else(key: bytes, org: str, epoch: int, record: str) -> None:
    sealed = _seal()
    assert (
        _code(lambda: subaddress.open_address(key, org_id=org, epoch=epoch, record_id=record, sealed=sealed))
        == "decrypt_failed"
    )


@pytest.mark.parametrize("email", ["", "no-at", "a@", "@example.com", "a b@example.com", "a@exa_mple.com", 7, None])
def test_only_an_address_of_the_record_form_is_sealed(email: object) -> None:
    assert _code(lambda: _seal(email)) == "header_invalid"  # type: ignore[arg-type]


def test_the_length_of_the_text_is_checked() -> None:
    sealed = _seal()
    assert subaddress.check_sealed(sealed) == sealed
    for wrong in (sealed[:-1], sealed + "A", "=" * subaddress.SEALED_CHARS, 5):
        assert _code(lambda wrong=wrong: subaddress.check_sealed(wrong)) == "header_invalid"


def test_a_plaintext_not_in_the_sealed_form_is_refused() -> None:
    # sealed with the right key and binding, but not the canonical padded form of `seal_address`
    aad = subaddress.address_aad(ORG, 2, RECORD)
    key = subaddress.address_key(KEY)
    for text in (b'{"email":"a@example.com","x":1}', b'{ "email":"a@example.com"}', b'{"email":"no-at"}'):
        padded = text + bytes(subaddress.PLAIN_BYTES - len(text))
        sealed = b64u_encode(aead.seal_blob(key, padded, aad, NONCE))
        assert (
            _code(
                lambda sealed=sealed: subaddress.open_address(KEY, org_id=ORG, epoch=2, record_id=RECORD, sealed=sealed)
            )
            == "header_invalid"
        )


@pytest.mark.parametrize(
    ("org", "epoch", "record"), [("x", 2, RECORD), (ORG, 0, RECORD), (ORG, 2, "x"), (ORG, True, RECORD)]
)
def test_the_binding_is_checked(org: object, epoch: object, record: object) -> None:
    assert _code(lambda: subaddress.address_aad(org, epoch, record)) == "header_invalid"


OWNER = "01930002-0000-7000-8000-000000000005"
OWNER_VECTOR = (
    "AAAAAAAAAAAAAAAARafhoNfrFV7RrIJcj-GVeYkNCQ4RNkBnXD5iZ0_MR3Ek4K41X387dLRVcIdnk2gT8BwWleRRsx6R6rj0O6vt"
    "puwDOiSzomKdg147SzAWbvZvSbq5ue71M-v8vAk4petNvc3t0I0Yn36sKesGbQMLT_s9mrJ92rGqEhaAlgQxi1KsvJLUQKC36GBz"
    "Mucgg3kTYoJPNifI7rL4vWO-5C1BTUTDM4FyLhhp6RK6OlgHfX8xo1xXTkFtZVl_qL1U0ydFoUcVSxOEUbznD_9KabvmI1MUdQBQ"
    "tT6C5wyv5Gl6kOitn6Is1uREnxt8ihXxdbBUGmH9-HB5eG7UpvjWjd8VnapPCLt2zNws9KZvN_OrQS-zAJfwBw2-oGvmJucHCwwY"
    "v_sE8MUY31kSGVGYnRLjt8aXjujaUuCfmJ_8BuhSJPRdbAyv7KqgRhJzxRsFYBlOXJpvFqI3xXty9_H6-JDHS8QJv87OzTbt"
)
"""The fixed address of a record for its owner (04-crypto.md section 4.4d): `team@example.com` sealed with `KEY` for
`OWNER`, epoch 2 and `RECORD` under the zero nonce, the same text in the hub's, the runner's and the web's test."""


def test_the_owners_address_is_reproduced_and_opens_nowhere_else() -> None:
    bound: dict[str, Any] = {"owner_id": OWNER, "epoch": 2, "record_id": RECORD}
    sealed = subaddress.seal_owner_address(KEY, **bound, email="team@example.com", nonce=NONCE)
    assert sealed == OWNER_VECTOR
    assert subaddress.open_owner_address(KEY, **bound, sealed=sealed) == "team@example.com"
    for wrong in ({"owner_id": RECORD}, {"epoch": 3}, {"record_id": OWNER}):
        with pytest.raises(CryptoError):
            subaddress.open_owner_address(KEY, **{**bound, **wrong}, sealed=sealed)
    # the address for an organization's members is another form: neither opens as the other, whatever the key
    with pytest.raises(CryptoError):
        subaddress.open_address(KEY, org_id=OWNER, epoch=2, record_id=RECORD, sealed=sealed)
