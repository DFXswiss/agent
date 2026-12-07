"""The JWT of a GitHub App (ADR-681), checked as GitHub checks it, with the standard library only.

An App authenticates with a JSON web token: three base64url parts, the header ``{"alg": "RS256", "typ": "JWT"}``, the
claims ``iat``, ``exp`` (at most 10 minutes after ``iat``, in the future) and ``iss`` (the App's client ID or App ID),
signed with RSASSA-PKCS1-v1_5 and SHA-256 by the App's private key. `verify` checks a token against the Apps of the
double and answers the App or GitHub's refusal text (the server answers it ``401``):

- not three parts, an unreadable part, another ``alg``, a signature that does not verify or an unknown ``iss``:
  ``A JSON web token could not be decoded``;
- ``exp`` more than 10 minutes after ``iat``: ``'Expiration time' claim ('exp') is too far in the future``;
- ``exp`` in the past: ``'Expiration time' claim ('exp') must be a numeric value representing the future time at which
  the assertion expires``;
- ``iat`` more than 60 s in the future: ``'Issued at' claim ('iat') must be an Integer representing the time that the
  assertion was issued``.

`public_numbers` reads the modulus and exponent of an RSA public key in PEM (SubjectPublicKeyInfo ``PUBLIC KEY`` or
PKCS #1 ``RSA PUBLIC KEY``) with a minimal DER reader.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from collections.abc import Callable
from typing import Protocol

UNDECODABLE = "A JSON web token could not be decoded"
TOO_LONG = "'Expiration time' claim ('exp') is too far in the future"
EXPIRED = (
    "'Expiration time' claim ('exp') must be a numeric value representing the future time at which the assertion"
    " expires"
)
NOT_ISSUED = "'Issued at' claim ('iat') must be an Integer representing the time that the assertion was issued"
MAX_LIFETIME_S = 600
SKEW_S = 60
JWT_RE = re.compile(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$")
PEM_RE = re.compile(r"-----BEGIN (RSA )?PUBLIC KEY-----([A-Za-z0-9+/=\s]+)-----END (RSA )?PUBLIC KEY-----")
RSA_OID = bytes.fromhex("2a864886f70d010101")
SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")
"""The DER `DigestInfo` prefix of a SHA-256 digest (RFC 8017 section 9.2, note 1)."""


class KeyInvalid(ValueError):
    """The text is no RSA public key in PEM."""


class AppKey(Protocol):
    """What `verify` needs of an App: its RSA public numbers."""

    n: int
    e: int


def looks_like(token: str) -> bool:
    """The credential has the form of a JWT (three base64url parts), so it is checked as one."""
    return JWT_RE.fullmatch(token) is not None


def _b64(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _der(data: bytes, at: int) -> tuple[int, bytes, int]:
    """One DER element at `at`: its tag, its content and the offset after it."""
    if at + 2 > len(data):
        raise KeyInvalid("truncated")
    tag, length, at = data[at], data[at + 1], at + 2
    if length & 0x80:
        size = length & 0x7F
        if size == 0 or size > 4 or at + size > len(data):
            raise KeyInvalid("bad length")
        length, at = int.from_bytes(data[at : at + size], "big"), at + size
    if at + length > len(data):
        raise KeyInvalid("truncated")
    return tag, data[at : at + length], at + length


def _rsa_numbers(sequence: bytes) -> tuple[int, int]:
    tag, modulus, at = _der(sequence, 0)
    tag2, exponent, _ = _der(sequence, at)
    if tag != 0x02 or tag2 != 0x02:
        raise KeyInvalid("not an RSA key")
    return int.from_bytes(modulus, "big"), int.from_bytes(exponent, "big")


def public_numbers(pem: str) -> tuple[int, int]:
    """`(n, e)` of an RSA public key in PEM (module docstring); `KeyInvalid` otherwise."""
    found = PEM_RE.search(pem)
    if found is None:
        raise KeyInvalid("no PEM public key")
    try:
        der = base64.b64decode("".join(found.group(2).split()), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise KeyInvalid("bad base64") from exc
    tag, outer, _ = _der(der, 0)
    if tag != 0x30:
        raise KeyInvalid("not a sequence")
    if found.group(1):  # PKCS #1: SEQUENCE { n, e }
        return _rsa_numbers(outer)
    tag, algorithm, at = _der(outer, 0)
    tag2, bits, _ = _der(outer, at)
    if tag != 0x30 or tag2 != 0x03 or RSA_OID not in algorithm or not bits or bits[0] != 0:
        raise KeyInvalid("not an RSA key")
    tag, inner, _ = _der(bits[1:], 0)
    if tag != 0x30:
        raise KeyInvalid("not a sequence")
    return _rsa_numbers(inner)


def signature_valid(n: int, e: int, signed: bytes, signature: bytes) -> bool:
    """RSASSA-PKCS1-v1_5 with SHA-256 (RFC 8017 section 8.2.2)."""
    size = (n.bit_length() + 7) // 8
    if len(signature) != size:
        return False
    value = int.from_bytes(signature, "big")
    if value >= n:
        return False
    digest = SHA256_PREFIX + hashlib.sha256(signed).digest()
    expected = b"\x00\x01" + b"\xff" * (size - len(digest) - 3) + b"\x00" + digest
    return pow(value, e, n).to_bytes(size, "big") == expected


def _number(value: object) -> float | None:
    """A JSON number of a claim (never a boolean), None otherwise."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def verify[T: AppKey](token: str, find: Callable[[object], T | None], now: float) -> T | str:
    """The App whose key signed `token`, or GitHub's refusal (module docstring); `find` maps an ``iss`` to an App."""
    try:
        header_part, claims_part, signature_part = token.split(".")
        header, claims = json.loads(_b64(header_part)), json.loads(_b64(claims_part))
        signature = _b64(signature_part)
    except (ValueError, binascii.Error):
        return UNDECODABLE
    if not isinstance(header, dict) or not isinstance(claims, dict) or header.get("alg") != "RS256":
        return UNDECODABLE
    app = find(claims.get("iss"))
    if app is None or not signature_valid(app.n, app.e, f"{header_part}.{claims_part}".encode(), signature):
        return UNDECODABLE
    return _times(claims, now) or app


def _times(claims: dict[str, object], now: float) -> str | None:
    """GitHub's refusal of the JWT's `iat` and `exp` (module docstring), None when they hold."""
    issued, expires = _number(claims.get("iat")), _number(claims.get("exp"))
    if issued is None or issued > now + SKEW_S:
        return NOT_ISSUED
    if expires is None or expires <= now:
        return EXPIRED
    if expires - issued > MAX_LIFETIME_S:
        return TOO_LONG
    return None
