"""`agent-platform release request` (ADR-1821, `agent_platform.deploy.release_request`) as its user runs it, through the
tool and its signed requests against the hub double (`fakes/deploy.py`): the workgroup's release target, its newest
proposal sealed to the reader and signed by the device as the hub's reference writes them
(`agent_hub.deploy.mailbox`, `agent_hub.deploy.sshsig`), the text checked strictly as `dfx-agent-release-v1`, and the
hub's state of the approval request as answered. Approving stays the person's gesture and is not offered."""

from __future__ import annotations

import base64
import struct
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_hub.crypto import hpke
from agent_hub.deploy import mailbox, sshsig
from agent_platform import deploy
from agent_runner.crypto.encoding import b64u_decode, b64u_encode, body_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.keys import ed25519_public_raw, x25519_public_raw

from .conftest import Tool
from .fakes.deploy import state_of
from .hubfake import HubFake, Json, User, now_ms_text
from .seeding import default_wg

PULL = 1801
SHA = {"base": "a" * 40, "head": "b" * 40, "tree": "c" * 40}


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def release_text(
    pull: int | str = PULL, *, issued: datetime | None = None, valid: timedelta = timedelta(hours=1), **change: str
) -> str:
    start = issued or datetime.now(UTC) - timedelta(minutes=1)
    values = {
        "repository": "DFXswiss/agent",
        "environment": "prd",
        "target": "agent-core/agent-hub",
        "pull": str(pull),
        "branch": "main",
        "base": SHA["base"],
        "head-branch": "staging",
        "head": SHA["head"],
        "tree": SHA["tree"],
        "artifact": "source",
        "issued": stamp(start),
        "not-after": stamp(start + valid),
        "nonce": "9f1c2a7e5b3d4c6a8e0f1a2b3c4d5e6f",
        **change,
    }
    return "dfx-agent-release-v1\n" + "".join(f"{name} {values[name]}\n" for name in deploy.RELEASE_ORDER)


class Gate:
    """The release target of the user's default workgroup and its device, which proposes into the mailbox."""

    def __init__(self, tool: Tool, hub: HubFake, account: User) -> None:
        self.hub, self.wg = hub, default_wg(hub, account)
        self.sig, kem = Ed25519PrivateKey.generate(), X25519PrivateKey.generate()
        code, added = tool.run(
            "deploy",
            "target-add",
            f"--wg={self.wg}",
            "--label=Release",
            "--repository=DFXswiss/agent",
            "--target=agent-core/agent-hub",
            f"--device-sig={sshsig.ed25519_key_line(ed25519_public_raw(self.sig))}",
            f"--device-kem={b64u_encode(x25519_public_raw(kem))}",
        )
        assert code == 0, added
        self.id = added["target"]["id"]
        self.reader = b64u_decode(added["target"]["reader_kem"], 32)

    def entry(self, entry: Any) -> None:
        state_of(self.hub).entries.setdefault(self.id, []).append(entry)

    def header(self, kind: str, meta: Json, target: str | None = None) -> Json:
        return {
            "v": 1,
            "id": uuid7(),
            "target": target or self.id,
            "kind": kind,
            "ts": now_ms_text(),
            "meta": meta,
            "enc_alg": "HPKE-X25519-A256GCM",
        }

    def propose(self, text: str, *, signer: Ed25519PrivateKey | None = None, **meta: str) -> Json:
        not_after = text.partition("not-after ")[2][:20] or stamp(datetime.now(UTC))
        found = {"request": mailbox.request_id(text), "not_after": not_after, **meta}
        sig = sshsig.sign_ed25519(signer or self.sig, text.encode("ascii"), sshsig.NS_PROPOSAL)
        entry = mailbox.seal_entry(
            self.header("proposal", found), {"v": 1, "text": text, "sig": sig}, {"reader": self.reader}
        )
        self.entry(entry)
        return entry

    def raw(self, header: Json, body: Json, boxes: Json | None = None) -> None:
        """An entry sealed to the reader without the reference's checks (a body only a faulty device writes)."""
        sealed = hpke.seal(self.reader, mailbox.box_info("reader", header), body_json(body))
        self.entry({"header": header, "boxes": boxes or {"reader": b64u_encode(sealed)}})


def request(tool: Tool, gate: Gate, pull: int = PULL) -> Json:
    code, answer = tool.run("release", "request", f"--wg={gate.wg}", f"--pull={pull}")
    assert code == 0, answer
    return answer


def approval(text: str, **change: Any) -> Json:
    return {
        "request_id": mailbox.request_id(text),
        "pull": PULL,
        "approvals": [{"fingerprint": "SHA256:" + "A" * 43, "person_id": uuid7(), "at": now_ms_text()}],
        "count": 1,
        "state": "open",
        "merge_request": None,
        **change,
    }


def test_no_release_target(tool: Tool, hub: HubFake, account: User) -> None:
    code, answer = tool.run("release", "request", f"--wg={default_wg(hub, account)}", f"--pull={PULL}")
    assert (code, answer["target"], answer["proposal"], answer["approval"]) == (0, None, {"kind": "no_target"}, None)
    assert answer["device"] is None
    assert tool.run("release", "request", f"--wg={default_wg(hub, account)}", "--pull=0")[1]["reason"] == "pull"


def test_the_newest_proposal_and_the_hubs_state_as_answered(tool: Tool, hub: HubFake, account: User) -> None:
    gate = Gate(tool, hub, account)
    silent = request(tool, gate)
    assert silent["proposal"] == {"kind": "none", "reason": "no_entries"}
    assert silent["device"] == {"entries": 0, "last_received": None, "cut": False}
    text = release_text()
    gate.propose(text)
    answer = request(tool, gate)
    assert answer["device"]["entries"] == 1
    assert deploy.MS_TIME_RE.fullmatch(answer["device"]["last_received"])
    proposal = answer["proposal"]
    assert (answer["target"], proposal["kind"], proposal["seq"], proposal["expired"]) == (gate.id, "found", 1, False)
    assert proposal["request_id"] == mailbox.request_id(text)
    assert (proposal["base"], proposal["head"], proposal["tree"]) == (SHA["base"], SHA["head"], SHA["tree"])
    assert proposal["lines"][3] == ["pull", str(PULL)]
    assert answer["approval"] is None
    assert [query for name, query in state_of(hub).queries if name == "approvals"][-1] == {
        "repo": "DFXswiss/agent",
        "number": str(PULL),
    }
    void = approval(text, state="void", count=0, reason="key_retired")
    state_of(hub).approvals[(gate.wg, PULL)] = [approval(release_text(nonce="0" * 32)), void]
    shown = request(tool, gate)["approval"]
    assert (shown["state"], shown["count"], shown["reason"]) == ("void", 0, "key_retired")
    assert len(shown["approvals"]) == 1
    tool.run("deploy", "target-retire", f"--wg={gate.wg}", f"--id={gate.id}")
    assert request(tool, gate)["proposal"] == {"kind": "no_target"}


def test_a_newer_entry_decides(tool: Tool, hub: HubFake, account: User) -> None:
    gate = Gate(tool, hub, account)
    gate.propose(release_text())
    gate.propose(release_text(PULL + 1))
    assert request(tool, gate)["proposal"] == {"kind": "none", "reason": "other_pull", "pull": PULL + 1}
    assert request(tool, gate, PULL + 1)["proposal"]["seq"] == 2
    gate.propose("dfx-deploy-approval-v1\nsomething else\n")
    assert request(tool, gate, PULL + 1)["proposal"] == {"kind": "none", "reason": "other_text"}
    # entries that do not open or verify, of another kind or malformed are skipped
    gate.propose(release_text(), signer=Ed25519PrivateKey.generate())
    status = sshsig.sign_ed25519(gate.sig, b"ok\n", sshsig.NS_STATUS)
    gate.entry(
        mailbox.seal_entry(
            gate.header("status", {"deployed": ""}), {"v": 1, "text": "ok\n", "sig": status}, {"reader": gate.reader}
        )
    )
    gate.entry({"header": "proposal"})
    gate.entry([])
    text = release_text()
    sig = sshsig.sign_ed25519(gate.sig, text.encode(), sshsig.NS_PROPOSAL)
    meta = {"request": mailbox.request_id(text), "not_after": text.split("not-after ")[1][:20]}
    gate.raw(gate.header("proposal", meta, target=uuid7()), {"v": 1, "text": text, "sig": sig})
    gate.raw(gate.header("proposal", meta), {"v": 1, "text": text, "sig": sig}, boxes={"reader": "", "device": ""})
    gate.raw(gate.header("proposal", {**meta, "request": "x"}), {"v": 1, "text": text, "sig": sig})
    gate.raw(gate.header("proposal", meta), {"v": 1, "text": text, "sig": 7})
    gate.raw(gate.header("proposal", meta), {"v": 1, "text": text[:-1], "sig": sig})
    assert request(tool, gate, PULL + 1)["proposal"] == {"kind": "none", "reason": "other_text"}


def test_only_statuses_and_broken_entries_are_no_proposal(tool: Tool, hub: HubFake, account: User) -> None:
    gate = Gate(tool, hub, account)
    status = sshsig.sign_ed25519(gate.sig, b"ok\n", sshsig.NS_STATUS)
    gate.entry(
        mailbox.seal_entry(
            gate.header("status", {"deployed": ""}), {"v": 1, "text": "ok\n", "sig": status}, {"reader": gate.reader}
        )
    )
    gate.propose(release_text(), signer=Ed25519PrivateKey.generate())
    answer = request(tool, gate)
    assert answer["proposal"] == {"kind": "none", "reason": "no_proposal"}
    assert answer["device"]["entries"] == 2


@pytest.mark.parametrize(
    "case",
    [
        (release_text(repository="DFXswiss/other"), {}, "fixed_value"),
        (release_text(), {"request": "0" * 64}, "meta"),
        (release_text(), {"not_after": "2030-01-01T00:00:00Z"}, "meta"),
        (release_text(issued=datetime.now(UTC) + timedelta(hours=1)), {}, "issued_in_future"),
    ],
)
def test_a_refused_newest_proposal(tool: Tool, hub: HubFake, account: User, case: tuple[str, Json, str]) -> None:
    text, meta, reason = case
    gate = Gate(tool, hub, account)
    gate.propose(text, **meta)
    assert request(tool, gate)["proposal"] == {"kind": "refused", "reason": reason}
    assert request(tool, gate)["approval"] is None


def test_an_expired_proposal_is_still_the_newest(tool: Tool, hub: HubFake, account: User) -> None:
    gate = Gate(tool, hub, account)
    gate.propose(release_text(issued=datetime.now(UTC) - timedelta(hours=3)))
    proposal = request(tool, gate)["proposal"]
    assert (proposal["kind"], proposal["expired"]) == ("found", True)


def test_reads_the_entries_page_by_page_and_marks_a_cut(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = Gate(tool, hub, account)
    for _ in range(3):
        gate.propose(release_text())
    monkeypatch.setattr(deploy, "PAGE", 1)
    state_of(hub).queries.clear()
    assert request(tool, gate)["proposal"]["seq"] == 3
    assert [query["after"] for name, query in state_of(hub).queries if name == "entries"] == ["0", "1", "2"]
    monkeypatch.setattr(deploy, "ENTRY_PAGES", 2)
    answer = request(tool, gate)
    proposal = answer["proposal"]
    assert (proposal["seq"], proposal["cut"]) == (2, True)
    assert (answer["device"]["entries"], answer["device"]["cut"]) == (2, True)


@pytest.mark.parametrize(
    "answer",
    [
        {"entries": [], "more": False},
        {"entries": [], "more": "no", "next": 0},
        {"entries": {}, "more": False, "next": 0},
        {"entries": [], "more": False, "next": 3},
        {"entries": [{"entry": {}, "seq": 1}], "more": False, "next": 1},
        {"entries": [{"entry": {}, "received": "x", "seq": 0}], "more": False, "next": 0},
        {"entries": [{"entry": {}, "received": "x", "seq": True}], "more": False, "next": 1},
        {"entries": [{"entry": {}, "received": 7, "seq": 1}], "more": False, "next": 1},
    ],
)
def test_refuses_malformed_entries(tool: Tool, hub: HubFake, account: User, answer: Json) -> None:
    gate = Gate(tool, hub, account)
    state_of(hub).answers["entries"] = (200, answer)
    code, refused = tool.run("release", "request", f"--wg={gate.wg}", f"--pull={PULL}")
    assert (code != 0, refused["reason"]) == (True, "response_invalid")


@pytest.mark.parametrize(
    "change",
    [
        {"extra": 1},
        {"request_id": "x"},
        {"state": "done"},
        {"approvals": {}},
        {"pull": 0},
        {"count": 2},
        {"count": -1},
        {"count": True},
        {"approvals": [None]},
        {"approvals": [{"fingerprint": "x", "person_id": uuid7(), "at": now_ms_text()}]},
        {"approvals": [{"fingerprint": "SHA256:" + "A" * 43, "person_id": "x", "at": now_ms_text()}]},
        {"approvals": [{"fingerprint": "SHA256:" + "A" * 43, "person_id": uuid7(), "at": "today"}]},
        {"approvals": [{"fingerprint": "SHA256:" + "A" * 43, "person_id": uuid7(), "at": now_ms_text(), "x": 1}]},
        {"approvals": [{"fingerprint": "SHA256:" + "A" * 43, "person_id": uuid7(), "at": now_ms_text()}] * 2},
        {"reason": "Not Valid"},
        {"merge_request": "yes"},
        {"own_act": "merge"},
        {"own_act": None},
    ],
)
def test_refuses_a_malformed_approval_request(tool: Tool, hub: HubFake, account: User, change: Json) -> None:
    gate = Gate(tool, hub, account)
    text = release_text()
    gate.propose(text)
    state_of(hub).approvals[(gate.wg, PULL)] = [approval(text, **change)]
    code, refused = tool.run("release", "request", f"--wg={gate.wg}", f"--pull={PULL}")
    assert (code != 0, refused["reason"]) == (True, "response_invalid")
    state_of(hub).answers["approvals"] = (200, {"requests": {}})
    assert tool.run("release", "request", f"--wg={gate.wg}", f"--pull={PULL}")[1]["reason"] == "response_invalid"


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("dfx-agent-release-v1\n" + "x" * 1100 + "\n", "text"),
        ("dfx-agent-release-v1", "text"),
        ("dfx-agent-release-v1\nrepository DFXswiss/agent\n", "line"),
        (release_text().replace("environment prd", "env prd"), "line"),
        (release_text(environment="stg"), "fixed_value"),
        (release_text(pull="0"), "pull"),
        (release_text(pull="12345678901"), "pull"),
        (release_text(pull="4294967295"), "pull"),
        (release_text(head="A" * 40), "sha"),
        (release_text(head=SHA["base"]), "sha"),
        (
            release_text(issued=datetime(2026, 1, 1, tzinfo=UTC)).replace("issued 2026-01-01", "issued 2026-02-30"),
            "time",
        ),
        (release_text().replace("\nissued ", "\nissued x"), "time"),
        (release_text(valid=timedelta(hours=-1)), "not_after_before_issued"),
        (release_text(valid=timedelta(hours=25)), "too_long"),
        (release_text(nonce="xyz"), "nonce"),
    ],
)
def test_release_text_refusals(text: str, reason: str) -> None:
    with pytest.raises(ValueError, match=f"^{reason}$"):
        deploy.parse_release(text)


def _blob(key: Ed25519PrivateKey, message: bytes, namespace: str, alg: str = "sha512", **part: bytes) -> str:
    """An armored SSHSIG built field by field, so a test can change one of them."""
    data = sshsig.signed_data(message, namespace, alg) if alg in sshsig.HASHES else b""
    raw = key.sign(data)
    fields = {
        "magic": b"SSHSIG" + struct.pack(">I", 1),
        "key": sshsig._string(sshsig.ed25519_key_blob(ed25519_public_raw(key))),
        "space": sshsig._string(namespace.encode()),
        "reserved": sshsig._string(b""),
        "alg": sshsig._string(alg.encode()),
        "sig": sshsig._string(sshsig._string(b"ssh-ed25519") + sshsig._string(raw)),
        "tail": b"",
    }
    fields.update(part)
    return sshsig.armor(b"".join(fields.values()))


def test_device_signature_as_the_reference_checks_it() -> None:
    key, other = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    raw, message, ns = ed25519_public_raw(key), b"text\n", sshsig.NS_PROPOSAL
    deploy.verify_device_signature(sshsig.sign_ed25519(key, message, ns), message, ns, raw)
    deploy.verify_device_signature(_blob(key, message, ns, "sha256"), message, ns, raw)
    for armored, code in (
        ("x" * 20000, "size_exceeded"),
        ("-----BEGIN SSH SIGNATURE-----\n-----END SSH SIGNATURE-----", "header_invalid"),
        ("-----BEGIN SSH SIGNATURE-----\n@@@@\n-----END SSH SIGNATURE-----", "header_invalid"),
        (_blob(key, message, ns, magic=b"SSHSIG" + struct.pack(">I", 2)), "header_invalid"),
        (_blob(key, message, ns, tail=b"x"), "header_invalid"),
        (_blob(key, message, ns, reserved=sshsig._string(b"r")), "header_invalid"),
        (_blob(key, message, ns, alg="md5"), "header_invalid"),
        (_blob(key, message, ns, space=sshsig._string("é".encode())), "header_invalid"),
        (_blob(key, message, ns, sig=b"\x00\x00\x00\x09"), "header_invalid"),
        (sshsig.sign_ed25519(other, message, ns), "signature_invalid"),
        (sshsig.sign_ed25519(key, message, sshsig.NS_STATUS), "signature_invalid"),
        (
            _blob(key, message, ns, sig=sshsig._string(sshsig._string(b"ssh-rsa") + sshsig._string(bytes(64)))),
            "signature_invalid",
        ),
        (_blob(key, b"other\n", ns), "signature_invalid"),
    ):
        with pytest.raises(CryptoError) as refused:
            deploy.verify_device_signature(armored, message, ns, raw)
        assert refused.value.code == code, armored[:80]
    assert deploy.fingerprints(raw, bytes(32), bytes(32))["device_sig"] == sshsig.fingerprint(
        sshsig.ed25519_key_blob(raw)
    )
    assert base64.b64decode(sshsig.header_value(sshsig.sign_ed25519(key, message, ns)))[:6] == b"SSHSIG"
