"""The sealed formats of a placed run (ADR-1776 section 5; rule E-92, ADR-1774 section 4: the hub opens nothing).

Every value names the placement it belongs to by its **fields** `F = {"operation_id", "placement_id", "session_id",
"source", "target", "v": 1}` (`placement_fields`): the source is the session's device, the target the device the hub
placed the VM on. A value of another placement, or for another device, does not open (`decrypt_failed`) or does not
verify (`signature_invalid`).

- **The order** (`seal_order`, `open_order`): the single-shot HPKE seal (RFC 9180, the suite of `crypto.hpke`) of the
  body `{"order": {...}}` to the target's certified X25519 device key, `info = P || "run-order\\0" || canonical(F)`.
  The order carries the run's parameters, the descriptor of the exported workspace (`bytes`, `parts`, `sha256`) and the
  transfer's data key `K` (32 random bytes): the header of the transfer never travels in clear.
  The source signs the sealed bytes with its Ed25519 device key,
  `Ed25519_source(P || "run-order-sig\\0" || canonical(F + {"sha256"}))` (`sign_order`, `verify_order`).
- **The parts** (`seal_part`, `open_part`): `nonce(12) || AES-256-GCM(K, piece, AAD = P || "run-part\\0" ||
  canonical(F + descriptor + {"part": i}))`, each piece at most `PART_BYTES`. A part of another index, transfer or
  placement does not open. The target takes the workspace only when every part opened in order and the whole matches
  `bytes` and `sha256` (`Assembler`).
- **The result** (`seal_result`, `open_result`): the HPKE seal of `{"result": {...}}` to the source's certified
  X25519 device key, `info = P || "run-result\\0" || canonical(F)`, signed by the target,
  `Ed25519_target(P || "run-result-sig\\0" || canonical(F + {"sha256"}))`.
- **The result files** of a run that names some (ADR-2488): the run's archive travels after the result as parts of the
  same form, sealed with a data key of its own; the key and the descriptor (`TRANSFER_KEYS`, `check_transfer`) are in
  the sealed result (`files_transfer`), so only the source opens them.

The keys are the devices' own, read from each runner's verified logs (`wiring._peer_keys`: the platform log, or the
membership log of the run's organization for an own device); the hub hands neither keys nor plaintext. A malformed or
unopenable value is a `CryptoError` of 04-crypto.md section 8.
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, cast

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto import aead, fields, hpke
from agent_runner.crypto.encoding import (
    P,
    b64u_decode,
    b64u_encode,
    body_json,
    canonical,
    parse_json,
    require_bytes,
    require_int,
    require_keys,
)
from agent_runner.crypto.errors import fail
from agent_runner.crypto.keys import ed25519_sign, ed25519_verify_b64u

VERSION = 1
LABEL_ORDER = b"run-order\x00"
LABEL_ORDER_SIG = b"run-order-sig\x00"
LABEL_PART = b"run-part\x00"
LABEL_RESULT = b"run-result\x00"
LABEL_RESULT_SIG = b"run-result-sig\x00"

PART_BYTES = 1024 * 1024
"""At most this many plaintext bytes per part (a part travels as fragments; the receiver bounds the whole record,
`agent_runner.runplace.stream.RECORD_MAX`)."""
PART_CT_BYTES = aead.NONCE_BYTES + PART_BYTES + aead.TAG_BYTES
"""The largest sealed part."""
WORKSPACE_BYTES = 64 * 1024**3
"""The largest exported workspace a placed run takes (the largest work VM disk of the sold classes is far above any
workspace a session holds; the bound only keeps a descriptor finite)."""
ORDER_BYTES = 192 * 1024
"""The largest sealed order (its command is at most `RUN_COMMAND_LIMIT`, its vault entries few)."""
RESULT_BYTES = 192 * 1024
"""The largest sealed result (the tail is at most `TAIL_CHARS` characters, at most four bytes each)."""
DATA_KEY_BYTES = aead.KEY_BYTES
FIELD_KEYS = frozenset({"operation_id", "placement_id", "session_id", "source", "target", "v"})
DESCRIPTOR_KEYS = frozenset({"bytes", "parts", "sha256"})
ORDER_KEYS = frozenset(
    {"command", "cpus", "cwd", "digest", "key", "kind", "task_id", "timeout_seconds", "vault", "workspace"}
)
OPTIONAL_KEYS = frozenset({"files", "model"})
"""`files` below; `model` true for a run that gets model access (ADR-2970): its models and limit are the hub's."""
FILES_KEYS = frozenset({"paths", "max_files", "max_bytes"})
"""The optional `files` of an order: the result files the run hands over (ADR-2488)."""
TRANSFER_KEYS = frozenset({"key", "archive"})
RESULT_KEYS = frozenset({"result"})


def digest(raw: bytes) -> str:
    """The b64u SHA-256 of `raw`."""
    return b64u_encode(hashlib.sha256(raw).digest())


def new_key() -> bytes:
    """A fresh data key `K` of one transfer."""
    return secrets.token_bytes(DATA_KEY_BYTES)


def placement_fields(
    *, placement_id: str, operation_id: str, session_id: str, source: str, target: str
) -> dict[str, object]:
    """The checked fields `F` of one placement (`header_invalid` for an ID that is no UUID). The source and the target
    may be one device: a run the hub places on the session's own device takes the same sealed path (rule E-92)."""
    return {
        "operation_id": fields.uuid(operation_id),
        "placement_id": fields.uuid(placement_id),
        "session_id": fields.uuid(session_id),
        "source": fields.uuid(source),
        "target": fields.uuid(target),
        "v": VERSION,
    }


def check_fields(value: object) -> dict[str, object]:
    found = require_keys(value, FIELD_KEYS)
    fields.literal(found["v"], VERSION)
    return placement_fields(
        placement_id=cast(str, found["placement_id"]),
        operation_id=cast(str, found["operation_id"]),
        session_id=cast(str, found["session_id"]),
        source=cast(str, found["source"]),
        target=cast(str, found["target"]),
    )


def descriptor(value: object) -> dict[str, object]:
    """The checked descriptor `{"bytes", "parts", "sha256"}` of an exported workspace (`header_invalid`): at least one
    byte, at most `WORKSPACE_BYTES`, exactly as many parts as `PART_BYTES` each gives."""
    found = require_keys(value, DESCRIPTOR_KEYS)
    size = require_int(found["bytes"], 1, WORKSPACE_BYTES)
    parts = require_int(found["parts"], 1, WORKSPACE_BYTES)
    if parts != -(-size // PART_BYTES):
        fail("header_invalid")
    sha = found["sha256"]
    if not isinstance(sha, str):
        fail("header_invalid")
    require_bytes(b64u_decode(sha), 32)
    return {"bytes": size, "parts": parts, "sha256": sha}


# -- the order -------------------------------------------------------------------------------------------------------


def _order_info(placement: Mapping[str, object]) -> bytes:
    return P + LABEL_ORDER + canonical(check_fields(placement))


def check_order(value: object) -> dict[str, object]:
    """The order's body as `seal_order` writes it (`header_invalid` for any other form)."""
    # absent for a run without result files or without model access
    named = {name for name in OPTIONAL_KEYS if isinstance(value, dict) and value.get(name) is not None}
    found = require_keys(value, ORDER_KEYS | named)
    if "model" in named and found["model"] is not True:
        fail("header_invalid")
    files = found.get("files")
    if files is not None:
        asked = require_keys(files, FILES_KEYS)
        if not isinstance(asked["paths"], list) or not all(isinstance(path, str) for path in asked["paths"]):
            fail("header_invalid")
        require_int(asked["max_files"], 1, WORKSPACE_BYTES)
        require_int(asked["max_bytes"], 1, WORKSPACE_BYTES)
    for name in ("command", "cwd", "kind", "digest"):
        if not isinstance(found[name], str) or not found[name]:
            fail("header_invalid")
    fields.uuid(found["task_id"])
    require_int(found["cpus"], 1, 64)
    require_int(found["timeout_seconds"], 1, 86400)
    if not isinstance(found["vault"], list):
        fail("header_invalid")
    require_bytes(b64u_decode(found["key"]), DATA_KEY_BYTES)
    found["workspace"] = descriptor(found["workspace"])
    return found


def seal_order(
    target_kem: bytes,
    placement: Mapping[str, object],
    order: Mapping[str, object],
    *,
    ephemeral: X25519PrivateKey | None = None,
) -> bytes:
    """`enc || ct` of the order to the target's device key (`size_exceeded` above `ORDER_BYTES`)."""
    sealed = hpke.seal(target_kem, _order_info(placement), body_json({"order": check_order(dict(order))}), ephemeral)
    if len(sealed) > ORDER_BYTES:
        fail("size_exceeded")
    return sealed


def open_order(target_key: X25519PrivateKey, placement: Mapping[str, object], sealed: bytes) -> dict[str, object]:
    """The order at the target (`hpke_short`, `decrypt_failed`, `size_exceeded`, `header_invalid`)."""
    if len(sealed) > ORDER_BYTES:
        fail("size_exceeded")
    body = require_keys(parse_json(hpke.open_(target_key, _order_info(placement), sealed)), frozenset({"order"}))
    return check_order(body["order"])


def _signed_text(label: bytes, placement: Mapping[str, object], sealed: bytes) -> bytes:
    return P + label + canonical({**check_fields(placement), "sha256": digest(sealed)})


def sign_order(source_key: Ed25519PrivateKey, placement: Mapping[str, object], sealed: bytes) -> str:
    return b64u_encode(ed25519_sign(source_key, _signed_text(LABEL_ORDER_SIG, placement, sealed)))


def verify_order(source_public: bytes, placement: Mapping[str, object], sealed: bytes, sig: object) -> None:
    """The target's check that the source device sealed this order (`signature_invalid`)."""
    ed25519_verify_b64u(source_public, sig, _signed_text(LABEL_ORDER_SIG, placement, sealed))


# -- the parts of the exported workspace -----------------------------------------------------------------------------


def _part_aad(placement: Mapping[str, object], workspace: Mapping[str, object], index: int) -> bytes:
    return P + LABEL_PART + canonical({**check_fields(placement), **descriptor(workspace), "part": index})


def seal_part(
    key: bytes, placement: Mapping[str, object], workspace: Mapping[str, object], index: int, piece: bytes
) -> bytes:
    """Part `index` of the workspace transfer (`header_invalid` for an index the descriptor does not name or a piece
    out of bounds: every piece but the last is exactly `PART_BYTES`)."""
    found = descriptor(workspace)
    parts, size = cast(int, found["parts"]), cast(int, found["bytes"])
    expected = PART_BYTES if index < parts - 1 else size - PART_BYTES * (parts - 1)
    if not 0 <= index < parts or len(piece) != expected:
        fail("header_invalid")
    return aead.seal_blob(require_bytes(key, DATA_KEY_BYTES), piece, _part_aad(placement, found, index))


def open_part(
    key: bytes, placement: Mapping[str, object], workspace: Mapping[str, object], index: int, part: bytes
) -> bytes:
    """The plaintext of part `index` (`size_exceeded`, `header_invalid`, `decrypt_failed`)."""
    found = descriptor(workspace)
    if len(part) > PART_CT_BYTES:
        fail("size_exceeded")
    if not 0 <= index < cast(int, found["parts"]):
        fail("header_invalid")
    return aead.open_blob(require_bytes(key, DATA_KEY_BYTES), part, _part_aad(placement, found, index))


@dataclass
class Assembler:
    """The target's check of the whole transfer while it writes the parts in order: `add` takes the next part only,
    and `done` holds once every part came and the whole matches `bytes` and `sha256` (`header_invalid` otherwise)."""

    key: bytes
    placement: Mapping[str, object]
    workspace: Mapping[str, object]
    next: int = 0
    size: int = 0
    hasher: Any = field(default_factory=hashlib.sha256)

    def add(self, index: int, part: bytes) -> bytes:
        if index != self.next:
            fail("header_invalid")
        piece = open_part(self.key, self.placement, self.workspace, index, part)
        self.next += 1
        self.size += len(piece)
        self.hasher.update(piece)
        return piece

    def complete(self) -> bool:
        return self.next == cast(int, descriptor(self.workspace)["parts"])

    def done(self) -> None:
        found = descriptor(self.workspace)
        whole = b64u_encode(self.hasher.digest())
        if not self.complete() or self.size != found["bytes"] or whole != found["sha256"]:
            fail("header_invalid")


# -- the result ------------------------------------------------------------------------------------------------------


def _result_info(placement: Mapping[str, object]) -> bytes:
    return P + LABEL_RESULT + canonical(check_fields(placement))


def seal_result(
    source_kem: bytes,
    placement: Mapping[str, object],
    result: Mapping[str, object],
    *,
    ephemeral: X25519PrivateKey | None = None,
) -> bytes:
    """`enc || ct` of the run's result to the source's device key (`size_exceeded` above `RESULT_BYTES`)."""
    sealed = hpke.seal(source_kem, _result_info(placement), body_json({"result": dict(result)}), ephemeral)
    if len(sealed) > RESULT_BYTES:
        fail("size_exceeded")
    return sealed


def open_result(source_key: X25519PrivateKey, placement: Mapping[str, object], sealed: bytes) -> dict[str, object]:
    if len(sealed) > RESULT_BYTES:
        fail("size_exceeded")
    body = require_keys(parse_json(hpke.open_(source_key, _result_info(placement), sealed)), RESULT_KEYS)
    found = body["result"]
    if not isinstance(found, dict):
        fail("header_invalid")
    return cast(dict[str, object], found)


def check_transfer(value: object) -> tuple[bytes, dict[str, object]]:
    """The data key and the descriptor of the result files' transfer (`header_invalid`)."""
    found = require_keys(value, TRANSFER_KEYS)
    return require_bytes(b64u_decode(found["key"]), DATA_KEY_BYTES), descriptor(found["archive"])


def sign_result(target_key: Ed25519PrivateKey, placement: Mapping[str, object], sealed: bytes) -> str:
    return b64u_encode(ed25519_sign(target_key, _signed_text(LABEL_RESULT_SIG, placement, sealed)))


def verify_result(target_public: bytes, placement: Mapping[str, object], sealed: bytes, sig: object) -> None:
    """The source's check that the placed device sealed this result (`signature_invalid`)."""
    ed25519_verify_b64u(target_public, sig, _signed_text(LABEL_RESULT_SIG, placement, sealed))
