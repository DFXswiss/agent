"""Copied from src/agent_hub/crypto/directmessage.py.

Direct messages between two members of an organization (04-crypto.md section 4.19, ADR-1050 C2).

A message has the shape of community messages, events and credential records (`agent_hub.crypto.signed`): header key
set exactly `HEADER_KEYS`; `ct = AES-GCM(k_dm, body, AAD = canonical(header))` with `k_dm = HKDF(DMK, salt =
header.salt, info = P || "direct-message")`; `sig = Ed25519_author(P || "dm-sig\\0" || canonical(header) || ct_raw)`.
`DMK` is a fresh 32-byte key per message; `header.keys` maps every reader to the HPKE seal of `DMK` to the reader's
X25519 key with `info = P || "dm-key\\0" || canonical({"id", "org", "recipient"})` (`wrap_message_key`). The wraps are
part of the signed header. The body is body JSON `{"text", "v"}` with the community's text rule (`check_text`).

The hub uses `check_header` and `verify_message` (format, size and author signature without any key); clients and
the vector generator use the rest.
"""

from __future__ import annotations

import json
import os
import unicodedata
from collections.abc import Mapping

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto import fields, hpke, signed
from agent_runner.crypto.encoding import P, b64u_decode, b64u_encode, canonical, require_bytes
from agent_runner.crypto.errors import fail
from agent_runner.crypto.kdf import KEY_BYTES, SALT_BYTES, hkdf

VERSION = 1
ALG = "A256GCM-HKDF"
HEADER_KEYS = frozenset({"v", "alg", "id", "org", "author", "to", "reply_to", "ts", "keys", "salt", "nonce"})
BODY_KEYS = frozenset({"text", "v"})
MAX_CT_BYTES = 16 * 1024
MAX_TEXT_CHARS = 2000
MIN_READERS = 2
MAX_READERS = 64
WRAP_BYTES = hpke.ENC_BYTES + KEY_BYTES + 16
"""`enc` (32 B) + the sealed 32-byte message key + the AES-GCM tag (16 B)."""
INFO = b"direct-message"
LABEL_SIG = b"dm-sig\x00"
LABEL_KEY = b"dm-key\x00"
TEXT_FORBIDDEN = frozenset(
    [*range(0x202A, 0x202F), *range(0x2066, 0x206A), *range(0x200B, 0x2010), 0x2028, 0x2029, 0xFEFF]
)
"""Bidi controls, zero-width characters, line/paragraph separators and the BOM: the community's rule (14-community.md
section 3)."""
TEXT_CONTROLS_ALLOWED = frozenset({0x0A, 0x09})


def content_key(message_key: bytes, salt: bytes) -> bytes:
    """`k_dm = HKDF(DMK, salt=header.salt, info=P||"direct-message")`."""
    require_bytes(message_key, KEY_BYTES)
    return hkdf(message_key, P + INFO, salt=require_bytes(salt, SALT_BYTES))


def key_info(*, id: str, org: str, recipient: str) -> bytes:
    """The HPKE `info` that binds a wrap of `DMK` to the message, its organization and one reader."""
    fields.uuid(id)
    fields.uuid(org)
    fields.uuid(recipient)
    return P + LABEL_KEY + canonical({"id": id, "org": org, "recipient": recipient})


def _keys(value: object) -> dict[str, str]:
    if not isinstance(value, dict) or not MIN_READERS <= len(value) <= MAX_READERS:
        fail("header_invalid")
    for reader, wrapped in value.items():
        fields.uuid(reader)
        fields.b64u_bytes(wrapped, WRAP_BYTES)
    return dict(value)


def check_header(value: object) -> dict[str, object]:
    """Exact key set, `v`, `alg` and value formats (`header_invalid`)."""
    header = fields.header_dict(value, HEADER_KEYS)
    fields.literal(header["v"], VERSION)
    fields.literal(header["alg"], ALG)
    fields.uuid(header["id"])
    fields.uuid(header["org"])
    fields.uuid(header["author"])
    fields.uuid(header["to"])
    fields.uuid_or_empty(header["reply_to"])
    fields.time(header["ts"])
    _keys(header["keys"])
    fields.b64u_bytes(header["salt"], SALT_BYTES)
    fields.b64u_bytes(header["nonce"], 12)
    return header


def _max_ct(_header: dict[str, object]) -> int:
    return MAX_CT_BYTES


FORMAT = signed.Format(check_header=check_header, derive_key=content_key, sig_label=LABEL_SIG, max_ct=_max_ct)


def check_text(value: object) -> str:
    """A message text: 1-2000 code points, trimmed, no control but line feed and tab, none of `TEXT_FORBIDDEN`."""
    if not isinstance(value, str) or value != value.strip() or not 1 <= len(value) <= MAX_TEXT_CHARS:
        fail("header_invalid")
    for char in value:
        point = ord(char)
        if point in TEXT_FORBIDDEN or (unicodedata.category(char) == "Cc" and point not in TEXT_CONTROLS_ALLOWED):
            fail("header_invalid")
    return value


def check_body(value: object) -> dict[str, object]:
    """The body JSON of a message: exact keys, `v` 1, a valid `text`."""
    if not isinstance(value, dict) or set(value) != BODY_KEYS:
        fail("header_invalid")
    fields.literal(value["v"], VERSION)
    check_text(value["text"])
    return dict(value)


def body_bytes(text: str) -> bytes:
    """Body JSON (sorted keys, no white space, UTF-8) of a checked body."""
    body = check_body({"text": text, "v": VERSION})
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def wrap_message_key(
    reader_kem_public: bytes,
    *,
    id: str,
    org: str,
    recipient: str,
    key: bytes,
    ephemeral: X25519PrivateKey | None = None,
) -> str:
    """Seal `DMK` to one reader's X25519 key; `ephemeral` only for test vectors."""
    require_bytes(key, KEY_BYTES)
    return b64u_encode(hpke.seal(reader_kem_public, key_info(id=id, org=org, recipient=recipient), key, ephemeral))


def unwrap_message_key(reader_kem: X25519PrivateKey, *, id: str, org: str, recipient: str, wrapped: str) -> bytes:
    """Open the reader's wrap of `DMK` (`hpke_short`, `decrypt_failed`); anything but 32 bytes is `decrypt_failed`."""
    key = hpke.open_(reader_kem, key_info(id=id, org=org, recipient=recipient), b64u_decode(wrapped))
    if len(key) != KEY_BYTES:
        fail("decrypt_failed")
    return key


def seal_message(
    *,
    id: str,
    org: str,
    author: Ed25519PrivateKey,
    author_id: str,
    to: str,
    reply_to: str,
    ts: str,
    readers: Mapping[str, bytes],
    text: str,
    fixed: tuple[bytes, bytes, bytes, Mapping[str, X25519PrivateKey]] | None = None,
) -> dict[str, object]:
    """Draw `DMK`, wrap it to every reader (`reader ID -> X25519 public key`), encrypt the body and sign as the author.
    `fixed` (`DMK`, salt, nonce, the HPKE ephemeral key per reader) exists only for deterministic test vectors."""
    message_key = os.urandom(KEY_BYTES) if fixed is None else fixed[0]
    ephemerals: Mapping[str, X25519PrivateKey] = {} if fixed is None else fixed[3]
    keys = {
        reader: wrap_message_key(
            public, id=id, org=org, recipient=reader, key=message_key, ephemeral=ephemerals.get(reader)
        )
        for reader, public in sorted(readers.items())
    }
    header = {"v": VERSION, "alg": ALG, "id": id, "org": org, "author": author_id, "to": to, "reply_to": reply_to}
    header |= {"ts": ts, "keys": keys}
    salt_nonce = None if fixed is None else (fixed[1], fixed[2])
    return signed.seal(FORMAT, message_key, header, body_bytes(text), author, fixed_salt_nonce=salt_nonce)


def verify_message(message: object, author_sig_public: bytes) -> dict[str, object]:
    """Structure, header, size and signature without any key; returns the checked header."""
    return signed.verify(FORMAT, message, author_sig_public)[0]


def open_message(
    reader_kem: X25519PrivateKey, reader_id: str, message: object, author_sig_public: bytes
) -> dict[str, object]:
    """`verify_message`, open the reader's wrap, decrypt and check the body (`decrypt_failed`, `header_invalid`); a
    reader without a wrap in the header is `decrypt_failed`."""
    header = verify_message(message, author_sig_public)
    keys = _keys(header["keys"])
    if reader_id not in keys:
        fail("decrypt_failed")
    message_key = unwrap_message_key(
        reader_kem, id=str(header["id"]), org=str(header["org"]), recipient=reader_id, wrapped=keys[reader_id]
    )
    plaintext = signed.open_(FORMAT, message_key, message, author_sig_public)
    try:
        body = json.loads(plaintext.decode("utf-8"))
    except ValueError:
        fail("header_invalid")
    return check_body(body)
