"""Copied from src/agent_hub/crypto/subaddress.py.

The address of a subscription sealed for the members of one organization (04-crypto.md section 4.4d, ADR-1892
section 6c as amended on 2026-12-23).

A subscription record names its e-mail address only inside its sealed body, which its owner opens (a person with the
own `CK`, an organization's admins with the organization's credential key). A member who sees the subscription only
because its sessions may use it opens nothing of the record, so a writer who opened the record seals its address once
more for the members of each organization whose members may see a row of it, under that organization's scope key
`OK_e` (the key every member holds, 04-crypto.md section 2):

- `k_sa = HKDF(ikm=OK_e, info=P || "subscription-address")`,
- plaintext `canonical({"email": email})` padded with zero bytes to `PLAIN_BYTES`, so the ciphertext does not show the
  address's length,
- `sealed = b64u(nonce(12) || AES-256-GCM(k_sa, padded, AAD))` with
  `AAD = P || "subscription-address\0" || org_id || "\0" || epoch || "\0" || record_id` (epoch in decimal).

The hub stores the text in `hub.subscription_address` and checks only its length; it holds no key. A reader opens it
with the row's organization, epoch and record: the hub can move a sealed address to no other record, organization or
epoch. `open_address` refuses another length or malformed b64u (`header_invalid`), a text that does not open
(`decrypt_failed`), and a padding or plaintext that is not exactly the sealed form or no address of the record's form
(`header_invalid`).
"""

from __future__ import annotations

import base64
import json
import re
from typing import Any

from agent_runner.crypto import aead, fields
from agent_runner.crypto.encoding import P, b64u_decode, b64u_encode, canonical, parse_json, require_bytes, require_int
from agent_runner.crypto.errors import fail
from agent_runner.crypto.kdf import KEY_BYTES, hkdf

SUBSCRIPTION_ADDRESS = b"subscription-address"
"""Info label of `k_sa` (without the prefix P)."""
LABEL_SUBSCRIPTION_ADDRESS = b"subscription-address\x00"
PLAIN_BYTES = 344
"""The padded plaintext: `{"email":""}` (12 bytes) and an address of at most 254 characters fit, with an escape for
each of the at most 64 characters of its local part (330 bytes at most)."""
SEALED_BYTES = aead.NONCE_BYTES + PLAIN_BYTES + aead.TAG_BYTES
"""The decoded length of every sealed address (372 bytes)."""
SEALED_CHARS = 496
"""The length of every sealed address as b64u text (`SEALED_BYTES` without padding)."""
MAX_EPOCH = 2**31 - 1
EMAIL_MAX = 254
EMAIL_RE = re.compile(r"[!-?A-~]{1,64}@[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63}){0,8}")
"""The form of an address (the pattern of `contracts/credentials/claude_subscription.json`)."""


def is_address(value: object) -> bool:
    """An address in the form of the subscription record."""
    return isinstance(value, str) and len(value) <= EMAIL_MAX and EMAIL_RE.fullmatch(value) is not None


def address_key(org_key: bytes) -> bytes:
    """`k_sa = HKDF(OK_e, info=P || "subscription-address")`."""
    return hkdf(require_bytes(org_key, KEY_BYTES), P + SUBSCRIPTION_ADDRESS)


def address_aad(org_id: object, epoch: object, record_id: object) -> bytes:
    """`P || "subscription-address\\0" || org_id || "\\0" || epoch || "\\0" || record_id`."""
    parts = (fields.uuid(org_id), str(require_int(epoch, 1, MAX_EPOCH)), fields.uuid(record_id))
    return P + LABEL_SUBSCRIPTION_ADDRESS + b"\x00".join(part.encode("ascii") for part in parts)


def address_text(email: object) -> bytes:
    """`canonical({"email": email})` of an address in the record's form (`header_invalid` otherwise)."""
    if not is_address(email):
        fail("header_invalid")
    return canonical({"email": email})


def seal_address(
    org_key: bytes, *, org_id: str, epoch: int, record_id: str, email: str, nonce: bytes | None = None
) -> str:
    """The b64u sealed address (module docstring); `nonce` is fixed only by the test vectors."""
    aad = address_aad(org_id, epoch, record_id)
    text = address_text(email)
    padded = text + bytes(PLAIN_BYTES - len(text))
    return b64u_encode(aead.seal_blob(address_key(org_key), padded, aad, nonce))


def check_sealed(sealed: object) -> str:
    """The b64u text of exactly `SEALED_BYTES` bytes (what the hub checks; `header_invalid` otherwise)."""
    b64u_decode(sealed, SEALED_BYTES)
    return str(sealed)


def _opened(padded: bytes) -> str:
    """The address of an opened padded text (`header_invalid` for any other form)."""
    text = padded.rstrip(b"\x00")
    data = parse_json(text)
    email = data.get("email") if isinstance(data, dict) and set(data) == {"email"} else None
    if address_text(email) != text:
        fail("header_invalid")
    return str(email)


def open_address(org_key: bytes, *, org_id: str, epoch: int, record_id: str, sealed: object) -> str:
    """The address of a sealed address bound to `org_id`, `epoch` and `record_id`; every refusal as in the module
    docstring."""
    aad = address_aad(org_id, epoch, record_id)
    return _opened(aead.open_blob(address_key(org_key), b64u_decode(sealed, SEALED_BYTES), aad))


OWNER_ADDRESS = b"owner-subscription-address"
"""Info label of `k_oa` (without the prefix P)."""
LABEL_OWNER_ADDRESS = b"owner-subscription-address\x00"


def _owner_parts(cred_key: bytes, owner_id: str, epoch: int, record_id: str) -> tuple[bytes, bytes]:
    """The key and the additional data of the address a record carries for its owner."""
    parts = (fields.uuid(owner_id), str(require_int(epoch, 1, MAX_EPOCH)), fields.uuid(record_id))
    aad = P + LABEL_OWNER_ADDRESS + b"\x00".join(part.encode("ascii") for part in parts)
    return hkdf(require_bytes(cred_key, KEY_BYTES), P + OWNER_ADDRESS), aad


def seal_owner_address(
    cred_key: bytes, *, owner_id: str, epoch: int, record_id: str, email: str, nonce: bytes | None = None
) -> str:
    """The address every subscription record carries (ADR-1892 section 6e), sealed under the owner's credential key of
    `epoch` - `CK` of a person, `OCK` of an organization -, the key its writer seals the record with."""
    key, aad = _owner_parts(cred_key, owner_id, epoch, record_id)
    text = address_text(email)
    return b64u_encode(aead.seal_blob(key, text + bytes(PLAIN_BYTES - len(text)), aad, nonce))


def open_owner_address(cred_key: bytes, *, owner_id: str, epoch: int, record_id: str, sealed: object) -> str:
    """The address of `seal_owner_address`, with the refusals of `open_address`."""
    key, aad = _owner_parts(cred_key, owner_id, epoch, record_id)
    return _opened(aead.open_blob(key, b64u_decode(sealed, SEALED_BYTES), aad))


PROFILE_CLAIM = "https://api.openai.com/profile"
"""The claim of the second program's access token that names the account's profile."""
TOKEN_PART_MAX = 16384


def token_claims(token: object) -> dict[str, Any] | None:
    """The claims in the payload of a JWT, only read; None for a token that is no JWT or whose payload cannot be
    decoded."""
    if not isinstance(token, str):
        return None
    parts = token.split(".")
    if len(parts) != 3 or len(parts[1]) > TOKEN_PART_MAX:
        return None
    try:
        claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return claims if isinstance(claims, dict) else None


def token_address(token: object) -> str | None:
    """The address the access token of the second program's login names: the payload of a JWT, only read - the record
    holding it was verified and opened before -, its `PROFILE_CLAIM`.`email`, else a plain `email` claim; None for a
    token that is no JWT or names no address in the form of the record."""
    claims = token_claims(token)
    if claims is None:
        return None
    profile = claims.get(PROFILE_CLAIM)
    named = profile.get("email") if isinstance(profile, dict) else None
    email = named if is_address(named) else claims.get("email")
    return str(email) if is_address(email) else None
