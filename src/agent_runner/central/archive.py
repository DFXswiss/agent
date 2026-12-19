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
import ssl
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import IO, Any
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.central import builds, handover
from agent_runner.crypto.encoding import P, b64u_decode, b64u_encode, canonical
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.keys import ed25519_sign, ed25519_verify_b64u

PREFIX = "/archive/v1/builds/"
LABEL_REQUEST = b"archive-request\x00"
HEAD, IMAGE = "ci_head", "ci_image"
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
STATUS = {
    SIGNATURE_INVALID: 403,
    NOT_PLACED: 403,
    PART_ORDER: 409,
    OVERSIZED: 413,
    HEAD_MISSING: 404,
}
"""The HTTP status of a refusal; every other one is `400`."""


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

    @staticmethod
    def _drop(up: _Up) -> None:
        with contextlib.suppress(OSError):
            up.handle.close()
        up.partial.unlink(missing_ok=True)

    def _check(
        self, *, build_id: str, device: str, placement: int, kind: str, method: str, part: int, body: bytes, sig: str
    ) -> Mapping[str, Any]:
        """The request's signature and the build's placement (module docstring); the order."""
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

    # -- ci_image --------------------------------------------------------------------------------------------------

    def open_image(self, build_id: str, device: str, placement: int, body: bytes, sig: str) -> tuple[bytes, str]:
        """The opening of the image archive's transfer (module docstring)."""
        if len(body) > OPEN_BYTES:
            raise builds.Refused(REQUEST_INVALID)
        with self.lock:
            order = self._check(
                build_id=build_id,
                device=device,
                placement=placement,
                kind=IMAGE,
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
        if header["kind"] != IMAGE:
            raise builds.Refused(REQUEST_INVALID)
        rule = self.verify_rule(order["rule"])["rule"]
        if int(str(header["bytes"])) > int(rule["max_bytes"]):
            raise builds.Refused(OVERSIZED)
        reported = order.get("sha256")
        if (
            header["bytes"] != order.get("size")
            or not isinstance(reported, str)
            or header["sha256"] != b64u_encode(bytes.fromhex(reported))
        ):
            raise builds.Refused(IMAGE_MISMATCH)
        partial = self.spool.partial(build_id)
        descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        handle = os.fdopen(descriptor, "wb")
        with self.lock:
            older = self.ups.pop((build_id, placement), None)
            if older is not None:
                older.handle.close()
            self.ups[(build_id, placement)] = _Up(key, header, partial, handle)
        answer = json.dumps({"parts": header["parts"]}, separators=(",", ":")).encode()
        return answer, self._answer_sig(kind="key", build_id=build_id, device=device, body=answer)

    def image_part(self, build_id: str, device: str, placement: int, index: int, *, body: bytes, sig: str) -> str:
        """Part `index` of the image archive, in order; the signature of its acknowledgement (module docstring)."""
        if len(body) > handover.PART_CT_BYTES:
            raise builds.Refused(OVERSIZED)
        with self.lock:
            self._check(
                build_id=build_id,
                device=device,
                placement=placement,
                kind=IMAGE,
                method="PUT",
                part=index,
                body=body,
                sig=sig,
            )
            up = self.ups.get((build_id, placement))
            if up is None:
                raise builds.Refused(PART_ORDER)
            acknowledged = self._part_sig(kind=IMAGE, build_id=build_id, device=device, index=index, part=body)
            if index == up.taken - 1 and body == up.last:
                return acknowledged  # the same part again after a broken answer
            if index != up.taken:
                raise builds.Refused(PART_ORDER)
            try:
                piece = handover.open_part(up.key, up.header, index, body)
            except CryptoError:
                del self.ups[(build_id, placement)]
                self._drop(up)
                raise builds.Refused(PART_INVALID) from None
            up.written += len(piece)
            if up.written > int(str(up.header["bytes"])):
                del self.ups[(build_id, placement)]
                self._drop(up)
                raise builds.Refused(OVERSIZED)
            up.handle.write(piece)
            up.hasher.update(piece)
            up.taken, up.last = index + 1, body
            if up.taken == int(str(up.header["parts"])):
                del self.ups[(build_id, placement)]
                up.handle.close()
                whole = (up.written, b64u_encode(up.hasher.digest()))
                if whole != (up.header["bytes"], up.header["sha256"]):
                    up.partial.unlink(missing_ok=True)
                    raise builds.Refused(IMAGE_INCOMPLETE)
                os.replace(up.partial, self.spool.image(build_id))
        return acknowledged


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
    if len(pieces) not in (2, 3) or pieces[1] not in (HEAD, IMAGE):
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
        elif (method, kind_name, part) == ("POST", IMAGE, None):
            body, sig = channel.open_image(build_id, device, int(placement), data, given)
            kind = "application/json"
        elif method == "PUT" and kind_name == IMAGE and part is not None:
            sig = channel.image_part(build_id, device, int(placement), part, body=data, sig=given)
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


def handler_class(channel: Channel) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "agent-archive"
        sys_version = ""
        timeout = TIMEOUT_S

        def do_GET(self) -> None:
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


async def upload_image(client: httpx.AsyncClient, peer: Peer, build_id: str, placement: int, path: Path) -> int:
    """The image archive `path` to the executor (module docstring, **The device**); the parts sent."""
    size, sha256 = _sha256_b64u(path)
    parts = -(-size // handover.PART_BYTES)
    header = builds.build_header(
        kind=IMAGE, build_id=build_id, device=peer.device, size=size, parts=parts, sha256=sha256
    )
    key = handover.new_key()
    sealed_key = handover.seal_key(peer.executor_keys.kem, header, peer.executor, key)
    body = json.dumps({"transfer": handover.envelope(header, sealed_key)}, separators=(",", ":")).encode()
    base = _base(peer, build_id, IMAGE)
    opened = await client.post(
        base,
        content=body,
        headers=_headers(peer, build_id=build_id, placement=placement, kind=IMAGE, method="POST", part=OPEN, body=body),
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
                peer, build_id=build_id, placement=placement, kind=IMAGE, method="PUT", part=index, body=sealed
            )
            response = await client.put(f"{base}/{index}", content=sealed, headers=headers)
            _answer(response)
            _part_signed(peer, IMAGE, build_id, index, part=sealed, sig=response.headers.get(SIGNATURE_HEADER))
    return parts
