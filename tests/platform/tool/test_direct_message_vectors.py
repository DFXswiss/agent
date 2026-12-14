"""The agent tool's direct messages (`agent_platform.messages`, sealed and opened with the runner copy
`agent_runner.crypto.directmessage`) agree with the shared vectors `contracts/vectors/direct-message.json`, which the
hub's reference and the web client reproduce too - so a message the web client writes opens in the agent tool and the
other way round (ADR-1050 C2)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_runner.crypto import directmessage as dm
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.keys import ed25519_private, x25519_private

DOCUMENT: dict[str, Any] = json.loads(
    (Path(__file__).resolve().parents[3] / "contracts" / "vectors" / "direct-message.json").read_text(encoding="utf-8")
)
OPS: dict[str, Callable[[dict[str, Any]], object]] = {
    "verify_direct_message": lambda a: dm.verify_message(a["message"], b64u_decode(a["author_sig_pk"])),
    "open_direct_message": lambda a: dm.open_message(
        x25519_private(b64u_decode(a["reader_kem_sk"])), a["reader"], a["message"], b64u_decode(a["author_sig_pk"])
    ),
}


def test_the_runner_copy_reproduces_and_opens_every_message() -> None:
    for item in DOCUMENT["messages"]:
        message, header = item["message"], item["message"]["header"]
        ephemerals = {reader["id"]: x25519_private(b64u_decode(reader["ephemeral_sk"])) for reader in item["readers"]}
        sealed = dm.seal_message(
            id=header["id"],
            org=header["org"],
            author=ed25519_private(b64u_decode(item["author_sig_sk"])),
            author_id=item["author"],
            to=header["to"],
            reply_to=header["reply_to"],
            ts=header["ts"],
            readers={reader["id"]: b64u_decode(reader["kem_pk"]) for reader in item["readers"]},
            text=json.loads(item["body_json"])["text"],
            fixed=(
                b64u_decode(item["message_key"]),
                b64u_decode(header["salt"]),
                b64u_decode(header["nonce"]),
                ephemerals,
            ),
        )
        assert sealed == message
        for reader in item["readers"]:
            kem = x25519_private(b64u_decode(reader["kem_sk"]))
            body = dm.open_message(kem, reader["id"], message, b64u_decode(item["author_sig_pk"]))
            assert body == json.loads(item["body_json"])


@pytest.mark.parametrize("case", DOCUMENT["invalid"], ids=lambda case: f"{case['op']}:{case['name']}")
def test_the_runner_copy_refuses_every_negative_vector(case: dict[str, Any]) -> None:
    with pytest.raises(CryptoError) as refused:
        OPS[case["op"]](case["args"])
    assert refused.value.code == case["error"]
