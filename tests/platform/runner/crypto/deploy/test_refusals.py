"""Copied from tests/platform/hub/deploy/test_refusals.py.

U-HUB-deploy (refusals): every refusal of `agent_hub.deploy.sshsig` and `agent_hub.deploy.mailbox` that the vector
cases do not reach, each with exactly its code (ADR-849 section 3)."""

from __future__ import annotations

import base64
import struct
from collections.abc import Callable
from typing import Any

import pytest

from agent_runner.crypto.deploy import mailbox, vectors
from agent_runner.crypto.deploysig import sshsig
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.keys import ed25519_private, ed25519_public_raw, x25519_private

CASES = vectors.build_deploy_mailbox()
KEY = ed25519_private(bytes(range(32)))
PUBLIC = ed25519_public_raw(KEY)


def _code(call: Callable[[], object]) -> str:
    with pytest.raises(CryptoError) as refused:
        call()
    return refused.value.code


def _s(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


def _blob(namespace: bytes = b"ns", inner: bytes | None = None, key: bytes | None = None) -> bytes:
    """An SSHSIG blob by hand: the key blob, the namespace, empty reserved, sha512 and the inner signature."""
    key_blob = sshsig.ed25519_key_blob(PUBLIC) if key is None else key
    sig = _s(b"ssh-ed25519") + _s(bytes(64)) if inner is None else inner
    head = sshsig.MAGIC + struct.pack(">I", 1)
    return head + _s(key_blob) + _s(namespace) + _s(b"") + _s(b"sha512") + _s(sig)


def _b(value: str) -> bytes:
    return b64u_decode(value)


@pytest.mark.parametrize(
    "blob",
    [
        sshsig.MAGIC + struct.pack(">I", 1) + b"\x00\x00",
        sshsig.MAGIC + struct.pack(">I", 1) + struct.pack(">I", 16) + b"x",
        _blob(namespace=b"n\x01s"),
        b"NOTSIG" + struct.pack(">I", 1),
        sshsig.MAGIC + struct.pack(">I", 2),
        _blob() + b"\x00",
    ],
    ids=["short_length", "short_data", "namespace_not_ascii", "magic", "version", "trailing_bytes"],
)
def test_a_malformed_blob_is_refused(blob: bytes) -> None:
    assert _code(lambda: sshsig.parse(blob)) == "header_invalid"


def test_the_signed_data_needs_a_namespace_and_a_known_hash() -> None:
    assert _code(lambda: sshsig.signed_data(b"m", "")) == "header_invalid"
    assert _code(lambda: sshsig.signed_data(b"m", "ns", "md5")) == "header_invalid"


def test_a_key_blob_needs_32_bytes() -> None:
    assert _code(lambda: sshsig.ed25519_key_blob(b"short")) == "header_invalid"


@pytest.mark.parametrize("value", ["A", "AB==", "A=B=", "AAAA" * 4097])
def test_a_malformed_signature_header_is_refused(value: str) -> None:
    assert _code(lambda: sshsig.blob_of_header(value)) == "header_invalid"


def test_an_armored_signature_is_bounded_and_needs_its_armor() -> None:
    assert _code(lambda: sshsig.blob_of_armored("x" * 16385)) == "size_exceeded"
    assert _code(lambda: sshsig.blob_of_armored("not armored")) == "header_invalid"


def test_a_key_line_must_be_an_ed25519_line() -> None:
    other = base64.b64encode(_s(b"ssh-rsa") + _s(bytes(32))).decode("ascii")
    assert _code(lambda: sshsig.parse_ed25519_key_line("ssh-rsa AAAA")) == "header_invalid"
    assert _code(lambda: sshsig.parse_ed25519_key_line("ssh-ed25519 " + other)) == "header_invalid"
    assert sshsig.parse_ed25519_key_line(sshsig.ed25519_key_line(PUBLIC) + " comment") == PUBLIC


def test_a_signature_of_another_form_is_refused() -> None:
    wrong_type = _s(b"ssh-rsa") + _s(bytes(64))
    assert _code(lambda: sshsig.verify_ed25519(_blob(inner=wrong_type), b"m", PUBLIC, "ns")) == "signature_invalid"
    assert _code(lambda: sshsig.verify_ed25519(_blob(), b"m", PUBLIC, "other")) == "signature_invalid"


def test_a_sha256_signature_verifies() -> None:
    raw = KEY.sign(sshsig.signed_data(b"m", "ns", "sha256"))
    inner = _s(b"ssh-ed25519") + _s(raw)
    head = sshsig.MAGIC + struct.pack(">I", 1) + _s(sshsig.ed25519_key_blob(PUBLIC)) + _s(b"ns") + _s(b"")
    sshsig.verify_ed25519(head + _s(b"sha256") + _s(inner), b"m", PUBLIC, "ns")


def test_an_impossible_time_is_refused() -> None:
    assert _code(lambda: mailbox.parse_second_time("2026-13-01T00:00:00Z")) == "header_invalid"


def _header(**changes: object) -> dict[str, Any]:
    header: dict[str, Any] = dict(CASES["entries"]["status"]["entry"]["header"])
    header.update(changes)
    return header


def test_a_header_of_an_unknown_kind_or_a_malformed_deployed_is_refused() -> None:
    assert _code(lambda: mailbox.check_header(_header(kind="other"))) == "header_invalid"
    assert _code(lambda: mailbox.check_header(_header(meta={"deployed": "x"}))) == "header_invalid"


def _status_body(**changes: object) -> dict[str, object]:
    body: dict[str, object] = {"sig": CASES["signed"]["status"], "text": CASES["status_text"], "v": 1}
    body.update(changes)
    return body


def test_a_body_outside_its_form_is_not_sealed() -> None:
    reader = {"reader": _b(CASES["keys"]["reader_kem_pk"])}
    header = _header()
    no_line_feed = _status_body(text="no final line feed")
    assert _code(lambda: mailbox.seal_entry(header, _status_body(sig=1), reader)) == "header_invalid"
    assert _code(lambda: mailbox.seal_entry(header, no_line_feed, reader)) == "header_invalid"


def test_an_entry_above_the_body_bound_is_not_sealed() -> None:
    reader = {"reader": _b(CASES["keys"]["reader_kem_pk"])}
    big_sig = sshsig.armor(bytes(12000))
    body = _status_body(sig=big_sig, text="\n" * 16384)
    assert _code(lambda: mailbox.seal_entry(_header(), body, reader)) == "size_exceeded"


def test_only_a_recipient_of_the_kind_opens_a_box() -> None:
    entry = CASES["entries"]["proposal"]["entry"]
    device = x25519_private(_b(CASES["keys"]["device_kem_sk"]))
    assert _code(lambda: mailbox.open_entry(entry, "device", device)) == "header_invalid"


def test_a_signature_entry_has_no_device_body() -> None:
    header = CASES["entries"]["signature"]["entry"]["header"]
    body = {"sig": CASES["signed"]["approval"], "v": 1}
    assert _code(lambda: mailbox.verify_device_body(header, body, PUBLIC)) == "header_invalid"


def test_a_device_request_path_must_start_with_a_slash() -> None:
    def text() -> bytes:
        return mailbox.device_request_text(
            method="GET", path="v1", target=CASES["target"], time="2026-12-15T09:00:10Z", nonce="ab" * 16, body=b""
        )

    assert _code(text) == "header_invalid"


def test_a_negative_case_with_another_outcome_is_not_written() -> None:
    args = {"entry": CASES["entries"]["proposal"]["entry"], "kind": "proposal", "target": CASES["target"]}
    with pytest.raises(RuntimeError, match="no error instead of"):
        vectors.negative("passes", "deploy_check_entry", args, "header_invalid")
    with pytest.raises(RuntimeError, match="instead of decrypt_failed"):
        vectors.negative("other_code", "deploy_check_entry", {**args, "kind": "status"}, "decrypt_failed")
