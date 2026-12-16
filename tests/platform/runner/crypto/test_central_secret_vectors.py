"""U-RUN-crypto (central secret vectors, ADR-538 section 5): the runner copy of the central secret's vector section
(`agent_runner.crypto.centralsecrets.vectors`, copied from `agent_hub.central.vectors`) builds
`contracts/vectors/central-secret.json` with the runner copy of the operator's format
(`agent_runner.crypto.centralsecrets.secretformat`), whose item verifies under the root's key; the copy of the format
refuses what it does not know, as the hub's reference does (`tests/platform/hub/central/test_secrets.py`)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto.centralsecrets import secretformat, vectors
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.vectors import render

VECTOR = Path(__file__).resolve().parents[4] / "contracts" / "vectors" / "central-secret.json"
DOCUMENT: dict[str, Any] = json.loads(VECTOR.read_text(encoding="utf-8"))
ID = "01a269d0-0000-7000-8000-0000000000a3"
GOOD = {
    "created_at": "2026-12-12T12:00:00.000Z",
    "device": ID,
    "id": ID,
    "kind": "platform_model_key",
    "name": "platform",
    "version": 1,
}


def test_the_file_is_the_runner_section() -> None:
    assert VECTOR.read_text(encoding="utf-8") == render(vectors.SECTIONS[0])


def test_the_item_verifies_under_the_roots_key() -> None:
    item = DOCUMENT["item"]
    assert secretformat.verify(b64u_decode(DOCUMENT["root_public"]), item) == item
    with pytest.raises(CryptoError) as refused:
        secretformat.verify(b64u_decode(DOCUMENT["root_public"]), {**item, "version": 2})
    assert refused.value.code == "signature_invalid"


@pytest.mark.parametrize(
    "fields",
    [
        {**GOOD, "extra": 1},
        {**GOOD, "kind": "x"},
        {**GOOD, "name": 5},
        {**GOOD, "name": "other"},
        {**GOOD, "kind": "operator_subscription", "name": "bad name"},
        {**GOOD, "version": True},
        {**GOOD, "version": 0},
        {**GOOD, "id": "x"},
        {**GOOD, "device": 7},
        {**GOOD, "created_at": "now"},
        {**GOOD, "created_at": None},
    ],
)
def test_the_format_refuses_fields_it_does_not_know(fields: dict[str, Any]) -> None:
    kem = X25519PrivateKey.generate().public_key().public_bytes_raw()
    with pytest.raises(CryptoError) as refused:
        secretformat.seal(Ed25519PrivateKey.generate(), fields, kem, {"secret": "K"})
    assert refused.value.code == "header_invalid"


def test_the_format_refuses_an_item_it_does_not_know() -> None:
    root = Ed25519PrivateKey.generate()
    kem = X25519PrivateKey.generate().public_key().public_bytes_raw()
    pool = {**GOOD, "kind": "operator_subscription", "name": "pool-a"}
    item = secretformat.seal(root, pool, kem, {"secret": "K"})
    public = root.public_key().public_bytes_raw()
    assert secretformat.verify(public, item) == item
    for broken in ("x", {**item, "extra": 1}, {**item, "sealed": 5}, {**item, "sig": None}):
        with pytest.raises(CryptoError) as refused:
            secretformat.verify(public, broken)
        assert refused.value.code == "header_invalid"


BUILD_VECTOR = VECTOR.with_name("central-secret-build.json")
BUILD_DOCUMENT: dict[str, Any] = json.loads(BUILD_VECTOR.read_text(encoding="utf-8"))


def test_the_build_file_is_the_runner_section() -> None:
    """ADR-538 section 4c point 1: the records of the image builds."""
    assert BUILD_VECTOR.read_text(encoding="utf-8") == render(vectors.SECTIONS[1])


def test_the_executor_opens_the_secrets_of_the_builds() -> None:
    from agent_runner.relay.secrets import verify_open  # noqa: PLC0415

    root = b64u_decode(BUILD_DOCUMENT["root_public"])
    kem = X25519PrivateKey.from_private_bytes(b64u_decode(BUILD_DOCUMENT["executor_private"]))
    for entry in BUILD_DOCUMENT["items"]:
        assert verify_open(root, entry["item"]["device"], kem, entry["item"]).value == entry["body"]["secret"]


RULE_VECTOR = VECTOR.with_name("build-rule.json")
RULE_DOCUMENT: dict[str, Any] = json.loads(RULE_VECTOR.read_text(encoding="utf-8"))


def test_the_rule_file_is_the_runner_section() -> None:
    """ADR-538 section 4c point 1: the root-signed build rules (04-crypto.md section 4.15i)."""
    assert RULE_VECTOR.read_text(encoding="utf-8") == render(vectors.SECTIONS[2])


def test_the_executor_verifies_the_rules_and_refuses_the_same_ones() -> None:
    from agent_runner import vm_size  # noqa: PLC0415
    from agent_runner.crypto.centralsecrets import buildrule  # noqa: PLC0415

    root = b64u_decode(RULE_DOCUMENT["root_public"])
    for item in RULE_DOCUMENT["items"]:
        assert buildrule.verify(root, item) == item
    with pytest.raises(CryptoError):
        buildrule.verify(root, {**RULE_DOCUMENT["items"][0], "version": 3})
    for case in RULE_DOCUMENT["refused_rules"]:
        assert buildrule.rule_refusal(case["rule"], vm_size.ALL_SIZES) == case["code"]
    for case in RULE_DOCUMENT["conflicts"]:
        assert buildrule.conflict(case["rule"], case["others"]) == case["code"]


def test_the_copy_of_the_rule_format_refuses_what_it_does_not_know() -> None:
    """The executor's copy of the rule format (`agent_runner.crypto.centralsecrets.buildrule`) refuses a rule of another
    form and every item whose fields are out of form, as the hub's reference does."""
    from agent_runner import vm_size  # noqa: PLC0415
    from agent_runner.crypto.centralsecrets import buildrule  # noqa: PLC0415

    root = Ed25519PrivateKey.generate()
    item = RULE_DOCUMENT["items"][0]
    fields = {name: item[name] for name in buildrule.FIELD_NAMES}
    assert buildrule.rule_refusal("x", vm_size.ALL_SIZES) == buildrule.RULE_INVALID
    for broken in (
        {**fields, "extra": 1},
        {**fields, "label": "bad label"},
        {**fields, "id": "x"},
        {**fields, "removed": True},  # a removal holds no rule
        {**fields, "removed": False, "rule": "x"},
    ):
        with pytest.raises(CryptoError) as refused:
            buildrule.sign(root, broken)
        assert refused.value.code == "header_invalid"
    for broken_item in ("x", {**item, "sig": 5}):
        with pytest.raises(CryptoError) as refused:
            buildrule.verify(b64u_decode(RULE_DOCUMENT["root_public"]), broken_item)
        assert refused.value.code == "header_invalid"


def test_the_copy_of_the_secret_format_refuses_a_body_and_a_registry_name() -> None:
    """The executor's copy of the secret format refuses a body that is no object and a registry name that is no host;
    the executor refuses such an item when it opens it."""
    from agent_runner.relay.secrets import Refused, verify_open  # noqa: PLC0415

    assert secretformat.body_refusal(secretformat.REGISTRY_TOKEN, "x") == secretformat.BODY_INVALID
    root = Ed25519PrivateKey.generate()
    kem = X25519PrivateKey.generate()
    registry = {**GOOD, "kind": secretformat.REGISTRY_TOKEN, "name": "not_a_host"}
    with pytest.raises(CryptoError) as refused:
        secretformat.seal(root, registry, kem.public_key().public_bytes_raw(), {"secret": None})
    assert refused.value.code == "header_invalid"
    from agent_runner.crypto import hpke  # noqa: PLC0415
    from agent_runner.crypto.encoding import b64u_encode  # noqa: PLC0415
    from agent_runner.crypto.keys import ed25519_sign  # noqa: PLC0415

    fields = {**GOOD, "device": ID, "kind": secretformat.REGISTRY_TOKEN, "name": "registry-1.docker.io"}
    sealed = b64u_encode(hpke.seal(kem.public_key().public_bytes_raw(), secretformat.info(fields), b'"x"'))
    item = {
        **fields,
        "sealed": sealed,
        "sig": b64u_encode(ed25519_sign(root, secretformat.signature_text(fields, sealed))),
    }
    with pytest.raises(Refused) as opened:
        verify_open(root.public_key().public_bytes_raw(), ID, kem, item)
    assert opened.value.reason == secretformat.BODY_INVALID
