"""The guest's part of an operation handed to a central executor (ADR-538 section 4b; 04-crypto.md sections 4.15f and
4.15g), in the control process only.

The guest seals what an operation needs to the one central executor the hub named for it (the runner hands its key
over, ``control_routes.handover``) and opens what the executor sealed to this start's boot key. The formats are those
of ``agent_runner.central.handover``, which the guest cannot import (the guest uses the standard library and, in this
process only, the pinned library through ``bootkey``, key-model.md KM-37): this module builds the same bytes, and the
shared vectors ``contracts/vectors/central-result.json`` and ``central-item.json`` pin both sides
(``tests/platform/guest/test_handover.py``).

- **Item** (``seal_item``): ``content = nonce(12) || AES-256-GCM(K, body, AAD = P || "central-item\\0" ||
  canonical(fields))``, ``K`` to the executor's device key under ``info = P || "central-item-key\\0" ||
  canonical(fields + {"executor"})``; at most ``RELAY_BYTES`` of encoded content (``size_exceeded``).
- **Upward transfer** (``Upward``): one data key per transfer, the key item to the executor under ``transfer-key``, the
  parts under ``transfer-part``; its ``envelope`` ``{bytes, key, kind, parts, sha256}`` travels inside the item, never
  in clear.
- **Result** (``open_result``): the seal to the boot key under ``central-result`` with ``recipient`` ``"boot"``; taken
  only when its body names the operation's type (``Invalid``), a seal the boot key cannot open is ``Stale``.
- **Downward transfer** (``Downward``): the header from the descriptor the opened result names (``archive`` or
  ``large``), the key item opened with the boot key, the parts opened in order while they stream in, nothing taken
  before the whole matches ``bytes`` and ``sha256``.

The guest verifies no signature: the session's runner checks the executor's signatures before it hands a value over
(04-crypto.md section 4.15f), and what a value authorizes is decided by the hub's registration, never by the fact that
it opens (section 4.15b).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import IO, Any, Protocol

from agent_guest import bootkey, routing


class Readable(Protocol):
    """The body of a request (``routing.BodyReader``) or a file."""

    def read(self, size: int = -1) -> bytes: ...


P = b"agent.dfx.swiss/v1/"
LABEL_RESULT = b"central-result\x00"
LABEL_TRANSFER_KEY = b"transfer-key\x00"
LABEL_TRANSFER_PART = b"transfer-part\x00"
LABEL_ITEM = b"central-item\x00"
LABEL_ITEM_KEY = b"central-item-key\x00"
VERSION = 1
BOOT = "boot"

PART_BYTES = 1024 * 1024
"""At most this many plaintext bytes per part (04-crypto.md section 4.15f)."""
PART_OVERHEAD = bootkey.NONCE_BYTES + bootkey.TAG_BYTES
"""The nonce and the tag of every sealed part."""
PART_CT_BYTES = PART_OVERHEAD + PART_BYTES
FRAME_BYTES = 4
"""Each part on the wire of the control routes is its length (4 bytes, big-endian) and its bytes."""
RELAY_BYTES = 256 * 1024
"""The relay's bound of one value, measured on its b64u text (04-crypto.md section 4.15f)."""
RESULT_BYTES = 64 * 1024 * 1024
ARCHIVE_BYTES = 512 * 1024 * 1024
KEY_BYTES = 32
MAX_DEPTH = 64
"""Nesting limit of an opened plaintext and of a sealed body, the same as ``MAX_DEPTH`` of
``agent_hub.crypto.encoding`` and of the web's ``parseJson`` (04-crypto.md section 1)."""

DOWN_KINDS = {"github.checkout": "checkout", "github.bundle": "bundle", "github.merge_base": "merge_base"}
"""The archive each operation type sends down; the branch keeper's kinds are gone with the keeper (ADR-1316 P9a and
D-4, ADR-538 section 4b point 7)."""
UP_KINDS = {"commit_snapshot": "github.commit", "workspace_listing": "github.merge_base"}
"""The archive each upward kind is the export of, and the operation it belongs to (ADR-538 section 4b point 5)."""
B64U_RE = re.compile(r"[A-Za-z0-9_-]*")


class Stale(Exception):
    """The boot key of this start cannot open the value: it was sealed to an earlier one."""


class Invalid(Exception):
    """A value that opens but is not one of this operation, or a malformed one; ``pointer`` names where."""

    def __init__(self, pointer: str = "") -> None:
        super().__init__(pointer)
        self.pointer = pointer


class TooLarge(Exception):
    """Above a bound of the format (``size_exceeded``)."""


def canonical(value: object) -> bytes:
    """Canonical JSON of 04-crypto.md section 1 for the ASCII fields this module builds."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def body_json(value: object) -> bytes:
    """Body JSON of 04-crypto.md section 1 (UTF-8, sorted keys, no whitespace)."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def unb64u(text: object, pointer: str) -> bytes:
    """Strict base64url without padding and with canonical trailing bits (``Invalid`` at ``pointer``)."""
    if not isinstance(text, str) or len(text) % 4 == 1 or not B64U_RE.fullmatch(text):
        raise Invalid(pointer)
    raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    if b64u(raw) != text:
        raise Invalid(pointer)
    return raw


def encoded_bytes(raw: bytes) -> int:
    """The length of the b64u text of ``raw``, the measure of the relay's bound."""
    return -(-len(raw) * 4 // 3)


_END = object()


def within_depth(value: object) -> bool:
    """True when no value of ``value`` lies deeper than ``MAX_DEPTH`` (the root is depth 0), counted like
    ``_within_depth`` of ``agent_hub.crypto.encoding`` and ``parseJson`` of the web.

    Without recursion and without a copy of any child: one iterator per open container (at most ``MAX_DEPTH``), so a
    wide result (up to ``RESULT_BYTES``) costs no memory per child. A non-empty container at depth ``MAX_DEPTH`` holds
    a value one deeper."""
    open_: list[Iterator[object]] = []
    item = value
    while True:
        if isinstance(item, dict | list) and item:
            if len(open_) >= MAX_DEPTH:
                return False
            open_.append(iter(item.values()) if isinstance(item, dict) else iter(item))
        while open_:
            item = next(open_[-1], _END)
            if item is not _END:
                break
            open_.pop()
        else:
            return True


def parse(raw: bytes, pointer: str) -> Any:
    """JSON of an opened plaintext, as strict as the runner's ``parse_json`` (04-crypto.md section 1): the guest's
    strict parser (``routing.parse_json``: UTF-8, no repeated key, no ``NaN``/``Infinity``, a nesting beyond the
    recursion limit refused as well), no value deeper than ``MAX_DEPTH`` (issue #1367; Python 3.14 parses far deeper),
    and only a value body JSON can encode again - a number out of range (``1e400``) or a lone surrogate is refused
    here, never handed on to an answer that cannot carry it. Anything else is ``Invalid``."""
    try:
        value = routing.parse_json(raw)
        if not within_depth(value):
            raise ValueError("nesting too deep")
        body_json(value)
    except (ValueError, RecursionError):  # UnicodeDecodeError, UnicodeEncodeError and a nesting too deep to encode
        raise Invalid(pointer) from None
    return value


@dataclass(frozen=True)
class Executor:
    """The central executor the hub named for one operation (03-api.md section 4.16a ``central-checks/route``), as the
    runner hands it over after its check: its device ID, its certification ``seq`` and its X25519 device key; and the
    operation's type."""

    device: str
    seq: int
    kem: bytes
    op_type: str


def check_key(kem: bytes) -> None:
    """``Invalid`` at ``/kem`` for an executor key nothing can be sealed to - a small-order point such as 32 zero bytes
    passes the schema's ``b64u_32`` - found by a trial seal, so such an executor is never stored."""
    try:
        bootkey.seal_to(kem, P + b"kem-check\x00", b"")
    except bootkey.BootKeyError:
        raise Invalid("/kem") from None


# -- the item sealed to the central executor (04-crypto.md section 4.15g) -------------------------------------------


def item_fields(kind: str, operation_id: str, session_id: str) -> dict[str, object]:
    sender = {"params": "guest", "gitstate": "runner"}[kind]
    return {"kind": kind, "operation_id": operation_id, "sender": sender, "session_id": session_id, "v": VERSION}


def seal_item(executor: Executor, operation_id: str, session_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """The ``params`` item ``{fields, content, keys}`` of ``body`` (``{"params"}``, with ``transfer`` the envelope of
    the operation's archive) for the named executor; ``TooLarge`` above the relay's bound, ``Invalid`` at ``/params``
    for params body JSON cannot encode (a number out of range, a lone surrogate, a nesting at the recursion limit) and
    for a body with a value deeper than ``MAX_DEPTH``, which the executor's ``parse_json`` refuses (issue #1367)."""
    fields = item_fields("params", operation_id, session_id)
    try:
        if not within_depth(body):
            raise ValueError("nesting too deep")
        plaintext = body_json(body)
    except (ValueError, RecursionError):  # UnicodeEncodeError included
        raise Invalid("/params") from None
    key = os.urandom(KEY_BYTES)
    content = bootkey.aead_seal(key, plaintext, P + LABEL_ITEM + canonical(fields))
    if encoded_bytes(content) > RELAY_BYTES:
        raise TooLarge
    info = P + LABEL_ITEM_KEY + canonical({**fields, "executor": executor.device})
    sealed = bootkey.seal_to(executor.kem, info, key)
    return {
        "content": b64u(content),
        "fields": fields,
        "keys": [{"device": executor.device, "sealed": b64u(sealed), "seq": executor.seq}],
    }


# -- the chunked form (04-crypto.md section 4.15f) ------------------------------------------------------------------


def header(
    *, direction: str, kind: str, operation_id: str, session_id: str, size: int, parts: int, sha256: str
) -> dict[str, object]:
    return {
        "bytes": size,
        "direction": direction,
        "kind": kind,
        "operation_id": operation_id,
        "parts": parts,
        "session_id": session_id,
        "sha256": sha256,
        "v": VERSION,
    }


def key_info(head: dict[str, object], recipient: str) -> bytes:
    return P + LABEL_TRANSFER_KEY + canonical({**head, "recipient": recipient})


def part_aad(head: dict[str, object], index: int) -> bytes:
    return P + LABEL_TRANSFER_PART + canonical({**head, "part": index})


def frame(part: bytes) -> bytes:
    return len(part).to_bytes(FRAME_BYTES, "big") + part


class Upward:
    """One upward transfer of a plaintext file ``source`` of ``size`` bytes with SHA-256 ``sha256`` (b64u) to the named
    executor: its data key, its key item, its ``envelope`` for the item and its sealed parts as frames. The shared
    format carries at least one byte (``transfer_header`` of ``agent_runner.central.handover``): ``Invalid`` at
    ``/source`` for an empty file, ``TooLarge`` above ``ARCHIVE_BYTES``."""

    def __init__(
        self, executor: Executor, kind: str, *, operation_id: str, session_id: str, size: int, sha256: str
    ) -> None:
        if size < 1:
            raise Invalid("/source")
        if size > ARCHIVE_BYTES:
            raise TooLarge
        self.parts = -(-size // PART_BYTES)
        self.header = header(
            direction="up",
            kind=kind,
            operation_id=operation_id,
            session_id=session_id,
            size=size,
            parts=self.parts,
            sha256=sha256,
        )
        self._key = os.urandom(KEY_BYTES)
        sealed = bootkey.seal_to(executor.kem, key_info(self.header, executor.device), self._key)
        self.envelope = {
            "bytes": size,
            "key": b64u(sealed),
            "kind": kind,
            "parts": self.parts,
            "sha256": sha256,
        }

    def frames(self, source: Readable) -> Iterator[bytes]:
        """The sealed parts of ``source`` in order, each framed (``Invalid`` when the file no longer is what the header
        names)."""
        whole = hashlib.sha256()
        for index in range(self.parts):
            piece = source.read(PART_BYTES)
            whole.update(piece)
            if not piece:
                raise Invalid("/source")
            yield frame(bootkey.aead_seal(self._key, piece, part_aad(self.header, index)))
        if source.read(1) or b64u(whole.digest()) != self.header["sha256"]:
            raise Invalid("/source")


# -- what is sealed to the boot key --------------------------------------------------------------------------------


def result_info(executor: Executor, operation_id: str, session_id: str) -> bytes:
    fields = {
        "executor": executor.device,
        "operation_id": operation_id,
        "recipient": BOOT,
        "session_id": session_id,
        "v": VERSION,
    }
    return P + LABEL_RESULT + canonical(fields)


def open_result(boot: bootkey.BootKey, executor: Executor, operation_id: str, session_id: str, sealed: bytes) -> Any:
    """The whole result of the operation (``Stale``: sealed to an earlier boot key; ``Invalid`` for a body that is not
    ``{"result", "type"}`` of the operation's type)."""
    try:
        plaintext = boot.open(result_info(executor, operation_id, session_id), sealed)
    except bootkey.BootKeyError:
        raise Stale from None
    body = parse(plaintext, "/sealed")
    if not isinstance(body, dict) or set(body) != {"result", "type"} or body["type"] != executor.op_type:
        raise Invalid("/sealed")
    return body["result"]


def descriptor(value: object, ceiling: int, pointer: str) -> tuple[int, int, str]:
    """``(bytes, parts, sha256)`` of a descriptor ``{bytes, parts, sha256}`` (``Invalid`` at ``pointer``)."""
    if not isinstance(value, dict) or set(value) != {"bytes", "parts", "sha256"}:
        raise Invalid(pointer)
    size, parts, sha256 = value["bytes"], value["parts"], value["sha256"]
    if type(size) is not int or type(parts) is not int or not 1 <= size <= ceiling:
        raise Invalid(pointer)
    if not -(-size // PART_BYTES) <= parts <= size or len(unb64u(sha256, pointer)) != KEY_BYTES:
        raise Invalid(pointer)
    return size, parts, sha256


def downward_of(executor: Executor, result: object) -> tuple[str, tuple[int, int, str]] | None:
    """The transfer a result names: ``("result", descriptor)`` for ``{"large": ...}``, ``(archive kind, descriptor)``
    for a result with ``archive`` of an operation that sends one, else None (``Invalid`` for a malformed one)."""
    if not isinstance(result, dict):
        return None
    if set(result) == {"large"}:
        return "result", descriptor(result["large"], RESULT_BYTES, "/sealed")
    if "archive" in result:
        kind = DOWN_KINDS.get(executor.op_type)
        if kind is None:
            raise Invalid("/sealed")
        return kind, descriptor(result["archive"], ARCHIVE_BYTES, "/sealed")
    return None


class Downward:
    """One downward transfer of ``kind`` that a result named, read as frames from the runner."""

    def __init__(self, kind: str, found: tuple[int, int, str], operation_id: str, session_id: str) -> None:
        size, parts, sha256 = found
        self.size, self.parts = size, parts
        self.header = header(
            direction="down",
            kind=kind,
            operation_id=operation_id,
            session_id=session_id,
            size=size,
            parts=parts,
            sha256=sha256,
        )

    def open_key(self, boot: bootkey.BootKey, sealed: bytes) -> bytes:
        """``K`` of the key item sealed to the boot key (``Stale``; ``Invalid`` for a plaintext of another size)."""
        try:
            key = boot.open(key_info(self.header, BOOT), sealed)
        except bootkey.BootKeyError:
            raise Stale from None
        if len(key) != KEY_BYTES:
            raise Invalid("/key")
        return key

    def receive(self, key: bytes, stream: Readable, sink: IO[bytes]) -> int:
        """Open the framed parts of ``stream`` in order into ``sink``; the plaintext's bytes. ``Invalid`` for a part
        out of its bounds, out of order, changed or missing, for bytes after the last part, and for a whole that does
        not match ``bytes`` and ``sha256``: the caller then takes nothing of ``sink``."""
        whole = hashlib.sha256()
        written = 0
        for index in range(self.parts):
            length = int.from_bytes(_read(stream, FRAME_BYTES), "big")
            if not bootkey.NONCE_BYTES + bootkey.TAG_BYTES < length <= PART_CT_BYTES:
                raise Invalid("/body")
            try:
                piece = bootkey.aead_open(key, _read(stream, length), part_aad(self.header, index))
            except bootkey.BootKeyError:
                raise Invalid("/body") from None
            whole.update(piece)
            written += len(piece)
            if written > self.size:
                raise Invalid("/body")
            sink.write(piece)
        if stream.read(1) or written != self.size or b64u(whole.digest()) != self.header["sha256"]:
            raise Invalid("/body")
        return written


def _read(stream: Readable, size: int) -> bytes:
    data = stream.read(size)
    if len(data) != size:
        raise Invalid("/body")
    return data
