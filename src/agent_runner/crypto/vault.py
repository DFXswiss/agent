"""Copied from src/agent_hub/crypto/vault.py.

Vault item records of the agent vault (04-crypto.md section 4.4a, ADR-101 decision 1, ADR-904 decision 2).

The form of a credential record (section 4.4, `agent_hub.crypto.signed`) with the collection in place of the owner:
`scope` names the key the item is sealed under - `cred` (a personal collection, `scope_id` the user, the user's
`CK_e`), `wg` (the collection of a workgroup, its `WK_e`) or `org` (the collection of an organization, its `OK_e`) -
and `kind` is the kind of the item (`KINDS`). `ct = AES-GCM(k_vault, body, AAD = canonical(header))` with
`k_vault = HKDF(scope_key_e, salt = header.salt, info = P || "vault-item")`; `sig = Ed25519_author(P || "vault-sig\\0"
|| canonical(header) || ct_raw)`. The body (`contracts/vault/<kind>.json`: name, purpose, tags and the kind's
fields) is opaque here.
"""

from __future__ import annotations

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_runner.crypto import fields, signed
from agent_runner.crypto.encoding import P, require_bytes, require_int
from agent_runner.crypto.errors import fail
from agent_runner.crypto.kdf import KEY_BYTES, SALT_BYTES, hkdf

VERSION = 1
ALG = "A256GCM-HKDF"
HEADER_KEYS = frozenset(
    {"v", "alg", "id", "scope", "scope_id", "kind", "version", "epoch", "author", "ts", "salt", "nonce"}
)
SCOPES = ("cred", "wg", "org")
"""The keys a collection is sealed under: the owner's `CK` (personal), a workgroup's `WK`, an organization's `OK`."""
KINDS = ("login", "api_key", "mailbox", "ssh_key", "totp", "certificate", "secure_note", "telegram_account")
"""The kinds of an item (ADR-101 decision 1; `api_key` holds an API key or a token)."""
VAULT_ITEM = b"vault-item"
"""Info label of `k_vault` (without the prefix P)."""
LABEL_VAULT_SIG = b"vault-sig\x00"
MAX_CT_BYTES = 64 * 1024
"""The sealed body of one item (the `ct` bound of `contracts/common.json` `vault_record`)."""


def vault_key(scope_key: bytes, salt: bytes) -> bytes:
    """`k_vault = HKDF(scope_key_e, salt=header.salt, info=P||"vault-item")`."""
    require_bytes(scope_key, KEY_BYTES)
    return hkdf(scope_key, P + VAULT_ITEM, salt=require_bytes(salt, SALT_BYTES))


def check_header(value: object) -> dict[str, object]:
    """Exact key set, `v`, `alg`, `scope` and `kind` from their closed lists and value formats."""
    header = fields.header_dict(value, HEADER_KEYS)
    fields.literal(header["v"], VERSION)
    fields.literal(header["alg"], ALG)
    fields.uuid(header["id"])
    if header["scope"] not in SCOPES or header["kind"] not in KINDS:
        fail("header_invalid")
    fields.uuid(header["scope_id"])
    require_int(header["version"], 1)
    require_int(header["epoch"], 1)
    fields.uuid(header["author"])
    fields.time(header["ts"])
    fields.b64u_bytes(header["salt"], SALT_BYTES)
    fields.b64u_bytes(header["nonce"], 12)
    return header


def _max_ct(_header: dict[str, object]) -> int:
    return MAX_CT_BYTES


FORMAT = signed.Format(check_header=check_header, derive_key=vault_key, sig_label=LABEL_VAULT_SIG, max_ct=_max_ct)


def new_header(
    *, id: str, scope: str, scope_id: str, kind: str, version: int, epoch: int, author: str, ts: str
) -> dict[str, object]:
    """The checked header fields without `salt` and `nonce` (`seal_item` draws those)."""
    found: dict[str, object] = {
        "v": VERSION,
        "alg": ALG,
        "id": id,
        "scope": scope,
        "scope_id": scope_id,
        "kind": kind,
        "version": version,
        "epoch": epoch,
        "author": author,
        "ts": ts,
    }
    return signed.check_fields(FORMAT, found)


def seal_item(
    scope_key: bytes,
    header_fields: object,
    body: bytes,
    author: Ed25519PrivateKey,
    *,
    fixed_salt_nonce: tuple[bytes, bytes] | None = None,
) -> dict[str, object]:
    """Encrypt the body JSON under the collection's scope key of the header's epoch and sign as the author."""
    return signed.seal(FORMAT, scope_key, header_fields, body, author, fixed_salt_nonce=fixed_salt_nonce)


def verify_item(record: object, author_sig_public: bytes) -> dict[str, object]:
    """Structure, header, size and signature without any key; returns the checked header."""
    return signed.verify(FORMAT, record, author_sig_public)[0]


def open_item(scope_key: bytes, record: object, author_sig_public: bytes) -> bytes:
    """`verify_item`, then decrypt."""
    return signed.open_(FORMAT, scope_key, record, author_sig_public)
