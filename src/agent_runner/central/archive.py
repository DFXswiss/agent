"""The archive channel of the image builds (D-538-6; ADR-538 section 4b point 3 and section 4c point 4; 03-api.md
section 4.16a "The archive channel"; 04-crypto.md section 4.15f).

The head archive goes down and the image archive goes up directly between the runner device of a build's placement
and the build's central executor, over the executor's own TLS front, never through the hub. This module is both ends:

**The executor** (`Channel`, served by `Server` on `ARCHIVE_LISTEN` with the certificate and key of `ARCHIVE_TLS`):

- Every request is signed by the device with its device key (`request_text`, label `archive-request`, over the build,
  the device, the executor, the kind, the method, the part, the placement and the SHA-256 of the body); the executor
  checks it against that device's key in its own verified platform log (`devices`) and refuses anything else
  (`signature_invalid`).
- The executor serves `ci_head` only to the device of the build's current placement while that device builds, and takes
  `ci_image` only from it while it uploads (`builds.placed`, by the orders of its own desired state, `update`), for the
  placement the request names (`not_placed`).
- `ci_head`: the opening request (`POST .../ci_head`) answers the transfer's descriptor and the data key `K` sealed to
  the device's key (`handover.seal_key`, the header bound to the build ID and the device, `builds.placement_header`);
  the device's key item cannot be opened for another descriptor, so a changed descriptor fails. Each part (`GET
  .../ci_head/<i>`) is sealed under `K` (`handover.seal_part`), at most 1 MiB of plaintext, in order.
- `ci_image`: the opening request (`POST .../ci_image`) carries the envelope of the transfer (`handover.envelope`: its
  descriptor and `K` sealed to this executor); the executor opens it (`handover.open_envelope`), takes it only for an
  archive of at most the rule's signed `max_bytes` (`oversized`) whose size and SHA-256 are the ones the device
  reported to the hub (`image_mismatch`), and takes the parts (`PUT .../ci_image/<i>`) in order (`part_order`),
  opened one at a time (`handover.open_part`) into `<build>.image.part`, renamed to `<build>.image` only after the last
  part when the whole matches the descriptor (`image_incomplete`) - so the step `publish` never takes a partial archive.
- Bounds: the head archive at most 512 MiB (`builds.HEAD_BYTES`), the image archive at most the rule's `max_bytes`,
  parts of at most 1 MiB in order, one transfer per build, placement and direction at a time (a new opening replaces
  the older one of the same build, placement and direction).
- Every answer is signed by the executor with its device key: the opening answers with `central-answer-sig` of kind
  `key` (`handover.sign_answer`, over the answer's bytes), each part and each acknowledged part with `archive-channel`
  (`handover.sign_part`, over the sealed part).

**The images of the VMs** (ADR-2020 D-2020-8, package ML-05 part 2 step 2, `contracts/changes/ML-05.md`): the same
channel takes the image of a VM image build from its build device and serves it under its SHA-256.

- `vm_image`: `POST .../vm_image` and `PUT .../vm_image/<i>` take the image exactly as `ci_image` takes an image
  archive, but admitted by the entry of `vm_images.stores` of the executor's own desired state (`update_stores`,
  `admitted`) instead of an order of `central.builds`: only from the device that entry names, for the attempt it names
  (`placements` in `X-Agent-Placement`), and only once that device reported the image built, with the `sha256` and
  `size_bytes` of its report (`image_mismatch`) and at most the entry's `max_bytes` (`oversized`). The image goes into
  a directory of its own (`ImageStore`), `<build>.part` until its last part and then under its SHA-256 in hex, so the
  spool of the image builds (`builds.Spool.keep`) never removes one. A transfer refused `oversized`,
  `image_mismatch` or `image_incomplete` is noted (`refusals`) for the executor's pass, which reports it `refused`
  (`agent_runner.central.imagerun`).
- `GET /archive/v1/images/<sha256>` (`serve_image`): the image a start order names by its `address`, to every device
  the executor's verified platform log certifies, with a request that device signs with its device key as a request to
  the hub (`agent-request-v1` with this channel's host line, `signed_host` of `ARCHIVE_URL`; the key ID
  `device.<device ID without dashes>`, the time within the hub's window of 120 seconds), the whole image or one range
  (`Range: bytes=<first>-[<last>]`, answered `206`). The bytes are not signed: the device checks their size and SHA-256
  before use (03-api.md, `GET /v1/device/images`). An image the executor does not keep is `404` `image_missing`, a
  range outside it `416` `range_invalid`.

**The device** (`fetch_head`, `upload_image`): it reaches the URL the hub names for the build's executor
(`central_builds[].channel`, the executor's `central_channel` report), checks the TLS name as every `https` client, and
takes an answer only when the executor's signature verifies under that executor's key of its own verified platform log
(`signature_invalid` otherwise). It writes the head archive part by part and checks the whole against the descriptor
before the build reads it.

Not built here: the archives of the handed-over sessions of section 4b (checkout, bundle, merge_base, commit snapshot,
workspace listing, large results); they take the same transport once the hand-over is built.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import ssl
import stat
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from email.message import Message
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import IO, Any
from urllib.parse import urlsplit

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_cli.keys import request_text as device_request_text
from agent_runner.central import builds, handover
from agent_runner.crypto.encoding import P, b64u_decode, b64u_encode, canonical
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.keys import ed25519_sign, ed25519_verify_b64u
from agent_runner.sync.http import SIGNATURE_BYTES, TIME_WINDOW_S, hub_origin, parse_time, sha256_hex

PREFIX = "/archive/v1/builds/"
IMAGES_PREFIX = "/archive/v1/images/"
"""The images of the VMs under their SHA-256 (module docstring, **The images of the VMs**)."""
LABEL_REQUEST = b"archive-request\x00"
HEAD, IMAGE, VM_IMAGE = "ci_head", "ci_image", "vm_image"
UPLOADS = frozenset({IMAGE, VM_IMAGE})
OPEN = -1
"""The `part` of an opening request in the signed text."""
DEVICE_HEADER, PLACEMENT_HEADER, SIGNATURE_HEADER = "X-Agent-Device", "X-Agent-Placement", "X-Agent-Signature"
OPEN_BYTES = 64 * 1024
"""The largest body of an opening request (the envelope of a transfer)."""
CERT, KEY = "cert.pem", "key.pem"
"""The certificate chain and the private key of the channel's TLS front in the directory `ARCHIVE_TLS`."""
TIMEOUT_S = 120.0
NOT_PLACED, PART_ORDER, OVERSIZED = "not_placed", "part_order", "oversized"
IMAGE_MISMATCH, IMAGE_INCOMPLETE, HEAD_MISSING = "image_mismatch", "image_incomplete", "head_missing"
SIGNATURE_INVALID, PART_INVALID, REQUEST_INVALID = "signature_invalid", "part_invalid", "request_invalid"
IMAGE_MISSING, RANGE_INVALID = "image_missing", "range_invalid"
STATUS = {
    SIGNATURE_INVALID: 403,
    NOT_PLACED: 403,
    PART_ORDER: 409,
    OVERSIZED: 413,
    HEAD_MISSING: 404,
    IMAGE_MISSING: 404,
    RANGE_INVALID: 416,
}
"""The HTTP status of a refusal; every other one is `400`."""
REPORTED = frozenset({OVERSIZED, IMAGE_MISMATCH, IMAGE_INCOMPLETE})
"""The refusals of a `vm_image` transfer the executor reports to the hub as `refused` (`refusals`)."""
KEY_ID = re.compile(r"device\.([0-9a-f]{32})")
"""The key ID a device signs a fetch of an image with (the launcher's `config.Identity.KeyID`)."""
NONCE = re.compile(r"[A-Za-z0-9_-]{16,128}")
BYTE_RANGE = re.compile(r"bytes=([0-9]{1,12})-([0-9]{0,12})")
SHA256_HEX = re.compile(r"[0-9a-f]{64}")


def digest(data: bytes) -> str:
    return handover.digest(data)


def request_text(
    *, build_id: str, device: str, executor: str, kind: str, method: str, part: int, placement: int, body: bytes
) -> bytes:
    """The text a device signs for one request of the channel (module docstring)."""
    fields = {
        "build_id": build_id,
        "device": device,
        "executor": executor,
        "kind": kind,
        "method": method,
        "part": part,
        "placement": placement,
        "sha256": digest(body),
        "v": 1,
    }
    return P + LABEL_REQUEST + canonical(fields)


def sign_request(key: Ed25519PrivateKey, **fields: Any) -> str:
    return b64u_encode(ed25519_sign(key, request_text(**fields)))


@dataclass(frozen=True)
class Keys:
    """The public keys of a device from the verified platform log: X25519 `kem` and Ed25519 `sig`."""

    kem: bytes
    sig: bytes


@dataclass
class _Down:
    key: bytes
    header: dict[str, object]
    path: Path
    served: int = -1


@dataclass
class _Up:
    key: bytes
    header: dict[str, object]
    partial: Path
    handle: IO[bytes]
    taken: int = 0
    written: int = 0
    hasher: Any = field(default_factory=hashlib.sha256)
    last: bytes = b""


def _sha256_b64u(path: Path) -> tuple[int, str]:
    hasher, size = hashlib.sha256(), 0
    with path.open("rb") as handle:
        while chunk := handle.read(handover.PART_BYTES):
            hasher.update(chunk)
            size += len(chunk)
    return size, b64u_encode(hasher.digest())


@dataclass
class ImageStore:
    """The executor's images of the VMs (module docstring, **The images of the VMs**): each complete one under its
    SHA-256 in hex, an upload in `<build>.part` until its last part."""

    root: Path

    def partial(self, build_id: str) -> Path:
        return self.root / f"{build_id}.part"

    def image(self, sha256: str) -> Path:
        return self.root / sha256

    def size(self, sha256: str) -> int | None:
        """The size of the complete image `sha256`, None while the executor keeps none (a regular file only); any
        other failure of the disk is its `OSError`, never a missing image."""
        if SHA256_HEX.fullmatch(sha256) is None:
            return None
        try:
            found = self.image(sha256).lstat()
        except FileNotFoundError:
            return None
        return found.st_size if stat.S_ISREG(found.st_mode) else None

    def keep(self, images: Iterable[str], uploads: Iterable[str]) -> list[str]:
        """Remove every image not in `images` and every upload of a build not in `uploads`; the names removed."""
        wanted = set(images) | {f"{build}.part" for build in uploads}
        removed = []
        for path in sorted(self.root.iterdir()):
            if path.is_file() and path.name not in wanted:
                path.unlink(missing_ok=True)
                removed.append(path.name)
        return removed


def admitted(stores: Iterable[Mapping[str, Any]], build_id: str, device: str, placement: int) -> Mapping[str, Any]:
    """The executor's check of an upload of an image of the VMs (module docstring): the entry of `vm_images.stores` of
    its own desired state that names the build, the device that signed the request and the attempt, once that device
    reported the image built (its `sha256` and `size_bytes`); else `Refused` with `not_placed`."""
    for store in stores:
        named = (store.get("id"), store.get("device_id"), store.get("placements"), store.get("state"))
        reported = isinstance(store.get("sha256"), str) and isinstance(store.get("size_bytes"), int)
        if named == (build_id, device, placement, "built") and reported:
            return store
    raise builds.Refused(NOT_PLACED)


def signed_host(url: str | None) -> str | None:
    """The host line a device signs for a fetch from the channel at `url` (`ARCHIVE_URL`), built as the hub's own
    (`agent_runner.sync.http.hub_origin`: lower-case, an IPv6 address in brackets, the port only when it is not the
    scheme's default); None without a URL."""
    if not url:
        return None
    parts = urlsplit(url)
    try:
        return hub_origin(f"{parts.scheme}://{parts.netloc}").host
    except ValueError:
        return None


def byte_range(value: str | None, size: int) -> tuple[int, int, bool]:
    """`(start, end, partial)` of a fetch of an image of `size` bytes: the whole image without `Range`, else the one
    range `bytes=<first>-[<last>]` (`end` exclusive, cut at the image's end); `Refused` with `range_invalid` for any
    other form or a range that starts at or beyond the end."""
    if value is None:
        return 0, size, False
    match = BYTE_RANGE.fullmatch(value.strip())
    if match is None:
        raise builds.Refused(RANGE_INVALID)
    start = int(match.group(1))
    end = min(int(match.group(2)) + 1, size) if match.group(2) else size
    if start >= end:
        raise builds.Refused(RANGE_INVALID)
    return start, end, True


def _one(headers: Message, name: str) -> str:
    """The value of a header the request carries exactly once, else the empty text."""
    values = headers.get_all(name) or []
    return str(values[0]) if len(values) == 1 else ""


def _signature(text: str) -> bytes | None:
    """The 64 bytes of an Ed25519 signature in canonical base64url, else None."""
    try:
        return b64u_decode(text, SIGNATURE_BYTES)
    except CryptoError:
        return None


@dataclass
class Channel:
    """The executor's end of the channel (module docstring)."""

    executor: str
    signing: Ed25519PrivateKey
    kem: X25519PrivateKey
    devices: Callable[[str], Keys | None]
    spool: builds.Spool
    verify_rule: Callable[[Mapping[str, Any]], Mapping[str, Any]]
    orders: list[Mapping[str, Any]] = field(default_factory=list)
    downs: dict[tuple[str, int], _Down] = field(default_factory=dict)
    ups: dict[tuple[str, int], _Up] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)
    images: ImageStore | None = None
    """The images of the VMs (module docstring, **The images of the VMs**); None takes and serves none."""
    host: str | None = None
    """The host line a device signs for a fetch of an image (`signed_host`); None serves none."""
    clock: Callable[[], float] = time.time
    stores: list[Mapping[str, Any]] = field(default_factory=list)
    vm_ups: dict[tuple[str, int], _Up] = field(default_factory=dict)
    refusals: dict[tuple[str, int], str] = field(default_factory=dict)
    """`(build, attempt)` -> the refusal of its `vm_image` transfer the executor's pass reports (`REPORTED`)."""

    def update(self, orders: Iterable[Mapping[str, Any]]) -> None:
        """The orders of the executor's newest desired state (`central.builds`): the placements it serves; a transfer
        of a placement no longer ordered is dropped."""
        found = list(orders)
        with self.lock:
            self.orders = found
            current = {(str(order["build_id"]), int(order.get("placement") or 0)) for order in found}
            for key in [key for key in self.downs if key not in current]:
                del self.downs[key]
            for key in [key for key in self.ups if key not in current]:
                self._drop(self.ups.pop(key))

    def update_stores(self, stores: Iterable[Mapping[str, Any]]) -> None:
        """The entries of `vm_images.stores` of the executor's newest desired state: the uploads it takes; a transfer
        or a noted refusal of an attempt no longer named is dropped."""
        found = list(stores)
        with self.lock:
            self.stores = found
            current = {(str(store.get("id")), int(store.get("placements") or 0)) for store in found}
            for key in [key for key in self.vm_ups if key not in current]:
                self._drop(self.vm_ups.pop(key))
            for key in [key for key in self.refusals if key not in current]:
                del self.refusals[key]

    def taken_refusals(self) -> dict[tuple[str, int], str]:
        """The noted refusals of `vm_image` transfers, taken out of the channel."""
        with self.lock:
            found, self.refusals = self.refusals, {}
        return found

    @staticmethod
    def _drop(up: _Up) -> None:
        with contextlib.suppress(OSError):
            up.handle.close()
        up.partial.unlink(missing_ok=True)

    def _uploads(self, kind: str) -> dict[tuple[str, int], _Up]:
        return self.vm_ups if kind == VM_IMAGE else self.ups

    def _image_store(self) -> ImageStore:
        if self.images is None:
            raise builds.Refused(NOT_PLACED)
        return self.images

    def _note(self, kind: str, build_id: str, placement: int, code: str) -> None:
        """Note a refusal of a `vm_image` transfer the pass reports (`REPORTED`); the caller holds the lock."""
        if kind == VM_IMAGE and code in REPORTED:
            self.refusals[(build_id, placement)] = code

    def _check(
        self, *, build_id: str, device: str, placement: int, kind: str, method: str, part: int, body: bytes, sig: str
    ) -> Mapping[str, Any]:
        """The request's signature and the build's placement (module docstring); the order, or for `vm_image` the
        entry of `vm_images.stores` (`admitted`)."""
        keys = self.devices(device)
        if keys is None:
            raise builds.Refused(SIGNATURE_INVALID)
        text = request_text(
            build_id=build_id,
            device=device,
            executor=self.executor,
            kind=kind,
            method=method,
            part=part,
            placement=placement,
            body=body,
        )
        try:
            ed25519_verify_b64u(keys.sig, sig, text)
        except CryptoError:
            raise builds.Refused(SIGNATURE_INVALID) from None
        return self._placed(build_id=build_id, device=device, placement=placement, kind=kind)

    def _placed(self, *, build_id: str, device: str, placement: int, kind: str) -> Mapping[str, Any]:
        """The build's placement (module docstring): the order, or for `vm_image` the entry of `vm_images.stores`
        (`admitted`); else `Refused` with `not_placed`. The caller holds the lock."""
        if kind == VM_IMAGE:
            return admitted(self.stores, build_id, device, placement)
        order = builds.placed(self.orders, build_id, device, kind)
        if int(order.get("placement") or 0) != placement:
            raise builds.Refused(NOT_PLACED)
        return order

    def _answer_sig(self, *, kind: str, build_id: str, device: str, body: bytes) -> str:
        return handover.sign_answer(
            self.signing, executor=self.executor, kind=kind, operation_id=build_id, session_id=device, sealed=body
        )

    def _part_sig(self, *, kind: str, build_id: str, device: str, index: int, part: bytes) -> str:
        return handover.sign_part(
            self.signing,
            executor=self.executor,
            kind=kind,
            operation_id=build_id,
            session_id=device,
            index=index,
            part=part,
        )

    # -- ci_head ---------------------------------------------------------------------------------------------------

    def open_head(self, build_id: str, device: str, placement: int, sig: str) -> tuple[bytes, str]:
        """The opening of the head archive's transfer: `(answer, signature)` (module docstring)."""
        with self.lock:
            order = self._check(
                build_id=build_id,
                device=device,
                placement=placement,
                kind=HEAD,
                method="POST",
                part=OPEN,
                body=b"",
                sig=sig,
            )
            path = self.spool.head(build_id)
        if not path.is_file():
            raise builds.Refused(HEAD_MISSING)
        size, sha256 = _sha256_b64u(path)
        if not 1 <= size <= builds.HEAD_BYTES:
            raise builds.Refused(OVERSIZED)
        parts = -(-size // handover.PART_BYTES)
        header = builds.placement_header(order, HEAD, size=size, parts=parts, sha256=sha256)
        keys = self.devices(device)
        assert keys is not None  # checked above
        key = handover.new_key()
        sealed = handover.seal_key(keys.kem, header, device, key)
        answer = json.dumps(
            {"descriptor": {"bytes": size, "parts": parts, "sha256": sha256}, "key": b64u_encode(sealed)},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        with self.lock:
            self.downs[(build_id, placement)] = _Down(key, header, path)
        return answer, self._answer_sig(kind="key", build_id=build_id, device=device, body=answer)

    def head_part(self, build_id: str, device: str, placement: int, index: int, sig: str) -> tuple[bytes, str]:
        """Part `index` of the head archive, sealed under the transfer's key, in order (module docstring)."""
        with self.lock:
            self._check(
                build_id=build_id,
                device=device,
                placement=placement,
                kind=HEAD,
                method="GET",
                part=index,
                body=b"",
                sig=sig,
            )
            down = self.downs.get((build_id, placement))
            if down is None or index not in (down.served, down.served + 1):
                raise builds.Refused(PART_ORDER)  # in order; the last part again after a broken answer
            parts = int(str(down.header["parts"]))
            if not 0 <= index < parts:
                raise builds.Refused(PART_ORDER)
            down.served = index
        with down.path.open("rb") as handle:
            handle.seek(index * handover.PART_BYTES)
            piece = handle.read(handover.PART_BYTES)
        if not piece:
            raise builds.Refused(HEAD_MISSING)
        sealed = handover.seal_part(down.key, down.header, index, piece)
        return sealed, self._part_sig(kind=HEAD, build_id=build_id, device=device, index=index, part=sealed)

    # -- ci_image and vm_image -------------------------------------------------------------------------------------

    def _bounds(self, kind: str, found: Mapping[str, Any]) -> tuple[int, object, object]:
        """`(limit, size, sha256)` an upload keeps: the rule's signed `max_bytes` and the image the device reported of
        the order (`ci_image`), or the entry's `max_bytes` (at most `handover.IMAGE_BYTES`) and the image the device
        reported of the entry of `vm_images.stores` (`vm_image`)."""
        if kind == VM_IMAGE:
            return min(int(found["max_bytes"]), handover.IMAGE_BYTES), found.get("size_bytes"), found.get("sha256")
        rule = self.verify_rule(found["rule"])["rule"]
        return int(rule["max_bytes"]), found.get("size"), found.get("sha256")

    def _final(self, kind: str, build_id: str, header: Mapping[str, object]) -> Path:
        """Where a complete upload goes: the spool's image archive of the build, or the image under its SHA-256."""
        if kind == VM_IMAGE:
            return self._image_store().image(b64u_decode(str(header["sha256"]), 32).hex())
        return self.spool.image(build_id)

    def open_image(
        self, build_id: str, device: str, placement: int, body: bytes, sig: str, *, kind: str = IMAGE
    ) -> tuple[bytes, str]:
        """The opening of the transfer of an image archive or an image of the VMs (module docstring)."""
        if len(body) > OPEN_BYTES:
            raise builds.Refused(REQUEST_INVALID)
        with self.lock:
            found = self._check(
                build_id=build_id,
                device=device,
                placement=placement,
                kind=kind,
                method="POST",
                part=OPEN,
                body=body,
                sig=sig,
            )
        try:
            envelope = json.loads(body)["transfer"]
            header, key = handover.open_envelope(
                self.kem, envelope, operation_id=build_id, session_id=device, executor=self.executor
            )
        except (ValueError, KeyError, TypeError, RecursionError, CryptoError):  # also JSON nested too deep
            raise builds.Refused(REQUEST_INVALID) from None
        if header["kind"] != kind:
            raise builds.Refused(REQUEST_INVALID)
        try:
            _matching(header, *self._bounds(kind, found))
        except builds.Refused as refused:
            with self.lock:
                self._note(kind, build_id, placement, refused.code)
            raise
        partial = self._image_store().partial(build_id) if kind == VM_IMAGE else self.spool.partial(build_id)
        with self.lock:  # the older upload ends before its file is cut, never while its last part is renamed
            # placed still: an attempt the hub replaced since the check above never cuts or holds the build's file
            self._placed(build_id=build_id, device=device, placement=placement, kind=kind)
            uploads = self._uploads(kind)
            older = uploads.pop((build_id, placement), None)
            if older is not None:
                older.handle.close()
            descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            uploads[(build_id, placement)] = _Up(key, header, partial, os.fdopen(descriptor, "wb"))
        answer = json.dumps({"parts": header["parts"]}, separators=(",", ":")).encode()
        return answer, self._answer_sig(kind="key", build_id=build_id, device=device, body=answer)

    def image_part(
        self, build_id: str, device: str, placement: int, index: int, *, body: bytes, sig: str, kind: str = IMAGE
    ) -> str:
        """Part `index` of an image archive or an image of the VMs, in order; the signature of its acknowledgement
        (module docstring)."""
        if len(body) > handover.PART_CT_BYTES:
            raise builds.Refused(OVERSIZED)
        with self.lock:
            self._check(
                build_id=build_id,
                device=device,
                placement=placement,
                kind=kind,
                method="PUT",
                part=index,
                body=body,
                sig=sig,
            )
            uploads = self._uploads(kind)
            up = uploads.get((build_id, placement))
            if up is None:
                raise builds.Refused(PART_ORDER)
            acknowledged = self._part_sig(kind=kind, build_id=build_id, device=device, index=index, part=body)
            if index == up.taken - 1 and body == up.last:
                return acknowledged  # the same part again after a broken answer
            if index != up.taken:
                raise builds.Refused(PART_ORDER)
            try:
                done = self._take(kind, build_id, up, index, body)
            except (builds.Refused, OSError) as failed:
                # also a failure of the disk: the upload ends, so no part it did not commit is acknowledged again
                del uploads[(build_id, placement)]
                self._drop(up)
                if isinstance(failed, builds.Refused):
                    self._note(kind, build_id, placement, failed.code)
                raise
            if done:
                del uploads[(build_id, placement)]
        return acknowledged

    def _take(self, kind: str, build_id: str, up: _Up, index: int, body: bytes) -> bool:
        """Part `index` into the upload; after the last one the whole is checked against its descriptor and renamed
        to its final name (`_final`): True then. The caller holds the lock."""
        try:
            piece = handover.open_part(up.key, up.header, index, body)
        except CryptoError:
            raise builds.Refused(PART_INVALID) from None
        up.written += len(piece)
        if up.written > int(str(up.header["bytes"])):
            raise builds.Refused(OVERSIZED)
        up.handle.write(piece)
        up.hasher.update(piece)
        up.taken, up.last = index + 1, body
        if up.taken < int(str(up.header["parts"])):
            return False
        up.handle.close()
        if (up.written, b64u_encode(up.hasher.digest())) != (up.header["bytes"], up.header["sha256"]):
            raise builds.Refused(IMAGE_INCOMPLETE)
        os.replace(up.partial, self._final(kind, build_id, up.header))
        return True

    # -- the images of the VMs --------------------------------------------------------------------------------------

    def fetching(self, headers: Message, target: str) -> str:
        """The device that signed a fetch of an image (module docstring, **The images of the VMs**): `agent-request-v1`
        over `GET`, this channel's host line, the request target as received and an empty body, with the key of a
        device the executor's verified platform log certifies and a time within the hub's window; else `Refused` with
        `signature_invalid`."""
        key_id, agent_time = _one(headers, "Agent-Key"), _one(headers, "Agent-Time")
        nonce, given = _one(headers, "Agent-Nonce"), _signature(_one(headers, "Agent-Signature"))
        match, sent = KEY_ID.fullmatch(key_id), parse_time(agent_time)
        if match is None or sent is None or given is None or NONCE.fullmatch(nonce) is None or self.host is None:
            raise builds.Refused(SIGNATURE_INVALID)
        device = str(uuid.UUID(hex=match.group(1)))
        keys = self.devices(device)
        if keys is None or abs(sent - self.clock()) > TIME_WINDOW_S:
            raise builds.Refused(SIGNATURE_INVALID)
        text = device_request_text(key_id, "GET", self.host, target, agent_time, nonce, sha256_hex(b""))
        try:
            Ed25519PublicKey.from_public_bytes(keys.sig).verify(given, text.encode("utf-8"))
        except (InvalidSignature, ValueError):
            raise builds.Refused(SIGNATURE_INVALID) from None
        return device

    def image_file(self, sha256: str) -> tuple[Path, int]:
        """The complete image `sha256` the executor keeps and its size, else `Refused` with `image_missing`."""
        store = self.images
        size = None if store is None else store.size(sha256)
        if store is None or size is None:
            raise builds.Refused(IMAGE_MISSING)
        return store.image(sha256), size


def _matching(header: Mapping[str, object], limit: int, size: object, sha256: object) -> None:
    """The descriptor of an upload keeps its bound (`oversized`) and names the image the device reported to the hub
    (`image_mismatch`)."""
    if int(str(header["bytes"])) > limit:
        raise builds.Refused(OVERSIZED)
    if header["bytes"] != size or not isinstance(sha256, str) or header["sha256"] != b64u_encode(bytes.fromhex(sha256)):
        raise builds.Refused(IMAGE_MISMATCH)


# -- the HTTP side ---------------------------------------------------------------------------------------------------


def tls_context(directory: Path) -> ssl.SSLContext:
    """The server context of the channel's TLS front from `ARCHIVE_TLS` (`CERT`, `KEY`); `OSError` or `ssl.SSLError`
    when they are missing or do not belong together."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(directory / CERT, directory / KEY)
    return context


def tls_ready(directory: object) -> bool:
    """The TLS material of `ARCHIVE_TLS` is there and loads (module docstring)."""
    if not isinstance(directory, (str, Path)):
        return False
    try:
        tls_context(Path(directory))
    except (OSError, ssl.SSLError, ValueError):
        return False
    return True


def _route(path: str) -> tuple[str, str, int | None] | None:
    """`(build_id, kind, part)` of a request path, None for any other path."""
    if not path.startswith(PREFIX):
        return None
    pieces = path[len(PREFIX) :].split("/")
    if len(pieces) not in (2, 3) or pieces[1] not in (HEAD, IMAGE, VM_IMAGE):
        return None
    if len(pieces) == 2:
        return pieces[0], pieces[1], None
    return (pieces[0], pieces[1], int(pieces[2])) if pieces[2].isdigit() and len(pieces[2]) <= 6 else None


def handle(channel: Channel, request: BaseHTTPRequestHandler, method: str) -> None:
    """One request of the channel (module docstring); a refusal answers its code."""
    status, body, sig, kind = 200, b"", "", "application/octet-stream"
    try:
        found = _route(urlsplit(request.path).path)
        device, placement = request.headers.get(DEVICE_HEADER, ""), request.headers.get(PLACEMENT_HEADER, "")
        size = request.headers.get("Content-Length", "0")
        if found is None or not placement.isdigit() or not size.isdigit():
            raise builds.Refused(REQUEST_INVALID)
        if int(size) > handover.PART_CT_BYTES:
            raise builds.Refused(OVERSIZED)
        data = request.rfile.read(int(size)) if int(size) else b""
        build_id, kind_name, part = found
        given = request.headers.get(SIGNATURE_HEADER, "")
        if (method, kind_name, part) == ("POST", HEAD, None):
            body, sig = channel.open_head(build_id, device, int(placement), given)
            kind = "application/json"
        elif method == "GET" and kind_name == HEAD and part is not None:
            body, sig = channel.head_part(build_id, device, int(placement), part, given)
        elif (method, part) == ("POST", None) and kind_name in UPLOADS:
            body, sig = channel.open_image(build_id, device, int(placement), data, given, kind=kind_name)
            kind = "application/json"
        elif method == "PUT" and kind_name in UPLOADS and part is not None:
            sig = channel.image_part(build_id, device, int(placement), part, body=data, sig=given, kind=kind_name)
        else:
            raise builds.Refused(REQUEST_INVALID)
    except builds.Refused as refused:
        status = STATUS.get(refused.code, 400)
        body, kind = json.dumps({"error": refused.code}).encode(), "application/json"
    except (OSError, ValueError):
        status, body, kind = 400, json.dumps({"error": REQUEST_INVALID}).encode(), "application/json"
    request.send_response(status)
    request.send_header("Content-Type", kind)
    request.send_header("Content-Length", str(len(body)))
    if sig:
        request.send_header(SIGNATURE_HEADER, sig)
    request.send_header("Connection", "close")
    request.end_headers()
    request.wfile.write(body)
    request.close_connection = True


def _refuse(request: BaseHTTPRequestHandler, code: str) -> None:
    body = json.dumps({"error": code}).encode()
    request.send_response(STATUS.get(code, 400))
    request.send_header("Content-Type", "application/json")
    request.send_header("Content-Length", str(len(body)))
    request.send_header("Connection", "close")
    request.end_headers()
    request.wfile.write(body)
    request.close_connection = True


def _copy(source: IO[bytes], sink: Callable[[bytes], object], start: int, end: int) -> None:
    """The bytes `start` to `end` of `source` written with `sink`, at most one part (1 MiB) in memory at a time."""
    source.seek(start)
    left = end - start
    while left > 0:
        chunk = source.read(min(handover.PART_BYTES, left))
        if not chunk:
            raise OSError("the image ended before its size")
        sink(chunk)
        left -= len(chunk)


def serve_image(channel: Channel, request: BaseHTTPRequestHandler) -> None:
    """One fetch of an image of the VMs (module docstring, **The images of the VMs**): the whole image or one range of
    it, else the refusal's code. An image removed while it is served is still read to its end from the open file."""
    try:
        path = urlsplit(request.path).path
        sha256 = path[len(IMAGES_PREFIX) :]
        bodied = request.headers.get("Content-Length", "0") != "0" or "Transfer-Encoding" in request.headers
        if not path.startswith(IMAGES_PREFIX) or SHA256_HEX.fullmatch(sha256) is None or bodied:
            raise builds.Refused(REQUEST_INVALID)  # a fetch carries no body: its signature names the empty one
        channel.fetching(request.headers, request.path)
        found, size = channel.image_file(sha256)
        start, end, partial = byte_range(request.headers.get("Range"), size)
        source = found.open("rb")
    except builds.Refused as refused:
        _refuse(request, refused.code)
        return
    except FileNotFoundError:  # removed between its size and its opening
        _refuse(request, IMAGE_MISSING)
        return
    except OSError:  # any other failure of the disk fails the call, as `handle` answers one
        _refuse(request, REQUEST_INVALID)
        return
    with source:
        request.send_response(206 if partial else 200)
        request.send_header("Content-Type", "application/octet-stream")
        request.send_header("Content-Length", str(end - start))
        request.send_header("Accept-Ranges", "bytes")
        if partial:
            request.send_header("Content-Range", f"bytes {start}-{end - 1}/{size}")
        request.send_header("Connection", "close")
        request.end_headers()
        _copy(source, request.wfile.write, start, end)
    request.close_connection = True


def handler_class(channel: Channel) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "agent-archive"
        sys_version = ""
        timeout = TIMEOUT_S

        def do_GET(self) -> None:
            if urlsplit(self.path).path.startswith(IMAGES_PREFIX):
                serve_image(channel, self)
            else:
                handle(channel, self, "GET")

        def do_POST(self) -> None:
            handle(channel, self, "POST")

        def do_PUT(self) -> None:
            handle(channel, self, "PUT")

        def log_message(self, format: str, *args: Any) -> None:
            del format, args  # the channel logs nothing of a request

    return Handler


def _tls_server(
    address: tuple[str, int], handler: type[BaseHTTPRequestHandler], limit: int, tls: ssl.SSLContext
) -> Any:
    """The relay's bounded threading server behind `tls`, whose TLS handshake runs in each connection's own thread with
    `TIMEOUT_S` (Review 2 of #1632, D2): `accept()` of the serving thread only takes the TCP connection
    (`do_handshake_on_connect=False`), so a client that connects and sends nothing holds one slot of `limit` for at most
    `TIMEOUT_S` and never the next client. A connection over the limit is closed without an answer: a TLS answer would
    need its handshake in the serving thread."""
    from agent_runner.relay.server import BoundedServer  # noqa: PLC0415 - the relay's bounded threading server

    class TlsServer(BoundedServer):
        def busy(self, request: Any) -> None:
            del request  # closed by `shutdown_request` without a handshake

        def finish_request(self, request: Any, client_address: Any) -> None:
            request.settimeout(TIMEOUT_S)
            try:
                request.do_handshake()
            except OSError:  # a timeout, a TLS error or a client gone: the connection ends, its slot is free
                return
            super().finish_request(request, client_address)

    server = TlsServer(address, handler, limit)
    server.socket = tls.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    return server


class Server:
    """The channel's listening socket behind its own TLS front, in a thread of its own (`start`, `stop`)."""

    def __init__(self, channel: Channel, host: str, port: int, tls: ssl.SSLContext, *, limit: int = 64) -> None:
        self.http = _tls_server((host, port), handler_class(channel), limit, tls)
        self._thread = threading.Thread(target=self.http.serve_forever, name="agent-archive", daemon=True)

    @property
    def port(self) -> int:
        return int(self.http.server_address[1])

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self.http.shutdown()
        self.http.server_close()


# -- the device's end ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Peer:
    """The device's view of one transfer: its own identity and keys, and the executor the hub named with its keys of
    the device's verified platform log."""

    device: str
    signing: Ed25519PrivateKey
    kem: X25519PrivateKey
    executor: str
    executor_keys: Keys
    url: str


def _headers(
    peer: Peer, *, build_id: str, placement: int, kind: str, method: str, part: int, body: bytes
) -> dict[str, str]:
    sig = sign_request(
        peer.signing,
        build_id=build_id,
        device=peer.device,
        executor=peer.executor,
        kind=kind,
        method=method,
        part=part,
        placement=placement,
        body=body,
    )
    return {DEVICE_HEADER: peer.device, PLACEMENT_HEADER: str(placement), SIGNATURE_HEADER: sig}


def _base(peer: Peer, build_id: str, kind: str) -> str:
    return f"{peer.url.rstrip('/')}{PREFIX}{build_id}/{kind}"


KNOWN = frozenset(STATUS) | {REQUEST_INVALID, PART_INVALID, IMAGE_MISMATCH, IMAGE_INCOMPLETE}
"""The refusals the device takes from the executor's answer; any other answer is `unreachable`."""


def _answer(response: httpx.Response) -> bytes:
    """The body of an answer `200`, else `Refused` with the executor's code (`unreachable` for an unknown one)."""
    if response.status_code != 200:
        try:
            code = str(response.json().get("error"))
        except (ValueError, AttributeError):
            code = builds.UNREACHABLE
        raise builds.Refused(code if code in KNOWN else builds.UNREACHABLE)
    return response.content


def _verified(check: Callable[[], None]) -> None:
    try:
        check()
    except CryptoError:
        raise builds.Refused(SIGNATURE_INVALID) from None


def _part_signed(peer: Peer, kind: str, build_id: str, index: int, *, part: bytes, sig: object) -> None:
    """The executor's `archive-channel` signature of a part verifies under its key (`signature_invalid`)."""
    try:
        handover.verify_part(
            peer.executor_keys.sig,
            executor=peer.executor,
            kind=kind,
            operation_id=build_id,
            session_id=peer.device,
            index=index,
            part=part,
            sig=sig,
        )
    except CryptoError:
        raise builds.Refused(SIGNATURE_INVALID) from None


async def fetch_head(client: httpx.AsyncClient, peer: Peer, build_id: str, placement: int, target: Path) -> int:
    """The head archive of the build into `target` (module docstring, **The device**); its size. A refused transfer
    leaves no file."""
    base = _base(peer, build_id, HEAD)
    opened = await client.post(
        base,
        headers=_headers(peer, build_id=build_id, placement=placement, kind=HEAD, method="POST", part=OPEN, body=b""),
    )
    answer = _answer(opened)
    _verified(
        lambda: handover.verify_answer(
            peer.executor_keys.sig,
            executor=peer.executor,
            kind="key",
            operation_id=build_id,
            session_id=peer.device,
            sealed=answer,
            sig=opened.headers.get(SIGNATURE_HEADER),
        )
    )
    try:
        found = json.loads(answer)
        header, key = handover.open_described_key(
            peer.kem,
            found["descriptor"],
            b64u_decode(found["key"]),
            direction="down",
            kind=HEAD,
            operation_id=build_id,
            session_id=peer.device,
            recipient=peer.device,
        )
    except (ValueError, KeyError, TypeError, CryptoError):
        raise builds.Refused(REQUEST_INVALID) from None
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    hasher, size = hashlib.sha256(), 0
    try:
        with os.fdopen(descriptor, "wb") as handle:
            for index in range(int(str(header["parts"]))):
                headers = _headers(
                    peer, build_id=build_id, placement=placement, kind=HEAD, method="GET", part=index, body=b""
                )
                response = await client.get(f"{base}/{index}", headers=headers)
                sealed = _answer(response)
                _part_signed(peer, HEAD, build_id, index, part=sealed, sig=response.headers.get(SIGNATURE_HEADER))
                try:
                    piece = handover.open_part(key, header, index, sealed)
                except CryptoError:
                    raise builds.Refused(PART_INVALID) from None
                size += len(piece)
                if size > int(str(header["bytes"])):
                    raise builds.Refused(OVERSIZED)
                handle.write(piece)
                hasher.update(piece)
        if (size, b64u_encode(hasher.digest())) != (header["bytes"], header["sha256"]):
            raise builds.Refused(IMAGE_INCOMPLETE)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return size


async def upload_image(
    client: httpx.AsyncClient, peer: Peer, build_id: str, placement: int, path: Path, *, kind: str = IMAGE
) -> int:
    """The image archive `path`, or with `kind` `vm_image` the image of the VMs `path` (the attempt in `placement`),
    to the executor (module docstring, **The device**); the parts sent."""
    size, sha256 = _sha256_b64u(path)
    parts = -(-size // handover.PART_BYTES)
    header = builds.build_header(
        kind=kind, build_id=build_id, device=peer.device, size=size, parts=parts, sha256=sha256
    )
    key = handover.new_key()
    sealed_key = handover.seal_key(peer.executor_keys.kem, header, peer.executor, key)
    body = json.dumps({"transfer": handover.envelope(header, sealed_key)}, separators=(",", ":")).encode()
    base = _base(peer, build_id, kind)
    opened = await client.post(
        base,
        content=body,
        headers=_headers(peer, build_id=build_id, placement=placement, kind=kind, method="POST", part=OPEN, body=body),
    )
    answer = _answer(opened)
    _verified(
        lambda: handover.verify_answer(
            peer.executor_keys.sig,
            executor=peer.executor,
            kind="key",
            operation_id=build_id,
            session_id=peer.device,
            sealed=answer,
            sig=opened.headers.get(SIGNATURE_HEADER),
        )
    )
    with path.open("rb") as handle:
        for index in range(parts):
            sealed = handover.seal_part(key, header, index, handle.read(handover.PART_BYTES))
            headers = _headers(
                peer, build_id=build_id, placement=placement, kind=kind, method="PUT", part=index, body=sealed
            )
            response = await client.put(f"{base}/{index}", content=sealed, headers=headers)
            _answer(response)
            _part_signed(peer, kind, build_id, index, part=sealed, sig=response.headers.get(SIGNATURE_HEADER))
    return parts
