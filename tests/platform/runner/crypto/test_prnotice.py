"""U-RUN-crypto (pull-request notice part): the conflict key and the sealed conflict notice of a link
(`agent_runner.crypto.prnotice`, 04-crypto.md section 4.11b, ADR-608).

Runner-only, like `storage`: only devices derive `k_conflict` and `k_notice` and seal or open a notice - the hub keeps
both opaque and the web never reads them - so the module has no reference in `agent_hub.crypto` and its vectors live
in `data/prnotice.json`, generated here from fixed inputs (decisions/CRY-03.md).
"""

from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path
from typing import Any

import pytest

from agent_runner.crypto import aead, prnotice
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.vectors import fixed

VECTORS = Path(__file__).with_name("data") / "prnotice.json"
WG = "0196a1b2-0000-7000-8000-000000000001"
TASK = "0196a1b2-0000-7000-8000-000000000002"
ACTOR = "0196a1b2-0000-7000-8000-000000000003"
TAG = b64u_encode(fixed("prnotice/tag"))
HEAD = "2" * 64
TEXT = "main no longer merges into the branch feature of pull request #7 (octo/repo) without conflicts. ✓"


def build_vectors() -> dict[str, Any]:
    """The runner-only vectors: both keys from a fixed workgroup key, one conflict key, sealed notices with fixed
    nonces, negative cases."""
    workgroup_key = fixed("prnotice/workgroup-key")
    k_conflict, k_notice = prnotice.conflict_mac_key(workgroup_key), prnotice.notice_key(workgroup_key)
    conflict = prnotice.conflict_key(k_conflict, head_sha=HEAD, tag=TAG)
    valid = []
    for name, actor in (("with a person", ACTOR), ("for nobody", None)):
        nonce = fixed(f"prnotice/nonce/{name}", aead.NONCE_BYTES)
        sealed = prnotice.seal_notice(
            k_notice, wg_id=WG, epoch=3, tag=TAG, task_id=TASK, actor=actor, conflict=conflict, text=TEXT, nonce=nonce
        )
        valid.append({"actor": actor, "name": name, "nonce": b64u_encode(nonce), "sealed": sealed})
    tampered = bytearray(b64u_decode(valid[0]["sealed"]))
    tampered[-1] ^= 1
    link = {"wg_id": WG, "epoch": 3, "tag": TAG, "task_id": TASK}
    # without `sealed` a case opens the first valid notice under the names it changes
    invalid = [
        {"name": "other task", **link, "task_id": WG, "error": "decrypt_failed"},
        {"name": "other epoch", **link, "epoch": 4, "error": "decrypt_failed"},
        {"name": "other link", **link, "tag": b64u_encode(fixed("prnotice/other")), "error": "decrypt_failed"},
        {"name": "tampered tag", **link, "sealed": b64u_encode(bytes(tampered)), "error": "decrypt_failed"},
        {"name": "short", **link, "sealed": b64u_encode(bytes(40)), "error": "header_invalid"},
    ]
    return {
        "about": "Runner-only conflict notices (agent_runner.crypto.prnotice, 04-crypto.md section 4.11b, ADR-608).",
        "conflict_key": conflict,
        "head_sha": HEAD,
        "invalid": invalid,
        "k_conflict": b64u_encode(k_conflict),
        "k_notice": b64u_encode(k_notice),
        "link": link,
        "text": TEXT,
        "valid": valid,
        "workgroup_key": b64u_encode(workgroup_key),
    }


def render() -> str:
    return json.dumps(build_vectors(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def vectors() -> dict[str, Any]:
    result: dict[str, Any] = json.loads(VECTORS.read_text(encoding="utf-8"))
    return result


def test_prnotice_vectors_file_is_current() -> None:
    assert VECTORS.read_text(encoding="utf-8") == render(), "regenerate data/prnotice.json from render()"


def test_the_keys_and_the_conflict_key_match_the_vectors() -> None:
    found = vectors()
    workgroup_key = b64u_decode(found["workgroup_key"])
    k_conflict = prnotice.conflict_mac_key(workgroup_key)
    assert b64u_encode(k_conflict) == found["k_conflict"]
    assert b64u_encode(prnotice.notice_key(workgroup_key)) == found["k_notice"]
    assert found["k_conflict"] != found["k_notice"]  # one key per purpose
    tag = found["link"]["tag"]
    assert prnotice.conflict_key(k_conflict, head_sha=found["head_sha"], tag=tag) == found["conflict_key"]


def test_the_former_conflict_key_also_binds_the_base_tip() -> None:
    """The HMAC-SHA256 of an older runner over base, head and tag, so a conflict told under it is recognized."""
    key, base = fixed("prnotice/former"), "3" * 64
    former = prnotice.former_conflict_key(key, base_sha=base, head_sha=HEAD, tag=TAG)
    plain = f'{{"base":"{base}","head":"{HEAD}","tag":"{TAG}"}}'.encode()
    assert former == b64u_encode(hmac.new(key, plain, hashlib.sha256).digest())
    assert former != prnotice.former_conflict_key(key, base_sha="4" * 64, head_sha=HEAD, tag=TAG)
    for changed in ({"base_sha": "main"}, {"head_sha": "2"}):
        with pytest.raises(CryptoError, match="header_invalid"):
            prnotice.former_conflict_key(key, **{"base_sha": base, "head_sha": HEAD, "tag": TAG, **changed})


@pytest.mark.parametrize("case", vectors()["valid"], ids=lambda case: case["name"])
def test_open_notice_opens_the_vectors(case: dict[str, Any]) -> None:
    found = vectors()
    opened = prnotice.open_notice(b64u_decode(found["k_notice"]), **found["link"], sealed=case["sealed"])
    assert opened == (case["actor"], found["conflict_key"], found["text"])
    assert b64u_decode(case["sealed"])[: aead.NONCE_BYTES] == b64u_decode(case["nonce"])
    assert len(b64u_decode(case["sealed"])) == prnotice.SEALED_BYTES


@pytest.mark.parametrize("case", vectors()["invalid"], ids=lambda case: case["name"])
def test_open_notice_refuses_the_negative_vectors(case: dict[str, Any]) -> None:
    found = vectors()
    link = {name: case[name] for name in ("wg_id", "epoch", "tag", "task_id")}
    sealed = case.get("sealed", found["valid"][0]["sealed"])
    with pytest.raises(CryptoError, match=case["error"]):
        prnotice.open_notice(b64u_decode(found["k_notice"]), **link, sealed=sealed)
