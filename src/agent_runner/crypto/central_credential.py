"""Copied from src/agent_hub/crypto/central_credential.py.

Model-access records sealed only to the central executor (ADR-1027; ADR-538 sections 1 to 3, rule E-62).

The credential kinds of the provider families `openai` and `google` (`KINDS`: an API key or a subscription login of
each family) never reach a runner device (owner decision 1 of 2026-12-12): the runner never opens, checks, stores or
provisions them. A record of 04-crypto.md section 4.4 is sealed under the owner's `CK`, which every eligible device
and - through the platform key of ADR-470 - every platform device holds, so these kinds take a record form of their
own, sealed as ADR-538 section 1 defines "sealed to the central executor" before step P5: to the device key of every
certified central executor, one recipient entry each, so a replaced executor loses nothing.

**Form.** `{"header", "ct", "sig"}` with the header key set exactly `HEADER_KEYS`:

- `v` 1, `alg` `ALG`, `id` (UUIDv7, kept by every version), `owner` (the user), `kind` (one of `KINDS`), `version`
  (1, 2, ...), `author` (the owner's identity or a central executor's device), `ts`, `salt` (32 bytes), `nonce` (12);
- `recipients`: 1 to `MAX_RECIPIENTS` entries `{"device", "key"}`, sorted by `device`, no device twice, where
  `key = HPKE_seal(kem_device, info = P || "central-credential-key\\0" || canonical({"device", "id", "kind", "owner",
  "version"}), k)` and `k` is a fresh 32-byte content key of this version (`enc(32) || ct(32) || tag(16)`, 80 bytes);
- `ct = AES-GCM(HKDF(k, salt = header.salt, info = P || "central-credential"), nonce, body, AAD = canonical(header))`;
- `sig = Ed25519_author(P || "central-credential-sig\\0" || canonical(header) || ct)`.

An entry binds its device, the record's ID, kind, owner and version, so it opens only for that version of that record
on that device; the header (with every entry) is the AAD and is signed, so nobody - the hub included - adds, removes or
swaps a recipient without breaking the signature. The hub checks the form and the signature without any key
(`verify`) and, at the store, that the recipients are exactly the valid central executors with their stored device
keys (`agent_hub.model_credentials.store`). Only the holder of a recipient's device private key opens a record
(`open_`); a runner device is never named in a central certificate (ADR-538 section 1), so it is never a recipient.
From step P5 the records are re-sealed for the central platform key (ADR-538 section 5); this form is the one before.

The runner package carries a copy (`agent_runner.crypto.central_credential`, made by
`tests/platform/runner/crypto/copy_tool.py`) because a central executor is a runner process with `CENTRAL_EXECUTOR=on`
(ADR-538 step P2): only its central part (`agent_runner.central_models`, and the relay of step P3) opens a record with
its device key; a runner device holds no key that opens one, and the net
`tests/platform/runner/test_model_credentials_never.py` keeps every other module of the runner free of these kinds.
"""

from __future__ import annotations

import os
from typing import cast

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto import aead, fields, hpke, signed
from agent_runner.crypto.encoding import (
    P,
    b64u_decode,
    b64u_encode,
    canonical,
    require_bytes,
    require_int,
    require_keys,
)
from agent_runner.crypto.errors import fail
from agent_runner.crypto.kdf import KEY_BYTES, SALT_BYTES, hkdf

VERSION = 1
ALG = "HPKE-A256GCM-HKDF"
OPENAI_API_KEY = "openai_api_key"
OPENAI_SUBSCRIPTION = "openai_subscription"
GOOGLE_API_KEY = "google_api_key"
GOOGLE_SUBSCRIPTION = "google_subscription"
KINDS = frozenset({OPENAI_API_KEY, OPENAI_SUBSCRIPTION, GOOGLE_API_KEY, GOOGLE_SUBSCRIPTION})
"""The credential kinds that are sealed only to the central executor (ADR-1027): never a kind of `credential.KINDS`."""
HEADER_KEYS = frozenset({"v", "alg", "id", "owner", "kind", "version", "author", "ts", "recipients", "salt", "nonce"})
RECIPIENT_KEYS = frozenset({"device", "key"})
MAX_RECIPIENTS = 16
"""At most this many central executors per record (a technical bound; ADR-538 section 1 allows more than one)."""
WRAPPED_KEY_BYTES = hpke.ENC_BYTES + KEY_BYTES + aead.TAG_BYTES
MAX_CT_BYTES = 64 * 1024
"""An API key or a subscription's tokens; the `ct` limit of a credential record (`records.MAX_CT_CHARS`)."""
LABEL_CONTENT = b"central-credential"
LABEL_KEY = b"central-credential-key\x00"
LABEL_SIG = b"central-credential-sig\x00"


def _recipients(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_RECIPIENTS:
        fail("header_invalid")
    entries = [require_keys(entry, RECIPIENT_KEYS) for entry in cast(list[object], value)]
    devices = [fields.uuid(entry["device"]) for entry in entries]
    if devices != sorted(set(devices)):
        fail("header_invalid")
    for entry in entries:
        fields.b64u_bytes(entry["key"], WRAPPED_KEY_BYTES)
    return entries


def check_header(value: object) -> dict[str, object]:
    """Exact key set, `v`, `alg`, `kind` from `KINDS`, the recipients and the value formats (`header_invalid`)."""
    header = fields.header_dict(value, HEADER_KEYS)
    fields.literal(header["v"], VERSION)
    fields.literal(header["alg"], ALG)
    fields.uuid(header["id"])
    fields.uuid(header["owner"])
    if header["kind"] not in KINDS:
        fail("header_invalid")
    require_int(header["version"], 1)
    fields.uuid(header["author"])
    fields.time(header["ts"])
    _recipients(header["recipients"])
    fields.b64u_bytes(header["salt"], SALT_BYTES)
    fields.b64u_bytes(header["nonce"], aead.NONCE_BYTES)
    return header


def content_key(key: bytes, salt: bytes) -> bytes:
    """`HKDF(k, salt = header.salt, info = P || "central-credential")`."""
    return hkdf(require_bytes(key, KEY_BYTES), P + LABEL_CONTENT, salt=require_bytes(salt, SALT_BYTES))


def _max_ct(_header: dict[str, object]) -> int:
    return MAX_CT_BYTES


FORMAT = signed.Format(check_header=check_header, derive_key=content_key, sig_label=LABEL_SIG, max_ct=_max_ct)


def key_info(*, device: str, id: str, kind: str, owner: str, version: int) -> bytes:
    """The HPKE `info` of one recipient entry: binds the device, the record and its version."""
    return P + LABEL_KEY + canonical({"device": device, "id": id, "kind": kind, "owner": owner, "version": version})


def seal(
    *,
    id: str,
    owner: str,
    kind: str,
    version: int,
    author: str,
    ts: str,
    recipients: dict[str, bytes],
    body: bytes,
    signer: Ed25519PrivateKey,
) -> dict[str, object]:
    """Seal `body` for the central executors `recipients` (device ID -> its X25519 public key) and sign as `author`.

    The twin of the web client's `sealCentralCredential`; the hub never seals (it holds no key), this exists for the
    central executor's own writes and for the tests."""
    key = os.urandom(KEY_BYTES)
    entries = [
        {
            "device": device,
            "key": b64u_encode(
                hpke.seal(kem, key_info(device=device, id=id, kind=kind, owner=owner, version=version), key)
            ),
        }
        for device, kem in sorted(recipients.items())
    ]
    header_fields = {
        "v": VERSION,
        "alg": ALG,
        "id": id,
        "owner": owner,
        "kind": kind,
        "version": version,
        "author": author,
        "ts": ts,
        "recipients": entries,
    }
    return signed.seal(FORMAT, key, header_fields, body, signer)


def verify(record: object, author_sig_public: bytes) -> dict[str, object]:
    """Structure, header, size and the author's signature without any key; returns the checked header."""
    return signed.verify(FORMAT, record, author_sig_public)[0]


def recipients(header: dict[str, object]) -> list[str]:
    """The devices a checked header is sealed to, sorted."""
    return [cast(str, entry["device"]) for entry in cast(list[dict[str, object]], header["recipients"])]


def open_(record: object, author_sig_public: bytes, *, device: str, device_kem: X25519PrivateKey) -> bytes:
    """`verify`, then open the entry of `device` with its private key and decrypt (`decrypt_failed` when the record is
    not sealed to the device or the key is wrong). Only a central executor holds such a key."""
    header = verify(record, author_sig_public)
    entry = next((item for item in cast(list[dict[str, str]], header["recipients"]) if item["device"] == device), None)
    if entry is None:
        fail("decrypt_failed")
    info = key_info(
        device=device,
        id=cast(str, header["id"]),
        kind=cast(str, header["kind"]),
        owner=cast(str, header["owner"]),
        version=cast(int, header["version"]),
    )
    key = hpke.open_(device_kem, info, b64u_decode(entry["key"]))
    return signed.open_(FORMAT, key, record, author_sig_public)
