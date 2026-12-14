"""The runner copy of the direct message vectors (`agent_runner.crypto.directmessages.vectors`, ADR-1050 C2): the copied
section regenerates `contracts/vectors/direct-message.json` byte for byte, every negative vector fails through the copy
with its code, and the generator's guard refuses a negative vector that fails otherwise or not at all (the runner's
own tests of the copy's branches, like `test_agent_vectors.py`)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_runner.crypto.directmessages import vectors as dm_vectors
from agent_runner.crypto.errors import CryptoError

VECTORS = Path(__file__).resolve().parents[4] / "contracts" / "vectors"
DATA: dict[str, Any] = json.loads((VECTORS / "direct-message.json").read_text(encoding="utf-8"))


def test_section_regenerates_the_file() -> None:
    (section,) = dm_vectors.SECTIONS
    rendered = json.dumps(section.build(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    assert rendered == (VECTORS / "direct-message.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("case", DATA["invalid"], ids=lambda case: f"{case['op']}:{case['name']}")
def test_negative_vector(case: dict[str, Any]) -> None:
    with pytest.raises(CryptoError) as refused:
        dm_vectors.OPS[case["op"]](case["args"])
    assert refused.value.code == case["error"]


def test_every_operation_has_a_negative_vector() -> None:
    assert {case["op"] for case in DATA["invalid"]} == set(dm_vectors.OPS)


def test_negative_refuses_a_wrong_expectation() -> None:
    first = DATA["messages"][0]
    sound = {"message": first["message"], "author_sig_pk": first["author_sig_pk"]}
    with pytest.raises(RuntimeError, match="no error instead of signature_invalid"):
        dm_vectors.negative("x", "verify_direct_message", sound, "signature_invalid")
    case = next(case for case in DATA["invalid"] if case["error"] == "signature_invalid")
    with pytest.raises(RuntimeError, match="signature_invalid instead of decrypt_failed"):
        dm_vectors.negative("x", case["op"], case["args"], "decrypt_failed")
