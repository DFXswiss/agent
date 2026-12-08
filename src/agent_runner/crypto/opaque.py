"""Copied from src/agent_hub/crypto/opaque.py.

The OPAQUE profile of the one account model (04-crypto.md sections 3 and 4.17, ADR-563 sections 3 and 4).

OPAQUE-3DH (RFC 9807) with ristretto255, SHA-512 and Argon2id (memory 65536 KiB, 3 passes, 4 lanes, 16 zero salt
bytes, 64 output bytes) runs in `agent_opaque`, the repository's own PyO3 binding of `opaque-ke` (`native/opaque`,
04-crypto.md section 1); this module is the only caller. Everything around the protocol is here:

- `normalize_handle`: the email handle of a password method, exactly as section 4.17 defines it.
- `password_identity`, `passphrase_identity`: the OPAQUE client identities `P || "opaque-cid\\0password\\0" ||
  handle` and `P || "opaque-cid\\0passphrase\\0" || b64u(credential_id)`; `record_identifier`: the server credential
  identifier `P || "opaque-rid\\0" || record_id`, fresh per registration; `SERVER_IDENTITY`: `P || "opaque-server"`.
  The context is empty.
- `message`: a wire message (b64u of the library serialisation) of its exact length (`WIRE_BYTES`).
- the client steps (`client_registration_start|finish`, `client_login_start|finish`) and the server steps
  (`server_setup`, `server_registration`, `server_login_start|finish`). A server login without a record answers with
  the fake response of RFC 9807 section 10.9 (the client identity as credential identifier).
- `bind`: the session binding of a password login (section 5.14.2), an HMAC-SHA-256 under `kdf.bind_key`.

`seed` arguments make a step deterministic and exist only for the test vectors; production callers leave them out.
Refusals: a malformed message, state or setup is `header_invalid`; a wrong password or an unknown identity fails the
client's login finish with `decrypt_failed`, a wrong `KE3` the server's with `signature_invalid` (both become
`login_failed` at the API).
"""

from __future__ import annotations

import hmac
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field

import agent_opaque
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives import hmac as pyca_hmac

from agent_runner.crypto import fields, kdf
from agent_runner.crypto.encoding import P, b64u_decode, b64u_encode, canonical, require_bytes
from agent_runner.crypto.errors import fail

LABEL_CLIENT_IDENTITY = b"opaque-cid\x00"
LABEL_RECORD_ID = b"opaque-rid\x00"
SERVER_IDENTITY = P + b"opaque-server"
KSF = {"m": 65536, "p": 4, "t": 3}
"""The KSF parameters the method row stores with the record (Argon2id memory KiB, lanes, passes)."""
WIRE_BYTES = {
    "registration_request": 32,
    "registration_response": 64,
    "registration_record": 192,
    "ke1": 96,
    "ke2": 320,
    "ke3": 64,
}
SEED_BYTES = 32
SESSION_PUB_BYTES = 65
HANDLE_MAX_BYTES = 254
LOCAL_MAX_BYTES = 64
DOMAIN_MIN_BYTES = 3
# Characters trimmed at both ends of a handle and refused inside it (section 4.17; no built-in trim function).
HANDLE_SPACE = frozenset(
    chr(code)
    for code in (
        *range(0x09, 0x0E),
        0x20,
        0x85,
        0xA0,
        0x1680,
        *range(0x2000, 0x200B),
        0x2028,
        0x2029,
        0x202F,
        0x205F,
        0x3000,
        0xFEFF,
    )
)
_ASCII_UPPER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def normalize_handle(text: object) -> str:
    """The normalised email handle (section 4.17): trimmed, NFC, `A`-`Z` lowered, then checked (`header_invalid`,
    `handle_invalid` at the API)."""
    if not isinstance(text, str):
        fail("header_invalid")
    start, end = 0, len(text)
    while start < end and text[start] in HANDLE_SPACE:
        start += 1
    while end > start and text[end - 1] in HANDLE_SPACE:
        end -= 1
    handle = unicodedata.normalize("NFC", text[start:end]).translate(_ASCII_UPPER)
    if not _handle_valid(handle):
        fail("header_invalid")
    return handle


def _handle_valid(handle: str) -> bool:
    if any(char < "!" or char == "\u007f" or char in HANDLE_SPACE or "\ud800" <= char <= "\udfff" for char in handle):
        return False
    local, at, domain = handle.partition("@")
    if not at or "@" in domain or len(handle.encode("utf-8")) > HANDLE_MAX_BYTES:
        return False
    return (
        1 <= len(local.encode("utf-8")) <= LOCAL_MAX_BYTES
        and len(domain.encode("utf-8")) >= DOMAIN_MIN_BYTES
        and "." in domain[1:-1]
    )


def password_identity(handle: object) -> bytes:
    """The OPAQUE client identity of a password: `P || "opaque-cid\\0password\\0" || handle` (UTF-8)."""
    return P + LABEL_CLIENT_IDENTITY + b"password\x00" + normalize_handle(handle).encode("utf-8")


def passphrase_identity(credential_id: bytes) -> bytes:
    """The OPAQUE client identity of a passphrase: `P || "opaque-cid\\0passphrase\\0" || b64u(credential_id)`."""
    if not isinstance(credential_id, bytes) or not credential_id:
        fail("header_invalid")
    return P + LABEL_CLIENT_IDENTITY + b"passphrase\x00" + b64u_encode(credential_id).encode("ascii")


def record_identifier(record_id: object) -> bytes:
    """The server credential identifier of a record: `P || "opaque-rid\\0" || record_id` (a UUIDv7)."""
    return P + LABEL_RECORD_ID + fields.uuid(record_id).encode("ascii")


def message(kind: str, text: object) -> bytes:
    """A wire message of `WIRE_BYTES` from its b64u text (`header_invalid` for another length or form)."""
    return b64u_decode(text, WIRE_BYTES[kind])


def _seed(seed: bytes | None) -> bytes | None:
    return None if seed is None else require_bytes(seed, SEED_BYTES)


def _wire(kind: str, raw: object) -> bytes:
    """A message handed to the binding: bytes of exactly `WIRE_BYTES[kind]` (`header_invalid` otherwise). The library
    ignores bytes after a message, so the length is checked here, as the web client does."""
    return require_bytes(raw, WIRE_BYTES[kind])


def _raw(value: object) -> bytes:
    """A state, setup or identity handed to the binding: non-empty bytes (`header_invalid` otherwise)."""
    if not isinstance(value, bytes) or not value:
        fail("header_invalid")
    return value


def password_bytes(password: object) -> bytes:
    """The OPAQUE input of a password or passphrase: the UTF-8 of its NFC form (`header_invalid` for no text)."""
    if not isinstance(password, str) or not password:
        fail("header_invalid")
    raw: bytes | None
    try:
        raw = unicodedata.normalize("NFC", password).encode("utf-8")
    except UnicodeEncodeError:
        raw = None  # a lone surrogate; the error holds the secret and must not become the refusal's context
    if raw is None:
        fail("header_invalid")
    return raw


def _native[T](call: Callable[[], T], failed: str = "header_invalid") -> T:
    """Run a step of the binding; its `ValueError` becomes the refusal (`login_failed` -> `failed`)."""
    result: list[T] = []
    code = "header_invalid"
    try:
        result.append(call())
    except ValueError as error:
        code = failed if str(error) == "login_failed" else "header_invalid"
    if not result:
        fail(code)
    return result[0]


# The states and keys below stay out of `repr`, so a log line or a traceback never shows them.


@dataclass(frozen=True)
class Started:
    """The client (or server) state of a registration or login and the message it sends (`request`, `ke1`, `ke2`)."""

    state: bytes = field(repr=False)
    message: bytes


@dataclass(frozen=True)
class Registered:
    """The registration record the client uploads and the export key it keeps."""

    record: bytes
    export_key: bytes = field(repr=False)


@dataclass(frozen=True)
class LoggedIn:
    """The client's `KE3` and its session and export keys."""

    ke3: bytes
    session_key: bytes = field(repr=False)
    export_key: bytes = field(repr=False)


def client_registration_start(password: str, seed: bytes | None = None) -> Started:
    """Blind the password: the client state and the 32-byte registration request."""
    secret, fixed = password_bytes(password), _seed(seed)
    state, request = _native(lambda: agent_opaque.client_registration_start(secret, fixed))
    return Started(state, request)


def client_registration_finish(
    state: bytes, password: str, response: bytes, client_identity: bytes, seed: bytes | None = None
) -> Registered:
    """The 192-byte record and the 64-byte export key from the server's registration response."""
    raw_state, raw_response, identity = _raw(state), _wire("registration_response", response), _raw(client_identity)
    secret, fixed = password_bytes(password), _seed(seed)
    record, export_key = _native(
        lambda: agent_opaque.client_registration_finish(
            raw_state, secret, raw_response, identity, SERVER_IDENTITY, fixed
        )
    )
    return Registered(record, export_key)


def client_login_start(password: str, seed: bytes | None = None) -> Started:
    """The client state and the 96-byte `KE1` of a login."""
    secret, fixed = password_bytes(password), _seed(seed)
    state, ke1 = _native(lambda: agent_opaque.client_login_start(secret, fixed))
    return Started(state, ke1)


def client_login_finish(state: bytes, password: str, ke2: bytes, client_identity: bytes) -> LoggedIn:
    """`KE3` and the keys of a login; a wrong password or an unknown identity is `decrypt_failed`."""
    raw_state, raw_ke2, identity = _raw(state), _wire("ke2", ke2), _raw(client_identity)
    secret = password_bytes(password)
    ke3, session_key, export_key = _native(
        lambda: agent_opaque.client_login_finish(raw_state, secret, raw_ke2, identity, SERVER_IDENTITY),
        "decrypt_failed",
    )
    return LoggedIn(ke3, session_key, export_key)


def server_setup(seed: bytes | None = None) -> bytes:
    """A new serialised server setup (OPRF seed, key-exchange key pair, fake key pair): `AGENT_HUB_OPAQUE_SETUP`."""
    return _native(lambda: agent_opaque.server_setup(_seed(seed)))


def server_public_key(setup: bytes) -> bytes:
    """The 32-byte key-exchange public key of a server setup."""
    raw_setup = _raw(setup)
    return _native(lambda: agent_opaque.server_public_key(raw_setup))


def server_registration(setup: bytes, request: bytes, credential_identifier: bytes) -> bytes:
    """The 64-byte registration response (deterministic under the setup and the identifier)."""
    raw_setup, raw_request, identifier = (
        _raw(setup),
        _wire("registration_request", request),
        _raw(credential_identifier),
    )
    return _native(lambda: agent_opaque.server_registration(raw_setup, raw_request, identifier))


def server_login_start(
    setup: bytes,
    record: bytes | None,
    ke1: bytes,
    *,
    credential_identifier: bytes,
    client_identity: bytes,
    seed: bytes | None = None,
) -> Started:
    """The server state and the 320-byte `KE2`; without a record the fake answer of RFC 9807 section 10.9."""
    raw_setup, raw_ke1, fixed = _raw(setup), _wire("ke1", ke1), _seed(seed)
    raw_record = None if record is None else _wire("registration_record", record)
    identifier, identity = _raw(credential_identifier), _raw(client_identity)
    state, ke2 = _native(
        lambda: agent_opaque.server_login_start(
            raw_setup, raw_record, raw_ke1, identifier, identity, SERVER_IDENTITY, fixed
        )
    )
    return Started(state, ke2)


def server_login_finish(state: bytes, ke3: bytes, client_identity: bytes) -> bytes:
    """The 64-byte session key; a wrong `KE3` (wrong password, unknown identity) is `signature_invalid`."""
    raw_state, raw_ke3, identity = _raw(state), _wire("ke3", ke3), _raw(client_identity)
    return _native(
        lambda: agent_opaque.server_login_finish(raw_state, raw_ke3, identity, SERVER_IDENTITY), "signature_invalid"
    )


def ksf(stretch_input: bytes) -> bytes:
    """The 64-byte KSF output of the profile (Argon2id) for a 64-byte input, as the protocol computes it."""
    raw = require_bytes(stretch_input, kdf.EXPORT_KEY_BYTES)
    return _native(lambda: agent_opaque.ksf_hash(raw))


def bind_text(ceremony_id: str, session_pub: bytes) -> bytes:
    """`P || "session-bind\\0" || canonical({"ceremony", "session_pub"})`: what `bind` authenticates."""
    signed = {
        "ceremony": fields.uuid(ceremony_id),
        "session_pub": b64u_encode(require_bytes(session_pub, SESSION_PUB_BYTES)),
    }
    return P + kdf.SESSION_BIND + canonical(signed)


def bind(session_key: bytes, ceremony_id: str, session_pub: bytes) -> str:
    """`bind = b64u(HMAC-SHA-256(bind_key, bind_text))`: the new browser session key bound to one OPAQUE login."""
    mac = pyca_hmac.HMAC(kdf.bind_key(session_key, ceremony_id), hashes.SHA256())
    mac.update(bind_text(ceremony_id, session_pub))
    return b64u_encode(mac.finalize())


def verify_bind(session_key: bytes, ceremony_id: str, session_pub: bytes, value: object) -> None:
    """`signature_invalid` unless `value` is the `bind` of this login and session key (constant-time)."""
    expected = bind(session_key, ceremony_id, session_pub)
    if not isinstance(value, str) or not hmac.compare_digest(value.encode("ascii", "replace"), expected.encode()):
        fail("signature_invalid")
