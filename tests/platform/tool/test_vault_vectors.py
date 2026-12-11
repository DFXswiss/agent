"""U-TOOL-vault (vectors, ADR-904 stage S1e): the agent tool's vault records (`agent_platform.vault`, sealed and opened
with the runner copy `agent_runner.crypto.vault`) agree with the shared vectors `contracts/vectors/vault.json`, which
the hub's reference and the web client's vault view reproduce too - so an item the web view writes opens in the agent
tool and the other way round. Every body of the vectors is a body the agent tool accepts."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_platform import vault as tool_vault
from agent_runner.crypto import vault
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.keys import ed25519_private

DOCUMENT: dict[str, Any] = json.loads(
    (Path(__file__).resolve().parents[3] / "contracts" / "vectors" / "vault.json").read_text(encoding="utf-8")
)


def _verify_vault_item(args: dict[str, Any]) -> object:
    return vault.verify_item(args["record"], b64u_decode(args["author_sig_pk"]))


def _open_vault_item(args: dict[str, Any]) -> object:
    return vault.open_item(b64u_decode(args["scope_key"]), args["record"], b64u_decode(args["author_sig_pk"]))


OPS: dict[str, Callable[[dict[str, Any]], object]] = {
    "verify_vault_item": _verify_vault_item,
    "open_vault_item": _open_vault_item,
}


def test_the_runner_copy_reproduces_every_item() -> None:
    for item in DOCUMENT["items"]:
        record, key = item["record"], b64u_decode(item["scope_key"])
        header = {name: value for name, value in record["header"].items() if name not in ("salt", "nonce")}
        salt, nonce = b64u_decode(record["header"]["salt"]), b64u_decode(record["header"]["nonce"])
        assert b64u_encode(vault.vault_key(key, salt)) == item["k_vault"]
        assert vault.new_header(**{name: header[name] for name in header if name not in ("v", "alg")}) == header
        author = ed25519_private(b64u_decode(item["author_sig_sk"]))
        sealed = vault.seal_item(key, header, item["body_json"].encode(), author, fixed_salt_nonce=(salt, nonce))
        assert sealed == record
        assert vault.open_item(key, record, b64u_decode(item["author_sig_pk"])).decode() == item["body_json"]


def test_every_body_is_one_the_agent_tool_accepts() -> None:
    for item in DOCUMENT["items"]:
        kind = item["record"]["header"]["kind"]
        assert kind in tool_vault.KINDS
        assert tool_vault.valid_body(kind, json.loads(item["body_json"]))


@pytest.mark.parametrize("case", DOCUMENT["invalid"], ids=lambda case: f"{case['op']}:{case['name']}")
def test_the_runner_copy_refuses_every_negative_vector(case: dict[str, Any]) -> None:
    with pytest.raises(CryptoError) as refused:
        OPS[case["op"]](case["args"])
    assert refused.value.code == case["error"]
