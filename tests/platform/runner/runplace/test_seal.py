"""The sealed formats of a placed run (`agent_runner.runplace.seal`, ADR-1776 section 5): what opens, what is refused
and with which code - the order, the parts of the workspace, the result and the signatures of both devices."""

from __future__ import annotations

import hashlib
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.runplace import seal

PLACEMENT = "0193000a-0000-7000-8000-0000000000c1"
OPERATION = "0193000a-0000-7000-8000-0000000000c2"
SESSION = "0193000a-0000-7000-8000-0000000000c3"
SOURCE = "0193000a-0000-7000-8000-0000000000a1"
TARGET = "0193000a-0000-7000-8000-0000000000b1"
TASK = "0193000a-0000-7000-8000-0000000000c4"


def fields(target: str = TARGET) -> dict[str, object]:
    return seal.placement_fields(
        placement_id=PLACEMENT, operation_id=OPERATION, session_id=SESSION, source=SOURCE, target=target
    )


def workspace(data: bytes) -> dict[str, object]:
    return {
        "bytes": len(data),
        "parts": -(-len(data) // seal.PART_BYTES),
        "sha256": b64u_encode(hashlib.sha256(data).digest()),
    }


def order(data: bytes, data_key: bytes, **change: Any) -> dict[str, object]:
    return {
        "command": "pytest -q",
        "cpus": 2,
        "cwd": "/workspace",
        "digest": "d" * 64,
        "key": b64u_encode(data_key),
        "kind": "unit",
        "task_id": TASK,
        "timeout_seconds": 60,
        "vault": [],
        "workspace": workspace(data),
        **change,
    }


def refused(code: str, call: Any, *args: Any, **kwargs: Any) -> None:
    with pytest.raises(CryptoError) as failed:
        call(*args, **kwargs)
    assert failed.value.code == code


def test_the_fields_name_the_placement_and_may_name_one_device_twice() -> None:
    same = fields(SOURCE)
    assert same["source"] == same["target"] == SOURCE  # a run placed on the session's own device (rule E-92)
    assert seal.check_fields(fields()) == fields()
    refused("header_invalid", seal.check_fields, {**fields(), "v": 2})
    refused(
        "header_invalid",
        seal.placement_fields,
        placement_id="x",
        operation_id=OPERATION,
        session_id=SESSION,
        source=SOURCE,
        target=TARGET,
    )


def test_a_descriptor_names_exactly_the_parts_its_bytes_need() -> None:
    good = workspace(b"x" * (seal.PART_BYTES + 1))
    assert seal.descriptor(good)["parts"] == 2
    refused("header_invalid", seal.descriptor, {**good, "parts": 3})
    refused("header_invalid", seal.descriptor, {**good, "sha256": 7})
    refused("header_invalid", seal.descriptor, {**good, "sha256": b64u_encode(b"short")})
    refused("header_invalid", seal.descriptor, {**good, "bytes": 0})


def test_the_order_opens_only_at_its_target_and_verifies_only_by_its_source() -> None:
    target, other = X25519PrivateKey.generate(), X25519PrivateKey.generate()
    source_sig, other_sig = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    key = seal.new_key()
    sealed = seal.seal_order(target.public_key().public_bytes_raw(), fields(), order(b"data", key))
    sig = seal.sign_order(source_sig, fields(), sealed)
    seal.verify_order(source_sig.public_key().public_bytes_raw(), fields(), sealed, sig)
    assert seal.open_order(target, fields(), sealed)["command"] == "pytest -q"
    refused("decrypt_failed", seal.open_order, other, fields(), sealed)
    refused("decrypt_failed", seal.open_order, target, fields(SOURCE), sealed)  # sealed for another placement
    refused("signature_invalid", seal.verify_order, other_sig.public_key().public_bytes_raw(), fields(), sealed, sig)
    refused("size_exceeded", seal.open_order, target, fields(), b"x" * (seal.ORDER_BYTES + 1))


@pytest.mark.parametrize(
    "change",
    [
        {"command": ""},
        {"cwd": 7},
        {"task_id": "not-a-uuid"},
        {"cpus": 0},
        {"timeout_seconds": 0},
        {"vault": {}},
        {"key": b64u_encode(b"short")},
    ],
)
def test_an_order_of_another_form_is_refused(change: dict[str, Any]) -> None:
    target = X25519PrivateKey.generate().public_key().public_bytes_raw()
    with pytest.raises(CryptoError):
        seal.seal_order(target, fields(), order(b"data", seal.new_key(), **change))


def test_an_order_larger_than_its_bound_is_refused() -> None:
    target = X25519PrivateKey.generate().public_key().public_bytes_raw()
    big = order(b"data", seal.new_key(), vault=["v" * 1000] * 200)
    refused("size_exceeded", seal.seal_order, target, fields(), big)


def test_parts_open_in_order_and_the_whole_must_match() -> None:
    data = b"a" * seal.PART_BYTES + b"tail"
    key, described = seal.new_key(), workspace(data)
    parts = [
        seal.seal_part(key, fields(), described, 0, data[: seal.PART_BYTES]),
        seal.seal_part(key, fields(), described, 1, data[seal.PART_BYTES :]),
    ]
    whole = seal.Assembler(key, fields(), described)
    assert not whole.complete()
    refused("header_invalid", whole.add, 1, parts[1])  # out of order
    assert whole.add(0, parts[0]) + whole.add(1, parts[1]) == data
    whole.done()
    refused("decrypt_failed", seal.open_part, key, fields(), described, 1, parts[0])  # another index
    refused("size_exceeded", seal.open_part, key, fields(), described, 0, b"x" * (seal.PART_CT_BYTES + 1))
    refused("header_invalid", seal.open_part, key, fields(), described, 2, parts[0])
    refused("header_invalid", seal.seal_part, key, fields(), described, 0, b"short")  # not a full part
    refused("header_invalid", seal.seal_part, key, fields(), described, 2, b"tail")
    short = seal.Assembler(key, fields(), described)
    short.add(0, parts[0])
    refused("header_invalid", short.done)  # a part missing


def test_a_whole_of_other_bytes_is_refused() -> None:
    data, other = b"abcd", b"abce"
    key, described = seal.new_key(), {**workspace(data), "sha256": workspace(other)["sha256"]}
    whole = seal.Assembler(key, fields(), described)
    whole.add(0, seal.seal_part(key, fields(), described, 0, data))
    refused("header_invalid", whole.done)


def test_the_result_opens_only_at_its_source_and_verifies_only_by_its_target() -> None:
    source, other = X25519PrivateKey.generate(), X25519PrivateKey.generate()
    target_sig = Ed25519PrivateKey.generate()
    result = {"state": "passed", "tail": "3 passed"}
    sealed = seal.seal_result(source.public_key().public_bytes_raw(), fields(), result)
    sig = seal.sign_result(target_sig, fields(), sealed)
    seal.verify_result(target_sig.public_key().public_bytes_raw(), fields(), sealed, sig)
    assert seal.open_result(source, fields(), sealed) == result
    refused("decrypt_failed", seal.open_result, other, fields(), sealed)
    refused("size_exceeded", seal.open_result, source, fields(), b"x" * (seal.RESULT_BYTES + 1))
    refused(
        "size_exceeded", seal.seal_result, source.public_key().public_bytes_raw(), fields(), {"tail": "x" * 200_000}
    )
    refused("signature_invalid", seal.verify_result, target_sig.public_key().public_bytes_raw(), fields(), b"x", sig)


def test_a_result_that_is_no_object_is_refused() -> None:
    from agent_runner.crypto import hpke  # noqa: PLC0415
    from agent_runner.crypto.encoding import body_json  # noqa: PLC0415

    source = X25519PrivateKey.generate()
    sealed = hpke.seal(source.public_key().public_bytes_raw(), seal._result_info(fields()), body_json({"result": [1]}))
    refused("header_invalid", seal.open_result, source, fields(), sealed)


def test_an_order_says_only_that_its_run_gets_model_access() -> None:
    """ADR-2970: `model` is true or absent; the models and the limit are the hub's."""
    target = X25519PrivateKey.generate()
    raw = target.public_key().public_bytes_raw()
    sealed = seal.seal_order(raw, fields(), order(b"data", seal.new_key(), model=True))
    assert seal.open_order(target, fields(), sealed)["model"] is True
    for wrong in (False, 1, {"models": ["m"]}):
        with pytest.raises(CryptoError):
            seal.seal_order(raw, fields(), order(b"data", seal.new_key(), model=wrong))


def test_the_result_files_of_an_order_and_their_transfer() -> None:
    """ADR-2488: `files` is optional in an order and checked when it is there; so are the transfer's keys."""
    target = X25519PrivateKey.generate()
    asked = {"paths": ["out"], "max_files": 5, "max_bytes": 100}
    raw = target.public_key().public_bytes_raw()
    sealed = seal.seal_order(raw, fields(), order(b"data", seal.new_key(), files=asked))
    assert seal.open_order(target, fields(), sealed)["files"] == asked
    wrong: Any
    for wrong in (
        [],
        {**asked, "more": 1},
        {**asked, "paths": "out"},
        {**asked, "paths": [1]},
        {**asked, "max_files": 0},
    ):
        with pytest.raises(CryptoError):
            seal.seal_order(raw, fields(), order(b"data", seal.new_key(), files=wrong))
    key = seal.new_key()
    whole = {"key": b64u_encode(key), "archive": workspace(b"data")}
    assert seal.check_transfer(whole) == (key, workspace(b"data"))
    refused("header_invalid", seal.check_transfer, {"key": b64u_encode(key)})
