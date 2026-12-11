"""U-HUB-vault (vectors, ADR-904 stage S1e): the shared vectors of the vault item record
(`contracts/vectors/vault.json`, 04-crypto.md section 4.4a) are reproduced by the reference `agent_hub.crypto.vault`,
and every negative vector fails with its code. The web client's twin checks the same file
(`web/tests/core/crypto/vector-suite.ts`), the agent tool's runner copy `tests/platform/tool/test_vault_vectors.py`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_hub.crypto import vault
from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.keys import ed25519_private
from agent_hub.crypto.vectors import render
from agent_hub.vault import vectors

CONTRACTS = Path(__file__).resolve().parents[4] / "contracts"
DOCUMENT: dict[str, Any] = json.loads((CONTRACTS / "vectors" / "vault.json").read_text(encoding="utf-8"))


def test_the_file_is_the_section() -> None:
    assert (CONTRACTS / "vectors" / "vault.json").read_text(encoding="utf-8") == render(vectors.SECTIONS[0])


def test_one_item_of_each_collection_is_reproduced_byte_for_byte() -> None:
    assert [item["record"]["header"]["scope"] for item in DOCUMENT["items"]] == list(vault.SCOPES)
    assert DOCUMENT["limits"] == {"ct_max": vault.MAX_CT_BYTES}
    for item in DOCUMENT["items"]:
        record, key = item["record"], b64u_decode(item["scope_key"])
        header = {name: value for name, value in record["header"].items() if name not in ("salt", "nonce")}
        salt, nonce = b64u_decode(record["header"]["salt"]), b64u_decode(record["header"]["nonce"])
        assert b64u_encode(vault.vault_key(key, salt)) == item["k_vault"]
        author = ed25519_private(b64u_decode(item["author_sig_sk"]))
        sealed = vault.seal_item(key, header, item["body_json"].encode(), author, fixed_salt_nonce=(salt, nonce))
        assert sealed == record
        assert vault.verify_item(record, b64u_decode(item["author_sig_pk"])) == record["header"]
        assert vault.open_item(key, record, b64u_decode(item["author_sig_pk"])).decode() == item["body_json"]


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


def test_negative_refuses_a_wrong_expectation() -> None:
    item = DOCUMENT["items"][0]
    args = {"record": item["record"], "author_sig_pk": item["author_sig_pk"]}
    with pytest.raises(RuntimeError, match="no error instead of header_invalid"):
        vectors.negative("x", "verify_vault_item", args, "header_invalid")
    with pytest.raises(RuntimeError, match="signature_invalid instead of header_invalid"):
        vectors.negative("x", "verify_vault_item", {**args, "author_sig_pk": b64u_encode(bytes(32))}, "header_invalid")
