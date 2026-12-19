"""The sealed body of a deploy target (ADR-849 section 4, 04-crypto.md section 4.4b), reference functions.

A deploy target keeps its label, repository, environment, branch, gate target and the reader's private key in a record
of the form of a credential record (04-crypto.md section 4.4, `agent_hub.crypto.signed`) sealed under the workgroup
key: `ct = AES-GCM(k_target, body, AAD = canonical(header))` with `k_target = HKDF(WK_e, salt = header.salt,
info = P || "deploy-target")`, and `sig = Ed25519_author(P || "deploy-target-sig\\0" || canonical(header) || ct_raw)`.
The header is `{v, alg, id, wg, epoch, author, ts, salt, nonce}`: `id` the target's ID, `wg` its workgroup, `epoch` the
workgroup key's epoch the record is sealed under, `author` the member who wrote it.

The hub checks the form and the author's signature (`verify_target`) and opens nothing; the web client and the agent
tool open it with the workgroup key (`open_target`) and check the body with `check_body`.
"""

from __future__ import annotations

import json
import re

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_hub.crypto import fields, signed
from agent_hub.crypto.encoding import P, b64u_decode, require_bytes, require_int, require_keys
from agent_hub.crypto.errors import fail
from agent_hub.crypto.kdf import KEY_BYTES, SALT_BYTES, hkdf

VERSION = 1
ALG = "A256GCM-HKDF"
HEADER_KEYS = frozenset({"v", "alg", "id", "wg", "epoch", "author", "ts", "salt", "nonce"})
DEPLOY_TARGET = b"deploy-target"
"""Info label of `k_target` (without the prefix P)."""
LABEL_TARGET_SIG = b"deploy-target-sig\x00"
MAX_EPOCH = 2**31 - 1
"""The `epoch` bound of `contracts/common.json` (an `integer` column)."""
MAX_CT_BYTES = 4096
"""The sealed body of one target (the `ct` bound of the record of `contracts/api/deploy-targets-create.request.json`)"""

BODY_KEYS = frozenset({"label", "repository", "environment", "branch", "target", "reader_sk"})
OPTIONAL_BODY_KEYS = frozenset({"release"})
REPOSITORY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
"""The form of a repository the receiving device's gate accepts (ADR-849's device protocol)."""
TARGET_RE = re.compile(r"[a-z0-9][a-z0-9.-]{0,62}(/[a-z0-9@][a-z0-9.@-]{0,62}){1,3}")
"""The form of a target string the receiving device's gate accepts (ADR-849 section 4)."""
MAX_LABEL = 100
RELEASE_REPOSITORY = "DFXswiss/agent"
RELEASE_TARGET = "agent-core/agent-hub"
"""The one target whose gate may run the one-step release (`dfx-agent-release-v1`, ADR-1821)."""


def target_key(workgroup_key: bytes, salt: bytes) -> bytes:
    """`k_target = HKDF(WK_e, salt=header.salt, info=P||"deploy-target")`."""
    require_bytes(workgroup_key, KEY_BYTES)
    return hkdf(workgroup_key, P + DEPLOY_TARGET, salt=require_bytes(salt, SALT_BYTES))


def check_header(value: object) -> dict[str, object]:
    """Exact key set, `v`, `alg` and value formats."""
    header = fields.header_dict(value, HEADER_KEYS)
    fields.literal(header["v"], VERSION)
    fields.literal(header["alg"], ALG)
    fields.uuid(header["id"])
    fields.uuid(header["wg"])
    require_int(header["epoch"], 1, MAX_EPOCH)
    fields.uuid(header["author"])
    fields.time(header["ts"])
    fields.b64u_bytes(header["salt"], SALT_BYTES)
    fields.b64u_bytes(header["nonce"], 12)
    return header


def _max_ct(_header: dict[str, object]) -> int:
    return MAX_CT_BYTES


FORMAT = signed.Format(check_header=check_header, derive_key=target_key, sig_label=LABEL_TARGET_SIG, max_ct=_max_ct)


def new_header(*, id: str, wg: str, epoch: int, author: str, ts: str) -> dict[str, object]:
    """The checked header fields without `salt` and `nonce` (`seal_target` draws those)."""
    found: dict[str, object] = {
        "v": VERSION,
        "alg": ALG,
        "id": id,
        "wg": wg,
        "epoch": epoch,
        "author": author,
        "ts": ts,
    }
    return signed.check_fields(FORMAT, found)


def seal_target(
    workgroup_key: bytes,
    header_fields: object,
    body: bytes,
    author: Ed25519PrivateKey,
    *,
    fixed_salt_nonce: tuple[bytes, bytes] | None = None,
) -> dict[str, object]:
    """Encrypt the body JSON under the workgroup key of the header's epoch and sign as the author."""
    return signed.seal(FORMAT, workgroup_key, header_fields, body, author, fixed_salt_nonce=fixed_salt_nonce)


def verify_target(record: object, author_sig_public: bytes) -> dict[str, object]:
    """Structure, header, size and signature without any key (what the hub checks); returns the checked header."""
    return signed.verify(FORMAT, record, author_sig_public)[0]


def open_target(workgroup_key: bytes, record: object, author_sig_public: bytes) -> dict[str, object]:
    """`verify_target`, decrypt, then `check_body`; returns the body."""
    plaintext = signed.open_(FORMAT, workgroup_key, record, author_sig_public)
    try:
        body = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        body = None
    return check_body(body)


def check_body(value: object) -> dict[str, object]:
    """The body of a target: `{label, repository, environment, branch, target, reader_sk, release?}`.

    `environment` is `prd` and `branch` `main` (ADR-849 Q5), `repository` and `target` have the gate's forms,
    `reader_sk` is the 32-byte X25519 private key of the reader (b64u), `label` a printable name of at most 100
    characters, and `release` (optional, true) marks the one target whose gate runs the one-step release of
    DFXswiss/agent, whose proposals may be `dfx-agent-release-v1` texts (the mark of ADR-1821: only with
    `DFXswiss/agent` and `agent-core/agent-hub`, a hint for the browser that decides nothing). Anything else is
    `header_invalid`.
    """
    if not isinstance(value, dict):
        fail("header_invalid")
    optional = OPTIONAL_BODY_KEYS & set(value)
    data = require_keys({key: item for key, item in value.items() if key not in optional}, BODY_KEYS)
    label = data["label"]
    if not isinstance(label, str) or not 1 <= len(label) <= MAX_LABEL or not label.isprintable():
        fail("header_invalid")
    if data["environment"] != "prd" or data["branch"] != "main":
        fail("header_invalid")
    for key, pattern in (("repository", REPOSITORY_RE), ("target", TARGET_RE)):
        found = data[key]
        if not isinstance(found, str) or pattern.fullmatch(found) is None:
            fail("header_invalid")
    if not isinstance(data["reader_sk"], str) or len(b64u_decode(data["reader_sk"])) != 32:
        fail("header_invalid")
    if optional:
        release = value["release"]
        if release is not True or (data["repository"], data["target"]) != (RELEASE_REPOSITORY, RELEASE_TARGET):
            fail("header_invalid")
    return dict(value)
