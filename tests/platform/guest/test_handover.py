"""U-GST-handover: the guest's part of an operation handed to a central executor (ADR-538 section 4b; 04-crypto.md
sections 4.15f and 4.15g; guest change ADR-538-P4-transfer; ``agent_guest.handover``, ``control_routes.handover``).

The guest builds the bytes of ``agent_runner.central.handover`` without importing it: every value the guest seals
opens with the runner's library, every value the runner's library seals opens in the guest, and the shared vectors
``contracts/vectors/central-result.json`` and ``central-item.json`` open in the guest."""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tarfile
import tracemalloc
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hpke as pyca_hpke
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_guest import bootkey, files, handover, tmux
from agent_guest.control import ControlContext
from agent_guest.control_routes import capture as capture_routes
from agent_guest.control_routes import handover as routes
from agent_guest.control_routes.capture import Capture
from agent_guest.state import Session
from agent_runner.central import handover as runner
from agent_runner.crypto import aead, hpke, keys
from agent_runner.crypto.encoding import body_json
from agent_runner.crypto.encoding import parse_json as runner_parse
from agent_runner.crypto.errors import CryptoError

from .conftest import ControlClient

Json = dict[str, Any]
SID = "01a1ee56-5e00-7003-8f1b-340691d99f10"
OP = "01a27c8e-0000-7000-8000-0000000000a1"
EXECUTOR = "01a27c8e-0000-7000-8000-0000000000e1"
CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"
BASE = f"/v1/sessions/{SID}/handover/{OP}"


def raw(text: str) -> bytes:
    return handover.unb64u(text, "")


def boot_of(private: bytes) -> bootkey.BootKey:
    """The guest's own boot key class holding a fixed private key (as the relay grant's tests build it)."""
    return bootkey.BootKey(pyca_hpke, X25519PrivateKey.from_private_bytes(private), InvalidTag)


def executor_identity() -> keys.Identity:
    return keys.Identity.from_raw(os.urandom(32), os.urandom(32))


def guest_executor(identity: keys.Identity, op_type: str = "github.commit") -> handover.Executor:
    return handover.Executor(EXECUTOR, 7, identity.kem_public(), op_type)


# -- the shared vectors ---------------------------------------------------------------------------------------------


def load(name: str) -> Json:
    found: Json = json.loads((CONTRACTS / "vectors" / f"{name}.json").read_text("utf-8"))
    return found


def test_the_guest_opens_the_results_and_transfers_of_the_vectors() -> None:
    found = load("central-result")
    ids = found["ids"]
    executor = handover.Executor(ids["executor"], 0, b"", found["result"]["type"])
    boot = boot_of(raw(found["boot"]["private"]))
    result = handover.open_result(
        boot, executor, ids["operation_id"], ids["session_id"], raw(found["result"]["sealed"])
    )
    assert result == found["result"]["result"]
    again = boot_of(raw(found["boot_2"]["private"]))
    sealed = raw(found["result"]["redelivered"])
    assert handover.open_result(again, executor, ids["operation_id"], ids["session_id"], sealed) == result
    with pytest.raises(handover.Stale):
        handover.open_result(again, executor, ids["operation_id"], ids["session_id"], raw(found["result"]["sealed"]))
    for name, op_type in (("archive", "github.checkout"), ("large_result", "web.request")):
        entry = found[name]
        typed = handover.Executor(ids["executor"], 0, b"", op_type)
        opened = handover.open_result(boot, typed, ids["operation_id"], ids["session_id"], raw(entry["sealed"]))
        named = handover.downward_of(typed, opened)
        assert named is not None
        downward = handover.Downward(named[0], named[1], ids["operation_id"], ids["session_id"])
        assert downward.header == entry["header"]
        key = downward.open_key(boot, raw(entry["key_items"][0]["sealed"]))
        frames = b"".join(handover.frame(raw(part)) for part in entry["parts"])
        sink = io.BytesIO()
        assert downward.receive(key, io.BytesIO(frames), sink) == entry["header"]["bytes"]
        assert sink.getvalue() == raw(entry["plaintext"])


def test_the_runner_opens_what_the_guest_seals_like_the_item_vectors() -> None:
    """The guest's item has the form of the vectors' item: the runner's ``open_item`` takes it with the same body."""
    found = load("central-item")
    first = found["executors"][0]
    ids = found["ids"]
    executor = handover.Executor(first["device"], first["seq"], raw(first["kem"]), "web.request")
    body = found["items"]["params"]["body"]
    item = handover.seal_item(executor, ids["operation_id"], ids["session_id"], body)
    assert item["fields"] == found["items"]["params"]["item"]["fields"]
    private = keys.x25519_private(raw(first["kem_private"]))
    named = {"operation_id": ids["operation_id"], "session_id": ids["session_id"], "executor": first["device"]}
    assert runner.open_item(private, item, seq=first["seq"], **named) == ("params", body)


# -- the format module ----------------------------------------------------------------------------------------------


def test_encodings_and_the_parser_refuse_every_other_form() -> None:
    assert handover.b64u(b"\xfb\xff") == "-_8"
    assert handover.unb64u("-_8", "/x") == b"\xfb\xff"
    for bad in (None, "-_8=", "-_9", "abcde", "a b"):
        with pytest.raises(handover.Invalid) as error:
            handover.unb64u(bad, "/x")
        assert error.value.pointer == "/x"
    assert handover.encoded_bytes(bytes(3)) == 4
    assert handover.encoded_bytes(bytes(4)) == 6
    assert handover.canonical({"b": 1, "a": "x"}) == b'{"a":"x","b":1}'
    assert handover.body_json({"a": "ä"}) == '{"a":"ä"}'.encode()
    assert handover.parse(b'{"a":[1]}', "/p") == {"a": [1]}
    for bad_json in (b"{", b"NaN", b'{"a":Infinity}', b"\xff", b"[" * 100_000 + b"]" * 100_000, *UNENCODABLE):
        with pytest.raises(handover.Invalid):
            handover.parse(bad_json, "/p")


UNENCODABLE = (b'{"a":1,"a":2}', b'{"a":1e400}', b'{"a":"\\ud800"}')
"""Plaintexts the runner's parser refuses or body JSON cannot encode again: a repeated key, a number out of range and
a lone surrogate."""


def nested(depth: int) -> bytes:
    """A body JSON whose deepest value lies ``depth`` levels below the root."""
    return b'{"a":' * depth + b"1" + b"}" * depth


def test_the_parser_allows_the_depth_of_the_runner_and_the_web() -> None:
    """#1367: the root is depth 0, a value at ``MAX_DEPTH`` (64) is taken, one deeper is ``Invalid`` - on every Python
    version, also 3.14, whose decoder parses 50000 levels without a ``RecursionError``."""
    assert handover.MAX_DEPTH == 64
    assert handover.parse(nested(64), "/p") == json.loads(nested(64))
    assert handover.parse(b"[" * 65 + b"]" * 65, "/p") is not None  # an empty container at depth 64
    for raw_json in (nested(65), b"[" * 66 + b"]" * 66, b"[" * 50_000 + b"1" + b"]" * 50_000):
        with pytest.raises(handover.Invalid) as error:
            handover.parse(raw_json, "/p")
        assert error.value.pointer == "/p"
    assert handover.within_depth([[]])
    assert not handover.within_depth(json.loads(nested(65)))


@pytest.mark.parametrize("leaf", ["1", "[]", "{}", '{"a":1}'])
@pytest.mark.parametrize("depth", [0, 1, 63, 64, 65, 66, 5000])
def test_the_parser_counts_the_depth_of_every_leaf_like_the_runner(depth: int, leaf: str) -> None:
    """The verdicts of the runner's ``parse_json``: ``depth`` arrays around ``leaf`` are taken exactly when the deepest
    value lies at most ``MAX_DEPTH`` below the root."""
    deepest = depth + (1 if leaf == '{"a":1}' else 0)
    raw_json = b"[" * depth + leaf.encode() + b"]" * depth
    taken = deepest <= handover.MAX_DEPTH
    if taken:
        assert handover.parse(raw_json, "/p") == runner_parse(raw_json)
    else:
        with pytest.raises(handover.Invalid):
            handover.parse(raw_json, "/p")
        with pytest.raises(CryptoError, match=r"^header_invalid$"):
            runner_parse(raw_json)
    value: object = json.loads(leaf)
    for _ in range(depth):
        value = [value]
    assert handover.within_depth(value) is taken


def test_the_depth_walk_keeps_no_state_per_child() -> None:
    """#1367 Review 2: the walk holds one iterator per open container, never the children of a wide result."""
    wide_list = [[1, 2]] * 200_000
    wide_dict = {str(index): [index] for index in range(20_000)}
    for value in (wide_list, wide_dict, [wide_list]):
        tracemalloc.start()
        try:
            assert handover.within_depth(value)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert peak < 16 * 1024, peak


def test_an_item_is_sealed_only_with_a_body_the_executor_parses() -> None:
    """``seal_item`` refuses a body deeper than ``MAX_DEPTH`` before it seals it (``Invalid`` at ``/params``); a body
    at the limit opens at the runner's ``open_item``."""
    identity = executor_identity()
    executor = guest_executor(identity, "web.request")
    at_limit: Json = {"params": json.loads(nested(63))}
    item = handover.seal_item(executor, OP, SID, at_limit)
    named = {"operation_id": OP, "session_id": SID, "executor": EXECUTOR}
    assert runner.open_item(identity.kem, item, seq=7, **named) == ("params", at_limit)
    deep: Any = 1
    for _ in range(50_000):
        deep = [deep]
    for body in ({"params": json.loads(nested(64))}, {"params": deep}):
        with pytest.raises(handover.Invalid) as error:
            handover.seal_item(executor, OP, SID, body)
        assert error.value.pointer == "/params"


def test_an_item_is_bounded_by_its_encoded_content() -> None:
    identity = executor_identity()
    executor = guest_executor(identity)
    with pytest.raises(handover.TooLarge):
        handover.seal_item(executor, OP, SID, {"params": {"body": "x" * handover.RELAY_BYTES}})


def test_an_upward_transfer_opens_at_the_executor_and_refuses_another_source() -> None:
    identity = executor_identity()
    executor = guest_executor(identity)
    plaintext = os.urandom(handover.PART_BYTES + 5)
    sha256 = handover.b64u(hashlib.sha256(plaintext).digest())
    named = {"operation_id": OP, "session_id": SID}
    upward = handover.Upward(executor, "commit_snapshot", size=len(plaintext), sha256=sha256, **named)
    assert upward.header["parts"] == 2
    frames = list(upward.frames(io.BytesIO(plaintext)))
    header, key = runner.open_envelope(identity.kem, upward.envelope, executor=EXECUTOR, **named)
    assert header == upward.header
    parts = [chunk[handover.FRAME_BYTES :] for chunk in frames]
    assert runner.open_parts(key, header, parts) == plaintext
    for other in (plaintext[:-1], plaintext + b"x", plaintext[:-1] + b"y", b""):
        with pytest.raises(handover.Invalid):
            list(upward.frames(io.BytesIO(other)))
    # the shared format carries at least one byte: an empty file is no transfer, only above the bound is too large
    with pytest.raises(handover.Invalid) as invalid:
        handover.Upward(executor, "commit_snapshot", size=0, sha256=sha256, **named)
    assert invalid.value.pointer == "/source"
    with pytest.raises(CryptoError, match="header_invalid"):
        runner.transfer_header(direction="up", kind="workspace_listing", size=0, parts=0, sha256=sha256, **named)
    handover.Upward(executor, "commit_snapshot", size=handover.ARCHIVE_BYTES, sha256=sha256, **named)
    with pytest.raises(handover.TooLarge):
        handover.Upward(executor, "commit_snapshot", size=handover.ARCHIVE_BYTES + 1, sha256=sha256, **named)


def test_a_result_opens_only_as_the_operations_result() -> None:
    boot = boot_of(os.urandom(32))
    executor = handover.Executor(EXECUTOR, 7, b"", "github.comment")
    fields = runner.result_fields(executor=EXECUTOR, operation_id=OP, session_id=SID, recipient=runner.BOOT)
    public = boot.public
    good = runner.seal_result(public, fields, op_type="github.comment", result={"id": 1})
    assert handover.open_result(boot, executor, OP, SID, good) == {"id": 1}
    info = runner.result_info(fields)
    for plaintext in (body_json({"result": 1, "type": "web.request"}), body_json([1]), b"{"):
        with pytest.raises(handover.Invalid):
            handover.open_result(boot, executor, OP, SID, hpke.seal(public, info, plaintext))
    with pytest.raises(handover.Stale):
        handover.open_result(boot, executor, SID, OP, good)


def test_descriptors_and_the_transfers_a_result_names() -> None:
    sha = handover.b64u(bytes(32))
    checkout = handover.Executor(EXECUTOR, 7, b"", "github.checkout")
    desc = {"bytes": 3, "parts": 1, "sha256": sha}
    assert handover.downward_of(checkout, [1]) is None
    assert handover.downward_of(checkout, {"files": 1}) is None
    assert handover.downward_of(checkout, {"large": desc}) == ("result", (3, 1, sha))
    assert handover.downward_of(checkout, {"archive": desc, "repo": "o/r"}) == ("checkout", (3, 1, sha))
    with pytest.raises(handover.Invalid):
        handover.downward_of(handover.Executor(EXECUTOR, 7, b"", "web.request"), {"archive": desc})
    bad_ones: list[object] = [
        [],
        {"bytes": 3, "parts": 1},
        {**desc, "bytes": True},
        {**desc, "parts": "1"},
        {**desc, "bytes": 0},
        {**desc, "parts": 4},
        {**desc, "parts": 0},
        {**desc, "sha256": handover.b64u(bytes(31))},
    ]
    for bad in bad_ones:
        with pytest.raises(handover.Invalid):
            handover.descriptor(bad, 10, "/d")


def downward_of_plaintext(boot: bootkey.BootKey, plaintext: bytes, part_bytes: int) -> tuple[Any, bytes, bytes]:
    """A downward archive of ``plaintext`` as the runner's library seals it: (Downward, key item, framed parts)."""
    pieces = runner.split(plaintext, part_bytes)
    sha = runner.digest(plaintext)
    head = runner.transfer_header(
        direction="down",
        kind="checkout",
        operation_id=OP,
        session_id=SID,
        size=len(plaintext),
        parts=len(pieces),
        sha256=sha,
    )
    key = runner.new_key()
    downward = handover.Downward("checkout", (len(plaintext), len(pieces), sha), OP, SID)
    sealed_key = runner.seal_key(boot.public, head, runner.BOOT, key)
    framed = b"".join(handover.frame(part) for part in runner.seal_parts(key, head, pieces))
    return downward, sealed_key, framed


def test_a_downward_transfer_is_taken_only_whole() -> None:
    boot = boot_of(os.urandom(32))
    plaintext = b"0123456789"
    downward, sealed_key, framed = downward_of_plaintext(boot, plaintext, 4)
    key = downward.open_key(boot, sealed_key)
    sink = io.BytesIO()
    assert downward.receive(key, io.BytesIO(framed), sink) == 10
    assert sink.getvalue() == plaintext
    with pytest.raises(handover.Stale):
        downward.open_key(boot_of(os.urandom(32)), sealed_key)
    with pytest.raises(handover.Invalid):  # a key item whose plaintext is no data key
        downward.open_key(boot, hpke.seal(boot.public, handover.key_info(downward.header, "boot"), b"k"))
    first = int.from_bytes(framed[:4], "big")
    broken = {
        "a part of no length": (0).to_bytes(4, "big") + framed[4:],
        "a part above its bound": (handover.PART_CT_BYTES + 1).to_bytes(4, "big") + framed[4:],
        "a changed byte": framed[:10] + bytes([framed[10] ^ 1]) + framed[11:],
        "a missing part": framed[: 4 + first],
        "bytes after the last part": framed + b"x",
        "a cut part": framed[:-1],
    }
    for name, body in broken.items():
        with pytest.raises(handover.Invalid):
            downward.receive(key, io.BytesIO(body), io.BytesIO())
        assert name
    # parts that open but are more or other than the descriptor names
    longer = handover.Downward("checkout", (9, 3, runner.digest(plaintext)), OP, SID)
    lk = longer.open_key(boot, runner.seal_key(boot.public, runner.check_header(longer.header), "boot", key))
    pieces = [b"0123", b"4567", b"89"]
    over = b"".join(
        handover.frame(aead.seal_blob(lk, piece, handover.part_aad(longer.header, index)))
        for index, piece in enumerate(pieces)
    )
    with pytest.raises(handover.Invalid):
        longer.receive(lk, io.BytesIO(over), io.BytesIO())
    other = handover.Downward("checkout", (10, 3, runner.digest(b"x" * 10)), OP, SID)
    ok = other.open_key(boot, runner.seal_key(boot.public, runner.check_header(other.header), "boot", key))
    wrong = b"".join(
        handover.frame(aead.seal_blob(ok, piece, handover.part_aad(other.header, index)))
        for index, piece in enumerate(pieces)
    )
    with pytest.raises(handover.Invalid):
        other.receive(ok, io.BytesIO(wrong), io.BytesIO())


def test_the_bootkey_primitives() -> None:
    # a key of another length, and a small-order point of the right length (32 zero bytes) whose shared secret the
    # library refuses inside the seal: both are key_invalid, never a plain ValueError
    for public in (bytes(31), bytes(32)):
        with pytest.raises(bootkey.BootKeyError) as error:
            bootkey.seal_to(public, b"info", b"x")
        assert error.value.code == "key_invalid"
    with pytest.raises(handover.Invalid) as invalid:
        handover.check_key(bytes(32))
    assert invalid.value.pointer == "/kem"
    handover.check_key(executor_identity().kem_public())
    key = os.urandom(32)
    blob = bootkey.aead_seal(key, b"plain", b"aad")
    assert bootkey.aead_open(key, blob, b"aad") == b"plain"
    for bad in (blob[:27], blob[:-1] + bytes([blob[-1] ^ 1])):
        with pytest.raises(bootkey.BootKeyError) as error:
            bootkey.aead_open(key, bad, b"aad")
        assert error.value.code == "decrypt_failed"


# -- the control routes ---------------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def quiet_capture(context: ControlContext) -> Iterator[Capture]:
    created = capture_routes.install(context, Capture(context, tmux.Tmux(scope=False), scan_seconds=3600))
    yield created
    for session_id in list(created.sessions):
        created.agent_ended(session_id)


@pytest.fixture
def ws(tmp_path: Path, context: ControlContext) -> Iterator[Session]:
    """A working session of the test user with an empty workspace (as ``test_files.py``)."""
    base = tmp_path / "sessions" / SID
    (base / "work").mkdir(parents=True)
    session = Session(
        id=SID,
        uid=os.getuid(),
        token_sha256="0" * 64,
        state="working",
        workspace=str(base / "work"),
        claude_session_id=None,
        created_at="2026-11-21T10:00:00.000Z",
    )
    context.state.save_session(session)
    yield session
    assert [p.name for p in base.iterdir() if p.name.startswith(".files-")] == []


def put_executor(client: ControlClient, identity: keys.Identity, op_type: str) -> None:
    body = {"executor": EXECUTOR, "seq": 7, "kem": handover.b64u(identity.kem_public()), "type": op_type}
    reply = client.request("PUT", BASE, body)
    assert (reply.status, reply.json()) == (200, {})


def frames_of(body: bytes) -> list[bytes]:
    parts, at = [], 0
    while at < len(body):
        length = int.from_bytes(body[at : at + 4], "big")
        parts.append(body[at + 4 : at + 4 + length])
        at += 4 + length
    return parts


def test_routes_need_an_active_session_and_the_operations_executor(
    ws: Session, context: ControlContext, control_client: ControlClient
) -> None:
    for method, path in (("POST", "/params"), ("POST", "/result")):
        reply = control_client.request(method, BASE + path, {"params": {}} if path == "/params" else {"sealed": "AA"})
        assert (reply.status, reply.json()["error"]) == (409, "state_conflict")
    other = f"/v1/sessions/01a1ee56-5e00-7003-8f1b-340691d99f11/handover/{OP}"
    identity = executor_identity()
    body = {"executor": EXECUTOR, "seq": 7, "kem": handover.b64u(identity.kem_public()), "type": "github.commit"}
    assert control_client.request("PUT", other, body).status == 404
    put_executor(control_client, identity, "github.commit")
    assert (SID, OP) in routes.operations(context).items
    # an operation of a session that ended goes with the next hand-over
    context.state.save_session(Session(**{**vars(ws), "state": "stopped"}))
    assert control_client.request("POST", BASE + "/params", {"params": {}}).status == 404
    context.state.save_session(ws)
    routes.operations(context).put(("x", "y"), routes.Operation(guest_executor(identity)), {SID})
    put_executor(control_client, identity, "github.commit")
    assert ("x", "y") not in routes.operations(context).items


def test_an_executor_key_nothing_can_be_sealed_to_is_never_stored(
    ws: Session, context: ControlContext, control_client: ControlClient
) -> None:
    # 32 zero bytes pass the schema's b64u_32 but are a small-order point: refused at /kem, before anything is stored
    body = {"executor": EXECUTOR, "seq": 7, "kem": handover.b64u(bytes(32)), "type": "github.commit"}
    reply = control_client.request("PUT", BASE, body)
    assert (reply.status, reply.json()["error"], reply.json()["detail"]["pointers"]) == (
        400,
        "request_invalid",
        ["/kem"],
    )
    assert (SID, OP) not in routes.operations(context).items
    (Path(ws.workspace) / "r").mkdir()
    (Path(ws.workspace) / "r" / "f").write_bytes(b"f")
    for path, request in (("/export", {"kind": "commit_snapshot", "dir": "r"}), ("/params", {"params": {}})):
        reply = control_client.request("POST", BASE + path, request)
        assert (reply.status, reply.json()["error"]) == (409, "state_conflict")
    # it replaces no executor named before either
    identity = executor_identity()
    put_executor(control_client, identity, "github.commit")
    assert control_client.request("PUT", BASE, body).status == 400
    assert routes.operations(context).items[(SID, OP)].executor.kem == identity.kem_public()


def test_the_export_of_a_commit_and_its_params_item_open_at_the_executor(
    ws: Session, control_client: ControlClient
) -> None:
    identity = executor_identity()
    put_executor(control_client, identity, "github.commit")
    root = Path(ws.workspace) / "repos" / "o" / "r"
    root.mkdir(parents=True)
    (root / "a.txt").write_bytes(b"alpha\n")
    (root / "run.sh").write_bytes(b"#!/bin/sh\n")
    (root / "run.sh").chmod(0o700)
    reply = control_client.request("POST", BASE + "/export", {"kind": "commit_snapshot", "dir": "repos/o/r"})
    assert reply.status == 200
    assert reply.headers["Content-Type"] == "application/octet-stream"
    assert (reply.headers["X-Export-Files"], reply.headers["X-Export-Bytes"]) == ("2", "16")
    params = {"repo": "o/r", "branch": "feature/x", "message": "Grüsse."}
    item = control_client.request("POST", BASE + "/params", {"params": params}).json()["item"]
    named = {"operation_id": OP, "session_id": SID, "executor": EXECUTOR}
    kind, body = runner.open_item(identity.kem, item, seq=7, **named)
    assert (kind, body["params"]) == ("params", params)
    header, key = runner.open_envelope(
        identity.kem, body["transfer"], operation_id=OP, session_id=SID, executor=EXECUTOR
    )
    archive = runner.open_parts(key, header, frames_of(reply.body))
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        names = tar.getnames()
        manifest = json.loads(tar.extractfile(files.MANIFEST).read())  # type: ignore[union-attr]
    assert names == [files.MANIFEST, "a.txt", "run.sh"]
    assert [entry["mode"] for entry in manifest["files"]] == ["100644", "100755"]


@pytest.mark.parametrize("object_format", ["sha1", "sha256"])
def test_the_workspace_listing_names_paths_blobs_and_modes(
    ws: Session, control_client: ControlClient, object_format: str
) -> None:
    identity = executor_identity()
    put_executor(control_client, identity, "github.merge_base")
    root = Path(ws.workspace) / "r"
    (root / "d").mkdir(parents=True)
    (root / "d" / "b").write_bytes(b"bee\n")
    (root / "a").write_bytes(b"")
    request = {"kind": "workspace_listing", "dir": "r", "object_format": object_format}
    reply = control_client.request("POST", BASE + "/export", request)
    assert reply.status == 200
    item = control_client.request("POST", BASE + "/params", {"params": {"repo": "o/r"}}).json()["item"]
    _, body = runner.open_item(identity.kem, item, seq=7, operation_id=OP, session_id=SID, executor=EXECUTOR)
    header, key = runner.open_envelope(
        identity.kem, body["transfer"], operation_id=OP, session_id=SID, executor=EXECUTOR
    )
    assert header["kind"] == "workspace_listing"
    listing = runner.open_parts(key, header, frames_of(reply.body))

    def blob(data: bytes) -> str:
        made = hashlib.sha256() if object_format == "sha256" else hashlib.sha1(usedforsecurity=False)
        made.update(f"blob {len(data)}\0".encode() + data)
        return made.hexdigest()

    lines = [("a", blob(b"")), ("d/b", blob(b"bee\n"))]
    assert listing == b"".join(f"{path}\x00{sha}\x00100644\n".encode() for path, sha in lines)


FORGED_MODE = "100644\n.git/hooks/x\x00" + "0" * 40 + "\x00100755"
"""A mode that would inject a forged line if the listing took a session's file as its manifest."""


@pytest.mark.parametrize(
    "own",
    [b"not json {", json.dumps({"files": [{"path": ".git/config", "mode": FORGED_MODE}]}).encode()],
)
def test_a_sessions_own_manifest_file_is_listed_as_a_file(
    ws: Session, control_client: ControlClient, own: bytes
) -> None:
    # only the first member is the export's manifest; a file of the same name is a file like any other
    identity = executor_identity()
    put_executor(control_client, identity, "github.merge_base")
    root = Path(ws.workspace) / "r"
    root.mkdir()
    (root / files.MANIFEST).write_bytes(own)
    (root / "a").write_bytes(b"alpha\n")
    (root / "run.sh").write_bytes(b"#!/bin/sh\n")
    (root / "run.sh").chmod(0o700)
    request = {"kind": "workspace_listing", "dir": "r", "object_format": "sha1"}
    reply = control_client.request("POST", BASE + "/export", request)
    assert reply.status == 200
    item = control_client.request("POST", BASE + "/params", {"params": {"repo": "o/r"}}).json()["item"]
    _, body = runner.open_item(identity.kem, item, seq=7, operation_id=OP, session_id=SID, executor=EXECUTOR)
    header, key = runner.open_envelope(
        identity.kem, body["transfer"], operation_id=OP, session_id=SID, executor=EXECUTOR
    )
    listing = runner.open_parts(key, header, frames_of(reply.body))

    def blob(data: bytes) -> str:
        return hashlib.sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()

    lines = [
        (files.MANIFEST, blob(own), "100644"),
        ("a", blob(b"alpha\n"), "100644"),
        ("run.sh", blob(b"#!/bin/sh\n"), "100755"),
    ]
    assert listing == b"".join(f"{path}\x00{sha}\x00{mode}\n".encode() for path, sha, mode in lines)


def test_a_listing_names_only_git_modes() -> None:
    # a mode outside 100644/100755, or a member the manifest does not name, is never written as a line
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w") as tar:
        for name, data in ((files.MANIFEST, b"{}"), ("f", b"x")):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    refused: list[dict[str, Any]] = [{"files": [{"path": "f", "mode": "100644\nevil"}]}, {"files": []}]
    for manifest in refused:
        archive.seek(0)
        with pytest.raises(handover.Invalid):
            routes.listing(archive, "sha1", manifest)
    archive.seek(0)
    good = routes.listing(archive, "sha1", {"files": [{"path": "f", "mode": "100755"}]})
    assert good.startswith(b"f\x00")
    assert good.endswith(b"\x00100755\n")


def test_a_workspace_listing_of_no_file_is_refused_at_dir(
    ws: Session, context: ControlContext, control_client: ControlClient
) -> None:
    # the shared transfer format carries at least one byte (runner transfer_header): an empty listing is no transfer
    put_executor(control_client, executor_identity(), "github.merge_base")
    (Path(ws.workspace) / "empty").mkdir()
    request = {"kind": "workspace_listing", "dir": "empty", "object_format": "sha1"}
    reply = control_client.request("POST", BASE + "/export", request)
    assert (reply.status, reply.json()["error"], reply.json()["detail"]["pointers"]) == (
        400,
        "request_invalid",
        ["/dir"],
    )
    assert routes.operations(context).items[(SID, OP)].envelope is None


def test_the_export_refuses_what_its_operation_does_not_send(
    ws: Session, control_client: ControlClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity = executor_identity()
    put_executor(control_client, identity, "github.commit")
    (Path(ws.workspace) / "r").mkdir()
    (Path(ws.workspace) / "r" / "f").write_bytes(b"f")
    cases = [
        ({"kind": "workspace_listing", "dir": "r", "object_format": "sha1"}, 400, "/kind"),
        ({"kind": "commit_snapshot", "dir": "r", "object_format": "sha1"}, 400, "/object_format"),
        ({"kind": "commit_snapshot", "dir": "missing"}, 404, None),
    ]
    for request, status, pointer in cases:
        reply = control_client.request("POST", BASE + "/export", request)
        assert reply.status == status
        if pointer is not None:
            assert reply.json()["detail"]["pointers"] == [pointer]
    monkeypatch.setattr(handover, "ARCHIVE_BYTES", 10)
    reply = control_client.request("POST", BASE + "/export", {"kind": "commit_snapshot", "dir": "r"})
    assert (reply.status, reply.json()["error"]) == (413, "size_exceeded")
    monkeypatch.undo()

    def broken(*_args: Any) -> None:
        raise RuntimeError("broken")

    monkeypatch.setattr(handover, "Upward", broken)
    assert control_client.request("POST", BASE + "/export", {"kind": "commit_snapshot", "dir": "r"}).status == 503


def test_a_params_item_above_the_relay_bound_is_refused(ws: Session, control_client: ControlClient) -> None:
    put_executor(control_client, executor_identity(), "web.request")
    reply = control_client.request("POST", BASE + "/params", {"params": {"body": "x" * 200_000}})
    assert (reply.status, reply.json()["error"]) == (413, "size_exceeded")


def seal_for(context: ControlContext, op_type: str, result: object) -> str:
    fields = runner.result_fields(executor=EXECUTOR, operation_id=OP, session_id=SID, recipient=runner.BOOT)
    return handover.b64u(runner.seal_result(context.boot_key.public, fields, op_type=op_type, result=result))


def test_a_result_opens_or_is_stale(ws: Session, context: ControlContext, control_client: ControlClient) -> None:
    put_executor(control_client, executor_identity(), "github.comment")
    reply = control_client.request("POST", BASE + "/result", {"sealed": seal_for(context, "github.comment", {"id": 3})})
    assert reply.json() == {"state": "opened", "type": "github.comment", "result": {"id": 3}}
    other = runner.seal_result(
        X25519PrivateKey.generate().public_key().public_bytes_raw(),
        runner.result_fields(executor=EXECUTOR, operation_id=OP, session_id=SID, recipient=runner.BOOT),
        op_type="github.comment",
        result={},
    )
    reply = control_client.request("POST", BASE + "/result", {"sealed": handover.b64u(other)})
    assert reply.json() == {"state": "stale", "boot_key": context.boot_key.public_text}
    reply = control_client.request("POST", BASE + "/result", {"sealed": seal_for(context, "web.request", {})})
    assert (reply.status, reply.json()["detail"]["pointers"]) == (400, ["/sealed"])
    # a repeated key, a number out of range, a lone surrogate: refused as the runner's parser refuses them, never 503
    fields = runner.result_fields(executor=EXECUTOR, operation_id=OP, session_id=SID, recipient=runner.BOOT)
    for plaintext in UNENCODABLE_RESULTS:
        sealed = hpke.seal(context.boot_key.public, runner.result_info(fields), plaintext)
        reply = control_client.request("POST", BASE + "/result", {"sealed": handover.b64u(sealed)})
        assert (reply.status, reply.json()["detail"]["pointers"]) == (400, ["/sealed"])


UNENCODABLE_RESULTS = (
    b'{"result":1,"result":2,"type":"github.comment"}',
    b'{"result":1e400,"type":"github.comment"}',
    b'{"result":"\\ud800","type":"github.comment"}',
)


def test_params_that_body_json_cannot_encode_are_refused(ws: Session, control_client: ControlClient) -> None:
    put_executor(control_client, executor_identity(), "web.request")
    for raw_body in (b'{"params":{"a":1e400}}', b'{"params":{"a":"\\ud800"}}'):
        reply = control_client.request("POST", BASE + "/params", raw=raw_body)
        assert (reply.status, reply.json()["detail"]["pointers"]) == (400, ["/params"])


def test_params_nested_across_the_recursion_limit_are_never_a_503(ws: Session, control_client: ControlClient) -> None:
    # params that parse but nest too deep to encode again raised RecursionError past the body JSON check (Python
    # 3.11); walk the depth across a lowered limit, step by step, and across the C recursion limit of 3.12 and later
    put_executor(control_client, executor_identity(), "web.request")
    statuses: set[int] = set()
    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(300)
    try:
        for depth in [*range(1, 400), 1000, 2000, 5000, 20000]:
            raw_body = b'{"params":' + b'{"a":' * depth + b"1" + b"}" * depth + b"}"
            reply = control_client.request("POST", BASE + "/params", raw=raw_body)
            assert reply.status in (200, 400), depth
            statuses.add(reply.status)
    finally:
        sys.setrecursionlimit(limit)
    assert statuses == {200, 400}


def test_an_archive_is_imported_into_the_workspace(
    ws: Session, context: ControlContext, control_client: ControlClient
) -> None:
    put_executor(control_client, executor_identity(), "github.checkout")
    assert control_client.request("POST", BASE + "/transfer?dir=r&replace=true", raw=b"").status == 409
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w", format=tarfile.PAX_FORMAT) as tar:
        info = tarfile.TarInfo("hello.txt")
        info.size = 6
        tar.addfile(info, io.BytesIO(b"hello\n"))
    archive = data.getvalue()
    downward, sealed_key, framed = downward_of_plaintext(context.boot_key, archive, 4096)
    described = {"bytes": len(archive), "parts": int(downward.header["parts"]), "sha256": downward.header["sha256"]}
    result = {"archive": described, "repo": "o/r"}
    reply = control_client.request("POST", BASE + "/result", {"sealed": seal_for(context, "github.checkout", result)})
    assert reply.json() == {"state": "archive", "type": "github.checkout", "result": result}
    headers = {"X-Transfer-Key": handover.b64u(sealed_key), "Content-Type": "application/octet-stream"}
    target = BASE + "/transfer?dir=repos/o/r&replace=true"
    assert control_client.request("POST", target, raw=framed[:-1], headers=headers).status == 400
    assert control_client.request("POST", target + "&changes=true", raw=framed, headers={}).status == 400
    reply = control_client.request("POST", target, raw=framed, headers={"Content-Type": "application/octet-stream"})
    assert reply.json()["detail"]["pointers"] == ["/key"]
    stale = runner.seal_key(
        X25519PrivateKey.generate().public_key().public_bytes_raw(),
        runner.check_header(downward.header),
        "boot",
        bytes(32),
    )
    reply = control_client.request(
        "POST", target, raw=framed, headers={**headers, "X-Transfer-Key": handover.b64u(stale)}
    )
    assert reply.json()["state"] == "stale"
    reply = control_client.request(
        "POST", BASE + "/transfer?dir=repos/o/r&replace=false&changes=true", raw=framed, headers=headers
    )
    assert reply.json()["detail"]["pointers"] == ["/changes"]
    broken = framed[:10] + bytes([framed[10] ^ 1]) + framed[11:]
    reply = control_client.request("POST", target, raw=broken, headers=headers)
    assert reply.json()["detail"]["pointers"] == ["/body"]
    reply = control_client.request("POST", target, raw=framed, headers=headers)
    assert reply.json() == {"state": "imported", "files": 1, "bytes": 6}
    assert (Path(ws.workspace) / "repos" / "o" / "r" / "hello.txt").read_bytes() == b"hello\n"
    # taken once: a second transfer has no result that names it
    assert control_client.request("POST", target, raw=framed, headers=headers).status == 409
    # the workspace's refusal of an import passes on, the transfer stays for another try
    control_client.request("POST", BASE + "/result", {"sealed": seal_for(context, "github.checkout", result)})
    reply = control_client.request("POST", BASE + "/transfer?dir=repos/o/r&replace=false", raw=framed, headers=headers)
    assert (reply.status, reply.json()["error"]) == (409, "state_conflict")
    reply = control_client.request(
        "POST", BASE + "/transfer?dir=repos/o/r&replace=true&changes=true", raw=framed, headers=headers
    )
    assert (reply.status, reply.json()["error"]) == (400, "request_invalid")


def test_a_large_result_comes_in_parts(ws: Session, context: ControlContext, control_client: ControlClient) -> None:
    put_executor(control_client, executor_identity(), "web.request")
    for plaintext, expected in (
        (body_json({"result": {"body": "x" * 9000}, "type": "web.request"}), 200),
        (body_json({"result": {}, "type": "github.comment"}), 400),
        *((plaintext.replace(b"github.comment", b"web.request"), 400) for plaintext in UNENCODABLE_RESULTS),
        (b"[1]", 400),
    ):
        pieces = runner.split(plaintext, 4096)
        sha = runner.digest(plaintext)
        head = runner.transfer_header(
            direction="down",
            kind="result",
            operation_id=OP,
            session_id=SID,
            size=len(plaintext),
            parts=len(pieces),
            sha256=sha,
        )
        key = runner.new_key()
        large = {"large": {"bytes": len(plaintext), "parts": len(pieces), "sha256": sha}}
        reply = control_client.request("POST", BASE + "/result", {"sealed": seal_for(context, "web.request", large)})
        assert reply.json() == {"state": "large", "type": "web.request"}
        framed = b"".join(handover.frame(part) for part in runner.seal_parts(key, head, pieces))
        headers = {"X-Transfer-Key": handover.b64u(runner.seal_key(context.boot_key.public, head, "boot", key))}
        reply = control_client.request("POST", BASE + "/transfer?dir=r&replace=true", raw=framed, headers=headers)
        assert reply.status == expected
        if expected == 200:
            assert reply.json() == {"state": "opened", "type": "web.request", "result": {"body": "x" * 9000}}
        broken = framed[:10] + bytes([framed[10] ^ 1]) + framed[11:]
        if expected == 400 and plaintext == b"[1]":
            reply = control_client.request("POST", BASE + "/transfer?dir=r&replace=true", raw=broken, headers=headers)
            assert reply.json()["detail"]["pointers"] == ["/body"]
