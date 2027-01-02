"""Copied from tests/platform/hub/deploy/test_approval.py.

The reader's checks of a deploy target's mailbox (`agent_hub.deploy.approval`, ADR-849 sections 3.4 and 7), which the
approval page and `agent-platform deploy pending` / `deploy sign` share: every refusal of an entry and of a request, the
count of distinct keys, a passkey signature, and an Ed25519 signature made by the system's `ssh-keygen -Y sign` that
the module and `ssh-keygen -Y verify` both accept."""

from __future__ import annotations

import secrets
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto.deploy import approval, gate, mailbox, vectors
from agent_runner.crypto.deploysig import sshsig
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.keys import ed25519_public_raw, x25519_public_raw
from tests.platform.runner.crypto.deploy.test_passkey import Authenticator

Json = dict[str, Any]
NOW = datetime(2026, 12, 15, 12, 0, 0)
SSH_KEYGEN = shutil.which("ssh-keygen")
needs_ssh_keygen = pytest.mark.skipif(SSH_KEYGEN is None, reason="ssh-keygen is not installed")


def request_text(**change: str) -> str:
    """The vector's request text issued an hour before `NOW`, valid for 24 hours, with lines changed."""
    values = {
        "issued": gate.format_second(NOW - timedelta(hours=1)),
        "not-after": gate.format_second(NOW + timedelta(hours=23)),
        "nonce": secrets.token_hex(16),
        **change,
    }
    lines = vectors.REQUEST_TEXT.rstrip("\n").split("\n")
    out = []
    for line in lines:
        key = line.split(" ", 1)[0]
        out.append(f"{key} {values[key]}" if key in values else line)
    return "\n".join(out) + "\n"


@dataclass
class Box:
    """A target's device and reader, and the entries of its mailbox as the hub hands them out."""

    sig: Ed25519PrivateKey = field(default_factory=Ed25519PrivateKey.generate)
    kem: X25519PrivateKey = field(default_factory=X25519PrivateKey.generate)
    reader: X25519PrivateKey = field(default_factory=X25519PrivateKey.generate)
    id: str = field(default_factory=uuid7)
    items: list[Any] = field(default_factory=list)

    @property
    def target(self) -> approval.Target:
        return approval.Target(
            id=self.id,
            device_sig_raw=ed25519_public_raw(self.sig),
            reader=self.reader,
            repository="example-org/service",
            environment="prd",
            branch="main",
            target="host-a/api/service",
        )

    def header(self, kind: str, meta: Json, target: str | None = None) -> Json:
        return {
            "enc_alg": mailbox.ENC_ALG,
            "id": uuid7(),
            "kind": kind,
            "meta": meta,
            "target": target or self.id,
            "ts": "2026-12-15T11:00:00.000Z",
            "v": 1,
        }

    def add(self, entry: Json) -> int:
        self.items.append({"entry": entry, "received": "2026-12-15T11:00:00.000Z", "seq": len(self.items) + 1})
        return len(self.items)

    def propose(
        self, text: str, *, signer: Ed25519PrivateKey | None = None, target: str | None = None, **meta: str
    ) -> str:
        found = {"not_after": text.split("not-after ")[1][:20], "request": mailbox.request_id(text), **meta}
        sig = sshsig.sign_ed25519(signer or self.sig, text.encode("ascii"), sshsig.NS_PROPOSAL)
        recipients = {"reader": x25519_public_raw(self.reader)}
        self.add(
            mailbox.seal_entry(self.header("proposal", found, target), {"sig": sig, "text": text, "v": 1}, recipients)
        )
        return mailbox.request_id(text)

    def sign(self, text: str, armored: str, **meta: str) -> None:
        found = {"fingerprint": sshsig.key_fingerprint_of(armored), "request": mailbox.request_id(text), **meta}
        recipients = {"device": x25519_public_raw(self.kem), "reader": x25519_public_raw(self.reader)}
        self.add(mailbox.seal_entry(self.header("signature", found), {"sig": armored, "v": 1}, recipients))

    def status(self, text: str, *, deployed: str = "", signer: Ed25519PrivateKey | None = None) -> None:
        sig = sshsig.sign_ed25519(signer or self.sig, text.encode("ascii"), sshsig.NS_STATUS)
        recipients = {"reader": x25519_public_raw(self.reader)}
        header = self.header("status", {"deployed": deployed})
        self.add(mailbox.seal_entry(header, {"sig": sig, "text": text, "v": 1}, recipients))

    def read(self) -> approval.Mailbox:
        return approval.read(self.items, self.target)


def status_text(request: str = "none", target: str = "host-a/api/service") -> str:
    return f"dfx-deploy-status-v1\ntarget {target}\ntime 2026-12-15T11:30:00Z\ndeployed none\nrequest {request}\n"


def approver_sig(text: str, key: Ed25519PrivateKey | None = None, namespace: str = sshsig.NS_PRD) -> str:
    return sshsig.sign_ed25519(key or Ed25519PrivateKey.generate(), text.encode("ascii"), namespace)


def refused(call: Callable[[], object]) -> str:
    with pytest.raises(approval.Refused) as error:
        call()
    return str(error.value.code)


def test_the_key_of_an_agent_counts_only_for_an_agent_the_readers_log_proves() -> None:
    """ADR-5312 section 9: the reader decides by its own verified log what the own key of an agent is worth. The key of
    an agent the log proves counts, the key of any other agent is `agent_unproven` and adds nothing, and a key that is
    no agent's counts as before. Red on the old state: every Ed25519 signature that verified was counted."""
    box = Box()
    text = request_text()
    rid = box.propose(text)
    proven, unproven, person = (Ed25519PrivateKey.generate() for _ in range(3))
    for key in (proven, unproven, person):
        box.sign(text, approver_sig(text, key))
    standing = {ed25519_public_raw(proven): True, ed25519_public_raw(unproven): False}
    asked: list[bytes] = []

    def agents(raw: bytes) -> bool | None:
        asked.append(raw)
        return standing.get(raw)

    read = approval.read(box.items, box.target, agents)
    prints = [sshsig.fingerprint(sshsig.ed25519_key_blob(ed25519_public_raw(key))) for key in (proven, person)]
    assert approval.state_of(read, rid, NOW).fingerprints == tuple(prints)
    assert [(found.kind, found.request_id, found.code) for found in read.refused] == [
        ("signature", rid, "agent_unproven")
    ]
    assert asked == [ed25519_public_raw(key) for key in (proven, unproven, person)]
    # a signature that does not verify is refused for that, before the log is asked
    asked.clear()
    other = approver_sig(request_text(), unproven)
    assert refused(lambda: approval.verify_approval(other, text, agents)) == "signature_invalid"
    assert asked == []
    # without a log of its own the reader counts as before (the approval page of a person's browser)
    assert len(approval.state_of(box.read(), rid, NOW).fingerprints) == 3


def test_a_log_the_reader_could_not_read_is_named_as_that_and_never_as_the_agents_fault() -> None:
    """A reader whose hub did not answer cannot tell what the key of an agent is worth: the signature is not counted,
    and its refusal names the missing log (`log_unavailable`), not the agent (`agent_unproven`)."""
    box = Box()
    text = request_text()
    rid = box.propose(text)
    agent, person = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    for key in (agent, person):
        box.sign(text, approver_sig(text, key))

    def agents(raw: bytes) -> bool | None:
        if raw == ed25519_public_raw(agent):
            raise approval.Refused("log_unavailable")
        return None

    read = approval.read(box.items, box.target, agents)
    counted = sshsig.fingerprint(sshsig.ed25519_key_blob(ed25519_public_raw(person)))
    assert approval.state_of(read, rid, NOW).fingerprints == (counted,)
    assert [(found.kind, found.request_id, found.code) for found in read.refused] == [
        ("signature", rid, "log_unavailable")
    ]


def test_an_open_request_counts_distinct_keys() -> None:
    box = Box()
    text = request_text()
    rid = box.propose(text)
    state = approval.state_of(box.read(), rid, NOW)
    assert (state.refusal, state.fingerprints, state.request.text) == (None, (), text)
    first, second = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    box.sign(text, approver_sig(text, first))
    box.sign(text, approver_sig(text, first))
    box.sign(text, approver_sig(text, second))
    state = approval.state_of(box.read(), rid, NOW)
    assert len(state.fingerprints) == 2
    assert state.fingerprints[0] == sshsig.fingerprint(sshsig.ed25519_key_blob(ed25519_public_raw(first)))
    assert [found.request.request_id for found in approval.open_requests(box.read(), NOW)] == [rid]
    approval.check_signable(state, "SHA256:" + "A" * 43)
    assert refused(lambda: approval.check_signable(state, state.fingerprints[1])) == "key_signed"
    assert approval.compare_url(state.request) == (
        "https://github.com/example-org/service/compare/"
        "fedcba9876543210fedcba9876543210fedcba98...0123456789abcdef0123456789abcdef01234567"
    )


def test_a_passkey_signature_counts() -> None:
    box = Box()
    text = request_text()
    rid = box.propose(text)
    authenticator = Authenticator()
    armored = authenticator.approve(text.encode("ascii"))
    box.sign(text, armored)
    state = approval.state_of(box.read(), rid, NOW)
    assert state.fingerprints == (sshsig.fingerprint(sshsig.sk_key_blob(authenticator.point, approval.RP_ID)),)
    assert approval.verify_approval(armored, text) == state.fingerprints[0]
    assert refused(lambda: approval.verify_approval(armored, request_text())) == "signature_invalid"


@pytest.mark.parametrize(
    ("make", "code"),
    [
        (lambda box, text: box.propose(text, signer=Ed25519PrivateKey.generate()), "proposal_signature_invalid"),
        (lambda box, text: box.propose(text.replace("artifact source", "artifact nothing")), "request_invalid"),
        (lambda box, text: box.propose(text.replace("example-org/service", "example-org/other")), "target_mismatch"),
        (lambda box, text: box.propose(text.replace("host-a/api/service", "host-b/api/service")), "target_mismatch"),
        (lambda box, text: box.propose(text, not_after="2026-12-16T00:00:00Z"), "entry_invalid"),
    ],
)
def test_a_proposal_the_reader_refuses(make: Any, code: str) -> None:
    box = Box()
    text = request_text()
    make(box, text)
    found = box.read()
    assert (found.proposals, [r.code for r in found.refused]) == ((), [code])
    rid = found.refused[0].request_id
    assert refused(lambda: approval.state_of(found, rid, NOW)) == code


def test_the_gates_message_comes_with_request_invalid() -> None:
    box = Box()
    rid = box.propose(request_text().replace("rollback no", "rollback maybe"))
    with pytest.raises(approval.Refused) as error:
        approval.state_of(box.read(), rid, NOW)
    assert (error.value.code, error.value.detail) == ("request_invalid", "rollback is neither no nor yes")


def test_entries_that_do_not_open() -> None:
    box = Box()
    text = request_text()
    box.propose(text, target=uuid7())
    other = Box(reader=X25519PrivateKey.generate())
    other.propose(text)
    box.items.append({**other.items[0], "seq": 2})
    box.items.extend([{"entry": {}, "seq": 3}, {"entry": {}, "seq": True}, "x"])
    found = box.read()
    assert found.proposals == ()
    assert [r.code for r in found.refused] == ["entry_invalid"] * 5
    assert refused(lambda: approval.state_of(found, mailbox.request_id(text), NOW)) == "request_unknown"


def test_signatures_the_reader_refuses() -> None:
    box = Box()
    text = request_text()
    rid = box.propose(text)
    other = request_text()
    box.sign(other, approver_sig(other))
    box.sign(text, approver_sig(text, namespace="dfx-deploy-dev"))
    box.sign(text, approver_sig(text), fingerprint="SHA256:" + "A" * 43)
    box.sign(text, approver_sig(request_text()))
    found = box.read()
    assert [(r.kind, r.code) for r in found.refused] == [
        ("signature", "proposal_unknown"),
        ("signature", "namespace_invalid"),
        ("signature", "fingerprint_mismatch"),
        ("signature", "signature_invalid"),
    ]
    assert approval.state_of(found, rid, NOW).fingerprints == ()


def test_a_key_type_the_platform_does_not_verify() -> None:
    text = request_text()
    blob = sshsig.blob_of_armored(approver_sig(text))
    other = blob.replace(b"\x00\x00\x00\x0bssh-ed25519", b"\x00\x00\x00\x0bssh-unknown", 1)
    assert refused(lambda: approval.verify_approval(sshsig.armor(other), text)) == "key_type_unsupported"
    assert refused(lambda: approval.verify_approval("nothing", text)) == "entry_invalid"


def test_expired_superseded_deployed_and_out_of_time() -> None:
    box = Box()
    text = request_text()
    rid = box.propose(text)
    assert approval.state_of(box.read(), rid, NOW + timedelta(hours=24)).refusal == "request_expired"
    future = request_text(issued=gate.format_second(NOW + timedelta(hours=1)))
    later = Box(sig=box.sig, reader=box.reader, id=box.id)
    late = later.propose(future)
    state = approval.state_of(later.read(), late, NOW)
    assert (state.refusal, state.detail) == ("request_invalid", "issued lies in the future")
    newer = request_text()
    box.propose(newer)
    assert approval.state_of(box.read(), rid, NOW).refusal == "request_superseded"
    assert [found.request.request_id for found in approval.open_requests(box.read(), NOW)] == [
        mailbox.request_id(newer)
    ]
    box.status(status_text(mailbox.request_id(newer)))
    assert approval.state_of(box.read(), mailbox.request_id(newer), NOW).refusal == "request_deployed"
    assert approval.open_requests(box.read(), NOW) == []
    third = Box(sig=box.sig, reader=box.reader, id=box.id)
    rid3 = third.propose(request_text())
    # `meta.deployed` of the header is unsigned and informational (section 3.4): it closes nothing
    third.status(status_text(), deployed=rid3)
    assert approval.state_of(third.read(), rid3, NOW).refusal is None


def test_a_text_proposed_again_is_the_newest_proposal() -> None:
    box = Box()
    first, second = request_text(), request_text()
    rid = box.propose(first)
    other = box.propose(second)
    box.propose(first)
    found = box.read()
    assert approval.state_of(found, rid, NOW).refusal is None
    assert approval.state_of(found, other, NOW).refusal == "request_superseded"
    assert [state.request.request_id for state in approval.open_requests(found, NOW)] == [rid]


def test_a_status_the_reader_refuses() -> None:
    box = Box()
    rid = box.propose(request_text())
    box.status(status_text(rid), signer=Ed25519PrivateKey.generate())
    box.status(status_text(rid, target="host-b/api/service"))
    found = box.read()
    assert [r.code for r in found.refused] == ["status_invalid", "status_invalid"]
    assert approval.state_of(found, rid, NOW).refusal is None


def test_a_release_proposal_only_on_the_release_target() -> None:
    text = (
        "dfx-agent-release-v1\nrepository DFXswiss/agent\nenvironment prd\ntarget agent-core/agent-hub\npull 42\n"
        f"branch main\nbase {'a' * 40}\nhead-branch staging\nhead {'b' * 40}\ntree {'c' * 40}\nartifact source\n"
        f"issued {gate.format_second(NOW)}\nnot-after {gate.format_second(NOW + timedelta(hours=1))}\n"
        f"nonce {'d' * 32}\n"
    )
    box = Box()
    rid = box.propose(text)
    assert refused(lambda: approval.state_of(box.read(), rid, NOW)) == "request_invalid"
    release = approval.Target(
        id=box.id,
        device_sig_raw=ed25519_public_raw(box.sig),
        reader=box.reader,
        repository="DFXswiss/agent",
        environment="prd",
        branch="main",
        target="agent-core/agent-hub",
        release=True,
    )
    state = approval.state_of(approval.read(box.items, release), rid, NOW)
    assert approval.compare_url(state.request) == f"https://github.com/DFXswiss/agent/compare/{'a' * 40}...{'b' * 40}"


def test_a_request_without_a_base_links_the_commit() -> None:
    request = gate.parse_request(request_text(base="none"))
    assert approval.compare_url(request).endswith("/commit/0123456789abcdef0123456789abcdef01234567")


def test_a_malformed_key_inside_a_signature() -> None:
    text = request_text()
    blob = sshsig.blob_of_armored(approver_sig(text))
    longer = blob.replace(b"\x00\x00\x00\x20", b"\x00\x00\x00\x21", 1)
    assert refused(lambda: approval.verify_approval(sshsig.armor(longer), text)) == "entry_invalid"
    point = Authenticator().point
    good = sshsig.sk_key_blob(point, approval.RP_ID)
    assert sshsig.parse_sk_key_blob(good) == (point, approval.RP_ID)
    for bad in (
        good.replace(b"nistp256", b"nistp384", 1),
        good + b"\x00",
        sshsig.sk_key_blob(point, approval.RP_ID).replace(b"\x00\x00\x00\x41\x04", b"\x00\x00\x00\x41\x02", 1),
    ):
        with pytest.raises(CryptoError):
            sshsig.parse_sk_key_blob(bad)


def test_a_closed_request_is_not_signable() -> None:
    box = Box()
    rid = box.propose(request_text())
    state = approval.state_of(box.read(), rid, NOW + timedelta(hours=24))
    assert refused(lambda: approval.check_signable(state, "SHA256:" + "A" * 43)) == "request_expired"


def test_refused_codes_are_closed() -> None:
    with pytest.raises(ValueError, match="unknown"):
        approval.Refused("unknown")


@needs_ssh_keygen
def test_ssh_keygen_round_trip(tmp_path: Path) -> None:
    """A signature `ssh-keygen -Y sign` makes counts on the platform, and `ssh-keygen -Y verify` accepts it as the gate
    runs it against an allowed-signers line of the key."""
    assert SSH_KEYGEN is not None
    key = tmp_path / "approver"
    subprocess.run([SSH_KEYGEN, "-q", "-t", "ed25519", "-N", "", "-C", "approver", "-f", str(key)], check=True)
    box = Box()
    text = request_text()
    rid = box.propose(text)
    message = tmp_path / "request.txt"
    message.write_text(text, encoding="ascii")
    subprocess.run([SSH_KEYGEN, "-Y", "sign", "-f", str(key), "-n", sshsig.NS_PRD, str(message)], check=True)
    armored = (tmp_path / "request.txt.sig").read_text(encoding="ascii")
    box.sign(text, armored)
    state = approval.state_of(box.read(), rid, NOW)
    listed = subprocess.run(
        [SSH_KEYGEN, "-l", "-E", "sha256", "-f", str(key)], capture_output=True, text=True, check=False
    )
    assert state.fingerprints == (listed.stdout.split()[1],)
    public = (tmp_path / "approver.pub").read_text(encoding="ascii").split()
    allowed = tmp_path / "allowed_signers"
    allowed.write_text(f'approver namespaces="{sshsig.NS_PRD}" {public[0]} {public[1]}\n', encoding="ascii")
    args = ["-Y", "verify", "-f", str(allowed), "-I", "approver", "-n", sshsig.NS_PRD, "-s", str(message) + ".sig"]
    verified = subprocess.run([SSH_KEYGEN, *args], input=text.encode(), capture_output=True, check=False)
    assert verified.returncode == 0, verified.stderr
    assert state.fingerprints[0] in verified.stdout.decode()
    other = subprocess.run([SSH_KEYGEN, *args], input=request_text().encode(), capture_output=True, check=False)
    assert other.returncode != 0
