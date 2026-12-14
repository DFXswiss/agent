"""U-RUN-crypto (vault vectors, ADR-904 stage S1e): the runner copy of the vault vector section
(`agent_runner.crypto.vaultitems.vectors`, copied from `agent_hub.vault.vectors`) builds `contracts/vectors/vault.json`
with the runner copy `agent_runner.crypto.vault`, and its generator refuses a negative vector that does not fail with
its stated code. The reproduction of the items by the agent tool is `tests/platform/tool/test_vault_vectors.py`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.vaultitems import vectors
from agent_runner.crypto.vectors import render

VAULT_JSON = Path(__file__).resolve().parents[4] / "contracts" / "vectors" / "vault.json"
DOCUMENT: dict[str, Any] = json.loads(VAULT_JSON.read_text(encoding="utf-8"))


def test_the_file_is_the_runner_section() -> None:
    assert VAULT_JSON.read_text(encoding="utf-8") == render(vectors.SECTIONS[0])


@pytest.mark.parametrize("case", DOCUMENT["invalid"], ids=lambda case: f"{case['op']}:{case['name']}")
def test_negative_vector_through_the_copy(case: dict[str, Any]) -> None:
    with pytest.raises(CryptoError) as refused:
        vectors.OPS[case["op"]](case["args"])
    assert refused.value.code == case["error"]


def test_negative_refuses_a_wrong_expectation() -> None:
    item = DOCUMENT["items"][0]
    args = {"record": item["record"], "author_sig_pk": item["author_sig_pk"]}
    with pytest.raises(RuntimeError, match="no error instead of header_invalid"):
        vectors.negative("x", "verify_vault_item", args, "header_invalid")
    with pytest.raises(RuntimeError, match="signature_invalid instead of header_invalid"):
        vectors.negative("x", "verify_vault_item", {**args, "author_sig_pk": b64u_encode(bytes(32))}, "header_invalid")
