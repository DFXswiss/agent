"""`agent-platform deploy pending` and `deploy sign` (ADR-849 section 7, `agent_platform.deploy`) as a person runs them,
through the tool and its signed requests against the hub double (`fakes/deploy.py`): a device proposes into the mailbox
as the hub's reference writes it, the tool lists the open requests with the signatures on the platform, refuses every
request the approval page refuses, asks for confirmation on a terminal only, signs with the system's `ssh-keygen` and
stores the signature sealed to the device and the reader; the stored signature verifies with `ssh-keygen -Y verify` as
the gate runs it, and the private key never leaves the computer."""

from __future__ import annotations

import io
import secrets
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_hub.deploy import mailbox, sshsig, vectors
from agent_platform import deploy
from agent_platform.errors import PlatformError
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.keys import ed25519_public_raw, x25519_public_raw

from .conftest import Tool
from .fakes.deploy import state_of
from .hubfake import HubFake, Json, Request, User, now_ms_text
from .seeding import default_wg
from .test_release_request import Gate, release_text

SSH_KEYGEN = shutil.which("ssh-keygen")
pytestmark = pytest.mark.skipif(SSH_KEYGEN is None, reason="ssh-keygen is not installed")


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def request_text(*, issued: datetime | None = None, hours: int = 24, **change: str) -> str:
    start = issued or datetime.now(UTC) - timedelta(minutes=1)
    values = {
        "issued": stamp(start),
        "not-after": stamp(start + timedelta(hours=hours)),
        "nonce": secrets.token_hex(16),
    }
    values.update(change)
    lines = []
    for line in vectors.REQUEST_TEXT.rstrip("\n").split("\n"):
        key = line.split(" ", 1)[0]
        lines.append(f"{key} {values[key]}" if key in values else line)
    return "\n".join(lines) + "\n"


class Device:
    """A deploy target of the user's default workgroup and its receiving device, which proposes into the mailbox."""

    def __init__(
        self, tool: Tool, hub: HubFake, account: User, label: str = "Service", sig: Ed25519PrivateKey | None = None
    ) -> None:
        self.hub, self.wg = hub, default_wg(hub, account)
        self.sig, self.kem = sig or Ed25519PrivateKey.generate(), X25519PrivateKey.generate()
        code, added = tool.run(
            "deploy",
            "target-add",
            f"--wg={self.wg}",
            f"--label={label}",
            "--repository=example-org/service",
            "--target=host-a/api/service",
            f"--device-sig={sshsig.ed25519_key_line(ed25519_public_raw(self.sig))}",
            f"--device-kem={b64u_encode(x25519_public_raw(self.kem))}",
        )
        assert code == 0, added
        self.id = added["target"]["id"]
        self.reader = b64u_decode(added["target"]["reader_kem"], 32)

    @property
    def entries(self) -> list[Json]:
        return state_of(self.hub).entries.setdefault(self.id, [])

    def header(self, kind: str, meta: Json) -> Json:
        return {
            "enc_alg": "HPKE-X25519-A256GCM",
            "id": uuid7(),
            "kind": kind,
            "meta": meta,
            "target": self.id,
            "ts": now_ms_text(),
            "v": 1,
        }

    def propose(self, text: str, *, signer: Ed25519PrivateKey | None = None) -> str:
        meta = {"not_after": text.split("not-after ")[1][:20], "request": mailbox.request_id(text)}
        sig = sshsig.sign_ed25519(signer or self.sig, text.encode("ascii"), sshsig.NS_PROPOSAL)
        body = {"sig": sig, "text": text, "v": 1}
        self.entries.append(mailbox.seal_entry(self.header("proposal", meta), body, {"reader": self.reader}))
        return mailbox.request_id(text)

    def signature(self, text: str, key: Ed25519PrivateKey | None = None) -> Json:
        armored = sshsig.sign_ed25519(key or Ed25519PrivateKey.generate(), text.encode("ascii"), sshsig.NS_PRD)
        meta = {"fingerprint": sshsig.key_fingerprint_of(armored), "request": mailbox.request_id(text)}
        recipients = {"device": x25519_public_raw(self.kem), "reader": self.reader}
        return mailbox.seal_entry(self.header("signature", meta), {"sig": armored, "v": 1}, recipients)

    def sign(self, text: str, key: Ed25519PrivateKey | None = None) -> None:
        self.entries.append(self.signature(text, key))

    def deployed(self, request_id: str) -> None:
        text = f"dfx-deploy-status-v1\ntarget host-a/api/service\ntime {stamp(datetime.now(UTC))}\ndeployed none\n"
        text += f"request {request_id}\n"
        sig = sshsig.sign_ed25519(self.sig, text.encode("ascii"), sshsig.NS_STATUS)
        header = self.header("status", {"deployed": request_id})
        self.entries.append(mailbox.seal_entry(header, {"sig": sig, "text": text, "v": 1}, {"reader": self.reader}))

    def device_body(self, entry: Json) -> Json:
        """The box of a signature entry addressed to the device, opened as the device opens it."""
        return mailbox.open_entry(entry, "device", self.kem)[1]


def make_key(tmp_path: Path, kind: str = "ed25519", name: str = "approver") -> Path:
    assert SSH_KEYGEN is not None
    key = tmp_path / name
    subprocess.run([SSH_KEYGEN, "-q", "-t", kind, "-N", "", "-C", name, "-f", str(key)], check=True)
    return key


def fingerprint_of(key: Path) -> str:
    assert SSH_KEYGEN is not None
    listed = subprocess.run(
        [SSH_KEYGEN, "-l", "-E", "sha256", "-f", str(key)], capture_output=True, text=True, check=True
    )
    return listed.stdout.split()[1]


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """A person answers on a terminal: the suite's stdin is a string that says it is a terminal, so the command's own
    `terminal()` check runs and allows it."""

    class Terminal(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr(io, "StringIO", Terminal)


def sign(tool: Tool, request_id: str, key: Path, answer: str = "yes\n") -> tuple[int, Json]:
    return tool.run("deploy", "sign", request_id, f"--key={key}", stdin=answer)


def pending(tool: Tool) -> list[Json]:
    code, answer = tool.run("deploy", "pending")
    assert code == 0, answer
    assert (answer["cut"], answer["targets_cut"], answer["unreadable"]) == ([], [], [])
    return list(answer["requests"])


def test_pending_lists_the_open_requests_with_their_signatures(tool: Tool, hub: HubFake, account: User) -> None:
    device = Device(tool, hub, account)
    assert pending(tool) == []
    old = request_text()
    device.propose(old)
    text = request_text()
    rid = device.propose(text)
    key = Ed25519PrivateKey.generate()
    device.sign(text, key)
    device.sign(text, key)
    listed = pending(tool)
    assert len(listed) == 1
    shown = listed[0]
    assert (shown["target"], shown["label"], shown["wg"]) == (device.id, "Service", device.wg)
    assert (shown["repository"], shown["request_id"]) == ("example-org/service", rid)
    assert shown["commit"] == "0123456789abcdef0123456789abcdef01234567"
    assert shown["base"] == "fedcba9876543210fedcba9876543210fedcba98"
    assert shown["not_after"] == text.split("not-after ")[1][:20]
    assert (shown["signatures"], shown["required"]) == (1, 2)
    assert shown["fingerprints"] == [sshsig.fingerprint(sshsig.ed25519_key_blob(ed25519_public_raw(key)))]
    assert shown["compare"].startswith("https://github.com/example-org/service/compare/")
    assert tool.run("deploy", "pending", f"--wg={device.wg}")[1]["requests"] == listed
    device.deployed(rid)
    assert pending(tool) == []
    other = Device(tool, hub, account, label="Other")
    other.propose(request_text())
    assert [item["label"] for item in pending(tool)] == ["Other"]
    tool.run("deploy", "target-retire", f"--wg={other.wg}", f"--id={other.id}")
    assert pending(tool) == []


@pytest.mark.usefixtures("terminal")
def test_sign_round_trip_with_ssh_keygen(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    device = Device(tool, hub, account)
    text = request_text()
    rid = device.propose(text)
    key = make_key(tmp_path)
    code, signed = sign(tool, rid, key)
    assert code == 0, signed
    assert (signed["stored"], signed["seq"], signed["request_id"], signed["target"]) == (True, 2, rid, device.id)
    assert (signed["fingerprint"], signed["signatures"], signed["required"]) == (fingerprint_of(key), 1, 2)
    stored = device.entries[-1]
    assert stored["header"]["meta"] == {"fingerprint": fingerprint_of(key), "request": rid}
    armored = str(device.device_body(stored)["sig"])
    # the gate's check: `ssh-keygen -Y verify` against an allowed-signers line of the key, over exactly the text
    public = key.with_suffix(".pub").read_text(encoding="ascii").split()
    allowed = tmp_path / "allowed_signers"
    allowed.write_text(f'approver namespaces="{sshsig.NS_PRD}" {public[0]} {public[1]}\n', encoding="ascii")
    sig = tmp_path / "stored.sig"
    sig.write_text(armored, encoding="ascii")
    assert SSH_KEYGEN is not None
    args = [SSH_KEYGEN, "-Y", "verify", "-f", str(allowed), "-I", "approver", "-n", sshsig.NS_PRD, "-s", str(sig)]
    verified = subprocess.run(args, input=text.encode(), capture_output=True, check=False)
    assert verified.returncode == 0, verified.stderr
    assert fingerprint_of(key) in verified.stdout.decode()
    assert subprocess.run(args, input=request_text().encode(), capture_output=True, check=False).returncode != 0
    # only the sealed signature left the computer: no request body carries the private key or the request text
    private = "".join(key.read_text(encoding="ascii").splitlines()[1:-1])
    sent = b"".join(hub.bodies)
    assert private[:40].encode() not in sent
    assert text.encode() not in sent
    assert pending(tool)[0]["signatures"] == 1
    code, again = sign(tool, rid, key)
    assert (code, again["error"], again["reason"]) == (1, "deploy_refused", "key_signed")
    second = make_key(tmp_path, name="second")
    code, signed = sign(tool, rid, second)
    assert (code, signed["signatures"]) == (0, 2)
    assert pending(tool)[0]["signatures"] == 2


@pytest.mark.usefixtures("terminal")
def test_sign_asks_and_shows_the_text(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    device = Device(tool, hub, account)
    text = request_text()
    rid = device.propose(text)
    key = make_key(tmp_path)
    for answer in ("no\n", "", "yess\n"):
        code, refused = sign(tool, rid, key, answer)
        assert (code, refused["error"], refused["reason"]) == (1, "deploy_refused", "not_confirmed")
    shown = capsys.readouterr().err
    assert "PRODUCTION" in shown
    for line in text.rstrip("\n").split("\n"):
        assert line in shown
    assert "compare https://github.com/example-org/service/compare/" in shown
    assert f"sign with {fingerprint_of(key)}" in shown
    assert "signatures on the platform: 0 of 2" in shown
    assert [name for name, _body in state_of(hub).bodies if name == "signature"] == []
    assert sign(tool, rid, key, "Yes\n")[0] == 0


def test_sign_needs_a_terminal(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    device = Device(tool, hub, account)
    rid = device.propose(request_text())
    code, refused = sign(tool, rid, make_key(tmp_path))
    assert (code, refused["error"], refused["reason"]) == (1, "deploy_refused", "no_terminal")
    assert [name for name, _body in state_of(hub).bodies if name == "signature"] == []


def test_the_signatures_route_of_the_hub_double_refuses_as_the_hub(tool: Tool, hub: HubFake, account: User) -> None:
    """The double's `POST /v1/deploy-targets/{id}/signatures` answers each refusal of the hub's route: an unknown
    target and a retired one `404 not_found`, an entry the hub's own check refuses `400 header_invalid`, the same entry
    again its first `seq` with `200`, and another entry under a stored entry ID `409 event_conflict`."""
    device = Device(tool, hub, account)
    text = request_text()
    device.propose(text)
    route = next(found for method, path, found in hub.routes if method == "POST" and path.endswith("/signatures"))

    def post(target: str, body: Json) -> tuple[int, Any]:
        request = Request("POST", f"/v1/deploy-targets/{target}/signatures", {}, account.id, None, b"")
        return route(request, body, target=target)

    entry = device.signature(text)
    assert post(uuid7(), entry) == (404, {"error": "not_found"})
    wrong_kind = {**entry, "header": {**entry["header"], "kind": "status"}}
    assert post(device.id, wrong_kind) == (400, {"error": "header_invalid"})
    assert post(device.id, {"header": entry["header"]}) == (400, {"error": "header_invalid"})
    assert post(device.id, entry) == (201, {"seq": 2})
    assert post(device.id, entry) == (200, {"seq": 2})
    other = device.signature(text)
    assert post(device.id, {**other, "header": {**other["header"], "id": entry["header"]["id"]}}) == (
        409,
        {"error": "event_conflict"},
    )
    assert len(device.entries) == 2
    tool.run("deploy", "target-retire", f"--wg={device.wg}", f"--id={device.id}")
    assert post(device.id, device.signature(text)) == (404, {"error": "not_found"})
    assert len(device.entries) == 2


def _bad_signer(device: Device) -> str:
    return device.propose(request_text(), signer=Ed25519PrivateKey.generate())


def _bad_text(device: Device) -> str:
    return device.propose(request_text().replace("rollback no", "rollback maybe"))


def _other_repository(device: Device) -> str:
    return device.propose(request_text().replace("example-org/service", "example-org/other"))


def _expired(device: Device) -> str:
    return device.propose(request_text(issued=datetime.now(UTC) - timedelta(hours=26)))


def _superseded(device: Device) -> str:
    rid = device.propose(request_text())
    device.propose(request_text())
    return rid


def _deployed(device: Device) -> str:
    rid = device.propose(request_text())
    device.deployed(rid)
    return rid


def _future(device: Device) -> str:
    return device.propose(request_text(issued=datetime.now(UTC) + timedelta(hours=1), hours=2))


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize(
    "case",
    [
        (_bad_signer, "proposal_signature_invalid"),
        (_bad_text, "request_invalid"),
        (_other_repository, "target_mismatch"),
        (_expired, "request_expired"),
        (_superseded, "request_superseded"),
        (_deployed, "request_deployed"),
        (_future, "request_invalid"),
    ],
)
def test_sign_refuses_what_the_page_refuses(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, case: tuple[Any, str]
) -> None:
    make, reason = case
    device = Device(tool, hub, account)
    rid = make(device)
    code, refused = sign(tool, rid, make_key(tmp_path))
    assert (code, refused["error"], refused["reason"]) == (1, "deploy_refused", reason)
    assert [name for name, _body in state_of(hub).bodies if name == "signature"] == []


@pytest.mark.usefixtures("terminal")
def test_sign_refuses_an_unknown_request_a_bad_id_and_another_key_type(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path
) -> None:
    device = Device(tool, hub, account)
    rid = device.propose(request_text())
    key = make_key(tmp_path)
    code, refused = sign(tool, "0" * 64, key)
    assert (code, refused["error"], refused["reason"]) == (1, "not_found", "request")
    code, refused = sign(tool, "x" * 64, key)
    assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", "request")
    code, refused = sign(tool, rid, make_key(tmp_path, "ecdsa", "ecdsa"))
    assert (code, refused["error"], refused["reason"]) == (1, "deploy_refused", "key_type_unsupported")
    code, refused = sign(tool, rid, tmp_path / "missing")
    assert (code, refused["error"], refused["reason"]) == (1, "signing_failed", "key_unreadable")
    assert [name for name, _body in state_of(hub).bodies if name == "signature"] == []


def test_failures_of_ssh_keygen_and_of_the_org_list(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Me:
        def me(self) -> Json:
            return {"orgs": [{"org_id": "x"}]}

    with pytest.raises(PlatformError) as error:
        deploy._readable_wgs(Me(), None)  # type: ignore[arg-type]
    assert error.value.fields["reason"] == "response_invalid"
    with pytest.raises(PlatformError) as error:
        deploy.sign_text(str(tmp_path / "missing"), request_text())
    assert (error.value.code, error.value.fields["reason"]) == ("signing_failed", "ssh_keygen")

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise OSError("no")

    monkeypatch.setattr("subprocess.run", broken)
    for call, reason in (
        (lambda: deploy.key_fingerprint("key"), "key_unreadable"),
        (lambda: deploy.sign_text("key", request_text()), "ssh_keygen"),
    ):
        with pytest.raises(PlatformError) as error:
            call()
        assert error.value.fields["reason"] == reason
    monkeypatch.setattr("shutil.which", lambda name: None)
    with pytest.raises(PlatformError) as error:
        deploy.key_fingerprint("key")
    assert error.value.fields["reason"] == "ssh_keygen_missing"


@pytest.mark.usefixtures("terminal")
def test_a_signature_of_another_key_is_not_stored(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    device = Device(tool, hub, account)
    text = request_text()
    rid = device.propose(text)
    other = sshsig.sign_ed25519(Ed25519PrivateKey.generate(), text.encode("ascii"), sshsig.NS_PRD)
    monkeypatch.setattr(deploy, "sign_text", lambda key, found: other)
    code, refused = sign(tool, rid, make_key(tmp_path))
    assert (code, refused["error"], refused["reason"]) == (1, "deploy_refused", "signature_invalid")
    assert stored_signatures(hub) == []


@pytest.mark.usefixtures("terminal")
def test_a_release_request_is_neither_listed_nor_signed(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A release request's approvals are counted by the hub (ADR-1821): `deploy pending` leaves it out and
    `deploy sign` refuses it before `ssh-keygen` reads the key."""
    gate = Gate(tool, hub, account)
    text = release_text()
    gate.propose(text)
    rid = mailbox.request_id(text)
    assert pending(tool) == []

    def no_keygen(key: str) -> tuple[str, str]:
        raise AssertionError("ssh-keygen ran for a release request")

    monkeypatch.setattr(deploy, "key_fingerprint", no_keygen)
    code, refused = sign(tool, rid, tmp_path / "no-key")
    assert (code, refused["error"], refused["reason"]) == (1, "deploy_refused", "release_request")
    assert stored_signatures(hub) == []


@pytest.mark.usefixtures("terminal")
def test_an_ordinary_request_of_the_release_target_is_listed_and_signed(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path
) -> None:
    """The release target's gate takes ordinary `dfx-deploy-approval-v1` requests as well: they are listed and signed
    like those of any other target."""
    gate = Gate(tool, hub, account)
    text = (
        request_text()
        .replace("example-org/service", "DFXswiss/agent")
        .replace("host-a/api/service", "agent-core/agent-hub")
    )
    gate.propose(text)
    rid = mailbox.request_id(text)
    assert [item["request_id"] for item in pending(tool)] == [rid]
    code, signed = sign(tool, rid, make_key(tmp_path))
    assert code == 0, signed
    assert (signed["stored"], signed["target"], signed["signatures"]) == (True, gate.id, 1)
    assert stored_signatures(hub) == ["signature"]


@pytest.mark.usefixtures("terminal")
def test_a_cut_list_of_targets_is_named_and_never_signed_for(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """More targets than the tool reads: `deploy pending` names the workgroup in `targets_cut`, and `deploy sign`
    refuses, also for a request of a target it did see, before `ssh-keygen` reads the key."""
    older = Device(tool, hub, account, label="Older")
    past = older.propose(request_text())
    newer = Device(tool, hub, account, label="Newer")
    seen = newer.propose(request_text())
    monkeypatch.setattr(deploy, "PAGE", 1)
    monkeypatch.setattr(deploy, "MAX_PAGES", 1)
    code, answer = tool.run("deploy", "pending")
    assert code == 0, answer
    assert (answer["targets_cut"], [item["request_id"] for item in answer["requests"]]) == ([newer.wg], [seen])

    def no_keygen(key: str) -> tuple[str, str]:
        raise AssertionError("ssh-keygen ran although the list of targets was cut")

    monkeypatch.setattr(deploy, "key_fingerprint", no_keygen)
    for request in (seen, past):
        code, refused = sign(tool, request, tmp_path / "no-key")
        assert (code, refused["error"], refused["reason"]) == (1, "deploy_refused", "targets_cut")
    assert stored_signatures(hub) == []


@pytest.mark.usefixtures("terminal")
def test_a_request_two_targets_hold_is_never_signed(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two targets with the same mapping and device key can hold the same text: `deploy pending` lists both, and
    `deploy sign` refuses the request ID as ambiguous before `ssh-keygen` reads the key."""
    first = Device(tool, hub, account, label="First")
    second = Device(tool, hub, account, label="Second", sig=first.sig)
    text = request_text()
    first.propose(text)
    second.propose(text)
    rid = mailbox.request_id(text)
    assert sorted(item["target"] for item in pending(tool) if item["request_id"] == rid) == sorted(
        [first.id, second.id]
    )

    def no_keygen(key: str) -> tuple[str, str]:
        raise AssertionError("ssh-keygen ran for an ambiguous request")

    monkeypatch.setattr(deploy, "key_fingerprint", no_keygen)
    code, refused = sign(tool, rid, tmp_path / "no-key")
    assert (code, refused["error"], refused["reason"]) == (1, "deploy_refused", "request_ambiguous")
    assert stored_signatures(hub) == []


@pytest.mark.usefixtures("terminal")
def test_a_second_copy_past_a_cut_mailbox_is_never_signed(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another target of the same mapping whose mailbox was cut may hold the same text past the cut: `deploy sign`
    refuses with `mailbox_cut` before `ssh-keygen` reads the key."""
    first = Device(tool, hub, account, label="First")
    second = Device(tool, hub, account, label="Second", sig=first.sig)
    text = request_text()
    first.propose(text)
    second.propose(request_text())
    second.propose(text)
    monkeypatch.setattr(deploy, "PAGE", 1)
    monkeypatch.setattr(deploy, "ENTRY_PAGES", 1)

    def no_keygen(key: str) -> tuple[str, str]:
        raise AssertionError("ssh-keygen ran although a copy may lie past a cut")

    monkeypatch.setattr(deploy, "key_fingerprint", no_keygen)
    code, refused = sign(tool, mailbox.request_id(text), tmp_path / "no-key")
    assert (code, refused["error"], refused["reason"]) == (1, "deploy_refused", "mailbox_cut")
    assert stored_signatures(hub) == []


@pytest.mark.usefixtures("terminal")
def test_a_second_holder_while_confirming_or_signing_is_seen(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The re-checks repeat the whole scan: a second target that receives the same text during the confirmation
    stops `ssh-keygen`, and one that receives it during signing stops the store."""
    key = make_key(tmp_path)
    confirm, signer = deploy._confirm, deploy.sign_text
    signed: list[str] = []
    first = Device(tool, hub, account, label="First")
    second = Device(tool, hub, account, label="Second", sig=first.sig)
    text = request_text()
    first.propose(text)

    def doubling(*args: Any) -> bool:
        second.propose(text)
        return confirm(*args)

    def recording(*args: Any) -> str:
        signed.append("signed")
        return signer(*args)

    monkeypatch.setattr(deploy, "_confirm", doubling)
    monkeypatch.setattr(deploy, "sign_text", recording)
    code, refused = sign(tool, mailbox.request_id(text), key)
    assert (code, refused["error"], refused["reason"]) == (1, "deploy_refused", "request_ambiguous")
    assert signed == []
    monkeypatch.setattr(deploy, "_confirm", confirm)
    third = Device(tool, hub, account, label="Third")
    fourth = Device(tool, hub, account, label="Fourth", sig=third.sig)
    other = request_text()
    third.propose(other)

    def doubling_while_signing(*args: Any) -> str:
        fourth.propose(other)
        return recording(*args)

    monkeypatch.setattr(deploy, "sign_text", doubling_while_signing)
    code, refused = sign(tool, mailbox.request_id(other), key)
    assert (code, refused["reason"]) == (1, "request_ambiguous")
    assert signed == ["signed"]
    monkeypatch.setattr(deploy, "sign_text", recording)
    fifth = Device(tool, hub, account, label="Fifth")
    sixth = Device(tool, hub, account, label="Sixth", sig=fifth.sig)
    last = request_text()
    fifth.propose(last)

    def moving(*args: Any) -> bool:
        # the confirmed target no longer answers the request and another target holds the text: never sign for that one
        state_of(hub).entries[fifth.id] = []
        sixth.propose(last)
        return confirm(*args)

    monkeypatch.setattr(deploy, "_confirm", moving)
    code, refused = sign(tool, mailbox.request_id(last), key)
    assert (code, refused["reason"]) == (1, "request_ambiguous")
    assert signed == ["signed"]
    assert stored_signatures(hub) == []


def _break_record(hub: HubFake, device: Device) -> None:
    """The target's sealed record stops opening (its ciphertext replaced), so its mapping and reader key are unknown."""
    row = state_of(hub).targets[device.id]
    row["record"] = {**row["record"], "ct": b64u_encode(bytes(32))}


@pytest.mark.usefixtures("terminal")
def test_a_target_whose_record_does_not_open_stops_signing(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A target that is not retired but whose record does not open may hold any request: `deploy sign` refuses with
    `target_unreadable` before the key is read, and again when such a target appears during the confirmation (no
    `ssh-keygen -Y sign`) or during signing (nothing stored)."""
    key = make_key(tmp_path)
    confirm, signer = deploy._confirm, deploy.sign_text
    signed: list[str] = []
    device = Device(tool, hub, account, label="Seen")
    hidden = Device(tool, hub, account, label="Hidden")
    rid = device.propose(request_text())
    unseen = hidden.propose(request_text())
    _break_record(hub, hidden)
    code, answer = tool.run("deploy", "pending")
    assert code == 0, answer
    assert answer["unreadable"] == [hidden.id]
    assert [item["request_id"] for item in answer["requests"]] == [rid]
    assert unseen != rid

    def no_keygen(key_file: str) -> tuple[str, str]:
        raise AssertionError("ssh-keygen ran although a target's record does not open")

    keygen = deploy.key_fingerprint
    monkeypatch.setattr(deploy, "key_fingerprint", no_keygen)
    code, refused = sign(tool, rid, tmp_path / "no-key")
    assert (code, refused["error"], refused["reason"]) == (1, "deploy_refused", "target_unreadable")
    monkeypatch.setattr(deploy, "key_fingerprint", keygen)
    tool.run("deploy", "target-retire", f"--wg={hidden.wg}", f"--id={hidden.id}")
    later = Device(tool, hub, account, label="Later")

    def recording(*args: Any) -> str:
        signed.append("signed")
        return signer(*args)

    def breaking(*args: Any) -> bool:
        _break_record(hub, later)
        return confirm(*args)

    monkeypatch.setattr(deploy, "_confirm", breaking)
    monkeypatch.setattr(deploy, "sign_text", recording)
    code, refused = sign(tool, rid, key)
    assert (code, refused["reason"]) == (1, "target_unreadable")
    assert signed == []
    monkeypatch.setattr(deploy, "_confirm", confirm)
    tool.run("deploy", "target-retire", f"--wg={later.wg}", f"--id={later.id}")
    last = Device(tool, hub, account, label="Last")

    def breaking_while_signing(*args: Any) -> str:
        _break_record(hub, last)
        return recording(*args)

    monkeypatch.setattr(deploy, "sign_text", breaking_while_signing)
    code, refused = sign(tool, rid, key)
    assert (code, refused["reason"]) == (1, "target_unreadable")
    assert signed == ["signed"]
    assert stored_signatures(hub) == []


def stored_signatures(hub: HubFake) -> list[str]:
    return [name for name, _body in state_of(hub).bodies if name == "signature"]


@pytest.mark.usefixtures("terminal")
def test_a_cut_mailbox_lists_nothing_and_is_never_signed(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A live proposal inside the read part and a newer one past the cut: nothing is offered or stored."""
    device = Device(tool, hub, account)
    rid = device.propose(request_text())
    newer = device.propose(request_text())
    monkeypatch.setattr(deploy, "PAGE", 1)
    monkeypatch.setattr(deploy, "ENTRY_PAGES", 1)
    code, answer = tool.run("deploy", "pending")
    assert (code, answer["requests"], answer["cut"]) == (0, [], [device.id])
    key = make_key(tmp_path)
    for request in (rid, newer):
        code, refused = sign(tool, request, key)
        assert (code, refused["error"], refused["reason"]) == (1, "deploy_refused", "mailbox_cut")
    assert stored_signatures(hub) == []


@pytest.mark.usefixtures("terminal")
def test_a_target_retired_while_confirming_or_signing_is_not_signed(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Retired during the confirmation: `ssh-keygen` never runs. Retired during signing: nothing is stored."""
    key = make_key(tmp_path)
    confirm, signer = deploy._confirm, deploy.sign_text
    signed: list[str] = []
    device = Device(tool, hub, account)
    rid = device.propose(request_text())

    def retiring(*args: Any) -> bool:
        state_of(hub).targets[device.id]["retired_at"] = now_ms_text()
        return confirm(*args)

    def recording(*args: Any) -> str:
        signed.append("signed")
        return signer(*args)

    monkeypatch.setattr(deploy, "_confirm", retiring)
    monkeypatch.setattr(deploy, "sign_text", recording)
    code, refused = sign(tool, rid, key)
    assert (code, refused["error"], refused["reason"]) == (1, "deploy_refused", "target_retired")
    assert signed == []
    monkeypatch.setattr(deploy, "_confirm", confirm)
    other = Device(tool, hub, account, label="Other")
    rid = other.propose(request_text())

    def retired_while_signing(*args: Any) -> str:
        state_of(hub).targets[other.id]["retired_at"] = now_ms_text()
        return recording(*args)

    monkeypatch.setattr(deploy, "sign_text", retired_while_signing)
    code, refused = sign(tool, rid, key)
    assert (code, refused["reason"]) == (1, "target_retired")
    assert signed == ["signed"]
    assert stored_signatures(hub) == []


@pytest.mark.usefixtures("terminal")
def test_a_change_while_confirming_or_signing_is_seen(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mailbox is read again after the confirmation and after `ssh-keygen`: a newer proposal, a deployed status or
    a cut that arrived meanwhile stores nothing."""
    device = Device(tool, hub, account)
    key = make_key(tmp_path)
    confirm, signer = deploy._confirm, deploy.sign_text

    def superseding(*args: Any) -> bool:
        device.propose(request_text())
        return confirm(*args)

    monkeypatch.setattr(deploy, "_confirm", superseding)
    code, refused = sign(tool, device.propose(request_text()), key)
    assert (code, refused["reason"]) == (1, "request_superseded")
    monkeypatch.setattr(deploy, "_confirm", confirm)
    rid = device.propose(request_text())

    def deploying(*args: Any) -> str:
        device.deployed(rid)
        return signer(*args)

    monkeypatch.setattr(deploy, "sign_text", deploying)
    code, refused = sign(tool, rid, key)
    assert (code, refused["reason"]) == (1, "request_deployed")
    monkeypatch.setattr(deploy, "sign_text", signer)
    other = Device(tool, hub, account, label="Other")
    rid = other.propose(request_text())

    def cutting(*args: Any) -> bool:
        monkeypatch.setattr(deploy, "PAGE", 1)
        monkeypatch.setattr(deploy, "ENTRY_PAGES", 1)
        other.propose(request_text())
        return confirm(*args)

    monkeypatch.setattr(deploy, "_confirm", cutting)
    code, refused = tool.run("deploy", "sign", rid, f"--key={key}", f"--wg={other.wg}", stdin="yes\n")
    assert (code, refused["reason"]) == (1, "mailbox_cut")
    assert stored_signatures(hub) == []


@pytest.mark.usefixtures("terminal")
def test_a_slow_scan_that_passes_the_expiry_signs_and_stores_nothing(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The time is taken again after each mailbox is read: a request whose `not-after` passes while the mailbox is read
    again after the confirmation is never signed, and one that passes while it is read after signing is never stored."""
    key = make_key(tmp_path)
    read, signer = deploy._mailbox, deploy.sign_text
    signed: list[str] = []
    clock = [datetime.now(UTC).replace(tzinfo=None)]
    monkeypatch.setattr(deploy, "_now", lambda: clock[0])

    def recording(*args: Any) -> str:
        signed.append("signed")
        return signer(*args)

    monkeypatch.setattr(deploy, "sign_text", recording)
    for slow_read, signatures in ((2, []), (3, ["signed"])):
        device = Device(tool, hub, account, label=f"Service {slow_read}")
        # valid for one more minute when the command starts
        rid = device.propose(request_text(issued=datetime.now(UTC) - timedelta(hours=23, minutes=59)))
        reads: list[int] = []

        def slow(*args: Any, at: int = slow_read, reads: list[int] = reads) -> Any:
            found = read(*args)
            reads.append(1)
            if len(reads) == at:
                clock[0] += timedelta(hours=2)  # the read took past the request's `not-after`
            return found

        monkeypatch.setattr(deploy, "_mailbox", slow)
        code, refused = tool.run("deploy", "sign", rid, f"--key={key}", f"--wg={device.wg}", stdin="yes\n")
        assert (code, refused["reason"]) == (1, "request_expired")
        assert signed == signatures
        assert stored_signatures(hub) == []
        tool.run("deploy", "target-retire", f"--wg={device.wg}", f"--id={device.id}")
        clock[0] = datetime.now(UTC).replace(tzinfo=None)


@pytest.mark.usefixtures("terminal")
def test_a_slow_read_of_a_later_target_that_passes_the_expiry_stores_nothing(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The request is checked at a time taken after the whole scan: when the mailbox of a target read after the
    request's own takes past its `not-after` while the tool reads again after signing, the signature is not stored."""
    key = make_key(tmp_path)
    read, signer = deploy._mailbox, deploy.sign_text
    signed: list[str] = []
    order: list[str] = []
    clock = [datetime.now(UTC).replace(tzinfo=None)]
    monkeypatch.setattr(deploy, "_now", lambda: clock[0])

    def recording(*args: Any) -> str:
        signed.append("signed")
        return signer(*args)

    later = Device(tool, hub, account, label="Later")  # created first, so read after the newer target below
    device = Device(tool, hub, account, label="Service")
    # valid for one more minute when the command starts
    rid = device.propose(request_text(issued=datetime.now(UTC) - timedelta(hours=23, minutes=59)))

    def slow(*args: Any) -> Any:
        found = read(*args)
        order.append(str(args[1].target.shown["id"]))
        if order.count(later.id) == 3:  # the scan after signing
            clock[0] += timedelta(hours=2)  # the read of the later target took past the request's `not-after`
        return found

    monkeypatch.setattr(deploy, "sign_text", recording)
    monkeypatch.setattr(deploy, "_mailbox", slow)
    code, refused = tool.run("deploy", "sign", rid, f"--key={key}", f"--wg={device.wg}", stdin="yes\n")
    assert order[:2] == [device.id, later.id]
    assert (code, refused["reason"]) == (1, "request_expired")
    assert signed == ["signed"]
    assert stored_signatures(hub) == []


@pytest.mark.usefixtures("terminal")
def test_a_store_the_person_confirms_with_the_passkey_is_sent_once_more(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Storing the signature is a step of the person (ADR-1750): the hub's `403 confirmation_required` is waited out
    while the person confirms it with the passkey in the web client, and the same sealed entry is stored once more."""
    monkeypatch.setattr("agent_platform.hub.time.sleep", lambda _seconds: None)
    hub.add_route("GET", r"/v1/me/step-confirmations", lambda request, body: (200, {"confirmations": [], "cut": False}))
    device = Device(tool, hub, account)
    rid = device.propose(request_text())
    key = make_key(tmp_path)
    detail = {"confirmation_id": "0193d5c4-8f00-7000-8000-000000000001", "expires_at": "2026-12-19T17:05:00.000Z"}
    state_of(hub).once["signatures"] = [(403, {"error": "confirmation_required", "detail": detail})]
    code, result = tool.run("deploy", "sign", rid, f"--key={key}", f"--wg={device.wg}", stdin="yes\n")
    assert code == 0
    assert (result["stored"], result["seq"]) == (True, 2)
    sent = [body for name, body in state_of(hub).bodies if name == "signature"]
    assert len(sent) == 2
    assert sent[0] == sent[1]
    assert len(device.entries) == 2  # the proposal and the one signature


@pytest.mark.usefixtures("terminal")
def test_sign_refuses_a_malformed_answer_of_the_hub(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    device = Device(tool, hub, account)
    rid = device.propose(request_text())
    state_of(hub).answers["signatures"] = (201, {"seq": "1"})
    code, refused = sign(tool, rid, make_key(tmp_path))
    assert (code, refused["reason"]) == (1, "response_invalid")


@pytest.mark.usefixtures("terminal")
def test_a_signature_that_does_not_verify_is_not_stored(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    device = Device(tool, hub, account)
    rid = device.propose(request_text())
    other = sshsig.sign_ed25519(Ed25519PrivateKey.generate(), b"other\n", sshsig.NS_PRD)
    monkeypatch.setattr(deploy, "sign_text", lambda key, text: other)
    code, refused = sign(tool, rid, make_key(tmp_path))
    assert (code, refused["error"], refused["reason"]) == (1, "deploy_refused", "signature_invalid")
    assert [name for name, _body in state_of(hub).bodies if name == "signature"] == []
