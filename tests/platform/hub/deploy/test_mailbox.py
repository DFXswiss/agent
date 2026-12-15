"""U-HUB-deploy (mailbox): the wire format of ADR-849 section 3 - sealed entries, the device's SSHSIG texts and the
device request authentication - checked against the shared vectors and, for every device signature, against the
system's `ssh-keygen -Y verify` and `-Y sign` (skipped only where `ssh-keygen` is missing)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from agent_hub.crypto.encoding import b64u_decode, canonical
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.keys import ed25519_private, x25519_private
from agent_hub.deploy import mailbox, sshsig, vectors

ROOT = Path(__file__).resolve().parents[4]
VECTORS = json.loads((ROOT / "contracts/vectors/deploy-mailbox.json").read_text(encoding="utf-8"))
SSH_KEYGEN = shutil.which("ssh-keygen")
needs_ssh_keygen = pytest.mark.skipif(SSH_KEYGEN is None, reason="ssh-keygen is not installed")


def _b(value: str) -> bytes:
    return b64u_decode(value)


def _keygen_verify(tmp_path: Path, key_line: str, namespace: str, armored: str, message: bytes) -> str:
    allowed = tmp_path / "allowed_signers"
    allowed.write_text(f'device namespaces="{namespace}" {key_line}\n', encoding="ascii")
    sig = tmp_path / "message.sig"
    sig.write_text(armored, encoding="ascii")
    result = subprocess.run(
        [str(SSH_KEYGEN), "-Y", "verify", "-f", str(allowed), "-I", "device", "-n", namespace, "-s", str(sig)],
        input=message,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr.decode()
    return result.stdout.decode()


def test_the_vectors_file_is_what_the_section_builds() -> None:
    built = json.loads(json.dumps(vectors.build_deploy_mailbox(), sort_keys=True))
    assert built == VECTORS


@pytest.mark.parametrize("vector", VECTORS["invalid"], ids=lambda v: v["name"])
def test_every_negative_vector_fails_with_its_code(vector: dict[str, Any]) -> None:
    with pytest.raises(CryptoError) as refused:
        vectors.OPS[vector["op"]](vector["args"])
    assert refused.value.code == vector["error"]


@pytest.mark.parametrize("kind", ["proposal", "signature", "status"])
def test_every_entry_passes_the_hub_and_opens_for_each_recipient(kind: str) -> None:
    case = VECTORS["entries"][kind]
    header, boxes = mailbox.check_entry(case["entry"], kind=kind, target=VECTORS["target"])
    assert set(boxes) == set(mailbox.RECIPIENTS[kind])
    assert canonical(header).decode("ascii") == case["header_canonical"]
    keys = {"reader": VECTORS["keys"]["reader_kem_sk"], "device": VECTORS["keys"]["device_kem_sk"]}
    for recipient in boxes:
        _, body = mailbox.open_entry(case["entry"], recipient, x25519_private(_b(keys[recipient])))
        assert json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False) == case["body_json"]
        assert _b(case["boxes"][recipient]["info"]) == mailbox.box_info(recipient, header)


def test_the_device_bodies_verify_with_the_device_key() -> None:
    reader = x25519_private(_b(VECTORS["keys"]["reader_kem_sk"]))
    device = _b(VECTORS["keys"]["device_sig_pk"])
    for kind, text in (("proposal", VECTORS["request_text"]), ("status", VECTORS["status_text"])):
        header, body = mailbox.open_entry(VECTORS["entries"][kind]["entry"], "reader", reader)
        assert mailbox.verify_device_body(header, body, device) == text


def test_the_signature_entry_names_the_key_inside_its_signature() -> None:
    case = VECTORS["entries"]["signature"]
    meta = case["entry"]["header"]["meta"]
    assert meta["fingerprint"] == sshsig.key_fingerprint_of(VECTORS["approval_sig"])
    assert meta["request"] == mailbox.request_id(VECTORS["request_text"])


def test_both_device_requests_verify() -> None:
    for request in VECTORS["requests"].values():
        mailbox.verify_device_request(
            method=request["method"],
            path=request["path"],
            target=request["target"],
            time=request["time"],
            nonce=request["nonce"],
            body=request["body"].encode("utf-8"),
            signature=request["signature"],
            device_sig_raw=_b(VECTORS["keys"]["device_sig_pk"]),
        )
        assert request["signature"] == sshsig.header_value(request["signature_armored"])


@needs_ssh_keygen
@pytest.mark.parametrize(
    ("name", "namespace", "text_key"),
    [
        ("proposal", sshsig.NS_PROPOSAL, "request_text"),
        ("status", sshsig.NS_STATUS, "status_text"),
    ],
)
def test_ssh_keygen_accepts_the_device_texts_of_the_vectors(
    tmp_path: Path, name: str, namespace: str, text_key: str
) -> None:
    out = _keygen_verify(
        tmp_path, VECTORS["keys"]["device_key_line"], namespace, VECTORS["signed"][name],
        VECTORS[text_key].encode("ascii"),
    )
    assert VECTORS["keys"]["device_sig_fingerprint"] in out


@needs_ssh_keygen
@pytest.mark.parametrize("which", ["get", "post"])
def test_ssh_keygen_accepts_the_hub_requests_of_the_vectors(tmp_path: Path, which: str) -> None:
    request = VECTORS["requests"][which]
    _keygen_verify(
        tmp_path, VECTORS["keys"]["device_key_line"], sshsig.NS_HUB, request["signature_armored"],
        request["text"].encode("ascii"),
    )


@needs_ssh_keygen
def test_ssh_keygen_accepts_the_approval_of_the_vectors(tmp_path: Path) -> None:
    _keygen_verify(
        tmp_path, VECTORS["keys"]["approver_key_line"], sshsig.NS_PRD, VECTORS["approval_sig"],
        VECTORS["request_text"].encode("ascii"),
    )


@needs_ssh_keygen
def test_a_request_signed_by_ssh_keygen_verifies_at_the_hub(tmp_path: Path) -> None:
    key = tmp_path / "device"
    subprocess.run([str(SSH_KEYGEN), "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    line = (tmp_path / "device.pub").read_text(encoding="ascii")
    target = VECTORS["target"]
    path = f"/v1/deploy-targets/{target}/status"
    body = b'{"x":1}'
    text = mailbox.device_request_text("PUT", path, target, "2026-12-15T09:00:10Z", "ab" * 16, body)
    message = tmp_path / "request.txt"
    message.write_bytes(text)
    subprocess.run(
        [str(SSH_KEYGEN), "-Y", "sign", "-q", "-f", str(key), "-n", sshsig.NS_HUB, str(message)], check=True
    )
    armored = (tmp_path / "request.txt.sig").read_text(encoding="ascii")
    raw = sshsig.parse_ed25519_key_line(line)
    mailbox.verify_device_request(
        method="PUT", path=path, target=target, time="2026-12-15T09:00:10Z", nonce="ab" * 16, body=body,
        signature=sshsig.header_value(armored), device_sig_raw=raw,
    )
    with pytest.raises(CryptoError) as refused:
        mailbox.verify_device_request(
            method="PUT", path=path, target=target, time="2026-12-15T09:00:10Z", nonce="ab" * 16, body=b"{}",
            signature=sshsig.header_value(armored), device_sig_raw=raw,
        )
    assert refused.value.code == "signature_invalid"
    assert sshsig.key_fingerprint_of(armored) == subprocess.run(
        [str(SSH_KEYGEN), "-l", "-f", str(tmp_path / "device.pub")], capture_output=True, check=True
    ).stdout.decode().split()[1]


def test_the_vector_signer_writes_what_ssh_keygen_writes() -> None:
    key = ed25519_private(_b(VECTORS["keys"]["device_sig_sk"]))
    again = sshsig.sign_ed25519(key, VECTORS["request_text"].encode("ascii"), sshsig.NS_PROPOSAL)
    assert again == VECTORS["signed"]["proposal"]
    assert sshsig.ed25519_key_line(sshsig.parse_ed25519_key_line(VECTORS["keys"]["device_key_line"])) == VECTORS[
        "keys"
    ]["device_key_line"]


def test_a_sealed_entry_refuses_a_body_outside_its_form() -> None:
    case = VECTORS["entries"]["status"]
    header = case["entry"]["header"]
    reader = _b(VECTORS["keys"]["reader_kem_pk"])
    with pytest.raises(CryptoError) as refused:
        mailbox.seal_entry(header, {"sig": VECTORS["signed"]["status"], "v": 1}, {"reader": reader})
    assert refused.value.code == "header_invalid"
    with pytest.raises(CryptoError) as refused:
        mailbox.seal_entry(header, json.loads(case["body_json"]), {"reader": reader, "device": reader})
    assert refused.value.code == "header_invalid"
