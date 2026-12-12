"""U-RUN-relay (04-crypto.md section 4.15c): the shared vectors of the session grant - the runner's seal gives the
bytes of the file, the guest's open (pyca's HPKE suite, as its boot key uses it) gives the document, and every case of
`refused` fails with its error."""

from __future__ import annotations

import base64
import json
import runpy
from pathlib import Path
from typing import Any

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hpke
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto import hpke as runner_hpke
from agent_runner.crypto.errors import CryptoError
from agent_runner.relay import grants

CONTRACTS = Path(__file__).resolve().parents[4] / "contracts"
VECTORS = CONTRACTS / "vectors" / "relay-grant.json"


def raw(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@pytest.fixture(scope="module")
def vectors() -> dict[str, Any]:
    found: dict[str, Any] = json.loads(VECTORS.read_text("utf-8"))
    return found


def test_the_file_is_what_the_generator_makes(vectors: dict[str, Any]) -> None:
    build = runpy.run_path(str(CONTRACTS / "tools" / "make_relay_grant_vectors.py"))["build"]
    assert vectors == json.loads(json.dumps(build()))


def test_the_runner_seals_the_bytes_of_the_file(vectors: dict[str, Any]) -> None:
    ephemeral = X25519PrivateKey.from_private_bytes(raw(vectors["ephemeral_private"]))
    sealed = grants.seal(vectors["boot_public"], vectors["session_id"], vectors["document"].encode(), ephemeral)
    assert sealed == vectors["sealed"]
    assert raw(vectors["info"]) == grants.info(vectors["session_id"])


def test_the_guest_opens_the_document(vectors: dict[str, Any]) -> None:
    boot = X25519PrivateKey.from_private_bytes(raw(vectors["boot_private"]))
    suite = hpke.Suite(hpke.KEM.X25519, hpke.KDF.HKDF_SHA256, hpke.AEAD.AES_256_GCM)
    opened = suite.decrypt(raw(vectors["sealed"]), boot, info=grants.info(vectors["session_id"]))
    assert opened.decode() == vectors["document"]
    assert grants.digest(raw(json.loads(opened)["token"])) == raw(vectors["token_digest"])


def test_the_central_secret_vectors() -> None:
    from agent_runner.relay import secrets  # noqa: PLC0415

    found = json.loads((CONTRACTS / "vectors" / "central-secret.json").read_text("utf-8"))
    build = runpy.run_path(str(CONTRACTS / "tools" / "make_relay_grant_vectors.py"))["build_secret"]
    assert found == json.loads(json.dumps(build()))
    executor = X25519PrivateKey.from_private_bytes(raw(found["executor_private"]))
    item = found["item"]
    opened = secrets.verify_open(raw(found["root_public"]), item["device"], executor, item)
    assert (opened.value, opened.owner) == (found["body"]["secret"], found["body"]["owner"])
    for case in found["refused"]:
        changed = {**item, **({"version": case["version"]} if "version" in case else {})}
        with pytest.raises(secrets.Refused) as refused:
            secrets.verify_open(raw(found["root_public"]), case.get("own_device", item["device"]), executor, changed)
        assert refused.value.reason == case["reason"]


def test_every_refused_case_fails(vectors: dict[str, Any]) -> None:
    boot = X25519PrivateKey.from_private_bytes(raw(vectors["boot_private"]))
    suite = hpke.Suite(hpke.KEM.X25519, hpke.KDF.HKDF_SHA256, hpke.AEAD.AES_256_GCM)
    for case in vectors["refused"]:
        sealed = raw(case["sealed"])
        with pytest.raises(CryptoError) as refused:
            runner_hpke.open_(boot, grants.info(case["session_id"]), sealed)
        assert refused.value.code == case["error"], case["case"]
        with pytest.raises((InvalidTag, ValueError)):
            suite.decrypt(sealed, boot, info=grants.info(case["session_id"]))
