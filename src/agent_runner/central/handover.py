"""The sealed formats of an operation handed to a central executor (ADR-538 section 4b; 04-crypto.md sections 4.15f
and 4.15g).

The central executor and the session's runner use this module; the hub carries only what it seals and holds no key.
Nothing calls it for an operation yet: the routes, the relay and the archive channel come with the later steps of P4.

- **The boot key, signed by the session's runner** (`sign_boot`, `verify_boot`):
  `boot_sig = Ed25519_device(P || "handover-boot\\0" || canonical({"boot_key", "operation_id", "session_id"}))`.
- **The result** (`seal_result`, `open_result`): the single-shot HPKE seal of body JSON `{"result", "type"}` to the
  boot key (`recipient` `"boot"`) or to the executor's own device key (its device ID), empty AAD,
  `info = P || "central-result\\0" || canonical({"executor", "operation_id", "recipient", "session_id", "v": 1})`.
- **The pre-check answer and the git metadata answer** (`seal_answer`, `open_answer`): sealed to the device key of
  the session's runner, `info = P || "central-check\\0"` or `P || "central-gitstate\\0"` with
  `canonical({"executor", "operation_id", "session_id", "v": 1})`; body `{"data", "outcome"}` or
  `{"base_sha", "merge_prep", "modes_kept", "workspace_digest"}`.
- **The executor's signatures** (`sign_answer`, `verify_answer`, `sign_part`, `verify_part`):
  `Ed25519_executor(P || "central-answer-sig\\0" || canonical({"executor", "kind", "operation_id", "session_id",
  "sha256", "v": 1}))` over every value it gives the session's device (`kind` `check`, `gitstate`, `result` or `key`)
  and `P || "archive-channel\\0"` with `part` added over each part of the archive channel; `sha256` is the b64u
  SHA-256 of the sealed bytes.
- **The chunked form** (`transfer_header`, `seal_key`, `open_key`, `seal_parts`, `open_parts`): one data key `K` per
  transfer, sealed once to each recipient under `info = P || "transfer-key\\0" || canonical(header + {"recipient"})`,
  and parts `nonce(12) || AES-256-GCM(K, part, AAD = P || "transfer-part\\0" || canonical(header + {"part": i}))` of
  at most 1 MiB each; the receiver takes the plaintext only when every part opened in order and the whole matches
  `bytes` and `sha256`.
- **The header never travels in clear** (`header_of`, `open_described_key`, `envelope`, `open_envelope`): its
  `bytes`, `parts` and `sha256` travel inside the seal that names the transfer, the key item of `K` next to them.
  Downwards that is the result sealed to the boot key (`{"archive": ...}` or `{"large": ...}`) or the git metadata
  answer sealed to the runner's device key (`{"large": ...}`); upwards the item sealed to the named executor, whose
  body carries `transfer` = `{"bytes", "key", "kind", "parts", "sha256"}`, the descriptor with its kind and the key
  item. A descriptor that does not belong to its key item does not open it (`decrypt_failed`).
- **An item sealed to the central executor** (`seal_item`, `open_item`): the content once under a fresh data key,
  `nonce(12) || AES-256-GCM(K, body, AAD = P || "central-item\\0" || canonical(fields))`, and `K` to the named
  executor's device key under `info = P || "central-item-key\\0" || canonical(fields + {"executor"})`.

Every refusal of a malformed or unopenable value is a `CryptoError` of 04-crypto.md section 8 (`header_invalid`,
`non_ascii`, `size_exceeded`, `hpke_short`, `decrypt_failed`, `signature_invalid`); an item that opens but names another
operation, session or executor is `ItemRefused` with `params_invalid` (04-crypto.md section 4.15g, "At the executor").
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Collection, Sequence
from typing import cast

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto import aead, fields, hpke
from agent_runner.crypto.central import MAX_SEQ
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
LABEL_BOOT = b"handover-boot\x00"
LABEL_RESULT = b"central-result\x00"
LABEL_CHECK = b"central-check\x00"
LABEL_GITSTATE = b"central-gitstate\x00"
LABEL_ANSWER_SIG = b"central-answer-sig\x00"
LABEL_CHANNEL = b"archive-channel\x00"
LABEL_TRANSFER_KEY = b"transfer-key\x00"
LABEL_TRANSFER_PART = b"transfer-part\x00"
LABEL_ITEM = b"central-item\x00"
LABEL_ITEM_KEY = b"central-item-key\x00"

BOOT = "boot"
"""`recipient` of a seal to the guest's boot key."""
ANSWER_LABELS = {"check": LABEL_CHECK, "gitstate": LABEL_GITSTATE}
"""The answers sealed to the device key of the session's runner, by the relay's kind."""
ANSWER_KEYS = {
    "check": frozenset({"data", "outcome"}),
    "gitstate": frozenset({"base_sha", "merge_prep", "modes_kept", "workspace_digest"}),
}
SIGNED_KINDS = frozenset({"check", "gitstate", "result", "key"})
"""The kinds of `central-answer-sig`: the relay's kinds and `key`, a key item of a data key."""
RESULT_KEYS = frozenset({"result", "type"})
DESCRIPTOR_KEYS = frozenset({"bytes", "parts", "sha256"})
DOWN_KINDS = frozenset({"checkout", "bundle", "merge_base", "result", "gitstate", "ci_head"})
UP_KINDS = frozenset({"commit_snapshot", "workspace_listing", "gitstate", "ci_image", "vm_image"})
"""`ci_head` and `ci_image` are the head archive and the image archive of a central image build (ADR-538 section 4c
point 4): the build ID takes the place of the operation and the device of the build's placement that of the session
(`agent_runner.central.builds.build_header`). `vm_image` is the image of the VMs a build device uploads to the build's
executor in the same form (ADR-2020 D-2020-8, ML-05 part 2 step 2, `agent_runner.central.archive`). The branch
keeper's kinds `keeper_export` and `keeper_import` are gone with the keeper (ADR-1316 P9a): nothing ever produced them
(ADR-1316 D-4 gave the keeper's merge commit to no executor), so a header that names one is `header_invalid`."""
HEADER_KEYS = frozenset({"bytes", "direction", "kind", "operation_id", "parts", "session_id", "sha256", "v"})
ITEM_KINDS = {"params": "guest", "gitstate": "runner"}
"""The kinds of an item sealed to the central executor and the sender each names."""
ITEM_BODY_KEYS = {"params": frozenset({"params"}), "gitstate": ANSWER_KEYS["gitstate"]}
ITEM_BODY_FORMS = {
    "params": (ITEM_BODY_KEYS["params"], ITEM_BODY_KEYS["params"] | {"transfer"}),
    "gitstate": (ITEM_BODY_KEYS["gitstate"], frozenset({"transfer"})),
}
"""The key sets an item body may have: with `transfer`, the envelope of an upward transfer."""
LARGE_KEYS = frozenset({"large"})
"""The body of a git metadata answer above the relay's bound: its descriptor only."""
ENVELOPE_KEYS = frozenset({"bytes", "key", "kind", "parts", "sha256"})
"""The envelope of an upward transfer inside an item: its descriptor with its kind, and the key item of `K`."""
ITEM_TRANSFER_KINDS = {
    "params": frozenset({"commit_snapshot", "workspace_listing"}),
    "gitstate": frozenset({"gitstate"}),
}
"""The upward transfers each item kind names in its envelope (`transfer`)."""
ITEM_FIELD_KEYS = frozenset({"kind", "operation_id", "sender", "session_id", "v"})
ITEM_KEYS = frozenset({"content", "fields", "keys"})
ITEM_KEY_ENTRY_KEYS = frozenset({"device", "sealed", "seq"})

PART_BYTES = 1024 * 1024
"""At most this many plaintext bytes per part of the chunked form."""
PART_CT_BYTES = aead.NONCE_BYTES + PART_BYTES + aead.TAG_BYTES
"""The largest sealed part."""
RELAY_BYTES = 256 * 1024
"""The bound of one value of the hub's transfer relay, measured on the value as it travels: the b64u text of a seal
(a result, an answer, a key item) or of an item's sealed content (`encoded_bytes`), never on its raw bytes."""
RESULT_BYTES = 64 * 1024 * 1024
"""The largest result and the largest git metadata in the chunked form."""
ARCHIVE_BYTES = 512 * 1024 * 1024
IMAGE_BYTES = 64 * 1024**3
"""The largest image archive of a central image build (the largest `max_bytes` of a build rule, ADR-538 section 4c),
and the largest image of the VMs (the largest `max_bytes` of `contracts/api/device-images.response.json`)."""
"""The largest archive (05-runner.md section 12.1)."""
IMAGE_KINDS = frozenset({"ci_image", "vm_image"})
"""The kinds bounded by `IMAGE_BYTES` instead of `ARCHIVE_BYTES`."""
DATA_KEY_BYTES = aead.KEY_BYTES


class ItemRefused(Exception):
    """An item that opens but is not one for this operation, session and executor: `params_invalid`."""

    def __init__(self) -> None:
        super().__init__("params_invalid")
        self.code = "params_invalid"


def digest(raw: bytes) -> str:
    """The b64u SHA-256 the signatures and the chunked form name."""
    return b64u_encode(hashlib.sha256(raw).digest())


def one_of(value: object, names: Collection[str]) -> str:
    """`value` when it is a text among `names`, else `header_invalid`: a kind or a direction of any other type (a list,
    a dict, a number) is refused before it is looked up."""
    if not isinstance(value, str) or value not in names:
        fail("header_invalid")
    return value


def encoded_bytes(sealed: bytes) -> int:
    """The size of a sealed value as it travels: the length of its b64u text (4 characters per 3 bytes, no padding)."""
    return -(-len(sealed) * 4 // 3)


def in_relay(sealed: bytes) -> bool:
    """Whether a sealed result, answer or key item travels through the hub's transfer relay as it is: its b64u text is
    at most `RELAY_BYTES`; a larger one takes the chunked form (a result `{"large"}` or `{"archive"}`, a git metadata
    answer `{"large"}`, 04-crypto.md section 4.15f)."""
    return encoded_bytes(sealed) <= RELAY_BYTES


def new_key() -> bytes:
    """A data key `K` of 32 random bytes, drawn for one transfer or one item and never used for another."""
    return secrets.token_bytes(DATA_KEY_BYTES)


# -- the boot key, signed by the session's runner -------------------------------------------------------------------


def _boot_text(boot_key: str, operation_id: str, session_id: str) -> bytes:
    body = {
        "boot_key": fields.b64u_bytes(boot_key, hpke.ENC_BYTES),
        "operation_id": fields.uuid(operation_id),
        "session_id": fields.uuid(session_id),
    }
    return P + LABEL_BOOT + canonical(body)


def sign_boot(device: Ed25519PrivateKey, *, boot_key: str, operation_id: str, session_id: str) -> str:
    """`boot_sig` of a registration or a request for re-delivery, signed with the device key of the session's runner
    (`header_invalid` for a malformed key or ID)."""
    return b64u_encode(ed25519_sign(device, _boot_text(boot_key, operation_id, session_id)))


def verify_boot(device_public: bytes, *, boot_key: str, operation_id: str, session_id: str, boot_sig: object) -> None:
    """The executor's check of `boot_sig` with the key of exactly the named device (`signature_invalid`)."""
    ed25519_verify_b64u(device_public, boot_sig, _boot_text(boot_key, operation_id, session_id))


# -- the result, sealed to the boot key -----------------------------------------------------------------------------


def result_fields(*, executor: str, operation_id: str, session_id: str, recipient: str) -> dict[str, object]:
    """The fields a result is bound to: `recipient` `"boot"` for the guest, the executor's device ID for its own copy
    (`header_invalid` otherwise)."""
    return {
        "executor": fields.uuid(executor),
        "operation_id": fields.uuid(operation_id),
        "recipient": recipient if recipient == BOOT else fields.uuid(recipient),
        "session_id": fields.uuid(session_id),
        "v": VERSION,
    }


def result_info(result_fields_: dict[str, object]) -> bytes:
    return P + LABEL_RESULT + canonical(result_fields_)


def seal_result(
    recipient_public: bytes,
    result_fields_: dict[str, object],
    *,
    op_type: str,
    result: object,
    ephemeral: X25519PrivateKey | None = None,
) -> bytes:
    """`enc || ct` of the whole result of an operation of `op_type` (`ephemeral` only for the vectors)."""
    plaintext = body_json({"result": result, "type": fields.kind(op_type)})
    return hpke.seal(recipient_public, result_info(result_fields_), plaintext, ephemeral)


def open_result(recipient: X25519PrivateKey, result_fields_: dict[str, object], sealed: bytes) -> tuple[str, object]:
    """`(type, result)` of a sealed result (`hpke_short`, `decrypt_failed`; `header_invalid` for another body)."""
    found = require_keys(parse_json(hpke.open_(recipient, result_info(result_fields_), sealed)), RESULT_KEYS)
    return fields.kind(found["type"]), found["result"]


def descriptor(value: object, ceiling: int) -> dict[str, object]:
    """The `{"bytes", "parts", "sha256"}` a sealed result names in place of an archive or of a large result."""
    found = require_keys(value, DESCRIPTOR_KEYS)
    size = require_int(found["bytes"], 1, ceiling)
    require_int(found["parts"], -(-size // PART_BYTES), size)
    fields.b64u_bytes(found["sha256"], 32)
    return found


# -- the pre-check answer and the git metadata answer ----------------------------------------------------------------


def answer_fields(*, executor: str, operation_id: str, session_id: str) -> dict[str, object]:
    return {
        "executor": fields.uuid(executor),
        "operation_id": fields.uuid(operation_id),
        "session_id": fields.uuid(session_id),
        "v": VERSION,
    }


def _answer_info(kind: str, answer_fields_: dict[str, object]) -> bytes:
    return P + ANSWER_LABELS[one_of(kind, ANSWER_LABELS)] + canonical(answer_fields_)


def seal_answer(
    device_public: bytes,
    kind: str,
    answer_fields_: dict[str, object],
    body: dict[str, object],
    *,
    ephemeral: X25519PrivateKey | None = None,
) -> bytes:
    """`enc || ct` of a pre-check answer (`kind` `check`) or a git metadata answer (`gitstate`) to the device key of
    the session's runner (`header_invalid` for another kind or body; `size_exceeded` for a pre-check answer whose
    encoded seal is above `RELAY_BYTES`, which has no chunked form yet)."""
    info = _answer_info(kind, answer_fields_)
    sealed = hpke.seal(device_public, info, body_json(_answer_body(kind, body)), ephemeral)
    _check_size(kind, sealed)
    return sealed


def _check_size(kind: str, sealed: bytes) -> None:
    """A pre-check answer travels only through the relay: above its bound it is `size_exceeded`."""
    if kind == "check" and not in_relay(sealed):
        fail("size_exceeded")


def _answer_body(kind: str, body: object) -> dict[str, object]:
    """A pre-check answer `{"data", "outcome"}`; a git metadata answer of the four values, or `{"large": {"bytes",
    "parts", "sha256"}}` for one above the relay's bound, whose key item travels next to the seal (`header_invalid`)."""
    if kind == "gitstate" and isinstance(body, dict) and set(body) == LARGE_KEYS:
        descriptor(body["large"], RESULT_BYTES)
        return body
    return require_keys(body, ANSWER_KEYS[kind])


def open_answer(
    device: X25519PrivateKey, kind: str, answer_fields_: dict[str, object], sealed: bytes
) -> dict[str, object]:
    """The body of an answer sealed to this device (`size_exceeded` for a pre-check answer above the relay's bound,
    checked before it is opened; `hpke_short`, `decrypt_failed`, `header_invalid`)."""
    info = _answer_info(kind, answer_fields_)
    _check_size(kind, sealed)
    return _answer_body(kind, parse_json(hpke.open_(device, info, sealed)))


# -- the executor's signatures ---------------------------------------------------------------------------------------


def _answer_text(executor: str, kind: str, operation_id: str, session_id: str, sealed: bytes) -> bytes:
    body = {
        "executor": fields.uuid(executor),
        "kind": one_of(kind, SIGNED_KINDS),
        "operation_id": fields.uuid(operation_id),
        "session_id": fields.uuid(session_id),
        "sha256": digest(sealed),
        "v": VERSION,
    }
    return P + LABEL_ANSWER_SIG + canonical(body)


def sign_answer(
    executor_key: Ed25519PrivateKey, *, executor: str, kind: str, operation_id: str, session_id: str, sealed: bytes
) -> str:
    """`sig` of a value the executor gives the session's device (`kind` `check`, `gitstate`, `result` or `key`)."""
    return b64u_encode(ed25519_sign(executor_key, _answer_text(executor, kind, operation_id, session_id, sealed)))


def verify_answer(
    executor_public: bytes, *, executor: str, kind: str, operation_id: str, session_id: str, sealed: bytes, sig: object
) -> None:
    """The runner's check with the executor's key of its verified platform log (`signature_invalid`: the value is
    lost)."""
    ed25519_verify_b64u(executor_public, sig, _answer_text(executor, kind, operation_id, session_id, sealed))


def _part_text(*, executor: str, kind: str, operation_id: str, session_id: str, index: int, part: bytes) -> bytes:
    body = {
        "executor": fields.uuid(executor),
        "kind": one_of(kind, DOWN_KINDS | UP_KINDS),
        "operation_id": fields.uuid(operation_id),
        "part": require_int(index, 0, ARCHIVE_BYTES),
        "session_id": fields.uuid(session_id),
        "sha256": digest(part),
        "v": VERSION,
    }
    return P + LABEL_CHANNEL + canonical(body)


def sign_part(
    executor_key: Ed25519PrivateKey,
    *,
    executor: str,
    kind: str,
    operation_id: str,
    session_id: str,
    index: int,
    part: bytes,
) -> str:
    """The signature of an answer of the archive channel that carries part `index` of a transfer of `kind`."""
    text = _part_text(
        executor=executor, kind=kind, operation_id=operation_id, session_id=session_id, index=index, part=part
    )
    return b64u_encode(ed25519_sign(executor_key, text))


def verify_part(
    executor_public: bytes,
    *,
    executor: str,
    kind: str,
    operation_id: str,
    session_id: str,
    index: int,
    part: bytes,
    sig: object,
) -> None:
    """The runner's check of a part of the archive channel (`signature_invalid`: the part is lost)."""
    text = _part_text(
        executor=executor, kind=kind, operation_id=operation_id, session_id=session_id, index=index, part=part
    )
    ed25519_verify_b64u(executor_public, sig, text)


# -- the chunked form of a large archive, result or git metadata -----------------------------------------------------


def transfer_header(
    *, direction: object, kind: object, operation_id: str, session_id: str, size: int, parts: int, sha256: str
) -> dict[str, object]:
    """The checked header of one transfer (`header_invalid`): `direction` `down` or `up` with a kind of it, at least
    one byte, as many parts as 1 MiB each needs at least and at most one per byte, a result or git metadata at most 64
    MiB, an archive at most 512 MiB."""
    direction = one_of(direction, ("down", "up"))
    kind = one_of(kind, DOWN_KINDS if direction == "down" else UP_KINDS)
    ceiling = RESULT_BYTES if kind in ("result", "gitstate") else IMAGE_BYTES if kind in IMAGE_KINDS else ARCHIVE_BYTES
    found = descriptor({"bytes": size, "parts": parts, "sha256": sha256}, ceiling)
    return {
        **found,
        "direction": direction,
        "kind": kind,
        "operation_id": fields.uuid(operation_id),
        "session_id": fields.uuid(session_id),
        "v": VERSION,
    }


def check_header(value: object) -> dict[str, object]:
    """A header as `transfer_header` makes it (`header_invalid` for any other form)."""
    found = require_keys(value, HEADER_KEYS)
    fields.literal(found["v"], VERSION)
    return transfer_header(
        direction=found["direction"],
        kind=found["kind"],
        operation_id=cast(str, found["operation_id"]),
        session_id=cast(str, found["session_id"]),
        size=cast(int, found["bytes"]),
        parts=cast(int, found["parts"]),
        sha256=cast(str, found["sha256"]),
    )


def _key_info(header: dict[str, object], recipient: str) -> bytes:
    checked = check_header(header)
    named = recipient if recipient == BOOT else fields.uuid(recipient)
    return P + LABEL_TRANSFER_KEY + canonical({**checked, "recipient": named})


def seal_key(
    recipient_public: bytes,
    header: dict[str, object],
    recipient: str,
    key: bytes,
    *,
    ephemeral: X25519PrivateKey | None = None,
) -> bytes:
    """`enc || ct` of the data key `K` of a transfer for one recipient: `"boot"`, or a device ID (the session's runner
    for a downward `gitstate`, the central executor upwards and for its own copy)."""
    return hpke.seal(recipient_public, _key_info(header, recipient), require_bytes(key, DATA_KEY_BYTES), ephemeral)


def open_key(recipient_key: X25519PrivateKey, header: dict[str, object], recipient: str, sealed: bytes) -> bytes:
    """`K` of a key item (`hpke_short`, `decrypt_failed`; `header_invalid` for a plaintext that is no data key)."""
    return require_bytes(hpke.open_(recipient_key, _key_info(header, recipient), sealed), DATA_KEY_BYTES)


def header_of(
    value: object, *, direction: object, kind: object, operation_id: str, session_id: str
) -> dict[str, object]:
    """The header of a transfer from the descriptor `{"bytes", "parts", "sha256"}` a seal names it with
    (`header_invalid` for another form): the header never travels in clear."""
    found = require_keys(value, DESCRIPTOR_KEYS)
    return transfer_header(
        direction=direction,
        kind=kind,
        operation_id=operation_id,
        session_id=session_id,
        size=cast(int, found["bytes"]),
        parts=cast(int, found["parts"]),
        sha256=cast(str, found["sha256"]),
    )


def open_described_key(
    recipient_key: X25519PrivateKey,
    value: object,
    sealed_key: bytes,
    *,
    direction: str,
    kind: str,
    operation_id: str,
    session_id: str,
    recipient: str,
) -> tuple[dict[str, object], bytes]:
    """`(header, K)` of a transfer whose descriptor a seal names and whose key item travels next to it: an archive or a
    large result named in a result, a large git metadata answer (`decrypt_failed` when descriptor and key item do not
    belong together)."""
    header = header_of(value, direction=direction, kind=kind, operation_id=operation_id, session_id=session_id)
    return header, open_key(recipient_key, header, recipient, sealed_key)


def envelope(header: dict[str, object], sealed_key: bytes) -> dict[str, object]:
    """`{"bytes", "key", "kind", "parts", "sha256"}`: an upward transfer's descriptor with its kind and the key item of
    `K`, carried inside the item sealed to the named executor (`transfer` of the body; `header_invalid` for a header
    that is not upward)."""
    checked = check_header(header)
    if checked["direction"] != "up":
        fail("header_invalid")
    return {
        "bytes": checked["bytes"],
        "key": b64u_encode(sealed_key),
        "kind": checked["kind"],
        "parts": checked["parts"],
        "sha256": checked["sha256"],
    }


def check_envelope(value: object, *, operation_id: str, session_id: str) -> dict[str, object]:
    """The header an envelope names for this operation and session (`header_invalid` for another form)."""
    found = require_keys(value, ENVELOPE_KEYS)
    b64u_decode(found["key"])
    named = {name: found[name] for name in DESCRIPTOR_KEYS}
    return header_of(named, direction="up", kind=found["kind"], operation_id=operation_id, session_id=session_id)


def open_envelope(
    executor_key: X25519PrivateKey, value: object, *, operation_id: str, session_id: str, executor: str
) -> tuple[dict[str, object], bytes]:
    """`(header, K)` of an upward transfer at the executor it is sealed to (`header_invalid` for another form,
    `decrypt_failed` when the descriptor does not belong to the key item)."""
    header = check_envelope(value, operation_id=operation_id, session_id=session_id)
    sealed_key = b64u_decode(cast(dict[str, object], value)["key"])
    return header, open_key(executor_key, header, executor, sealed_key)


def _part_aad(header: dict[str, object], index: int) -> bytes:
    return P + LABEL_TRANSFER_PART + canonical({**header, "part": index})


def split(plaintext: bytes, part_bytes: int = PART_BYTES) -> list[bytes]:
    """The plaintext in parts of `part_bytes` (at most 1 MiB; smaller only for the vectors)."""
    require_int(part_bytes, 1, PART_BYTES)
    if not plaintext:
        fail("size_exceeded")
    return [plaintext[start : start + part_bytes] for start in range(0, len(plaintext), part_bytes)]


def seal_parts(
    key: bytes, header: dict[str, object], pieces: Sequence[bytes], *, nonces: Sequence[bytes] | None = None
) -> list[bytes]:
    """The sealed parts of `pieces` (`split`) under the data key `K`; `header` must name them (`header_invalid`)."""
    checked = check_header(header)
    plaintext = b"".join(pieces)
    if (
        len(pieces) != checked["parts"]
        or any(not 1 <= len(piece) <= PART_BYTES for piece in pieces)
        or len(plaintext) != checked["bytes"]
        or digest(plaintext) != checked["sha256"]
        or (nonces is not None and len(nonces) != len(pieces))
    ):
        fail("header_invalid")
    return [
        aead.seal_blob(key, piece, _part_aad(checked, index), None if nonces is None else nonces[index])
        for index, piece in enumerate(pieces)
    ]


def seal_part(key: bytes, header: dict[str, object], index: int, piece: bytes) -> bytes:
    """Part `index` of a transfer sealed one at a time, as `seal_parts` seals it, for a transfer too large to hold in
    memory (the archive channel of the image builds, `agent_runner.central.archive`): `header_invalid` for an index
    the header does not name or a piece out of its bounds."""
    checked = check_header(header)
    if not 0 <= index < cast(int, checked["parts"]) or not 1 <= len(piece) <= PART_BYTES:
        fail("header_invalid")
    return aead.seal_blob(key, piece, _part_aad(checked, index))


def open_part(key: bytes, header: dict[str, object], index: int, part: bytes) -> bytes:
    """The plaintext of part `index` of a transfer opened one at a time (`seal_part`): `size_exceeded` above
    `PART_CT_BYTES`, `header_invalid` for an index the header does not name, `decrypt_failed` for a changed part or one
    of another index. The receiver checks the whole against `bytes` and `sha256` after the last part, as
    `open_parts` does."""
    checked = check_header(header)
    if len(part) > PART_CT_BYTES:
        fail("size_exceeded")
    if not 0 <= index < cast(int, checked["parts"]):
        fail("header_invalid")
    return aead.open_blob(key, part, _part_aad(checked, index))


def open_parts(key: bytes, header: dict[str, object], parts: Sequence[bytes]) -> bytes:
    """The whole plaintext of a transfer: every part at most `PART_CT_BYTES` (`size_exceeded`), as many as the header
    names (`header_invalid`), each opened in order (`decrypt_failed`: a changed or reordered part), and the whole
    matching `bytes` and `sha256` (`header_invalid`). Nothing is returned before all of it holds."""
    checked = check_header(header)
    if any(len(part) > PART_CT_BYTES for part in parts):
        fail("size_exceeded")
    if len(parts) != checked["parts"]:
        fail("header_invalid")
    plaintext = b"".join(aead.open_blob(key, part, _part_aad(checked, index)) for index, part in enumerate(parts))
    if len(plaintext) != checked["bytes"] or digest(plaintext) != checked["sha256"]:
        fail("header_invalid")
    return plaintext


# -- an item sealed to the central executor (04-crypto.md section 4.15g) --------------------------------------------


def item_fields(*, kind: object, operation_id: str, session_id: str) -> dict[str, object]:
    """`{"kind", "operation_id", "sender", "session_id", "v": 1}`: `params` from the guest, `gitstate` from the
    runner (`header_invalid` for another kind)."""
    kind = one_of(kind, ITEM_KINDS)
    return {
        "kind": kind,
        "operation_id": fields.uuid(operation_id),
        "sender": ITEM_KINDS[kind],
        "session_id": fields.uuid(session_id),
        "v": VERSION,
    }


def check_item_fields(value: object) -> dict[str, object]:
    found = require_keys(value, ITEM_FIELD_KEYS)
    fields.literal(found["v"], VERSION)
    checked = item_fields(
        kind=found["kind"],
        operation_id=cast(str, found["operation_id"]),
        session_id=cast(str, found["session_id"]),
    )
    fields.literal(found["sender"], checked["sender"])
    return checked


def _item_body(item_fields_: dict[str, object], body: object) -> dict[str, object]:
    """The body of an item of its kind (`header_invalid` otherwise): `params` `{"params"}`, with `transfer` the envelope
    of its archive (`commit_snapshot`, `workspace_listing`); `gitstate` the four values, or only
    `transfer`, the envelope of a git metadata item above the relay's bound."""
    kind = one_of(item_fields_["kind"], ITEM_KINDS)
    if not isinstance(body, dict) or frozenset(body) not in ITEM_BODY_FORMS[kind]:
        fail("header_invalid")
    if "transfer" in body:
        header = check_envelope(
            body["transfer"],
            operation_id=cast(str, item_fields_["operation_id"]),
            session_id=cast(str, item_fields_["session_id"]),
        )
        one_of(header["kind"], ITEM_TRANSFER_KINDS[kind])
    return body


def _item_key_info(item_fields_: dict[str, object], executor: str) -> bytes:
    return P + LABEL_ITEM_KEY + canonical({**item_fields_, "executor": fields.uuid(executor)})


def seal_item(
    executor_public: bytes,
    item_fields_: dict[str, object],
    body: dict[str, object],
    *,
    executor: str,
    seq: int,
    key: bytes | None = None,
    nonce: bytes | None = None,
    ephemeral: X25519PrivateKey | None = None,
) -> dict[str, object]:
    """`{"fields", "content", "keys"}` with one key entry, the named executor of certification `seq` (`key`, `nonce`
    and `ephemeral` only for the vectors; `size_exceeded` when the b64u text of the content is above `RELAY_BYTES`)."""
    checked = check_item_fields(item_fields_)
    plaintext = body_json(_item_body(checked, body))
    data_key = new_key() if key is None else require_bytes(key, DATA_KEY_BYTES)
    content = aead.seal_blob(data_key, plaintext, P + LABEL_ITEM + canonical(checked), nonce)
    if not in_relay(content):
        fail("size_exceeded")
    sealed = hpke.seal(executor_public, _item_key_info(checked, executor), data_key, ephemeral)
    entry = {"device": executor, "sealed": b64u_encode(sealed), "seq": require_int(seq, 0, MAX_SEQ)}
    return {"content": b64u_encode(content), "fields": checked, "keys": [entry]}


def check_item(value: object, *, operation_id: str, session_id: str, executor: str, seq: int) -> dict[str, object]:
    """The form of an item (`header_invalid`; `size_exceeded` when the b64u text of its content is above `RELAY_BYTES`,
    checked before it is decoded), then that it is one for this operation, session and executor of certification
    `seq` (`ItemRefused`): what the hub checks of the key entry and the executor of the fields."""
    item = require_keys(value, ITEM_KEYS)
    checked = check_item_fields(item["fields"])
    entries = item["keys"]
    if not isinstance(entries, list) or len(entries) != 1:
        fail("header_invalid")
    entry = require_keys(entries[0], ITEM_KEY_ENTRY_KEYS)
    fields.uuid(entry["device"])
    require_int(entry["seq"], 0, MAX_SEQ)
    b64u_decode(entry["sealed"])
    content = item["content"]
    if isinstance(content, str) and len(content) > RELAY_BYTES:  # the bound of the value as it travels
        fail("size_exceeded")
    b64u_decode(content)
    named = (checked["operation_id"], checked["session_id"], entry["device"], entry["seq"])
    if named != (operation_id, session_id, executor, seq):
        raise ItemRefused
    return item


def open_item(
    executor_key: X25519PrivateKey, value: object, *, operation_id: str, session_id: str, executor: str, seq: int
) -> tuple[str, dict[str, object]]:
    """`(kind, body)` of an item the executor `executor` of certification `seq` opens with its device key (`check_item`;
    then `hpke_short`, `decrypt_failed`, `header_invalid` for another body)."""
    item = check_item(value, operation_id=operation_id, session_id=session_id, executor=executor, seq=seq)
    checked = cast(dict[str, object], item["fields"])
    entry = cast(list[dict[str, object]], item["keys"])[0]
    data_key = hpke.open_(executor_key, _item_key_info(checked, executor), b64u_decode(entry["sealed"]))
    content = b64u_decode(item["content"])
    body = aead.open_blob(require_bytes(data_key, DATA_KEY_BYTES), content, P + LABEL_ITEM + canonical(checked))
    return one_of(checked["kind"], ITEM_KINDS), _item_body(checked, parse_json(body))
