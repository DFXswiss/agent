"""U-RUN-handover (04-crypto.md sections 4.15f and 4.15g, ADR-538 section 4b): the sealed formats of an operation
handed to a central executor - the runner's `boot_sig`, the result sealed to the boot key, the answers to the session's
runner, the executor's signatures, the chunked form and the item sealed to the central executor - each sealed, opened,
signed and verified, and every malformed or foreign value refused with its code."""

from __future__ import annotations

import json
import os
import runpy
from pathlib import Path
from typing import Any, cast

import pytest
from cryptography.hazmat.primitives import hpke as pyca_hpke
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.central import handover
from agent_runner.crypto import aead, hpke, keys
from agent_runner.crypto.encoding import P, b64u_decode, b64u_encode, body_json, canonical
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.handover import vectors
from agent_runner.crypto.vectors import render

Json = dict[str, Any]
CONTRACTS = Path(__file__).resolve().parents[4] / "contracts"
SESSION = "01a27c8e-0000-7000-8000-000000000001"
OPERATION = "01a27c8e-0000-7000-8000-000000000002"
EXECUTOR = "01a27c8e-0000-7000-8000-000000000003"
DEVICE = "01a27c8e-0000-7000-8000-000000000004"
IDS = {"executor": EXECUTOR, "operation_id": OPERATION, "session_id": SESSION}
SUITE = pyca_hpke.Suite(pyca_hpke.KEM.X25519, pyca_hpke.KDF.HKDF_SHA256, pyca_hpke.AEAD.AES_256_GCM)


def refused(code: str) -> Any:
    return pytest.raises(CryptoError, match=f"^{code}$")


def identity() -> keys.Identity:
    """A fresh device or executor identity."""
    return keys.Identity.from_raw(os.urandom(32), os.urandom(32))


def header(plaintext: bytes, *, kind: str = "checkout", direction: str = "down", parts: int = 2) -> Json:
    return handover.transfer_header(
        direction=direction,
        kind=kind,
        operation_id=OPERATION,
        session_id=SESSION,
        size=len(plaintext),
        parts=parts,
        sha256=handover.digest(plaintext),
    )


# -- boot_sig --------------------------------------------------------------------------------------------------------


def test_the_runner_signs_the_boot_key_and_the_executor_verifies_it() -> None:
    device = identity()
    boot_key = b64u_encode(bytes(32))
    sig = handover.sign_boot(device.sig, boot_key=boot_key, operation_id=OPERATION, session_id=SESSION)
    text = (
        P + b"handover-boot\x00" + canonical({"boot_key": boot_key, "operation_id": OPERATION, "session_id": SESSION})
    )
    device.sig.public_key().verify(b64u_decode(sig), text)
    public = keys.ed25519_public_raw(device.sig)
    handover.verify_boot(public, boot_key=boot_key, operation_id=OPERATION, session_id=SESSION, boot_sig=sig)
    for changed in ({"operation_id": DEVICE}, {"session_id": DEVICE}, {"boot_key": b64u_encode(bytes([1]) * 32)}):
        args = {"boot_key": boot_key, "operation_id": OPERATION, "session_id": SESSION, **changed}
        with refused("signature_invalid"):
            handover.verify_boot(public, boot_sig=sig, **args)
    with refused("signature_invalid"):
        handover.verify_boot(
            keys.ed25519_public_raw(identity().sig),
            boot_sig=sig,
            boot_key=boot_key,
            operation_id=OPERATION,
            session_id=SESSION,
        )
    for bad in ({"boot_key": b64u_encode(bytes(31))}, {"operation_id": "x"}, {"session_id": OPERATION.upper()}):
        args = {"boot_key": boot_key, "operation_id": OPERATION, "session_id": SESSION, **bad}
        with refused("header_invalid"):
            handover.sign_boot(device.sig, **args)


# -- the result ------------------------------------------------------------------------------------------------------


def test_a_result_opens_only_for_its_recipient_operation_and_session() -> None:
    boot = X25519PrivateKey.generate()
    fields = handover.result_fields(**IDS, recipient=handover.BOOT)
    assert fields == {**IDS, "recipient": "boot", "v": 1}
    result = {"number": 12, "title": "Grüsse"}
    sealed = handover.seal_result(boot.public_key().public_bytes_raw(), fields, op_type="github.comment", result=result)
    assert handover.open_result(boot, fields, sealed) == ("github.comment", result)
    # pyca's own suite opens it under the documented info (the guest's library)
    info = P + b"central-result\x00" + canonical(fields)
    assert json.loads(SUITE.decrypt(sealed, boot, info=info)) == {"result": result, "type": "github.comment"}
    own = handover.result_fields(**IDS, recipient=EXECUTOR)
    with refused("decrypt_failed"):
        handover.open_result(boot, own, sealed)
    with refused("decrypt_failed"):
        handover.open_result(X25519PrivateKey.generate(), fields, sealed)
    with refused("hpke_short"):
        handover.open_result(boot, fields, sealed[:47])
    for bad in ({"recipient": "guest"}, {"executor": "x"}, {"operation_id": "x"}, {"session_id": "x"}):
        with refused("header_invalid"):
            handover.result_fields(**{**IDS, "recipient": "boot", **bad})
    with refused("header_invalid"):
        handover.seal_result(boot.public_key().public_bytes_raw(), fields, op_type="Not A Type", result=result)


def test_an_opened_result_must_be_a_result_body() -> None:
    boot = X25519PrivateKey.generate()
    fields = handover.result_fields(**IDS, recipient=handover.BOOT)
    info = P + b"central-result\x00" + canonical(fields)
    public = boot.public_key().public_bytes_raw()
    for plaintext in (b"not json", body_json({"result": 1}), body_json({"result": 1, "type": "?", "x": 1})):
        with refused("header_invalid"):
            handover.open_result(boot, fields, hpke.seal(public, info, plaintext))
    with refused("header_invalid"):
        handover.open_result(boot, fields, hpke.seal(public, info, body_json({"result": 1, "type": "Bad"})))


def test_a_descriptor_names_bytes_parts_and_sha256() -> None:
    sha = handover.digest(b"x")
    assert handover.descriptor({"bytes": 1, "parts": 1, "sha256": sha}, 1) == {"bytes": 1, "parts": 1, "sha256": sha}
    big = 3 * handover.PART_BYTES
    assert handover.descriptor({"bytes": big, "parts": 3, "sha256": sha}, big)["parts"] == 3
    for bad in (
        {"bytes": 0, "parts": 1, "sha256": sha},
        {"bytes": 2, "parts": 1, "sha256": sha},  # above the ceiling
        {"bytes": 1, "parts": 2, "sha256": sha},  # more parts than bytes
        {"bytes": 1, "parts": 0, "sha256": sha},
        {"bytes": 1, "parts": 1, "sha256": "x"},
        {"bytes": 1, "parts": 1},
    ):
        with refused("header_invalid"):
            handover.descriptor(bad, 1)
    with refused("header_invalid"):
        handover.descriptor({"bytes": big, "parts": 2, "sha256": sha}, big)  # parts of more than 1 MiB


# -- the answers to the session's runner -----------------------------------------------------------------------------


def test_the_answers_open_only_with_the_device_key_and_their_own_label() -> None:
    device = X25519PrivateKey.generate()
    public = device.public_key().public_bytes_raw()
    fields = handover.answer_fields(**IDS)
    assert fields == {**IDS, "v": 1}
    check: Json = {"data": {"identity": "octo-cat"}, "outcome": "passed"}
    gitstate: Json = {"base_sha": None, "merge_prep": None, "modes_kept": None, "workspace_digest": None}
    sealed_check = handover.seal_answer(public, "check", fields, check)
    sealed_gitstate = handover.seal_answer(public, "gitstate", fields, gitstate)
    assert handover.open_answer(device, "check", fields, sealed_check) == check
    assert handover.open_answer(device, "gitstate", fields, sealed_gitstate) == gitstate
    info = P + b"central-gitstate\x00" + canonical(fields)
    assert json.loads(SUITE.decrypt(sealed_gitstate, device, info=info)) == gitstate
    with refused("decrypt_failed"):
        handover.open_answer(device, "gitstate", fields, sealed_check)
    with refused("header_invalid"):
        handover.seal_answer(public, "result", fields, check)
    with refused("header_invalid"):
        handover.open_answer(device, "result", fields, sealed_check)
    with refused("header_invalid"):
        handover.seal_answer(public, "check", fields, gitstate)
    wrong = hpke.seal(public, P + b"central-check\x00" + canonical(fields), body_json(gitstate))
    with refused("header_invalid"):
        handover.open_answer(device, "check", fields, wrong)
    with refused("header_invalid"):
        handover.answer_fields(executor=EXECUTOR, operation_id=OPERATION, session_id="x")


# -- the executor's signatures ---------------------------------------------------------------------------------------


def test_the_executor_signs_every_value_and_every_part() -> None:
    executor = identity()
    public = keys.ed25519_public_raw(executor.sig)
    sealed = b"sealed bytes"
    for kind in sorted(handover.SIGNED_KINDS):
        sig = handover.sign_answer(executor.sig, kind=kind, sealed=sealed, **IDS)
        text = (
            P + b"central-answer-sig\x00" + canonical({**IDS, "kind": kind, "sha256": handover.digest(sealed), "v": 1})
        )
        executor.sig.public_key().verify(b64u_decode(sig), text)
        handover.verify_answer(public, kind=kind, sealed=sealed, sig=sig, **IDS)
        with refused("signature_invalid"):
            handover.verify_answer(public, kind=kind, sealed=sealed + b"x", sig=sig, **IDS)
        other = "result" if kind != "result" else "key"
        with refused("signature_invalid"):
            handover.verify_answer(public, kind=other, sealed=sealed, sig=sig, **IDS)
    with refused("header_invalid"):
        handover.sign_answer(executor.sig, kind="checkout", sealed=sealed, **IDS)
    part = b"part bytes"
    sig = handover.sign_part(executor.sig, kind="commit_snapshot", index=3, part=part, **IDS)
    text = (
        P
        + b"archive-channel\x00"
        + canonical({**IDS, "kind": "commit_snapshot", "part": 3, "sha256": handover.digest(part), "v": 1})
    )
    executor.sig.public_key().verify(b64u_decode(sig), text)
    handover.verify_part(public, kind="commit_snapshot", index=3, part=part, sig=sig, **IDS)
    for changed in ({"index": 4}, {"part": b"other"}, {"kind": "workspace_listing"}):
        args: Json = {"kind": "commit_snapshot", "index": 3, "part": part, **changed, **IDS}
        with refused("signature_invalid"):
            handover.verify_part(public, sig=sig, **args)
    with refused("header_invalid"):
        handover.sign_part(executor.sig, kind="key", index=0, part=part, **IDS)
    with refused("header_invalid"):
        handover.sign_part(executor.sig, kind="checkout", index=-1, part=part, **IDS)


# -- the chunked form ------------------------------------------------------------------------------------------------


def test_a_transfer_round_trips_through_its_key_items_and_parts() -> None:
    plaintext = bytes(range(256)) * 9
    pieces = handover.split(plaintext, 1000)
    assert [len(piece) for piece in pieces] == [1000, 1000, 304]
    found = header(plaintext, parts=3)
    assert set(found) == handover.HEADER_KEYS
    assert found["v"] == 1
    key = handover.new_key()
    assert len(key) == 32
    assert key != handover.new_key()
    boot, executor = X25519PrivateKey.generate(), X25519PrivateKey.generate()
    for recipient, private in ((handover.BOOT, boot), (EXECUTOR, executor)):
        sealed = handover.seal_key(private.public_key().public_bytes_raw(), found, recipient, key)
        assert handover.open_key(private, found, recipient, sealed) == key
        info = P + b"transfer-key\x00" + canonical({**found, "recipient": recipient})
        assert SUITE.decrypt(sealed, private, info=info) == key
    with refused("decrypt_failed"):
        handover.open_key(
            boot, found, EXECUTOR, handover.seal_key(boot.public_key().public_bytes_raw(), found, "boot", key)
        )
    with refused("header_invalid"):
        handover.seal_key(boot.public_key().public_bytes_raw(), found, "guest", key)
    with refused("header_invalid"):
        handover.seal_key(boot.public_key().public_bytes_raw(), found, "boot", key[:31])
    short = hpke.seal(
        boot.public_key().public_bytes_raw(), P + b"transfer-key\x00" + canonical({**found, "recipient": "boot"}), b"k"
    )
    with refused("header_invalid"):
        handover.open_key(boot, found, "boot", short)
    parts = handover.seal_parts(key, found, pieces)
    assert handover.open_parts(key, found, parts) == plaintext
    for index, part in enumerate(parts):
        aad = P + b"transfer-part\x00" + canonical({**found, "part": index})
        assert aead.open_blob(key, part, aad) == pieces[index]
    with refused("decrypt_failed"):
        handover.open_parts(key, found, [parts[1], parts[0], parts[2]])
    with refused("decrypt_failed"):
        handover.open_parts(handover.new_key(), found, parts)
    with refused("header_invalid"):
        handover.open_parts(key, found, parts[:2])
    with refused("size_exceeded"):
        handover.open_parts(key, found, [bytes(handover.PART_CT_BYTES + 1), *parts[1:]])
    # a header that differs from the one the parts were sealed under opens none of them
    with refused("decrypt_failed"):
        handover.open_parts(key, header(plaintext[:-1] + b"x", parts=3), parts)
    # a sender with K that seals other bytes than its header names: they open, the whole is refused, nothing returned
    for other in ([*pieces[:2], pieces[2][:-1] + b"x"], [*pieces[:2], pieces[2][:-1]]):
        forged = [
            aead.seal_blob(key, piece, P + b"transfer-part\x00" + canonical({**found, "part": index}))
            for index, piece in enumerate(other)
        ]
        with refused("header_invalid"):
            handover.open_parts(key, found, forged)


def test_seal_parts_seals_exactly_what_the_header_names() -> None:
    plaintext = b"abcdef"
    pieces = handover.split(plaintext, 3)
    found = header(plaintext)
    key = handover.new_key()
    nonces = [bytes(12), bytes([1]) * 12]
    parts = handover.seal_parts(key, found, pieces, nonces=nonces)
    assert [part[:12] for part in parts] == nonces
    for wrong in (
        [plaintext],  # one part where the header names two
        [b"", plaintext],  # an empty part
        [b"abc", b"deg"],  # another plaintext
    ):
        with refused("header_invalid"):
            handover.seal_parts(key, found, wrong)
    with refused("header_invalid"):
        handover.seal_parts(key, found, pieces, nonces=nonces[:1])
    with refused("header_invalid"):
        handover.seal_parts(key, {**found, "bytes": 7}, pieces)
    with refused("size_exceeded"):
        handover.split(b"")
    for size in (0, handover.PART_BYTES + 1):
        with refused("header_invalid"):
            handover.split(plaintext, size)
    assert handover.split(plaintext) == [plaintext]


def test_a_header_names_a_kind_of_its_direction_within_its_bound() -> None:
    sha = handover.digest(b"x")
    base: Json = {"operation_id": OPERATION, "session_id": SESSION, "parts": 64, "sha256": sha}
    for kind in sorted(handover.DOWN_KINDS):
        handover.transfer_header(direction="down", kind=kind, size=64, **base)
    for kind in sorted(handover.UP_KINDS):
        handover.transfer_header(direction="up", kind=kind, size=64, **base)
    for direction, kind in (("down", "commit_snapshot"), ("up", "checkout"), ("sideways", "gitstate")):
        with refused("header_invalid"):
            handover.transfer_header(direction=direction, kind=kind, size=64, **base)
    result_bound = {**base, "parts": 64}
    handover.transfer_header(direction="down", kind="result", size=handover.RESULT_BYTES, **result_bound)
    with refused("header_invalid"):
        handover.transfer_header(direction="down", kind="result", size=handover.RESULT_BYTES + 1, **result_bound)
    with refused("header_invalid"):
        handover.transfer_header(direction="up", kind="gitstate", size=handover.RESULT_BYTES + 1, **result_bound)
    archive = {**base, "parts": 512}
    handover.transfer_header(direction="down", kind="bundle", size=handover.ARCHIVE_BYTES, **archive)
    with refused("header_invalid"):
        handover.transfer_header(direction="down", kind="bundle", size=handover.ARCHIVE_BYTES + 1, **archive)
    # the branch keeper's kinds left with the keeper (ADR-1316 P9a); nothing ever produced them
    for direction, kind in (("up", "keeper_export"), ("down", "keeper_import")):
        with refused("header_invalid"):
            handover.transfer_header(direction=direction, kind=kind, size=64, **base)
    found = handover.transfer_header(direction="up", kind="commit_snapshot", size=64, **base)
    assert handover.check_header(found) == found
    with refused("header_invalid"):
        handover.check_header({**found, "kind": "keeper_export"})
    for bad in ({**found, "v": 2}, {**found, "v": True}, {**found, "extra": 1}, {**found, "operation_id": "x"}):
        with refused("header_invalid"):
            handover.check_header(bad)


def test_an_image_of_a_build_or_of_the_vms_goes_up_within_the_image_bound() -> None:
    """`ci_image` and `vm_image` (ML-05 part 2 step 2) are bounded by `IMAGE_BYTES`, never downwards."""
    sha = handover.digest(b"x")
    parts = handover.IMAGE_BYTES // handover.PART_BYTES
    base: Json = {"operation_id": OPERATION, "session_id": SESSION, "sha256": sha}
    for kind in sorted(handover.IMAGE_KINDS):
        found = handover.transfer_header(direction="up", kind=kind, size=handover.IMAGE_BYTES, parts=parts, **base)
        assert found["kind"] == kind
        with refused("header_invalid"):
            handover.transfer_header(direction="up", kind=kind, size=handover.IMAGE_BYTES + 1, parts=parts + 1, **base)
        with refused("header_invalid"):
            handover.transfer_header(direction="down", kind=kind, size=64, parts=1, **base)


# -- the header travels only inside a seal ---------------------------------------------------------------------------


def test_a_large_git_metadata_answer_names_its_descriptor_inside_the_seal() -> None:
    device = X25519PrivateKey.generate()
    public = device.public_key().public_bytes_raw()
    fields = handover.answer_fields(**IDS)
    plaintext = b"the git metadata of a session, above the relay's bound in use"
    found = header(plaintext, kind="gitstate")
    key = handover.new_key()
    sealed_key = handover.seal_key(public, found, DEVICE, key)
    large: Json = {"large": {name: found[name] for name in ("bytes", "parts", "sha256")}}
    answer = handover.open_answer(device, "gitstate", fields, handover.seal_answer(public, "gitstate", fields, large))
    assert answer == large
    args: Json = {"direction": "down", "kind": "gitstate", "operation_id": OPERATION, "session_id": SESSION}
    assert handover.open_described_key(device, answer["large"], sealed_key, recipient=DEVICE, **args) == (found, key)
    other: Json = {**cast(Json, answer["large"]), "sha256": handover.digest(b"other")}
    with refused("decrypt_failed"):
        handover.open_described_key(device, other, sealed_key, recipient=DEVICE, **args)
    with refused("header_invalid"):
        handover.open_described_key(device, {**other, "kind": "gitstate"}, sealed_key, recipient=DEVICE, **args)
    bad_bodies: list[Json] = [{"large": {"bytes": 0, "parts": 1, "sha256": other["sha256"]}}, {"large": 1}]
    for bad in bad_bodies:
        with refused("header_invalid"):
            handover.seal_answer(public, "gitstate", fields, bad)
    with refused("header_invalid"):
        handover.seal_answer(public, "check", fields, large)


def test_an_upward_envelope_carries_descriptor_kind_and_key_item() -> None:
    executor = X25519PrivateKey.generate()
    public = executor.public_key().public_bytes_raw()
    plaintext = b"path\x00blob\x00mode\n" * 4
    found = header(plaintext, kind="workspace_listing", direction="up")
    key = handover.new_key()
    sealed_key = handover.seal_key(public, found, EXECUTOR, key)
    wrapped = handover.envelope(found, sealed_key)
    assert wrapped == {
        "bytes": len(plaintext),
        "key": b64u_encode(sealed_key),
        "kind": "workspace_listing",
        "parts": 2,
        "sha256": handover.digest(plaintext),
    }
    ids: Json = {"operation_id": OPERATION, "session_id": SESSION}
    assert handover.check_envelope(wrapped, **ids) == found
    assert handover.open_envelope(executor, wrapped, executor=EXECUTOR, **ids) == (found, key)
    with refused("decrypt_failed"):
        handover.open_envelope(executor, {**wrapped, "bytes": len(plaintext) + 1}, executor=EXECUTOR, **ids)
    with refused("decrypt_failed"):
        handover.open_envelope(executor, {**wrapped, "kind": "commit_snapshot"}, executor=EXECUTOR, **ids)
    with refused("header_invalid"):
        handover.envelope(header(plaintext), sealed_key)  # a downward header has no envelope
    for bad in (
        {**wrapped, "key": "="},
        {**wrapped, "kind": "checkout"},
        {name: value for name, value in wrapped.items() if name != "key"},
        {**wrapped, "extra": 1},
    ):
        with refused("header_invalid"):
            handover.check_envelope(bad, **ids)


def test_an_item_names_an_upward_transfer_of_its_kind_only() -> None:
    executor = identity()
    named: Json = {"operation_id": OPERATION, "session_id": SESSION, "executor": EXECUTOR, "seq": 7}
    public = executor.kem_public()

    def wrapped(kind: str) -> Json:
        found = header(b"some bytes", kind=kind, direction="up")
        return handover.envelope(found, handover.seal_key(public, found, EXECUTOR, handover.new_key()))

    params = handover.item_fields(kind="params", operation_id=OPERATION, session_id=SESSION)
    gitstate = handover.item_fields(kind="gitstate", operation_id=OPERATION, session_id=SESSION)
    taken: list[tuple[Json, Json]] = [
        (params, {"params": {}, "transfer": wrapped("commit_snapshot")}),
        (params, {"params": {}, "transfer": wrapped("workspace_listing")}),
        (gitstate, {"transfer": wrapped("gitstate")}),
    ]
    for item_fields, body in taken:
        sealed = handover.seal_item(public, item_fields, body, executor=EXECUTOR, seq=7)
        assert handover.open_item(executor.kem, sealed, **named) == (item_fields["kind"], body)
    refused_bodies: list[tuple[Json, Json]] = [
        (params, {"params": {}, "transfer": wrapped("gitstate")}),
        (params, {"transfer": wrapped("commit_snapshot")}),
        (gitstate, {"transfer": wrapped("commit_snapshot")}),
        (gitstate, {"base_sha": None, "transfer": wrapped("gitstate")}),
        (gitstate, {"transfer": {"kind": "gitstate"}}),
        (params, {"params": {}, "transfer": {**wrapped("commit_snapshot"), "kind": "keeper_export"}}),
    ]
    for item_fields, body in refused_bodies:
        with refused("header_invalid"):
            handover.seal_item(public, item_fields, body, executor=EXECUTOR, seq=7)
    aad = P + b"central-item\x00" + canonical(params)
    no_dict = handover.seal_item(public, params, {"params": {}}, executor=EXECUTOR, seq=7, key=bytes(32))
    no_dict["content"] = b64u_encode(aead.seal_blob(bytes(32), body_json([1]), aad))
    with refused("header_invalid"):
        handover.open_item(executor.kem, no_dict, **named)


def test_an_item_whose_body_nests_beyond_the_recursion_limit_is_refused() -> None:
    """#1367: a guest that seals a body nested 50000 levels deep (about 100 KB, inside the relay bound) gets
    `header_invalid` from the executor, never an unhandled RecursionError."""
    executor = identity()
    named: Json = {"operation_id": OPERATION, "session_id": SESSION, "executor": EXECUTOR, "seq": 7}
    params = handover.item_fields(kind="params", operation_id=OPERATION, session_id=SESSION)
    sealed: Json = handover.seal_item(
        executor.kem_public(), params, {"params": {}}, executor=EXECUTOR, seq=7, key=bytes(32)
    )
    deep = b'{"params":' + b"[" * 50_000 + b"]" * 50_000 + b"}"
    content = aead.seal_blob(bytes(32), deep, P + b"central-item\x00" + canonical(params))
    assert handover.in_relay(content)
    with refused("header_invalid"):
        handover.open_item(executor.kem, {**sealed, "content": b64u_encode(content)}, **named)


# -- the relay's bound is measured on the encoded value --------------------------------------------------------------

AT_BOUND = handover.RELAY_BYTES * 3 // 4
"""The raw bytes whose b64u text is exactly `RELAY_BYTES` characters (196608 bytes -> 262144 characters)."""


def test_the_relay_bound_counts_the_b64u_text_of_the_seal() -> None:
    for size in (0, 1, 2, 3, 4, AT_BOUND, AT_BOUND + 1):
        assert handover.encoded_bytes(bytes(size)) == len(b64u_encode(bytes(size)))
    assert handover.encoded_bytes(bytes(AT_BOUND)) == handover.RELAY_BYTES
    assert handover.in_relay(bytes(AT_BOUND))
    assert not handover.in_relay(bytes(AT_BOUND + 1))
    # a result of about 200 KiB of raw seal is below the raw bound but above the encoded one: chunked form
    boot = X25519PrivateKey.generate()
    fields = handover.result_fields(**IDS, recipient=handover.BOOT)
    public = boot.public_key().public_bytes_raw()
    sealed = handover.seal_result(public, fields, op_type="web.request", result={"body": "x" * 200 * 1024})
    assert len(sealed) < handover.RELAY_BYTES
    assert not handover.in_relay(sealed)
    small = handover.seal_result(public, fields, op_type="web.request", result={"body": "x" * 1024})
    assert handover.in_relay(small)


def test_an_item_is_bounded_by_the_b64u_text_of_its_content() -> None:
    executor = identity()
    public = executor.kem_public()
    fields = handover.item_fields(kind="params", operation_id=OPERATION, session_id=SESSION)
    named: Json = {"operation_id": OPERATION, "session_id": SESSION, "executor": EXECUTOR, "seq": 7}
    # content = nonce(12) + body JSON + tag(16); body JSON = {"params":{"body":"..."}} = 22 characters + the text
    overhead = aead.NONCE_BYTES + aead.TAG_BYTES + len(body_json({"params": {"body": ""}}))
    just_under: Json = {"params": {"body": "x" * (AT_BOUND - overhead)}}
    sealed: Json = handover.seal_item(public, fields, just_under, executor=EXECUTOR, seq=7)
    assert len(sealed["content"]) == handover.RELAY_BYTES
    assert handover.open_item(executor.kem, sealed, **named) == ("params", just_under)
    just_over: Json = {"params": {"body": "x" * (AT_BOUND - overhead + 1)}}
    with refused("size_exceeded"):
        handover.seal_item(public, fields, just_over, executor=EXECUTOR, seq=7)
    with refused("size_exceeded"):
        handover.open_item(executor.kem, {**sealed, "content": b64u_encode(bytes(AT_BOUND + 1))}, **named)
    with refused("header_invalid"):
        handover.open_item(executor.kem, {**sealed, "content": 1}, **named)


def test_a_pre_check_answer_above_the_encoded_bound_is_refused() -> None:
    """A pre-check answer has no chunked form yet: the sender refuses one whose encoded seal is above the relay's bound,
    and the runner refuses such a value before it opens it (`size_exceeded`)."""
    device = X25519PrivateKey.generate()
    public = device.public_key().public_bytes_raw()
    fields = handover.answer_fields(**IDS)
    # sealed = enc(32) + body JSON + tag(16); body JSON = {"data":"...","outcome":"passed"} = 30 characters + the text
    overhead = hpke.ENC_BYTES + aead.TAG_BYTES + len(body_json({"data": "", "outcome": "passed"}))
    at_bound: Json = {"data": "x" * (AT_BOUND - overhead), "outcome": "passed"}
    sealed = handover.seal_answer(public, "check", fields, at_bound)
    assert handover.encoded_bytes(sealed) == handover.RELAY_BYTES
    assert handover.open_answer(device, "check", fields, sealed) == at_bound
    one_more: Json = {"data": "x" * (AT_BOUND - overhead + 1), "outcome": "passed"}
    with refused("size_exceeded"):
        handover.seal_answer(public, "check", fields, one_more)
    with refused("size_exceeded"):
        handover.open_answer(device, "check", fields, bytes(AT_BOUND + 1))
    # a git metadata answer above the bound is no refusal of the format: it takes the chunked form (`{"large"}`)
    gitstate: Json = {"base_sha": "x" * AT_BOUND, "merge_prep": None, "modes_kept": None, "workspace_digest": None}
    large = handover.seal_answer(public, "gitstate", fields, gitstate)
    assert not handover.in_relay(large)
    assert handover.open_answer(device, "gitstate", fields, large) == gitstate


# -- a kind or direction that is no text -----------------------------------------------------------------------------

NOT_TEXT: list[Any] = [["checkout"], {"kind": "checkout"}, 1, None]
"""Kinds and directions of another JSON type: each is refused with `header_invalid`, never a `TypeError`."""


def test_a_kind_or_direction_that_is_no_text_is_refused_everywhere() -> None:
    executor = identity()
    public = executor.kem_public()
    named: Json = {"operation_id": OPERATION, "session_id": SESSION, "executor": EXECUTOR, "seq": 7}
    ids: Json = {"operation_id": OPERATION, "session_id": SESSION}
    params = handover.item_fields(kind="params", operation_id=OPERATION, session_id=SESSION)
    sealed: Json = handover.seal_item(public, params, {"params": {}}, executor=EXECUTOR, seq=7, key=bytes(32))
    found = header(b"some bytes", kind="commit_snapshot", direction="up")
    wrapped = handover.envelope(found, handover.seal_key(public, found, EXECUTOR, handover.new_key()))
    device = X25519PrivateKey.generate()
    answer_fields = handover.answer_fields(**IDS)
    answer = handover.seal_answer(
        device.public_key().public_bytes_raw(), "check", answer_fields, {"data": 1, "outcome": 2}
    )
    aad = P + b"central-item\x00" + canonical(params)
    for wrong in NOT_TEXT:
        # the fields of an item in clear
        with refused("header_invalid"):
            handover.open_item(executor.kem, {**sealed, "fields": {**params, "kind": wrong}}, **named)
        with refused("header_invalid"):
            handover.item_fields(kind=wrong, operation_id=OPERATION, session_id=SESSION)
        # the kind of a transfer inside a sealed item body
        body = body_json({"params": {}, "transfer": {**wrapped, "kind": wrong}})
        inside = {**sealed, "content": b64u_encode(aead.seal_blob(bytes(32), body, aad))}
        with refused("header_invalid"):
            handover.open_item(executor.kem, inside, **named)
        with refused("header_invalid"):
            handover.open_envelope(executor.kem, {**wrapped, "kind": wrong}, executor=EXECUTOR, **ids)
        for key in ("kind", "direction"):
            with refused("header_invalid"):
                handover.check_header({**found, key: wrong})
        with refused("header_invalid"):
            handover.transfer_header(
                direction=wrong, kind="checkout", size=1, parts=1, sha256=handover.digest(b"x"), **ids
            )
        with refused("header_invalid"):
            handover.open_answer(device, wrong, answer_fields, answer)
        with refused("header_invalid"):
            handover.sign_answer(executor.sig, kind=wrong, sealed=b"x", **IDS)
        with refused("header_invalid"):
            handover.sign_part(executor.sig, kind=wrong, index=0, part=b"x", **IDS)
    assert handover.one_of("up", ("down", "up")) == "up"


# -- the item sealed to the central executor -------------------------------------------------------------------------


def item(executor: keys.Identity, kind: str = "params", **changes: Any) -> Json:
    fields = handover.item_fields(kind=kind, operation_id=OPERATION, session_id=SESSION)
    body: Json = (
        {"params": {"body": "Grüsse"}}
        if kind == "params"
        else {"base_sha": None, "merge_prep": None, "modes_kept": None, "workspace_digest": None}
    )
    args: Json = {"executor": EXECUTOR, "seq": 7, **changes}
    return handover.seal_item(executor.kem_public(), fields, body, **args)


def test_an_item_opens_only_at_the_named_executor_for_its_operation() -> None:
    executor = identity()
    named: Json = {"operation_id": OPERATION, "session_id": SESSION, "executor": EXECUTOR, "seq": 7}
    for kind, sender in (("params", "guest"), ("gitstate", "runner")):
        sealed = item(executor, kind)
        assert sealed["fields"]["sender"] == sender
        assert [set(entry) for entry in sealed["keys"]] == [{"device", "seq", "sealed"}]
        found_kind, body = handover.open_item(executor.kem, sealed, **named)
        assert found_kind == kind
        assert set(body) == handover.ITEM_BODY_KEYS[kind]
    sealed = item(executor)
    # the documented construction: the content under K, K to the executor
    fields = sealed["fields"]
    key = SUITE.decrypt(
        b64u_decode(sealed["keys"][0]["sealed"]),
        executor.kem,
        info=P + b"central-item-key\x00" + canonical({**fields, "executor": EXECUTOR}),
    )
    plaintext = aead.open_blob(key, b64u_decode(sealed["content"]), P + b"central-item\x00" + canonical(fields))
    assert json.loads(plaintext) == {"params": {"body": "Grüsse"}}
    for other in ({"operation_id": DEVICE}, {"session_id": DEVICE}, {"executor": DEVICE}, {"seq": 8}):
        with pytest.raises(handover.ItemRefused) as error:
            handover.open_item(executor.kem, sealed, **{**named, **other})
        assert error.value.code == str(error.value) == "params_invalid"
    with refused("decrypt_failed"):
        handover.open_item(identity().kem, sealed, **named)
    entry = sealed["keys"][0]
    for bad in (
        {**sealed, "extra": 1},
        {**sealed, "keys": []},
        {**sealed, "keys": [entry, entry]},
        {**sealed, "keys": entry},
        {**sealed, "keys": [{**entry, "device": "x"}]},
        {**sealed, "keys": [{**entry, "seq": -1}]},
        {**sealed, "keys": [{**entry, "sealed": "="}]},
        {**sealed, "keys": [{**entry, "extra": 1}]},
        {**sealed, "content": "="},
        {**sealed, "fields": {**fields, "sender": "runner"}},
        {**sealed, "fields": {**fields, "v": 2}},
        {**sealed, "fields": {**fields, "kind": "archive"}},
    ):
        with refused("header_invalid"):
            handover.open_item(executor.kem, bad, **named)
    with refused("size_exceeded"):
        handover.open_item(executor.kem, {**sealed, "content": b64u_encode(bytes(handover.RELAY_BYTES + 1))}, **named)


def test_an_item_carries_a_body_of_its_kind_within_the_relay_bound() -> None:
    executor = identity()
    fields = handover.item_fields(kind="params", operation_id=OPERATION, session_id=SESSION)
    public = executor.kem_public()
    with refused("header_invalid"):
        handover.seal_item(public, fields, {"base_sha": None}, executor=EXECUTOR, seq=7)
    with refused("header_invalid"):
        handover.seal_item(public, fields, {"params": {}}, executor=EXECUTOR, seq=-1)
    with refused("header_invalid"):
        handover.seal_item(public, fields, {"params": {}}, executor=EXECUTOR, seq=7, key=bytes(31))
    with refused("header_invalid"):
        handover.item_fields(kind="result", operation_id=OPERATION, session_id=SESSION)
    with refused("size_exceeded"):
        handover.seal_item(public, fields, {"params": {"body": "x" * handover.RELAY_BYTES}}, executor=EXECUTOR, seq=7)
    # a key entry that opens to no data key, and content that opens to no body of its kind
    sealed: Json = handover.seal_item(public, fields, {"params": {}}, executor=EXECUTOR, seq=7, key=bytes(32))
    info = P + b"central-item-key\x00" + canonical({**fields, "executor": EXECUTOR})
    no_key = {**sealed, "keys": [{**sealed["keys"][0], "sealed": b64u_encode(hpke.seal(public, info, b"k"))}]}
    named: Json = {"operation_id": OPERATION, "session_id": SESSION, "executor": EXECUTOR, "seq": 7}
    with refused("header_invalid"):
        handover.open_item(executor.kem, no_key, **named)
    aad = P + b"central-item\x00" + canonical(fields)
    no_body = {**sealed, "content": b64u_encode(aead.seal_blob(bytes(32), body_json({"x": 1}), aad))}
    with refused("header_invalid"):
        handover.open_item(executor.kem, no_body, **named)


# -- the vectors -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["central-result", "central-item"])
def test_the_vector_files_are_what_the_generator_makes(name: str) -> None:
    """The runner's generator discovers both sections (`tests/platform/runner/crypto/test_vectors.py` checks every
    discovered file); here each is compared with its own section."""
    sections = {section.name: section for section in vectors.SECTIONS}
    assert (CONTRACTS / "vectors" / f"{name}.json").read_text("utf-8") == render(sections[name])


def load(name: str) -> Json:
    found: Json = json.loads((CONTRACTS / "vectors" / f"{name}.json").read_text("utf-8"))
    return found


def private(text: str) -> X25519PrivateKey:
    return keys.x25519_private(b64u_decode(text))


def test_the_result_vectors_open_and_verify() -> None:
    found = load("central-result")
    ids = found["ids"]
    boot, boot_2 = private(found["boot"]["private"]), private(found["boot_2"]["private"])
    device, executor = found["device"], found["executor"]
    names = {name: ids[name] for name in ("executor", "operation_id", "session_id")}
    for key, sig in ((found["boot"]["public"], found["boot_sig"]), (found["boot_2"]["public"], found["boot_sig_2"])):
        handover.verify_boot(
            b64u_decode(device["sig"]),
            boot_key=key,
            operation_id=ids["operation_id"],
            session_id=ids["session_id"],
            boot_sig=sig,
        )
    result = found["result"]
    opened = (result["type"], result["result"])
    assert handover.open_result(boot, result["fields"], b64u_decode(result["sealed"])) == opened
    assert (
        handover.open_result(private(executor["kem_private"]), result["own_fields"], b64u_decode(result["own_copy"]))
        == opened
    )
    assert handover.open_result(boot_2, result["fields"], b64u_decode(result["redelivered"])) == opened
    for kind in ("check", "gitstate"):
        answer = found[kind]
        assert (
            handover.open_answer(private(device["kem_private"]), kind, answer["fields"], b64u_decode(answer["sealed"]))
            == answer["body"]
        )
    large_gitstate = found["large_gitstate"]
    # the runner learns the header only from the descriptor inside the answer sealed to its device key
    answer = handover.open_answer(
        private(device["kem_private"]), "gitstate", found["gitstate"]["fields"], b64u_decode(large_gitstate["sealed"])
    )
    assert answer == large_gitstate["body"]
    header, key = handover.open_described_key(
        private(device["kem_private"]),
        answer["large"],
        b64u_decode(large_gitstate["key_items"][0]["sealed"]),
        direction="down",
        kind="gitstate",
        operation_id=ids["operation_id"],
        session_id=ids["session_id"],
        recipient=ids["device_id"],
    )
    assert header == large_gitstate["header"]
    plaintext = handover.open_parts(key, header, [b64u_decode(p) for p in large_gitstate["parts"]])
    assert json.loads(plaintext) == found["gitstate"]["body"]
    for transfer in ("archive", "large_result"):
        item_ = found[transfer]
        _, opened_body = handover.open_result(boot, result["fields"], b64u_decode(item_["sealed"]))
        body = cast(Json, opened_body)
        assert body == item_["result"]
        descriptor = body["archive"] if transfer == "archive" else body["large"]
        kind = "checkout" if transfer == "archive" else "result"
        described, key = handover.open_described_key(
            boot,
            descriptor,
            b64u_decode(item_["key_items"][0]["sealed"]),
            direction="down",
            kind=kind,
            operation_id=ids["operation_id"],
            session_id=ids["session_id"],
            recipient=handover.BOOT,
        )
        assert described == item_["header"]
        assert key == b64u_decode(item_["key"])
        for entry, holder in zip(item_["key_items"], (boot, private(executor["kem_private"])), strict=True):
            assert handover.open_key(
                holder, item_["header"], entry["recipient"], b64u_decode(entry["sealed"])
            ) == b64u_decode(item_["key"])
        whole = handover.open_parts(
            b64u_decode(item_["key"]), item_["header"], [b64u_decode(p) for p in item_["parts"]]
        )
        assert whole == b64u_decode(item_["plaintext"])
    assert json.loads(b64u_decode(found["large_result"]["plaintext"]))["type"] == "web.request"
    for kind, signed in found["signatures"].items():
        handover.verify_answer(
            b64u_decode(executor["sig"]), kind=kind, sealed=b64u_decode(signed["sealed"]), sig=signed["sig"], **names
        )
    part = found["part_signature"]
    handover.verify_part(
        b64u_decode(executor["sig"]),
        kind=part["kind"],
        index=part["index"],
        part=b64u_decode(part["part"]),
        sig=part["sig"],
        **names,
    )


@pytest.mark.parametrize("name", ["central-result", "central-item"])
def test_every_refused_case_fails_with_its_error(name: str) -> None:
    cases = load(name)["refused"]
    assert cases
    for case in cases:
        with pytest.raises((CryptoError, handover.ItemRefused)) as failure:
            vectors.run_op(case["op"], case["args"])
        assert str(failure.value) == case["error"], case["case"]


def test_the_item_vectors_open_at_the_first_executor() -> None:
    found = load("central-item")
    first = found["executors"][0]
    ids = {"operation_id": found["ids"]["operation_id"], "session_id": found["ids"]["session_id"]}
    executor = private(first["kem_private"])
    for name, entry in found["items"].items():
        opened = handover.open_item(executor, entry["item"], executor=first["device"], seq=first["seq"], **ids)
        assert opened == (entry["kind"], entry["body"])
        if name not in found["transfers"]:
            continue
        # the executor learns the transfer's header only from the envelope inside the item
        transfer = found["transfers"][name]
        header, key = handover.open_envelope(executor, opened[1]["transfer"], executor=first["device"], **ids)
        assert header == transfer["header"]
        parts = [b64u_decode(part) for part in transfer["parts"]]
        assert handover.open_parts(key, header, parts) == b64u_decode(transfer["plaintext"])
    assert sorted(found["transfers"]) == ["large_gitstate", "params_with_snapshot"]


def test_the_generator_refuses_a_case_whose_error_differs() -> None:
    args: Json = {"key": b64u_encode(bytes(32)), "header": header(b"ab", parts=1), "parts": []}
    with pytest.raises(RuntimeError, match="header_invalid instead of decrypt_failed"):
        vectors.refused("x", "open_parts", args, "decrypt_failed")
    sealed = handover.seal_parts(bytes(32), args["header"], [b"ab"])
    with pytest.raises(RuntimeError, match="no error instead of decrypt_failed"):
        vectors.refused("x", "open_parts", {**args, "parts": [b64u_encode(sealed[0])]}, "decrypt_failed")


def test_the_tool_writes_both_files(tmp_path: Path) -> None:
    tool = runpy.run_path(str(CONTRACTS / "tools" / "make_handover_vectors.py"))
    assert tool["OUT"] == CONTRACTS / "vectors"
    tool["main"](tmp_path)
    for name in ("central-result", "central-item"):
        assert (tmp_path / f"{name}.json").read_text("utf-8") == (CONTRACTS / "vectors" / f"{name}.json").read_text(
            "utf-8"
        )


def test_a_part_is_sealed_and_opened_one_at_a_time() -> None:
    """The archive channel of the image builds takes a transfer part by part (`seal_part`, `open_part`): each part is
    bound to its index, and the whole matches the descriptor only after the last."""
    data = os.urandom(handover.PART_BYTES + 5)
    header = handover.transfer_header(
        direction="down",
        kind="ci_head",
        operation_id=OPERATION,
        session_id=SESSION,
        size=len(data),
        parts=2,
        sha256=handover.digest(data),
    )
    key = handover.new_key()
    pieces = handover.split(data)
    parts = [handover.seal_part(key, header, index, piece) for index, piece in enumerate(pieces)]
    assert parts[0] != handover.seal_parts(key, header, pieces)[0]  # a fresh nonce each time
    assert b"".join(handover.open_part(key, header, index, part) for index, part in enumerate(parts)) == data
    assert handover.open_parts(key, header, parts) == data
    with pytest.raises(CryptoError, match="decrypt_failed"):
        handover.open_part(key, header, 1, parts[0])  # another index
    for index, piece in ((2, b"x"), (-1, b"x"), (0, b"")):
        with pytest.raises(CryptoError, match="header_invalid"):
            handover.seal_part(key, header, index, piece)
    with pytest.raises(CryptoError, match="header_invalid"):
        handover.open_part(key, header, 2, parts[0])
    with pytest.raises(CryptoError, match="size_exceeded"):
        handover.open_part(key, header, 0, b"x" * (handover.PART_CT_BYTES + 1))
