"""The archive channel of the image builds (D-538-6; ADR-538 sections 4b point 3 and 4c point 4;
`agent_runner.central.archive`): the executor serves the head archive only to the device of the build's placement and
takes the image archive only from it, by its own orders; parts of at most 1 MiB in order, sealed and signed; the bounds;
and both ends over a real TLS front."""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import io
import ipaddress
import json
import os
import socket
import ssl
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.x509.oid import NameOID

from agent_runner.central import archive, builds, handover
from agent_runner.crypto.encoding import b64u_decode, b64u_encode

BUILD = "01a27e33-0000-7000-8000-0000000000b1"
DEVICE = "01a27e33-0000-7000-8000-0000000000c1"
OTHER = "01a27e33-0000-7000-8000-0000000000c2"
EXECUTOR = "01a27e33-0000-7000-8000-0000000000e1"
PART = handover.PART_BYTES


def raw(key: Any) -> bytes:
    return bytes(key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))


class Party:
    def __init__(self) -> None:
        self.sig, self.kem = Ed25519PrivateKey.generate(), X25519PrivateKey.generate()

    @property
    def keys(self) -> archive.Keys:
        return archive.Keys(raw(self.kem), raw(self.sig))


DEV, OTHER_DEV, EXE = Party(), Party(), Party()
HEAD_DATA = os.urandom(2 * PART + 1234)
IMAGE_DATA = os.urandom(PART + 99)


def order(state: str = "building", **over: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "build_id": BUILD,
        "device": DEVICE,
        "placement": 1,
        "state": state,
        "rule": {"max_bytes": 8 * PART},
        "size": len(IMAGE_DATA),
        "sha256": hashlib.sha256(IMAGE_DATA).hexdigest(),
    }
    found.update(over)
    return found


def channel(tmp_path: Path, *orders: Mapping[str, Any]) -> archive.Channel:
    keys = {DEVICE: DEV.keys, OTHER: OTHER_DEV.keys}
    found = archive.Channel(
        executor=EXECUTOR,
        signing=EXE.sig,
        kem=EXE.kem,
        devices=keys.get,
        spool=builds.Spool(tmp_path),
        verify_rule=lambda item: {"rule": item},
    )
    found.update(orders or [order()])
    return found


def sig(
    party: Party = DEV,
    *,
    device: str = DEVICE,
    kind: str = archive.HEAD,
    method: str = "POST",
    part: int = archive.OPEN,
    placement: int = 1,
    body: bytes = b"",
) -> str:
    return archive.sign_request(
        party.sig,
        build_id=BUILD,
        device=device,
        executor=EXECUTOR,
        kind=kind,
        method=method,
        part=part,
        placement=placement,
        body=body,
    )


def head_key(answer: bytes) -> tuple[dict[str, object], bytes]:
    found = json.loads(answer)
    return handover.open_described_key(
        DEV.kem,
        found["descriptor"],
        b64u_decode(found["key"]),
        direction="down",
        kind=archive.HEAD,
        operation_id=BUILD,
        session_id=DEVICE,
        recipient=DEVICE,
    )


# -- the head archive ------------------------------------------------------------------------------------------------


def test_the_head_archive_goes_only_to_the_placed_device_in_order(tmp_path: Path) -> None:
    (tmp_path / f"{BUILD}.head").write_bytes(HEAD_DATA)
    served = channel(tmp_path)
    answer, signed = served.open_head(BUILD, DEVICE, 1, sig())
    handover.verify_answer(
        EXE.keys.sig, executor=EXECUTOR, kind="key", operation_id=BUILD, session_id=DEVICE, sealed=answer, sig=signed
    )
    header, key = head_key(answer)
    assert header["parts"] == 3
    pieces = []
    for index in range(3):
        part, signed = served.head_part(BUILD, DEVICE, 1, index, sig(kind=archive.HEAD, method="GET", part=index))
        handover.verify_part(
            EXE.keys.sig,
            executor=EXECUTOR,
            kind=archive.HEAD,
            operation_id=BUILD,
            session_id=DEVICE,
            index=index,
            part=part,
            sig=signed,
        )
        assert len(part) <= handover.PART_CT_BYTES
        pieces.append(handover.open_part(key, header, index, part))
    assert b"".join(pieces) == HEAD_DATA
    again, _ = served.head_part(BUILD, DEVICE, 1, 2, sig(method="GET", part=2))  # the last part again
    assert handover.open_part(key, header, 2, again) == pieces[2]
    with pytest.raises(builds.Refused, match=archive.PART_ORDER):
        served.head_part(BUILD, DEVICE, 1, 3, sig(method="GET", part=3))  # past the end


@pytest.mark.parametrize(
    ("call", "code"),
    [
        (lambda s: s.open_head(BUILD, DEVICE, 1, sig(OTHER_DEV)), archive.SIGNATURE_INVALID),
        (lambda s: s.open_head(BUILD, DEVICE, 1, "not-a-signature"), archive.SIGNATURE_INVALID),
        (
            lambda s: s.open_head(
                BUILD, "01a27e33-0000-7000-8000-0000000000c9", 1, sig(device="01a27e33-0000-7000-8000-0000000000c9")
            ),
            archive.SIGNATURE_INVALID,
        ),
        (lambda s: s.open_head(BUILD, OTHER, 1, sig(OTHER_DEV, device=OTHER)), archive.NOT_PLACED),
        (lambda s: s.open_head(BUILD, DEVICE, 2, sig(placement=2)), archive.NOT_PLACED),
        (lambda s: s.head_part(BUILD, DEVICE, 1, 0, sig(method="GET", part=0)), archive.PART_ORDER),
    ],
)
def test_the_head_archive_is_refused_to_anyone_else(tmp_path: Path, call: Any, code: str) -> None:
    (tmp_path / f"{BUILD}.head").write_bytes(HEAD_DATA)
    with pytest.raises(builds.Refused, match=code):
        call(channel(tmp_path))


def test_the_head_archive_waits_for_the_build_and_its_bounds(tmp_path: Path) -> None:
    served = channel(tmp_path)
    with pytest.raises(builds.Refused, match=archive.HEAD_MISSING):
        served.open_head(BUILD, DEVICE, 1, sig())
    uploading = channel(tmp_path, order("upload"))
    with pytest.raises(builds.Refused, match=archive.NOT_PLACED):
        uploading.open_head(BUILD, DEVICE, 1, sig())
    (tmp_path / f"{BUILD}.head").write_bytes(b"")
    with pytest.raises(builds.Refused, match=archive.OVERSIZED):
        served.open_head(BUILD, DEVICE, 1, sig())
    (tmp_path / f"{BUILD}.head").write_bytes(HEAD_DATA)
    served.open_head(BUILD, DEVICE, 1, sig())
    served.head_part(BUILD, DEVICE, 1, 0, sig(method="GET", part=0))
    with pytest.raises(builds.Refused, match=archive.PART_ORDER):
        served.head_part(BUILD, DEVICE, 1, 2, sig(method="GET", part=2))  # skipped a part
    (tmp_path / f"{BUILD}.head").write_bytes(HEAD_DATA[:10])  # shrunk under the transfer
    with pytest.raises(builds.Refused, match=archive.HEAD_MISSING):
        served.head_part(BUILD, DEVICE, 1, 1, sig(method="GET", part=1))
    served.update([])  # no longer ordered: the transfer goes
    assert served.downs == {}


# -- the image archive -----------------------------------------------------------------------------------------------


def envelope(
    data: bytes = IMAGE_DATA, *, size: int | None = None, sha256: str | None = None, parts: int | None = None
) -> tuple[bytes, dict[str, object], bytes]:
    header = builds.build_header(
        kind=archive.IMAGE,
        build_id=BUILD,
        device=DEVICE,
        size=len(data) if size is None else size,
        parts=-(-len(data) // PART) if parts is None else parts,
        sha256=handover.digest(data) if sha256 is None else sha256,
    )
    key = handover.new_key()
    sealed = handover.seal_key(EXE.keys.kem, header, EXECUTOR, key)
    return json.dumps({"transfer": handover.envelope(header, sealed)}).encode(), header, key


def put(served: archive.Channel, header: dict[str, object], key: bytes, index: int, piece: bytes) -> tuple[bytes, str]:
    sealed = handover.seal_part(key, header, index, piece)
    signed = sig(kind=archive.IMAGE, method="PUT", part=index, body=sealed)
    return sealed, served.image_part(BUILD, DEVICE, 1, index, body=sealed, sig=signed)


def test_the_image_archive_is_taken_only_whole(tmp_path: Path) -> None:
    served = channel(tmp_path, order("upload"))
    body, header, key = envelope()
    answer, signed = served.open_image(BUILD, DEVICE, 1, body, sig(kind=archive.IMAGE, body=body))
    handover.verify_answer(
        EXE.keys.sig, executor=EXECUTOR, kind="key", operation_id=BUILD, session_id=DEVICE, sealed=answer, sig=signed
    )
    put(served, header, key, 0, IMAGE_DATA[:PART])
    assert not (tmp_path / f"{BUILD}.image").exists()  # a partial archive is never the image
    sealed = handover.seal_part(key, header, 0, IMAGE_DATA[:PART])
    with pytest.raises(builds.Refused, match=archive.PART_ORDER):  # another part 0
        served.image_part(
            BUILD, DEVICE, 1, 0, body=sealed, sig=sig(kind=archive.IMAGE, method="PUT", part=0, body=sealed)
        )
    last, acknowledged = put(served, header, key, 1, IMAGE_DATA[PART:])
    assert (tmp_path / f"{BUILD}.image").read_bytes() == IMAGE_DATA
    assert not (tmp_path / f"{BUILD}.image.part").exists()
    handover.verify_part(
        EXE.keys.sig,
        executor=EXECUTOR,
        kind=archive.IMAGE,
        operation_id=BUILD,
        session_id=DEVICE,
        index=1,
        part=last,
        sig=acknowledged,
    )


def test_the_last_part_again_is_acknowledged_again(tmp_path: Path) -> None:
    served = channel(tmp_path, order("upload"))
    data = IMAGE_DATA + os.urandom(PART)  # three parts
    body, header, key = envelope(data)
    served = channel(tmp_path, order("upload", size=len(data), sha256=hashlib.sha256(data).hexdigest()))
    served.open_image(BUILD, DEVICE, 1, body, sig(kind=archive.IMAGE, body=body))
    sealed, _signed = put(served, header, key, 0, data[:PART])
    again = served.image_part(
        BUILD, DEVICE, 1, 0, body=sealed, sig=sig(kind=archive.IMAGE, method="PUT", part=0, body=sealed)
    )
    assert again


@pytest.mark.parametrize(
    ("transfer", "over", "code"),
    [
        ({}, {"rule": {"max_bytes": PART}}, archive.OVERSIZED),
        ({}, {"size": 1}, archive.IMAGE_MISMATCH),
        ({}, {"sha256": "0" * 64}, archive.IMAGE_MISMATCH),
        ({}, {"sha256": None}, archive.IMAGE_MISMATCH),
        ({}, {"state": "building"}, archive.NOT_PLACED),
    ],
)
def test_an_image_archive_out_of_its_bounds_is_refused(
    tmp_path: Path, transfer: dict[str, Any], over: dict[str, Any], code: str
) -> None:
    served = channel(tmp_path, order("upload", **over) if "state" not in over else order(**over))
    body, _header, _key = envelope(**transfer)
    with pytest.raises(builds.Refused, match=code):
        served.open_image(BUILD, DEVICE, 1, body, sig(kind=archive.IMAGE, body=body))


def test_an_opening_out_of_form_is_refused(tmp_path: Path) -> None:
    served = channel(tmp_path, order("upload"))
    deep = b"[" * 20_000  # nested deeper than the JSON parser goes: a bad request, never an exception
    for body in (b"not json", b'{"transfer": {}}', json.dumps({"other": 1}).encode(), deep):
        with pytest.raises(builds.Refused, match=archive.REQUEST_INVALID):
            served.open_image(BUILD, DEVICE, 1, body, sig(kind=archive.IMAGE, body=body))
    big = b"x" * (archive.OPEN_BYTES + 1)
    with pytest.raises(builds.Refused, match=archive.REQUEST_INVALID):
        served.open_image(BUILD, DEVICE, 1, big, sig(kind=archive.IMAGE, body=big))


def test_a_changed_part_ends_the_transfer(tmp_path: Path) -> None:
    served = channel(tmp_path, order("upload"))
    body, header, key = envelope()
    served.open_image(BUILD, DEVICE, 1, body, sig(kind=archive.IMAGE, body=body))
    sealed = bytearray(handover.seal_part(key, header, 0, IMAGE_DATA[:PART]))
    sealed[-1] ^= 1
    with pytest.raises(builds.Refused, match=archive.PART_INVALID):
        served.image_part(
            BUILD,
            DEVICE,
            1,
            0,
            body=bytes(sealed),
            sig=sig(kind=archive.IMAGE, method="PUT", part=0, body=bytes(sealed)),
        )
    assert not (tmp_path / f"{BUILD}.image.part").exists()
    with pytest.raises(builds.Refused, match=archive.PART_ORDER):  # nothing open any more
        put(served, header, key, 0, IMAGE_DATA[:PART])
    with pytest.raises(builds.Refused, match=archive.OVERSIZED):
        served.image_part(BUILD, DEVICE, 1, 0, body=b"x" * (handover.PART_CT_BYTES + 1), sig="s")


def test_more_bytes_than_named_or_another_whole_is_refused(tmp_path: Path) -> None:
    data = b"twenty bytes of data"
    body, header, key = envelope(data, size=10, sha256=handover.digest(data[:10]), parts=1)
    served = channel(tmp_path, order("upload", size=10, sha256=hashlib.sha256(data[:10]).hexdigest()))
    served.open_image(BUILD, DEVICE, 1, body, sig(kind=archive.IMAGE, body=body))
    with pytest.raises(builds.Refused, match=archive.OVERSIZED):
        put(served, header, key, 0, data)
    other = b"x" * len(data)
    body, header, key = envelope(data, sha256=handover.digest(other))
    served = channel(tmp_path, order("upload", size=len(data), sha256=hashlib.sha256(other).hexdigest()))
    served.open_image(BUILD, DEVICE, 1, body, sig(kind=archive.IMAGE, body=body))
    with pytest.raises(builds.Refused, match=archive.IMAGE_INCOMPLETE):
        put(served, header, key, 0, data)
    assert not (tmp_path / f"{BUILD}.image").exists()


def test_a_new_opening_replaces_the_older_and_an_ended_placement_drops_it(tmp_path: Path) -> None:
    served = channel(tmp_path, order("upload"))
    body, _header, _key = envelope()
    served.open_image(BUILD, DEVICE, 1, body, sig(kind=archive.IMAGE, body=body))
    served.open_image(BUILD, DEVICE, 1, body, sig(kind=archive.IMAGE, body=body))
    assert len(served.ups) == 1
    served.update([order("upload", placement=2)])
    assert served.ups == {}
    assert not (tmp_path / f"{BUILD}.image.part").exists()


# -- the TLS front and both ends -------------------------------------------------------------------------------------


def tls_material(directory: Path) -> Path:
    """A self-signed certificate for 127.0.0.1 in the layout of `ARCHIVE_TLS`; the certificate's path."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "archive.test")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
        .sign(key, hashes.SHA256())
    )
    directory.mkdir(parents=True, exist_ok=True)
    (directory / archive.CERT).write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (directory / archive.KEY).write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return directory / archive.CERT


def test_the_tls_material_must_load(tmp_path: Path) -> None:
    assert not archive.tls_ready(None)
    assert not archive.tls_ready(tmp_path / "missing")
    tls_material(tmp_path / "tls")
    assert archive.tls_ready(tmp_path / "tls")
    assert archive.tls_ready(str(tmp_path / "tls"))
    (tmp_path / "tls" / archive.KEY).write_text("not a key")
    assert not archive.tls_ready(tmp_path / "tls")


def test_the_routes() -> None:
    assert archive._route(f"{archive.PREFIX}{BUILD}/ci_head") == (BUILD, "ci_head", None)
    assert archive._route(f"{archive.PREFIX}{BUILD}/ci_image/7") == (BUILD, "ci_image", 7)
    for path in (
        "/other",
        f"{archive.PREFIX}{BUILD}",
        f"{archive.PREFIX}{BUILD}/ci_other",
        f"{archive.PREFIX}{BUILD}/ci_head/x",
        f"{archive.PREFIX}{BUILD}/ci_head/1234567",
    ):
        assert archive._route(path) is None


def peer(port: int, executor: Party = EXE) -> archive.Peer:
    return archive.Peer(
        device=DEVICE,
        signing=DEV.sig,
        kem=DEV.kem,
        executor=EXECUTOR,
        executor_keys=executor.keys,
        url=f"https://127.0.0.1:{port}/",
    )


def test_both_ends_over_the_tls_front(tmp_path: Path) -> None:
    cert = tls_material(tmp_path / "tls")
    spool = tmp_path / "spool"
    spool.mkdir()
    (spool / f"{BUILD}.head").write_bytes(HEAD_DATA)
    served = channel(spool)
    server = archive.Server(served, "127.0.0.1", 0, archive.tls_context(tmp_path / "tls"))
    server.start()
    trust = ssl.create_default_context(cafile=str(cert))

    async def run() -> None:
        async with httpx.AsyncClient(verify=trust) as client:
            size = await archive.fetch_head(client, peer(server.port), BUILD, 1, tmp_path / "head")
            assert (tmp_path / "head").read_bytes() == HEAD_DATA
            assert size == len(HEAD_DATA)
            with pytest.raises(builds.Refused, match=archive.SIGNATURE_INVALID):  # another executor's key
                await archive.fetch_head(client, peer(server.port, Party()), BUILD, 1, tmp_path / "other")
            assert not (tmp_path / "other").exists()
            with pytest.raises(builds.Refused, match=archive.NOT_PLACED):  # not uploading yet
                await archive.upload_image(client, peer(server.port), BUILD, 1, tmp_path / "head")
            served.update([order("upload")])
            (tmp_path / "image").write_bytes(IMAGE_DATA)
            assert await archive.upload_image(client, peer(server.port), BUILD, 1, tmp_path / "image") == 2
            answer = await client.get(f"https://127.0.0.1:{server.port}/archive/v1/other")
            assert (answer.status_code, answer.json()) == (400, {"error": archive.REQUEST_INVALID})
            answer = await client.put(
                f"https://127.0.0.1:{server.port}{archive.PREFIX}{BUILD}/ci_head/0",
                headers={archive.PLACEMENT_HEADER: "1"},
            )
            assert answer.status_code == 400

    try:
        asyncio.run(run())
    finally:
        server.stop()
    assert (spool / f"{BUILD}.image").read_bytes() == IMAGE_DATA


def test_the_device_takes_only_the_executors_known_refusals() -> None:
    request = httpx.Request("GET", "https://x")
    for status, body, code in (
        (403, {"error": archive.NOT_PLACED}, archive.NOT_PLACED),
        (500, {"error": "something"}, builds.UNREACHABLE),
        (502, None, builds.UNREACHABLE),
    ):
        response = (
            httpx.Response(status, json=body, request=request)
            if body
            else httpx.Response(status, content=b"<html>", request=request)
        )
        with pytest.raises(builds.Refused, match=code):
            archive._answer(response)


def test_a_changed_head_part_is_refused_by_the_device(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / f"{BUILD}.head").write_bytes(HEAD_DATA)
    served = channel(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            answer, signed = served.open_head(BUILD, DEVICE, 1, request.headers[archive.SIGNATURE_HEADER])
            return httpx.Response(200, content=answer, headers={archive.SIGNATURE_HEADER: signed})
        index = int(request.url.path.rsplit("/", 1)[1])
        part, _signed = served.head_part(BUILD, DEVICE, 1, index, request.headers[archive.SIGNATURE_HEADER])
        changed = part[:-1] + bytes([part[-1] ^ 1])
        resigned = handover.sign_part(
            EXE.sig,
            executor=EXECUTOR,
            kind=archive.HEAD,
            operation_id=BUILD,
            session_id=DEVICE,
            index=index,
            part=changed,
        )
        return httpx.Response(200, content=changed, headers={archive.SIGNATURE_HEADER: resigned})

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(builds.Refused, match=archive.PART_INVALID):
                await archive.fetch_head(client, peer(1), BUILD, 1, tmp_path / "head")

    asyncio.run(run())
    assert not (tmp_path / "head").exists()


def test_an_opening_answer_out_of_form_is_refused_by_the_device(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = b"not json"
        signed = handover.sign_answer(
            EXE.sig, executor=EXECUTOR, kind="key", operation_id=BUILD, session_id=DEVICE, sealed=body
        )
        return httpx.Response(200, content=body, headers={archive.SIGNATURE_HEADER: signed})

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(builds.Refused, match=archive.REQUEST_INVALID):
                await archive.fetch_head(client, peer(1), BUILD, 1, tmp_path / "head")

    asyncio.run(run())
    assert b64u_encode(b"x")


class Request:
    """A request as `BaseHTTPRequestHandler` hands it to `archive.handle`."""

    def __init__(self, path: str, headers: dict[str, str], body: bytes = b"") -> None:

        self.path, self.headers, self.rfile, self.wfile = path, headers, io.BytesIO(body), io.BytesIO()
        self.status: int | None = None
        self.sent: dict[str, str] = {}
        self.close_connection = False

    def send_response(self, status: int) -> None:
        self.status = status

    def send_header(self, name: str, value: str) -> None:
        self.sent[name] = value

    def end_headers(self) -> None:
        pass


def test_the_handler_refuses_what_it_does_not_take(tmp_path: Path) -> None:
    served = channel(tmp_path)
    path = f"{archive.PREFIX}{BUILD}/ci_image/0"
    for headers, status in (
        ({archive.PLACEMENT_HEADER: "1", "Content-Length": str(handover.PART_CT_BYTES + 1)}, 413),
        ({archive.PLACEMENT_HEADER: "x"}, 400),
        ({archive.PLACEMENT_HEADER: "1", "Content-Length": "-1"}, 400),
    ):
        request = Request(path, headers)
        archive.handle(served, request, "PUT")  # type: ignore[arg-type]
        assert request.status == status
    broken = Request(f"{archive.PREFIX}{BUILD}/ci_head/0", {archive.PLACEMENT_HEADER: "1"})
    broken.rfile = None  # type: ignore[assignment]

    def failing(*args: Any) -> Any:
        raise OSError("gone")

    served.head_part = failing  # type: ignore[method-assign,assignment]
    archive.handle(served, broken, "GET")  # type: ignore[arg-type]
    assert broken.status == 400
    handler = archive.handler_class(served)
    assert handler.server_version == "agent-archive"
    handler.log_message(None, "%s", "x")  # type: ignore[arg-type]


def test_an_opening_of_another_kind_is_refused(tmp_path: Path) -> None:
    served = channel(tmp_path, order("upload"))
    header = handover.transfer_header(
        direction="up",
        kind="commit_snapshot",
        operation_id=BUILD,
        session_id=DEVICE,
        size=len(IMAGE_DATA),
        parts=2,
        sha256=handover.digest(IMAGE_DATA),
    )
    sealed = handover.seal_key(EXE.keys.kem, header, EXECUTOR, handover.new_key())
    body = json.dumps({"transfer": handover.envelope(header, sealed)}).encode()
    with pytest.raises(builds.Refused, match=archive.REQUEST_INVALID):
        served.open_image(BUILD, DEVICE, 1, body, sig(kind=archive.IMAGE, body=body))


def forged(data: bytes, *, size: int, sha256: str, part_sig: str | None = None) -> httpx.MockTransport:
    """An executor that names a descriptor of `size` and `sha256` and serves `data` as its one part."""
    header = builds.build_header(kind=archive.HEAD, build_id=BUILD, device=DEVICE, size=size, parts=1, sha256=sha256)
    key = handover.new_key()
    item = handover.seal_key(DEV.keys.kem, header, DEVICE, key)
    answer = json.dumps(
        {"descriptor": {"bytes": size, "parts": 1, "sha256": sha256}, "key": b64u_encode(item)}
    ).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            signed = handover.sign_answer(
                EXE.sig, executor=EXECUTOR, kind="key", operation_id=BUILD, session_id=DEVICE, sealed=answer
            )
            return httpx.Response(200, content=answer, headers={archive.SIGNATURE_HEADER: signed})
        part = handover.seal_part(key, header, 0, data)
        signed = part_sig or handover.sign_part(
            EXE.sig, executor=EXECUTOR, kind=archive.HEAD, operation_id=BUILD, session_id=DEVICE, index=0, part=part
        )
        return httpx.Response(200, content=part, headers={archive.SIGNATURE_HEADER: signed})

    return httpx.MockTransport(handler)


@pytest.mark.parametrize(
    ("transport", "code"),
    [
        (forged(b"x" * 20, size=10, sha256=handover.digest(b"x" * 10)), archive.OVERSIZED),
        (forged(b"x" * 10, size=10, sha256=handover.digest(b"y" * 10)), archive.IMAGE_INCOMPLETE),
        (forged(b"x" * 10, size=10, sha256=handover.digest(b"x" * 10), part_sig="bad"), archive.SIGNATURE_INVALID),
    ],
)
def test_a_head_archive_the_device_cannot_trust_leaves_no_file(
    tmp_path: Path, transport: httpx.MockTransport, code: str
) -> None:
    async def run() -> None:
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(builds.Refused, match=code):
                await archive.fetch_head(client, peer(1), BUILD, 1, tmp_path / "head")

    asyncio.run(run())
    assert not (tmp_path / "head").exists()


# -- Review 2 of #1632 at c5e13e30 ------------------------------------------------------------------------------------


def test_an_idle_connection_stops_no_other_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """D2: the TLS handshake runs in the connection's own thread, bounded by `TIMEOUT_S`; `accept()` of the serving
    thread never waits for a client. With one slot: a connection that sends nothing holds it until `TIMEOUT_S`, one
    more that sends nothing is closed at once, and then a real client is served."""
    monkeypatch.setattr(archive, "TIMEOUT_S", 1.0)
    cert = tls_material(tmp_path / "tls")
    server = archive.Server(channel(tmp_path), "127.0.0.1", 0, archive.tls_context(tmp_path / "tls"), limit=1)
    server.start()
    trust = ssl.create_default_context(cafile=str(cert))
    idle = socket.create_connection(("127.0.0.1", server.port))
    over = None
    try:
        time.sleep(0.2)  # the first one holds the slot
        over = socket.create_connection(("127.0.0.1", server.port))
        over.settimeout(5)
        assert over.recv(1) == b""  # over the limit: closed without a handshake
        time.sleep(1.5)  # the first one's handshake timed out: its slot is free

        async def run() -> None:
            async with httpx.AsyncClient(verify=trust, timeout=5) as client:
                answer = await client.get(f"https://127.0.0.1:{server.port}/archive/v1/other")
                assert (answer.status_code, answer.json()) == (400, {"error": archive.REQUEST_INVALID})

        asyncio.run(run())
    finally:
        idle.close()
        if over is not None:
            over.close()
        server.stop()


def answer_of(seen: list[str], answer: bytes, answer_sig: str | None, part: Any) -> httpx.MockTransport:
    """An executor whose opening answer carries `answer_sig` (None: no header) and whose parts and acknowledgements are
    sealed and signed correctly (`part(request)` the sealed part), so only the answer's signature can refuse."""

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.method)
        if request.method == "POST":
            headers = {} if answer_sig is None else {archive.SIGNATURE_HEADER: answer_sig}
            return httpx.Response(200, content=answer, headers=headers)
        index = int(request.url.path.rsplit("/", 1)[1])
        kind = archive.HEAD if request.method == "GET" else archive.IMAGE
        sealed = part(request)
        signed = handover.sign_part(
            EXE.sig, executor=EXECUTOR, kind=kind, operation_id=BUILD, session_id=DEVICE, index=index, part=sealed
        )
        content = sealed if request.method == "GET" else b""
        return httpx.Response(200, content=content, headers={archive.SIGNATURE_HEADER: signed})

    return httpx.MockTransport(handler)


def forged_answer_sig(answer: bytes, how: str) -> str | None:
    """No signature, one of another key, or the executor's of another build's answer."""
    if how == "missing":
        return None
    signer = Party().sig if how == "other key" else EXE.sig
    operation = BUILD if how == "other key" else "01a27e33-0000-7000-8000-0000000000b2"
    return handover.sign_answer(
        signer, executor=EXECUTOR, kind="key", operation_id=operation, session_id=DEVICE, sealed=answer
    )


@pytest.mark.parametrize("how", ["missing", "other key", "other build"])
def test_a_forged_head_opening_answer_is_refused_before_any_part(tmp_path: Path, how: str) -> None:
    """D4: the opening answer is sealed correctly to the device and its part would pass; only the answer's signature
    is not the executor's for this build, and the device asks for no part."""
    data = b"x" * 10
    header = builds.build_header(
        kind=archive.HEAD, build_id=BUILD, device=DEVICE, size=10, parts=1, sha256=handover.digest(data)
    )
    key = handover.new_key()
    item = handover.seal_key(DEV.keys.kem, header, DEVICE, key)
    answer = json.dumps(
        {"descriptor": {"bytes": 10, "parts": 1, "sha256": handover.digest(data)}, "key": b64u_encode(item)}
    ).encode()
    seen: list[str] = []
    sealed = handover.seal_part(key, header, 0, data)
    transport = answer_of(seen, answer, forged_answer_sig(answer, how), lambda request: sealed)

    async def run() -> None:
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(builds.Refused, match=archive.SIGNATURE_INVALID):
                await archive.fetch_head(client, peer(1), BUILD, 1, tmp_path / "head")

    asyncio.run(run())
    assert seen == ["POST"]
    assert not (tmp_path / "head").exists()


@pytest.mark.parametrize("how", ["missing", "other key", "other build"])
def test_a_forged_image_opening_answer_is_refused_before_any_part(tmp_path: Path, how: str) -> None:
    """D4: the device sends no part of the image archive after an opening answer the executor did not sign."""
    answer = b'{"ok":true}'
    seen: list[str] = []
    transport = answer_of(seen, answer, forged_answer_sig(answer, how), lambda request: request.content)
    (tmp_path / "image").write_bytes(IMAGE_DATA)

    async def run() -> None:
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(builds.Refused, match=archive.SIGNATURE_INVALID):
                await archive.upload_image(client, peer(1), BUILD, 1, tmp_path / "image")

    asyncio.run(run())
    assert seen == ["POST"]
