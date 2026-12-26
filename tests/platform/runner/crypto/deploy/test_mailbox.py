"""Copied from tests/platform/hub/deploy/test_mailbox.py.

U-HUB-deploy (mailbox): the wire format of ADR-849 section 3 - sealed entries, the device's SSHSIG texts and the
device request authentication - checked against the vector cases of `agent_hub.deploy.vectors` and, for every device
signature, against the system's `ssh-keygen -Y verify` and `-Y sign` (skipped only where `ssh-keygen` is missing)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from agent_runner.crypto.deploy import mailbox, vectors
from agent_runner.crypto.deploysig import sshsig
from agent_runner.crypto.encoding import b64u_decode, body_json, canonical
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.keys import ed25519_private, x25519_private

CASES = vectors.build_deploy_mailbox()
SSH_KEYGEN = shutil.which("ssh-keygen")
needs_ssh_keygen = pytest.mark.skipif(SSH_KEYGEN is None, reason="ssh-keygen is not installed")


def _b(value: str) -> bytes:
    return b64u_decode(value)


def _keygen(*args: str, stdin: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    assert SSH_KEYGEN is not None
    return subprocess.run([SSH_KEYGEN, *args], input=stdin, capture_output=True, check=False)


def _keygen_verify(tmp_path: Path, key_line: str, namespace: str, armored: str, message: bytes) -> str:
    allowed = tmp_path / "allowed_signers"
    allowed.write_text(f'device namespaces="{namespace}" {key_line}\n', encoding="ascii")
    sig = tmp_path / "message.sig"
    sig.write_text(armored, encoding="ascii")
    result = _keygen("-Y", "verify", "-f", str(allowed), "-I", "device", "-n", namespace, "-s", str(sig), stdin=message)
    assert result.returncode == 0, result.stderr.decode()
    return result.stdout.decode()


def test_the_cases_are_deterministic() -> None:
    again = vectors.build_deploy_mailbox()
    assert json.dumps(again, sort_keys=True) == json.dumps(CASES, sort_keys=True)


def test_the_vectors_file_is_registered_and_current() -> None:
    """Step 5 of ADR-849 registered the section: `contracts/vectors/deploy-mailbox.json` holds exactly the cases."""
    assert [(section.name, section.build) for section in vectors.SECTIONS] == [
        ("deploy-mailbox", vectors.build_deploy_mailbox)
    ]
    path = Path(__file__).resolve().parents[5] / "contracts" / "vectors" / "deploy-mailbox.json"
    assert json.loads(path.read_text(encoding="utf-8")) == json.loads(json.dumps(CASES))


@pytest.mark.parametrize("case", CASES["invalid"], ids=lambda case: str(case["name"]))
def test_every_negative_case_fails_with_its_code(case: dict[str, Any]) -> None:
    with pytest.raises(CryptoError) as refused:
        vectors.OPS[case["op"]](case["args"])
    assert refused.value.code == case["error"]


@pytest.mark.parametrize("kind", ["proposal", "signature", "status"])
def test_every_entry_passes_the_hub_and_opens_for_each_recipient(kind: str) -> None:
    case = CASES["entries"][kind]
    header, boxes = mailbox.check_entry(case["entry"], kind=kind, target=CASES["target"])
    assert set(boxes) == set(mailbox.RECIPIENTS[kind])
    assert canonical(header).decode("ascii") == case["header_canonical"]
    secret = {"reader": CASES["keys"]["reader_kem_sk"], "device": CASES["keys"]["device_kem_sk"]}
    for recipient in boxes:
        _, body = mailbox.open_entry(case["entry"], recipient, x25519_private(_b(secret[recipient])))
        assert body_json(body).decode("utf-8") == case["body_json"]
        assert _b(case["boxes"][recipient]["info"]) == mailbox.box_info(recipient, header)


def test_the_hub_accepts_a_proposal_within_its_validity() -> None:
    entry = CASES["entries"]["proposal"]["entry"]
    now = mailbox.parse_second_time("2026-12-15T09:00:10Z")
    mailbox.check_entry(entry, kind="proposal", target=CASES["target"], now=now)


def test_the_device_bodies_verify_with_the_device_key() -> None:
    reader = x25519_private(_b(CASES["keys"]["reader_kem_sk"]))
    device = _b(CASES["keys"]["device_sig_pk"])
    for kind, text in (("proposal", CASES["request_text"]), ("status", CASES["status_text"])):
        header, body = mailbox.open_entry(CASES["entries"][kind]["entry"], "reader", reader)
        assert mailbox.verify_device_body(header, body, device) == text


def test_the_signature_entry_names_the_key_inside_its_signature() -> None:
    meta = CASES["entries"]["signature"]["entry"]["header"]["meta"]
    assert meta["fingerprint"] == sshsig.key_fingerprint_of(CASES["signed"]["approval"])
    assert meta["request"] == mailbox.request_id(CASES["request_text"])


def test_both_device_requests_verify() -> None:
    for request in CASES["requests"].values():
        mailbox.verify_device_request(
            method=request["method"],
            path=request["path"],
            target=request["target"],
            time=request["time"],
            nonce=request["nonce"],
            body=request["body"].encode("utf-8"),
            signature=request["signature"],
            device_sig_raw=_b(CASES["keys"]["device_sig_pk"]),
        )
        assert request["signature"] == sshsig.header_value(request["signature_armored"])


def test_the_signer_of_the_cases_is_deterministic_and_reads_its_own_key_line() -> None:
    key = ed25519_private(_b(CASES["keys"]["device_sig_sk"]))
    again = sshsig.sign_ed25519(key, CASES["request_text"].encode("ascii"), sshsig.NS_PROPOSAL)
    assert again == CASES["signed"]["proposal"]
    line = CASES["keys"]["device_key_line"]
    assert sshsig.ed25519_key_line(sshsig.parse_ed25519_key_line(line)) == line


def test_a_sealed_entry_refuses_a_body_or_recipients_outside_its_form() -> None:
    case = CASES["entries"]["status"]
    header = case["entry"]["header"]
    reader = _b(CASES["keys"]["reader_kem_pk"])
    with pytest.raises(CryptoError) as refused:
        mailbox.seal_entry(header, {"sig": CASES["signed"]["status"], "v": 1}, {"reader": reader})
    assert refused.value.code == "header_invalid"
    body = json.loads(case["body_json"])
    with pytest.raises(CryptoError) as refused:
        mailbox.seal_entry(header, body, {"reader": reader, "device": reader})
    assert refused.value.code == "header_invalid"


@needs_ssh_keygen
@pytest.mark.parametrize(
    ("name", "namespace", "text_key"),
    [("proposal", sshsig.NS_PROPOSAL, "request_text"), ("status", sshsig.NS_STATUS, "status_text")],
)
def test_ssh_keygen_accepts_the_device_texts(tmp_path: Path, name: str, namespace: str, text_key: str) -> None:
    keys = CASES["keys"]
    message = CASES[text_key].encode("ascii")
    out = _keygen_verify(tmp_path, keys["device_key_line"], namespace, CASES["signed"][name], message)
    assert keys["device_sig_fingerprint"] in out


@needs_ssh_keygen
@pytest.mark.parametrize("which", ["get", "post"])
def test_ssh_keygen_accepts_the_hub_requests(tmp_path: Path, which: str) -> None:
    request = CASES["requests"][which]
    message = request["text"].encode("ascii")
    line = CASES["keys"]["device_key_line"]
    _keygen_verify(tmp_path, line, sshsig.NS_HUB, request["signature_armored"], message)


@needs_ssh_keygen
def test_ssh_keygen_accepts_the_approval(tmp_path: Path) -> None:
    message = CASES["request_text"].encode("ascii")
    line = CASES["keys"]["approver_key_line"]
    _keygen_verify(tmp_path, line, sshsig.NS_PRD, CASES["signed"]["approval"], message)


@needs_ssh_keygen
def test_a_request_signed_by_ssh_keygen_verifies_at_the_hub(tmp_path: Path) -> None:
    key = tmp_path / "device"
    assert _keygen("-q", "-t", "ed25519", "-N", "", "-f", str(key)).returncode == 0
    pub = tmp_path / "device.pub"
    raw = sshsig.parse_ed25519_key_line(pub.read_text(encoding="ascii"))
    target = CASES["target"]
    path = f"/v1/deploy-targets/{target}/status"
    nonce = "ab" * 16
    signed = {"method": "PUT", "path": path, "target": target, "time": "2026-12-15T09:00:10Z", "nonce": nonce}
    message = tmp_path / "request.txt"
    message.write_bytes(mailbox.device_request_text(**signed, body=b'{"x":1}'))
    assert _keygen("-Y", "sign", "-q", "-f", str(key), "-n", sshsig.NS_HUB, str(message)).returncode == 0
    armored = (tmp_path / "request.txt.sig").read_text(encoding="ascii")
    signature = sshsig.header_value(armored)
    mailbox.verify_device_request(**signed, body=b'{"x":1}', signature=signature, device_sig_raw=raw)
    with pytest.raises(CryptoError) as refused:
        mailbox.verify_device_request(**signed, body=b"{}", signature=signature, device_sig_raw=raw)
    assert refused.value.code == "signature_invalid"
    printed = _keygen("-l", "-f", str(pub)).stdout.decode().split()
    assert sshsig.key_fingerprint_of(armored) == printed[1]
