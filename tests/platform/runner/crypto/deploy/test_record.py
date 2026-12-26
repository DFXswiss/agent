"""Copied from tests/platform/hub/deploy/test_record.py.

U-HUB-deploy (record): the sealed body of a deploy target (04-crypto.md section 4.4b, `agent_hub.deploy.record`).

Every line and branch of `open_target` and `check_body`: a body that opens and passes, a plaintext that is no JSON or
no UTF-8, a wrong key, signature or header, and each refusal of the body - its type, missing and extra keys, the
label's bounds, environment and branch, the gate's forms of repository and target, the reader key, and the `release`
mark of ADR-1821 (true only with `DFXswiss/agent` and `agent-core/agent-hub`).
"""

from __future__ import annotations

import json
import secrets
from typing import Any, cast

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_runner.crypto import signed
from agent_runner.crypto.deploy import record
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.keys import ed25519_public_raw

WK = bytes(range(32))
AUTHOR = Ed25519PrivateKey.generate()
TS = "2026-12-19T12:00:00.000Z"


def _body(**changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "label": "Backend PRD",
        "repository": "example-org/service",
        "environment": "prd",
        "branch": "main",
        "target": "host-a/api/service",
        "reader_sk": b64u_encode(secrets.token_bytes(32)),
    }
    for key, value in changes.items():
        if value is _DROP:
            del body[key]
        else:
            body[key] = value
    return body


_DROP = object()
RELEASE = {"repository": record.RELEASE_REPOSITORY, "target": record.RELEASE_TARGET}


def _fields(**changes: Any) -> dict[str, object]:
    return {
        **record.new_header(id=uuid7(), wg=uuid7(), epoch=1, author=uuid7(), ts=TS),
        **changes,
    }


def _sealed(plaintext: bytes, key: bytes = WK) -> dict[str, object]:
    return record.seal_target(key, _fields(), plaintext, AUTHOR)


def _refused(work: Any, code: str) -> None:
    with pytest.raises(CryptoError) as refused:
        work()
    assert refused.value.code == code


def test_a_sealed_body_opens_and_passes() -> None:
    body = _body()
    sealed = _sealed(json.dumps(body).encode())
    assert record.open_target(WK, sealed, ed25519_public_raw(AUTHOR)) == body
    assert record.verify_target(sealed, ed25519_public_raw(AUTHOR))["alg"] == record.ALG


def test_the_release_mark_opens_for_the_one_release_target() -> None:
    body = _body(release=True, **RELEASE)
    assert record.open_target(WK, _sealed(json.dumps(body).encode()), ed25519_public_raw(AUTHOR)) == body


@pytest.mark.parametrize("plaintext", [b"{", b"\xff\xfe", b"[" * 4000, b"null"])
def test_a_plaintext_that_is_no_json_object_is_refused(plaintext: bytes) -> None:
    sealed = _sealed(plaintext)
    _refused(lambda: record.open_target(WK, sealed, ed25519_public_raw(AUTHOR)), "header_invalid")


def test_another_key_signature_or_header_is_refused() -> None:
    sealed = _sealed(json.dumps(_body()).encode())
    public = ed25519_public_raw(AUTHOR)
    _refused(lambda: record.open_target(bytes(32), sealed, public), "decrypt_failed")
    other = ed25519_public_raw(Ed25519PrivateKey.generate())
    _refused(lambda: record.open_target(WK, sealed, other), "signature_invalid")
    header = cast(dict[str, object], sealed["header"])
    moved = {**sealed, "header": {**header, "epoch": 2}}
    _refused(lambda: record.open_target(WK, moved, public), "signature_invalid")
    extra = {**sealed, "header": {**header, "kind": "x"}}
    _refused(lambda: record.open_target(WK, extra, public), "header_invalid")
    _refused(lambda: record.open_target(WK, {**sealed, "extra": 1}, public), "header_invalid")
    _refused(lambda: record.new_header(id=uuid7(), wg=uuid7(), epoch=0, author=uuid7(), ts=TS), "header_invalid")
    _refused(lambda: signed.check_fields(record.FORMAT, _fields(v=2)), "header_invalid")
    _refused(lambda: record.target_key(bytes(31), bytes(32)), "header_invalid")


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("x", id="no-object"),
        pytest.param(["label"], id="list"),
        pytest.param(_body(label=_DROP), id="missing-label"),
        pytest.param(_body(reader_sk=_DROP), id="missing-reader"),
        pytest.param(_body(extra="x"), id="extra-key"),
        pytest.param(_body(label=""), id="label-empty"),
        pytest.param(_body(label="x" * (record.MAX_LABEL + 1)), id="label-too-long"),
        pytest.param(_body(label="a\nb"), id="label-not-printable"),
        pytest.param(_body(label=5), id="label-not-text"),
        pytest.param(_body(environment="stg"), id="environment"),
        pytest.param(_body(branch="develop"), id="branch"),
        pytest.param(_body(repository="DFXswiss"), id="repository-form"),
        pytest.param(_body(repository=7), id="repository-not-text"),
        pytest.param(_body(target="Prd-Host"), id="target-form"),
        pytest.param(_body(target=None), id="target-not-text"),
        pytest.param(_body(reader_sk=b64u_encode(bytes(31))), id="reader-31-bytes"),
        pytest.param(_body(reader_sk=b64u_encode(bytes(33))), id="reader-33-bytes"),
        pytest.param(_body(reader_sk="not base64url!"), id="reader-not-b64u"),
        pytest.param(_body(reader_sk=32), id="reader-not-text"),
        pytest.param(_body(release=True), id="release-other-target"),
        pytest.param(_body(release=True, repository=record.RELEASE_REPOSITORY), id="release-wrong-target"),
        pytest.param(_body(release=True, target=record.RELEASE_TARGET), id="release-wrong-repository"),
        pytest.param(_body(release=False, **RELEASE), id="release-false"),
        pytest.param(_body(release="true", **RELEASE), id="release-text"),
        pytest.param(_body(release=1, **RELEASE), id="release-one"),
    ],
)
def test_check_body_refuses(body: object) -> None:
    _refused(lambda: record.check_body(body), "header_invalid")


def test_check_body_accepts_the_bounds() -> None:
    assert record.check_body(_body(label="x"))["label"] == "x"
    assert record.check_body(_body(label="x" * record.MAX_LABEL))["label"] == "x" * record.MAX_LABEL
    assert "release" not in record.check_body(_body(**RELEASE))
