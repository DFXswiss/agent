"""The shared vectors of the direct message (`contracts/vectors/direct-message.json`, 04-crypto.md section 4.19,
ADR-1050 C2) are reproduced by the reference `agent_hub.crypto.directmessage`, every reader opens them, every negative
vector fails with its code, and the hub's check agrees: every reader ID is a UUIDv7. The web client's twin checks the
same file, the agent tool's runner copy `tests/platform/tool/test_direct_message_vectors.py`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_hub.crypto import directmessage as dm
from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.ids import is_uuid7
from agent_hub.crypto.keys import ed25519_private, x25519_private
from agent_hub.crypto.vectors import render
from agent_hub.directmessages import vectors

CONTRACTS = Path(__file__).resolve().parents[4] / "contracts"
PATH = CONTRACTS / "vectors" / "direct-message.json"
DOCUMENT: dict[str, Any] = json.loads(PATH.read_text(encoding="utf-8"))


def test_the_file_is_the_section() -> None:
    assert PATH.read_text(encoding="utf-8") == render(vectors.SECTIONS[0])


def reseal(item: dict[str, Any]) -> dict[str, object]:
    header = item["message"]["header"]
    readers = {reader["id"]: b64u_decode(reader["kem_pk"]) for reader in item["readers"]}
    ephemerals = {reader["id"]: x25519_private(b64u_decode(reader["ephemeral_sk"])) for reader in item["readers"]}
    fixed = (b64u_decode(item["message_key"]), b64u_decode(header["salt"]), b64u_decode(header["nonce"]), ephemerals)
    return dm.seal_message(
        id=header["id"],
        org=header["org"],
        author=ed25519_private(b64u_decode(item["author_sig_sk"])),
        author_id=item["author"],
        to=header["to"],
        reply_to=header["reply_to"],
        ts=header["ts"],
        readers=readers,
        text=json.loads(item["body_json"])["text"],
        fixed=fixed,
    )


def test_every_message_is_reproduced_and_opened_by_every_reader() -> None:
    assert DOCUMENT["limits"] == {"ct_max": dm.MAX_CT_BYTES, "readers_min": 2, "readers_max": 64}
    first, reply = DOCUMENT["messages"]
    assert reply["message"]["header"]["reply_to"] == first["message"]["header"]["id"]
    for item in DOCUMENT["messages"]:
        message, header = item["message"], item["message"]["header"]
        assert reseal(item) == message
        assert (
            b64u_encode(dm.content_key(b64u_decode(item["message_key"]), b64u_decode(header["salt"]))) == item["k_dm"]
        )
        assert dm.verify_message(message, b64u_decode(item["author_sig_pk"])) == header
        assert sorted(header["keys"]) == [reader["id"] for reader in item["readers"]]
        for reader in item["readers"]:
            assert is_uuid7(reader["id"])
            kem = x25519_private(b64u_decode(reader["kem_sk"]))
            body = dm.open_message(kem, reader["id"], message, b64u_decode(item["author_sig_pk"]))
            assert json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False) == item["body_json"]


@pytest.mark.parametrize("case", DOCUMENT["invalid"], ids=lambda case: f"{case['op']}:{case['name']}")
def test_negative_vector(case: dict[str, Any]) -> None:
    with pytest.raises(CryptoError) as refused:
        vectors.OPS[case["op"]](case["args"])
    assert refused.value.code == case["error"]


def test_negative_vectors_cover_every_check_and_operation() -> None:
    assert {case["error"] for case in DOCUMENT["invalid"]} == {
        "header_invalid",
        "non_ascii",
        "size_exceeded",
        "signature_invalid",
        "decrypt_failed",
    }
    assert {case["op"] for case in DOCUMENT["invalid"]} == set(vectors.OPS)
    names = {case["name"] for case in DOCUMENT["invalid"]}
    assert "reader_not_uuid7" in names


def test_the_hub_refuses_a_reader_that_is_no_uuid7() -> None:
    [case] = [case for case in DOCUMENT["invalid"] if case["name"] == "reader_not_uuid7"]
    with pytest.raises(CryptoError) as refused:
        dm.check_header(case["args"]["message"]["header"])
    assert refused.value.code == "header_invalid"


def test_negative_refuses_a_wrong_expectation() -> None:
    item = DOCUMENT["messages"][0]
    args = {"message": item["message"], "author_sig_pk": item["author_sig_pk"]}
    with pytest.raises(RuntimeError, match="no error instead of header_invalid"):
        vectors.negative("x", "verify_direct_message", args, "header_invalid")
    bad = {**args, "author_sig_pk": b64u_encode(bytes(32))}
    with pytest.raises(RuntimeError, match="signature_invalid instead of header_invalid"):
        vectors.negative("x", "verify_direct_message", bad, "header_invalid")
