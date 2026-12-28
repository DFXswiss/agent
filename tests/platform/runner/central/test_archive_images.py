"""The images of the VMs on the archive channel (ADR-2020 D-2020-8, ML-05 part 2 step 2; `agent_runner.central.archive`,
**The images of the VMs**): the executor takes the image of a build only from the device of its entry of
`vm_images.stores`, for its attempt, once that device reported it built, keeps it under its SHA-256 outside the spool,
notes the refusals its pass reports, and serves it to a device that signs its fetch as a request to the hub."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import ssl
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from email.message import Message
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import IO, Any, cast

import httpx
import pytest

from agent_core import signing
from agent_runner.central import archive, builds, handover

from .test_archive import (
    BUILD,
    DEV,
    DEVICE,
    EXE,
    EXECUTOR,
    IMAGE_DATA,
    OTHER,
    OTHER_DEV,
    PART,
    Party,
    order,
    peer,
    tls_material,
)
from .test_archive import channel as build_channel
from .test_archive import envelope as build_envelope
from .test_archive import put as build_put
from .test_archive import sig as build_sig

DATA = os.urandom(2 * PART + 77)
SHA = hashlib.sha256(DATA).hexdigest()
HOST = "127.0.0.1"
NOW = 1_800_000_000


def store(**over: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "id": BUILD,
        "kind": "golden",
        "device_id": DEVICE,
        "max_bytes": 8 * PART,
        "state": "built",
        "sha256": SHA,
        "size_bytes": len(DATA),
        "placements": 1,
    }
    found.update(over)
    return found


def channel(tmp_path: Path, *stores: dict[str, Any], images: bool = True) -> archive.Channel:
    keys = {DEVICE: DEV.keys, OTHER: OTHER_DEV.keys}
    (tmp_path / "spool").mkdir(exist_ok=True)
    (tmp_path / "images").mkdir(exist_ok=True)
    found = archive.Channel(
        executor=EXECUTOR,
        signing=EXE.sig,
        kem=EXE.kem,
        devices=keys.get,
        spool=builds.Spool(tmp_path / "spool"),
        verify_rule=lambda item: {"rule": item},
        images=archive.ImageStore(tmp_path / "images") if images else None,
        host=HOST,
        clock=lambda: float(NOW),
    )
    found.update_stores(list(stores) or [store()])
    return found


def sig(
    party: Party = DEV,
    *,
    device: str = DEVICE,
    method: str = "POST",
    part: int = archive.OPEN,
    body: bytes = b"",
    placement: int = 1,
) -> str:
    return archive.sign_request(
        party.sig,
        build_id=BUILD,
        device=device,
        executor=EXECUTOR,
        kind=archive.VM_IMAGE,
        method=method,
        part=part,
        placement=placement,
        body=body,
    )


def envelope(data: bytes = DATA, *, size: int | None = None) -> tuple[bytes, dict[str, object], bytes]:
    header = builds.build_header(
        kind=archive.VM_IMAGE,
        build_id=BUILD,
        device=DEVICE,
        size=len(data) if size is None else size,
        parts=-(-len(data) // PART),
        sha256=handover.digest(data),
    )
    key = handover.new_key()
    sealed = handover.seal_key(EXE.keys.kem, header, EXECUTOR, key)
    return json.dumps({"transfer": handover.envelope(header, sealed)}).encode(), header, key


def opened(served: archive.Channel, body: bytes) -> tuple[bytes, str]:
    return served.open_image(BUILD, DEVICE, 1, body, sig(body=body), kind=archive.VM_IMAGE)


def put(served: archive.Channel, header: dict[str, object], key: bytes, index: int, piece: bytes) -> str:
    sealed = handover.seal_part(key, header, index, piece)
    signed = sig(method="PUT", part=index, body=sealed)
    return served.image_part(BUILD, DEVICE, 1, index, body=sealed, sig=signed, kind=archive.VM_IMAGE)


def upload(served: archive.Channel, data: bytes = DATA) -> None:
    body, header, key = envelope(data)
    opened(served, body)
    for index in range(-(-len(data) // PART)):
        put(served, header, key, index, data[index * PART : (index + 1) * PART])


# -- the upload ------------------------------------------------------------------------------------------------------


def test_the_image_is_taken_whole_under_its_digest_outside_the_spool(tmp_path: Path) -> None:
    served = channel(tmp_path)
    body, header, key = envelope()
    answer, signed = opened(served, body)
    handover.verify_answer(
        EXE.keys.sig, executor=EXECUTOR, kind="key", operation_id=BUILD, session_id=DEVICE, sealed=answer, sig=signed
    )
    assert json.loads(answer) == {"parts": 3}
    put(served, header, key, 0, DATA[:PART])
    assert (tmp_path / "images" / f"{BUILD}.part").exists()
    assert not (tmp_path / "images" / SHA).exists()  # a partial image is never the image
    put(served, header, key, 1, DATA[PART : 2 * PART])
    acknowledged = put(served, header, key, 2, DATA[2 * PART :])
    assert acknowledged
    assert (tmp_path / "images" / SHA).read_bytes() == DATA
    assert not (tmp_path / "images" / f"{BUILD}.part").exists()
    assert list((tmp_path / "spool").iterdir()) == []
    assert served.vm_ups == {}
    assert served.ups == {}
    assert served.taken_refusals() == {}
    assert served.images is not None
    assert served.images.size(SHA) == len(DATA)


@pytest.mark.parametrize(
    "entry",
    [
        store(device_id=OTHER),
        store(placements=2),
        store(state="started", sha256=None, size_bytes=None),
        store(state="placed"),
        store(id="01a27e33-0000-7000-8000-0000000000b9"),
    ],
)
def test_an_upload_the_stores_do_not_name_is_not_placed(tmp_path: Path, entry: dict[str, Any]) -> None:
    served = channel(tmp_path, entry)
    body, _header, _key = envelope()
    with pytest.raises(builds.Refused, match=archive.NOT_PLACED):
        opened(served, body)
    assert served.taken_refusals() == {}


def test_a_channel_without_images_or_with_a_build_order_takes_no_vm_image(tmp_path: Path) -> None:
    body, _header, _key = envelope()
    with pytest.raises(builds.Refused, match=archive.NOT_PLACED):
        opened(channel(tmp_path, images=False), body)
    served = channel(tmp_path)
    served.update_stores([])
    served.update([{"build_id": BUILD, "device": DEVICE, "placement": 1, "state": "upload", "rule": {}}])
    with pytest.raises(builds.Refused, match=archive.NOT_PLACED):  # an order of `central.builds` admits no image
        opened(served, body)


def test_a_wrong_signature_or_kind_is_refused(tmp_path: Path) -> None:
    served = channel(tmp_path)
    body, _header, _key = envelope()
    with pytest.raises(builds.Refused, match=archive.SIGNATURE_INVALID):
        served.open_image(BUILD, DEVICE, 1, body, sig(OTHER_DEV, body=body), kind=archive.VM_IMAGE)
    with pytest.raises(builds.Refused, match=archive.SIGNATURE_INVALID):  # signed for another kind
        served.open_image(BUILD, DEVICE, 1, body, sig(body=body), kind=archive.IMAGE)
    image_header = builds.build_header(
        kind=archive.IMAGE, build_id=BUILD, device=DEVICE, size=len(DATA), parts=3, sha256=handover.digest(DATA)
    )
    key = handover.new_key()
    other = json.dumps(
        {"transfer": handover.envelope(image_header, handover.seal_key(EXE.keys.kem, image_header, EXECUTOR, key))}
    ).encode()
    with pytest.raises(builds.Refused, match=archive.REQUEST_INVALID):  # an image archive's envelope
        opened(served, other)


@pytest.mark.parametrize(
    ("over", "code"),
    [
        ({"max_bytes": PART}, archive.OVERSIZED),
        ({"size_bytes": 1}, archive.IMAGE_MISMATCH),
        ({"sha256": "0" * 64}, archive.IMAGE_MISMATCH),
    ],
)
def test_an_image_out_of_its_bounds_is_refused_and_noted(tmp_path: Path, over: dict[str, Any], code: str) -> None:
    served = channel(tmp_path, store(**over))
    body, _header, _key = envelope()
    with pytest.raises(builds.Refused, match=code):
        opened(served, body)
    assert served.taken_refusals() == {(BUILD, 1): code}
    assert served.taken_refusals() == {}  # taken once


def test_the_bound_is_at_most_the_largest_image(tmp_path: Path) -> None:
    served = channel(tmp_path, store(max_bytes=2 * handover.IMAGE_BYTES))
    assert served._bounds(archive.VM_IMAGE, served.stores[0])[0] == handover.IMAGE_BYTES


def test_another_whole_is_incomplete_and_a_changed_part_invalid(tmp_path: Path) -> None:
    other = os.urandom(len(DATA))
    served = channel(tmp_path, store(sha256=hashlib.sha256(other).hexdigest()))
    header = builds.build_header(
        kind=archive.VM_IMAGE, build_id=BUILD, device=DEVICE, size=len(DATA), parts=3, sha256=handover.digest(other)
    )
    key = handover.new_key()
    body = json.dumps(
        {"transfer": handover.envelope(header, handover.seal_key(EXE.keys.kem, header, EXECUTOR, key))}
    ).encode()
    opened(served, body)
    put(served, header, key, 0, DATA[:PART])
    put(served, header, key, 1, DATA[PART : 2 * PART])
    with pytest.raises(builds.Refused, match=archive.IMAGE_INCOMPLETE):
        put(served, header, key, 2, DATA[2 * PART :])
    assert list((tmp_path / "images").iterdir()) == []
    assert served.taken_refusals() == {(BUILD, 1): archive.IMAGE_INCOMPLETE}
    served = channel(tmp_path)
    body, header, key = envelope()
    opened(served, body)
    sealed = bytearray(handover.seal_part(key, header, 0, DATA[:PART]))
    sealed[-1] ^= 1
    with pytest.raises(builds.Refused, match=archive.PART_INVALID):
        served.image_part(
            BUILD,
            DEVICE,
            1,
            0,
            body=bytes(sealed),
            sig=sig(method="PUT", part=0, body=bytes(sealed)),
            kind=archive.VM_IMAGE,
        )
    assert served.taken_refusals() == {}  # a broken part is no refusal of the build
    assert served.vm_ups == {}


def test_an_attempt_no_longer_named_drops_its_upload_and_its_refusal(tmp_path: Path) -> None:
    served = channel(tmp_path)
    body, _header, _key = envelope()
    opened(served, body)
    served.refusals[(BUILD, 1)] = archive.OVERSIZED
    served.update_stores([store()])
    assert len(served.vm_ups) == 1
    served.update([])  # the orders of the builds leave the uploads of the images alone
    assert len(served.vm_ups) == 1
    served.update_stores([store(placements=2)])
    assert served.vm_ups == {}
    assert served.refusals == {}
    assert not (tmp_path / "images" / f"{BUILD}.part").exists()


@dataclass
class Rig:
    """An upload of either kind with every part but its last taken."""

    served: archive.Channel
    kind: str
    last: Callable[[], object]
    reopen: Callable[[], object]
    folder: Path
    final: Path
    data: bytes


def all_but_last(tmp_path: Path, kind: str) -> Rig:
    if kind == archive.VM_IMAGE:
        served = channel(tmp_path)
        body, header, key = envelope()
        opened(served, body)
        put(served, header, key, 0, DATA[:PART])
        put(served, header, key, 1, DATA[PART : 2 * PART])
        folder = tmp_path / "images"
        return Rig(
            served,
            kind,
            lambda: put(served, header, key, 2, DATA[2 * PART :]),
            lambda: opened(served, envelope()[0]),
            folder,
            folder / SHA,
            DATA,
        )
    folder = tmp_path / "builds"
    folder.mkdir()
    served = build_channel(folder, order("upload"))
    body, header, key = build_envelope()
    served.open_image(BUILD, DEVICE, 1, body, build_sig(kind=archive.IMAGE, body=body))
    build_put(served, header, key, 0, IMAGE_DATA[:PART])
    again = build_envelope()[0]
    return Rig(
        served,
        kind,
        lambda: build_put(served, header, key, 1, IMAGE_DATA[PART:]),
        lambda: served.open_image(BUILD, DEVICE, 1, again, build_sig(kind=archive.IMAGE, body=again)),
        folder,
        folder / f"{BUILD}.image",
        IMAGE_DATA,
    )


class Unclosable:
    """A partial file whose closing fails, as a full disk fails its last flush."""

    def __init__(self, handle: IO[bytes]) -> None:
        self.handle = handle

    def write(self, data: bytes) -> int:
        return self.handle.write(data)

    def close(self) -> None:
        self.handle.close()
        raise OSError(28, "no space left on device")


def no_space(*args: object) -> None:
    del args
    raise OSError(28, "no space left on device")


@pytest.mark.parametrize("kind", [archive.IMAGE, archive.VM_IMAGE])
@pytest.mark.parametrize("how", ["close", "replace"])
def test_no_kind_acknowledges_a_last_part_it_did_not_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, how: str
) -> None:
    """A last part whose closing or renaming fails ends the upload with its error; the same part again is no
    acknowledgement of an archive or image that does not exist (Review 2 of #3292)."""
    rig = all_but_last(tmp_path, kind)
    uploads = rig.served._uploads(kind)
    with monkeypatch.context() as patched:
        if how == "replace":
            patched.setattr(os, "replace", no_space)
        else:
            for up in uploads.values():
                up.handle = cast(IO[bytes], Unclosable(up.handle))
        with pytest.raises(OSError, match="no space left"):
            rig.last()
    assert uploads == {}
    with pytest.raises(builds.Refused, match=archive.PART_ORDER):
        rig.last()
    assert not rig.final.exists()
    assert list(rig.folder.iterdir()) == []
    assert rig.served.taken_refusals() == {}  # a failure of the disk is no refusal of the build


@pytest.mark.parametrize("kind", [archive.IMAGE, archive.VM_IMAGE])
def test_a_new_opening_waits_for_a_last_part_being_committed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """An opening that replaces the upload cuts the partial file only after the last part of the older one is renamed,
    never under it, so no shortened file is published under the reported digest (Review 2 of #3292)."""
    rig = all_but_last(tmp_path, kind)
    renaming, replace = threading.Event(), os.replace

    def slow(source: Path, target: Path) -> None:
        renaming.set()
        time.sleep(0.3)  # an opening that does not wait for the rename cuts the file now
        replace(source, target)

    monkeypatch.setattr(os, "replace", slow)
    committing = threading.Thread(target=rig.last)
    committing.start()
    assert renaming.wait(5)
    reopening = threading.Thread(target=rig.reopen)
    reopening.start()
    committing.join(5)
    reopening.join(5)
    assert rig.final.read_bytes() == rig.data
    assert list(rig.served._uploads(kind)) == [(BUILD, 1)]  # the new opening's upload


@pytest.mark.parametrize("kind", [archive.IMAGE, archive.VM_IMAGE])
def test_an_attempt_replaced_during_its_opening_never_takes_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The hub replaces the attempt after the opening's first check and before it takes the build's partial file: the
    opening is `not_placed` and neither cuts nor holds that file, so the next update unlinks no file of the new attempt
    (Review 1 of #3292)."""
    if kind == archive.VM_IMAGE:
        served, folder = channel(tmp_path), tmp_path / "images"
        body = envelope()[0]

        def replace_attempt() -> None:
            served.update_stores([store(placements=2)])

        def open_it() -> object:
            return opened(served, body)
    else:
        folder = tmp_path / "builds"
        folder.mkdir()
        served = build_channel(folder, order("upload"))
        body = build_envelope()[0]

        def replace_attempt() -> None:
            served.update([order("upload", placement=2)])

        def open_it() -> object:
            return served.open_image(BUILD, DEVICE, 1, body, build_sig(kind=archive.IMAGE, body=body))

    bounds = served._bounds

    def replaced_meanwhile(found_kind: str, found: Mapping[str, Any]) -> tuple[int, object, object]:
        found_bounds = bounds(found_kind, found)
        replace_attempt()
        return found_bounds

    monkeypatch.setattr(served, "_bounds", replaced_meanwhile)
    with pytest.raises(builds.Refused, match=archive.NOT_PLACED):
        open_it()
    assert served._uploads(kind) == {}
    assert list(folder.iterdir()) == []


def test_a_failure_of_the_metadata_is_no_missing_image(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a missing file is a missing image; another failure of the lookup is its error, and a fetch answers it as
    `handle` answers one (`request_invalid`)."""
    served = channel(tmp_path)
    target = f"{archive.IMAGES_PREFIX}{SHA}"
    (tmp_path / "images" / SHA).write_bytes(DATA)
    assert served.images is not None
    with monkeypatch.context() as patched:
        patched.setattr(Path, "lstat", opening(PermissionError(13, "denied")))
        with pytest.raises(PermissionError):
            served.images.size(SHA)
        request = Request(target, fetch_headers(target))
        archive.serve_image(served, cast(BaseHTTPRequestHandler, request))
    assert (request.status, json.loads(request.wfile.getvalue())) == (400, {"error": archive.REQUEST_INVALID})


def test_the_image_store(tmp_path: Path) -> None:
    images = archive.ImageStore(tmp_path)
    (tmp_path / SHA).write_bytes(b"abc")
    (tmp_path / ("e" * 64)).write_bytes(b"old")
    (tmp_path / f"{BUILD}.part").write_bytes(b"p")
    (tmp_path / "gone.part").write_bytes(b"p")
    (tmp_path / ("f" * 64)).symlink_to(tmp_path / SHA)
    assert images.size(SHA) == 3
    assert images.size("f" * 64) is None  # a link is no image
    assert images.size("../x") is None
    assert images.size("0" * 64) is None
    removed = images.keep({SHA}, [BUILD])
    assert sorted(removed) == sorted(["e" * 64, "f" * 64, "gone.part"])
    assert sorted(path.name for path in tmp_path.iterdir()) == sorted([SHA, f"{BUILD}.part"])


def test_the_byte_range_and_the_host_line() -> None:
    assert archive.byte_range(None, 10) == (0, 10, False)
    assert archive.byte_range("bytes=2-", 10) == (2, 10, True)
    assert archive.byte_range("bytes=2-4", 10) == (2, 5, True)
    assert archive.byte_range("bytes=2-400", 10) == (2, 10, True)
    for bad in ("bytes=10-", "bytes=5-4", "bytes=-3", "bytes=1-2,4-5", "items=1-2", ""):
        with pytest.raises(builds.Refused, match=archive.RANGE_INVALID):
            archive.byte_range(bad, 10)
    assert archive.signed_host("https://Archive.Example:443/x") == "archive.example"
    assert archive.signed_host("https://archive.example:8443") == "archive.example:8443"
    assert archive.signed_host("https://[::1]:9000") == "[::1]:9000"
    assert archive.signed_host(None) is None
    assert archive.signed_host("ftp://archive.example") is None


# -- the fetch -------------------------------------------------------------------------------------------------------


def key_id(device: str = DEVICE) -> str:
    return "device." + device.replace("-", "")


def fetch_headers(
    target: str, *, party: Party = DEV, device: str = DEVICE, host: str = HOST, at: int = NOW, rng: str | None = None
) -> dict[str, str]:
    """The headers of a fetch as the launcher signs it (`launcher/internal/hub/client.go`, `requestTo`)."""
    nonce, agent_time = signing.b64url_encode(os.urandom(16)), signing.format_time(at)
    text = signing.request_text(key_id(device), "GET", host, target, agent_time, nonce, signing.sha256_hex(b""))
    found = {
        "Agent-Key": key_id(device),
        "Agent-Time": agent_time,
        "Agent-Nonce": nonce,
        "Agent-Signature": signing.b64url_encode(party.sig.sign(text)),
    }
    if rng is not None:
        found["Range"] = rng
    return found


def message(values: dict[str, str]) -> Message:
    found = Message()
    for name, value in values.items():
        found[name] = value
    return found


class Request:
    """The parts of `BaseHTTPRequestHandler` that `serve_image` uses, without a socket."""

    def __init__(self, target: str, headers: dict[str, str]) -> None:
        self.path, self.headers = target, message(headers)
        self.status = 0
        self.sent: dict[str, str] = {}
        self.wfile = io.BytesIO()
        self.close_connection = False

    def send_response(self, status: int) -> None:
        self.status = status

    def send_header(self, name: str, value: str) -> None:
        self.sent[name] = value

    def end_headers(self) -> None:
        pass


def test_a_fetch_is_signed_by_a_certified_device(tmp_path: Path) -> None:
    served = channel(tmp_path)
    target = f"{archive.IMAGES_PREFIX}{SHA}"
    assert served.fetching(message(fetch_headers(target)), target) == DEVICE
    assert served.fetching(message(fetch_headers(target, at=NOW - 120)), target) == DEVICE
    refused = [
        fetch_headers(target, party=OTHER_DEV),  # another key
        fetch_headers(target, device=OTHER),  # signed by the device, named as another one
        fetch_headers(target, host="other.example"),
        fetch_headers(target + "?part=1"),  # another target
        fetch_headers(target, at=NOW - 121),
        fetch_headers(target, at=NOW + 121),
        {**fetch_headers(target), "Agent-Key": "account.1"},
        {**fetch_headers(target), "Agent-Nonce": "short"},
        {**fetch_headers(target), "Agent-Time": "yesterday"},
        {**fetch_headers(target), "Agent-Signature": "not base64!"},
        {**fetch_headers(target), "Agent-Signature": signing.b64url_encode(bytes(63))},  # not 64 bytes
        {key: value for key, value in fetch_headers(target).items() if key != "Agent-Nonce"},
    ]
    unknown = str(uuid.UUID(int=7))
    refused.append(fetch_headers(target, device=unknown))
    for values in refused:
        with pytest.raises(builds.Refused, match=archive.SIGNATURE_INVALID):
            served.fetching(message(values), target)
    twice = message(fetch_headers(target))
    twice["Agent-Key"] = key_id()
    with pytest.raises(builds.Refused, match=archive.SIGNATURE_INVALID):  # a header named twice
        served.fetching(twice, target)
    served.host = None
    with pytest.raises(builds.Refused, match=archive.SIGNATURE_INVALID):  # no `ARCHIVE_URL`: no fetch
        served.fetching(message(fetch_headers(target)), target)


def test_both_ends_of_an_image_over_the_tls_front(tmp_path: Path) -> None:
    """The build device uploads with `upload_image` (kind `vm_image`); a launcher fetches it whole and one range."""
    cert = tls_material(tmp_path / "tls")
    served = channel(tmp_path)
    served.clock = time.time
    server = archive.Server(served, "127.0.0.1", 0, archive.tls_context(tmp_path / "tls"))
    server.start()
    trust = ssl.create_default_context(cafile=str(cert))
    (tmp_path / "image").write_bytes(DATA)
    base = f"https://127.0.0.1:{server.port}"
    target = f"{archive.IMAGES_PREFIX}{SHA}"

    def headers(**more: Any) -> dict[str, str]:
        return fetch_headers(more.pop("path", target), at=int(time.time()), **more)

    async def run() -> None:
        async with httpx.AsyncClient(verify=trust) as client:
            missing = await client.get(base + target, headers=headers())
            assert (missing.status_code, missing.json()) == (404, {"error": archive.IMAGE_MISSING})
            device = peer(server.port)
            sent = await archive.upload_image(client, device, BUILD, 1, tmp_path / "image", kind=archive.VM_IMAGE)
            assert sent == 3
            whole = await client.get(base + target, headers=headers())
            assert whole.status_code == 200
            assert whole.content == DATA
            assert whole.headers["Accept-Ranges"] == "bytes"
            part = await client.get(base + target, headers=headers(rng=f"bytes={PART}-{PART + 9}"))
            assert (part.status_code, part.content) == (206, DATA[PART : PART + 10])
            assert part.headers["Content-Range"] == f"bytes {PART}-{PART + 9}/{len(DATA)}"
            outside = await client.get(base + target, headers=headers(rng=f"bytes={len(DATA)}-"))
            assert (outside.status_code, outside.json()) == (416, {"error": archive.RANGE_INVALID})
            unsigned = await client.get(base + target)
            assert (unsigned.status_code, unsigned.json()) == (403, {"error": archive.SIGNATURE_INVALID})
            other = await client.get(base + target, headers=headers(party=OTHER_DEV))
            assert other.status_code == 403
            bad = f"{archive.IMAGES_PREFIX}xyz"
            wrong = await client.get(base + bad, headers=headers(path=bad))
            assert (wrong.status_code, wrong.json()) == (400, {"error": archive.REQUEST_INVALID})
            bodied = await client.request("GET", base + target, headers=headers(), content=b"x")
            assert bodied.status_code == 400

    try:
        asyncio.run(run())
    finally:
        server.stop()
    assert (tmp_path / "images" / SHA).read_bytes() == DATA


def test_an_image_gone_or_unreadable_at_its_opening(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An image removed between its size and its opening is `image_missing`; any other failure of the disk fails the
    call as `handle` answers one (`request_invalid`), never as a missing image."""
    served = channel(tmp_path)
    target = f"{archive.IMAGES_PREFIX}{SHA}"
    (tmp_path / "images" / SHA).write_bytes(DATA)
    served_whole = Request(target, fetch_headers(target))
    archive.serve_image(served, cast(BaseHTTPRequestHandler, served_whole))
    assert (served_whole.status, served_whole.wfile.getvalue()) == (200, DATA)
    cases = (
        (FileNotFoundError(2, "gone"), 404, archive.IMAGE_MISSING),
        (PermissionError(13, "denied"), 400, archive.REQUEST_INVALID),
    )
    for error, status, code in cases:
        request = Request(target, fetch_headers(target))
        with monkeypatch.context() as patched:
            patched.setattr(Path, "open", opening(error))
            archive.serve_image(served, cast(BaseHTTPRequestHandler, request))
        assert (request.status, json.loads(request.wfile.getvalue())) == (status, {"error": code})
        assert request.close_connection


def opening(failure: OSError) -> Callable[..., Any]:
    """A `Path.open` or `Path.lstat` that fails with `failure`."""

    def failing(*args: object, **kwargs: object) -> Any:
        del args, kwargs
        raise failure

    return failing


def test_an_image_that_ends_before_its_size_fails_the_copy() -> None:
    sent: list[bytes] = []
    archive._copy(io.BytesIO(b"abcdef"), sent.append, 1, 4)
    assert sent == [b"bcd"]
    with pytest.raises(OSError, match="ended before its size"):
        archive._copy(io.BytesIO(b"abc"), sent.append, 0, 5)


def test_the_routes_take_the_image_of_the_vms() -> None:
    assert archive._route(f"{archive.PREFIX}{BUILD}/vm_image") == (BUILD, "vm_image", None)
    assert archive._route(f"{archive.PREFIX}{BUILD}/vm_image/2") == (BUILD, "vm_image", 2)
